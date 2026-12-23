# MunimAI — Kipps.AI Agent API Functions

Reference for wiring the **MunimAI FastAPI backend** into **Kipps.AI WhatsApp Agent** as API Functions.

- **OpenAPI export:** [`docs/openapi.json`](./openapi.json)
- **Authentication:** Every `/api/*` endpoint requires the HTTP header `X-MunimAI-Api-Key: <MUNIMAI_API_KEY>` (constant-time `hmac.compare_digest`). Missing or invalid keys return **HTTP 401**:
  ```json
  {
    "ok": false,
    "error": {
      "code": "unauthorized",
      "message": "Invalid or missing API key."
    }
  }
  ```
- **Rate limiting:** Sliding-window per client IP (`429 Too Many Requests` with `Retry-After`).
- **Store isolation:** Every database read/write is scoped to `STORE_ID` (default `sharma-kirana-demo-001`).
- **Privacy:** Customer phone numbers are accepted in common Indian formats (`10 digits`, `0-prefixed`, `91...`, `+91...`, spaces/dashes), normalized to E.164 (`+91XXXXXXXXXX`) internally, and **never returned unmasked** in responses or logs. Validation errors deliberately omit submitted values.
- **Kipps primitive-field compatibility:** Because the Kipps API Function builder supports primitive attributes (`String`, `Integer`, `Boolean`) rather than nested arrays/objects, `POST /api/quotes/create-single` and all Phase 2b endpoints use flat primitive JSON bodies.
- **Standard response envelope (all `/api/*` routes):**
  ```json
  {
    "ok": true,
    "status": "<machine_readable_status>",
    "data": {},
    "message_for_customer": "<short Hinglish reply text>",
    "next_action": "<next step for the agent>",
    "error": null
  }
  ```

---

## Important Operational Status & Disclaimers

> **Owner commands are DISABLED (`owner_auth_unverified`).**
> `POST /api/owner/command` **always fails closed with HTTP 503** (`status: "owner_auth_unverified"`). Kipps does not yet provide a verified, tamper-proof sender-identity mechanism, so `sender_phone` from the LLM/request body is **never** trusted as authentication, and no substitute `OWNER_API_KEY` is used. Do **not** register `/api/owner/command` in the customer-facing Kipps agent.

> **Automatic outbound WhatsApp follow-ups are DISABLED.**
> `FollowupScheduler` is initialized in the FastAPI lifespan with `_disabled_outbound_sender`, which always raises `RuntimeError`. Pending follow-ups can be scheduled and cancelled safely in MongoDB (including via `STOP`), and eligibility/window rules are enforced, but **no background worker dispatches outbound WhatsApp messages** until a documented free-form/template sending path is separately verified.

> **Product-specific Lost Demand consent ≠ general marketing opt-in.**
> Recording consent via `POST /api/lost-demand` or `POST /api/lost-demand/consent` stores `notify_consent` **strictly on that `lost_demand` document**. It **never** sets `customers.opt_in_status = "opted_in"`. Conversely, a global `STOP` (`POST /api/customers/stop`) sets `customers.opt_in_status = "opted_out"`, which blocks new Lost Demand consent, cancels pending follow-ups, declines open demand, and releases held reservations atomically.

> **Unconfirmed Kipps dashboard details (verify manually before go-live):**
> 1. Whether the Kipps API Function builder supports sending custom HTTP headers (`X-MunimAI-Api-Key`). **Do not disable backend auth** if custom headers are unavailable; use a verified proxy/gateway mechanism instead.
> 2. Whether Kipps can inject the real WhatsApp sender phone number as a trusted system variable rather than letting the LLM populate `customer_phone` from chat text.
> 3. Exact Kipps outbound free-form WhatsApp reply endpoint and webhook signature format remain undocumented in [`docs/kipps_api.md`](./kipps_api.md).
> 4. Previously observed `HTTP 422` on `POST /api/products/search` (`max_results: int_parsing`) — confirm in Kipps that `max_results` is typed as `Integer` (or omitted so it defaults to `5`).

