# Database Schema & Indexes

Single source of truth: [`app/indexes.py`](../app/indexes.py) (10 core collections, strict `$jsonSchema` validation, **44 custom indexes**) plus `raw_events` from [`app/db.py`](../app/db.py).

Every core collection requires `store_id` (non-empty string) and defines optional `is_demo` (`bool`) and `demo_label` (`string | null`). Monetary values are stored as **integer paise** (`price_paise`, `total_paise`, `value_paise`).

## Setup Script

```bash
python scripts/setup_indexes.py
```

`setup_collections_and_indexes(db)` is **non-destructive**: it creates missing collections with `validationLevel: "strict"`, updates validators via `collMod`, and calls `create_index()` idempotently. It does **not** delete or modify documents.

---

## Core Collections (10)

### 1. `products`
Store SKU catalogue with non-negative stock and reservation counters.
- **Required fields:** `store_id`, `sku`, `name`, `price_paise` (`>= 0`), `stock_qty` (`>= 0`), `reserved_qty` (`>= 0`).
- **Indexes (5):**
  - `UNIQUE uq_products_store_sku` (`store_id`, `sku`)
  - `idx_products_store_category_price` (`store_id`, `category`, `is_active`, `price_paise`)
  - `idx_products_store_brand_active` (`store_id`, `brand`, `is_active`)
  - `idx_products_text_search` (`name`, `brand`, `category`, `aliases` — text)
  - `idx_products_store_is_demo` (`store_id`, `is_demo`)

### 2. `customers`
Per-store customer profile storing global opt-in status (`opted_in` / `opted_out` / `unknown`), `last_inbound_at` (for 24-hour WhatsApp window checks), and optional Kipps Contact link.
- **Required fields:** `store_id`, `phone_number`, `opt_in_status` (`enum: ["opted_in", "opted_out", "unknown"]`).
- **Indexes (4):**
  - `UNIQUE uq_customers_store_phone` (`store_id`, `phone_number`)
  - `UNIQUE uq_customers_store_kipps_contact` (`store_id`, `kipps_contact_id`) — partial: `kipps_contact_id` is string
  - `idx_customers_store_opt_in_window` (`store_id`, `opt_in_status`, `last_inbound_at DESC`)
  - `idx_customers_store_is_demo` (`store_id`, `is_demo`)

> **Consent separation:** Recording product-specific Lost Demand notification consent does **not** change `customers.opt_in_status`. Global `STOP` sets `opt_in_status = "opted_out"`.

### 3. `quotes`
Code-calculated, expiring quotes bound to `(store_id, customer_id)`.
- **Required fields:** `store_id`, `quote_id`, `customer_id`, `status` (`enum: ["active", "confirmed", "expired", "cancelled"]`), `total_paise` (`>= 0`), `expires_at`.
- **Indexes (4):**
  - `UNIQUE uq_quotes_store_quote_id` (`store_id`, `quote_id`)
  - `idx_quotes_store_customer_status_exp` (`store_id`, `customer_id`, `status`, `expires_at DESC`)
  - `idx_quotes_store_status_exp` (`store_id`, `status`, `expires_at`)
  - `idx_quotes_store_is_demo` (`store_id`, `is_demo`)

### 4. `orders`
Confirmed/fulfilled orders created strictly from an unexpired quote or held restock reservation.
- **Required fields:** `store_id`, `order_id`, `quote_id`, `customer_id`, `status`, `total_paise` (`>= 0`).
- **Indexes (6):**
  - `UNIQUE uq_orders_store_order_id` (`store_id`, `order_id`)
  - `UNIQUE uq_orders_store_quote_id` (`store_id`, `quote_id`) — guarantees at most one order per quote
  - `UNIQUE uq_orders_store_idempotency_key` (`store_id`, `idempotency_key`) — partial: `idempotency_key` is string
  - `idx_orders_store_customer_created` (`store_id`, `customer_id`, `created_at DESC`)
  - `idx_orders_store_status_created` (`store_id`, `status`, `created_at`)
  - `idx_orders_store_is_demo` (`store_id`, `is_demo`)

### 5. `slots`
Delivery/pickup slots with non-negative counters.
- **Required fields:** `store_id`, `slot_id`, `slot_date`, `capacity` (`>= 0`), `booked_count` (`>= 0`).
- **Indexes (3):**
  - `UNIQUE uq_slots_store_slot_id` (`store_id`, `slot_id`)
  - `idx_slots_store_date_status` (`store_id`, `slot_date`, `status`, `booked_count`)
  - `idx_slots_store_is_demo` (`store_id`, `is_demo`)

