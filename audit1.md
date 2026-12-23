# MunimAI Backend Technical Audit (ARCHIVED — Historical Pre-Phase-2a Snapshot)

> **ARCHIVED HISTORICAL AUDIT — OUTDATED.** This file was captured **before** Phase 2a and Phase 2b were implemented (when the backend exposed only `7` routes). Many endpoints and protections described as "missing" below now **exist and are tested**.
>
> For the current repository state, see:
> - [`README.md`](./README.md)
> - [`docs/api_reference.md`](./docs/api_reference.md) (`17` registered HTTP routes)
> - [`docs/kipps_agent_functions.md`](./docs/kipps_agent_functions.md)
> - [`docs/limitations.md`](./docs/limitations.md)
> - [`docs/security.md`](./docs/security.md)

---

> Original scope: Strictly factual audit of the repository as it existed prior to Phase 2a (`e:\kipps`). No nonexistent endpoints are invented.

---

## 1. All Existing FastAPI Routes & HTTP Methods (`app/main.py`)

Only **7 routes** exist in the entire backend (all defined in `app/main.py`; no other file defines `@app.*` or `APIRouter`):

| Route | Method | Auth | Purpose |
| --- | --- | --- | --- |
| `/health` | `GET` | None | Liveness + MongoDB ping + config flags |
| `/webhooks/sniffer` | `POST` | Optional HMAC (`WEBHOOK_VERIFY_SIGNATURE`, default `false`) | Temporary raw event capture with dedupe in `raw_events` |
| `/demo/clock` | `GET` | None (`403` unless `DEMO_CLOCK_ENABLED=true`) | Read in-process demo clock |
| `/demo/clock/advance` | `POST` | None (`403` unless `DEMO_CLOCK_ENABLED=true`) | Advance in-process demo clock |
| `/demo/clock/reset` | `POST` | None (`403` unless `DEMO_CLOCK_ENABLED=true`) | Reset in-process demo clock |
| `/dashboard/api/data` | `GET` | HTTP Basic (`DASHBOARD_USERNAME` / `DASHBOARD_PASSWORD`; `503` if password unset) | Dashboard JSON snapshot (masked phones) |
| `/dashboard` | `GET` | HTTP Basic (same as above) | Self-contained HTML dashboard (masked phones) |

---

## 2. Request & Response Schemas for Each Existing Route

### `GET /health`
- **Request:** No body, no params.
- **Response (`200`, JSON):**
  ```json
  {
    "status": "ok" | "degraded",
    "mongo_connected": true | false,
    "store_id": "string",
    "webhook_verify_signature": true | false,
    "free_form_reply_status": "unresolved"
  }
  ```

### `POST /webhooks/sniffer`
- **Request:** Any raw body (up to `1_048_576` bytes / 1 MiB), any headers, any query params. Rate limit: `60/min/IP` (default).
- **Response Headers:** `X-Security-Warning: temporary-unauthenticated-sniffer`
- **Response (`200`, JSON):**
  ```json
  {
    "ok": true,
    "warning": "Temporary sniffer endpoint. Webhook signature verification is OFF (OPEN RISK).",
    "free_form_reply_status": "unresolved",
    "stored": true | false,
    "duplicate": true | false,
    "event_id": "string",
    "event_id_source": "payload.event_id | payload.id | payload.message_id | payload.webhook_id | payload_sha256",
    "mongo_id": "string | null"
  }
  ```
- **Error codes:** `401` (if signature verification enabled & invalid/missing), `413` (>1 MiB), `429` (rate limit), `503` (MongoDB store unset), `500` (`{"detail": "Internal server error."}`).

### `GET /demo/clock`
- **Request:** No body.
- **Response (`200`, JSON):** `{"demo_only": true, "now": "<ISO-8601>", "offset_seconds": float}` (or `403` if disabled).

### `POST /demo/clock/advance`
- **Request (`DemoClockAdvanceRequest`, JSON):**
  `{"hours": int (0..720, default 0), "minutes": int (0..43200, default 0), "seconds": int (0..86400, default 0)}`
- **Response (`200`, JSON):** `{"demo_only": true, "now": "<ISO-8601>", "offset_seconds": float}` (or `403` if disabled).

