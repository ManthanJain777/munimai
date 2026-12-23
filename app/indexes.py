"""Single source of truth for MunimAI MongoDB collections, validators, and indexes.

All 10 core collections enforce:
  - Hard Rule 5: `store_id` is required (non-empty string) on every document.
  - Hard Rule 6: Inventory and slot counters cannot go negative.
  - Hard Rule 7: Unique keys enforce idempotent events, quotes, orders, and follow-ups.
"""

from dataclasses import dataclass
from typing import Any

from pymongo import ASCENDING, DESCENDING, TEXT
from pymongo.database import Database
from pymongo.errors import OperationFailure


@dataclass(frozen=True)
class IndexSpec:
    name: str
    keys: list[tuple[str, Any]]
    reason: str
    unique: bool = False
    partial_filter_expression: dict[str, Any] | None = None


@dataclass(frozen=True)
class CollectionSpec:
    name: str
    description: str
    validator: dict[str, Any]
    indexes: list[IndexSpec]


def _store_id_validator(
    extra_required: list[str] | None = None,
    extra_properties: dict[str, Any] | None = None,
) -> dict[str, Any]:
    required = ["store_id"] + (extra_required or [])
    properties: dict[str, Any] = {
        "store_id": {"bsonType": "string", "minLength": 1},
        "is_demo": {"bsonType": "bool"},
        "demo_label": {"bsonType": ["string", "null"]},
    }
    if extra_properties:
        properties.update(extra_properties)
    return {
        "$jsonSchema": {
            "bsonType": "object",
            "required": required,
            "properties": properties,
        }
    }


