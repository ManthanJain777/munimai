"""Live MongoDB Atlas tests for the password-protected dashboard (with masked
phones) and the owner weekly missed-sales question ("kitni sale miss hui is hafte?").
"""

from datetime import datetime, timedelta, timezone
import uuid

from fastapi.testclient import TestClient
import pytest

from app.config import Settings, get_settings
from app.dashboard import build_dashboard_snapshot, mask_phone
from app.db import create_mongo_client
from app.indexes import setup_collections_and_indexes
from app.main import create_app
from app.owner import OwnerService

OWNER_PHONE = "+919876543210"
RAW_PHONE_1 = "+919811122233"
RAW_PHONE_2 = "+919922233344"


class _FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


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


@pytest.fixture()
def dash_ctx(_atlas):
    client, db, db_name = _atlas
    store_id = f"test-dash-{uuid.uuid4().hex[:8]}"
    now = datetime(2026, 12, 23, 6, 0, 0, tzinfo=timezone.utc)
    clock = _FakeClock(now)
    try:
        yield client, db, db_name, store_id, clock, now
    finally:
        for col in ("customers", "quotes", "orders", "lost_demand", "reservations", "approvals", "followups", "events"):
            db[col].delete_many({"store_id": store_id})


def _seed_sample_store(db, store_id: str, now: datetime) -> None:
    db["customers"].insert_many(
        [
            {"store_id": store_id, "phone_number": RAW_PHONE_1, "opt_in_status": "opted_in"},
            {"store_id": store_id, "phone_number": RAW_PHONE_2, "opt_in_status": "opted_in"},
        ]
    )
    db["quotes"].insert_one(
        {
            "store_id": store_id,
            "quote_id": "QT-D1",
            "customer_id": "c1",
            "status": "confirmed",
            "total_paise": 55000,
            "expires_at": now + timedelta(minutes=15),
            "created_at": now,
        }
    )
    db["orders"].insert_one(
        {
            "store_id": store_id,
            "order_id": "ORD-D1",
            "quote_id": "QT-D1",
            "customer_id": "c1",
            "customer_phone": RAW_PHONE_1,
            "items": [{"sku": "RICE-5KG", "qty": 1}],
            "total_paise": 55000,
            "status": "fulfilled",
            "confirmed_at": now,
            "created_at": now,
            "is_demo": True,
        }
    )
    db["lost_demand"].insert_many(
        [
            # Within 7 days, open OOS (top restock item)
            {
                "store_id": store_id,
                "lost_demand_id": "LD-D1",
                "customer_id": "c1",
                "customer_phone": RAW_PHONE_1,
                "sku": "RICE-5KG",
                "product_name": "India Gate Basmati 5 kg",
                "qty": 2,
                "unit_price_paise": 55000,
                "value_paise": 110000,
                "reason": "out_of_stock",
                "status": "open",
                "recovered_order_id": None,
                "recovered_value_paise": 0,
                "created_at": now - timedelta(days=2),
            },
            # Within 7 days, won_back with order (counts toward recovered revenue!)
            {
                "store_id": store_id,
                "lost_demand_id": "LD-D2",
                "customer_id": "c2",
                "customer_phone": RAW_PHONE_2,
                "sku": "OIL-1L",
                "product_name": "Fortune Oil 1L",
                "qty": 1,
                "unit_price_paise": 15000,
                "value_paise": 15000,
                "reason": "out_of_stock",
                "status": "won_back",
                "recovered_order_id": "ORD-D1",
                "recovered_value_paise": 15000,
                "created_at": now - timedelta(days=1),
            },
            # Within 7 days, price_too_high
            {
                "store_id": store_id,
                "lost_demand_id": "LD-D3",
                "customer_id": "c2",
                "customer_phone": RAW_PHONE_2,
                "sku": "ATTA-5KG",
                "product_name": "Aashirvaad Atta 5kg",
                "qty": 1,
                "unit_price_paise": 26000,
                "value_paise": 26000,
                "reason": "price_too_high",
                "status": "open",
                "recovered_order_id": None,
                "recovered_value_paise": 0,
                "created_at": now - timedelta(days=3),
            },
            # Older than 7 days -> excluded from weekly report, included in dashboard all-time.
            {
                "store_id": store_id,
                "lost_demand_id": "LD-OLD",
                "customer_id": "c2",
                "customer_phone": RAW_PHONE_2,
                "sku": "SALT-1KG",
                "product_name": "Tata Salt 1kg",
                "qty": 5,
                "unit_price_paise": 2800,
                "value_paise": 14000,
                "reason": "slot_full",
                "status": "dismissed",
                "recovered_order_id": None,
                "recovered_value_paise": 0,
                "created_at": now - timedelta(days=12),
            },
        ]
    )
    db["followups"].insert_one(
        {
            "store_id": store_id,
            "followup_id": "FU-D1",
            "customer_id": "c1",
            "customer_phone": RAW_PHONE_1,
            "followup_type": "post_order_feedback",
            "channel": "whatsapp_freeform",
            "status": "sent",
            "scheduled_at": now,
            "updated_at": now,
            "created_at": now,
            "is_demo": True,
        }
    )


def test_mask_phone() -> None:
    assert mask_phone("+919876543210") == "+91******3210"
    assert mask_phone("9876543210") == "******3210"
    assert mask_phone("1234") == "****"
    assert mask_phone(None) == "—"


