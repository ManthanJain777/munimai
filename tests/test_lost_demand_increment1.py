"""Focused in-memory tests for Lost Demand Ledger Increment 1 (zero Atlas writes).

Covers:
  - Unique partial idempotency index defined on lost_demand
  - require_consent=True blocks pending/declined inserts (0 writes)
  - Idempotency deduplication (pre-check + DuplicateKeyError race handling)
  - Product-specific lost-demand consent does NOT touch customers.opt_in_status
  - Demo metadata propagation from product doc + custom label preservation
  - Globally opted-out customer skipped during FIFO restock allocation
  - STOP cancels follow-ups, declines open lost_demand, safely releases held
    reservations (never negative), and is idempotent on repeat
  - FollowupScheduler sanitizes secrets/URIs before storing last_error
  - get_reservation_owner_id() enforces store_id isolation and returns only customer_id
"""

from datetime import datetime, timezone
from typing import Any

import pytest
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.catalog import get_reservation_owner_id
from app.followups import FollowupScheduler
from app.indexes import COLLECTION_SPECS
from app.lost_demand import LostDemandService


def _matches(doc: dict[str, Any], flt: dict[str, Any]) -> bool:
    for k, v in flt.items():
        if k == "$expr":
            lhs, rhs = v["$gte"]
            a, b = lhs["$subtract"]
            if int(doc.get(a.lstrip("$"), 0)) - int(doc.get(b.lstrip("$"), 0)) < int(rhs):
                return False
        elif isinstance(v, dict):
            if "$ne" in v and doc.get(k) == v["$ne"]:
                return False
            if "$gte" in v and int(doc.get(k, 0)) < int(v["$gte"]):
                return False
            if "$lte" in v and doc.get(k) > v["$lte"]:
                return False
        else:
            if doc.get(k) != v:
                return False
    return True


class _Res:
    def __init__(self, matched: int = 0, modified: int = 0) -> None:
        self.matched_count = matched
        self.modified_count = modified


class _Cursor(list):
    def sort(self, spec: Any) -> "_Cursor":
        if isinstance(spec, list):
            items = list(self)
            for key, direction in reversed(spec):
                items.sort(key=lambda d: d.get(key), reverse=(direction < 0))
            return _Cursor(items)
        return self


class _FakeCol:
    def __init__(self, *, unique_pairs: list[tuple[str, str]] | None = None, fail_once_dup: bool = False) -> None:
        self.docs: list[dict[str, Any]] = []
        self._unique_pairs = unique_pairs or []
        self._fail_once_dup = fail_once_dup

    def insert_one(self, doc: dict[str, Any], session: Any = None) -> None:
        if self._fail_once_dup:
            self._fail_once_dup = False
            raise DuplicateKeyError("simulated concurrent duplicate")
        for a, b in self._unique_pairs:
            if doc.get(b) is not None and any(
                d.get(a) == doc.get(a) and d.get(b) == doc.get(b) for d in self.docs
            ):
                raise DuplicateKeyError(f"duplicate ({a}, {b})")
        stored = dict(doc)
        stored.setdefault("_id", len(self.docs) + 1)
        self.docs.append(stored)

    def find_one(self, flt: dict[str, Any], proj: dict[str, Any] | None = None, session: Any = None) -> dict[str, Any] | None:
        for d in self.docs:
            if _matches(d, flt):
                out = dict(d)
                if proj:
                    if proj.get("_id") == 0:
                        out.pop("_id", None)
                    inc = {k for k, v in proj.items() if k != "_id" and v}
                    if inc:
                        out = {k: v for k, v in out.items() if k in inc}
                return out
        return None

    def find(self, flt: dict[str, Any], proj: dict[str, Any] | None = None, session: Any = None) -> _Cursor:
        res = []
        for d in self.docs:
            if _matches(d, flt):
                out = dict(d)
                if proj and proj.get("_id") == 0:
                    out.pop("_id", None)
                res.append(out)
        return _Cursor(res)

    def update_one(self, flt: dict[str, Any], update: dict[str, Any], upsert: bool = False, session: Any = None) -> _Res:
        for d in self.docs:
            if _matches(d, flt):
                for k, v in update.get("$inc", {}).items():
                    d[k] = int(d.get(k, 0)) + int(v)
                for k, v in update.get("$set", {}).items():
                    d[k] = v
                return _Res(matched=1, modified=1)
        if upsert:
            new_doc = dict(flt)
            new_doc.update(update.get("$setOnInsert", {}))
            new_doc.update(update.get("$set", {}))
            self.docs.append(new_doc)
            return _Res(matched=0, modified=1)
        return _Res(matched=0, modified=0)

    def update_many(self, flt: dict[str, Any], update: dict[str, Any], session: Any = None) -> _Res:
        n = 0
        for d in self.docs:
            if _matches(d, flt):
                for k, v in update.get("$set", {}).items():
                    d[k] = v
                n += 1
        return _Res(matched=n, modified=n)

    def find_one_and_update(self, flt: dict[str, Any], update: dict[str, Any], sort: Any = None, return_document: Any = None) -> dict[str, Any] | None:
        for d in self.docs:
            if _matches(d, flt):
                for k, v in update.get("$set", {}).items():
                    d[k] = v
                return dict(d) if return_document == ReturnDocument.AFTER else None
        return None


