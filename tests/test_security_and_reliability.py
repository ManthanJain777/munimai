"""Security & reliability tests: rate limiting, body size cap, error scrubbing,
generic 500 handler, cross-store isolation, and 5-buyer concurrency stress test.
"""

from concurrent.futures import ThreadPoolExecutor
import uuid

from fastapi.testclient import TestClient
import pytest

from app.config import Settings, get_settings
from app.dashboard import build_dashboard_snapshot
from app.db import create_mongo_client
from app.events import MongoRawEventStore
from app.indexes import setup_collections_and_indexes
from app.lost_demand import LostDemandService
from app.main import create_app
from app.orders import OrderService
from app.owner import OwnerService
from app.security import sanitize_error_text
from tests.test_app import FakeCollection


def _make_settings(**overrides) -> Settings:
    base = dict(
        mongodb_uri="",
        mongodb_db_name="unused",
        store_id="sec-test-store",
        kipps_api_base_url="https://backend.kipps.ai",
        kipps_api_key="test-key",
        kipps_auth_scheme="Api-Key",
        webhook_verify_signature=False,
        webhook_signature_header="",
        webhook_secret="",
        munimai_api_key="test-munimai-key",
        sniffer_enabled=True,
        dashboard_username="owner",
        dashboard_password="strong-demo-password",
    )
    base.update(overrides)
    return Settings(**base)


def test_error_sanitizer_scrubs_secrets_and_uris() -> None:
    raw = (
        "HTTP 429 for https://example.com?key=AQ.SecretToken123456 "
        "Authorization: Api-Key abc.def mongodb+srv://user:pw@cluster.mongodb.net/db"
    )
    scrubbed = sanitize_error_text(raw, max_len=400)
    assert "AQ.SecretToken123456" not in scrubbed
    assert "abc.def" not in scrubbed
    assert "user:pw" not in scrubbed
    assert "[REDACTED]" in scrubbed


def test_sniffer_rate_limit_body_size_and_warning_header() -> None:
    store = MongoRawEventStore(FakeCollection())
    app = create_app(
        settings=_make_settings(),
        event_store=store,
        ping_fn=lambda: True,
        api_rate_limit=100,
        webhook_rate_limit=2,
        max_webhook_body_bytes=64,
    )
    auth_h = {"X-MunimAI-Api-Key": "test-munimai-key"}
    with TestClient(app) as c:
        r1 = c.post("/webhooks/sniffer", json={"event_id": "e1"}, headers=auth_h)
        assert r1.status_code == 200
        assert r1.headers.get("x-security-warning") == "temporary-sniffer-endpoint"

        big = c.post("/webhooks/sniffer", content=b"x" * 100, headers=auth_h)
        assert big.status_code == 413

        # 3rd request in window hits 429 rate limit.
        r3 = c.post("/webhooks/sniffer", json={"event_id": "e3"}, headers=auth_h)
        assert r3.status_code == 429
        assert "Retry-After" in r3.headers


def test_dashboard_rate_limit_mitigates_bruteforce() -> None:
    app = create_app(
        settings=_make_settings(),
        ping_fn=lambda: True,
        dashboard_rate_limit=2,
    )
    with TestClient(app) as c:
        assert c.get("/dashboard", auth=("owner", "bad1")).status_code == 401
        assert c.get("/dashboard", auth=("owner", "bad2")).status_code == 401
        assert c.get("/dashboard", auth=("owner", "bad3")).status_code == 429


def test_unhandled_exception_returns_generic_500_without_traceback() -> None:
    class _BrokenStore:
        def save_event(self, **kwargs):
            raise RuntimeError("mongodb+srv://user:supersecret@cluster.mongodb.net/db")

    app = create_app(settings=_make_settings(), event_store=_BrokenStore(), ping_fn=lambda: True)
    with TestClient(app, raise_server_exceptions=False) as c:
        resp = c.post(
            "/webhooks/sniffer",
            json={"event_id": "boom"},
            headers={"X-MunimAI-Api-Key": "test-munimai-key"},
        )
    assert resp.status_code == 500
    assert resp.json() == {"detail": "Internal server error."}
    assert "supersecret" not in resp.text


