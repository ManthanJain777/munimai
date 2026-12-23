"""Focused Increment 2 tests (100% pure in-memory — zero MongoDB Atlas writes).

Covers:
  - Small hardenings: customer_phone in release filter, safe invariant logging,
    Indian E.164 & standalone Kipps API key redaction, confirm_reservation() opt-out block
  - All 5 new endpoints: auth (401), validation (422), explicit consent, idempotency,
    cross-store isolation, reservation ownership, STOP + hold release, owner 503 fail-closed
  - Zero unmasked phones or secrets in responses/logs
  - Disabled outbound WhatsApp sender guarantee
  - Existing ordering routes still mounted and working
"""

from datetime import datetime, timedelta, timezone
import logging
from typing import Any

from fastapi.testclient import TestClient
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.config import Settings
from app.followups import FollowupScheduler
from app.lost_demand import LostDemandService, release_held_reservations_for_customer
from app.main import _disabled_outbound_sender, create_app
from app.orders import OrderService
from app.security import sanitize_error_text

API_KEY = "p2b-test-api-key"
AUTH = {"X-MunimAI-Api-Key": API_KEY}
STORE_ID = "sharma-kirana-demo-001"
OTHER_STORE_ID = "other-store-999"
PHONE_A_RAW = "98765 43210"
PHONE_A = "+919876543210"
PHONE_B_RAW = "098111-22233"
PHONE_B = "+919811122233"
EXPECTED_401 = {
    "ok": False,
    "error": {"code": "unauthorized", "message": "Invalid or missing API key."},
}


def _matches(doc: dict[str, Any], flt: dict[str, Any]) -> bool:
    for k, v in flt.items():
        if k == "$expr":
            if "$gte" in v:
                lhs, rhs = v["$gte"]
                a, b = lhs["$subtract"]
                if int(doc.get(a.lstrip("$"), 0)) - int(doc.get(b.lstrip("$"), 0)) < int(rhs):
                    return False
            elif "$lt" in v:
                a, b = v["$lt"]
                if int(doc.get(a.lstrip("$"), 0)) >= int(doc.get(b.lstrip("$"), 0)):
                    return False
        elif k == "$or":
            if not any(_matches(doc, sub) for sub in v):
                return False
        elif isinstance(v, dict):
            if "$ne" in v and doc.get(k) == v["$ne"]:
                return False
            if "$gte" in v and int(doc.get(k, 0)) < int(v["$gte"]):
                return False
            if "$lte" in v and doc.get(k) > v["$lte"]:
                return False
            if "$in" in v and doc.get(k) not in v["$in"]:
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
    def sort(self, spec: Any, direction: int | None = None) -> "_Cursor":
        if isinstance(spec, str):
            return _Cursor(sorted(self, key=lambda d: d.get(spec), reverse=((direction or 1) < 0)))
        if isinstance(spec, list):
            items = list(self)
            for key, dir_ in reversed(spec):
                items.sort(key=lambda d: d.get(key), reverse=(dir_ < 0))
            return _Cursor(items)
        return self

    def limit(self, n: int) -> "_Cursor":
        return _Cursor(self[:n])