class _FakeDB:
    def __init__(self) -> None:
        self._cols = {
            "lost_demand": _FakeCol(unique_pairs=[("store_id", "idempotency_key")]),
            "products": _FakeCol(),
            "customers": _FakeCol(),
            "reservations": _FakeCol(),
            "followups": _FakeCol(),
        }

    def __getitem__(self, name: str) -> _FakeCol:
        return self._cols.setdefault(name, _FakeCol())


class _FakeSession:
    def __enter__(self) -> "_FakeSession":
        return self

    def __exit__(self, *_: Any) -> None:
        pass

    def with_transaction(self, fn: Any) -> Any:
        return fn(self)


class _FakeClient:
    def __init__(self) -> None:
        self.db = _FakeDB()

    def __getitem__(self, name: str) -> _FakeDB:
        return self.db

    def start_session(self) -> _FakeSession:
        return _FakeSession()


def _clock() -> datetime:
    return datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)


def test_lost_demand_idempotency_index_spec_exists() -> None:
    ld_spec = next(s for s in COLLECTION_SPECS if s.name == "lost_demand")
    idx = next(i for i in ld_spec.indexes if i.name == "uq_lost_demand_store_idempotency_key")
    assert idx.unique is True
    assert idx.keys == [("store_id", 1), ("idempotency_key", 1)]
    assert idx.partial_filter_expression == {"idempotency_key": {"$type": "string"}}


def test_require_consent_blocks_pending_and_preserves_consent_scope() -> None:
    client = _FakeClient()
    db = client.db
    sid = "sharma-kirana-demo-001"
    svc = LostDemandService(client=client, db_name="m", store_id=sid, clock=_clock)

    with pytest.raises(ValueError, match="Explicit customer consent"):
        svc.record_lost_demand(
            customer_id="c1",
            customer_phone="+919876543210",
            sku="RICE-1",
            product_name="Basmati Rice 5 kg",
            qty=1,
            unit_price_paise=48000,
            reason="out_of_stock",
            recovery_trigger="restock",
            notify_consent="pending",
            require_consent=True,
        )
    assert db["lost_demand"].docs == []

    # Recording with explicit consent does NOT grant general marketing opt-in in `customers`.
    res = svc.record_lost_demand(
        customer_id="c1",
        customer_phone="+919876543210",
        sku="RICE-1",
        product_name="Basmati Rice 5 kg",
        qty=1,
        unit_price_paise=48000,
        reason="out_of_stock",
        recovery_trigger="restock",
        notify_consent="consented",
        require_consent=True,
        idempotency_key="ld-idem-1",
    )
    assert res["status"] == "recorded" and res["created"] is True
    assert db["customers"].docs == []

    # Repeating with same idempotency_key returns existing record cleanly.
    dup = svc.record_lost_demand(
        customer_id="c1",
        customer_phone="+919876543210",
        sku="RICE-1",
        product_name="Basmati Rice 5 kg",
        qty=1,
        unit_price_paise=48000,
        reason="out_of_stock",
        recovery_trigger="restock",
        notify_consent="consented",
        require_consent=True,
        idempotency_key="ld-idem-1",
    )
    assert dup["status"] == "duplicate_ignored" and dup["created"] is False
    assert dup["entry"]["lost_demand_id"] == res["entry"]["lost_demand_id"]
    assert len(db["lost_demand"].docs) == 1


