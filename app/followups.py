"""Follow-ups scheduler, STOP cancellation, 24h WhatsApp window, and retry limits.

Hard Rules enforced:
  - Rule 1: Outside the 24-hour window, ONLY approved template names are used;
            never invents a Kipps endpoint.
  - Rule 4: Atomic claim (`pending` -> `processing`) guarantees each due
            follow-up is dispatched once even with concurrent workers.
  - Rule 5: Every document carries `store_id`.
  - Rule 9: Respects consent (`opt_in_status == "opted_in"`), honours STOP by
            cancelling all pending follow-ups immediately, and enforces the
            24-hour WhatsApp window strictly.
"""

from datetime import datetime, timedelta, timezone
import threading
from typing import Any, Callable
import uuid

from pymongo import ASCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.lost_demand import release_held_reservations_for_customer
from app.security import sanitize_error_text

WHATSAPP_WINDOW_HOURS = 24
DEFAULT_MAX_RETRIES = 3

FOLLOWUP_TYPES = (
    "pending_order_reminder",
    "back_in_stock",
    "post_order_feedback",
)

# Signature: (channel, customer_phone, payload_dict) -> bool or dict
SenderFn = Callable[[str, str, dict[str, Any]], Any]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


class DemoClock:
    """Thread-safe offset clock for demos (never alters the OS clock)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._offset = timedelta(0)

    def __call__(self) -> datetime:
        with self._lock:
            return _utcnow() + self._offset

    def advance(self, *, minutes: int = 0, hours: int = 0, seconds: int = 0) -> datetime:
        delta = timedelta(hours=hours, minutes=minutes, seconds=seconds)
        with self._lock:
            self._offset += delta
            return _utcnow() + self._offset

    def reset(self) -> datetime:
        with self._lock:
            self._offset = timedelta(0)
            return _utcnow()

    def offset_seconds(self) -> float:
        with self._lock:
            return self._offset.total_seconds()


class FollowupScheduler:
    def __init__(
        self,
        *,
        client: Any,
        db_name: str,
        store_id: str,
        sender: SenderFn,
        approved_templates: dict[str, str] | None = None,
        clock: Callable[[], datetime] = _utcnow,
        default_max_retries: int = DEFAULT_MAX_RETRIES,
        retry_backoff_minutes: int = 5,
    ) -> None:
        self._client = client
        self._db_name = db_name
        self._db = client[db_name]
        self.store_id = store_id
        self._sender = sender
        self._approved_templates = dict(approved_templates or {})
        self._clock = clock
        self._default_max_retries = int(default_max_retries)
        self._retry_backoff = timedelta(minutes=retry_backoff_minutes)

    def _is_within_24h_window(self, last_inbound_at: datetime | None, now: datetime) -> bool:
        last_dt = _ensure_aware(last_inbound_at)
        if last_dt is None:
            return False
        return (now - last_dt) < timedelta(hours=WHATSAPP_WINDOW_HOURS)

    def schedule_followup(
        self,
        *,
        customer_id: str,
        customer_phone: str,
        followup_type: str,
        message: str,
        scheduled_at: datetime | None = None,
        template_parameters: dict[str, Any] | list[Any] | None = None,
        dedupe_key: str | None = None,
        max_retries: int | None = None,
        is_demo: bool = False,
        demo_label: str | None = None,
    ) -> dict[str, Any]:
        """Schedule a follow-up in MongoDB, honouring consent and dedupe_key."""
        if followup_type not in FOLLOWUP_TYPES:
            raise ValueError(f"Unsupported followup_type: {followup_type}")

        now = self._clock()
        due_at = _ensure_aware(scheduled_at) if scheduled_at else now

        # Respect STOP / opt-out right at scheduling time as well as send time.
        customer = self._db["customers"].find_one(
            {"store_id": self.store_id, "phone_number": customer_phone}
        )
        if customer and customer.get("opt_in_status") == "opted_out":
            return {"status": "skipped_opt_out", "created": False, "followup": None}

        followup_id = f"FU-{uuid.uuid4().hex[:10].upper()}"
        doc: dict[str, Any] = {
            "store_id": self.store_id,
            "followup_id": followup_id,
            "customer_id": customer_id,
            "customer_phone": customer_phone,
            "followup_type": followup_type,
            "channel": "whatsapp_freeform",  # resolved dynamically at send time based on 24h window
            "message": message,
            "template_name": self._approved_templates.get(followup_type),
            "template_parameters": template_parameters,
            "status": "pending",
            "scheduled_at": due_at,
            "retry_count": 0,
            "max_retries": int(max_retries if max_retries is not None else self._default_max_retries),
            "last_error": None,
            "sent_at": None,
            "created_at": now,
            "updated_at": now,
            "is_demo": is_demo,
            "demo_label": demo_label,
        }
        if dedupe_key is not None:
            doc["dedupe_key"] = dedupe_key

        try:
            self._db["followups"].insert_one(doc)
            doc.pop("_id", None)
            return {"status": "scheduled", "created": True, "followup": doc}
        except DuplicateKeyError:
            existing = self._db["followups"].find_one(
                {"store_id": self.store_id, "dedupe_key": dedupe_key},
                {"_id": 0},
            )
            return {"status": "duplicate_ignored", "created": False, "followup": existing}

    def handle_stop(self, *, customer_phone: str) -> dict[str, Any]:
        """Honour STOP atomically inside ONE MongoDB transaction.

        Atomically:
          1. Marks customer `opt_in_status="opted_out"`.
          2. Cancels all pending follow-ups.
          3. Declines open Lost Demand records.
          4. Releases applicable held product reservations.
        """
        now = self._clock()

        def _stop_txn(session: Any) -> dict[str, Any]:
            self._db["customers"].update_one(
                {"store_id": self.store_id, "phone_number": customer_phone},
                {
                    "$set": {
                        "opt_in_status": "opted_out",
                        "opted_out_at": now,
                        "updated_at": now,
                    },
                    "$setOnInsert": {
                        "created_at": now,
                    },
                },
                upsert=True,
                session=session,
            )
            cancelled = self._db["followups"].update_many(
                {
                    "store_id": self.store_id,
                    "customer_phone": customer_phone,
                    "status": "pending",
                },
                {
                    "$set": {
                        "status": "cancelled",
                        "cancel_reason": "customer_stop",
                        "cancelled_at": now,
                        "updated_at": now,
                    }
                },
                session=session,
            )
            ld_updated = self._db["lost_demand"].update_many(
                {
                    "store_id": self.store_id,
                    "customer_phone": customer_phone,
                    "status": "open",
                    "notify_consent": {"$ne": "declined"},
                },
                {"$set": {"notify_consent": "declined", "updated_at": now}},
                session=session,
            )
            released_reservations = release_held_reservations_for_customer(
                client=self._client,
                db_name=self._db_name,
                store_id=self.store_id,
                customer_phone=customer_phone,
                now=now,
                reason="customer_stop",
                session=session,
            )
            return {
                "status": "opted_out",
                "cancelled_followups": cancelled.modified_count,
                "lost_demand_declined": ld_updated.modified_count,
                "released_reservations": released_reservations,
            }

        with self._client.start_session() as session:
            return session.with_transaction(_stop_txn)

    def _claim_next_due(self, now: datetime) -> dict[str, Any] | None:
        return self._db["followups"].find_one_and_update(
            {
                "store_id": self.store_id,
                "status": "pending",
                "scheduled_at": {"$lte": now},
            },
            {
                "$set": {
                    "status": "processing",
                    "claimed_at": now,
                    "updated_at": now,
                }
            },
            sort=[("scheduled_at", ASCENDING), ("created_at", ASCENDING)],
            return_document=ReturnDocument.AFTER,
        )

    def run_due(self, *, max_items: int = 50) -> dict[str, Any]:
        """Process due follow-ups once each using atomic claims."""
        now = self._clock()
        results: dict[str, Any] = {
            "sent": [],
            "skipped_opt_out": [],
            "skipped_no_template": [],
            "retried": [],
            "failed": [],
        }

        for _ in range(max_items):
            job = self._claim_next_due(now)
            if job is None:
                break

            fid = job["followup_id"]
            phone = job["customer_phone"]
            customer = self._db["customers"].find_one(
                {"store_id": self.store_id, "phone_number": phone}
            )

            # Hard Rule 9: never message non-opted-in or opted-out customers.
            if not customer or customer.get("opt_in_status") != "opted_in":
                self._db["followups"].update_one(
                    {"store_id": self.store_id, "followup_id": fid},
                    {
                        "$set": {
                            "status": "skipped_opt_out",
                            "last_error": "customer_not_opted_in",
                            "updated_at": now,
                        }
                    },
                )
                results["skipped_opt_out"].append(fid)
                continue

            # Decide channel strictly from 24-hour WhatsApp window.
            in_window = self._is_within_24h_window(customer.get("last_inbound_at"), now)
            if in_window:
                channel = "whatsapp_freeform"
                payload: dict[str, Any] = {
                    "followup_id": fid,
                    "followup_type": job["followup_type"],
                    "message": job["message"],
                }
            else:
                tpl_name = job.get("template_name") or self._approved_templates.get(
                    job["followup_type"]
                )
                if not tpl_name:
                    self._db["followups"].update_one(
                        {"store_id": self.store_id, "followup_id": fid},
                        {
                            "$set": {
                                "status": "skipped_no_template",
                                "channel": "whatsapp_template",
                                "last_error": "outside_24h_no_approved_template",
                                "updated_at": now,
                            }
                        },
                    )
                    results["skipped_no_template"].append(fid)
                    continue
                channel = "whatsapp_template"
                payload = {
                    "followup_id": fid,
                    "followup_type": job["followup_type"],
                    "template_name": tpl_name,
                    "parameters": job.get("template_parameters"),
                }

            try:
                self._sender(channel, phone, payload)
                self._db["followups"].update_one(
                    {"store_id": self.store_id, "followup_id": fid},
                    {
                        "$set": {
                            "status": "sent",
                            "channel": channel,
                            "sent_at": now,
                            "last_error": None,
                            "updated_at": now,
                        }
                    },
                )
                results["sent"].append({"followup_id": fid, "channel": channel, "to": phone})
            except Exception as exc:
                new_retry = int(job.get("retry_count", 0)) + 1
                max_retries = int(job.get("max_retries", self._default_max_retries))
                err_msg = sanitize_error_text(f"{type(exc).__name__}: {exc}", max_len=200)
                if new_retry >= max_retries:
                    self._db["followups"].update_one(
                        {"store_id": self.store_id, "followup_id": fid},
                        {
                            "$set": {
                                "status": "failed",
                                "channel": channel,
                                "retry_count": new_retry,
                                "last_error": err_msg,
                                "updated_at": now,
                            }
                        },
                    )
                    results["failed"].append({"followup_id": fid, "retries": new_retry})
                else:
                    next_at = now + (self._retry_backoff * new_retry)
                    self._db["followups"].update_one(
                        {"store_id": self.store_id, "followup_id": fid},
                        {
                            "$set": {
                                "status": "pending",
                                "channel": channel,
                                "retry_count": new_retry,
                                "scheduled_at": next_at,
                                "last_error": err_msg,
                                "updated_at": now,
                            }
                        },
                    )
                    results["retried"].append(
                        {"followup_id": fid, "retries": new_retry, "next_at": next_at}
                    )

        return results