class _FakeCol:
    def __init__(self, unique_pairs: list[tuple[str, str]] | None = None) -> None:
        self.docs: list[dict[str, Any]] = []
        self._unique_pairs = unique_pairs or []

    def insert_one(self, doc: dict[str, Any], session: Any = None) -> None:
        for a, b in self._unique_pairs:
            if doc.get(b) is not None and any(
                d.get(a) == doc.get(a) and d.get(b) == doc.get(b) for d in self.docs
            ):
                raise DuplicateKeyError(f"dup ({a}, {b})")
        stored = dict(doc)
        stored.setdefault("_id", len(self.docs) + 1)
        self.docs.append(stored)

    def find_one(self, flt: dict[str, Any], proj: dict[str, Any] | None = None, session: Any = None, sort: Any = None) -> dict[str, Any] | None:
        matches = [d for d in self.docs if _matches(d, flt)]
        if sort and matches:
            k, dir_ = sort[0]
            matches.sort(key=lambda d: d.get(k), reverse=(dir_ < 0))
        if not matches:
            return None
        out = dict(matches[0])
        if proj:
            if proj.get("_id") == 0:
                out.pop("_id", None)
            inc = {k for k, v in proj.items() if k != "_id" and v}
            if inc:
                out = {k: v for k, v in out.items() if k in inc}
        return out

    def find(self, flt: dict[str, Any], proj: dict[str, Any] | None = None, session: Any = None) -> _Cursor:
        out = []
        for d in self.docs:
            if _matches(d, flt):
                c = dict(d)
                if proj and proj.get("_id") == 0:
                    c.pop("_id", None)
                out.append(c)
        return _Cursor(out)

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
            "products": _FakeCol(),
            "customers": _FakeCol(),
            "slots": _FakeCol(),
            "quotes": _FakeCol(unique_pairs=[("store_id", "quote_id")]),
            "orders": _FakeCol(unique_pairs=[("store_id", "idempotency_key"), ("store_id", "quote_id")]),
            "lost_demand": _FakeCol(unique_pairs=[("store_id", "idempotency_key")]),
            "reservations": _FakeCol(unique_pairs=[("store_id", "reservation_id")]),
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


def _build_ctx():
    client = _FakeClient()
    db = client.db
    now = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)
    clock = lambda: now

    db["products"].insert_one({
        "store_id": STORE_ID, "sku": "RICE-BASMATI-5KG", "name": "Basmati Rice 5 kg",
        "brand": "Standard", "category": "rice", "pack_size": "5 kg", "unit": "kg",
        "aliases": ["chawal"], "price_paise": 48000, "stock_qty": 0, "reserved_qty": 0,
        "is_active": True, "is_demo": True, "demo_label": "DEMO_DATA",
    })
    db["products"].insert_one({
        "store_id": STORE_ID, "sku": "ATTA-5KG", "name": "Aashirvaad Atta 5 kg",
        "brand": "Aashirvaad", "category": "atta", "pack_size": "5 kg", "unit": "kg",
        "aliases": ["aata"], "price_paise": 26000, "stock_qty": 5, "reserved_qty": 0,
        "is_active": True, "is_demo": True, "demo_label": "DEMO_DATA",
    })
    db["products"].insert_one({
        "store_id": OTHER_STORE_ID, "sku": "OTHER-SKU", "name": "Other Store Item",
        "price_paise": 9900, "stock_qty": 0, "reserved_qty": 0, "is_active": True,
    })
    db["slots"].insert_one({
        "store_id": STORE_ID, "slot_id": "S-EVE", "label": "Today Evening",
        "slot_date": "2026-12-23", "window": "17:00-20:00", "capacity": 3,
        "booked_count": 0, "status": "open", "is_demo": True, "demo_label": "DEMO_DATA",
    })

    ld_svc = LostDemandService(client=client, db_name="m", store_id=STORE_ID, clock=clock)
    fu_svc = FollowupScheduler(client=client, db_name="m", store_id=STORE_ID, sender=_disabled_outbound_sender, clock=clock)
    ord_svc = OrderService(client=client, db_name="m", store_id=STORE_ID, clock=clock)
    cfg = Settings(
        mongodb_uri="", mongodb_db_name="m", store_id=STORE_ID,
        kipps_api_base_url="https://backend.kipps.ai", kipps_api_key="",
        kipps_auth_scheme="Api-Key", webhook_verify_signature=False,
        webhook_signature_header="", webhook_secret="",
        munimai_api_key=API_KEY, sniffer_enabled=False,
    )
    app = create_app(
        settings=cfg, dashboard_db=db, order_service=ord_svc,
        lost_demand_service=ld_svc, followup_scheduler=fu_svc, ping_fn=lambda: True,
    )
    return app, client, db, ld_svc, fu_svc, now


