"""Live MongoDB Atlas tests for Lost Demand Ledger, FIFO restock, expiry/handover,
and concurrent confirmation safety (zero overselling).
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import uuid

import pytest

from app.config import get_settings
from app.db import create_mongo_client
from app.indexes import setup_collections_and_indexes
from app.lost_demand import LostDemandService


class _FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now = self.now + timedelta(**kwargs)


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
def ld_ctx(_atlas):
    client, db, db_name = _atlas
    store_id = f"test-ld-{uuid.uuid4().hex[:8]}"
    clock = _FakeClock(datetime(2026, 12, 23, 6, 0, 0, tzinfo=timezone.utc))
    svc = LostDemandService(client=client, db_name=db_name, store_id=store_id, clock=clock)
    try:
        yield db, store_id, svc, clock
    finally:
        for col in ("products", "lost_demand", "reservations", "orders"):
            db[col].delete_many({"store_id": store_id})


def _seed_oos_product(db, store_id: str, sku: str = "RICE-5KG", price_paise: int = 55000) -> None:
    db["products"].insert_one(
        {
            "store_id": store_id,
            "sku": sku,
            "name": "India Gate Basmati 5 kg",
            "price_paise": price_paise,
            "stock_qty": 0,
            "reserved_qty": 0,
            "is_active": True,
            "is_demo": True,
            "demo_label": "DEMO_DATA",
        }
    )


def test_partial_restock_five_waiting_three_arrive_and_consent_gate(ld_ctx) -> None:
    db, store_id, svc, clock = ld_ctx
    _seed_oos_product(db, store_id)

    # One declined customer must NOT receive allocation or notification.
    declined = svc.record_lost_demand(
        customer_id="cust-declined",
        customer_phone="+919999900000",
        sku="RICE-5KG",
        product_name="India Gate Basmati 5 kg",
        qty=1,
        unit_price_paise=55000,
        reason="out_of_stock",
        recovery_trigger="restock",
    )
    svc.set_notify_consent(
        lost_demand_id=declined["entry"]["lost_demand_id"],
        customer_id="cust-declined",
        consented=False,
    )
    clock.advance(seconds=1)

    # Five consenting customers join FIFO.
    entries = []
    for i in range(1, 6):
        rec = svc.record_lost_demand(
            customer_id=f"c{i}",
            customer_phone=f"+91999990001{i}",
            sku="RICE-5KG",
            product_name="India Gate Basmati 5 kg",
            qty=1,
            unit_price_paise=55000,
            reason="out_of_stock",
            recovery_trigger="restock",
        )
        svc.set_notify_consent(
            lost_demand_id=rec["entry"]["lost_demand_id"],
            customer_id=f"c{i}",
            consented=True,
        )
        entries.append(rec["entry"])
        clock.advance(seconds=1)

    res = svc.restock_and_allocate(sku="RICE-5KG", added_qty=3)
    assert res["status"] == "allocated"
    assert res["stock_qty"] == 3
    assert res["reserved_qty"] == 3
    assert [n["customer_id"] for n in res["reserved"]] == ["c1", "c2", "c3"]
    assert [n["customer_id"] for n in res["still_waiting"]] == ["c4", "c5"]
    assert all("available nahi hai" in n["message"] for n in res["still_waiting"])

    # Recovered revenue must STILL be 0 until an order is created!
    assert svc.get_recovered_revenue_paise() == 0

    # c4 & c5 remain open in lost_demand; declined customer stays untouched.
    assert db["lost_demand"].find_one({"store_id": store_id, "customer_id": "c4"})["status"] == "open"
    assert db["lost_demand"].find_one({"store_id": store_id, "customer_id": "c5"})["status"] == "open"
    assert db["lost_demand"].find_one({"store_id": store_id, "customer_id": "cust-declined"})["status"] == "open"


def test_expiry_after_two_hours_and_fifo_handover(ld_ctx) -> None:
    db, store_id, svc, clock = ld_ctx
    _seed_oos_product(db, store_id)

    for i in range(1, 6):
        rec = svc.record_lost_demand(
            customer_id=f"h{i}",
            customer_phone=f"+91999990002{i}",
            sku="RICE-5KG",
            product_name="India Gate Basmati 5 kg",
            qty=1,
            unit_price_paise=55000,
            reason="out_of_stock",
            recovery_trigger="restock",
            notify_consent="consented",
        )
        clock.advance(seconds=1)

    alloc = svc.restock_and_allocate(sku="RICE-5KG", added_qty=3)
    assert [n["customer_id"] for n in alloc["reserved"]] == ["h1", "h2", "h3"]

    # Expire h1's reservation only (advance just past 2h after setting h2/h3 later).
    h1_res_id = alloc["reserved"][0]["reservation_id"]
    h2_res_id = alloc["reserved"][1]["reservation_id"]
    h3_res_id = alloc["reserved"][2]["reservation_id"]

    db["reservations"].update_many(
        {"store_id": store_id, "reservation_id": {"$in": [h2_res_id, h3_res_id]}},
        {"$set": {"expires_at": clock.now + timedelta(hours=3)}},
    )
    clock.advance(hours=2, minutes=1)

    hand = svc.expire_and_handover_reservations(sku="RICE-5KG")
    assert hand["expired_reservation_ids"] == [h1_res_id]
    assert [n["customer_id"] for n in hand["handed_over"]] == ["h4"]
    assert [n["customer_id"] for n in hand["still_waiting"]] == ["h5"]

    prod = db["products"].find_one({"store_id": store_id, "sku": "RICE-5KG"})
    assert prod["stock_qty"] == 3
    assert prod["reserved_qty"] == 3

    # h1 cannot confirm expired reservation.
    bad = svc.confirm_reservation(reservation_id=h1_res_id, customer_id="h1", idempotency_key="h1-late")
    assert bad["status"] == "reservation_expired"

    # h4 confirms and ONLY NOW recovered revenue counts (Rs 550 = 55000 paise).
    h4_res_id = hand["handed_over"][0]["reservation_id"]
    ok = svc.confirm_reservation(reservation_id=h4_res_id, customer_id="h4", idempotency_key="h4-ok")
    assert ok["status"] == "confirmed"
    assert svc.get_recovered_revenue_paise() == 55000


def test_no_overselling_under_concurrent_confirmations(ld_ctx) -> None:
    db, store_id, svc, clock = ld_ctx
    _seed_oos_product(db, store_id)

    for i in range(1, 5):
        svc.record_lost_demand(
            customer_id=f"p{i}",
            customer_phone=f"+91999990003{i}",
            sku="RICE-5KG",
            product_name="India Gate Basmati 5 kg",
            qty=1,
            unit_price_paise=55000,
            reason="out_of_stock",
            recovery_trigger="restock",
            notify_consent="consented",
        )
        clock.advance(seconds=1)

    alloc = svc.restock_and_allocate(sku="RICE-5KG", added_qty=2)
    assert len(alloc["reserved"]) == 2
    r1 = alloc["reserved"][0]
    r2 = alloc["reserved"][1]

    # Race: two concurrent confirmations for r1 (same customer retrying) + r2 confirmation.
    tasks = [
        (r1["reservation_id"], r1["customer_id"], "idem-r1"),
        (r1["reservation_id"], r1["customer_id"], "idem-r1-retry"),
        (r2["reservation_id"], r2["customer_id"], "idem-r2"),
    ]
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(
            pool.map(
                lambda t: svc.confirm_reservation(
                    reservation_id=t[0], customer_id=t[1], idempotency_key=t[2]
                ),
                tasks,
            )
        )

    confirmed = [r for r in results if r["status"] == "confirmed"]
    duplicates = [r for r in results if r["status"] == "duplicate_ignored"]
    assert len(confirmed) == 2
    assert len(duplicates) == 1
    assert db["orders"].count_documents({"store_id": store_id}) == 2

    prod = db["products"].find_one({"store_id": store_id, "sku": "RICE-5KG"})
    assert prod["stock_qty"] == 0
    assert prod["reserved_qty"] == 0
    assert svc.get_recovered_revenue_paise() == 110000

