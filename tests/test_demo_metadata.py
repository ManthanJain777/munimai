"""In-memory unit tests for demo metadata propagation in OrderService.

Zero writes to MongoDB Atlas — verifies create_quote() and confirm_quote()
(including slot overrides) using lightweight in-memory fakes.
"""

from datetime import datetime, timezone
from typing import Any

from app.orders import OrderService


def _matches(doc: dict[str, Any], flt: dict[str, Any]) -> bool:
    for k, v in flt.items():
        if k == "$expr":
            if "$gte" in v:
                lhs, rhs = v["$gte"]
                if isinstance(lhs, dict) and "$subtract" in lhs:
                    a, b = lhs["$subtract"]
                    val = int(doc.get(a.lstrip("$"), 0)) - int(doc.get(b.lstrip("$"), 0))
                    if val < int(rhs):
                        return False
            elif "$lt" in v:
                a, b = v["$lt"]
                if int(doc.get(a.lstrip("$"), 0)) >= int(doc.get(b.lstrip("$"), 0)):
                    return False
        elif k == "$or":
            if not any(_matches(doc, sub) for sub in v):
                return False
        else:
            if doc.get(k) != v:
                return False
    return True


class _FakeResult:
    def __init__(self, matched_count: int = 0) -> None:
        self.matched_count = matched_count


class _FakeCursor(list):
    def limit(self, n: int) -> "_FakeCursor":
        return _FakeCursor(self[:n])

    def sort(self, key: str, direction: int) -> "_FakeCursor":
        return _FakeCursor(sorted(self, key=lambda d: d.get(key), reverse=(direction < 0)))


class _FakeCollection:
    def __init__(self) -> None:
        self.docs: list[dict[str, Any]] = []

    def insert_one(self, doc: dict[str, Any], session: Any = None) -> None:
        stored = dict(doc)
        stored.setdefault("_id", len(self.docs) + 1)
        self.docs.append(stored)

    def find_one(self, flt: dict[str, Any], proj: dict[str, Any] | None = None, session: Any = None, sort: Any = None) -> dict[str, Any] | None:
        matches = [d for d in self.docs if _matches(d, flt)]
        if sort and matches:
            key, direction = sort[0]
            matches.sort(key=lambda d: d.get(key), reverse=(direction < 0))
        if not matches:
            return None
        doc = dict(matches[0])
        if proj:
            if proj.get("_id") == 0:
                doc.pop("_id", None)
            inc_keys = {k for k, v in proj.items() if k != "_id" and v}
            if inc_keys:
                doc = {k: v for k, v in doc.items() if k in inc_keys}
        return doc

    def find(self, flt: dict[str, Any], proj: dict[str, Any] | None = None, session: Any = None) -> _FakeCursor:
        out = []
        for d in self.docs:
            if _matches(d, flt):
                c = dict(d)
                if proj and proj.get("_id") == 0:
                    c.pop("_id", None)
                out.append(c)
        return _FakeCursor(out)

    def update_one(self, flt: dict[str, Any], update: dict[str, Any], session: Any = None) -> _FakeResult:
        for d in self.docs:
            if _matches(d, flt):
                for k, v in update.get("$inc", {}).items():
                    d[k] = int(d.get(k, 0)) + int(v)
                for k, v in update.get("$set", {}).items():
                    d[k] = v
                return _FakeResult(matched_count=1)
        return _FakeResult(matched_count=0)

    def update_many(self, flt: dict[str, Any], update: dict[str, Any], session: Any = None) -> _FakeResult:
        count = 0
        for d in self.docs:
            if _matches(d, flt):
                for k, v in update.get("$set", {}).items():
                    d[k] = v
                count += 1
        return _FakeResult(matched_count=count)


class _FakeDB:
    def __init__(self) -> None:
        self._cols: dict[str, _FakeCollection] = {}

    def __getitem__(self, name: str) -> _FakeCollection:
        return self._cols.setdefault(name, _FakeCollection())


class _FakeSession:
    def __enter__(self) -> "_FakeSession":
        return self

    def __exit__(self, *_: Any) -> None:
        pass

    def with_transaction(self, fn: Any) -> Any:
        return fn(self)


class _FakeClient:
    def __init__(self) -> None:
        self._dbs: dict[str, _FakeDB] = {}

    def __getitem__(self, name: str) -> _FakeDB:
        return self._dbs.setdefault(name, _FakeDB())

    def start_session(self) -> _FakeSession:
        return _FakeSession()


def _setup_service() -> tuple[_FakeDB, OrderService]:
    client = _FakeClient()
    db = client["munimai_unit"]
    sid = "sharma-kirana-demo-001"
    db["products"].insert_one(
        {
            "store_id": sid,
            "sku": "DEMO-SKU",
            "name": "Demo Atta 5 kg",
            "price_paise": 26000,
            "stock_qty": 10,
            "reserved_qty": 0,
            "is_active": True,
            "is_demo": True,
            "demo_label": "DEMO_DATA",
        }
    )
    db["products"].insert_one(
        {
            "store_id": sid,
            "sku": "CUSTOM-DEMO-SKU",
            "name": "Custom Label Atta",
            "price_paise": 25000,
            "stock_qty": 10,
            "reserved_qty": 0,
            "is_active": True,
            "is_demo": True,
            "demo_label": "SANDBOX_SKU",
        }
    )
    db["products"].insert_one(
        {
            "store_id": sid,
            "sku": "REAL-SKU",
            "name": "Real Rice 5 kg",
            "price_paise": 50000,
            "stock_qty": 10,
            "reserved_qty": 0,
            "is_active": True,
            "is_demo": False,
            "demo_label": None,
        }
    )
    db["slots"].insert_one(
        {
            "store_id": sid,
            "slot_id": "DEMO-SLOT",
            "slot_date": "2026-12-23",
            "capacity": 5,
            "booked_count": 0,
            "status": "open",
            "is_demo": True,
            "demo_label": "DEMO_DATA",
        }
    )
    db["slots"].insert_one(
        {
            "store_id": sid,
            "slot_id": "REAL-SLOT",
            "slot_date": "2026-12-23",
            "capacity": 5,
            "booked_count": 0,
            "status": "open",
            "is_demo": False,
            "demo_label": None,
        }
    )
    svc = OrderService(
        client=client,
        db_name="munimai_unit",
        store_id=sid,
        clock=lambda: datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc),
    )
    return db, svc