### `POST /demo/clock/reset`
- **Request:** No body.
- **Response (`200`, JSON):** `{"demo_only": true, "now": "<ISO-8601>", "offset_seconds": float}` (or `403` if disabled).

### `GET /dashboard/api/data`
- **Request:** HTTP Basic Auth header. Rate limit: `20/min/IP` (default).
- **Response (`200`, JSON):**
  `{"store_id", "demo_data_present", "funnel", "summary", "orders", "lost_by_reason", "waiting_by_product", "automation_timeline"}` (exact structure in `app/dashboard.py`). Phone numbers masked.
- **Error codes:** `401`, `429`, `503` (if `DASHBOARD_PASSWORD` unset or DB unset).

### `GET /dashboard`
- **Request:** HTTP Basic Auth header. Rate limit: `20/min/IP` (default).
- **Response (`200`, `text/html`):** Self-contained HTML page. Same error codes (`401`, `429`, `503`).

---

## 3. Existing Inventory, Product Search, Order Creation, & Order Status Endpoints

- **None exist as HTTP endpoints.**
- The business logic exists **only as internal Python classes/functions** (not mounted in FastAPI):
  - `OrderService` (`app/orders.py`): `create_quote()`, `resolve_quote_for_confirmation()`, `confirm_quote()`, `fulfill_order()`
  - No standalone product search / inventory listing service exists yet (only MongoDB `products` indexes in `app/indexes.py` and `STOCK <item> <qty>` inside `OwnerService`).

---

## 4. Existing Lost Demand Ledger Endpoints

- **None exist as HTTP endpoints.**
- The logic exists **only as internal Python methods** in `LostDemandService` (`app/lost_demand.py`): `record_lost_demand()`, `set_notify_consent()`, `restock_and_allocate()`, `expire_and_handover_reservations()`, `confirm_reservation()`, `get_recovered_revenue_paise()`.

---

## 5. Customer Creation & CRM Sync with Kipps Contacts

- **HTTP endpoint:** Does **not** exist.
- **Python client:** **Already exists and verified live** in `KippsClient` (`app/kipps_client.py`):
  - `list_contacts`, `get_contact`, `create_contact`, `update_contact`, `upsert_contact_with_tag`
  - `update_contact_stage` (stores `custom_fields.order_stage` and swaps `munimai:stage:*` tags)
  - `list_tags`, `create_tag`, `ensure_tag`
- **Sync wiring:** `OrderService` accepts an optional `stage_sync` callback, but **nothing wires `KippsClient` into `app/main.py` or a running HTTP route yet**.

---

## 6. Existing WhatsApp Webhook or Message Handler

- **WhatsApp message handler HTTP endpoint:** Does **not** exist.
- **Only webhook route:** `POST /webhooks/sniffer` — it **only** stores raw headers/body in `raw_events` with dedupe. It does **not** call `understand_message()`, `OrderService`, `LostDemandService`, `OwnerService`, `FollowupScheduler`, or `KippsClient`.
- **Internal message-handling Python modules (unwired):**
  - `understand_message()` (`app/nlu.py`)
  - `OwnerService.handle_incoming_message()` (`app/owner.py`)
  - `FollowupScheduler.handle_stop()`, `schedule_followup()`, `run_due()` (`app/followups.py`)

---

## 7. Can the Backend Receive Requests from Kipps API Functions?

- **Transport:** Technically **yes** — it is a standard FastAPI/ASGI app that accepts HTTP/JSON requests (once deployed or tunneled).
- **Functional readiness:** **No** — none of the business capabilities (product lookup, quotes, order confirm/status, lost demand, owner commands, WhatsApp message handling, STOP handling, or Kipps contact sync) are exposed as FastAPI endpoints yet.
- **Auth gap for API Functions:** There is **no** API-key / bearer-token authentication middleware for machine-to-machine endpoints yet (only optional HMAC on `/webhooks/sniffer` and HTTP Basic on `/dashboard*`).

---

## 8. Response Format Suitability for Kipps API Functions