def _assert_no_raw_pii(text: str) -> None:
    for bad in (API_KEY, "9876543210", PHONE_A, "9811122233", PHONE_B):
        assert bad not in text, f"Leaked PII/secret: {bad}"


def test_sanitize_error_text_redacts_phones_and_standalone_kipps_keys() -> None:
    raw = (
        "failed sending to +919876543210 and 91-98111 22233 and 9876543210 "
        "X-MunimAI-Api-Key: mysecretvalue "
        "key=Ab12Cd34.FakeSecretPayload0123456789ABCDEF "
        "file=test_app.py"
    )
    out = sanitize_error_text(raw, max_len=400)
    assert "9876543210" not in out
    assert "98111 22233" not in out
    assert "mysecretvalue" not in out
    assert "FakeSecretPayload" not in out
    assert "[REDACTED_PHONE]" in out
    assert "[REDACTED_API_KEY]" in out
    assert "test_app.py" in out  # filename must NOT be over-redacted


def test_release_invariant_failure_logs_safely_without_phone(caplog) -> None:
    client = _FakeClient()
    db = client.db
    # reserved_qty=0 while hold says qty=2 -> triggers invariant_error safely logged.
    db["products"].insert_one({"store_id": STORE_ID, "sku": "RICE-1", "reserved_qty": 0})
    db["reservations"].insert_one({
        "store_id": STORE_ID, "reservation_id": "RES-INV", "customer_phone": PHONE_A,
        "resource_type": "product", "resource_id": "RICE-1", "qty": 2, "status": "held",
    })
    caplog.set_level(logging.WARNING, logger="munimai.lost_demand")
    count = release_held_reservations_for_customer(
        client=client, db_name="m", store_id=STORE_ID,
        customer_phone=PHONE_A, now=datetime.now(timezone.utc),
    )
    assert count == 0
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "reservation_release_invariant_error" in logs
    assert "RES-INV" in logs
    assert "9876543210" not in logs


def test_auth_and_validation_on_all_five_new_endpoints() -> None:
    app, *_ = _build_ctx()
    endpoints = [
        ("/api/lost-demand", {"customer_phone": PHONE_A_RAW, "sku": "RICE-BASMATI-5KG", "qty": 1, "consented": True}),
        ("/api/lost-demand/consent", {"lost_demand_id": "LD-1", "customer_phone": PHONE_A_RAW, "consented": True}),
        ("/api/reservations/confirm", {"reservation_id": "RES-1", "customer_phone": PHONE_A_RAW}),
        ("/api/owner/command", {"text": "WAITING"}),
        ("/api/customers/stop", {"customer_phone": PHONE_A_RAW}),
    ]
    with TestClient(app) as c:
        for path, payload in endpoints:
            r_miss = c.post(path, json=payload)
            assert r_miss.status_code == 401 and r_miss.json() == EXPECTED_401
            r_bad = c.post(path, json=payload, headers={"X-MunimAI-Api-Key": "wrong"})
            assert r_bad.status_code == 401 and r_bad.json() == EXPECTED_401

        # Reject client-supplied price & extra fields via extra="forbid".
        r_price = c.post(
            "/api/lost-demand",
            json={"customer_phone": PHONE_A_RAW, "sku": "RICE-BASMATI-5KG", "qty": 1, "consented": True, "unit_price_paise": 1},
            headers=AUTH,
        )
        assert r_price.status_code == 422

        # Reject unsupported recovery_trigger value.
        r_bad_trigger = c.post(
            "/api/lost-demand",
            json={
                "customer_phone": PHONE_A_RAW,
                "sku": "RICE-BASMATI-5KG",
                "qty": 1,
                "consented": True,
                "recovery_trigger": "arbitrary_trigger",
            },
            headers=AUTH,
        )
        assert r_bad_trigger.status_code == 422

        # Reject sender_phone on owner/command (never trusted as auth).
        r_owner_spoof = c.post(
            "/api/owner/command",
            json={"sender_phone": PHONE_A_RAW, "text": "WAITING"},
            headers=AUTH,
        )
        assert r_owner_spoof.status_code == 422


