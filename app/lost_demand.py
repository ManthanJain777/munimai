"""Lost Demand Ledger & atomic FIFO Restock Win-Back service.

Hard Rules enforced:
  - Rule 2: Code computes rupee values, allocations, and recovered revenue.
  - Rule 5: Every document carries `store_id`.
  - Rule 6: Stock (`stock_qty`) and holds (`reserved_qty`) update atomically and
            never go negative; `reserved_qty <= stock_qty` is preserved.
  - Rule 7: Confirmation is idempotent via `idempotency_key` + unique `quote_id`.
  - Rule 9: Only customers with explicit notification consent (`notify_consent="consented"`)
            receive restock allocations/notifications.
"""

from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Callable
import uuid

from pymongo import ASCENDING
from pymongo.client_session import ClientSession
from pymongo.errors import DuplicateKeyError

logger = logging.getLogger("munimai.lost_demand")

DEFAULT_RESERVATION_TTL_MINUTES = 120  # 2 hours


class _TxAbort(Exception):
    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__(result.get("status", "aborted"))
        self.result = result


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


class LostDemandService:
    def __init__(
        self,
        *,
        client: Any,
        db_name: str,
        store_id: str,
        clock: Callable[[], datetime] = _utcnow,
        reservation_ttl_minutes: int = DEFAULT_RESERVATION_TTL_MINUTES,
    ) -> None:
        self._client = client
        self._db = client[db_name]
        self.store_id = store_id
        self._clock = clock
        self._reservation_ttl_minutes = reservation_ttl_minutes

    def record_lost_demand(
        self,
        *,
        customer_id: str,
        customer_phone: str | None,
        sku: str | None,
        product_name: str,
        qty: int,
        unit_price_paise: int,
        reason: str,
        recovery_trigger: str,
        notify_consent: str = "pending",
        idempotency_key: str | None = None,
        require_consent: bool = False,
        is_demo: bool = False,
        demo_label: str | None = None,
    ) -> dict[str, Any]:
        """Record a failed sale in `lost_demand` and return the consent prompt.

        Does NOT modify `customers.opt_in_status` (product-specific consent stays
        scoped to the `lost_demand` record).
        """
        if qty <= 0:
            raise ValueError("qty must be positive")
        if unit_price_paise < 0:
            raise ValueError("unit_price_paise cannot be negative")
        if notify_consent not in {"pending", "consented", "declined"}:
            raise ValueError("invalid notify_consent")
        if require_consent and notify_consent != "consented":
            raise ValueError("Explicit customer consent is required before recording lost demand.")

        # Hard Rule 9: reject new consented demand when customer globally opted out via STOP.
        if notify_consent == "consented" and customer_phone:
            cust = self._db["customers"].find_one(
                {"store_id": self.store_id, "phone_number": customer_phone},
                {"_id": 0, "opt_in_status": 1},
            )
            if cust and cust.get("opt_in_status") == "opted_out":
                return {
                    "status": "customer_opted_out",
                    "created": False,
                    "entry": None,
                    "consent_prompt": "",
                }

        clean_idem = (
            idempotency_key.strip()
            if isinstance(idempotency_key, str) and idempotency_key.strip()
            else None
        )
        if clean_idem:
            existing = self._db["lost_demand"].find_one(
                {"store_id": self.store_id, "idempotency_key": clean_idem},
                {"_id": 0},
            )
            if existing:
                if existing.get("customer_id") != customer_id:
                    return {
                        "status": "idempotency_conflict",
                        "created": False,
                        "entry": None,
                        "consent_prompt": "",
                    }
                return {
                    "status": "duplicate_ignored",
                    "created": False,
                    "entry": existing,
                    "consent_prompt": (
                        f"Aapki {existing.get('product_name', product_name)} notification request "
                        "pehle hi record ho chuki hai."
                    ),
                }

        effective_is_demo = bool(is_demo)
        effective_demo_label = demo_label
        if sku:
            product_meta = self._db["products"].find_one(
                {"store_id": self.store_id, "sku": sku},
                {"_id": 0, "is_demo": 1, "demo_label": 1},
            )
            if product_meta and product_meta.get("is_demo"):
                effective_is_demo = True
                if effective_demo_label is None:
                    effective_demo_label = product_meta.get("demo_label") or "DEMO_DATA"

        now = self._clock()
        entry_id = f"LD-{uuid.uuid4().hex[:10].upper()}"
        value_paise = int(qty) * int(unit_price_paise)
        doc: dict[str, Any] = {
            "store_id": self.store_id,
            "lost_demand_id": entry_id,
            "customer_id": customer_id,
            "customer_phone": customer_phone,
            "sku": sku,
            "product_name": product_name,
            "qty": int(qty),
            "unit_price_paise": int(unit_price_paise),
            "value_paise": value_paise,
            "reason": reason,
            "recovery_trigger": recovery_trigger,
            "notify_consent": notify_consent,
            "status": "open",
            "active_reservation_id": None,
            "reserved_until": None,
            "recovered_order_id": None,
            "recovered_value_paise": 0,
            "created_at": now,
            "updated_at": now,
            "is_demo": effective_is_demo,
            "demo_label": effective_demo_label,
        }
        if clean_idem:
            doc["idempotency_key"] = clean_idem

        try:
            self._db["lost_demand"].insert_one(doc)
        except DuplicateKeyError:
            if clean_idem:
                existing = self._db["lost_demand"].find_one(
                    {"store_id": self.store_id, "idempotency_key": clean_idem},
                    {"_id": 0},
                )
                if existing and existing.get("customer_id") != customer_id:
                    return {
                        "status": "idempotency_conflict",
                        "created": False,
                        "entry": None,
                        "consent_prompt": "",
                    }
                return {
                    "status": "duplicate_ignored",
                    "created": False,
                    "entry": existing,
                    "consent_prompt": (
                        f"Aapki {product_name} notification request pehle hi record ho chuki hai."
                    ),
                }
            raise

        doc.pop("_id", None)
        consent_prompt = (
            f"Abhi {product_name} ({qty}) available nahi hai. "
            "Kya hum aapko stock aane par WhatsApp par notify karein? (Haan / Nahi)"
        )
        return {"status": "recorded", "created": True, "entry": doc, "consent_prompt": consent_prompt}

    def set_notify_consent(
        self,
        *,
        lost_demand_id: str,
        customer_id: str,
        consented: bool,
        fresh_explicit_consent: bool = False,
    ) -> dict[str, Any]:
        """Store customer's explicit opt-in/decline for restock notifications.

        Rules:
          - Verifies store_id, lost_demand_id, and customer_id together.
          - Rejects changes on non-open (e.g. won_back, dismissed, reserved) records.
          - Rejects consent when customer is globally opted_out via STOP.
          - Does not allow declined records to silently become consented without
            `fresh_explicit_consent=True`.
          - Never modifies general marketing opt-in in `customers`.
        """
        now = self._clock()
        entry = self._db["lost_demand"].find_one(
            {
                "store_id": self.store_id,
                "lost_demand_id": lost_demand_id,
                "customer_id": customer_id,
            },
            {"_id": 0, "status": 1, "notify_consent": 1, "customer_phone": 1},
        )
        if not entry:
            return {"status": "not_found", "notify_consent": None}

        if entry.get("status") != "open":
            return {
                "status": "consent_not_modifiable",
                "notify_consent": entry.get("notify_consent"),
            }

        if consented:
            cust_phone = entry.get("customer_phone")
            if cust_phone:
                cust = self._db["customers"].find_one(
                    {"store_id": self.store_id, "phone_number": cust_phone},
                    {"_id": 0, "opt_in_status": 1},
                )
                if cust and cust.get("opt_in_status") == "opted_out":
                    return {
                        "status": "customer_opted_out",
                        "notify_consent": entry.get("notify_consent"),
                    }
            if entry.get("notify_consent") == "declined" and not fresh_explicit_consent:
                return {
                    "status": "consent_previously_declined",
                    "notify_consent": "declined",
                }

        new_consent = "consented" if consented else "declined"
        flt: dict[str, Any] = {
            "store_id": self.store_id,
            "lost_demand_id": lost_demand_id,
            "customer_id": customer_id,
            "status": "open",
        }
        if consented and not fresh_explicit_consent:
            flt["notify_consent"] = {"$ne": "declined"}

        res = self._db["lost_demand"].update_one(
            flt,
            {"$set": {"notify_consent": new_consent, "updated_at": now}},
        )
        if res.matched_count == 0:
            latest = self._db["lost_demand"].find_one(
                {
                    "store_id": self.store_id,
                    "lost_demand_id": lost_demand_id,
                    "customer_id": customer_id,
                },
                {"_id": 0, "status": 1, "notify_consent": 1},
            )
            if not latest:
                return {"status": "not_found", "notify_consent": None}
            if latest.get("status") != "open":
                return {
                    "status": "consent_not_modifiable",
                    "notify_consent": latest.get("notify_consent"),
                }
            return {
                "status": "consent_previously_declined",
                "notify_consent": latest.get("notify_consent"),
            }
        return {"status": "updated", "notify_consent": new_consent}

    def _allocate_fifo_in_tx(
        self,
        *,
        session: ClientSession,
        sku: str,
        now: datetime,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Allocate available (stock_qty - reserved_qty) FIFO to consenting waiting entries."""
        reserved_notifications: list[dict[str, Any]] = []
        waiting_notifications: list[dict[str, Any]] = []
        expires_at = now + timedelta(minutes=self._reservation_ttl_minutes)

        waiting = list(
            self._db["lost_demand"]
            .find(
                {
                    "store_id": self.store_id,
                    "sku": sku,
                    "status": "open",
                    "recovery_trigger": "restock",
                    "notify_consent": "consented",
                },
                session=session,
            )
            .sort([("created_at", ASCENDING), ("lost_demand_id", ASCENDING)])
        )

        for entry in waiting:
            # Hard Rule 9: never allocate to a globally opted-out customer.
            cust_phone = entry.get("customer_phone")
            if cust_phone:
                cust = self._db["customers"].find_one(
                    {"store_id": self.store_id, "phone_number": cust_phone},
                    {"_id": 0, "opt_in_status": 1},
                    session=session,
                )
                if cust and cust.get("opt_in_status") == "opted_out":
                    self._db["lost_demand"].update_one(
                        {
                            "store_id": self.store_id,
                            "lost_demand_id": entry["lost_demand_id"],
                            "status": "open",
                        },
                        {
                            "$set": {
                                "notify_consent": "declined",
                                "updated_at": now,
                            }
                        },
                        session=session,
                    )
                    continue

            qty = int(entry["qty"])
            # Atomically reserve ONLY if free stock >= qty.
            upd = self._db["products"].update_one(
                {
                    "store_id": self.store_id,
                    "sku": sku,
                    "$expr": {
                        "$gte": [{"$subtract": ["$stock_qty", "$reserved_qty"]}, qty]
                    },
                },
                {"$inc": {"reserved_qty": qty}, "$set": {"updated_at": now}},
                session=session,
            )
            if upd.matched_count == 1:
                res_id = f"RES-{uuid.uuid4().hex[:10].upper()}"
                quote_id = f"LDQT-{res_id}"
                res_doc: dict[str, Any] = {
                    "store_id": self.store_id,
                    "reservation_id": res_id,
                    "quote_id": quote_id,
                    "lost_demand_id": entry["lost_demand_id"],
                    "customer_id": entry["customer_id"],
                    "customer_phone": entry.get("customer_phone"),
                    "resource_type": "product",
                    "resource_id": sku,
                    "qty": qty,
                    "status": "held",
                    "expires_at": expires_at,
                    "created_at": now,
                    "updated_at": now,
                    "is_demo": bool(entry.get("is_demo", False)),
                    "demo_label": entry.get("demo_label"),
                }
                self._db["reservations"].insert_one(res_doc, session=session)
                self._db["lost_demand"].update_one(
                    {"store_id": self.store_id, "lost_demand_id": entry["lost_demand_id"]},
                    {
                        "$set": {
                            "status": "reserved",
                            "active_reservation_id": res_id,
                            "reserved_until": expires_at,
                            "updated_at": now,
                        }
                    },
                    session=session,
                )
                reserved_notifications.append(
                    {
                        "type": "reserved_ready",
                        "customer_id": entry["customer_id"],
                        "customer_phone": entry.get("customer_phone"),
                        "lost_demand_id": entry["lost_demand_id"],
                        "reservation_id": res_id,
                        "sku": sku,
                        "qty": qty,
                        "expires_at": expires_at,
                        "message": (
                            f"Khushkhabri! {entry['product_name']} ({qty}) aapke liye "
                            "2 ghante ke liye reserve hai. Confirm karne ke liye 'Haan' likhein."
                        ),
                    }
                )
            else:
                waiting_notifications.append(
                    {
                        "type": "still_unavailable",
                        "customer_id": entry["customer_id"],
                        "customer_phone": entry.get("customer_phone"),
                        "lost_demand_id": entry["lost_demand_id"],
                        "sku": sku,
                        "qty": qty,
                        "message": (
                            f"{entry['product_name']} abhi bhi available nahi hai. "
                            "Aap queue mein hain — agle restock par aapko notify karenge."
                        ),
                    }
                )

        return reserved_notifications, waiting_notifications

    def restock_and_allocate(self, *, sku: str, added_qty: int) -> dict[str, Any]:
        """Owner restock: atomically add stock and allocate FIFO to consenting waiters."""
        if added_qty <= 0:
            raise ValueError("added_qty must be positive")
        now = self._clock()

        def _txn(session: ClientSession) -> dict[str, Any]:
            upd = self._db["products"].update_one(
                {"store_id": self.store_id, "sku": sku},
                {"$inc": {"stock_qty": int(added_qty)}, "$set": {"updated_at": now}},
                session=session,
            )
            if upd.matched_count == 0:
                raise _TxAbort({"status": "product_not_found", "sku": sku})

            reserved_n, waiting_n = self._allocate_fifo_in_tx(
                session=session,
                sku=sku,
                now=now,
            )
            prod = self._db["products"].find_one(
                {"store_id": self.store_id, "sku": sku},
                {"_id": 0, "stock_qty": 1, "reserved_qty": 1},
                session=session,
            )
            return {
                "status": "allocated",
                "sku": sku,
                "added_qty": int(added_qty),
                "stock_qty": int(prod["stock_qty"]),
                "reserved_qty": int(prod["reserved_qty"]),
                "reserved": reserved_n,
                "still_waiting": waiting_n,
            }

        try:
            with self._client.start_session() as session:
                return session.with_transaction(_txn)
        except _TxAbort as abort:
            return abort.result

    def expire_and_handover_reservations(self, *, sku: str | None = None) -> dict[str, Any]:
        """Release expired 2-hour holds atomically and pass units FIFO to the next customer."""
        now = self._clock()
        flt: dict[str, Any] = {
            "store_id": self.store_id,
            "resource_type": "product",
            "status": "held",
            "expires_at": {"$lte": now},
        }
        if sku:
            flt["resource_id"] = sku

        expired_list = list(self._db["reservations"].find(flt, {"_id": 0}).sort("expires_at", ASCENDING))
        expired_ids: list[str] = []
        handed_over: list[dict[str, Any]] = []
        still_waiting: list[dict[str, Any]] = []

        for r in expired_list:
            res_id = r["reservation_id"]
            r_sku = r["resource_id"]
            r_qty = int(r["qty"])

            def _txn(session: ClientSession) -> tuple[bool, list[dict[str, Any]], list[dict[str, Any]]]:
                flip = self._db["reservations"].update_one(
                    {"store_id": self.store_id, "reservation_id": res_id, "status": "held"},
                    {"$set": {"status": "expired", "expired_at": now, "updated_at": now}},
                    session=session,
                )
                if flip.matched_count == 0:
                    return False, [], []

                rel = self._db["products"].update_one(
                    {
                        "store_id": self.store_id,
                        "sku": r_sku,
                        "reserved_qty": {"$gte": r_qty},
                    },
                    {"$inc": {"reserved_qty": -r_qty}, "$set": {"updated_at": now}},
                    session=session,
                )
                if rel.matched_count == 0:
                    raise _TxAbort({"status": "invariant_error", "reservation_id": res_id})

                # Mark previous customer's hold dismissed so it genuinely passes to the NEXT waiter.
                self._db["lost_demand"].update_one(
                    {
                        "store_id": self.store_id,
                        "lost_demand_id": r["lost_demand_id"],
                        "status": "reserved",
                    },
                    {
                        "$set": {
                            "status": "dismissed",
                            "dismiss_reason": "reservation_expired",
                            "active_reservation_id": None,
                            "updated_at": now,
                        }
                    },
                    session=session,
                )

                new_res, new_wait = self._allocate_fifo_in_tx(
                    session=session,
                    sku=r_sku,
                    now=now,
                )
                return True, new_res, new_wait

            with self._client.start_session() as session:
                did_expire, new_res, new_wait = session.with_transaction(_txn)
            if did_expire:
                expired_ids.append(res_id)
                handed_over.extend(new_res)
                still_waiting.extend(new_wait)

        return {
            "status": "processed",
            "expired_reservation_ids": expired_ids,
            "handed_over": handed_over,
            "still_waiting": still_waiting,
        }

    def confirm_reservation(
        self,
        *,
        reservation_id: str,
        customer_id: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Convert an active held reservation into an order in ONE ACID transaction.

        Recovered revenue is recorded ONLY when this order is created.
        """
        existing = self._db["orders"].find_one(
            {"store_id": self.store_id, "idempotency_key": idempotency_key},
            {"_id": 0},
        )
        if existing:
            return {"status": "duplicate_ignored", "created": False, "order": existing}

        now = self._clock()

        def _txn(session: ClientSession) -> dict[str, Any]:
            dup_key = self._db["orders"].find_one(
                {"store_id": self.store_id, "idempotency_key": idempotency_key},
                {"_id": 0},
                session=session,
            )
            if dup_key:
                return {"status": "duplicate_ignored", "created": False, "order": dup_key}

            r = self._db["reservations"].find_one(
                {
                    "store_id": self.store_id,
                    "reservation_id": reservation_id,
                    "customer_id": customer_id,
                },
                session=session,
            )
            if not r:
                raise _TxAbort({"status": "reservation_not_found", "created": False, "order": None})

            if r["status"] == "committed":
                prev_order = self._db["orders"].find_one(
                    {"store_id": self.store_id, "quote_id": r["quote_id"]},
                    {"_id": 0},
                    session=session,
                )
                return {"status": "duplicate_ignored", "created": False, "order": prev_order}

            if r["status"] != "held" or _ensure_aware(r["expires_at"]) <= now:
                raise _TxAbort({"status": "reservation_expired", "created": False, "order": None})

            # Hard Rule 9: reject confirmation atomically if customer opted out via STOP.
            # Performing a conditional write guard when the customer document exists ensures
            # MongoDB serializes concurrent STOP and confirm_reservation() transactions.
            cust_phone = r.get("customer_phone")
            if cust_phone:
                cust = self._db["customers"].find_one(
                    {"store_id": self.store_id, "phone_number": cust_phone},
                    {"_id": 0, "opt_in_status": 1},
                    session=session,
                )
                if cust:
                    if cust.get("opt_in_status") == "opted_out":
                        raise _TxAbort({"status": "customer_opted_out", "created": False, "order": None})
                    guard = self._db["customers"].update_one(
                        {
                            "store_id": self.store_id,
                            "phone_number": cust_phone,
                            "opt_in_status": {"$ne": "opted_out"},
                        },
                        {"$set": {"last_order_check_at": now}},
                        session=session,
                    )
                    if guard.matched_count == 0:
                        raise _TxAbort({"status": "customer_opted_out", "created": False, "order": None})

            sku = r["resource_id"]
            qty = int(r["qty"])
            # Atomically consume BOTH stock_qty and reserved_qty (never negative).
            prod_upd = self._db["products"].update_one(
                {
                    "store_id": self.store_id,
                    "sku": sku,
                    "stock_qty": {"$gte": qty},
                    "reserved_qty": {"$gte": qty},
                },
                {
                    "$inc": {"stock_qty": -qty, "reserved_qty": -qty},
                    "$set": {"updated_at": now},
                },
                session=session,
            )
            if prod_upd.matched_count == 0:
                raise _TxAbort({"status": "insufficient_stock", "created": False, "order": None})

            prod = self._db["products"].find_one(
                {"store_id": self.store_id, "sku": sku},
                session=session,
            )
            unit_price = int(prod["price_paise"])
            total_paise = unit_price * qty

            order_id = f"ORD-{uuid.uuid4().hex[:10].upper()}"
            order_doc: dict[str, Any] = {
                "store_id": self.store_id,
                "order_id": order_id,
                "quote_id": r["quote_id"],
                "reservation_id": reservation_id,
                "lost_demand_id": r["lost_demand_id"],
                "customer_id": customer_id,
                "customer_phone": r.get("customer_phone"),
                "items": [
                    {
                        "sku": sku,
                        "name": prod["name"],
                        "qty": qty,
                        "unit_price_paise": unit_price,
                        "line_total_paise": total_paise,
                    }
                ],
                "slot_id": None,
                "subtotal_paise": total_paise,
                "discount_paise": 0,
                "total_paise": total_paise,
                "status": "confirmed",
                "idempotency_key": idempotency_key,
                "confirmed_at": now,
                "created_at": now,
                "updated_at": now,
                "is_demo": bool(r.get("is_demo", False)),
                "demo_label": r.get("demo_label"),
            }
            self._db["orders"].insert_one(order_doc, session=session)
            order_doc.pop("_id", None)

            self._db["reservations"].update_one(
                {"store_id": self.store_id, "reservation_id": reservation_id},
                {"$set": {"status": "committed", "committed_at": now, "updated_at": now}},
                session=session,
            )
            self._db["lost_demand"].update_one(
                {"store_id": self.store_id, "lost_demand_id": r["lost_demand_id"]},
                {
                    "$set": {
                        "status": "won_back",
                        "recovered_order_id": order_id,
                        "recovered_value_paise": total_paise,
                        "won_back_at": now,
                        "updated_at": now,
                    }
                },
                session=session,
            )
            return {"status": "confirmed", "created": True, "order": order_doc}

        try:
            with self._client.start_session() as session:
                return session.with_transaction(_txn)
        except _TxAbort as abort:
            return abort.result
        except DuplicateKeyError:
            prev = self._db["orders"].find_one(
                {"store_id": self.store_id, "idempotency_key": idempotency_key},
                {"_id": 0},
            )
            return {"status": "duplicate_ignored", "created": False, "order": prev}

    def get_recovered_revenue_paise(self) -> int:
        """Sum recovered revenue strictly from ledger entries that produced an order."""
        pipeline = [
            {
                "$match": {
                    "store_id": self.store_id,
                    "status": "won_back",
                    "recovered_order_id": {"$type": "string"},
                }
            },
            {"$group": {"_id": None, "total": {"$sum": "$recovered_value_paise"}}},
        ]
        rows = list(self._db["lost_demand"].aggregate(pipeline))
        return int(rows[0]["total"]) if rows else 0


def release_held_reservations_for_customer(
    *,
    client: Any,
    db_name: str,
    store_id: str,
    customer_phone: str,
    now: datetime,
    reason: str = "customer_stop",
    session: ClientSession | None = None,
) -> int:
    """Atomically release active product holds for an opted-out customer.

    When `session` is provided, executes inside the caller's transaction so STOP
    can atomically opt out the customer, cancel follow-ups, decline open demand,
    and release all held reservations together.
    """
    db = client[db_name]

    def _release_in_session(active_session: ClientSession) -> int:
        held = list(
            db["reservations"].find(
                {
                    "store_id": store_id,
                    "customer_phone": customer_phone,
                    "resource_type": "product",
                    "status": "held",
                },
                {"_id": 0},
                session=active_session,
            )
        )
        count = 0
        for r in held:
            res_id = r["reservation_id"]
            r_sku = r["resource_id"]
            r_qty = int(r["qty"])
            ld_id = r.get("lost_demand_id")

            # Verify sufficient reserved_qty BEFORE flipping status so an invariant
            # anomaly logs safely without rolling back the caller's STOP opt-out.
            rel = db["products"].update_one(
                {
                    "store_id": store_id,
                    "sku": r_sku,
                    "reserved_qty": {"$gte": r_qty},
                },
                {"$inc": {"reserved_qty": -r_qty}, "$set": {"updated_at": now}},
                session=active_session,
            )
            if rel.matched_count == 0:
                logger.warning(
                    "reservation_release_invariant_error store_id=%s reservation_id=%s sku=%s",
                    store_id,
                    res_id,
                    r_sku,
                )
                continue

            flip = db["reservations"].update_one(
                {
                    "store_id": store_id,
                    "reservation_id": res_id,
                    "customer_phone": customer_phone,
                    "status": "held",
                },
                {
                    "$set": {
                        "status": "released",
                        "release_reason": reason,
                        "released_at": now,
                        "updated_at": now,
                    }
                },
                session=active_session,
            )
            if flip.matched_count == 0:
                # Race lost: another tx committed/expired/released this hold first.
                # Restore reserved_qty inside this same transaction if standalone, or abort.
                if session is None:
                    raise _TxAbort({"status": "race_lost", "reservation_id": res_id})
                db["products"].update_one(
                    {"store_id": store_id, "sku": r_sku},
                    {"$inc": {"reserved_qty": r_qty}, "$set": {"updated_at": now}},
                    session=active_session,
                )
                continue

            if ld_id:
                db["lost_demand"].update_one(
                    {
                        "store_id": store_id,
                        "lost_demand_id": ld_id,
                        "status": "reserved",
                    },
                    {
                        "$set": {
                            "status": "dismissed",
                            "notify_consent": "declined",
                            "dismiss_reason": reason,
                            "active_reservation_id": None,
                            "updated_at": now,
                        }
                    },
                    session=active_session,
                )
            count += 1
        return count

    if session is not None:
        return _release_in_session(session)

    # Standalone invocation: keep one transaction per hold for clean isolation.
    held_standalone = list(
        db["reservations"].find(
            {
                "store_id": store_id,
                "customer_phone": customer_phone,
                "resource_type": "product",
                "status": "held",
            },
            {"_id": 0},
        )
    )
    released_count = 0
    for r in held_standalone:
        res_id = r["reservation_id"]
        r_sku = r["resource_id"]
        r_qty = int(r["qty"])
        ld_id = r.get("lost_demand_id")

        def _txn(active_session: ClientSession) -> bool:
            flip = db["reservations"].update_one(
                {
                    "store_id": store_id,
                    "reservation_id": res_id,
                    "customer_phone": customer_phone,
                    "status": "held",
                },
                {
                    "$set": {
                        "status": "released",
                        "release_reason": reason,
                        "released_at": now,
                        "updated_at": now,
                    }
                },
                session=active_session,
            )
            if flip.matched_count == 0:
                return False

            rel = db["products"].update_one(
                {
                    "store_id": store_id,
                    "sku": r_sku,
                    "reserved_qty": {"$gte": r_qty},
                },
                {"$inc": {"reserved_qty": -r_qty}, "$set": {"updated_at": now}},
                session=active_session,
            )
            if rel.matched_count == 0:
                raise _TxAbort({"status": "invariant_error", "reservation_id": res_id})

            if ld_id:
                db["lost_demand"].update_one(
                    {
                        "store_id": store_id,
                        "lost_demand_id": ld_id,
                        "status": "reserved",
                    },
                    {
                        "$set": {
                            "status": "dismissed",
                            "notify_consent": "declined",
                            "dismiss_reason": reason,
                            "active_reservation_id": None,
                            "updated_at": now,
                        }
                    },
                    session=active_session,
                )
            return True

        try:
            with client.start_session() as active_session:
                if active_session.with_transaction(_txn):
                    released_count += 1
        except _TxAbort:
            logger.warning(
                "reservation_release_invariant_error store_id=%s reservation_id=%s sku=%s",
                store_id,
                res_id,
                r_sku,
            )
            continue

    return released_count