COLLECTION_SPECS: list[CollectionSpec] = [
    CollectionSpec(
        name="products",
        description="Store SKU catalogue with integer paise prices and non-negative atomic stock counters.",
        validator=_store_id_validator(
            extra_required=["sku", "name", "price_paise", "stock_qty", "reserved_qty"],
            extra_properties={
                "sku": {"bsonType": "string", "minLength": 1},
                "name": {"bsonType": "string", "minLength": 1},
                "price_paise": {"bsonType": ["int", "long"], "minimum": 0},
                "stock_qty": {"bsonType": ["int", "long"], "minimum": 0},
                "reserved_qty": {"bsonType": ["int", "long"], "minimum": 0},
            },
        ),
        indexes=[
            IndexSpec(
                name="uq_products_store_sku",
                keys=[("store_id", ASCENDING), ("sku", ASCENDING)],
                unique=True,
                reason="One SKU per store; prevents duplicate catalogue rows and enables idempotent seeding.",
            ),
            IndexSpec(
                name="idx_products_store_category_price",
                keys=[
                    ("store_id", ASCENDING),
                    ("category", ASCENDING),
                    ("is_active", ASCENDING),
                    ("price_paise", ASCENDING),
                ],
                reason="Fast category browsing and finding cheaper alternatives (e.g., second cooking oil) in code.",
            ),
            IndexSpec(
                name="idx_products_store_brand_active",
                keys=[("store_id", ASCENDING), ("brand", ASCENDING), ("is_active", ASCENDING)],
                reason="Fast brand lookup for exact/variant SKU matching.",
            ),
            IndexSpec(
                name="idx_products_text_search",
                keys=[
                    ("name", TEXT),
                    ("brand", TEXT),
                    ("category", TEXT),
                    ("aliases", TEXT),
                ],
                reason="Candidate lookup across Hindi/Hinglish/English product names and aliases before code validates SKU/price/stock.",
            ),
            IndexSpec(
                name="idx_products_store_is_demo",
                keys=[("store_id", ASCENDING), ("is_demo", ASCENDING)],
                reason="Safe reset/reload of demo catalogue records without touching real data.",
            ),
        ],
    ),
    CollectionSpec(
        name="customers",
        description="Per-store customer records with opt-in, STOP, 24h WhatsApp window, and Kipps contact link.",
        validator=_store_id_validator(
            extra_required=["phone_number", "opt_in_status"],
            extra_properties={
                "phone_number": {"bsonType": "string", "minLength": 1},
                "opt_in_status": {"enum": ["opted_in", "opted_out", "unknown"]},
            },
        ),
        indexes=[
            IndexSpec(
                name="uq_customers_store_phone",
                keys=[("store_id", ASCENDING), ("phone_number", ASCENDING)],
                unique=True,
                reason="One customer profile per phone number per store; prevents duplicate customer records.",
            ),
            IndexSpec(
                name="uq_customers_store_kipps_contact",
                keys=[("store_id", ASCENDING), ("kipps_contact_id", ASCENDING)],
                unique=True,
                partial_filter_expression={"kipps_contact_id": {"$type": "string"}},
                reason="1:1 link to Kipps Contact UUID when synced; ignores unsynced customers lacking kipps_contact_id.",
            ),
            IndexSpec(
                name="idx_customers_store_opt_in_window",
                keys=[
                    ("store_id", ASCENDING),
                    ("opt_in_status", ASCENDING),
                    ("last_inbound_at", DESCENDING),
                ],
                reason="Fast guardrail check for opt-in, STOP compliance, and 24-hour WhatsApp messaging window.",
            ),
            IndexSpec(
                name="idx_customers_store_is_demo",
                keys=[("store_id", ASCENDING), ("is_demo", ASCENDING)],
                reason="Safe reset/reload of demo customer records.",
            ),
        ],
    ),
    CollectionSpec(
        name="quotes",
        description="Code-calculated, time-limited price/stock/slot quotes awaiting explicit customer confirmation.",
        validator=_store_id_validator(
            extra_required=["quote_id", "customer_id", "status", "total_paise", "expires_at"],
            extra_properties={
                "quote_id": {"bsonType": "string", "minLength": 1},
                "customer_id": {"bsonType": "string", "minLength": 1},
                "status": {"enum": ["active", "confirmed", "expired", "cancelled"]},
                "total_paise": {"bsonType": ["int", "long"], "minimum": 0},
            },
        ),
        indexes=[
            IndexSpec(
                name="uq_quotes_store_quote_id",
                keys=[("store_id", ASCENDING), ("quote_id", ASCENDING)],
                unique=True,
                reason="Orders must confirm a specific, unique, unexpired quote per store.",
            ),
            IndexSpec(
                name="idx_quotes_store_customer_status_exp",
                keys=[
                    ("store_id", ASCENDING),
                    ("customer_id", ASCENDING),
                    ("status", ASCENDING),
                    ("expires_at", DESCENDING),
                ],
                reason="Quickly locate a customer's active unexpired quote when they reply YES/confirm.",
            ),
            IndexSpec(
                name="idx_quotes_store_status_exp",
                keys=[("store_id", ASCENDING), ("status", ASCENDING), ("expires_at", ASCENDING)],
                reason="Efficient expiry sweep for stale active quotes.",
            ),
            IndexSpec(
                name="idx_quotes_store_is_demo",
                keys=[("store_id", ASCENDING), ("is_demo", ASCENDING)],
                reason="Safe reset/reload of demo quotes.",
            ),
        ],
    ),
    CollectionSpec(
        name="orders",
        description="Confirmed orders created strictly from an unexpired quote.",
        validator=_store_id_validator(
            extra_required=["order_id", "quote_id", "customer_id", "status", "total_paise"],
            extra_properties={
                "order_id": {"bsonType": "string", "minLength": 1},
                "quote_id": {"bsonType": "string", "minLength": 1},
                "customer_id": {"bsonType": "string", "minLength": 1},
                "total_paise": {"bsonType": ["int", "long"], "minimum": 0},
            },
        ),
        indexes=[
            IndexSpec(
                name="uq_orders_store_order_id",
                keys=[("store_id", ASCENDING), ("order_id", ASCENDING)],
                unique=True,
                reason="Canonical order identifier unique within each store.",
            ),
            IndexSpec(
                name="uq_orders_store_quote_id",
                keys=[("store_id", ASCENDING), ("quote_id", ASCENDING)],
                unique=True,
                reason="Guarantees one quote can produce at most one order (prevents double confirmation).",
            ),
            IndexSpec(
                name="uq_orders_store_idempotency_key",
                keys=[("store_id", ASCENDING), ("idempotency_key", ASCENDING)],
                unique=True,
                partial_filter_expression={"idempotency_key": {"$type": "string"}},
                reason="Prevents webhook retries from creating duplicate orders when an idempotency key is provided.",
            ),
            IndexSpec(
                name="idx_orders_store_customer_created",
                keys=[("store_id", ASCENDING), ("customer_id", ASCENDING), ("created_at", DESCENDING)],
                reason="Customer order history lookup.",
            ),
            IndexSpec(
                name="idx_orders_store_status_created",
                keys=[("store_id", ASCENDING), ("status", ASCENDING), ("created_at", ASCENDING)],
                reason="Store fulfillment queue sorted oldest-first.",
            ),
            IndexSpec(
                name="idx_orders_store_is_demo",
                keys=[("store_id", ASCENDING), ("is_demo", ASCENDING)],
                reason="Safe reset/reload of demo orders.",
            ),
        ],
    ),
    CollectionSpec(
        name="slots",
        description="Delivery/pickup time slots with non-negative capacity and atomic booked_count.",
        validator=_store_id_validator(
            extra_required=["slot_id", "slot_date", "capacity", "booked_count"],
            extra_properties={
                "slot_id": {"bsonType": "string", "minLength": 1},
                "slot_date": {"bsonType": "string", "minLength": 1},
                "capacity": {"bsonType": ["int", "long"], "minimum": 0},
                "booked_count": {"bsonType": ["int", "long"], "minimum": 0},
            },
        ),
        indexes=[
            IndexSpec(
                name="uq_slots_store_slot_id",
                keys=[("store_id", ASCENDING), ("slot_id", ASCENDING)],
                unique=True,
                reason="Canonical delivery/pickup slot identifier per store.",
            ),
            IndexSpec(
                name="idx_slots_store_date_status",
                keys=[
                    ("store_id", ASCENDING),
                    ("slot_date", ASCENDING),
                    ("status", ASCENDING),
                    ("booked_count", ASCENDING),
                ],
                reason="Fast lookup of open delivery slots for a given date.",
            ),
            IndexSpec(
                name="idx_slots_store_is_demo",
                keys=[("store_id", ASCENDING), ("is_demo", ASCENDING)],
                reason="Safe reset/reload of demo delivery slots.",
            ),
        ],
    ),
    CollectionSpec(
        name="lost_demand",
        description="Lost Demand Ledger recording every failed or partial sale for restock/win-back.",
        validator=_store_id_validator(
            extra_required=["lost_demand_id", "reason", "status"],
            extra_properties={
                "lost_demand_id": {"bsonType": "string", "minLength": 1},
                "reason": {
                    "enum": [
                        "out_of_stock",
                        "insufficient_stock",
                        "price_too_high",
                        "slot_full",
                        "no_reply",
                        "unknown_item",
                        "quote_expired",
                        "customer_cancelled",
                        "other",
                    ]
                },
                "status": {"enum": ["open", "reserved", "notified", "won_back", "dismissed"]},
            },
        ),
        indexes=[
            IndexSpec(
                name="uq_lost_demand_store_entry_id",
                keys=[("store_id", ASCENDING), ("lost_demand_id", ASCENDING)],
                unique=True,
                reason="Unique ledger entry per failed sale; prevents duplicate recording on retries.",
            ),
            IndexSpec(
                name="uq_lost_demand_store_idempotency_key",
                keys=[("store_id", ASCENDING), ("idempotency_key", ASCENDING)],
                unique=True,
                partial_filter_expression={"idempotency_key": {"$type": "string"}},
                reason="Prevents duplicate active demand entries from retried API requests.",
            ),
            IndexSpec(
                name="idx_lost_demand_store_sku_status",
                keys=[
                    ("store_id", ASCENDING),
                    ("sku", ASCENDING),
                    ("status", ASCENDING),
                    ("created_at", DESCENDING),
                ],
                reason="Aggregate unmet demand per SKU and select open entries to win back on restock.",
            ),
            IndexSpec(
                name="idx_lost_demand_store_reason_created",
                keys=[("store_id", ASCENDING), ("reason", ASCENDING), ("created_at", DESCENDING)],
                reason="Reporting/analytics grouped by lost-sale reason.",
            ),
            IndexSpec(
                name="idx_lost_demand_store_customer_created",
                keys=[("store_id", ASCENDING), ("customer_id", ASCENDING), ("created_at", DESCENDING)],
                reason="Check recent lost-demand events per customer to avoid over-messaging.",
            ),
            IndexSpec(
                name="idx_lost_demand_store_is_demo",
                keys=[("store_id", ASCENDING), ("is_demo", ASCENDING)],
                reason="Safe reset/reload of demo lost-demand rows.",
            ),
        ],
    ),
    CollectionSpec(
        name="reservations",
        description="Temporary atomic stock/slot holds tied to active quotes so concurrent orders never oversell.",
        validator=_store_id_validator(
            extra_required=["reservation_id", "quote_id", "resource_type", "resource_id", "qty", "status"],
            extra_properties={
                "reservation_id": {"bsonType": "string", "minLength": 1},
                "quote_id": {"bsonType": "string", "minLength": 1},
                "resource_type": {"enum": ["product", "slot"]},
                "resource_id": {"bsonType": "string", "minLength": 1},
                "qty": {"bsonType": ["int", "long"], "minimum": 1},
                "status": {"enum": ["held", "committed", "released", "expired"]},
            },
        ),
        indexes=[
            IndexSpec(
                name="uq_reservations_store_res_id",
                keys=[("store_id", ASCENDING), ("reservation_id", ASCENDING)],
                unique=True,
                reason="Canonical reservation identifier per store.",
            ),
            IndexSpec(
                name="uq_reservations_store_quote_resource",
                keys=[
                    ("store_id", ASCENDING),
                    ("quote_id", ASCENDING),
                    ("resource_type", ASCENDING),
                    ("resource_id", ASCENDING),
                ],
                unique=True,
                reason="Prevents the same quote from holding the same SKU or delivery slot twice.",
            ),
            IndexSpec(
                name="idx_reservations_store_status_exp",
                keys=[("store_id", ASCENDING), ("status", ASCENDING), ("expires_at", ASCENDING)],
                reason="Efficiently reclaim expired holds so stock and slot capacity do not leak.",
            ),
            IndexSpec(
                name="idx_reservations_store_is_demo",
                keys=[("store_id", ASCENDING), ("is_demo", ASCENDING)],
                reason="Safe reset/reload of demo reservations.",
            ),
        ],
    ),
    CollectionSpec(
        name="approvals",
        description="Owner-only approval requests (discounts, restocks, bulk win-back campaigns).",
        validator=_store_id_validator(
            extra_required=["approval_id", "action_type", "owner_phone", "status"],
            extra_properties={
                "approval_id": {"bsonType": "string", "minLength": 1},
                "action_type": {"bsonType": "string", "minLength": 1},
                "owner_phone": {"bsonType": "string", "minLength": 1},
                "status": {"enum": ["pending", "approved", "rejected", "expired"]},
            },
        ),
        indexes=[
            IndexSpec(
                name="uq_approvals_store_approval_id",
                keys=[("store_id", ASCENDING), ("approval_id", ASCENDING)],
                unique=True,
                reason="Canonical approval identifier per store.",
            ),
            IndexSpec(
                name="idx_approvals_store_owner_status",
                keys=[("store_id", ASCENDING), ("owner_phone", ASCENDING), ("status", ASCENDING)],
                reason="Enforces Hard Rule 8: lookup pending approvals scoped to the registered owner number.",
            ),
            IndexSpec(
                name="idx_approvals_store_status_exp",
                keys=[("store_id", ASCENDING), ("status", ASCENDING), ("expires_at", ASCENDING)],
                reason="Expire unanswered owner approvals cleanly.",
            ),
            IndexSpec(
                name="idx_approvals_store_is_demo",
                keys=[("store_id", ASCENDING), ("is_demo", ASCENDING)],
                reason="Safe reset/reload of demo approvals.",
            ),
        ],
    ),
    CollectionSpec(
        name="followups",
        description="Scheduled win-back and restock follow-up jobs respecting opt-in, STOP, and 24h template rules.",
        validator=_store_id_validator(
            extra_required=["followup_id", "customer_id", "channel", "status", "scheduled_at"],
            extra_properties={
                "followup_id": {"bsonType": "string", "minLength": 1},
                "customer_id": {"bsonType": "string", "minLength": 1},
                "channel": {"enum": ["whatsapp_freeform", "whatsapp_template"]},
                "status": {
                    "enum": [
                        "pending",
                        "processing",
                        "sent",
                        "skipped_opt_out",
                        "skipped_no_template",
                        "failed",
                        "cancelled",
                    ]
                },
            },
        ),
        indexes=[
            IndexSpec(
                name="uq_followups_store_followup_id",
                keys=[("store_id", ASCENDING), ("followup_id", ASCENDING)],
                unique=True,
                reason="Canonical follow-up job identifier per store.",
            ),
            IndexSpec(
                name="uq_followups_store_dedupe_key",
                keys=[("store_id", ASCENDING), ("dedupe_key", ASCENDING)],
                unique=True,
                partial_filter_expression={"dedupe_key": {"$type": "string"}},
                reason="Prevents duplicate win-back messages for the same customer and trigger event.",
            ),
            IndexSpec(
                name="idx_followups_store_status_due",
                keys=[("store_id", ASCENDING), ("status", ASCENDING), ("scheduled_at", ASCENDING)],
                reason="Scheduler query for due pending follow-ups.",
            ),
            IndexSpec(
                name="idx_followups_store_is_demo",
                keys=[("store_id", ASCENDING), ("is_demo", ASCENDING)],
                reason="Safe reset/reload of demo follow-ups.",
            ),
        ],
    ),
    CollectionSpec(
        name="events",
        description="Normalized, idempotent domain and webhook events (complementing raw_events sniffer storage).",
        validator=_store_id_validator(
            extra_required=["event_id", "event_type"],
            extra_properties={
                "event_id": {"bsonType": "string", "minLength": 1},
                "event_type": {"bsonType": "string", "minLength": 1},
            },
        ),
        indexes=[
            IndexSpec(
                name="uq_events_store_event_id",
                keys=[("store_id", ASCENDING), ("event_id", ASCENDING)],
                unique=True,
                reason="Enforces Hard Rule 7: webhook and domain event processing is idempotent per store.",
            ),
            IndexSpec(
                name="idx_events_store_type_received",
                keys=[("store_id", ASCENDING), ("event_type", ASCENDING), ("received_at", DESCENDING)],
                reason="Audit trail and replay filtering by event type.",
            ),
            IndexSpec(
                name="idx_events_store_customer_received",
                keys=[("store_id", ASCENDING), ("customer_id", ASCENDING), ("received_at", DESCENDING)],
                reason="Reconstruct a customer's chronological interaction timeline.",
            ),
            IndexSpec(
                name="idx_events_store_is_demo",
                keys=[("store_id", ASCENDING), ("is_demo", ASCENDING)],
                reason="Safe reset/reload of demo events.",
            ),
        ],
    ),
]