def test_dashboard_auth_metrics_and_masked_phones(dash_ctx) -> None:
    _, db, db_name, store_id, _, now = dash_ctx
    _seed_sample_store(db, store_id, now)

    # No password configured -> 503 fail closed.
    cfg_nopw = Settings(
        mongodb_uri="",
        mongodb_db_name=db_name,
        store_id=store_id,
        kipps_api_base_url="https://backend.kipps.ai",
        kipps_api_key="k",
        kipps_auth_scheme="Api-Key",
        webhook_verify_signature=False,
        webhook_signature_header="",
        webhook_secret="",
        munimai_api_key="test-munimai-key",
        dashboard_username="owner",
        dashboard_password="",
    )
    with TestClient(create_app(settings=cfg_nopw, ping_fn=lambda: True, dashboard_db=db)) as c:
        assert c.get("/dashboard").status_code == 503

    # Password configured -> enforce Basic Auth.
    cfg_ok = Settings(
        mongodb_uri="",
        mongodb_db_name=db_name,
        store_id=store_id,
        kipps_api_base_url="https://backend.kipps.ai",
        kipps_api_key="k",
        kipps_auth_scheme="Api-Key",
        webhook_verify_signature=False,
        webhook_signature_header="",
        webhook_secret="",
        munimai_api_key="test-munimai-key",
        dashboard_username="owner",
        dashboard_password="secret-pass-123",
    )
    with TestClient(create_app(settings=cfg_ok, ping_fn=lambda: True, dashboard_db=db)) as c:
        assert c.get("/dashboard").status_code == 401
        assert c.get("/dashboard", auth=("owner", "wrong")).status_code == 401

        data_resp = c.get("/dashboard/api/data", auth=("owner", "secret-pass-123"))
        assert data_resp.status_code == 200
        snap = data_resp.json()
        raw_json = data_resp.text

        html_resp = c.get("/dashboard", auth=("owner", "secret-pass-123"))
        assert html_resp.status_code == 200
        assert "MunimAI Dashboard" in html_resp.text
        assert "DEMO DATA" in html_resp.text

        # Raw phone numbers must NEVER appear anywhere in API or HTML!
        assert RAW_PHONE_1 not in raw_json and RAW_PHONE_2 not in raw_json
        assert RAW_PHONE_1 not in html_resp.text and RAW_PHONE_2 not in html_resp.text
        assert mask_phone(RAW_PHONE_1) in html_resp.text

        assert snap["funnel"] == {
            "customers_total": 2,
            "quotes_created": 1,
            "orders_confirmed": 1,
            "orders_fulfilled": 1,
            "lost_demand_entries": 4,
            "won_back_entries": 1,
        }
        assert snap["summary"]["recovered_revenue_paise"] == 15000
        assert snap["summary"]["total_lost_value_paise"] == 165000
        assert snap["waiting_by_product"][0]["sku"] == "RICE-5KG"
        assert len(snap["automation_timeline"]) == 1


def test_owner_weekly_missed_sales_question_and_phraser_guardrail(dash_ctx) -> None:
    client, db, db_name, store_id, clock, now = dash_ctx
    _seed_sample_store(db, store_id, now)

    # 1) Non-owner asking is routed to customer_chat (Hard Rule 8).
    svc = OwnerService(
        client=client,
        db_name=db_name,
        store_id=store_id,
        owner_phone=OWNER_PHONE,
        clock=clock,
    )
    spoof = svc.handle_incoming_message(
        sender_phone=RAW_PHONE_1,
        text="kitni sale miss hui is hafte?",
    )
    assert spoof["route"] == "customer_chat"
    assert spoof["is_owner_command"] is False

    # 2) Owner gets exact code-computed 7-day totals (excludes LD-OLD 12 days ago!).
    res = svc.handle_incoming_message(
        sender_phone=OWNER_PHONE,
        text="kitni sale miss hui is hafte?",
    )
    assert res["status"] == "ok"
    assert res["command"] == "WEEKLY_LOST_REPORT"
    rep = res["report"]
    assert rep["total_entries"] == 3
    assert rep["total_value_paise"] == 151000  # 110000 + 15000 + 26000
    assert rep["total_value_rupees"] == "Rs 1510"
    assert rep["top_restock_item"]["sku"] == "RICE-5KG"
    assert rep["top_restock_item"]["value_rupees"] == "Rs 1100"
    assert "Rs 1510" in res["owner_reply"]
    assert "RICE-5KG" in res["owner_reply"]

    # 3) Phraser that hallucinates/alters numbers is REJECTED and falls back to exact template.
    bad_phraser_svc = OwnerService(
        client=client,
        db_name=db_name,
        store_id=store_id,
        owner_phone=OWNER_PHONE,
        clock=clock,
        report_phraser=lambda report, default: "Is hafte sirf Rs 500 ki sale miss hui!",
    )
    res_bad = bad_phraser_svc.handle_incoming_message(
        sender_phone=OWNER_PHONE,
        text="kitni sale miss hui is hafte?",
    )
    assert "Rs 500" not in res_bad["owner_reply"]
    assert "Rs 1510" in res_bad["owner_reply"]

    # 4) Phraser preserving all exact code-computed rupee amounts IS accepted.
    good_phraser_svc = OwnerService(
        client=client,
        db_name=db_name,
        store_id=store_id,
        owner_phone=OWNER_PHONE,
        clock=clock,
        report_phraser=lambda report, default: (
            "Sharma ji, is hafte Rs 1510 miss hue "
            "(out_of_stock: Rs 1250, price_too_high: Rs 260). "
            "Sabse pehle India Gate Basmati 5 kg restock karein (Rs 1100)."
        ),
    )
    res_good = good_phraser_svc.handle_incoming_message(
        sender_phone=OWNER_PHONE,
        text="kitni sale miss hui is hafte?",
    )
    assert res_good["owner_reply"].startswith("Sharma ji, is hafte Rs 1510 miss hue")

