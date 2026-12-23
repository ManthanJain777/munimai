"""Comprehensive Phase 2a tests for Kipps API Function endpoints.

Covers:
  - Startup failure when MUNIMAI_API_KEY is missing
  - SNIFFER_ENABLED gating + API key auth on /webhooks/sniffer
  - Missing/wrong X-MunimAI-Api-Key on every /api/* route (exact 401 JSON body)
  - Indian phone normalization & 422 validation errors without echoing phone
  - POST /api/products/search: Hinglish spellings, brand search, stock tiers
    (no exact counts), out-of-stock + cheaper alternatives, ambiguity
  - GET /api/slots: open slots with remaining capacity only
  - POST /api/quotes & POST /api/quotes/confirm:
    - code-calculated price, customer binding, expiry, price_changed (auto_requote=False)
    - slot override, absent slot (fallback + slot_required), full slot
    - foreign customer's quote -> not_your_quote (no details leaked)
    - duplicate confirmation -> already_confirmed (1 order, 1 seat)
    - concurrent last-unit and last-seat races via API -> exactly 1 order
    - Kipps failure after commit -> order intact + crm_sync='failed_non_blocking'
    - Kipps success -> crm_sync='ok'
    - cross-store isolation across two store IDs
    - no secrets or full phone numbers in any response
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import uuid

from fastapi.testclient import TestClient
import pytest

from app.api_common import normalize_indian_phone
from app.config import Settings, get_settings
from app.db import create_mongo_client
from app.indexes import setup_collections_and_indexes
from app.main import create_app
from app.orders import OrderService

TEST_API_KEY = "phase2a-secret-key-xyz"
AUTH = {"X-MunimAI-Api-Key": TEST_API_KEY}
BUYER_A_RAW = "98765 43210"
BUYER_A_E164 = "+919876543210"
BUYER_B_RAW = "098111-22233"
BUYER_B_E164 = "+919811122233"
EXPECTED_401 = {
    "ok": False,
    "error": {
        "code": "unauthorized",
        "message": "Invalid or missing API key.",
    },
}


def _make_settings(store_id: str, **overrides) -> Settings:
    base = dict(
        mongodb_uri="",
        mongodb_db_name="unused",
        store_id=store_id,
        kipps_api_base_url="https://backend.kipps.ai",
        kipps_api_key="kipps-test-key",
        kipps_auth_scheme="Api-Key",
        webhook_verify_signature=False,
        webhook_signature_header="",
        webhook_secret="",
        munimai_api_key=TEST_API_KEY,
        sniffer_enabled=False,
        owner_phone="+919999988888",
        dashboard_username="owner",
        dashboard_password="strong-password",
    )
    base.update(overrides)
    return Settings(**base)


def _assert_no_secrets_or_full_phones(text: str) -> None:
    for sensitive in (
        TEST_API_KEY,
        "kipps-test-key",
        "9876543210",
        BUYER_A_E164,
        "9811122233",
        BUYER_B_E164,
    ):
        assert sensitive not in text, f"Sensitive value leaked in response: {sensitive}"


def test_startup_fails_if_munimai_api_key_missing() -> None:
    cfg = _make_settings("sharma-kirana-demo-001", munimai_api_key="")
    app = create_app(settings=cfg, ping_fn=lambda: True)
    with pytest.raises(RuntimeError, match="MUNIMAI_API_KEY is missing"):
        with TestClient(app):
            pass


def test_sniffer_disabled_by_default_and_requires_api_key_when_enabled() -> None:
    app_off = create_app(settings=_make_settings("sharma-kirana-demo-001", sniffer_enabled=False), ping_fn=lambda: True)
    with TestClient(app_off) as c:
        assert c.post("/webhooks/sniffer", json={"a": 1}, headers=AUTH).status_code == 404

    app_on = create_app(settings=_make_settings("sharma-kirana-demo-001", sniffer_enabled=True), ping_fn=lambda: True)
    with TestClient(app_on) as c:
        r_missing = c.post("/webhooks/sniffer", json={"a": 1})
        assert r_missing.status_code == 401
        assert r_missing.json() == EXPECTED_401

        r_wrong = c.post("/webhooks/sniffer", json={"a": 1}, headers={"X-MunimAI-Api-Key": "wrong"})
        assert r_wrong.status_code == 401
        assert r_wrong.json() == EXPECTED_401


def test_normalize_indian_phone_variants_and_rejections() -> None:
    assert normalize_indian_phone("9876543210") == "+919876543210"
    assert normalize_indian_phone("09876543210") == "+919876543210"
    assert normalize_indian_phone("+91 98765-43210") == "+919876543210"
    assert normalize_indian_phone("91-98765 43210") == "+919876543210"

    for bad in ("", "12345", "5876543210", "+14155551234", "98765abcde"):
        with pytest.raises(ValueError):
            normalize_indian_phone(bad)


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
def api_ctx(_atlas):
    client, db, db_name = _atlas
    store_id = f"test-p2a-{uuid.uuid4().hex[:8]}"
    other_store_id = f"test-p2a-other-{uuid.uuid4().hex[:8]}"
    now = datetime.now(timezone.utc)

    db["products"].insert_many(
        [
            {
                "store_id": store_id,
                "sku": "ATTA-5KG",
                "name": "Aashirvaad Atta 5 kg",
                "brand": "Aashirvaad",
                "category": "atta",
                "pack_size": "5 kg",
                "unit": "kg",
                "aliases": ["aata", "atta", "wheat flour"],
                "price_paise": 26000,
                "stock_qty": 8,
                "reserved_qty": 0,
                "is_active": True,
                "is_demo": True,
                "demo_label": "DEMO_DATA",
            },
            {
                "store_id": store_id,
                "sku": "OIL-FORTUNE-1L",
                "name": "Fortune Oil 1 L",
                "brand": "Fortune",
                "category": "oil",
                "pack_size": "1 L",
                "unit": "l",
                "aliases": ["tel", "cooking oil", "fortun oil"],
                "price_paise": 15000,
                "stock_qty": 12,
                "reserved_qty": 0,
                "is_active": True,
                "is_demo": True,
                "demo_label": "DEMO_DATA",
            },
            {
                "store_id": store_id,
                "sku": "OIL-CHEAPER-1L",
                "name": "Cheaper Oil 1 L",
                "brand": "Value Choice",
                "category": "oil",
                "pack_size": "1 L",
                "unit": "l",
                "aliases": ["sasta tel", "cooking oil"],
                "price_paise": 13000,
                "stock_qty": 2,  # low_stock (<=3)
                "reserved_qty": 0,
                "is_active": True,
                "is_demo": True,
                "demo_label": "DEMO_DATA",
            },
            {
                "store_id": store_id,
                "sku": "SALT-TATA-1KG",
                "name": "Tata Salt 1 kg",
                "brand": "Tata",
                "category": "salt",
                "pack_size": "1 kg",
                "unit": "kg",
                "aliases": ["namak", "tata namak"],
                "price_paise": 2800,
                "stock_qty": 20,
                "reserved_qty": 0,
                "is_active": True,
                "is_demo": True,
                "demo_label": "DEMO_DATA",
            },
            {
                "store_id": store_id,
                "sku": "RICE-BASMATI-5KG",
                "name": "Basmati Rice 5 kg",
                "brand": "Standard",
                "category": "rice",
                "pack_size": "5 kg",
                "unit": "kg",
                "aliases": ["chawal", "basmati chawal"],
                "price_paise": 48000,
                "stock_qty": 0,
                "reserved_qty": 0,
                "is_active": True,
                "is_demo": True,
                "demo_label": "DEMO_DATA",
            },
            {
                "store_id": store_id,
                "sku": "RICE-INDIAGATE-5KG",
                "name": "India Gate Basmati 5 kg",
                "brand": "India Gate",
                "category": "rice",
                "pack_size": "5 kg",
                "unit": "kg",
                "aliases": ["chawal", "india gate rice"],
                "price_paise": 52000,
                "stock_qty": 1,  # last unit for race tests!
                "reserved_qty": 0,
                "is_active": True,
                "is_demo": True,
                "demo_label": "DEMO_DATA",
            },
            {
                "store_id": other_store_id,
                "sku": "SECRET-OTHER-SKU",
                "name": "Other Store Exclusive Oil",
                "brand": "OtherBrand",
                "category": "oil",
                "price_paise": 9900,
                "stock_qty": 50,
                "reserved_qty": 0,
                "is_active": True,
                "is_demo": True,
                "demo_label": "DEMO_DATA",
            },
        ]
    )
    db["slots"].insert_many(
        [
            {
                "store_id": store_id,
                "slot_id": "S-OPEN-1",
                "label": "Today Evening",
                "slot_date": "2026-12-23",
                "window": "17:00-20:00",
                "capacity": 3,
                "booked_count": 0,
                "status": "open",
                "is_demo": True,
                "demo_label": "DEMO_DATA",
            },
            {
                "store_id": store_id,
                "slot_id": "S-LAST-SEAT",
                "label": "Tomorrow Morning",
                "slot_date": "2026-12-24",
                "window": "09:00-12:00",
                "capacity": 1,
                "booked_count": 0,
                "status": "open",
                "is_demo": True,
                "demo_label": "DEMO_DATA",
            },
            {
                "store_id": store_id,
                "slot_id": "S-FULL",
                "label": "Full Slot",
                "slot_date": "2026-12-24",
                "window": "17:00-20:00",
                "capacity": 2,
                "booked_count": 2,
                "status": "open",
                "is_demo": True,
                "demo_label": "DEMO_DATA",
            },
        ]
    )

    class _FakeKipps:
        def __init__(self) -> None:
            self.calls: list[dict] = []
            self.should_fail = False

        def update_contact_stage(self, **kwargs):
            self.calls.append(kwargs)
            if self.should_fail:
                raise RuntimeError("kipps 503 outage")
            return {"action": "updated", "stage": kwargs["stage"]}

    kipps = _FakeKipps()
    order_svc = OrderService(client=client, db_name=db_name, store_id=store_id, stage_sync=None)
    cfg = _make_settings(store_id)
    app = create_app(
        settings=cfg,
        dashboard_db=db,
        order_service=order_svc,
        kipps_client=kipps,
        ping_fn=lambda: True,
        api_rate_limit=200,
    )
    try:
        with TestClient(app) as http:
            yield http, db, store_id, other_store_id, kipps, now
    finally:
        for sid in (store_id, other_store_id):
            for col in ("products", "slots", "quotes", "orders", "customers"):
                db[col].delete_many({"store_id": sid})


def test_auth_required_and_validation_errors_on_all_2a_routes(api_ctx) -> None:
    http, *_ = api_ctx
    calls = [
        ("GET", "/api/slots", None),
        ("POST", "/api/products/search", {"query": "atta"}),
        ("POST", "/api/quotes", {"customer_phone": BUYER_A_RAW, "items": [{"sku": "ATTA-5KG", "qty": 1}]}),
        ("POST", "/api/quotes/confirm", {"quote_id": "QT-X", "customer_phone": BUYER_A_RAW, "slot_id": "S-OPEN-1"}),
    ]
    for method, path, payload in calls:
        r_miss = http.request(method, path, json=payload)
        assert r_miss.status_code == 401
        assert r_miss.json() == EXPECTED_401

        r_bad = http.request(method, path, json=payload, headers={"X-MunimAI-Api-Key": "nope"})
        assert r_bad.status_code == 401
        assert r_bad.json() == EXPECTED_401

    # Validation errors -> 422 envelope without echoing invalid phone.
    r_val_search = http.post("/api/products/search", json={"query": ""}, headers=AUTH)
    assert r_val_search.status_code == 422
    assert r_val_search.json()["ok"] is False

    r_val_phone = http.post(
        "/api/quotes",
        json={"customer_phone": "5123456789", "items": [{"sku": "ATTA-5KG", "qty": 1}]},
        headers=AUTH,
    )
    assert r_val_phone.status_code == 422
    assert "5123456789" not in r_val_phone.text


def test_products_search_hinglish_brand_alternatives_stock_tiers_and_isolation(api_ctx) -> None:
    http, *_ = api_ctx

    # Hinglish spelling "aata" matches Aashirvaad Atta without leaking exact stock count (8).
    r_atta = http.post("/api/products/search", json={"query": "aata"}, headers=AUTH)
    assert r_atta.status_code == 200
    b_atta = r_atta.json()
    assert b_atta["ok"] is True and b_atta["status"] == "available"
    assert b_atta["data"]["products"][0]["sku"] == "ATTA-5KG"
    assert b_atta["data"]["products"][0]["stock_status"] == "available"
    assert "stock_qty" not in r_atta.text
    _assert_no_secrets_or_full_phones(r_atta.text)

    # Brand search "Fortune" returns Fortune Oil + cheaper in-stock Cheaper Oil (low_stock) with diff.
    r_fort = http.post("/api/products/search", json={"query": "Fortune"}, headers=AUTH)
    b_fort = r_fort.json()
    assert b_fort["status"] == "available"
    assert b_fort["data"]["products"][0]["sku"] == "OIL-FORTUNE-1L"
    assert len(b_fort["data"]["alternatives"]) == 1
    alt = b_fort["data"]["alternatives"][0]
    assert alt["sku"] == "OIL-CHEAPER-1L"
    assert alt["stock_status"] == "low_stock"
    assert alt["price_diff_rupees"] == "Rs 20"

    # Generic "tel" is ambiguous between Fortune Oil and Cheaper Oil.
    r_amb = http.post("/api/products/search", json={"query": "tel"}, headers=AUTH)
    b_amb = r_amb.json()
    assert b_amb["status"] == "ambiguous"
    assert b_amb["next_action"] == "ask_clarifying_question"
    assert len(b_amb["data"]["products"]) == 2
    assert "SECRET-OTHER-SKU" not in r_amb.text

    # Out-of-stock "Basmati Rice 5 kg" offers India Gate Basmati 5 kg (low_stock).
    r_oos = http.post("/api/products/search", json={"query": "Basmati Rice 5 kg"}, headers=AUTH)
    b_oos = r_oos.json()
    assert b_oos["status"] == "alternative_available"
    assert b_oos["data"]["products"][0]["stock_status"] == "out_of_stock"
    assert b_oos["data"]["alternatives"][0]["sku"] == "RICE-INDIAGATE-5KG"

    # Hinglish "namak" -> Tata Salt 1 kg.
    r_salt = http.post("/api/products/search", json={"query": "namak"}, headers=AUTH)
    assert r_salt.json()["data"]["products"][0]["sku"] == "SALT-TATA-1KG"

    # Cross-store isolation: cannot see other store's exclusive SKU.
    r_iso = http.post("/api/products/search", json={"query": "OtherBrand"}, headers=AUTH)
    assert r_iso.json()["status"] == "not_found"


def test_list_open_slots_excludes_full_slots(api_ctx) -> None:
    http, *_ = api_ctx
    r = http.get("/api/slots", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["status"] == "available"
    slot_ids = [s["slot_id"] for s in body["data"]["slots"]]
    assert "S-OPEN-1" in slot_ids
    assert "S-LAST-SEAT" in slot_ids
    assert "S-FULL" not in slot_ids


def test_quote_confirm_foreign_duplicate_slot_override_and_crm_sync(api_ctx) -> None:
    http, db, store_id, _, kipps, _ = api_ctx

    # 1. Create quote WITHOUT slot -> confirm without slot returns slot_required.
    q_noslot = http.post(
        "/api/quotes",
        json={"customer_phone": BUYER_A_RAW, "items": [{"sku": "ATTA-5KG", "qty": 1}]},
        headers=AUTH,
    )
    assert q_noslot.status_code == 200
    qid = q_noslot.json()["data"]["quote"]["quote_id"]
    assert q_noslot.json()["status"] == "quote_created"
    assert q_noslot.json()["data"]["quote"]["total_rupees"] == "Rs 260"
    _assert_no_secrets_or_full_phones(q_noslot.text)

    r_noslot = http.post(
        "/api/quotes/confirm",
        json={"quote_id": qid, "customer_phone": BUYER_A_RAW},
        headers=AUTH,
    )
    assert r_noslot.json()["status"] == "slot_required"
    assert r_noslot.json()["ok"] is False

    # 2. Foreign customer trying to confirm Buyer A's quote -> not_your_quote (no details leaked).
    r_foreign = http.post(
        "/api/quotes/confirm",
        json={"quote_id": qid, "customer_phone": BUYER_B_RAW, "slot_id": "S-OPEN-1"},
        headers=AUTH,
    )
    assert r_foreign.json()["ok"] is False
    assert r_foreign.json()["status"] == "not_your_quote"
    assert r_foreign.json()["data"] == {}
    _assert_no_secrets_or_full_phones(r_foreign.text)

    # 3. Full slot rejected without creating order or deducting stock.
    r_full = http.post(
        "/api/quotes/confirm",
        json={"quote_id": qid, "customer_phone": BUYER_A_RAW, "slot_id": "S-FULL"},
        headers=AUTH,
    )
    assert r_full.json()["status"] == "slot_full"
    assert db["products"].find_one({"store_id": store_id, "sku": "ATTA-5KG"})["stock_qty"] == 8

    # Create fresh quote (since slot_full cancelled the previous quote with auto_requote=False).
    q2 = http.post(
        "/api/quotes",
        json={"customer_phone": BUYER_A_RAW, "items": [{"sku": "ATTA-5KG", "qty": 1}], "slot_id": "S-LAST-SEAT"},
        headers=AUTH,
    )
    qid2 = q2.json()["data"]["quote"]["quote_id"]

    # 4. Slot override (S-LAST-SEAT -> S-OPEN-1) + Kipps failure after commit -> order intact!
    kipps.should_fail = True
    r_ok = http.post(
        "/api/quotes/confirm",
        json={
            "quote_id": qid2,
            "customer_phone": BUYER_A_RAW,
            "slot_id": "S-OPEN-1",
            "idempotency_key": "idem-ov-1",
        },
        headers=AUTH,
    )
    b_ok = r_ok.json()
    assert b_ok["ok"] is True and b_ok["status"] == "confirmed"
    assert b_ok["data"]["order"]["slot_id"] == "S-OPEN-1"
    assert b_ok["data"]["crm_sync"] == "failed_non_blocking"
    assert "pending_retry" not in r_ok.text
    _assert_no_secrets_or_full_phones(r_ok.text)
    assert db["slots"].find_one({"store_id": store_id, "slot_id": "S-OPEN-1"})["booked_count"] == 1
    assert db["slots"].find_one({"store_id": store_id, "slot_id": "S-LAST-SEAT"})["booked_count"] == 0

    # 5. Duplicate confirmation -> already_confirmed, 1 order, 1 seat booked.
    r_dup = http.post(
        "/api/quotes/confirm",
        json={
            "quote_id": qid2,
            "customer_phone": BUYER_A_RAW,
            "slot_id": "S-OPEN-1",
            "idempotency_key": "idem-ov-1",
        },
        headers=AUTH,
    )
    b_dup = r_dup.json()
    assert b_dup["ok"] is True and b_dup["status"] == "already_confirmed"
    assert b_dup["data"]["order"]["order_id"] == b_ok["data"]["order"]["order_id"]
    assert db["orders"].count_documents({"store_id": store_id, "quote_id": qid2}) == 1
    assert db["slots"].find_one({"store_id": store_id, "slot_id": "S-OPEN-1"})["booked_count"] == 1


def test_expiry_and_price_change_with_no_auto_requote_and_crm_ok(api_ctx) -> None:
    http, db, store_id, _, kipps, now = api_ctx

    # Expired quote
    q_exp = http.post(
        "/api/quotes",
        json={"customer_phone": BUYER_A_RAW, "items": [{"sku": "SALT-TATA-1KG", "qty": 1}], "slot_id": "S-OPEN-1"},
        headers=AUTH,
    ).json()["data"]["quote"]["quote_id"]
    db["quotes"].update_one(
        {"store_id": store_id, "quote_id": q_exp},
        {"$set": {"expires_at": now - timedelta(minutes=5)}},
    )
    r_exp = http.post(
        "/api/quotes/confirm",
        json={"quote_id": q_exp, "customer_phone": BUYER_A_RAW},
        headers=AUTH,
    )
    assert r_exp.json()["status"] == "quote_expired"
    assert r_exp.json()["ok"] is False

    # Price change -> auto_requote=False (no new quote created!)
    quotes_before = db["quotes"].count_documents({"store_id": store_id})
    q_pc = http.post(
        "/api/quotes",
        json={"customer_phone": BUYER_A_RAW, "items": [{"sku": "SALT-TATA-1KG", "qty": 1}], "slot_id": "S-OPEN-1"},
        headers=AUTH,
    ).json()["data"]["quote"]["quote_id"]
    db["products"].update_one(
        {"store_id": store_id, "sku": "SALT-TATA-1KG"},
        {"$set": {"price_paise": 3200}},
    )
    r_pc = http.post(
        "/api/quotes/confirm",
        json={"quote_id": q_pc, "customer_phone": BUYER_A_RAW},
        headers=AUTH,
    )
    assert r_pc.json()["status"] == "price_changed"
    assert db["quotes"].count_documents({"store_id": store_id}) == quotes_before + 1

    # Fresh quote at new price succeeds with crm_sync='ok'.
    kipps.should_fail = False
    q_ok = http.post(
        "/api/quotes",
        json={"customer_phone": BUYER_A_RAW, "items": [{"sku": "SALT-TATA-1KG", "qty": 1}], "slot_id": "S-OPEN-1"},
        headers=AUTH,
    ).json()["data"]["quote"]["quote_id"]
    r_ok = http.post(
        "/api/quotes/confirm",
        json={"quote_id": q_ok, "customer_phone": BUYER_A_RAW},
        headers=AUTH,
    )
    assert r_ok.json()["ok"] is True and r_ok.json()["status"] == "confirmed"
    assert r_ok.json()["data"]["crm_sync"] == "ok"


def test_concurrent_last_unit_and_last_seat_race_via_api(api_ctx) -> None:
    http, db, store_id, *_ = api_ctx

    # Both buyers quote the LAST unit of RICE-INDIAGATE-5KG AND the LAST seat of S-LAST-SEAT!
    qa = http.post(
        "/api/quotes",
        json={"customer_phone": BUYER_A_RAW, "items": [{"sku": "RICE-INDIAGATE-5KG", "qty": 1}], "slot_id": "S-LAST-SEAT"},
        headers=AUTH,
    ).json()["data"]["quote"]["quote_id"]
    qb = http.post(
        "/api/quotes",
        json={"customer_phone": BUYER_B_RAW, "items": [{"sku": "RICE-INDIAGATE-5KG", "qty": 1}], "slot_id": "S-LAST-SEAT"},
        headers=AUTH,
    ).json()["data"]["quote"]["quote_id"]

    def _confirm(args):
        qid, phone, idem = args
        return http.post(
            "/api/quotes/confirm",
            json={"quote_id": qid, "customer_phone": phone, "idempotency_key": idem},
            headers=AUTH,
        ).json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                _confirm,
                [
                    (qa, BUYER_A_RAW, "race-api-a"),
                    (qb, BUYER_B_RAW, "race-api-b"),
                ],
            )
        )

    statuses = sorted(r["status"] for r in results)
    assert statuses[0] == "confirmed"
    assert statuses[1] in {"insufficient_stock", "slot_full"}
    assert db["orders"].count_documents({"store_id": store_id, "slot_id": "S-LAST-SEAT"}) == 1
    assert db["products"].find_one({"store_id": store_id, "sku": "RICE-INDIAGATE-5KG"})["stock_qty"] == 0
    assert db["slots"].find_one({"store_id": store_id, "slot_id": "S-LAST-SEAT"})["booked_count"] == 1


def test_concurrent_last_seat_only_race_via_api(api_ctx) -> None:
    http, db, store_id, *_ = api_ctx
    # Plenty of stock (ATTA-5KG=8), racing strictly for the LAST seat in S-LAST-SEAT (cap=1).
    qa = http.post(
        "/api/quotes",
        json={"customer_phone": BUYER_A_RAW, "items": [{"sku": "ATTA-5KG", "qty": 1}], "slot_id": "S-LAST-SEAT"},
        headers=AUTH,
    ).json()["data"]["quote"]["quote_id"]
    qb = http.post(
        "/api/quotes",
        json={"customer_phone": BUYER_B_RAW, "items": [{"sku": "ATTA-5KG", "qty": 1}], "slot_id": "S-LAST-SEAT"},
        headers=AUTH,
    ).json()["data"]["quote"]["quote_id"]

    def _confirm(args):
        qid, phone, idem = args
        return http.post(
            "/api/quotes/confirm",
            json={"quote_id": qid, "customer_phone": phone, "idempotency_key": idem},
            headers=AUTH,
        ).json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                _confirm,
                [
                    (qa, BUYER_A_RAW, "seat-race-a"),
                    (qb, BUYER_B_RAW, "seat-race-b"),
                ],
            )
        )

    statuses = sorted(r["status"] for r in results)
    assert statuses == ["confirmed", "slot_full"]
    assert db["slots"].find_one({"store_id": store_id, "slot_id": "S-LAST-SEAT"})["booked_count"] == 1
    assert db["products"].find_one({"store_id": store_id, "sku": "ATTA-5KG"})["stock_qty"] == 7


def test_create_single_quote_endpoint_end_to_end_and_validation(api_ctx) -> None:
    http, db, store_id, *_ = api_ctx

    # 1. Auth required (missing + wrong key).
    payload = {"customer_phone": BUYER_A_RAW, "sku": "ATTA-5KG", "qty": 2, "slot_id": "S-OPEN-1"}
    r_miss = http.post("/api/quotes/create-single", json=payload)
    assert r_miss.status_code == 401 and r_miss.json() == EXPECTED_401
    r_bad = http.post("/api/quotes/create-single", json=payload, headers={"X-MunimAI-Api-Key": "wrong"})
    assert r_bad.status_code == 401 and r_bad.json() == EXPECTED_401

    # 2. Success with slot + whitespace-padded SKU.
    r_ok = http.post(
        "/api/quotes/create-single",
        json={"customer_phone": BUYER_A_RAW, "sku": "  ATTA-5KG  ", "qty": 2, "slot_id": "  S-OPEN-1  "},
        headers=AUTH,
    )
    assert r_ok.status_code == 200
    b_ok = r_ok.json()
    assert b_ok["ok"] is True and b_ok["status"] == "quote_created"
    assert b_ok["data"]["quote"]["total_rupees"] == "Rs 520"
    assert b_ok["data"]["quote"]["items"][0]["sku"] == "ATTA-5KG"
    assert b_ok["data"]["quote"]["slot_id"] == "S-OPEN-1"
    assert b_ok["next_action"] == "ask_confirmation"
    _assert_no_secrets_or_full_phones(r_ok.text)
    qid = b_ok["data"]["quote"]["quote_id"]

    # 3. Confirm works via existing /api/quotes/confirm; foreign customer rejected.
    r_foreign = http.post(
        "/api/quotes/confirm",
        json={"quote_id": qid, "customer_phone": BUYER_B_RAW, "slot_id": "S-OPEN-1"},
        headers=AUTH,
    )
    assert r_foreign.json()["status"] == "not_your_quote"
    assert r_foreign.json()["data"] == {}

    r_conf = http.post(
        "/api/quotes/confirm",
        json={"quote_id": qid, "customer_phone": BUYER_A_RAW},
        headers=AUTH,
    )
    assert r_conf.json()["ok"] is True and r_conf.json()["status"] == "confirmed"
    assert r_conf.json()["data"]["order"]["total_rupees"] == "Rs 520"

    # 4. Omitted slot_id, empty string slot_id, and string qty coercion ("1").
    for slot_val in (None, "", "   "):
        body = {"customer_phone": BUYER_A_RAW, "sku": "SALT-TATA-1KG", "qty": "1"}
        if slot_val is not None:
            body["slot_id"] = slot_val
        r_ns = http.post("/api/quotes/create-single", json=body, headers=AUTH)
        assert r_ns.status_code == 200
        b_ns = r_ns.json()
        assert b_ns["ok"] is True and b_ns["status"] == "quote_created"
        assert b_ns["data"]["quote"]["slot_id"] is None
        assert b_ns["next_action"] == "ask_slot_preference"
        assert len(b_ns["data"]["available_slots"]) >= 1

    # 5. Out-of-stock, unknown SKU, full slot, and store isolation.
    r_oos = http.post(
        "/api/quotes/create-single",
        json={"customer_phone": BUYER_A_RAW, "sku": "RICE-BASMATI-5KG", "qty": 1, "slot_id": "S-OPEN-1"},
        headers=AUTH,
    )
    assert r_oos.json()["ok"] is False and r_oos.json()["status"] == "insufficient_stock"

    r_unk = http.post(
        "/api/quotes/create-single",
        json={"customer_phone": BUYER_A_RAW, "sku": "NO-SUCH-SKU", "qty": 1},
        headers=AUTH,
    )
    assert r_unk.json()["ok"] is False and r_unk.json()["status"] == "item_unavailable"

    r_full = http.post(
        "/api/quotes/create-single",
        json={"customer_phone": BUYER_A_RAW, "sku": "SALT-TATA-1KG", "qty": 1, "slot_id": "S-FULL"},
        headers=AUTH,
    )
    assert r_full.json()["ok"] is False and r_full.json()["status"] == "slot_full"

    r_iso = http.post(
        "/api/quotes/create-single",
        json={"customer_phone": BUYER_A_RAW, "sku": "SECRET-OTHER-SKU", "qty": 1},
        headers=AUTH,
    )
    assert r_iso.json()["ok"] is False and r_iso.json()["status"] == "item_unavailable"

    # 6. Validation errors (422) without echoing raw phone.
    bad_payloads = [
        {"customer_phone": "5123456789", "sku": "SALT-TATA-1KG", "qty": 1},
        {"customer_phone": BUYER_A_RAW, "sku": "   ", "qty": 1},
        {"customer_phone": BUYER_A_RAW, "sku": "SALT-TATA-1KG", "qty": 0},
        {"customer_phone": BUYER_A_RAW, "sku": "SALT-TATA-1KG", "qty": 501},
        {"customer_phone": BUYER_A_RAW, "sku": "SALT-TATA-1KG", "qty": 1, "price": 1},
    ]
    for bp in bad_payloads:
        r_val = http.post("/api/quotes/create-single", json=bp, headers=AUTH)
        assert r_val.status_code == 422
        assert r_val.json()["ok"] is False and r_val.json()["status"] == "validation_error"
        assert "5123456789" not in r_val.text
        _assert_no_secrets_or_full_phones(r_val.text)
