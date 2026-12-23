"""Live MongoDB Atlas tests for Owner WhatsApp commands & approvals.

Acceptance coverage:
  - Spoofed commands from non-owner numbers treated as normal customer chat
  - Valid STOCK, WAITING, APPROVE, REJECT from registered owner number
  - Discount never offered while pending approval
  - Expired approval ID rejected + customer told a human will follow up
  - Reused approval ID (double approve / reject after approve) rejected
  - Fake / unknown approval ID rejected
"""

from datetime import datetime, timedelta, timezone
import uuid

import pytest

from app.config import get_settings
from app.db import create_mongo_client
from app.indexes import setup_collections_and_indexes
from app.lost_demand import LostDemandService
from app.owner import OwnerService, normalize_phone


OWNER_PHONE = "+919876543210"
CUSTOMER_PHONE = "+919999900055"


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
def owner_ctx(_atlas):
    client, db, db_name = _atlas
    store_id = f"test-own-{uuid.uuid4().hex[:8]}"
    clock = _FakeClock(datetime(2026, 12, 23, 6, 0, 0, tzinfo=timezone.utc))
    ld = LostDemandService(client=client, db_name=db_name, store_id=store_id, clock=clock)
    svc = OwnerService(
        client=client,
        db_name=db_name,
        store_id=store_id,
        owner_phone=OWNER_PHONE,
        lost_demand_service=ld,
        clock=clock,
    )
    try:
        yield db, store_id, svc, ld, clock
    finally:
        for col in ("products", "lost_demand", "reservations", "approvals"):
            db[col].delete_many({"store_id": store_id})


def test_normalize_phone() -> None:
    assert normalize_phone("98765 43210") == "+919876543210"
    assert normalize_phone("+91-98765-43210") == "+919876543210"
    assert normalize_phone("919876543210") == "+919876543210"


def test_spoofed_commands_from_customer_treated_as_normal_chat(owner_ctx) -> None:
    db, store_id, svc, _, _ = owner_ctx
    db["products"].insert_one(
        {
            "store_id": store_id,
            "sku": "RICE-5KG",
            "name": "India Gate Basmati 5 kg",
            "price_paise": 55000,
            "stock_qty": 0,
            "reserved_qty": 0,
            "is_active": True,
            "is_demo": True,
            "demo_label": "DEMO_DATA",
        }
    )
    req = svc.request_discount_approval(
        customer_id="c1",
        customer_phone=CUSTOMER_PHONE,
        order_or_quote_id="QT-SPOOF",
        order_value_paise=55000,
        customer_request="50 rupaye kam karo",
    )
    apr_id = req["approval"]["approval_id"]

    # Non-owner sends all 4 owner commands, including suffix-spoofed number.
    for fake_sender, msg in [
        (CUSTOMER_PHONE, "STOCK RICE-5KG 100"),
        (CUSTOMER_PHONE, f"APPROVE {apr_id} 50"),
        (CUSTOMER_PHONE, f"REJECT {apr_id}"),
        (CUSTOMER_PHONE, "WAITING"),
        ("+19876543210", "STOCK RICE-5KG 100"),
    ]:
        res = svc.handle_incoming_message(sender_phone=fake_sender, text=msg)
        assert res["route"] == "customer_chat"
        assert res["is_owner_command"] is False

    # Zero mutations!
    assert db["products"].find_one({"store_id": store_id, "sku": "RICE-5KG"})["stock_qty"] == 0
    assert db["approvals"].find_one({"store_id": store_id, "approval_id": apr_id})["status"] == "pending"


def test_owner_stock_and_waiting_commands(owner_ctx) -> None:
    db, store_id, svc, ld, _ = owner_ctx
    db["products"].insert_one(
        {
            "store_id": store_id,
            "sku": "RICE-5KG",
            "name": "India Gate Basmati 5 kg",
            "price_paise": 55000,
            "stock_qty": 0,
            "reserved_qty": 0,
            "is_active": True,
            "is_demo": True,
            "demo_label": "DEMO_DATA",
        }
    )
    ld.record_lost_demand(
        customer_id="w1",
        customer_phone=CUSTOMER_PHONE,
        sku="RICE-5KG",
        product_name="India Gate Basmati 5 kg",
        qty=1,
        unit_price_paise=55000,
        reason="out_of_stock",
        recovery_trigger="restock",
        notify_consent="consented",
    )

    w_res = svc.handle_incoming_message(sender_phone="9876543210", text="WAITING")
    assert w_res["status"] == "ok"
    assert "RICE-5KG" in w_res["owner_reply"]
    assert "1 waiting" in w_res["owner_reply"]

    s_res = svc.handle_incoming_message(sender_phone=OWNER_PHONE, text="STOCK RICE-5KG 2")
    assert s_res["status"] == "allocated"
    assert s_res["allocation"]["stock_qty"] == 2
    assert s_res["allocation"]["reserved_qty"] == 1
    assert len(s_res["customer_notifications"]) == 1
    assert s_res["customer_notifications"][0]["type"] == "reserved_ready"