### 6. `lost_demand`
Lost Demand Ledger recording failed sales, consent state, FIFO queue order, and won-back revenue.
- **Required fields:** `store_id`, `lost_demand_id`, `reason` (`enum: ["out_of_stock", "insufficient_stock", "price_too_high", "slot_full", "no_reply", "unknown_item", "quote_expired", "customer_cancelled", "other"]`), `status` (`enum: ["open", "reserved", "notified", "won_back", "dismissed"]`).
- **Indexes (6):**
  - `UNIQUE uq_lost_demand_store_entry_id` (`store_id`, `lost_demand_id`)
  - `UNIQUE uq_lost_demand_store_idempotency_key` (`store_id`, `idempotency_key`) — partial: `idempotency_key` is string
  - `idx_lost_demand_store_sku_status` (`store_id`, `sku`, `status`, `created_at DESC`)
  - `idx_lost_demand_store_reason_created` (`store_id`, `reason`, `created_at DESC`)
  - `idx_lost_demand_store_customer_created` (`store_id`, `customer_id`, `created_at DESC`)
  - `idx_lost_demand_store_is_demo` (`store_id`, `is_demo`)

### 7. `reservations`
Temporary atomic stock/slot holds (default 2-hour TTL for restock allocations).
- **Required fields:** `store_id`, `reservation_id`, `quote_id`, `resource_type` (`enum: ["product", "slot"]`), `resource_id`, `qty` (`>= 1`), `status` (`enum: ["held", "committed", "released", "expired"]`).
- **Indexes (4):**
  - `UNIQUE uq_reservations_store_res_id` (`store_id`, `reservation_id`)
  - `UNIQUE uq_reservations_store_quote_resource` (`store_id`, `quote_id`, `resource_type`, `resource_id`)
  - `idx_reservations_store_status_exp` (`store_id`, `status`, `expires_at`)
  - `idx_reservations_store_is_demo` (`store_id`, `is_demo`)

### 8. `approvals`
Owner-only single-use approval records (used by `app/owner.py`; HTTP route disabled).
- **Required fields:** `store_id`, `approval_id`, `action_type`, `owner_phone`, `status` (`enum: ["pending", "approved", "rejected", "expired"]`).
- **Indexes (4):**
  - `UNIQUE uq_approvals_store_approval_id` (`store_id`, `approval_id`)
  - `idx_approvals_store_owner_status` (`store_id`, `owner_phone`, `status`)
  - `idx_approvals_store_status_exp` (`store_id`, `status`, `expires_at`)
  - `idx_approvals_store_is_demo` (`store_id`, `is_demo`)

### 9. `followups`
Scheduled win-back / reminder jobs respecting opt-in, `STOP`, retry limits, and 24-hour window rules.
- **Required fields:** `store_id`, `followup_id`, `customer_id`, `channel` (`enum: ["whatsapp_freeform", "whatsapp_template"]`), `status` (`enum: ["pending", "processing", "sent", "skipped_opt_out", "skipped_no_template", "failed", "cancelled"]`), `scheduled_at`.
- **Indexes (4):**
  - `UNIQUE uq_followups_store_followup_id` (`store_id`, `followup_id`)
  - `UNIQUE uq_followups_store_dedupe_key` (`store_id`, `dedupe_key`) — partial: `dedupe_key` is string
  - `idx_followups_store_status_due` (`store_id`, `status`, `scheduled_at`)
  - `idx_followups_store_is_demo` (`store_id`, `is_demo`)

### 10. `events`
Normalized idempotent domain/webhook event records.
- **Required fields:** `store_id`, `event_id`, `event_type`.
- **Indexes (4):**
  - `UNIQUE uq_events_store_event_id` (`store_id`, `event_id`)
  - `idx_events_store_type_received` (`store_id`, `event_type`, `received_at DESC`)
  - `idx_events_store_customer_received` (`store_id`, `customer_id`, `received_at DESC`)
  - `idx_events_store_is_demo` (`store_id`, `is_demo`)

---

## Auxiliary Collection: `raw_events` (`app/db.py`)

Used by the temporary `POST /webhooks/sniffer` endpoint when `SNIFFER_ENABLED=true`. Stores raw headers, query params, body, SHA-256 payload hash, and `signature_verified`.
- **Indexes (2):**
  - `UNIQUE uq_raw_events_store_event_id` (`store_id`, `event_id`)
  - `idx_raw_events_store_received_at` (`store_id`, `received_at`)

---

## Demo Data Metadata Propagation

- `OrderService.create_quote()` derives `is_demo` / `demo_label` from the product and slot documents (preserving explicit/custom labels).
- `OrderService.confirm_quote()` also propagates demo metadata if a slot override selects a demo slot, without overwriting custom labels.
- `LostDemandService.record_lost_demand()` propagates `is_demo` / `demo_label` from `products` (preserving explicit/custom labels) and carries them onto reservations and recovered orders.
- Historical demo-store order `ORD-710AA4CEBB` (placed before the metadata fix) remains untouched (`is_demo: false`, `demo_label: null`).