@pytest.fixture(scope="module")
def _atlas():
    cfg = get_settings()
    if not cfg.mongodb_uri:
        pytest.skip("MONGODB_URI not configured")
    client = create_mongo_client(cfg.mongodb_uri, server_selection_timeout_ms=8000)
    db = client[cfg.mongodb_db_name]
    setup_collections_and_indexes(db)
    try:
        yield client, db, cfg.mongodb_db_name
    finally:
        client.close()


def test_cross_store_isolation_and_five_buyer_concurrency_stress(_atlas) -> None:
    client, db, db_name = _atlas
    store_a = f"test-iso-a-{uuid.uuid4().hex[:8]}"
    store_b = f"test-iso-b-{uuid.uuid4().hex[:8]}"
    try:
        # Seed identical SKU in store A (stock=2) and store B (stock=50).
        for sid, stock, price in ((store_a, 2, 55000), (store_b, 50, 49000)):
            db["products"].insert_one(
                {
                    "store_id": sid,
                    "sku": "RICE-5KG",
                    "name": "India Gate Basmati 5 kg",
                    "price_paise": price,
                    "stock_qty": stock,
                    "reserved_qty": 0,
                    "is_active": True,
                    "is_demo": True,
                    "demo_label": "DEMO_DATA",
                }
            )

        svc_a = OrderService(client=client, db_name=db_name, store_id=store_a)
        svc_b = OrderService(client=client, db_name=db_name, store_id=store_b)
        ld_b = LostDemandService(client=client, db_name=db_name, store_id=store_b)
        owner_a = OwnerService(client=client, db_name=db_name, store_id=store_a, owner_phone="+919876543210")

        # Store B records lost demand and quote.
        ld_b.record_lost_demand(
            customer_id="cust-b",
            customer_phone="+919900000099",
            sku="RICE-5KG",
            product_name="India Gate Basmati 5 kg",
            qty=1,
            unit_price_paise=49000,
            reason="out_of_stock",
            recovery_trigger="restock",
            notify_consent="consented",
        )
        qb = svc_b.create_quote(customer_id="cust-b", items_request=[{"sku": "RICE-5KG", "qty": 1}])
        assert qb["status"] == "quoted"

        # Store A MUST NOT see or confirm Store B's quote, lost demand, or orders.
        cross_confirm = svc_a.confirm_quote(
            customer_id="cust-b",
            quote_id=qb["quote"]["quote_id"],
            idempotency_key="cross-1",
        )
        assert cross_confirm["status"] == "quote_not_found"
        rep_a = owner_a.build_weekly_lost_demand_report(days=7)
        assert rep_a["total_entries"] == 0
        snap_a = build_dashboard_snapshot(db, store_id=store_a)
        assert snap_a["funnel"]["lost_demand_entries"] == 0
        assert snap_a["funnel"]["quotes_created"] == 0

        # Concurrency stress: 5 distinct buyers race for the LAST 2 units in Store A.
        quotes = [
            svc_a.create_quote(customer_id=f"race-{i}", items_request=[{"sku": "RICE-5KG", "qty": 1}])
            for i in range(5)
        ]
        assert all(q["status"] == "quoted" for q in quotes)

        def _confirm(i: int):
            return svc_a.confirm_quote(customer_id=f"race-{i}", idempotency_key=f"stress-{i}")

        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(_confirm, range(5)))

        confirmed = [r for r in results if r["status"] == "confirmed"]
        rejected = [r for r in results if r["status"] == "insufficient_stock"]
        assert len(confirmed) == 2
        assert len(rejected) == 3
        assert db["orders"].count_documents({"store_id": store_a}) == 2
        assert db["products"].find_one({"store_id": store_a, "sku": "RICE-5KG"})["stock_qty"] == 0
        # Store B's stock is completely untouched!
        assert db["products"].find_one({"store_id": store_b, "sku": "RICE-5KG"})["stock_qty"] == 50
    finally:
        for sid in (store_a, store_b):
            for col in ("products", "quotes", "orders", "lost_demand", "reservations", "approvals"):
                db[col].delete_many({"store_id": sid})

