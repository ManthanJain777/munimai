# Security & Privacy

This document describes the security controls **actually implemented** in the repository, plus open risks and limitations.

## Implemented Controls

### 1. Inbound API Authentication (`app/api_common.py`)
- Startup **fails closed** if `MUNIMAI_API_KEY` is missing or blank (`app/main.py` lifespan).
- Every `/api/*` route enforces `X-MunimAI-Api-Key` using constant-time `hmac.compare_digest`.
- Missing or wrong keys return HTTP `401` with a uniform body (`{"ok": false, "error": {"code": "unauthorized", "message": "Invalid or missing API key."}}`).

### 2. Owner Command Fail-Closed Gate (`app/api_routes.py`)
- `POST /api/owner/command` **always returns HTTP `503` (`owner_auth_unverified`)** after API-key verification.
- Request-body `sender_phone` is **not accepted** (`extra="forbid"` rejects it with `422`).
- No substitute `OWNER_API_KEY` has been introduced.
- Underlying `OwnerService` (`app/owner.py`) also uses `hmac.compare_digest` against `owner_phone` and single-use atomic approval state transitions.

### 3. Rate Limiting & Request Caps (`app/security.py`, `app/main.py`)
- Thread-safe in-memory `SlidingWindowRateLimiter` (per client IP):
  - `/api/*`: `60` req / `60s`
  - `/webhooks/sniffer`: `60` req / `60s`
  - `/dashboard*`: `20` req / `60s`
- Webhook sniffer body capped at `1 MiB` (`413 Content Too Large`).
- *Limitation:* Rate limiting is in-memory per process; behind multiple workers or proxies, use a shared store and trusted client-IP forwarding.

### 4. Store Isolation & Data Integrity
- Every core MongoDB collection requires a non-empty `store_id` via strict `$jsonSchema` validation.
- Every query, update, unique index, and dashboard aggregation filters by `store_id`.
- `OrderService` and `LostDemandService` enforce non-negative `stock_qty`, `reserved_qty`, and slot `booked_count` using conditional updates inside ACID transactions plus schema validators.

### 5. Customer Ownership & Idempotency
- `POST /api/quotes/confirm` performs a read-only `get_quote_owner_id()` check before confirming; foreign quotes return `not_your_quote` without leaking quote details.
- `POST /api/reservations/confirm` performs a read-only `get_reservation_owner_id()` check before confirming; foreign reservations return `not_your_reservation`.
- `POST /api/lost-demand` checks `(store_id, idempotency_key)` ownership both before insert and after `DuplicateKeyError`; cross-customer reuse returns HTTP `409` (`idempotency_conflict`) without exposing the other customer's SKU, quantity, value, or phone.

### 6. Consent & `STOP` Enforcement
- `POST /api/lost-demand` requires explicit `consented: true`.
- Product-specific Lost Demand consent (`lost_demand.notify_consent`) is kept strictly separate from general marketing opt-in (`customers.opt_in_status`).
- `fresh_explicit_consent` is excluded from the public API model (`HTTP 422`), preventing the LLM from reactivating declined demand.
- `POST /api/customers/stop` atomically opts out the customer, cancels `pending` follow-ups, declines `open` demand, and releases held reservations in one MongoDB transaction.
- `confirm_reservation()` writes a conditional customer opt-out guard inside its transaction to serialize against concurrent `STOP`.

### 7. PII Masking & Secret Scrubbing
- `mask_phone()` masks middle digits in dashboard responses, API responses (`customer_ref`), and CRM failure logs.
- `RequestValidationError` handler deliberately strips submitted input values (`input`) before logging.
- `sanitize_error_text()` (`app/security.py`) scrubs:
  - query-string secrets (`?key=...`, `api_key=`, `token=`, `secret=`)
  - `AQ.*` Gemini API keys
  - `X-MunimAI-Api-Key` header values
  - `Api-Key` / `Bearer` / `Token` authorization values
  - standalone Kipps/DRF-style keys (`8` alnum + `.` + `24+` alnum)
  - `mongodb://` / `mongodb+srv://` URIs
  - Indian E.164/`91`-prefixed and bare 10-digit Indian mobile numbers
- `app/nlu.py` sends the Gemini key in the `x-goog-api-key` header (not the URL query string).

### 8. Prompt / Price Injection Defenses
- All API request models use `extra="forbid"`; `POST /api/lost-demand` and quote endpoints never accept client-supplied prices.
- `app/nlu.py` wraps untrusted customer text inside `<customer_message>` with case-insensitive delimiter escaping, enforces `ParsedMessage` with `extra="forbid"` (no price/discount/stock fields), retries once, then falls back safely.
- `STOP` phrases are matched deterministically before calling Gemini.
- Weekly report phrasing in `app/owner.py` accepts LLM wording only if all code-computed rupee tokens appear verbatim.

### 9. Dashboard Protection
- `/dashboard` and `/dashboard/api/data` require HTTP Basic Auth compared with `secrets.compare_digest`.
- Disabled with HTTP `503` when `DASHBOARD_PASSWORD` is empty.
- All rendered HTML values are escaped with `html.escape()`; zero external CDN scripts.

---

## Known Security Risks & Open Gaps

1. **Caller vs end-user identity (HIGH):** `X-MunimAI-Api-Key` authenticates *Kipps* (or whoever holds the key), **not** the individual WhatsApp sender. If Kipps allows the LLM to fill `customer_phone` from conversation text—or if the API key leaks—a caller could act as another customer phone number. Trusted sender-phone injection from Kipps must be confirmed before live rollout.
2. **Webhook signature verification OFF (OPEN RISK):** `WEBHOOK_VERIFY_SIGNATURE` defaults to `false` because Kipps does not document its outbound webhook signature header or algorithm in [`docs/kipps_api.md`](./kipps_api.md). Keep `SNIFFER_ENABLED=false` outside controlled discovery.
3. **Owner authentication unverified:** Resolved conservatively by failing closed (`HTTP 503`).
4. **Key rotation reminder:** Any credentials ever pasted into chat, screenshots, or tickets (`MONGODB_PASSWORD`, `GEMINI_API_KEY`, `KIPPS_API_KEY`) must be rotated before public judging or production use.
5. **In-memory rate limiting:** Resets on restart and does not share state across multiple workers.
6. **Raw event storage:** When `SNIFFER_ENABLED=true`, `raw_events` intentionally persists raw request headers and bodies (which may contain PII or auth headers) for discovery—never leave it enabled continuously.