---

## Customer-Facing API Functions (for Kipps Agent)

### 1. `list_open_slots` — `GET /api/slots`
- **Agent description:** List open delivery slots that still have remaining capacity.
- **Required header:** `X-MunimAI-Api-Key`
- **Request body:** None.
- **Example success response (`200 OK`):**
  ```json
  {
    "ok": true,
    "status": "available",
    "data": {
      "slots": [
        {
          "slot_id": "2026-12-23_EVENING",
          "slot_date": "2026-12-23",
          "label": "Today Evening",
          "remaining_capacity": 2
        }
      ]
    },
    "message_for_customer": "Available delivery slots: Today Evening (2026-12-23_EVENING). Kaun sa slot chahiye?",
    "next_action": "ask_slot_preference",
    "error": null
  }
  ```
- **When full (`200 OK`):** `status: "slot_full"`, `data: {"slots": []}`, `next_action: "record_lost_demand"`.

---

### 2. `search_products` — `POST /api/products/search`
- **Agent description:** Search the store catalogue using Hindi/Hinglish/English names, brands, or aliases and return stock status plus cheaper in-stock alternatives.
- **Required header:** `X-MunimAI-Api-Key`
- **Request schema** (`extra="forbid"`):
  | Field | Type | Required | Constraints |
  | --- | --- | --- | --- |
  | `query` | `string` | Yes | `1..120` chars |
  | `max_results` | `integer` | No (default `5`) | `1..10` (`strict=False`) |
- **Stock privacy:** Returns only `"available"`, `"low_stock"` (`stock <= 3`), or `"out_of_stock"` — never exact stock counts.
- **Example request:**
  ```json
  {
    "query": "atta",
    "max_results": 5
  }
  ```
- **Example success response (`200 OK`):**
  ```json
  {
    "ok": true,
    "status": "available",
    "data": {
      "products": [
        {
          "sku": "ATTA-AASHIRVAAD-5KG",
          "name": "Aashirvaad Atta 5 kg",
          "price_paise": 26000,
          "price_rupees": "Rs 260",
          "stock_status": "available"
        }
      ],
      "alternatives": [],
      "ambiguous": false
    },
    "message_for_customer": "Aashirvaad Atta 5 kg Rs 260 mein available hai.",
    "next_action": "create_quote",
    "error": null
  }
  ```
- **Other statuses:** `out_of_stock`, `alternative_available`, `not_found` (`ok: false`), or `ambiguous: true` with `next_action: "ask_clarifying_question"`.

---

### 3. `create_single_quote` — `POST /api/quotes/create-single` *(recommended for Kipps)*
- **Agent description:** Create a code-priced, expiring quote for one SKU and quantity bound to the customer's phone number.
- **Required header:** `X-MunimAI-Api-Key`
- **Request schema** (`extra="forbid"` — flat primitives only):
  | Field | Type | Required | Constraints |
  | --- | --- | --- | --- |
  | `customer_phone` | `string` | Yes | Valid Indian mobile (`10..25` chars) |
  | `sku` | `string` | Yes | `1..80` chars (trimmed) |
  | `qty` | `integer` | Yes | `1..500` |
  | `slot_id` | `string` \| `null` | No | Max `80` chars (empty string normalized to `null`) |
- **Behavior:** Delegates directly to `POST /api/quotes` / `OrderService.create_quote()`. Pricing comes strictly from MongoDB `products`. Demo metadata (`is_demo`, `demo_label`) propagates from the product/slot.
- **Example request:**
  ```json
  {
    "customer_phone": "9876543210",
    "sku": "ATTA-AASHIRVAAD-5KG",
    "qty": 2,
    "slot_id": "2026-12-23_EVENING"
  }
  ```