def test_owner_command_always_fails_closed_with_503() -> None:
    app, _, db, *_ = _build_ctx()
    with TestClient(app) as c:
        r = c.post("/api/owner/command", json={"text": "STOCK ATTA-5KG 100"}, headers=AUTH)
    assert r.status_code == 503
    body = r.json()
    assert body["ok"] is False
    assert body["status"] == "owner_auth_unverified"
    assert body["error"]["code"] == "owner_auth_unverified"
    assert db["products"].find_one({"store_id": STORE_ID, "sku": "ATTA-5KG"})["stock_qty"] == 5


def test_lost_demand_explicit_consent_idempotency_isolation_and_consent_scope() -> None:
    app, _, db, *_ = _build_ctx()
    with TestClient(app) as c:
        # 1. consented=False writes NOTHING.
        r_no = c.post(
            "/api/lost-demand",
            json={"customer_phone": PHONE_A_RAW, "sku": "RICE-BASMATI-5KG", "qty": 2, "consented": False},
            headers=AUTH,
        )
        assert r_no.status_code == 200
        assert r_no.json()["ok"] is False and r_no.json()["status"] == "consent_required"
        assert db["lost_demand"].docs == []

        # 2. Cross-store SKU rejected.
        r_iso = c.post(
            "/api/lost-demand",
            json={"customer_phone": PHONE_A_RAW, "sku": "OTHER-SKU", "qty": 1, "consented": True},
            headers=AUTH,
        )
        assert r_iso.json()["ok"] is False and r_iso.json()["status"] == "item_unavailable"
        assert db["lost_demand"].docs == []

        # 3. consented=True creates record using MongoDB price (Rs 960), inherits demo metadata,
        #    and does NOT grant general marketing opt-in in `customers`.
        payload = {
            "customer_phone": PHONE_A_RAW,
            "sku": "RICE-BASMATI-5KG",
            "qty": 2,
            "reason": "out_of_stock",
            "consented": True,
            "idempotency_key": "ld-api-1",
        }
        r1 = c.post("/api/lost-demand", json=payload, headers=AUTH)
        b1 = r1.json()
        assert b1["ok"] is True and b1["status"] == "consent_confirmed"
        entry = b1["data"]["lost_demand"]
        assert entry["value_paise"] == 96000 and entry["value_rupees"] == "Rs 960"
        assert entry["notify_consent"] == "consented"
        assert entry["is_demo"] is True and entry["demo_label"] == "DEMO_DATA"
        assert db["customers"].docs == []
        _assert_no_raw_pii(r1.text)

        # 4. Duplicate retry by SAME customer returns duplicate_ignored (1 record total).
        r2 = c.post("/api/lost-demand", json=payload, headers=AUTH)
        assert r2.json()["ok"] is True and r2.json()["status"] == "duplicate_ignored"
        assert r2.json()["data"]["lost_demand"]["lost_demand_id"] == entry["lost_demand_id"]
        assert len(db["lost_demand"].docs) == 1

        # 4b. Cross-customer reuse of the SAME idempotency_key returns HTTP 409 with zero leaked details!
        r_cross = c.post(
            "/api/lost-demand",
            json={**payload, "customer_phone": PHONE_B_RAW},
            headers=AUTH,
        )
        assert r_cross.status_code == 409
        b_cross = r_cross.json()
        assert b_cross["ok"] is False and b_cross["status"] == "idempotency_conflict"
        assert b_cross["data"] == {}
        assert "RICE-BASMATI-5KG" not in r_cross.text
        assert "960" not in r_cross.text
        _assert_no_raw_pii(r_cross.text)

        # 5. Withdraw consent via /api/lost-demand/consent; foreign customer rejected.
        ld_id = entry["lost_demand_id"]
        r_for = c.post(
            "/api/lost-demand/consent",
            json={"lost_demand_id": ld_id, "customer_phone": PHONE_B_RAW, "consented": False},
            headers=AUTH,
        )
        assert r_for.json()["status"] == "not_found"

        r_wd = c.post(
            "/api/lost-demand/consent",
            json={"lost_demand_id": ld_id, "customer_phone": PHONE_A_RAW, "consented": False},
            headers=AUTH,
        )
        assert r_wd.json()["ok"] is True and r_wd.json()["status"] == "consent_recorded"
        assert r_wd.json()["data"]["notify_consent"] == "declined"
        _assert_no_raw_pii(r_wd.text)

        # 5b. Declined record CANNOT silently become consented via API.
        r_silent = c.post(
            "/api/lost-demand/consent",
            json={"lost_demand_id": ld_id, "customer_phone": PHONE_A_RAW, "consented": True},
            headers=AUTH,
        )
        assert r_silent.json()["ok"] is False and r_silent.json()["status"] == "consent_previously_declined"
        assert db["lost_demand"].find_one({"lost_demand_id": ld_id})["notify_consent"] == "declined"

        # 5c. Public API REJECTS caller-supplied fresh_explicit_consent (extra="forbid" -> 422).
        r_reconsent_blocked = c.post(
            "/api/lost-demand/consent",
            json={
                "lost_demand_id": ld_id,
                "customer_phone": PHONE_A_RAW,
                "consented": True,
                "fresh_explicit_consent": True,
            },
            headers=AUTH,
        )
        assert r_reconsent_blocked.status_code == 422
        assert r_reconsent_blocked.json()["ok"] is False
        assert db["lost_demand"].find_one({"lost_demand_id": ld_id})["notify_consent"] == "declined"
        assert db["customers"].docs == []

        # 5d. Terminal statuses (won_back, dismissed) reject consent changes.
        for term_status in ("won_back", "dismissed"):
            term_id = f"LD-{term_status.upper()}"
            db["lost_demand"].insert_one({
                "store_id": STORE_ID,
                "lost_demand_id": term_id,
                "customer_id": entry["customer_id"],
                "customer_phone": PHONE_A,
                "sku": "RICE-BASMATI-5KG",
                "status": term_status,
                "notify_consent": "declined",
            })
            r_term = c.post(
                "/api/lost-demand/consent",
                json={
                    "lost_demand_id": term_id,
                    "customer_phone": PHONE_A_RAW,
                    "consented": False,
                },
                headers=AUTH,
            )
            assert r_term.json()["ok"] is False and r_term.json()["status"] == "consent_not_modifiable"

        # 5e. Globally opted_out customer cannot record new consent or enable consent on existing record.
        db["customers"].insert_one({"store_id": STORE_ID, "phone_number": PHONE_A, "opt_in_status": "opted_out"})
        r_new_out = c.post(
            "/api/lost-demand",
            json={
                "customer_phone": PHONE_A_RAW,
                "sku": "RICE-BASMATI-5KG",
                "qty": 1,
                "consented": True,
                "idempotency_key": "ld-after-stop",
            },
            headers=AUTH,
        )
        assert r_new_out.json()["ok"] is False and r_new_out.json()["status"] == "customer_opted_out"

        r_re_out = c.post(
            "/api/lost-demand/consent",
            json={
                "lost_demand_id": ld_id,
                "customer_phone": PHONE_A_RAW,
                "consented": True,
            },
            headers=AUTH,
        )
        assert r_re_out.json()["ok"] is False and r_re_out.json()["status"] == "customer_opted_out"


