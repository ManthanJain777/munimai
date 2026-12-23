# API Reference

Complete reference for all **17 HTTP routes** registered by `create_app()` in [`app/main.py`](../app/main.py) and [`app/api_routes.py`](../app/api_routes.py).

- **Machine-readable schema:** [`docs/openapi.json`](./openapi.json) (generated directly from `app.main.app.openapi()`)
- **Kipps-specific wiring guide:** [`docs/kipps_agent_functions.md`](./kipps_agent_functions.md)

## Conventions (all `/api/*` routes)

- **Auth header:** `X-MunimAI-Api-Key: <MUNIMAI_API_KEY>` (constant-time `hmac.compare_digest`). Missing or invalid key returns **HTTP `401`**:
  ```json
  {
    "ok": false,
    "error": { "code": "unauthorized", "message": "Invalid or missing API key." }
  }
  ```
- **Rate limit:** Default `60` requests / `60s` per client IP (`429` with `Retry-After`).
- **Phone normalization:** Accepts 10-digit, `0`-prefixed, `91`-prefixed, `+91`, spaces/dashes/parens/dots; validates `^\+91[6-9]\d{9}$`. Full phone numbers are **never** returned in responses or logged.
- **Validation errors (`422`):** Uses `extra="forbid"` on every request model; returns `status: "validation_error"` with `data.invalid_fields` and **deliberately omits submitted values** from logs and responses.
- **Unhandled errors (`500`):** Returns generic `status: "internal_error"` with zero stack traces, URIs, or secrets.
- **Standard envelope:**
  ```json
  {
    "ok": true,
    "status": "<status_code>",
    "data": {},
    "message_for_customer": "<short Hinglish text>",
    "next_action": "<agent hint>",
    "error": null
  }
  ```

---

## 1. Customer & Sales API (`/api/*`)

### `GET /api/slots`
Returns only open delivery slots where `booked_count < capacity`.
- **Response `data`:** `{ "slots": [{ "slot_id", "label", "slot_date", "window", "remaining_capacity" }] }`
- **Statuses:** `available`, `slot_full` (when `slots` is empty).

### `POST /api/products/search`
Read-only Hinglish/English catalogue search with cheaper in-stock alternatives.
- **Model (`ProductSearchRequest`, `extra="forbid"`):**
  - `query`: `str`, required (`1..120`)
  - `max_results`: `int`, optional (default `5`, `1..10`, `strict=False`)
- **Stock privacy:** Only `"available"`, `"low_stock"` (`available <= 3`), or `"out_of_stock"` — never exact counts.
- **Response `data`:** `{ "products": [...], "alternatives": [...], "ambiguous": bool }`
- **Statuses:** `available`, `ambiguous`, `alternative_available`, `out_of_stock`, `not_found`, `no_match`.
- **Generic ambiguity:** Single category tokens (e.g. `tel`, `oil`, `chawal`, `rice`) return `ambiguous` when multiple active products share that category.

### `POST /api/quotes`
Creates a code-priced quote (15-minute TTL) bound to `(store_id, customer_id)`.
- **Model (`CreateQuoteRequest`, `extra="forbid"`):**
  - `customer_phone`: `str`, required (`10..25`, Indian mobile)
  - `items`: `list[{ "sku": str (1..80), "qty": int (1..500) }]`, required (`1..30`)
  - `slot_id`: `str | null`, optional (max `80`)
- **Response `data` (success):** `{ "quote": { "quote_id", "customer_id", "customer_ref", "items", "slot_id", "subtotal_paise", "discount_paise", "total_paise", "total_rupees", "status", "expires_at" }, "available_slots": [...] }`
- **Statuses:** `quote_created` (`ok: true`), `item_unavailable`, `insufficient_stock`, `slot_full`, `invalid_qty`, `empty_items`.

### `POST /api/quotes/create-single`
Flat primitive wrapper around `POST /api/quotes` for Kipps API Functions (which cannot send nested arrays).
- **Model (`CreateSingleQuoteRequest`, `extra="forbid"`):**
  - `customer_phone`: `str`, required (`10..25`, Indian mobile)
  - `sku`: `str`, required (`1..80`, whitespace stripped)
  - `qty`: `int`, required (`1..500`)
  - `slot_id`: `str | null`, optional (max `80`, empty string normalized to `null`)
- **Response:** Identical to `POST /api/quotes`.