- **Example success response (`200 OK`):**
  ```json
  {
    "ok": true,
    "status": "quote_created",
    "data": {
      "quote": {
        "quote_id": "QT-6810F10E23",
        "customer_id": "cust-0123456789abcdef",
        "customer_ref": "******3210",
        "items": [
          {
            "sku": "ATTA-AASHIRVAAD-5KG",
            "name": "Aashirvaad Atta 5 kg",
            "qty": 2,
            "unit_price_paise": 26000,
            "unit_price_rupees": "Rs 260",
            "line_total_paise": 52000,
            "line_total_rupees": "Rs 520"
          }
        ],
        "slot_id": "2026-12-23_EVENING",
        "subtotal_paise": 52000,
        "discount_paise": 0,
        "total_paise": 52000,
        "total_rupees": "Rs 520",
        "status": "active",
        "expires_at": "2026-12-23T12:30:00+00:00"
      },
      "available_slots": []
    },
    "message_for_customer": "Quote QT-6810F10E23 ready hai. Total: Rs 520. Slot: 2026-12-23_EVENING. Confirm karne ke liye 'Haan' likhein.",
    "next_action": "ask_confirmation",
    "error": null
  }
  ```

---

### 4. `create_quote` — `POST /api/quotes` *(multi-item)*
- **Agent description:** Create a code-priced, expiring quote for multiple SKUs (for callers that support nested arrays; Kipps UI should use `create_single_quote`).
- **Required header:** `X-MunimAI-Api-Key`
- **Request schema** (`extra="forbid"`):
  | Field | Type | Required | Constraints |
  | --- | --- | --- | --- |
  | `customer_phone` | `string` | Yes | Valid Indian mobile |
  | `items` | `array<{sku, qty}>` | Yes | `1..30` items (`qty`: `1..500`) |
  | `slot_id` | `string` \| `null` | No | Max `80` chars |
- **Response:** Same envelope as `POST /api/quotes/create-single`.

---

### 5. `confirm_quote` — `POST /api/quotes/confirm`
- **Agent description:** Confirm an unexpired quote explicitly accepted by the customer, atomically checking price, stock, and slot capacity in one MongoDB transaction.
- **Required header:** `X-MunimAI-Api-Key`
- **Request schema** (`extra="forbid"`):
  | Field | Type | Required | Constraints |
  | --- | --- | --- | --- |
  | `quote_id` | `string` | Yes | `1..80` chars |
  | `customer_phone` | `string` | Yes | Valid Indian mobile |
  | `slot_id` | `string` \| `null` | No | Max `80` chars (overrides quote slot if given) |
  | `idempotency_key` | `string` \| `null` | No | Max `120` chars (defaults to `api-confirm:<quote_id>:<customer_id>`) |
- **Behavior:**
  - Read-only ownership check rejects another customer's quote with `not_your_quote` without leaking details.
  - Idempotent: repeating confirmation returns the existing order with `status: "already_confirmed"`.
  - Uses `auto_requote=False` and `require_slot=True`.
  - Post-commit Kipps CRM sync (`update_contact_stage`) is non-blocking; failures return `data.crm_sync: "failed_non_blocking"` without rolling back the order.
- **Example request:**
  ```json
  {
    "quote_id": "QT-6810F10E23",
    "customer_phone": "9876543210",
    "slot_id": "2026-12-23_EVENING",
    "idempotency_key": "order-confirm-qt-6810f10e23"
  }
  ```
- **Example success response (`200 OK`):**
  ```json
  {
    "ok": true,
    "status": "confirmed",
    "data": {
      "order": {
        "order_id": "ORD-710AA4CEBB",
        "quote_id": "QT-6810F10E23",
        "customer_id": "cust-0123456789abcdef",
        "customer_ref": "******3210",
        "items": [],
        "slot_id": "2026-12-23_EVENING",
        "total_paise": 52000,
        "total_rupees": "Rs 520",
        "status": "confirmed",
        "confirmed_at": "2026-12-23T11:57:26+00:00"
      },
      "crm_sync": "ok"
    },
    "message_for_customer": "Order ORD-710AA4CEBB confirm ho gaya! Total: Rs 520.",
    "next_action": "respond_to_customer",
    "error": null
  }
  ```