def test_stop_runs_atomically_in_single_session_and_confirm_writes_customer_guard() -> None:
    app, client, db, ld_svc, fu_svc, _ = _build_ctx()
    tx_count = {"stop": 0}
    orig_start = client.start_session

    class _CountingSession:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            tx_count["stop"] += 1
            return self

        def __exit__(self, *args):
            return self._inner.__exit__(*args)

        def with_transaction(self, fn):
            return fn(self)

    client.start_session = lambda: _CountingSession(orig_start())  # type: ignore[method-assign]
    with TestClient(app) as c:
        c.post(
            "/api/lost-demand",
            json={"customer_phone": PHONE_A_RAW, "sku": "RICE-BASMATI-5KG", "qty": 1, "consented": True},
            headers=AUTH,
        )
        ld_svc.restock_and_allocate(sku="RICE-BASMATI-5KG", added_qty=1)
        db["followups"].insert_one({
            "store_id": STORE_ID, "followup_id": "FU-TX", "customer_phone": PHONE_A, "status": "pending",
        })
        tx_count["stop"] = 0
        res = fu_svc.handle_stop(customer_phone=PHONE_A)
        assert tx_count["stop"] == 1
        assert res["released_reservations"] == 1
        assert res["cancelled_followups"] == 1
        assert db["customers"].find_one({"store_id": STORE_ID, "phone_number": PHONE_A})["opt_in_status"] == "opted_out"

        # When customer exists and is opted_in, confirm_reservation() writes last_order_check_at
        # guard on the customer doc so MongoDB serializes concurrent STOP vs confirm transactions.
        db["customers"].update_one(
            {"store_id": STORE_ID, "phone_number": PHONE_B},
            {"$set": {"opt_in_status": "opted_in"}},
            upsert=True,
        )
        c.post(
            "/api/lost-demand",
            json={"customer_phone": PHONE_B_RAW, "sku": "RICE-BASMATI-5KG", "qty": 1, "consented": True},
            headers=AUTH,
        )
        alloc = ld_svc.restock_and_allocate(sku="RICE-BASMATI-5KG", added_qty=1)
        res_b = alloc["reserved"][0]["reservation_id"]
        c_res = c.post(
            "/api/reservations/confirm",
            json={"reservation_id": res_b, "customer_phone": PHONE_B_RAW},
            headers=AUTH,
        )
        assert c_res.json()["status"] == "confirmed"
        cust_b = db["customers"].find_one({"store_id": STORE_ID, "phone_number": PHONE_B})
        assert "last_order_check_at" in cust_b