- `/health`, `/webhooks/sniffer`, `/demo/clock*`, and `/dashboard/api/data` all return flat/nested `application/json` dictionaries (suitable for Kipps API Functions).
- `/dashboard` returns `text/html` (for browser viewing, not API Functions).
- Generic `500` errors return clean JSON `{"detail": "Internal server error."}`.

---

## 9. Required Authentication Headers & Environment Variables

### Authentication headers currently in use
- **Inbound to our FastAPI app:**
  - `/dashboard`, `/dashboard/api/data`: `Authorization: Basic <base64(user:pass)>`
  - `/webhooks/sniffer`: Optional custom header named by `WEBHOOK_SIGNATURE_HEADER` (HMAC-SHA256 hex digest, optional `sha256=` prefix). **OFF by default** (`WEBHOOK_VERIFY_SIGNATURE=false`).
  - `/health`, `/demo/clock*`: No auth header (clock endpoints gated by `DEMO_CLOCK_ENABLED`).
- **Outbound from our Python code:**
  - Kipps API (`app/kipps_client.py`): `Authorization: <KIPPS_AUTH_SCHEME> <KIPPS_API_KEY>` (verified live with `Api-Key`).
  - Gemini API (`app/nlu.py`): `x-goog-api-key: <GEMINI_API_KEY>`.

### Environment variables defined in `app/config.py` / `app/main.py` / `app/nlu.py` / `.env.example`

| Variable | In `.env`? | Purpose |
| --- | --- | --- |
| `MONGODB_URI` | Yes | MongoDB Atlas connection string |
| `MONGODB_DB_NAME` | No (default `munimai`) | Database name |
| `STORE_ID` | No (default `demo-kirana-001`) | Store tenant scope (note: demo seed uses `sharma-kirana-demo-001`) |
| `KIPPS_API_BASE_URL` | No (default `https://backend.kipps.ai`) | Kipps base URL |
| `KIPPS_API_KEY` | Yes | Kipps API key |
| `KIPPS_AUTH_SCHEME` | No (default `Api-Key`) | Authorization prefix for Kipps |
| `GEMINI_API_KEY` | Yes | Gemini API key |
| `GEMINI_MODEL` | No (default `gemini-3.5-flash-lite`) | Gemini model name |
| `WEBHOOK_VERIFY_SIGNATURE` | No (default `false`) | Enable HMAC verification on `/webhooks/sniffer` |
| `WEBHOOK_SIGNATURE_HEADER` | No (`""`) | Signature header name (if enabled) |
| `WEBHOOK_SECRET` | No (`""`) | Shared HMAC secret (if enabled) |
| `OWNER_PHONE_NUMBER` | No (`""`) | Registered owner WhatsApp number |
| `DEMO_CLOCK_ENABLED` | No (default `false`) | Enables `/demo/clock*` endpoints |
| `DASHBOARD_USERNAME` | No (default `owner`) | Basic Auth username for `/dashboard*` |
| `DASHBOARD_PASSWORD` | No (`""` → `503`) | Basic Auth password for `/dashboard*` |

*(Note: `.env` also contains `MONGODB_USERNAME` and `MONGODB_PASSWORD`, which are not read by `app/config.py`.)*

---

## 10. How to Run the Backend Locally