- **Error statuses:** `quote_not_found`, `not_your_quote`, `slot_required`, `slot_full`, `price_changed`, `insufficient_stock`, `quote_expired`, `item_unavailable`, `already_confirmed`.

---

### 6. `record_lost_demand` — `POST /api/lost-demand`
> **Current Kipps Status (verified 23 Dec 2026):** Registered in `Munim`'s Functions list (`id: 3435`, created `2026-12-23T13:14:18Z`, `is_active: true`), **but explicitly disabled in `Munim`'s active AI instructions (`2026-12-23T13:24:30Z`: `"Currently inactive. Never call."`)**. Zero live execution traces exist, demo store `lost_demand` count is `0`, and automatic outbound restock notifications remain disabled.

- **Agent description:** Record a failed sale in the Lost Demand Ledger ONLY after the customer explicitly consents to be notified for that product.
- **Required header:** `X-MunimAI-Api-Key`
- **Request schema** (`extra="forbid"` — **no client-supplied price field allowed**):
  | Field | Type | Required | Constraints |
  | --- | --- | --- | --- |
  | `customer_phone` | `string` | Yes | Valid Indian mobile |
  | `sku` | `string` | Yes | `1..80` chars (must exist & be active in `STORE_ID`) |
  | `qty` | `integer` | Yes | `1..500` |
  | `reason` | `string` (enum) | No (default `"out_of_stock"`) | `out_of_stock`, `insufficient_stock`, `price_too_high`, `slot_full`, `no_reply`, `unknown_item`, `quote_expired`, `customer_cancelled`, `other` |
  | `recovery_trigger` | `string` (enum) | No (default `"restock"`) | `restock`, `price_drop`, `slot_open`, `manual` |
  | `consented` | `boolean` | Yes | **Must be `true`** (if `false`, returns `consent_required` and writes nothing) |
  | `idempotency_key` | `string` \| `null` | No | Max `120` chars (unique per `(store_id, idempotency_key)`) |
- **Key guarantees:**
  - Price and product demo metadata (`is_demo`, `demo_label`) are read exclusively from MongoDB `products`.
  - Product-specific consent is stored on `lost_demand.notify_consent` only — **does not** grant general marketing opt-in.
  - Rejects customers with `customers.opt_in_status == "opted_out"` (`status: "customer_opted_out"`).
  - Same customer + same `idempotency_key` returns `status: "duplicate_ignored"`.
  - Different customer + same `idempotency_key` returns **HTTP 409** with `status: "idempotency_conflict"` and zero data leakage.
- **Example request:**
  ```json
  {
    "customer_phone": "9876543210",
    "sku": "RICE-BASMATI-5KG",
    "qty": 1,
    "reason": "out_of_stock",
    "recovery_trigger": "restock",
    "consented": true,
    "idempotency_key": "ld-req-001"
  }
  ```
- **Example success response (`200 OK`):**
  ```json
  {
    "ok": true,
    "status": "consent_confirmed",
    "data": {
      "lost_demand": {
        "lost_demand_id": "LD-A1B2C3D4E5",
        "customer_id": "cust-0123456789abcdef",
        "customer_ref": "******3210",
        "sku": "RICE-BASMATI-5KG",
        "product_name": "Basmati Rice 5 kg",
        "qty": 1,
        "unit_price_paise": 48000,
        "value_paise": 48000,
        "value_rupees": "Rs 480",
        "reason": "out_of_stock",
        "recovery_trigger": "restock",
        "notify_consent": "consented",
        "status": "open",
        "is_demo": true,
        "demo_label": "DEMO_DATA"
      }
    },
    "message_for_customer": "Dhanyavaad! Basmati Rice 5 kg (1) ke liye aapki restock request record ho gayi hai (LD-A1B2C3D4E5).",
    "next_action": "respond_to_customer",
    "error": null
  }
  ```
- **Example conflict response (`409 Conflict`):**
  ```json
  {
    "ok": false,
    "status": "idempotency_conflict",
    "data": {},
    "message_for_customer": "Request conflict hua hai. Kripya naya request bhejein.",
    "next_action": "retry_later",
    "error": {
      "code": "idempotency_conflict",
      "message": "Idempotency key is already used by a different customer."
    }
  }
  ```

