"""Owner WhatsApp commands & single-use discount approval flow (Hard Rule 8).

Supported commands (ONLY from the registered owner phone number):
  - STOCK <item> <qty>
  - APPROVE <id> <percent>
  - REJECT <id>
  - WAITING

Any message from a non-owner number (even if it looks like a command) is
returned with `route="customer_chat"` and executes ZERO owner actions.

Discounts are NEVER offered without an approved, unexpired approval record.
All approval state transitions are atomic (`status: "pending"` -> terminal state)
so expired or reused IDs are always rejected.
"""

from datetime import datetime, timedelta, timezone
import hmac
import math
import re
from typing import Any, Callable
import uuid

from pymongo import ASCENDING

from app.lost_demand import LostDemandService

DEFAULT_APPROVAL_TTL_MINUTES = 15
DEFAULT_MAX_DISCOUNT_PERCENT = 50
DEFAULT_MAX_RESTOCK_QTY = 100_000

_CMD_STOCK_RE = re.compile(r"^\s*STOCK\s+(.+?)\s+(\d+)\s*$", re.IGNORECASE)
_CMD_APPROVE_RE = re.compile(r"^\s*APPROVE\s+(\S+)\s+(\d+(?:\.\d+)?)\s*%?\s*$", re.IGNORECASE)
_CMD_REJECT_RE = re.compile(r"^\s*REJECT\s+(\S+)\s*$", re.IGNORECASE)
_CMD_WAITING_RE = re.compile(r"^\s*WAITING\s*$", re.IGNORECASE)
_Q_WEEKLY_LOST_RE = re.compile(
    r"(?:kitni\s+sale\s+miss|missed\s+sales?|is\s+hafte.*(?:miss|lost|nuksan)|lost\s+demand.*week)",
    re.IGNORECASE,
)

# Optional phrasing callback: (report_dict, default_text) -> phrased_text
ReportPhraserFn = Callable[[dict[str, Any], str], str]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def normalize_phone(phone: str | None) -> str:
    """Normalize phone strings to digits-with-plus format for exact matching."""
    if not phone:
        return ""
    digits = re.sub(r"\D+", "", phone)
    if not digits:
        return ""
    if len(digits) == 10:
        digits = "91" + digits
    return f"+{digits}"


def _format_rupees(paise: int) -> str:
    rupees = paise // 100
    rem = paise % 100
    return f"Rs {rupees}" if rem == 0 else f"Rs {rupees}.{rem:02d}"


def parse_owner_command(text: str) -> dict[str, Any] | None:
    """Parse a raw WhatsApp message into a structured owner command or None."""
    if not text:
        return None
    if _CMD_WAITING_RE.match(text):
        return {"command": "WAITING"}
    if _Q_WEEKLY_LOST_RE.search(text):
        return {"command": "WEEKLY_LOST_REPORT"}
    m = _CMD_STOCK_RE.match(text)
    if m:
        return {"command": "STOCK", "item": m.group(1).strip(), "qty": int(m.group(2))}
    m = _CMD_APPROVE_RE.match(text)
    if m:
        return {"command": "APPROVE", "approval_id": m.group(1).strip(), "percent": float(m.group(2))}
    m = _CMD_REJECT_RE.match(text)
    if m:
        return {"command": "REJECT", "approval_id": m.group(1).strip()}
    return None