### `POST /api/quotes/confirm`
Confirms a quote atomically inside one MongoDB transaction (`require_slot=True`, `auto_requote=False`).
- **Model (`ConfirmQuoteRequest`, `extra="forbid"`):**
  - `quote_id`: `str`, required (`1..80`)
  - `customer_phone`: `str`, required (`10..25`, Indian mobile)
  - `slot_id`: `str | null`, optional (max `80`, overrides quote's slot if supplied)
  - `idempotency_key`: `str | null`, optional (max `120`; defaults to `api-confirm:<quote_id>:<customer_id>`)
- **Ownership check:** Read-only lookup rejects foreign quotes with `not_your_quote` and zero leaked fields.
- **Post-commit CRM sync:** Calls `KippsClient.update_contact_stage(..., stage="ordered")` after commit; never rolls back the order. Sets `data.crm_sync` to `"ok"`, `"failed_non_blocking"`, or `"skipped"`. No durable retry queue exists.
- **Response `data` (success):** `{ "order": { "order_id", "quote_id", "customer_id", "customer_ref", "items", "slot_id", "total_paise", "total_rupees", "status", "confirmed_at" }, "crm_sync": "ok" | "failed_non_blocking" | "skipped" }`
- **Statuses:** `confirmed`, `already_confirmed`, `quote_not_found`, `not_your_quote`, `slot_required`, `slot_full`, `price_changed`, `insufficient_stock`, `quote_expired`, `item_unavailable`.

### `POST /api/lost-demand`
Records a failed sale in `lost_demand` **only after explicit customer consent**.
- **Model (`CreateLostDemandRequest`, `extra="forbid"` — no price field accepted):**
  - `customer_phone`: `str`, required (`10..25`, Indian mobile)
  - `sku`: `str`, required (`1..80`, trimmed; must exist & be active in `STORE_ID`)
  - `qty`: `int`, required (`1..500`)
  - `reason`: enum (default `"out_of_stock"`): `out_of_stock`, `insufficient_stock`, `price_too_high`, `slot_full`, `no_reply`, `unknown_item`, `quote_expired`, `customer_cancelled`, `other`
  - `recovery_trigger`: enum (default `"restock"`): `restock`, `price_drop`, `slot_open`, `manual`
  - `consented`: `bool`, required (must be `true`)
  - `idempotency_key`: `str | null`, optional (max `120`, empty normalized to `null`)
- **Behavior:**
  - `consented: false` returns `consent_required` (`200`, `ok: false`) with zero DB writes.
  - Price & demo metadata (`is_demo`, `demo_label`) are read strictly from MongoDB `products`.
  - Does **not** modify `customers.opt_in_status`.
  - Cross-customer `idempotency_key` reuse in the same store returns **HTTP `409`** (`idempotency_conflict`) with zero data leakage.
- **Statuses:** `consent_confirmed`, `duplicate_ignored`, `consent_required`, `item_unavailable`, `customer_opted_out`, `idempotency_conflict` (`409`).

### `POST /api/lost-demand/consent`
Updates product-specific `notify_consent` on an existing `open` `lost_demand` entry owned by the customer.
- **Model (`LostDemandConsentRequest`, `extra="forbid"`):**
  - `lost_demand_id`: `str`, required (`1..80`, trimmed)
  - `customer_phone`: `str`, required (`10..25`, Indian mobile)
  - `consented`: `bool`, required
- **Important:** `fresh_explicit_consent` is **not** part of the public model (`HTTP 422` if sent). Declined records cannot be silently reactivated.
- **Statuses:** `consent_recorded`, `not_found`, `consent_not_modifiable`, `customer_opted_out`, `consent_previously_declined`.

### `POST /api/reservations/confirm`
Converts a held restock reservation into a confirmed order atomically.
- **Model (`ConfirmReservationRequest`, `extra="forbid"`):**
  - `reservation_id`: `str`, required (`1..80`, trimmed)
  - `customer_phone`: `str`, required (`10..25`, Indian mobile)
  - `idempotency_key`: `str | null`, optional (max `120`; defaults to `api-res-confirm:<reservation_id>:<customer_id>`)
- **Safety:** Ownership check (`not_your_reservation`), atomic customer opt-out write guard serializing against concurrent `STOP`, atomic decrement of both `stock_qty` and `reserved_qty`, recovered revenue counted only on order creation.
- **Statuses:** `confirmed`, `already_confirmed`, `reservation_not_found`, `not_your_reservation`, `customer_opted_out`, `reservation_expired`, `insufficient_stock`.

### `POST /api/customers/stop`
Atomically and idempotently processes global `STOP` / opt-out in **one MongoDB transaction**.
- **Model (`CustomerStopRequest`, `extra="forbid"`):**
  - `customer_phone`: `str`, required (`10..25`, Indian mobile)
- **Effects:** Upserts `customers.opt_in_status = "opted_out"`, cancels `pending` `followups`, declines `open` `lost_demand` (`notify_consent != "declined"`), and releases held product reservations (`products.reserved_qty` decremented safely).
- **Response `data`:** `{ "customer_ref", "cancelled_followups", "lost_demand_declined", "released_reservations" }`.
- **Status:** `stopped`.

### `POST /api/owner/command` *(DISABLED — fail closed)*
- **Model (`OwnerCommandRequest`, `extra="forbid"`):** `{ "text": str (1..500) }` (`sender_phone` rejected with `422`).
- **Response:** Always **HTTP `503`** with `status: "owner_auth_unverified"` (after `X-MunimAI-Api-Key` check).

---

## 2. Operational, Discovery, Demo & Dashboard Routes

| Method | Path | Auth / Gating | Rate Limit | Response Summary |
| --- | --- | --- | --- | --- |
| `GET` | `/health` | Public | None | `status`, `mongo_connected`, `store_id`, `sniffer_enabled`, `webhook_verify_signature`, `free_form_reply_status` |
| `POST` | `/webhooks/sniffer` | `SNIFFER_ENABLED=true` (else `404`) + `X-MunimAI-Api-Key` | `60/60s` | Saves headers & body (max 1 MiB) to `raw_events`; optional HMAC check; returns `X-Security-Warning` |
| `GET` | `/demo/clock` | `DEMO_CLOCK_ENABLED=true` (else `403`) | None | `demo_only`, `now`, `offset_seconds` |
| `POST` | `/demo/clock/advance` | `DEMO_CLOCK_ENABLED=true` (else `403`) | None | Body: `{hours: 0..720, minutes: 0..43200, seconds: 0..86400}` |
| `POST` | `/demo/clock/reset` | `DEMO_CLOCK_ENABLED=true` (else `403`) | None | Resets in-process clock to UTC |
| `GET` | `/dashboard` | HTTP Basic (`DASHBOARD_PASSWORD`; `503` if blank) | `20/60s` | Self-contained HTML dashboard with masked phones |
| `GET` | `/dashboard/api/data` | HTTP Basic (`DASHBOARD_PASSWORD`; `503` if blank) | `20/60s` | JSON snapshot: `funnel`, `summary`, `orders`, `lost_by_reason`, `waiting_by_product`, `automation_timeline` |