def test_reservation_confirm_ownership_idempotency_stop_and_optout_protection() -> None:
    app, _, db, ld_svc, _, _ = _build_ctx()
    with TestClient(app) as c:
        # Customer A records consented demand -> restock 1 unit -> held reservation RES-A.
        r_ld = c.post(
            "/api/lost-demand",
            json={"customer_phone": PHONE_A_RAW, "sku": "RICE-BASMATI-5KG", "qty": 1, "consented": True},
            headers=AUTH,
        )
        assert r_ld.json()["ok"] is True
        alloc = ld_svc.restock_and_allocate(sku="RICE-BASMATI-5KG", added_qty=1)
        res_a_id = alloc["reserved"][0]["reservation_id"]

        # Foreign customer B cannot confirm A's reservation (no details leaked).
        r_for = c.post(
            "/api/reservations/confirm",
            json={"reservation_id": res_a_id, "customer_phone": PHONE_B_RAW},
            headers=AUTH,
        )
        assert r_for.json()["status"] == "not_your_reservation"
        assert r_for.json()["data"] == {}
        _assert_no_raw_pii(r_for.text)

        # Customer A confirms -> order created, duplicate -> already_confirmed.
        r_ok = c.post(
            "/api/reservations/confirm",
            json={"reservation_id": res_a_id, "customer_phone": PHONE_A_RAW},
            headers=AUTH,
        )
        b_ok = r_ok.json()
        assert b_ok["ok"] is True and b_ok["status"] == "confirmed"
        assert b_ok["data"]["order"]["total_rupees"] == "Rs 480"
        _assert_no_raw_pii(r_ok.text)

        r_dup = c.post(
            "/api/reservations/confirm",
            json={"reservation_id": res_a_id, "customer_phone": PHONE_A_RAW},
            headers=AUTH,
        )
        assert r_dup.json()["ok"] is True and r_dup.json()["status"] == "already_confirmed"
        assert r_dup.json()["data"]["order"]["order_id"] == b_ok["data"]["order"]["order_id"]

        # Now test STOP releasing a held reservation & atomic opt-out check in confirm_reservation().
        c.post(
            "/api/lost-demand",
            json={"customer_phone": PHONE_B_RAW, "sku": "RICE-BASMATI-5KG", "qty": 1, "consented": True},
            headers=AUTH,
        )
        alloc_b = ld_svc.restock_and_allocate(sku="RICE-BASMATI-5KG", added_qty=1)
        res_b_id = alloc_b["reserved"][0]["reservation_id"]
        db["followups"].insert_one({
            "store_id": STORE_ID, "followup_id": "FU-B1",
            "customer_phone": PHONE_B, "status": "pending",
        })

        # Simulate opted_out already set in `customers` while hold is still `held` -> confirm_reservation MUST reject!
        db["customers"].insert_one({"store_id": STORE_ID, "phone_number": PHONE_B, "opt_in_status": "opted_out"})
        r_optout = c.post(
            "/api/reservations/confirm",
            json={"reservation_id": res_b_id, "customer_phone": PHONE_B_RAW},
            headers=AUTH,
        )
        assert r_optout.json()["ok"] is False
        assert r_optout.json()["status"] == "customer_opted_out"

        # Now STOP endpoint releases the hold, cancels pending follow-up, and is idempotent.
        r_stop1 = c.post("/api/customers/stop", json={"customer_phone": PHONE_B_RAW}, headers=AUTH)
        b_stop1 = r_stop1.json()
        assert b_stop1["ok"] is True and b_stop1["status"] == "stopped"
        assert b_stop1["data"]["cancelled_followups"] == 1
        assert b_stop1["data"]["released_reservations"] == 1
        assert db["products"].find_one({"store_id": STORE_ID, "sku": "RICE-BASMATI-5KG"})["reserved_qty"] == 0
        _assert_no_raw_pii(r_stop1.text)

        r_stop2 = c.post("/api/customers/stop", json={"customer_phone": PHONE_B_RAW}, headers=AUTH)
        b_stop2 = r_stop2.json()
        assert b_stop2["data"]["cancelled_followups"] == 0
        assert b_stop2["data"]["released_reservations"] == 0


def test_ordering_routes_regression_and_outbound_sender_disabled() -> None:
    app, *_ = _build_ctx()
    with TestClient(app) as c:
        # Outbound sending remains strictly disabled.
        try:
            _disabled_outbound_sender("whatsapp_freeform", PHONE_A, {"message": "hi"})
            raise AssertionError("Expected disabled sender to raise")
        except RuntimeError:
            pass

        assert c.get("/api/slots", headers=AUTH).json()["status"] == "available"
        assert c.post("/api/products/search", json={"query": "aata"}, headers=AUTH).json()["status"] == "available"
        q = c.post(
            "/api/quotes/create-single",
            json={"customer_phone": PHONE_A_RAW, "sku": "ATTA-5KG", "qty": 1, "slot_id": "S-EVE"},
            headers=AUTH,
        ).json()
        assert q["status"] == "quote_created"
        conf = c.post(
            "/api/quotes/confirm",
            json={"quote_id": q["data"]["quote"]["quote_id"], "customer_phone": PHONE_A_RAW},
            headers=AUTH,
        ).json()
        assert conf["status"] == "confirmed"

