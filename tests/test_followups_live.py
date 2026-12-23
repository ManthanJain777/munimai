"""Live MongoDB Atlas tests for FollowupScheduler, STOP cancellation, 24h window,
approved templates, retry limits, send-once concurrency, and demo test-clock API.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import threading
import uuid

from fastapi.testclient import TestClient
import pytest

from app.config import Settings, get_settings
from app.db import create_mongo_client
from app.followups import DemoClock, FollowupScheduler
from app.indexes import setup_collections_and_indexes
from app.main import create_app


APPROVED_TEMPLATES = {
    "pending_order_reminder": "tpl_pending_order_v1",
    "back_in_stock": "tpl_back_in_stock_v1",
    "post_order_feedback": "tpl_post_order_feedback_v1",
}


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
def fu_ctx(_atlas):
    client, db, db_name = _atlas
    store_id = f"test-fu-{uuid.uuid4().hex[:8]}"
    clock = _FakeClock(datetime(2026, 12, 23, 6, 0, 0, tzinfo=timezone.utc))
    sent_log: list[tuple[str, str, dict]] = []
    lock = threading.Lock()

    def sender(channel: str, phone: str, payload: dict) -> None:
        with lock:
            sent_log.append((channel, phone, payload))

    svc = FollowupScheduler(
        client=client,
        db_name=db_name,
        store_id=store_id,
        sender=sender,
        approved_templates=APPROVED_TEMPLATES,
        clock=clock,
        default_max_retries=3,
        retry_backoff_minutes=5,
    )
    try:
        yield client, db, db_name, store_id, svc, clock, sent_log
    finally:
        for col in ("customers", "followups", "lost_demand"):
            db[col].delete_many({"store_id": store_id})


def _seed_customer(db, store_id: str, phone: str, opt_in: str, last_inbound: datetime | None) -> None:
    db["customers"].insert_one(
        {
            "store_id": store_id,
            "phone_number": phone,
            "opt_in_status": opt_in,
            "last_inbound_at": last_inbound,
        }
    )


def test_stop_cancels_all_future_pending_followups(fu_ctx) -> None:
    _, db, _, store_id, svc, clock, sent_log = fu_ctx
    phone = "+919999900101"
    _seed_customer(db, store_id, phone, "opted_in", clock.now)

    s1 = svc.schedule_followup(
        customer_id="c1",
        customer_phone=phone,
        followup_type="pending_order_reminder",
        message="Confirm kar do",
        scheduled_at=clock.now + timedelta(minutes=10),
        dedupe_key="rem-1",
    )
    s2 = svc.schedule_followup(
        customer_id="c1",
        customer_phone=phone,
        followup_type="back_in_stock",
        message="Stock aa gaya",
        scheduled_at=clock.now + timedelta(hours=2),
        dedupe_key="bis-1",
    )
    assert s1["created"] is True and s2["created"] is True

    # Customer sends STOP before either reminder is due.
    stop_res = svc.handle_stop(customer_phone=phone)
    assert stop_res["status"] == "opted_out"
    assert stop_res["cancelled_followups"] == 2

    # Advance past both schedules and run scheduler -> NOTHING sends.
    clock.advance(hours=3)
    run_res = svc.run_due()
    assert run_res["sent"] == []
    assert sent_log == []

    # Future scheduling after STOP is also blocked.
    blocked = svc.schedule_followup(
        customer_id="c1",
        customer_phone=phone,
        followup_type="post_order_feedback",
        message="Kaisa laga?",
    )
    assert blocked["status"] == "skipped_opt_out"
    assert blocked["created"] is False


def test_due_followups_send_once_under_concurrent_workers(fu_ctx) -> None:
    client, db, db_name, store_id, svc, clock, sent_log = fu_ctx
    phone = "+919999900102"
    _seed_customer(db, store_id, phone, "opted_in", clock.now)

    # Duplicate dedupe_key creates exactly 1 row.
    r1 = svc.schedule_followup(
        customer_id="c2",
        customer_phone=phone,
        followup_type="post_order_feedback",
        message="Order kaisa raha?",
        scheduled_at=clock.now,
        dedupe_key="fb-ord-1",
    )
    r2 = svc.schedule_followup(
        customer_id="c2",
        customer_phone=phone,
        followup_type="post_order_feedback",
        message="Order kaisa raha?",
        scheduled_at=clock.now,
        dedupe_key="fb-ord-1",
    )
    assert r1["created"] is True
    assert r2["status"] == "duplicate_ignored" and r2["created"] is False

    # Two workers race to process the same due follow-up.
    lock = threading.Lock()
    shared_sent: list[str] = []

    def make_worker():
        def sender(channel: str, p: str, payload: dict) -> None:
            with lock:
                shared_sent.append(payload["followup_id"])

        return FollowupScheduler(
            client=client,
            db_name=db_name,
            store_id=store_id,
            sender=sender,
            approved_templates=APPROVED_TEMPLATES,
            clock=clock,
        )

    w1, w2 = make_worker(), make_worker()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(w1.run_due), pool.submit(w2.run_due)]
        for f in futs:
            f.result()

    assert len(shared_sent) == 1
    assert db["followups"].find_one({"store_id": store_id, "followup_id": shared_sent[0]})["status"] == "sent"


def test_24h_window_freeform_vs_approved_template_and_missing_template(fu_ctx) -> None:
    client, db, db_name, store_id, svc, clock, sent_log = fu_ctx
    phone_in = "+919999900103"
    phone_out = "+919999900104"
    _seed_customer(db, store_id, phone_in, "opted_in", clock.now - timedelta(hours=2))
    _seed_customer(db, store_id, phone_out, "opted_in", clock.now - timedelta(hours=26))

    svc.schedule_followup(
        customer_id="in",
        customer_phone=phone_in,
        followup_type="pending_order_reminder",
        message="Aapka quote pending hai",
        scheduled_at=clock.now,
    )
    svc.schedule_followup(
        customer_id="out",
        customer_phone=phone_out,
        followup_type="back_in_stock",
        message="ignored outside 24h",
        scheduled_at=clock.now,
        template_parameters={"product": "Basmati 5kg"},
    )
    res = svc.run_due()
    assert len(res["sent"]) == 2
    by_phone = {phone: (ch, payload) for ch, phone, payload in sent_log}
    assert by_phone[phone_in][0] == "whatsapp_freeform"
    assert by_phone[phone_out][0] == "whatsapp_template"
    assert by_phone[phone_out][1]["template_name"] == "tpl_back_in_stock_v1"

    # Without an approved template outside 24h, NEVER fall back to free-form.
    no_tpl_svc = FollowupScheduler(
        client=client,
        db_name=db_name,
        store_id=store_id,
        sender=lambda ch, p, payload: sent_log.append((ch, p, payload)),
        approved_templates={},
        clock=clock,
    )
    no_tpl_svc.schedule_followup(
        customer_id="out",
        customer_phone=phone_out,
        followup_type="post_order_feedback",
        message="should not send freeform",
        scheduled_at=clock.now,
    )
    res2 = no_tpl_svc.run_due()
    assert len(res2["skipped_no_template"]) == 1


def test_retry_limit_enforced(fu_ctx) -> None:
    client, db, db_name, store_id, _, clock, _ = fu_ctx
    phone = "+919999900105"
    _seed_customer(db, store_id, phone, "opted_in", clock.now)

    attempts = 0

    def always_fail(channel: str, p: str, payload: dict) -> None:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("temporary kipps outage")

    failing = FollowupScheduler(
        client=client,
        db_name=db_name,
        store_id=store_id,
        sender=always_fail,
        approved_templates=APPROVED_TEMPLATES,
        clock=clock,
        default_max_retries=3,
        retry_backoff_minutes=5,
    )
    sch = failing.schedule_followup(
        customer_id="cf",
        customer_phone=phone,
        followup_type="pending_order_reminder",
        message="retry me",
        scheduled_at=clock.now,
    )
    fid = sch["followup"]["followup_id"]

    r1 = failing.run_due()
    assert len(r1["retried"]) == 1
    clock.advance(minutes=6)
    r2 = failing.run_due()
    assert len(r2["retried"]) == 1
    clock.advance(minutes=11)
    r3 = failing.run_due()
    assert len(r3["failed"]) == 1
    assert attempts == 3

    # Further runs must NOT retry a permanently failed job.
    clock.advance(hours=1)
    r4 = failing.run_due()
    assert r4["sent"] == [] and r4["retried"] == [] and r4["failed"] == []
    assert attempts == 3
    assert db["followups"].find_one({"store_id": store_id, "followup_id": fid})["status"] == "failed"


def test_demo_clock_endpoint_toggle_and_advance() -> None:
    cfg = Settings(
        mongodb_uri="",
        mongodb_db_name="unused",
        store_id="sharma-kirana-demo-001",
        kipps_api_base_url="https://backend.kipps.ai",
        kipps_api_key="k",
        kipps_auth_scheme="Api-Key",
        webhook_verify_signature=False,
        webhook_signature_header="",
        webhook_secret="",
        munimai_api_key="test-munimai-key",
    )

    # Disabled by default -> 403.
    app_off = create_app(settings=cfg, ping_fn=lambda: True, enable_demo_clock=False)
    with TestClient(app_off) as c:
        assert c.get("/demo/clock").status_code == 403
        assert c.post("/demo/clock/advance", json={"hours": 2}).status_code == 403

    # Enabled for demos -> clearly labelled demo_only=True.
    clock = DemoClock()
    app_on = create_app(settings=cfg, ping_fn=lambda: True, demo_clock=clock, enable_demo_clock=True)
    with TestClient(app_on) as c:
        g = c.get("/demo/clock")
        assert g.status_code == 200 and g.json()["demo_only"] is True
        adv = c.post("/demo/clock/advance", json={"hours": 2, "minutes": 5})
        assert adv.status_code == 200
        assert adv.json()["demo_only"] is True
        assert abs(adv.json()["offset_seconds"] - 7500) < 1
        rst = c.post("/demo/clock/reset")
        assert rst.status_code == 200 and rst.json()["offset_seconds"] == 0