---

### 7. `update_lost_demand_consent` — `POST /api/lost-demand/consent`
- **Agent description:** Update product-specific notification consent on an existing open Lost Demand record owned by the customer.
- **Required header:** `X-MunimAI-Api-Key`
- **Request schema** (`extra="forbid"`):
  | Field | Type | Required | Constraints |
  | --- | --- | --- | --- |
  | `lost_demand_id` | `string` | Yes | `1..80` chars |
  | `customer_phone` | `string` | Yes | Valid Indian mobile |
  | `consented` | `boolean` | Yes | `true` or `false` |
- **Consent protections:**
  - `fresh_explicit_consent` is **not accepted** on the public API (`HTTP 422` due to `extra="forbid"`). The LLM cannot silently reactivate previously declined demand.
  - Verifies `(store_id, lost_demand_id, customer_id)` together.
  - Non-open records (`won_back`, `dismissed`, `reserved`) return `consent_not_modifiable`.
  - Declined records cannot transition back to `consented` (`consent_previously_declined`).
  - Globally opted-out customers (`STOP`) cannot enable consent (`customer_opted_out`).
  - Never modifies `customers.opt_in_status`.
- **Example request:**
  ```json
  {
    "lost_demand_id": "LD-A1B2C3D4E5",
    "customer_phone": "9876543210",
    "consented": false
  }
  ```
- **Example success response (`200 OK`):**
  ```json
  {
    "ok": true,
    "status": "consent_recorded",
    "data": {
      "lost_demand_id": "LD-A1B2C3D4E5",
      "customer_ref": "******3210",
      "notify_consent": "declined"
    },
    "message_for_customer": "Theek hai, hum aapko is product ke liye notify nahi karenge.",
    "next_action": "respond_to_customer",
    "error": null
  }
  ```

---

### 8. `confirm_reservation` — `POST /api/reservations/confirm`
- **Agent description:** Convert a customer's held restock reservation into a confirmed order atomically (counts recovered revenue only when the order is created).
- **Required header:** `X-MunimAI-Api-Key`
- **Request schema** (`extra="forbid"`):
  | Field | Type | Required | Constraints |
  | --- | --- | --- | --- |
  | `reservation_id` | `string` | Yes | `1..80` chars |
  | `customer_phone` | `string` | Yes | Valid Indian mobile |
  | `idempotency_key` | `string` \| `null` | No | Max `120` chars (defaults to `api-res-confirm:<reservation_id>:<customer_id>`) |
- **Safety guarantees:**
  - Read-only ownership check rejects foreign reservations (`not_your_reservation`).
  - Atomic customer opt-out write guard inside the transaction serializes against concurrent `STOP` calls so confirmation cannot commit after `STOP` commits.
  - Atomically decrements both `stock_qty` and `reserved_qty` (never negative).
  - Idempotent: repeat calls return `already_confirmed` with the existing order.
- **Example request:**
  ```json
  {
    "reservation_id": "RES-1234567890",
    "customer_phone": "9876543210",
    "idempotency_key": "res-confirm-1234567890"
  }
  ```
- **Error statuses:** `reservation_not_found`, `not_your_reservation`, `customer_opted_out`, `reservation_expired`, `insufficient_stock`.

---

### 9. `customer_stop` — `POST /api/customers/stop`
- **Agent description:** Process customer STOP/opt-out atomically and idempotently.
- **Required header:** `X-MunimAI-Api-Key`
- **Request schema** (`extra="forbid"`):
  | Field | Type | Required | Constraints |
  | --- | --- | --- | --- |
  | `customer_phone` | `string` | Yes | Valid Indian mobile |
- **Behavior (single MongoDB transaction):**
  1. Upserts `customers.opt_in_status = "opted_out"`.
  2. Cancels all `pending` jobs in `followups`.
  3. Declines `open` `lost_demand` entries where `notify_consent != "declined"`.
  4. Releases held product reservations in `reservations` and safely decrements `products.reserved_qty` (never negative).
  - Repeating `STOP` is idempotent (returns `0` counts).