def test_record_lost_demand_handles_concurrent_duplicate_key_error() -> None:
    client = _FakeClient()
    db = client.db
    sid = "sharma-kirana-demo-001"
    svc = LostDemandService(client=client, db_name="m", store_id=sid, clock=_clock)

    # Seed existing row that appears between pre-check and insert during a race.
    existing = {
        "store_id": sid,
        "lost_demand_id": "LD-EXISTING",
        "customer_id": "c1",
        "idempotency_key": "race-key",
        "product_name": "Basmati Rice 5 kg",
        "status": "open",
    }
    db["lost_demand"]._fail_once_dup = True
    real_find_one = db["lost_demand"].find_one
    calls = {"n": 0}

    def _racy_find_one(flt, proj=None, session=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return None  # simulate concurrent winner not yet visible
        return existing

    db["lost_demand"].find_one = _racy_find_one  # type: ignore[method-assign]
    res = svc.record_lost_demand(
        customer_id="c1",
        customer_phone="+919876543210",
        sku="RICE-1",
        product_name="Basmati Rice 5 kg",
        qty=1,
        unit_price_paise=48000,
        reason="out_of_stock",
        recovery_trigger="restock",
        notify_consent="consented",
        require_consent=True,
        idempotency_key="race-key",
    )
    db["lost_demand"].find_one = real_find_one  # type: ignore[method-assign]
    assert res["status"] == "duplicate_ignored"
    assert res["created"] is False
    assert res["entry"]["lost_demand_id"] == "LD-EXISTING"


def test_demo_metadata_propagated_and_custom_label_preserved() -> None:
    client = _FakeClient()
    db = client.db
    sid = "sharma-kirana-demo-001"
    db["products"].insert_one({"store_id": sid, "sku": "DEMO-1", "is_demo": True, "demo_label": "DEMO_DATA"})
    db["products"].insert_one({"store_id": sid, "sku": "DEMO-2", "is_demo": True, "demo_label": "CUSTOM_SKU"})
    db["products"].insert_one({"store_id": sid, "sku": "REAL-1", "is_demo": False, "demo_label": None})
    svc = LostDemandService(client=client, db_name="m", store_id=sid, clock=_clock)

    r1 = svc.record_lost_demand(
        customer_id="c1", customer_phone="+919876543210", sku="DEMO-1", product_name="Demo 1",
        qty=1, unit_price_paise=1000, reason="out_of_stock", recovery_trigger="restock", notify_consent="consented",
    )
    assert r1["entry"]["is_demo"] is True and r1["entry"]["demo_label"] == "DEMO_DATA"

    r2 = svc.record_lost_demand(
        customer_id="c2", customer_phone="+919876543211", sku="DEMO-2", product_name="Demo 2",
        qty=1, unit_price_paise=1000, reason="out_of_stock", recovery_trigger="restock", notify_consent="consented",
    )
    assert r2["entry"]["is_demo"] is True and r2["entry"]["demo_label"] == "CUSTOM_SKU"

    # Explicit caller label overrides default product label.
    r3 = svc.record_lost_demand(
        customer_id="c3", customer_phone="+919876543212", sku="DEMO-1", product_name="Demo 1",
        qty=1, unit_price_paise=1000, reason="out_of_stock", recovery_trigger="restock", notify_consent="consented",
        is_demo=True, demo_label="CALLER_LABEL",
    )
    assert r3["entry"]["demo_label"] == "CALLER_LABEL"

    r4 = svc.record_lost_demand(
        customer_id="c4", customer_phone="+919876543213", sku="REAL-1", product_name="Real 1",
        qty=1, unit_price_paise=1000, reason="out_of_stock", recovery_trigger="restock", notify_consent="consented",
    )
    assert r4["entry"]["is_demo"] is False and r4["entry"]["demo_label"] is None


def test_stop_releases_held_reservation_blocks_fifo_and_is_idempotent() -> None:
    client = _FakeClient()
    db = client.db
    sid = "sharma-kirana-demo-001"
    phone_out = "+919876543210"
    phone_ok = "+919811122233"

    db["products"].insert_one({"store_id": sid, "sku": "RICE-1", "name": "Basmati", "price_paise": 48000, "stock_qty": 0, "reserved_qty": 0})
    db["customers"].insert_one({"store_id": sid, "phone_number": phone_ok, "opt_in_status": "opted_in"})
    db["customers"].insert_one({"store_id": sid, "phone_number": phone_out, "opt_in_status": "opted_in"})
    db["followups"].insert_one({"store_id": sid, "followup_id": "FU-1", "customer_phone": phone_out, "status": "pending"})

    ld = LostDemandService(client=client, db_name="m", store_id=sid, clock=_clock)
    ld.record_lost_demand(
        customer_id="c-out", customer_phone=phone_out, sku="RICE-1", product_name="Basmati",
        qty=1, unit_price_paise=48000, reason="out_of_stock", recovery_trigger="restock", notify_consent="consented",
    )
    # Restock 1 unit -> held for phone_out.
    alloc1 = ld.restock_and_allocate(sku="RICE-1", added_qty=1)
    assert len(alloc1["reserved"]) == 1
    assert db["products"].find_one({"store_id": sid, "sku": "RICE-1"})["reserved_qty"] == 1

    # phone_out also has a second open request waiting.
    ld.record_lost_demand(
        customer_id="c-out", customer_phone=phone_out, sku="RICE-1", product_name="Basmati",
        qty=1, unit_price_paise=48000, reason="out_of_stock", recovery_trigger="restock", notify_consent="consented",
    )
    # phone_ok waits after phone_out.
    ld.record_lost_demand(
        customer_id="c-ok", customer_phone=phone_ok, sku="RICE-1", product_name="Basmati",
        qty=1, unit_price_paise=48000, reason="out_of_stock", recovery_trigger="restock", notify_consent="consented",
    )

    # Customer sends STOP -> cancels followup, declines open demand, releases held reservation safely!
    fu = FollowupScheduler(client=client, db_name="m", store_id=sid, sender=lambda *a: None, clock=_clock)
    s1 = fu.handle_stop(customer_phone=phone_out)
    assert s1 == {
        "status": "opted_out",
        "cancelled_followups": 1,
        "lost_demand_declined": 1,
        "released_reservations": 1,
    }
    assert db["products"].find_one({"store_id": sid, "sku": "RICE-1"})["reserved_qty"] == 0
    assert db["reservations"].docs[0]["status"] == "released"

    # Repeating STOP is idempotent (0 further changes, reserved_qty stays 0).
    s2 = fu.handle_stop(customer_phone=phone_out)
    assert s2["cancelled_followups"] == 0
    assert s2["lost_demand_declined"] == 0
    assert s2["released_reservations"] == 0

    # Even if an old open row still had notify_consent="consented", opted_out customer is skipped by FIFO!
    db["lost_demand"].insert_one({
        "store_id": sid, "lost_demand_id": "LD-STALE-CONSENT", "customer_id": "c-out",
        "customer_phone": phone_out, "sku": "RICE-1", "product_name": "Basmati", "qty": 1,
        "unit_price_paise": 48000, "value_paise": 48000, "reason": "out_of_stock",
        "recovery_trigger": "restock", "notify_consent": "consented", "status": "open", "created_at": _clock(),
    })
    alloc2 = ld.restock_and_allocate(sku="RICE-1", added_qty=1)
    assert [r["customer_id"] for r in alloc2["reserved"]] == ["c-ok"]
    stale = db["lost_demand"].find_one({"store_id": sid, "lost_demand_id": "LD-STALE-CONSENT"})
    assert stale["notify_consent"] == "declined"


def test_followup_last_error_is_sanitized() -> None:
    client = _FakeClient()
    db = client.db
    sid = "sharma-kirana-demo-001"
    phone = "+919876543210"
    db["customers"].insert_one({"store_id": sid, "phone_number": phone, "opt_in_status": "opted_in", "last_inbound_at": _clock()})

    def bad_sender(*args):
        raise RuntimeError(
            "fail mongodb+srv://user:pass@cluster.mongodb.net/db "
            "Authorization: Api-Key secret123 key=AQ.HiddenKey99999"
        )

    fu = FollowupScheduler(client=client, db_name="m", store_id=sid, sender=bad_sender, clock=_clock, default_max_retries=1)
    fu.schedule_followup(customer_id="c1", customer_phone=phone, followup_type="back_in_stock", message="hi", scheduled_at=_clock())
    fu.run_due()
    err = db["followups"].docs[0]["last_error"]
    assert "pass" not in err and "secret123" not in err and "AQ.HiddenKey99999" not in err
    assert "[REDACTED]" in err


def test_get_reservation_owner_id_scopes_by_store() -> None:
    db = _FakeDB()
    db["reservations"].insert_one({"store_id": "store-a", "reservation_id": "RES-1", "customer_id": "cust-a"})
    assert get_reservation_owner_id(db, store_id="store-a", reservation_id="RES-1") == "cust-a"
    assert get_reservation_owner_id(db, store_id="store-b", reservation_id="RES-1") is None
    assert get_reservation_owner_id(db, store_id="store-a", reservation_id="RES-MISSING") is None