class OwnerService:
    def __init__(
        self,
        *,
        client: Any,
        db_name: str,
        store_id: str,
        owner_phone: str,
        lost_demand_service: LostDemandService | None = None,
        clock: Callable[[], datetime] = _utcnow,
        approval_ttl_minutes: int = DEFAULT_APPROVAL_TTL_MINUTES,
        max_discount_percent: float = DEFAULT_MAX_DISCOUNT_PERCENT,
        report_phraser: ReportPhraserFn | None = None,
    ) -> None:
        self._client = client
        self._db = client[db_name]
        self.store_id = store_id
        self.owner_phone = normalize_phone(owner_phone)
        if not self.owner_phone:
            raise ValueError("Registered owner_phone is required.")
        self._lost_demand = lost_demand_service or LostDemandService(
            client=client,
            db_name=db_name,
            store_id=store_id,
            clock=clock,
        )
        self._clock = clock
        self._approval_ttl = approval_ttl_minutes
        self._max_discount_percent = float(max_discount_percent)
        self._report_phraser = report_phraser

    def is_registered_owner(self, sender_phone: str | None) -> bool:
        normalized = normalize_phone(sender_phone)
        if not normalized:
            return False
        return hmac.compare_digest(normalized, self.owner_phone)

    def request_discount_approval(
        self,
        *,
        customer_id: str,
        customer_phone: str | None,
        order_or_quote_id: str,
        order_value_paise: int,
        customer_request: str,
        ttl_minutes: int | None = None,
        is_demo: bool = False,
        demo_label: str | None = None,
    ) -> dict[str, Any]:
        """Create a unique pending approval request; do NOT offer any discount yet."""
        if order_value_paise < 0:
            raise ValueError("order_value_paise cannot be negative")
        now = self._clock()
        ttl = ttl_minutes if ttl_minutes is not None else self._approval_ttl
        expires_at = now + timedelta(minutes=ttl)
        approval_id = f"APR-{uuid.uuid4().hex[:8].upper()}"

        doc: dict[str, Any] = {
            "store_id": self.store_id,
            "approval_id": approval_id,
            "action_type": "discount",
            "owner_phone": self.owner_phone,
            "customer_id": customer_id,
            "customer_phone": customer_phone,
            "order_or_quote_id": order_or_quote_id,
            "order_value_paise": int(order_value_paise),
            "customer_request": customer_request.strip(),
            "approved_percent": None,
            "discounted_value_paise": None,
            "status": "pending",
            "expires_at": expires_at,
            "created_at": now,
            "updated_at": now,
            "is_demo": is_demo,
            "demo_label": demo_label,
        }
        self._db["approvals"].insert_one(doc)
        doc.pop("_id", None)

        owner_notification = {
            "to": self.owner_phone,
            "approval_id": approval_id,
            "message": (
                f"Discount approval request {approval_id}\n"
                f"Order/Quote: {order_or_quote_id}\n"
                f"Value: {_format_rupees(order_value_paise)}\n"
                f"Customer request: {customer_request.strip()}\n"
                f"Reply: APPROVE {approval_id} <percent>  OR  REJECT {approval_id}"
            ),
        }
        customer_hold_message = (
            "Discount approval ke liye maine store owner ko bhej diya hai. "
            "Jawab aate hi aapko update karta hoon — tab tak koi discount apply nahi hua hai."
        )
        return {
            "approval": doc,
            "owner_notification": owner_notification,
            "customer_message": customer_hold_message,
        }

    def handle_incoming_message(self, *, sender_phone: str | None, text: str) -> dict[str, Any]:
        """Gate owner commands strictly to the registered owner number.

        Non-owners are ALWAYS routed to `customer_chat` (even if they type a
        command like `STOCK`, `APPROVE`, `REJECT`, or `WAITING`).
        """
        if not self.is_registered_owner(sender_phone):
            return {
                "route": "customer_chat",
                "is_owner_command": False,
                "status": "routed_to_customer_chat",
                "owner_reply": None,
                "customer_notifications": [],
            }

        cmd = parse_owner_command(text)
        if cmd is None:
            return {
                "route": "owner_chat",
                "is_owner_command": False,
                "status": "unknown_owner_command",
                "owner_reply": (
                    "Unknown command. Use: STOCK <item> <qty>, "
                    "APPROVE <id> <percent>, REJECT <id>, or WAITING."
                ),
                "customer_notifications": [],
            }

        if cmd["command"] == "WAITING":
            return self._handle_waiting()
        if cmd["command"] == "WEEKLY_LOST_REPORT":
            return self._handle_weekly_lost_report()
        if cmd["command"] == "STOCK":
            return self._handle_stock(item=cmd["item"], qty=cmd["qty"])
        if cmd["command"] == "APPROVE":
            return self._handle_approve(
                approval_id=cmd["approval_id"],
                percent=cmd["percent"],
            )
        return self._handle_reject(approval_id=cmd["approval_id"])

    def _handle_waiting(self) -> dict[str, Any]:
        pipeline = [
            {
                "$match": {
                    "store_id": self.store_id,
                    "status": {"$in": ["open", "reserved"]},
                }
            },
            {
                "$group": {
                    "_id": "$sku",
                    "product_name": {"$first": "$product_name"},
                    "waiting_count": {"$sum": 1},
                    "total_qty": {"$sum": "$qty"},
                    "total_value_paise": {"$sum": "$value_paise"},
                }
            },
            {"$sort": {"total_value_paise": -1}},
        ]
        rows = list(self._db["lost_demand"].aggregate(pipeline))
        if not rows:
            reply = "Koi waiting customer nahi hai."
        else:
            lines = [
                f"- {r['_id'] or r['product_name']}: {r['waiting_count']} waiting, "
                f"{r['total_qty']} units, {_format_rupees(int(r['total_value_paise']))}"
                for r in rows
            ]
            reply = "Waiting customers:\n" + "\n".join(lines)
        return {
            "route": "owner_command",
            "is_owner_command": True,
            "command": "WAITING",
            "status": "ok",
            "summary": rows,
            "owner_reply": reply,
            "customer_notifications": [],
        }

    def build_weekly_lost_demand_report(self, *, days: int = 7) -> dict[str, Any]:
        """Compute weekly missed sales strictly in code from `lost_demand`."""
        now = self._clock()
        since = now - timedelta(days=days)
        match_week = {
            "store_id": self.store_id,
            "created_at": {"$gte": since, "$lte": now},
        }

        reason_rows = list(
            self._db["lost_demand"].aggregate(
                [
                    {"$match": match_week},
                    {
                        "$group": {
                            "_id": "$reason",
                            "count": {"$sum": 1},
                            "total_qty": {"$sum": "$qty"},
                            "value_paise": {"$sum": "$value_paise"},
                        }
                    },
                    {"$sort": {"value_paise": -1}},
                ]
            )
        )
        by_reason = [
            {
                "reason": r["_id"] or "other",
                "count": int(r["count"]),
                "total_qty": int(r["total_qty"]),
                "value_paise": int(r["value_paise"]),
                "value_rupees": _format_rupees(int(r["value_paise"])),
            }
            for r in reason_rows
        ]
        total_entries = sum(r["count"] for r in by_reason)
        total_value_paise = sum(r["value_paise"] for r in by_reason)

        top_rows = list(
            self._db["lost_demand"].aggregate(
                [
                    {
                        "$match": {
                            **match_week,
                            "status": {"$in": ["open", "reserved"]},
                            "sku": {"$type": "string"},
                        }
                    },
                    {
                        "$group": {
                            "_id": "$sku",
                            "product_name": {"$first": "$product_name"},
                            "waiting_count": {"$sum": 1},
                            "total_qty": {"$sum": "$qty"},
                            "value_paise": {"$sum": "$value_paise"},
                        }
                    },
                    {"$sort": {"value_paise": -1, "total_qty": -1}},
                    {"$limit": 1},
                ]
            )
        )
        top_item = None
        if top_rows:
            t = top_rows[0]
            top_item = {
                "sku": t["_id"],
                "product_name": t.get("product_name") or t["_id"],
                "waiting_count": int(t["waiting_count"]),
                "total_qty": int(t["total_qty"]),
                "value_paise": int(t["value_paise"]),
                "value_rupees": _format_rupees(int(t["value_paise"])),
            }

        return {
            "days": days,
            "since": since.isoformat(),
            "total_entries": total_entries,
            "total_value_paise": total_value_paise,
            "total_value_rupees": _format_rupees(total_value_paise),
            "by_reason": by_reason,
            "top_restock_item": top_item,
        }

    def _handle_weekly_lost_report(self) -> dict[str, Any]:
        report = self.build_weekly_lost_demand_report(days=7)
        if report["total_entries"] == 0:
            default_text = "Pichle 7 din mein koi sale miss nahi hui."
        else:
            reason_parts = [
                f"{r['reason']}: {r['value_rupees']} ({r['count']})"
                for r in report["by_reason"]
            ]
            top = report["top_restock_item"]
            top_line = (
                f" Top restock item: {top['product_name']} ({top['sku']}) — "
                f"{top['total_qty']} units, {top['value_rupees']}."
                if top
                else ""
            )
            default_text = (
                f"Pichle 7 din mein kul {report['total_value_rupees']} "
                f"({report['total_entries']} entries) ki sale miss hui. "
                f"Reason-wise: {', '.join(reason_parts)}.{top_line}"
            )

        reply = default_text
        if self._report_phraser and report["total_entries"] > 0:
            candidate = (self._report_phraser(report, default_text) or "").strip()
            # Guardrail (Hard Rule 2): accept phrased text ONLY if all code-computed
            # rupee amounts appear verbatim — otherwise fall back to exact template.
            required_tokens = [report["total_value_rupees"]] + [
                r["value_rupees"] for r in report["by_reason"]
            ]
            if report["top_restock_item"]:
                required_tokens.append(report["top_restock_item"]["value_rupees"])
            if candidate and all(tok in candidate for tok in required_tokens):
                reply = candidate

        return {
            "route": "owner_command",
            "is_owner_command": True,
            "command": "WEEKLY_LOST_REPORT",
            "status": "ok",
            "report": report,
            "owner_reply": reply,
            "customer_notifications": [],
        }

    def _handle_stock(self, *, item: str, qty: int) -> dict[str, Any]:
        if qty <= 0 or qty > DEFAULT_MAX_RESTOCK_QTY:
            return {
                "route": "owner_command",
                "is_owner_command": True,
                "command": "STOCK",
                "status": "invalid_qty",
                "owner_reply": f"Quantity 1 aur {DEFAULT_MAX_RESTOCK_QTY} ke beech honi chahiye.",
                "customer_notifications": [],
            }

        product = self._db["products"].find_one(
            {
                "store_id": self.store_id,
                "$or": [{"sku": item}, {"name": item}],
            },
            {"_id": 0, "sku": 1, "name": 1},
        )
        if not product:
            return {
                "route": "owner_command",
                "is_owner_command": True,
                "command": "STOCK",
                "status": "product_not_found",
                "owner_reply": f"Product '{item}' nahi mila.",
                "customer_notifications": [],
            }

        alloc = self._lost_demand.restock_and_allocate(sku=product["sku"], added_qty=qty)
        notifications = list(alloc.get("reserved", [])) + list(alloc.get("still_waiting", []))
        reply = (
            f"Restocked {product['sku']} (+{qty}). "
            f"Stock: {alloc['stock_qty']}, Reserved: {alloc['reserved_qty']}, "
            f"Allocated to {len(alloc['reserved'])} customer(s), "
            f"{len(alloc['still_waiting'])} still waiting."
        )
        return {
            "route": "owner_command",
            "is_owner_command": True,
            "command": "STOCK",
            "status": "allocated",
            "allocation": alloc,
            "owner_reply": reply,
            "customer_notifications": notifications,
        }

    def _handle_approve(self, *, approval_id: str, percent: float) -> dict[str, Any]:
        if not math.isfinite(percent) or percent <= 0 or percent > self._max_discount_percent:
            return {
                "route": "owner_command",
                "is_owner_command": True,
                "command": "APPROVE",
                "status": "invalid_percent",
                "owner_reply": (
                    f"Discount percent 0 aur {self._max_discount_percent}% ke beech hona chahiye."
                ),
                "customer_notifications": [],
            }

        now = self._clock()
        existing = self._db["approvals"].find_one(
            {
                "store_id": self.store_id,
                "approval_id": approval_id,
                "owner_phone": self.owner_phone,
            },
            {"_id": 0},
        )
        if not existing:
            return {
                "route": "owner_command",
                "is_owner_command": True,
                "command": "APPROVE",
                "status": "approval_not_found",
                "owner_reply": f"Approval ID {approval_id} nahi mila.",
                "customer_notifications": [],
            }

        if existing["status"] != "pending":
            return {
                "route": "owner_command",
                "is_owner_command": True,
                "command": "APPROVE",
                "status": "approval_already_used",
                "owner_reply": f"Approval ID {approval_id} pehle hi '{existing['status']}' ho chuka hai.",
                "customer_notifications": [],
            }

        if _ensure_aware(existing["expires_at"]) <= now:
            self._db["approvals"].update_one(
                {"store_id": self.store_id, "approval_id": approval_id, "status": "pending"},
                {"$set": {"status": "expired", "updated_at": now}},
            )
            return {
                "route": "owner_command",
                "is_owner_command": True,
                "command": "APPROVE",
                "status": "approval_expired",
                "owner_reply": f"Approval ID {approval_id} expire ho chuka hai.",
                "customer_notifications": [
                    {
                        "type": "approval_timeout",
                        "customer_id": existing["customer_id"],
                        "customer_phone": existing.get("customer_phone"),
                        "approval_id": approval_id,
                        "message": (
                            "Approval mein deri ho gayi hai. Hamari team ka ek member "
                            "jald aapse follow up karega."
                        ),
                    }
                ],
            }

        original_paise = int(existing["order_value_paise"])
        # Integer-safe rounding in paise (computed strictly by code).
        discount_paise = int(round(original_paise * (percent / 100.0)))
        discounted_paise = max(0, original_paise - discount_paise)

        # Atomic single-use transition from pending -> approved.
        upd = self._db["approvals"].update_one(
            {
                "store_id": self.store_id,
                "approval_id": approval_id,
                "owner_phone": self.owner_phone,
                "status": "pending",
                "expires_at": {"$gt": now},
            },
            {
                "$set": {
                    "status": "approved",
                    "approved_percent": float(percent),
                    "discount_paise": discount_paise,
                    "discounted_value_paise": discounted_paise,
                    "decided_at": now,
                    "updated_at": now,
                }
            },
        )
        if upd.matched_count == 0:
            return {
                "route": "owner_command",
                "is_owner_command": True,
                "command": "APPROVE",
                "status": "approval_already_used",
                "owner_reply": f"Approval ID {approval_id} ab pending nahi hai.",
                "customer_notifications": [],
            }

        cust_msg = (
            f"Store owner ne {existing['order_or_quote_id']} par {percent:g}% discount "
            f"approve kar diya hai! Naya total: {_format_rupees(discounted_paise)} "
            f"(pehle {_format_rupees(original_paise)}). Confirm karne ke liye 'Haan' likhein."
        )
        return {
            "route": "owner_command",
            "is_owner_command": True,
            "command": "APPROVE",
            "status": "approved",
            "approval_id": approval_id,
            "approved_percent": float(percent),
            "discounted_value_paise": discounted_paise,
            "owner_reply": (
                f"Approved {approval_id}: {percent:g}% off. "
                f"New value: {_format_rupees(discounted_paise)}. Customer notified."
            ),
            "customer_notifications": [
                {
                    "type": "discount_approved",
                    "customer_id": existing["customer_id"],
                    "customer_phone": existing.get("customer_phone"),
                    "approval_id": approval_id,
                    "order_or_quote_id": existing["order_or_quote_id"],
                    "approved_percent": float(percent),
                    "discounted_value_paise": discounted_paise,
                    "message": cust_msg,
                }
            ],
        }

    def _handle_reject(self, *, approval_id: str) -> dict[str, Any]:
        now = self._clock()
        existing = self._db["approvals"].find_one(
            {
                "store_id": self.store_id,
                "approval_id": approval_id,
                "owner_phone": self.owner_phone,
            },
            {"_id": 0},
        )
        if not existing:
            return {
                "route": "owner_command",
                "is_owner_command": True,
                "command": "REJECT",
                "status": "approval_not_found",
                "owner_reply": f"Approval ID {approval_id} nahi mila.",
                "customer_notifications": [],
            }

        if existing["status"] != "pending":
            return {
                "route": "owner_command",
                "is_owner_command": True,
                "command": "REJECT",
                "status": "approval_already_used",
                "owner_reply": f"Approval ID {approval_id} pehle hi '{existing['status']}' ho chuka hai.",
                "customer_notifications": [],
            }

        if _ensure_aware(existing["expires_at"]) <= now:
            self._db["approvals"].update_one(
                {"store_id": self.store_id, "approval_id": approval_id, "status": "pending"},
                {"$set": {"status": "expired", "updated_at": now}},
            )
            return {
                "route": "owner_command",
                "is_owner_command": True,
                "command": "REJECT",
                "status": "approval_expired",
                "owner_reply": f"Approval ID {approval_id} expire ho chuka hai.",
                "customer_notifications": [
                    {
                        "type": "approval_timeout",
                        "customer_id": existing["customer_id"],
                        "customer_phone": existing.get("customer_phone"),
                        "approval_id": approval_id,
                        "message": (
                            "Approval mein deri ho gayi hai. Hamari team ka ek member "
                            "jald aapse follow up karega."
                        ),
                    }
                ],
            }

        upd = self._db["approvals"].update_one(
            {
                "store_id": self.store_id,
                "approval_id": approval_id,
                "owner_phone": self.owner_phone,
                "status": "pending",
            },
            {"$set": {"status": "rejected", "decided_at": now, "updated_at": now}},
        )
        if upd.matched_count == 0:
            return {
                "route": "owner_command",
                "is_owner_command": True,
                "command": "REJECT",
                "status": "approval_already_used",
                "owner_reply": f"Approval ID {approval_id} ab pending nahi hai.",
                "customer_notifications": [],
            }

        cust_msg = (
            f"Maaf kijiye, {existing['order_or_quote_id']} par extra discount available nahi hai. "
            f"Regular total {_format_rupees(int(existing['order_value_paise']))} par order "
            "continue karna chahte hain?"
        )
        return {
            "route": "owner_command",
            "is_owner_command": True,
            "command": "REJECT",
            "status": "rejected",
            "approval_id": approval_id,
            "owner_reply": f"Rejected {approval_id}. Customer notified.",
            "customer_notifications": [
                {
                    "type": "discount_rejected",
                    "customer_id": existing["customer_id"],
                    "customer_phone": existing.get("customer_phone"),
                    "approval_id": approval_id,
                    "order_or_quote_id": existing["order_or_quote_id"],
                    "message": cust_msg,
                }
            ],
        }

    def expire_pending_approvals(self) -> list[dict[str, Any]]:
        """Expire timed-out pending approvals and notify customers a human will follow up."""
        now = self._clock()
        stale = list(
            self._db["approvals"]
            .find(
                {
                    "store_id": self.store_id,
                    "status": "pending",
                    "expires_at": {"$lte": now},
                },
                {"_id": 0},
            )
            .sort("expires_at", ASCENDING)
        )
        notifications: list[dict[str, Any]] = []
        for req in stale:
            flip = self._db["approvals"].update_one(
                {
                    "store_id": self.store_id,
                    "approval_id": req["approval_id"],
                    "status": "pending",
                },
                {"$set": {"status": "expired", "updated_at": now}},
            )
            if flip.matched_count == 1:
                notifications.append(
                    {
                        "type": "approval_timeout",
                        "customer_id": req["customer_id"],
                        "customer_phone": req.get("customer_phone"),
                        "approval_id": req["approval_id"],
                        "order_or_quote_id": req["order_or_quote_id"],
                        "message": (
                            "Hamare store owner ka jawab abhi nahi aaya hai. "
                            "Hamari team ka ek human member jald aapse follow up karega."
                        ),
                    }
                )
        return notifications