- **Example request:**
  ```json
  {
    "customer_phone": "9876543210"
  }
  ```
- **Example success response (`200 OK`):**
  ```json
  {
    "ok": true,
    "status": "stopped",
    "data": {
      "customer_ref": "******3210",
      "cancelled_followups": 1,
      "lost_demand_declined": 1,
      "released_reservations": 1
    },
    "message_for_customer": "Aapko successfully opt-out kar diya gaya hai. Ab koi follow-up message nahi aayega.",
    "next_action": "respond_to_customer",
    "error": null
  }
  ```

---

## Disabled / Internal / Ops Endpoints

### 10. `owner_command` — `POST /api/owner/command` *(DISABLED — fail closed)*
- **Status:** **UNVERIFIED & DISABLED.** Always returns **HTTP 503**.
- **Required header:** `X-MunimAI-Api-Key` (still checked first; missing/wrong key returns `401`).
- **Request schema** (`extra="forbid"`):
  | Field | Type | Required | Constraints |
  | --- | --- | --- | --- |
  | `text` | `string` | Yes | `1..500` chars (`sender_phone` is rejected by `extra="forbid"`) |
- **Response (`503 Service Unavailable`):**
  ```json
  {
    "ok": false,
    "status": "owner_auth_unverified",
    "data": {},
    "message_for_customer": "Owner command abhi disabled hai.",
    "next_action": "respond_to_customer",
    "error": {
      "code": "owner_auth_unverified",
      "message": "Trusted owner sender identity is not verified; owner commands fail closed."
    }
  }
  ```

### Other App Endpoints (not Kipps Agent Functions)
| Method | Path | Auth / Gating | Purpose |
| --- | --- | --- | --- |
| `GET` | `/health` | Public | Liveness, MongoDB connectivity, feature flags, `free_form_reply_status: "unresolved"`. |
| `POST` | `/webhooks/sniffer` | `SNIFFER_ENABLED=true` (else `404`) + `X-MunimAI-Api-Key` | Temporary raw-event discovery store with dedupe; signature verification off unless configured. |
| `GET` | `/demo/clock` | `DEMO_CLOCK_ENABLED=true` (else `403`) | Demo-only in-process clock readout. |
| `POST` | `/demo/clock/advance` | `DEMO_CLOCK_ENABLED=true` (else `403`) | Advance demo clock (`hours`, `minutes`, `seconds`). |
| `POST` | `/demo/clock/reset` | `DEMO_CLOCK_ENABLED=true` (else `403`) | Reset demo clock to UTC. |
| `GET` | `/dashboard` | HTTP Basic (`DASHBOARD_PASSWORD`) | Owner dashboard HTML with masked phone numbers. |
| `GET` | `/dashboard/api/data` | HTTP Basic (`DASHBOARD_PASSWORD`) | Dashboard JSON snapshot scoped to `STORE_ID`. |

---

## Required Environment Variable Names (no values)
- `MONGODB_URI`
- `MONGODB_DB_NAME` (default `munimai`)
- `STORE_ID` (default `sharma-kirana-demo-001`)
- `MUNIMAI_API_KEY` (required at startup)
- `KIPPS_API_BASE_URL` (default `https://backend.kipps.ai`)
- `KIPPS_API_KEY` (optional; used for non-blocking post-commit CRM stage sync)
- `KIPPS_AUTH_SCHEME` (default `Api-Key`)
- `OWNER_PHONE` (retained in config; `/api/owner/command` remains fail-closed `503`)
- `SNIFFER_ENABLED` (default `false`)
- `WEBHOOK_VERIFY_SIGNATURE` (default `false`)
- `WEBHOOK_SIGNATURE_HEADER` / `WEBHOOK_SECRET`
- `DEMO_CLOCK_ENABLED` (default `false`)
- `DASHBOARD_USERNAME` (default `owner`) / `DASHBOARD_PASSWORD`