def test_approve_reuse_fake_and_reject_flow(owner_ctx) -> None:
    db, store_id, svc, _, _ = owner_ctx
    req = svc.request_discount_approval(
        customer_id="c2",
        customer_phone=CUSTOMER_PHONE,
        order_or_quote_id="QT-101",
        order_value_paise=100000,
        customer_request="10% discount please bhaiya",
    )
    apr_id = req["approval"]["approval_id"]
    assert "QT-101" in req["owner_notification"]["message"]
    assert "Rs 1000" in req["owner_notification"]["message"]
    assert "10% discount please" in req["owner_notification"]["message"]
    assert "nahi hua hai" in req["customer_message"]

    # Fake ID must fail.
    fake = svc.handle_incoming_message(sender_phone=OWNER_PHONE, text="APPROVE APR-FAKE999 10")
    assert fake["status"] == "approval_not_found"

    # Valid approve.
    ok = svc.handle_incoming_message(sender_phone=OWNER_PHONE, text=f"APPROVE {apr_id} 10")
    assert ok["status"] == "approved"
    assert ok["discounted_value_paise"] == 90000
    assert ok["customer_notifications"][0]["type"] == "discount_approved"
    assert "Rs 900" in ok["customer_notifications"][0]["message"]

    # Reused approve AND reject after approve must both fail.
    reuse_approve = svc.handle_incoming_message(sender_phone=OWNER_PHONE, text=f"APPROVE {apr_id} 20")
    assert reuse_approve["status"] == "approval_already_used"
    reuse_reject = svc.handle_incoming_message(sender_phone=OWNER_PHONE, text=f"REJECT {apr_id}")
    assert reuse_reject["status"] == "approval_already_used"

    # Fresh request rejected properly.
    req2 = svc.request_discount_approval(
        customer_id="c3",
        customer_phone=CUSTOMER_PHONE,
        order_or_quote_id="QT-102",
        order_value_paise=50000,
        customer_request="50 off",
    )
    rej = svc.handle_incoming_message(
        sender_phone=OWNER_PHONE,
        text=f"REJECT {req2['approval']['approval_id']}",
    )
    assert rej["status"] == "rejected"
    assert rej["customer_notifications"][0]["type"] == "discount_rejected"


def test_expired_approval_id_and_timeout_human_followup(owner_ctx) -> None:
    db, store_id, svc, _, clock = owner_ctx
    req = svc.request_discount_approval(
        customer_id="c4",
        customer_phone=CUSTOMER_PHONE,
        order_or_quote_id="QT-EXP",
        order_value_paise=40000,
        customer_request="thoda kam karo",
    )
    apr_id = req["approval"]["approval_id"]

    clock.advance(minutes=16)

    # Late approve is rejected.
    late = svc.handle_incoming_message(sender_phone=OWNER_PHONE, text=f"APPROVE {apr_id} 5")
    assert late["status"] == "approval_expired"
    assert "follow up" in late["customer_notifications"][0]["message"].lower()

    # Background timeout sweep handles another timed-out request.
    req2 = svc.request_discount_approval(
        customer_id="c5",
        customer_phone=CUSTOMER_PHONE,
        order_or_quote_id="QT-EXP2",
        order_value_paise=40000,
        customer_request="discount chahiye",
    )
    clock.advance(minutes=16)
    notifs = svc.expire_pending_approvals()
    assert len(notifs) == 1
    assert notifs[0]["approval_id"] == req2["approval"]["approval_id"]
    assert "human" in notifs[0]["message"].lower()
    assert "follow up" in notifs[0]["message"].lower()

