"""Transactional Quotes & Orders service (Hard Rules 2, 5, 6, 7).

- Prices are ALWAYS computed in code from MongoDB `products` (integer paise).
- Quotes are bound to one `(store_id, customer_id)` and expire after a set TTL.
- "Haan" confirms only the single active unexpired quote; if multiple active
  unexpired quotes exist, asks which quote to confirm.
- Confirmation runs inside a single MongoDB ACID transaction:
    recheck price -> recheck & decrement stock -> recheck & book slot ->
    mark quote confirmed -> insert order (with idempotency key).
- On price/stock/slot change or expiry, transaction aborts cleanly (zero
  partial writes), explains what changed, and creates/offers a re-quote.
- Kipps contact stage & tags are updated via a pluggable hook; "won" is set
  ONLY when `fulfill_order()` marks the order fulfilled.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Callable
import uuid

from pymongo import DESCENDING
from pymongo.client_session import ClientSession
from pymongo.errors import DuplicateKeyError

DEFAULT_QUOTE_TTL_MINUTES = 15

StageSyncFn = Callable[[str, str, dict[str, Any]], Any]


class _TxAbort(Exception):
    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__(result.get("status", "aborted"))
        self.result = result


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _format_rupees(paise: int) -> str:
    rupees = paise // 100
    rem = paise % 100
    return f"Rs {rupees}" if rem == 0 else f"Rs {rupees}.{rem:02d}"


def _build_change_explanation(changes: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for c in changes:
        kind = c["type"]
        if kind == "price_changed":
            parts.append(
                f"{c['sku']} ka price {_format_rupees(c['old_price_paise'])} se "
                f"{_format_rupees(c['new_price_paise'])} ho gaya"
            )
        elif kind == "insufficient_stock":
            parts.append(
                f"{c['sku']} mein sirf {c['available_qty']} unit bache hain "
                f"(aapne {c['requested_qty']} maange the)"
            )
        elif kind == "item_unavailable":
            parts.append(f"{c['sku']} abhi available nahi hai")
        elif kind == "slot_full":
            parts.append(f"Delivery slot {c['slot_id']} full ho gaya hai")
    return "; ".join(parts) + ". Kripya naya quote confirm karein."


class OrderService:
    def __init__(
        self,
        *,
        client: Any,
        db_name: str,
        store_id: str,
        stage_sync: StageSyncFn | None = None,
        clock: Callable[[], datetime] = _utcnow,
        default_quote_ttl_minutes: int = DEFAULT_QUOTE_TTL_MINUTES,
    ) -> None:
        self._client = client
        self._db = client[db_name]
        self.store_id = store_id
        self._stage_sync = stage_sync
        self._clock = clock
        self._default_ttl = default_quote_ttl_minutes

    def _safe_stage_sync(self, phone_number: str | None, stage: str, meta: dict[str, Any]) -> None:
        if not self._stage_sync or not phone_number:
            return
        self._stage_sync(phone_number, stage, meta)

    def _find_open_slots(
        self,
        *,
        slot_date: str | None = None,
        session: ClientSession | None = None,
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        flt: dict[str, Any] = {
            "store_id": self.store_id,
            "status": "open",
            "$expr": {"$lt": ["$booked_count", "$capacity"]},
        }
        if slot_date:
            flt["slot_date"] = slot_date
        cursor = self._db["slots"].find(flt, {"_id": 0}, session=session).limit(limit)
        return list(cursor)

    def create_quote(
        self,
        *,
        customer_id: str,
        items_request: list[dict[str, Any]],
        slot_id: str | None = None,
        ttl_minutes: int | None = None,
        customer_phone: str | None = None,
        is_demo: bool = False,
        demo_label: str | None = None,
    ) -> dict[str, Any]:
        """Price a quote strictly from MongoDB `products` and store it with TTL."""
        if not items_request:
            return {"status": "empty_items", "quote": None, "changes": []}

        now = self._clock()
        ttl = ttl_minutes if ttl_minutes is not None else self._default_ttl
        expires_at = now + timedelta(minutes=ttl)

        quoted_items: list[dict[str, Any]] = []
        changes: list[dict[str, Any]] = []
        subtotal_paise = 0
        effective_is_demo = bool(is_demo)
        effective_demo_label = demo_label

        for req in items_request:
            sku = req["sku"]
            qty = int(req["qty"])
            if qty <= 0:
                return {"status": "invalid_qty", "quote": None, "changes": [{"type": "invalid_qty", "sku": sku}]}

            product = self._db["products"].find_one(
                {"store_id": self.store_id, "sku": sku, "is_active": True}
            )
            if not product:
                changes.append({"type": "item_unavailable", "sku": sku})
                continue

            if product.get("is_demo"):
                effective_is_demo = True
                if effective_demo_label is None:
                    effective_demo_label = product.get("demo_label") or "DEMO_DATA"

            available = int(product["stock_qty"]) - int(product.get("reserved_qty", 0))
            if available < qty:
                changes.append(
                    {
                        "type": "insufficient_stock",
                        "sku": sku,
                        "requested_qty": qty,
                        "available_qty": max(0, available),
                    }
                )
                continue

            unit_price_paise = int(product["price_paise"])
            line_total_paise = unit_price_paise * qty
            subtotal_paise += line_total_paise
            quoted_items.append(
                {
                    "sku": sku,
                    "name": product["name"],
                    "qty": qty,
                    "unit_price_paise": unit_price_paise,
                    "line_total_paise": line_total_paise,
                }
            )

        selected_slot: str | None = None
        if slot_id:
            slot = self._db["slots"].find_one({"store_id": self.store_id, "slot_id": slot_id})
            if (
                not slot
                or slot.get("status") != "open"
                or int(slot["booked_count"]) >= int(slot["capacity"])
            ):
                changes.append(
                    {
                        "type": "slot_full",
                        "slot_id": slot_id,
                        "alternative_slots": [s["slot_id"] for s in self._find_open_slots()],
                    }
                )
            else:
                selected_slot = slot_id
                if slot.get("is_demo"):
                    effective_is_demo = True
                    if effective_demo_label is None:
                        effective_demo_label = slot.get("demo_label") or "DEMO_DATA"

        if changes:
            return {
                "status": "cannot_quote",
                "quote": None,
                "changes": changes,
                "message": _build_change_explanation(changes),
            }

        quote_id = f"QT-{uuid.uuid4().hex[:10].upper()}"
        doc: dict[str, Any] = {
            "store_id": self.store_id,
            "quote_id": quote_id,
            "customer_id": customer_id,
            "customer_phone": customer_phone,
            "items": quoted_items,
            "slot_id": selected_slot,
            "subtotal_paise": subtotal_paise,
            "discount_paise": 0,
            "total_paise": subtotal_paise,
            "status": "active",
            "expires_at": expires_at,
            "created_at": now,
            "updated_at": now,
            "is_demo": effective_is_demo,
            "demo_label": effective_demo_label,
        }
        self._db["quotes"].insert_one(doc)
        doc.pop("_id", None)

        self._safe_stage_sync(
            customer_phone,
            "quoted",
            {"quote_id": quote_id, "total_paise": subtotal_paise},
        )
        return {"status": "quoted", "quote": doc, "changes": []}

    def resolve_quote_for_confirmation(
        self,
        *,
        customer_id: str,
        quote_id: str | None = None,
    ) -> dict[str, Any]:
        """Resolve 'Haan' to the single active unexpired quote, or ask which."""
        now = self._clock()
        if quote_id:
            q = self._db["quotes"].find_one(
                {
                    "store_id": self.store_id,
                    "customer_id": customer_id,
                    "quote_id": quote_id,
                },
                {"_id": 0},
            )
            if not q:
                return {"status": "quote_not_found", "quote": None, "candidates": []}
            return {"status": "resolved", "quote": q, "candidates": [q]}

        active_quotes = list(
            self._db["quotes"]
            .find(
                {
                    "store_id": self.store_id,
                    "customer_id": customer_id,
                    "status": "active",
                },
                {"_id": 0},
            )
            .sort("created_at", DESCENDING)
        )

        unexpired: list[dict[str, Any]] = []
        expired_ids: list[str] = []
        for q in active_quotes:
            if _ensure_aware(q["expires_at"]) > now:
                unexpired.append(q)
            else:
                expired_ids.append(q["quote_id"])

        if expired_ids:
            self._db["quotes"].update_many(
                {"store_id": self.store_id, "quote_id": {"$in": expired_ids}, "status": "active"},
                {"$set": {"status": "expired", "updated_at": now}},
            )

        if len(unexpired) > 1:
            return {
                "status": "ambiguous_quote",
                "quote": None,
                "candidates": unexpired,
                "message": (
                    "Aapke ek se zyada active quotes hain. Kripya batayein kaun sa confirm karna hai: "
                    + ", ".join(
                        f"{q['quote_id']} ({_format_rupees(q['total_paise'])})"
                        for q in unexpired
                    )
                    + "?"
                ),
            }

        if len(unexpired) == 1:
            return {"status": "resolved", "quote": unexpired[0], "candidates": unexpired}

        # Check if there is a recently expired quote to explain cleanly.
        latest = self._db["quotes"].find_one(
            {"store_id": self.store_id, "customer_id": customer_id},
            {"_id": 0},
            sort=[("created_at", DESCENDING)],
        )
        if latest and latest.get("status") == "expired":
            return {"status": "quote_expired", "quote": latest, "candidates": []}

        return {"status": "no_active_quote", "quote": None, "candidates": []}

    def confirm_quote(
        self,
        *,
        customer_id: str,
        idempotency_key: str,
        quote_id: str | None = None,
        slot_id: str | None = None,
        require_slot: bool = False,
        auto_requote: bool = True,
    ) -> dict[str, Any]:
        """Confirm a quote in ONE MongoDB ACID transaction with idempotency.

        On price/stock/slot change or expiry, aborts cleanly, explains the
        change, and optionally generates a fresh re-quote.
        """
        # Fast idempotency check before touching quote resolution or transactions.
        existing = self._db["orders"].find_one(
            {"store_id": self.store_id, "idempotency_key": idempotency_key},
            {"_id": 0},
        )
        if existing:
            return {
                "status": "duplicate_ignored",
                "created": False,
                "order": existing,
                "re_quote": None,
                "changes": [],
            }

        resolved = self.resolve_quote_for_confirmation(
            customer_id=customer_id,
            quote_id=quote_id,
        )
        if resolved["status"] == "quote_expired" and resolved.get("quote"):
            expired_q = resolved["quote"]
            re_q = None
            if auto_requote:
                re_res = self.create_quote(
                    customer_id=customer_id,
                    items_request=[{"sku": i["sku"], "qty": i["qty"]} for i in expired_q["items"]],
                    slot_id=expired_q.get("slot_id"),
                    customer_phone=expired_q.get("customer_phone"),
                    is_demo=bool(expired_q.get("is_demo", False)),
                    demo_label=expired_q.get("demo_label"),
                )
                re_q = re_res.get("quote")
            return {
                "status": "quote_expired",
                "created": False,
                "order": None,
                "re_quote": re_q,
                "changes": [{"type": "quote_expired", "quote_id": expired_q["quote_id"]}],
                "message": (
                    f"Quote {expired_q['quote_id']} expire ho gaya hai. "
                    "Naya quote bana diya hai — kripya dobara confirm karein."
                ),
            }

        if resolved["status"] != "resolved":
            return {
                "status": resolved["status"],
                "created": False,
                "order": None,
                "re_quote": None,
                "candidates": resolved.get("candidates", []),
                "changes": [],
                "message": resolved.get("message", "Koi active quote nahi mila."),
            }

        target_quote_id = resolved["quote"]["quote_id"]
        now = self._clock()
        outcome: dict[str, Any] | None = None

        def _txn(session: ClientSession) -> dict[str, Any]:
            # Re-check idempotency inside transaction.
            dup_by_key = self._db["orders"].find_one(
                {"store_id": self.store_id, "idempotency_key": idempotency_key},
                {"_id": 0},
                session=session,
            )
            if dup_by_key:
                return {
                    "status": "duplicate_ignored",
                    "created": False,
                    "order": dup_by_key,
                    "changes": [],
                }

            dup_by_quote = self._db["orders"].find_one(
                {"store_id": self.store_id, "quote_id": target_quote_id},
                {"_id": 0},
                session=session,
            )
            if dup_by_quote:
                return {
                    "status": "duplicate_ignored",
                    "created": False,
                    "order": dup_by_quote,
                    "changes": [],
                }

            q = self._db["quotes"].find_one(
                {
                    "store_id": self.store_id,
                    "quote_id": target_quote_id,
                    "customer_id": customer_id,
                },
                session=session,
            )
            if not q:
                raise _TxAbort({"status": "quote_not_found", "created": False, "order": None, "changes": []})

            if q["status"] != "active" or _ensure_aware(q["expires_at"]) <= now:
                raise _TxAbort(
                    {
                        "status": "quote_expired",
                        "created": False,
                        "order": None,
                        "expired_quote": {k: v for k, v in q.items() if k != "_id"},
                        "changes": [{"type": "quote_expired", "quote_id": q["quote_id"]}],
                    }
                )

            changes: list[dict[str, Any]] = []
            # 1) Atomically verify price and decrement stock for every item.
            for item in q["items"]:
                sku = item["sku"]
                qty = int(item["qty"])
                expected_price = int(item["unit_price_paise"])

                upd = self._db["products"].update_one(
                    {
                        "store_id": self.store_id,
                        "sku": sku,
                        "is_active": True,
                        "price_paise": expected_price,
                        "$expr": {
                            "$gte": [{"$subtract": ["$stock_qty", "$reserved_qty"]}, qty]
                        },
                    },
                    {"$inc": {"stock_qty": -qty}, "$set": {"updated_at": now}},
                    session=session,
                )
                if upd.matched_count == 0:
                    current = self._db["products"].find_one(
                        {"store_id": self.store_id, "sku": sku},
                        session=session,
                    )
                    if not current or not current.get("is_active", False):
                        changes.append({"type": "item_unavailable", "sku": sku})
                    elif int(current["price_paise"]) != expected_price:
                        changes.append(
                            {
                                "type": "price_changed",
                                "sku": sku,
                                "old_price_paise": expected_price,
                                "new_price_paise": int(current["price_paise"]),
                            }
                        )
                    else:
                        avail = int(current["stock_qty"]) - int(current.get("reserved_qty", 0))
                        changes.append(
                            {
                                "type": "insufficient_stock",
                                "sku": sku,
                                "requested_qty": qty,
                                "available_qty": max(0, avail),
                            }
                        )

            # 2) Atomically verify capacity and book slot if selected (or required).
            requested_slot = slot_id.strip() if isinstance(slot_id, str) and slot_id.strip() else None
            effective_slot_id = requested_slot or q.get("slot_id")
            if require_slot and not effective_slot_id:
                raise _TxAbort(
                    {
                        "status": "slot_required",
                        "created": False,
                        "order": None,
                        "changes": [{"type": "slot_required"}],
                    }
                )
            if effective_slot_id and not changes:
                slot_upd = self._db["slots"].update_one(
                    {
                        "store_id": self.store_id,
                        "slot_id": effective_slot_id,
                        "status": "open",
                        "$expr": {"$lt": ["$booked_count", "$capacity"]},
                    },
                    {"$inc": {"booked_count": 1}, "$set": {"updated_at": now}},
                    session=session,
                )
                if slot_upd.matched_count == 0:
                    alts = [
                        s["slot_id"]
                        for s in self._find_open_slots(session=session)
                        if s["slot_id"] != effective_slot_id
                    ]
                    changes.append(
                        {
                            "type": "slot_full",
                            "slot_id": effective_slot_id,
                            "alternative_slots": alts,
                        }
                    )

            if changes:
                primary = changes[0]["type"]
                raise _TxAbort(
                    {
                        "status": primary,
                        "created": False,
                        "order": None,
                        "failed_quote": {k: v for k, v in q.items() if k != "_id"},
                        "changes": changes,
                    }
                )

            # 3) Derive demo metadata if final selected slot (e.g. override) is demo data,
            #    preserving any existing custom demo_label on the quote.
            effective_is_demo = bool(q.get("is_demo", False))
            effective_demo_label = q.get("demo_label")
            if effective_slot_id:
                final_slot = self._db["slots"].find_one(
                    {"store_id": self.store_id, "slot_id": effective_slot_id},
                    {"_id": 0, "is_demo": 1, "demo_label": 1},
                    session=session,
                )
                if final_slot and final_slot.get("is_demo"):
                    effective_is_demo = True
                    if effective_demo_label is None:
                        effective_demo_label = final_slot.get("demo_label") or "DEMO_DATA"

            # 4) Mark quote confirmed and insert order in the same transaction.
            self._db["quotes"].update_one(
                {"store_id": self.store_id, "quote_id": target_quote_id},
                {
                    "$set": {
                        "status": "confirmed",
                        "slot_id": effective_slot_id,
                        "is_demo": effective_is_demo,
                        "demo_label": effective_demo_label,
                        "confirmed_at": now,
                        "updated_at": now,
                    }
                },
                session=session,
            )

            order_id = f"ORD-{uuid.uuid4().hex[:10].upper()}"
            order_doc: dict[str, Any] = {
                "store_id": self.store_id,
                "order_id": order_id,
                "quote_id": target_quote_id,
                "customer_id": customer_id,
                "customer_phone": q.get("customer_phone"),
                "items": q["items"],
                "slot_id": effective_slot_id,
                "subtotal_paise": int(q["subtotal_paise"]),
                "discount_paise": int(q.get("discount_paise", 0)),
                "total_paise": int(q["total_paise"]),
                "status": "confirmed",
                "idempotency_key": idempotency_key,
                "confirmed_at": now,
                "created_at": now,
                "updated_at": now,
                "is_demo": effective_is_demo,
                "demo_label": effective_demo_label,
            }
            self._db["orders"].insert_one(order_doc, session=session)
            order_doc.pop("_id", None)
            return {
                "status": "confirmed",
                "created": True,
                "order": order_doc,
                "changes": [],
            }

        try:
            with self._client.start_session() as session:
                outcome = session.with_transaction(_txn)
        except _TxAbort as abort:
            res = abort.result
            failed_q = res.pop("expired_quote", None) or res.pop("failed_quote", None)
            if failed_q and res["status"] == "quote_expired":
                self._db["quotes"].update_one(
                    {"store_id": self.store_id, "quote_id": failed_q["quote_id"], "status": "active"},
                    {"$set": {"status": "expired", "updated_at": now}},
                )
            elif failed_q and res["status"] in {"price_changed", "insufficient_stock", "slot_full", "item_unavailable"}:
                self._db["quotes"].update_one(
                    {"store_id": self.store_id, "quote_id": failed_q["quote_id"], "status": "active"},
                    {"$set": {"status": "cancelled", "cancel_reason": res["status"], "updated_at": now}},
                )

            re_quote = None
            if auto_requote and failed_q:
                alt_slot = None
                if res["status"] == "slot_full":
                    alts = res["changes"][0].get("alternative_slots") or []
                    alt_slot = alts[0] if alts else None
                else:
                    alt_slot = failed_q.get("slot_id")
                rq_res = self.create_quote(
                    customer_id=customer_id,
                    items_request=[{"sku": i["sku"], "qty": i["qty"]} for i in failed_q["items"]],
                    slot_id=alt_slot,
                    customer_phone=failed_q.get("customer_phone"),
                    is_demo=bool(failed_q.get("is_demo", False)),
                    demo_label=failed_q.get("demo_label"),
                )
                re_quote = rq_res.get("quote")

            res["re_quote"] = re_quote
            if res["status"] == "slot_required":
                res["message"] = "Kripya delivery slot chunein aur dobara confirm karein."
            elif res["changes"] and res["status"] != "quote_expired":
                res["message"] = _build_change_explanation(res["changes"])
            elif res["status"] == "quote_expired":
                res["message"] = "Quote expire ho gaya hai. Naya quote bana diya hai — kripya confirm karein."
            return res
        except DuplicateKeyError:
            # Concurrent idempotency race resolved by unique index.
            existing_order = self._db["orders"].find_one(
                {
                    "store_id": self.store_id,
                    "$or": [
                        {"idempotency_key": idempotency_key},
                        {"quote_id": target_quote_id},
                    ],
                },
                {"_id": 0},
            )
            return {
                "status": "duplicate_ignored",
                "created": False,
                "order": existing_order,
                "re_quote": None,
                "changes": [],
            }

        assert outcome is not None
        outcome.setdefault("re_quote", None)
        if outcome.get("created") and outcome.get("order"):
            order = outcome["order"]
            self._safe_stage_sync(
                order.get("customer_phone"),
                "ordered",
                {"order_id": order["order_id"], "quote_id": order["quote_id"]},
            )
        return outcome

    def fulfill_order(self, *, order_id: str) -> dict[str, Any]:
        """Mark an order fulfilled — ONLY here is Kipps stage set to 'won'."""
        now = self._clock()
        order = self._db["orders"].find_one(
            {"store_id": self.store_id, "order_id": order_id}
        )
        if not order:
            return {"status": "order_not_found", "order": None}

        if order["status"] == "fulfilled":
            order.pop("_id", None)
            return {"status": "already_fulfilled", "order": order}

        self._db["orders"].update_one(
            {"store_id": self.store_id, "order_id": order_id},
            {"$set": {"status": "fulfilled", "fulfilled_at": now, "updated_at": now}},
        )
        updated = self._db["orders"].find_one(
            {"store_id": self.store_id, "order_id": order_id},
            {"_id": 0},
        )
        if updated:
            self._safe_stage_sync(
                updated.get("customer_phone"),
                "won",
                {"order_id": order_id, "total_paise": updated["total_paise"]},
            )
        return {"status": "fulfilled", "order": updated}