```powershell
e:\kipps\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

*(Set `STORE_ID=sharma-kirana-demo-001` and `DASHBOARD_PASSWORD=<strong-password>` in `.env` first if you want `/dashboard` to show the seeded Sharma Kirana Store data.)*

---

## 11. Endpoints That Need to Be Public (Tunnel / Deployment)

- **Currently existing & needed publicly for Kipps:**
  - `POST /webhooks/sniffer` — only during discovery to capture what Kipps sends.
  - `GET /health` — optional health check for uptime/deployment verification.
  - `GET /dashboard` (+ `GET /dashboard/api/data`) — only if you want remote viewing (already Basic-Auth protected, fail-closed `503` without password).
- **Keep private / disabled unless actively demoing:**
  - `/demo/clock*` — keep `DEMO_CLOCK_ENABLED=false` outside demos.

---

## 12. Capability Matrix (Existing Repository Only)

| MunimAI capability | Existing endpoint | Method | Request schema | Response schema | Ready for Kipps? |
| --- | --- | --- | --- | --- | --- |
| Health check | `/health` | `GET` | None | `{"status", "mongo_connected", "store_id", "webhook_verify_signature", "free_form_reply_status"}` | Yes |
| Raw webhook capture & dedupe | `/webhooks/sniffer` | `POST` | Raw body (≤1 MiB), headers, query | `{"ok", "warning", "free_form_reply_status", "stored", "duplicate", "event_id", "event_id_source", "mongo_id"}` | Discovery only (unauthenticated by default) |
| Demo clock control | `/demo/clock`, `/demo/clock/advance`, `/demo/clock/reset` | `GET` / `POST` | Advance: `{"hours", "minutes", "seconds"}` | `{"demo_only", "now", "offset_seconds"}` | Demo only |
| Analytics dashboard (JSON / HTML) | `/dashboard/api/data`, `/dashboard` | `GET` | HTTP Basic Auth | Snapshot JSON / HTML (masked phones) | Human UI only |
| Product search / inventory check | *None* | — | — | — | **No** (no HTTP route or search service) |
| Quote creation | *None* | — | — | — | **No** (Python only: `OrderService.create_quote`) |
| Order confirmation (atomic) | *None* | — | — | — | **No** (Python only: `OrderService.confirm_quote`) |
| Order status / fulfillment | *None* | — | — | — | **No** (Python only: `OrderService.fulfill_order`) |
| Lost Demand record & consent | *None* | — | — | — | **No** (Python only: `LostDemandService`) |
| Restock FIFO allocation & handover | *None* | — | — | — | **No** (Python only: `LostDemandService`) |
| NLU intent extraction (Hinglish) | *None* | — | — | — | **No** (Python only: `understand_message`) |
| Owner commands & approvals | *None* | — | — | — | **No** (Python only: `OwnerService`) |
| Follow-ups & `STOP` handling | *None* | — | — | — | **No** (Python only: `FollowupScheduler`) |
| Kipps Contact & tag/stage CRM sync | *None (outbound client only)* | — | — | — | **No** (Python only: `KippsClient`, unwired) |

---

## 13. Exact Minimum Endpoints Needed for a Working WhatsApp Sales Demo (via Kipps API Functions)

To drive a full live WhatsApp demo through Kipps API Functions **without duplicating business logic**, the minimum new authenticated JSON endpoints to add (calling the existing Python services, guarded by an API-key header) are:

1. **Product search / availability** — search `products` by name/alias/brand + return price (`price_paise` / rupees), `available_qty = stock_qty - reserved_qty`, and cheaper alternatives (e.g., Fortune Oil → Cheaper Oil).
2. **Create quote** — wraps `OrderService.create_quote()` + returns `quote_id`, itemized rupee totals, available delivery `slots`, expiry, and syncs Kipps stage `quoted`.
3. **Confirm quote** — wraps `OrderService.confirm_quote()` with `idempotency_key` + syncs Kipps stage `ordered` (handles duplicate replay, expiry, price change, slot full, and ambiguous `"Haan"`).
4. **Order status / fulfill** — read order status (and mark fulfilled to sync Kipps stage `won`).
5. **Lost Demand record & consent** — wraps `LostDemandService.record_lost_demand()` + `set_notify_consent()`.
6. **Owner command handler** — wraps `OwnerService.handle_incoming_message()` (`STOCK`, `APPROVE`, `REJECT`, `WAITING`, `"kitni sale miss hui is hafte?"`), strictly gated by `OWNER_PHONE_NUMBER`.
7. **STOP / opt-out** — wraps `FollowupScheduler.handle_stop()` immediately on customer `STOP`.

*(Plus optionally a single **inbound message router** endpoint if Kipps sends raw text directly to one webhook instead of calling separate API Functions.)*

### External Blockers Outside This Repo
- Connect a WhatsApp number/agent and approved templates inside the Kipps dashboard (last live check returned `0` agents and `HTTP 400 "WhatsApp integration not found."`).
- Confirm how Kipps delivers outbound webhooks and free-form replies (still undocumented in `docs/kipps_api.md`).