def setup_collections_and_indexes(db: Database) -> dict[str, list[dict[str, Any]]]:
    """Idempotently create collections, apply JSON schema validators, and ensure indexes."""
    existing = set(db.list_collection_names())
    summary: dict[str, list[dict[str, Any]]] = {}

    for spec in COLLECTION_SPECS:
        if spec.name not in existing:
            db.create_collection(
                spec.name,
                validator=spec.validator,
                validationLevel="strict",
            )
        else:
            try:
                db.command(
                    {
                        "collMod": spec.name,
                        "validator": spec.validator,
                        "validationLevel": "strict",
                    }
                )
            except OperationFailure as exc:
                # Some hosted tiers/roles may restrict collMod; surface loudly instead of hiding.
                raise RuntimeError(f"Failed to update validator for {spec.name}: {exc}") from exc

        col = db[spec.name]
        created: list[dict[str, Any]] = []
        for idx in spec.indexes:
            kwargs: dict[str, Any] = {"name": idx.name, "unique": idx.unique}
            if idx.partial_filter_expression is not None:
                kwargs["partialFilterExpression"] = idx.partial_filter_expression
            col.create_index(idx.keys, **kwargs)
            created.append(
                {
                    "name": idx.name,
                    "keys": idx.keys,
                    "unique": idx.unique,
                    "partial_filter_expression": idx.partial_filter_expression,
                    "reason": idx.reason,
                }
            )
        summary[spec.name] = created

    return summary

