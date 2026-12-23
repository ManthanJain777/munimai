from app.indexes import COLLECTION_SPECS
from scripts.seed_demo import DEMO_STORE_ID, reset_and_seed_demo


EXPECTED_COLLECTIONS = {
    "products",
    "customers",
    "quotes",
    "orders",
    "slots",
    "lost_demand",
    "reservations",
    "approvals",
    "followups",
    "events",
}


def test_all_ten_collections_defined_with_store_id_and_unique_indexes() -> None:
    names = {spec.name for spec in COLLECTION_SPECS}
    assert names == EXPECTED_COLLECTIONS

    for spec in COLLECTION_SPECS:
        schema = spec.validator["$jsonSchema"]
        assert "store_id" in schema["required"]
        assert any(idx.unique for idx in spec.indexes), f"{spec.name} lacks a unique index"
        for idx in spec.indexes:
            assert idx.reason.strip(), f"{idx.name} lacks a reason"
            if idx.unique:
                assert idx.keys[0][0] == "store_id", f"{idx.name} should scope uniqueness by store_id"


def test_product_and_slot_validators_prevent_negative_counts() -> None:
    by_name = {spec.name: spec for spec in COLLECTION_SPECS}
    p_props = by_name["products"].validator["$jsonSchema"]["properties"]
    assert p_props["stock_qty"]["minimum"] == 0
    assert p_props["reserved_qty"]["minimum"] == 0
    assert p_props["price_paise"]["minimum"] == 0

    s_props = by_name["slots"].validator["$jsonSchema"]["properties"]
    assert s_props["capacity"]["minimum"] == 0
    assert s_props["booked_count"]["minimum"] == 0


class _FakeCol:
    def __init__(self, key_field: str | None = None) -> None:
        self.key_field = key_field
        self.docs: dict[tuple[str, str], dict] = {}

    def delete_many(self, flt: dict) -> None:
        to_del = [
            k
            for k, v in self.docs.items()
            if all(v.get(fk) == fv for fk, fv in flt.items())
        ]
        for k in to_del:
            del self.docs[k]

    def update_one(self, flt: dict, update: dict, upsert: bool = False) -> None:
        assert self.key_field is not None
        key = (flt["store_id"], flt[self.key_field])
        if key in self.docs or upsert:
            self.docs[key] = dict(update["$set"])

    def count_documents(self, flt: dict) -> int:
        return sum(
            1
            for v in self.docs.values()
            if all(v.get(fk) == fv for fk, fv in flt.items())
        )

    def create_index(self, *args, **kwargs) -> None:
        pass


class _FakeDB:
    def __init__(self) -> None:
        self._cols = {
            "products": _FakeCol("sku"),
            "customers": _FakeCol("phone_number"),
            "slots": _FakeCol("slot_id"),
            "quotes": _FakeCol(),
            "orders": _FakeCol(),
            "lost_demand": _FakeCol(),
            "reservations": _FakeCol(),
            "approvals": _FakeCol(),
            "followups": _FakeCol(),
            "events": _FakeCol(),
        }

    def list_collection_names(self) -> list[str]:
        return list(self._cols.keys())

    def command(self, cmd: dict) -> dict:
        return {"ok": 1}

    def __getitem__(self, name: str) -> _FakeCol:
        return self._cols[name]


def test_seed_demo_is_idempotent_when_run_twice() -> None:
    db = _FakeDB()
    payload = {
        "store_id": DEMO_STORE_ID,
        "products": [
            {
                "sku": "DEMO-RICE-5KG",
                "name": "India Gate Basmati 5 kg",
                "brand": "India Gate",
                "category": "rice",
                "price_paise": 55000,
                "stock_qty": 10,
                "reserved_qty": 0,
                "is_active": True,
            }
        ],
        "customers": [
            {
                "phone_number": "+919999900010",
                "name": "Demo Customer",
                "opt_in_status": "opted_in",
            }
        ],
        "slots": [
            {
                "slot_id": "2026-12-23_1800-2000",
                "slot_date": "2026-12-23",
                "capacity": 5,
                "booked_count": 0,
                "status": "open",
            }
        ],
    }

    c1 = reset_and_seed_demo(db, payload)
    c2 = reset_and_seed_demo(db, payload)
    assert c1 == {"products": 1, "customers": 1, "slots": 1}
    assert c2 == c1
    saved = list(db["products"].docs.values())[0]
    assert saved["is_demo"] is True
    assert saved["demo_label"] == "DEMO_DATA"
    assert saved["store_id"] == DEMO_STORE_ID