def test_demo_product_without_slot_propagates_to_quote_and_order() -> None:
    db, svc = _setup_service()
    q_res = svc.create_quote(customer_id="c1", items_request=[{"sku": "DEMO-SKU", "qty": 1}])
    assert q_res["status"] == "quoted"
    assert q_res["quote"]["is_demo"] is True
    assert q_res["quote"]["demo_label"] == "DEMO_DATA"

    c_res = svc.confirm_quote(customer_id="c1", quote_id=q_res["quote"]["quote_id"], idempotency_key="k1")
    assert c_res["status"] == "confirmed"
    assert c_res["order"]["is_demo"] is True
    assert c_res["order"]["demo_label"] == "DEMO_DATA"


def test_non_demo_product_with_demo_slot_marks_quote_and_order_demo() -> None:
    _, svc = _setup_service()
    q_res = svc.create_quote(
        customer_id="c2",
        items_request=[{"sku": "REAL-SKU", "qty": 1}],
        slot_id="DEMO-SLOT",
    )
    assert q_res["quote"]["is_demo"] is True
    assert q_res["quote"]["demo_label"] == "DEMO_DATA"

    c_res = svc.confirm_quote(customer_id="c2", quote_id=q_res["quote"]["quote_id"], idempotency_key="k2")
    assert c_res["order"]["is_demo"] is True
    assert c_res["order"]["demo_label"] == "DEMO_DATA"


def test_non_demo_product_and_non_demo_slot_stay_non_demo() -> None:
    _, svc = _setup_service()
    q_res = svc.create_quote(
        customer_id="c3",
        items_request=[{"sku": "REAL-SKU", "qty": 1}],
        slot_id="REAL-SLOT",
    )
    assert q_res["quote"]["is_demo"] is False
    assert q_res["quote"]["demo_label"] is None

    c_res = svc.confirm_quote(customer_id="c3", quote_id=q_res["quote"]["quote_id"], idempotency_key="k3")
    assert c_res["order"]["is_demo"] is False
    assert c_res["order"]["demo_label"] is None


def test_custom_demo_label_preserved_and_not_overwritten_by_demo_slot() -> None:
    _, svc = _setup_service()
    q_res = svc.create_quote(
        customer_id="c4",
        items_request=[{"sku": "CUSTOM-DEMO-SKU", "qty": 1}],
        slot_id="DEMO-SLOT",
    )
    assert q_res["quote"]["is_demo"] is True
    assert q_res["quote"]["demo_label"] == "SANDBOX_SKU"

    # Explicit caller label on non-demo product/slot is also preserved.
    q_exp = svc.create_quote(
        customer_id="c4b",
        items_request=[{"sku": "REAL-SKU", "qty": 1}],
        slot_id="REAL-SLOT",
        is_demo=True,
        demo_label="CALLER_DEMO",
    )
    assert q_exp["quote"]["is_demo"] is True
    assert q_exp["quote"]["demo_label"] == "CALLER_DEMO"


def test_confirm_quote_slot_override_to_demo_slot_propagates_and_preserves_custom_label() -> None:
    db, svc = _setup_service()

    # Non-demo quote overridden onto DEMO-SLOT -> both confirmed quote and order become demo.
    q_real = svc.create_quote(
        customer_id="c5",
        items_request=[{"sku": "REAL-SKU", "qty": 1}],
        slot_id="REAL-SLOT",
    )
    assert q_real["quote"]["is_demo"] is False
    qid = q_real["quote"]["quote_id"]

    c_res = svc.confirm_quote(
        customer_id="c5",
        quote_id=qid,
        slot_id="DEMO-SLOT",
        idempotency_key="k5",
    )
    assert c_res["status"] == "confirmed"
    assert c_res["order"]["is_demo"] is True
    assert c_res["order"]["demo_label"] == "DEMO_DATA"
    saved_q = db["quotes"].find_one({"quote_id": qid})
    assert saved_q["is_demo"] is True
    assert saved_q["demo_label"] == "DEMO_DATA"

    # Existing custom demo_label on quote must NOT be overwritten by DEMO-SLOT's label.
    q_cust = svc.create_quote(
        customer_id="c6",
        items_request=[{"sku": "CUSTOM-DEMO-SKU", "qty": 1}],
        slot_id="REAL-SLOT",
    )
    assert q_cust["quote"]["demo_label"] == "SANDBOX_SKU"
    c_cust = svc.confirm_quote(
        customer_id="c6",
        quote_id=q_cust["quote"]["quote_id"],
        slot_id="DEMO-SLOT",
        idempotency_key="k6",
    )
    assert c_cust["order"]["is_demo"] is True
    assert c_cust["order"]["demo_label"] == "SANDBOX_SKU"
    saved_qc = db["quotes"].find_one({"quote_id": q_cust["quote"]["quote_id"]})
    assert saved_qc["demo_label"] == "SANDBOX_SKU"

