"""Live MongoDB Atlas ACID transaction tests for Quotes & Orders.

Uses an isolated temporary store_id and cleans up all test records in teardown.
Covers all acceptance criteria:
  1. Duplicate webhook (same idempotency key and same quote replay)
  2. Two concurrent buyers racing for the last unit (never negative)
  3. Full delivery slot (aborts cleanly, no stock deducted, offers alt slot)
  4. Expired quote (aborts cleanly, marks expired, re-quotes)
  5. Price change after quote (aborts cleanly, no stock/slot mutation, re-quotes)
  6. Multiple active quotes on "Haan" (asks which quote)
  7. Kipps contact stage progression: 'quoted' -> 'ordered' -> 'won' ONLY on fulfillment
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import uuid

import pytest

from app.config import get_settings
from app.db import create_mongo_client
from app.indexes import setup_collections_and_indexes
from app.orders import OrderService


@pytest.fixture(scope="module")
def _atlas_setup():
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
def live_ctx(_atlas_setup):
    client, db, db_name = _atlas_setup
    store_id = f"test-tx-{uuid.uuid4().hex[:8]}"
    stage_events: list[tuple[str, str, dict]] = []

    def sync_stage(phone: str, stage: str, meta: dict) -> None:
        stage_events.append((phone, stage, meta))

    svc = OrderService(
        client=client,
        db_name=db_name,
        store_id=store_id,
        stage_sync=sync_stage,
    )
    try:
        yield client, db, store_id, svc, stage_events
    finally:
        for col_name in ("products", "customers", "quotes", "orders", "slots"):
            db[col_name].delete_many({"store_id": store_id})


def _seed_product(db, store_id: str, sku: str, price_paise: int, stock_qty: int) -> None:
    db["products"].insert_one(
        {
            "store_id": store_id,
            "sku": sku,
            "name": f"Demo {sku}",
            "price_paise": price_paise,
            "stock_qty": stock_qty,
            "reserved_qty": 0,
            "is_active": True,
            "is_demo": True,
            "demo_label": "DEMO_DATA",
        }
    )


def _seed_slot(db, store_id: str, slot_id: str, capacity: int, booked_count: int = 0) -> None:
    db["slots"].insert_one(
        {
            "store_id": store_id,
            "slot_id": slot_id,
            "slot_date": "2026-12-23",
            "capacity": capacity,
            "booked_count": booked_count,
            "status": "open",
            "is_demo": True,
            "demo_label": "DEMO_DATA",
        }
    )


def test_duplicate_webhook_and_stage_progression(live_ctx) -> None:
    _, db, store_id, svc, stage_events = live_ctx
    _seed_product(db, store_id, "OIL-1L", price_paise=15000, stock_qty=5)
    _seed_slot(db, store_id, "S-18", capacity=2, booked_count=0)

    q_res = svc.create_quote(
        customer_id="cust-1",
        customer_phone="+919999900011",
        items_request=[{"sku": "OIL-1L", "qty": 2}],
        slot_id="S-18",
        is_demo=True,
    )
    assert q_res["status"] == "quoted"
    assert q_res["quote"]["total_paise"] == 30000

    # Duplicate webhook replay with identical idempotency_key.
    c1 = svc.confirm_quote(customer_id="cust-1", idempotency_key="wh-evt-1")
    c2 = svc.confirm_quote(customer_id="cust-1", idempotency_key="wh-evt-1")
    # Different webhook key trying to confirm the same quote again.
    c3 = svc.confirm_quote(
        customer_id="cust-1",
        quote_id=q_res["quote"]["quote_id"],
        idempotency_key="wh-evt-2",
    )

    assert c1["status"] == "confirmed" and c1["created"] is True
    assert c2["status"] == "duplicate_ignored" and c2["created"] is False
    assert c3["status"] == "duplicate_ignored" and c3["created"] is False
    assert c1["order"]["order_id"] == c2["order"]["order_id"] == c3["order"]["order_id"]

    # Stock deducted once, slot booked once, exactly 1 order.
    assert db["orders"].count_documents({"store_id": store_id}) == 1
    assert db["products"].find_one({"store_id": store_id, "sku": "OIL-1L"})["stock_qty"] == 3
    assert db["slots"].find_one({"store_id": store_id, "slot_id": "S-18"})["booked_count"] == 1

    # Stage must NOT be 'won' before fulfillment!
    assert [s for _, s, _ in stage_events] == ["quoted", "ordered"]

    f_res = svc.fulfill_order(order_id=c1["order"]["order_id"])
    assert f_res["status"] == "fulfilled"
    assert [s for _, s, _ in stage_events] == ["quoted", "ordered", "won"]


def test_two_buyers_race_for_last_unit(live_ctx) -> None:
    _, db, store_id, svc, _ = live_ctx
    _seed_product(db, store_id, "RICE-5KG", price_paise=55000, stock_qty=1)

    q1 = svc.create_quote(customer_id="buyer-a", items_request=[{"sku": "RICE-5KG", "qty": 1}])
    q2 = svc.create_quote(customer_id="buyer-b", items_request=[{"sku": "RICE-5KG", "qty": 1}])
    assert q1["status"] == "quoted" and q2["status"] == "quoted"

    def _buy(args):
        cust, key = args
        return svc.confirm_quote(customer_id=cust, idempotency_key=key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_buy, [("buyer-a", "race-a"), ("buyer-b", "race-b")]))

    statuses = sorted(r["status"] for r in results)
    assert statuses == ["confirmed", "insufficient_stock"]
    assert db["orders"].count_documents({"store_id": store_id}) == 1
    prod = db["products"].find_one({"store_id": store_id, "sku": "RICE-5KG"})
    assert prod["stock_qty"] == 0


def test_full_slot_aborts_without_deducting_stock_and_requotes(live_ctx) -> None:
    _, db, store_id, svc, _ = live_ctx
    _seed_product(db, store_id, "ATTA-5KG", price_paise=26000, stock_qty=5)
    _seed_slot(db, store_id, "S-FULL", capacity=1, booked_count=0)
    _seed_slot(db, store_id, "S-ALT", capacity=2, booked_count=0)

    q_res = svc.create_quote(
        customer_id="cust-slot",
        items_request=[{"sku": "ATTA-5KG", "qty": 1}],
        slot_id="S-FULL",
    )
    assert q_res["status"] == "quoted"

    # Slot fills up between quote and confirmation.
    db["slots"].update_one(
        {"store_id": store_id, "slot_id": "S-FULL"},
        {"$set": {"booked_count": 1}},
    )

    c_res = svc.confirm_quote(customer_id="cust-slot", idempotency_key="slot-evt-1")
    assert c_res["status"] == "slot_full"
    assert c_res["created"] is False
    assert c_res["re_quote"] is not None
    assert c_res["re_quote"]["slot_id"] == "S-ALT"
    assert "S-FULL" in c_res["message"]
    # Stock must NOT have been deducted!
    assert db["products"].find_one({"store_id": store_id, "sku": "ATTA-5KG"})["stock_qty"] == 5
    assert db["orders"].count_documents({"store_id": store_id}) == 0


def test_expired_quote_rejected_and_requoted(live_ctx) -> None:
    _, db, store_id, svc, _ = live_ctx
    _seed_product(db, store_id, "SUGAR-1KG", price_paise=4800, stock_qty=10)

    q_res = svc.create_quote(
        customer_id="cust-exp",
        items_request=[{"sku": "SUGAR-1KG", "qty": 2}],
    )
    qid = q_res["quote"]["quote_id"]
    past = datetime.now(timezone.utc) - timedelta(minutes=5)
    db["quotes"].update_one(
        {"store_id": store_id, "quote_id": qid},
        {"$set": {"expires_at": past}},
    )

    c_res = svc.confirm_quote(customer_id="cust-exp", idempotency_key="exp-evt-1")
    assert c_res["status"] == "quote_expired"
    assert c_res["created"] is False
    assert c_res["re_quote"] is not None
    assert c_res["re_quote"]["quote_id"] != qid
    assert db["quotes"].find_one({"store_id": store_id, "quote_id": qid})["status"] == "expired"
    assert db["products"].find_one({"store_id": store_id, "sku": "SUGAR-1KG"})["stock_qty"] == 10
    assert db["orders"].count_documents({"store_id": store_id}) == 0


def test_price_change_aborts_and_requotes_at_new_price(live_ctx) -> None:
    _, db, store_id, svc, _ = live_ctx
    _seed_product(db, store_id, "DAL-1KG", price_paise=12000, stock_qty=5)

    q_res = svc.create_quote(
        customer_id="cust-price",
        items_request=[{"sku": "DAL-1KG", "qty": 2}],
    )
    assert q_res["quote"]["total_paise"] == 24000

    # Price increases between quote and confirmation.
    db["products"].update_one(
        {"store_id": store_id, "sku": "DAL-1KG"},
        {"$set": {"price_paise": 13500}},
    )

    c_res = svc.confirm_quote(customer_id="cust-price", idempotency_key="price-evt-1")
    assert c_res["status"] == "price_changed"
    assert c_res["created"] is False
    assert c_res["changes"][0]["old_price_paise"] == 12000
    assert c_res["changes"][0]["new_price_paise"] == 13500
    assert c_res["re_quote"] is not None
    assert c_res["re_quote"]["total_paise"] == 27000
    assert db["products"].find_one({"store_id": store_id, "sku": "DAL-1KG"})["stock_qty"] == 5
    assert db["orders"].count_documents({"store_id": store_id}) == 0


def test_haan_with_multiple_active_quotes_asks_which(live_ctx) -> None:
    _, db, store_id, svc, _ = live_ctx
    _seed_product(db, store_id, "SALT-1KG", price_paise=2800, stock_qty=10)

    q1 = svc.create_quote(customer_id="cust-amb", items_request=[{"sku": "SALT-1KG", "qty": 1}])
    q2 = svc.create_quote(customer_id="cust-amb", items_request=[{"sku": "SALT-1KG", "qty": 3}])
    assert q1["status"] == "quoted" and q2["status"] == "quoted"

    c_res = svc.confirm_quote(customer_id="cust-amb", idempotency_key="amb-evt-1")
    assert c_res["status"] == "ambiguous_quote"
    assert c_res["created"] is False
    assert q1["quote"]["quote_id"] in c_res["message"]
    assert q2["quote"]["quote_id"] in c_res["message"]
    assert db["orders"].count_documents({"store_id": store_id}) == 0

