"""Live MongoDB Atlas integration tests for Lost Demand Ledger (Increment 3).

Strict safety guarantees:
  - Uses ONLY unique temporary `store_id`s per test (never touches `sharma-kirana-demo-001`).
  - Deletes ONLY documents belonging to those temporary `store_id`s during teardown.
  - Skips cleanly if `MONGODB_URI` is not configured.
  - Never prints or asserts on real secrets or phone numbers.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import threading
import uuid
from typing import Any, Iterator

import pytest
from fastapi.testclient import TestClient

from app.api_common import customer_id_from_phone
from app.config import get_settings
from app.db import create_mongo_client
from app.followups import FollowupScheduler
from app.lost_demand import LostDemandService
from app.main import _disabled_outbound_sender, create_app

API_KEY = "test-live-ld-api-key-0001"
HEADERS = {"X-MunimAI-Api-Key": API_KEY}
DEMO_STORE_ID = "sharma-kirana-demo-001"

_CLEANUP_COLS = (
    "products",
    "customers",
    "lost_demand",
    "reservations",
    "orders",
    "followups",
    "quotes",
    "slots",
    "events",
)


class _ManualClock:
    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        with self._lock:
            return self._now

    def advance(self, *, minutes: int = 0, hours: int = 0) -> datetime:
        with self._lock:
            self._now += timedelta(hours=hours, minutes=minutes)
            return self._now


@pytest.fixture()
def atlas_env() -> Iterator[tuple[Any, Any, str, str, list[str]]]:
    cfg = get_settings()
    if not cfg.mongodb_uri:
        pytest.skip("MONGODB_URI not configured; skipping live Atlas integration tests.")

    suffix = uuid.uuid4().hex[:10]
    store_a = f"test-ld-live-a-{suffix}"
    store_b = f"test-ld-live-b-{suffix}"
    assert store_a != DEMO_STORE_ID and store_b != DEMO_STORE_ID
    created_stores = [store_a, store_b]

    client = create_mongo_client(cfg.mongodb_uri)
    db = client[cfg.mongodb_db_name]
    try:
        yield client, db, store_a, store_b, created_stores
    finally:
        for col_name in _CLEANUP_COLS:
            db[col_name].delete_many({"store_id": {"$in": created_stores}})
        client.close()


def _seed_product(
    db: Any,
    *,
    store_id: str,
    sku: str = "RICE-TEST-5KG",
    name: str = "Test Basmati Rice 5 kg",
    price_paise: int = 48000,
    stock_qty: int = 0,
    reserved_qty: int = 0,
) -> None:
    now = datetime.now(timezone.utc)
    db["products"].insert_one(
        {
            "store_id": store_id,
            "sku": sku,
            "name": name,
            "brand": "TestBrand",
            "category": "rice",
            "price_paise": price_paise,
            "stock_qty": stock_qty,
            "reserved_qty": reserved_qty,
            "is_active": True,
            "is_demo": True,
            "demo_label": "LIVE_TEST_TEMP",
            "created_at": now,
            "updated_at": now,
        }
    )


def _seed_customer(
    db: Any,
    *,
    store_id: str,
    phone: str,
    opt_in_status: str = "opted_in",
) -> None:
    now = datetime.now(timezone.utc)
    db["customers"].insert_one(
        {
            "store_id": store_id,
            "phone_number": phone,
            "opt_in_status": opt_in_status,
            "last_inbound_at": now,
            "is_demo": True,
            "demo_label": "LIVE_TEST_TEMP",
            "created_at": now,
            "updated_at": now,
        }
    )


def _make_app(cfg: Any, db: Any, store_id: str, ld: LostDemandService, fu: FollowupScheduler) -> Any:
    test_cfg = replace(
        cfg,
        store_id=store_id,
        munimai_api_key=API_KEY,
        sniffer_enabled=False,
        mongodb_uri="",  # use injected services/db without creating extra client
    )
    return create_app(
        settings=test_cfg,
        event_store=object(),  # type: ignore[arg-type]
        ping_fn=lambda: True,
        dashboard_db=db,
        lost_demand_service=ld,
        followup_scheduler=fu,
        api_rate_limit=200,
    )


def test_live_concurrent_duplicate_lost_demand(atlas_env: Any) -> None:
    client, db, store_a, _store_b, _ = atlas_env
    cfg = get_settings()
    _seed_product(db, store_id=store_a, stock_qty=0)
    phone = "+919000000101"
    cid = customer_id_from_phone(store_a, phone)
    ld = LostDemandService(client=client, db_name=cfg.mongodb_db_name, store_id=store_a)

    barrier = threading.Barrier(5)

    def _worker(_: int) -> dict[str, Any]:
        barrier.wait(timeout=10)
        return ld.record_lost_demand(
            customer_id=cid,
            customer_phone=phone,
            sku="RICE-TEST-5KG",
            product_name="Test Basmati Rice 5 kg",
            qty=2,
            unit_price_paise=48000,
            reason="out_of_stock",
            recovery_trigger="restock",
            notify_consent="consented",
            require_consent=True,
            idempotency_key="live-conc-idem-1",
        )

    with ThreadPoolExecutor(max_workers=5) as ex:
        results = list(ex.map(_worker, range(5)))

    statuses = [r["status"] for r in results]
    assert statuses.count("recorded") == 1
    assert statuses.count("duplicate_ignored") == 4
    entry_ids = {r["entry"]["lost_demand_id"] for r in results}
    assert len(entry_ids) == 1
    assert db["lost_demand"].count_documents({"store_id": store_a, "idempotency_key": "live-conc-idem-1"}) == 1
    # Product-specific consent must not create a general marketing opt-in record.
    assert db["customers"].count_documents({"store_id": store_a, "phone_number": phone}) == 0


def test_live_cross_customer_idempotency_conflict_and_store_isolation(atlas_env: Any) -> None:
    client, db, store_a, store_b, _ = atlas_env
    cfg = get_settings()
    _seed_product(db, store_id=store_a, sku="RICE-TEST-5KG", stock_qty=0)
    _seed_product(db, store_id=store_b, sku="RICE-TEST-5KG", stock_qty=0)

    phone_1 = "+919000000201"
    phone_2 = "+919000000202"

    ld_a = LostDemandService(client=client, db_name=cfg.mongodb_db_name, store_id=store_a)
    fu_a = FollowupScheduler(client=client, db_name=cfg.mongodb_db_name, store_id=store_a, sender=_disabled_outbound_sender)
    ld_b = LostDemandService(client=client, db_name=cfg.mongodb_db_name, store_id=store_b)
    fu_b = FollowupScheduler(client=client, db_name=cfg.mongodb_db_name, store_id=store_b, sender=_disabled_outbound_sender)

    with TestClient(_make_app(cfg, db, store_a, ld_a, fu_a)) as tc_a:
        r1 = tc_a.post(
            "/api/lost-demand",
            headers=HEADERS,
            json={
                "customer_phone": phone_1,
                "sku": "RICE-TEST-5KG",
                "qty": 3,
                "reason": "out_of_stock",
                "recovery_trigger": "restock",
                "consented": True,
                "idempotency_key": "shared-idem-key",
            },
        )
        assert r1.status_code == 200
        j1 = r1.json()
        assert j1["ok"] is True and j1["status"] == "consent_confirmed"
        ld_id_a = j1["data"]["lost_demand"]["lost_demand_id"]
        assert j1["data"]["lost_demand"]["is_demo"] is True
        assert j1["data"]["lost_demand"]["demo_label"] == "LIVE_TEST_TEMP"

        # Different customer in SAME store with same idempotency_key -> HTTP 409, zero leakage.
        r2 = tc_a.post(
            "/api/lost-demand",
            headers=HEADERS,
            json={
                "customer_phone": phone_2,
                "sku": "RICE-TEST-5KG",
                "qty": 1,
                "reason": "out_of_stock",
                "recovery_trigger": "restock",
                "consented": True,
                "idempotency_key": "shared-idem-key",
            },
        )
        assert r2.status_code == 409
        j2 = r2.json()
        assert j2["ok"] is False and j2["status"] == "idempotency_conflict"
        raw = r2.text
        assert phone_1 not in raw
        assert "RICE-TEST-5KG" not in raw
        assert ld_id_a not in raw

        # Declining consent works; fresh_explicit_consent is rejected at HTTP 422.
        r_dec = tc_a.post(
            "/api/lost-demand/consent",
            headers=HEADERS,
            json={"lost_demand_id": ld_id_a, "customer_phone": phone_1, "consented": False},
        )
        assert r_dec.status_code == 200 and r_dec.json()["data"]["notify_consent"] == "declined"

        r_abuse = tc_a.post(
            "/api/lost-demand/consent",
            headers=HEADERS,
            json={
                "lost_demand_id": ld_id_a,
                "customer_phone": phone_1,
                "consented": True,
                "fresh_explicit_consent": True,
            },
        )
        assert r_abuse.status_code == 422
        row_after = db["lost_demand"].find_one({"store_id": store_a, "lost_demand_id": ld_id_a})
        assert row_after["notify_consent"] == "declined"

    # Store B can independently use the exact same idempotency_key & cannot touch Store A's entry.
    with TestClient(_make_app(cfg, db, store_b, ld_b, fu_b)) as tc_b:
        rb = tc_b.post(
            "/api/lost-demand",
            headers=HEADERS,
            json={
                "customer_phone": phone_2,
                "sku": "RICE-TEST-5KG",
                "qty": 1,
                "reason": "out_of_stock",
                "recovery_trigger": "restock",
                "consented": True,
                "idempotency_key": "shared-idem-key",
            },
        )
        assert rb.status_code == 200 and rb.json()["status"] == "consent_confirmed"

        rb_cross = tc_b.post(
            "/api/lost-demand/consent",
            headers=HEADERS,
            json={"lost_demand_id": ld_id_a, "customer_phone": phone_1, "consented": False},
        )
        assert rb_cross.status_code == 200
        assert rb_cross.json()["ok"] is False and rb_cross.json()["status"] == "not_found"


def test_live_stop_vs_confirm_reservation_race_and_invariants(atlas_env: Any) -> None:
    client, db, store_a, _store_b, _ = atlas_env
    cfg = get_settings()

    # Run 3 independent race rounds inside store_a with distinct SKUs & customers.
    for i in range(3):
        sku = f"RACE-SKU-{i}"
        phone = f"+91900000030{i}"
        cid = customer_id_from_phone(store_a, phone)
        _seed_product(db, store_id=store_a, sku=sku, name=f"Race Item {i}", price_paise=25000, stock_qty=0)
        _seed_customer(db, store_id=store_a, phone=phone, opt_in_status="opted_in")

        clock = _ManualClock()
        ld = LostDemandService(client=client, db_name=cfg.mongodb_db_name, store_id=store_a, clock=clock)
        fu = FollowupScheduler(client=client, db_name=cfg.mongodb_db_name, store_id=store_a, sender=_disabled_outbound_sender, clock=clock)

        ld.record_lost_demand(
            customer_id=cid,
            customer_phone=phone,
            sku=sku,
            product_name=f"Race Item {i}",
            qty=1,
            unit_price_paise=25000,
            reason="out_of_stock",
            recovery_trigger="restock",
            notify_consent="consented",
            require_consent=True,
        )
        alloc = ld.restock_and_allocate(sku=sku, added_qty=1)
        assert len(alloc["reserved"]) == 1
        res_id = alloc["reserved"][0]["reservation_id"]

        barrier = threading.Barrier(2)

        def _do_stop() -> dict[str, Any]:
            barrier.wait(timeout=10)
            return fu.handle_stop(customer_phone=phone)

        def _do_confirm() -> dict[str, Any]:
            barrier.wait(timeout=10)
            return ld.confirm_reservation(
                reservation_id=res_id,
                customer_id=cid,
                idempotency_key=f"race-confirm-{i}",
            )

        with ThreadPoolExecutor(max_workers=2) as ex:
            f_stop = ex.submit(_do_stop)
            f_conf = ex.submit(_do_confirm)
            stop_res = f_stop.result(timeout=20)
            conf_res = f_conf.result(timeout=20)

        assert stop_res["status"] == "opted_out"
        prod = db["products"].find_one({"store_id": store_a, "sku": sku})
        res_doc = db["reservations"].find_one({"store_id": store_a, "reservation_id": res_id})
        order_count = db["orders"].count_documents({"store_id": store_a, "reservation_id": res_id})
        cust = db["customers"].find_one({"store_id": store_a, "phone_number": phone})

        # Global STOP must always persist.
        assert cust["opt_in_status"] == "opted_out"
        # Stock invariants must ALWAYS hold.
        assert prod["stock_qty"] >= 0
        assert prod["reserved_qty"] >= 0
        assert prod["reserved_qty"] <= prod["stock_qty"]

        # Exactly one outcome: EITHER order committed OR reservation released (never both!).
        if conf_res["status"] == "confirmed":
            assert order_count == 1
            assert res_doc["status"] == "committed"
            assert prod["stock_qty"] == 0 and prod["reserved_qty"] == 0
            assert stop_res["released_reservations"] == 0
        else:
            assert conf_res["status"] in {"customer_opted_out", "reservation_expired"}
            assert order_count == 0
            assert res_doc["status"] == "released"
            assert prod["stock_qty"] == 1 and prod["reserved_qty"] == 0
            assert stop_res["released_reservations"] == 1


def test_live_reservation_expiry_handover_and_invariants(atlas_env: Any) -> None:
    client, db, store_a, _store_b, _ = atlas_env
    cfg = get_settings()
    sku = "EXP-RICE-5KG"
    phone_1 = "+919000000401"
    phone_2 = "+919000000402"
    cid_1 = customer_id_from_phone(store_a, phone_1)
    cid_2 = customer_id_from_phone(store_a, phone_2)

    _seed_product(db, store_id=store_a, sku=sku, name="Expiry Basmati", price_paise=50000, stock_qty=0)
    _seed_customer(db, store_id=store_a, phone=phone_1, opt_in_status="opted_in")
    _seed_customer(db, store_id=store_a, phone=phone_2, opt_in_status="opted_in")

    clock = _ManualClock()
    ld = LostDemandService(client=client, db_name=cfg.mongodb_db_name, store_id=store_a, clock=clock)

    ld1 = ld.record_lost_demand(
        customer_id=cid_1, customer_phone=phone_1, sku=sku, product_name="Expiry Basmati",
        qty=1, unit_price_paise=50000, reason="out_of_stock", recovery_trigger="restock",
        notify_consent="consented", require_consent=True,
    )["entry"]
    clock.advance(minutes=1)
    ld2 = ld.record_lost_demand(
        customer_id=cid_2, customer_phone=phone_2, sku=sku, product_name="Expiry Basmati",
        qty=1, unit_price_paise=50000, reason="out_of_stock", recovery_trigger="restock",
        notify_consent="consented", require_consent=True,
    )["entry"]

    alloc = ld.restock_and_allocate(sku=sku, added_qty=1)
    assert [r["customer_id"] for r in alloc["reserved"]] == [cid_1]
    assert [w["customer_id"] for w in alloc["still_waiting"]] == [cid_2]
    res_1 = alloc["reserved"][0]["reservation_id"]

    # Advance past 2-hour TTL -> C1 expires, unit hands over FIFO to C2.
    clock.advance(minutes=121)
    exp = ld.expire_and_handover_reservations(sku=sku)
    assert exp["expired_reservation_ids"] == [res_1]
    assert [h["customer_id"] for h in exp["handed_over"]] == [cid_2]
    res_2 = exp["handed_over"][0]["reservation_id"]

    prod = db["products"].find_one({"store_id": store_a, "sku": sku})
    assert prod["stock_qty"] == 1 and prod["reserved_qty"] == 1
    assert db["lost_demand"].find_one({"store_id": store_a, "lost_demand_id": ld1["lost_demand_id"]})["status"] == "dismissed"
    assert db["lost_demand"].find_one({"store_id": store_a, "lost_demand_id": ld2["lost_demand_id"]})["status"] == "reserved"

    # C1 cannot confirm the expired reservation.
    c1_try = ld.confirm_reservation(reservation_id=res_1, customer_id=cid_1, idempotency_key="exp-c1-try")
    assert c1_try["status"] == "reservation_expired" and c1_try["created"] is False

    # C2 confirms -> stock_qty=0, reserved_qty=0, recovered revenue exact.
    c2_ok = ld.confirm_reservation(reservation_id=res_2, customer_id=cid_2, idempotency_key="exp-c2-ok")
    assert c2_ok["status"] == "confirmed" and c2_ok["created"] is True
    # Repeating C2 confirmation is idempotent.
    c2_dup = ld.confirm_reservation(reservation_id=res_2, customer_id=cid_2, idempotency_key="exp-c2-ok")
    assert c2_dup["status"] == "duplicate_ignored" and c2_dup["created"] is False

    prod_after = db["products"].find_one({"store_id": store_a, "sku": sku})
    assert prod_after["stock_qty"] == 0 and prod_after["reserved_qty"] == 0
    assert ld.get_recovered_revenue_paise() == 50000


def test_live_stop_transaction_atomicity_and_tx_abort_rollback(atlas_env: Any) -> None:
    client, db, store_a, _store_b, _ = atlas_env
    cfg = get_settings()
    sku = "STOP-TX-SKU"
    phone = "+919000000501"
    cid = customer_id_from_phone(store_a, phone)
    clock = _ManualClock()

    _seed_product(db, store_id=store_a, sku=sku, name="Stop TX Item", price_paise=30000, stock_qty=0)
    _seed_customer(db, store_id=store_a, phone=phone, opt_in_status="opted_in")

    ld = LostDemandService(client=client, db_name=cfg.mongodb_db_name, store_id=store_a, clock=clock)
    fu = FollowupScheduler(client=client, db_name=cfg.mongodb_db_name, store_id=store_a, sender=_disabled_outbound_sender, clock=clock)

    # Transaction abort on non-existent SKU leaves DB unchanged.
    missing = ld.restock_and_allocate(sku="NO-SUCH-SKU", added_qty=5)
    assert missing["status"] == "product_not_found"
    assert db["reservations"].count_documents({"store_id": store_a}) == 0

    # Create 1 held reservation, 1 open demand, and 1 pending followup for customer.
    ld.record_lost_demand(
        customer_id=cid, customer_phone=phone, sku=sku, product_name="Stop TX Item",
        qty=1, unit_price_paise=30000, reason="out_of_stock", recovery_trigger="restock",
        notify_consent="consented", require_consent=True,
    )
    ld.restock_and_allocate(sku=sku, added_qty=1)
    ld.record_lost_demand(
        customer_id=cid, customer_phone=phone, sku=sku, product_name="Stop TX Item",
        qty=1, unit_price_paise=30000, reason="out_of_stock", recovery_trigger="restock",
        notify_consent="consented", require_consent=True,
    )
    fu.schedule_followup(
        customer_id=cid, customer_phone=phone, followup_type="back_in_stock",
        message="Back in stock", scheduled_at=clock(),
    )

    with TestClient(_make_app(cfg, db, store_a, ld, fu)) as tc:
        s1 = tc.post("/api/customers/stop", headers=HEADERS, json={"customer_phone": phone})
        assert s1.status_code == 200
        d1 = s1.json()["data"]
        assert d1["cancelled_followups"] == 1
        assert d1["lost_demand_declined"] == 1
        assert d1["released_reservations"] == 1
        assert db["products"].find_one({"store_id": store_a, "sku": sku})["reserved_qty"] == 0

        # Idempotent repeat STOP.
        s2 = tc.post("/api/customers/stop", headers=HEADERS, json={"customer_phone": phone})
        assert s2.status_code == 200
        d2 = s2.json()["data"]
        assert d2["cancelled_followups"] == 0
        assert d2["lost_demand_declined"] == 0
        assert d2["released_reservations"] == 0

        # New consented lost demand rejected after STOP.
        post_stop = tc.post(
            "/api/lost-demand",
            headers=HEADERS,
            json={
                "customer_phone": phone,
                "sku": sku,
                "qty": 1,
                "reason": "out_of_stock",
                "recovery_trigger": "restock",
                "consented": True,
            },
        )
        assert post_stop.status_code == 200
        assert post_stop.json()["ok"] is False
        assert post_stop.json()["status"] == "customer_opted_out"

