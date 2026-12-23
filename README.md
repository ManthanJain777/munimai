# MunimAI

**WhatsApp sales backend and Lost Demand Ledger for Indian kirana stores** (built for the Kipps.AI Hackathon — Sales track).

> **Status notice:** MunimAI's core business logic, transactional ordering API, Lost Demand Ledger, idempotency guarantees, and owner dashboard are **implemented and tested (`82 passed`)**. This repository is **not yet production-ready** for unattended live deployment: owner command authentication over Kipps is **disabled (`HTTP 503`, `owner_auth_unverified`)**, automatic outbound WhatsApp follow-ups are **disabled**, webhook signature verification is **off by default**, and Kipps free-form WhatsApp replies remain **undocumented**. See [Current Implementation Status](#current-implementation-status) and [`docs/limitations.md`](docs/limitations.md).

---

## Problem Statement

Local kirana stores receive orders over WhatsApp in a mix of Hindi, Hinglish, and English with typos and informal units (*"5 kilo aata"*, *"2 litre tel"*). When an item is out of stock, a delivery slot is full, or a price feels too high, the sale quietly disappears—the shopkeeper never records what demand was missed, who asked for it, or how to recover it after restocking.

## What MunimAI Does

MunimAI is a **FastAPI + MongoDB Atlas** backend that serves as the deterministic source of truth behind a **Kipps.AI WhatsApp Agent**:

- **Kipps handles the conversation.**
- **MunimAI handles business truth** (catalogue search, exact pricing, stock availability tiers, expiring quotes, atomic order confirmation, delivery slots, Lost Demand Ledger, opt-out handling) and returns validated JSON.
- **LLMs never touch the database and never decide prices, stock, discounts, slots, or orders.**

## Key Features & Differentiators

| Feature | Status | Details |
| --- | --- | --- |
| Hinglish/English catalogue search with cheaper alternatives | Implemented & tested | `POST /api/products/search` expands spellings (`atta`/`aata`, `chawal`/`rice`, `tel`/`oil`, `namak`/`salt`, etc.), flags generic ambiguous queries, masks exact stock counts (`available` / `low_stock` / `out_of_stock`), and suggests cheaper in-stock alternatives. |
| Code-priced, expiring quotes | Implemented & tested | `POST /api/quotes` (multi-item) and `POST /api/quotes/create-single` (flat primitives for Kipps). Integer paise pricing from MongoDB, bound to `(store_id, customer_id)`, 15-minute TTL. |
| Atomic transactional order confirmation | Implemented & tested | `POST /api/quotes/confirm` verifies quote ownership, rechecks price, stock, and slot capacity in **one MongoDB transaction**, enforces idempotency, and never oversells. |
| **Lost Demand Ledger & FIFO Restock Win-Back** | Core implemented & tested | `POST /api/lost-demand`, `POST /api/lost-demand/consent`, `POST /api/reservations/confirm`, plus service-level FIFO allocation, 2-hour reservation expiry/handover, and recovered revenue tracking. |
| Explicit consent & atomic `STOP` | Implemented & tested | Product-specific notification consent is stored separately from general marketing opt-in. `POST /api/customers/stop` atomically opts out, cancels pending follow-ups, declines open demand, and releases held reservations. |
| Owner dashboard (Basic Auth, masked phones) | Implemented & tested | `GET /dashboard` and `GET /dashboard/api/data` show funnel, orders, lost value by reason, waiting demand per product, recovered revenue, and automation timeline. |
| NLU message-understanding module (Gemini) | Implemented (unit-tested) | `app/nlu.py` extracts schema-validated JSON (`extra="forbid"`) with retry-once fallback, delimiter escaping, and deterministic `STOP`/injection checks. |
| Non-blocking Kipps CRM stage sync | Implemented (post-commit) | Calls documented `KippsClient.update_contact_stage()` after order commit; failures never roll back the order. Durable retry queue is **not** implemented. |
| Owner commands API (`POST /api/owner/command`) | **Disabled (fail-closed `503`)** | Service logic exists in `app/owner.py`, but HTTP endpoint always returns `HTTP 503` (`owner_auth_unverified`) until Kipps provides trusted sender identity. |
| Automatic outbound WhatsApp follow-ups | **Disabled / unwired** | `FollowupScheduler` runs with `_disabled_outbound_sender` in `app/main.py`; no background worker sends WhatsApp messages. |
| Temporary webhook sniffer (`POST /webhooks/sniffer`) | Disabled by default | Returns `404` unless `SNIFFER_ENABLED=true`. When enabled, requires `X-MunimAI-Api-Key`. Signature verification is **OFF** by default (open risk). |

---

## Detailed Lost Demand Ledger Explanation

The **Lost Demand Ledger** (`lost_demand` + `reservations` collections) captures failed sales and turns restocks into recovered orders:

1. **Explicit consent before recording:** `POST /api/lost-demand` rejects `consented: false` with `status: "consent_required"` and writes nothing. Prices and demo flags always come from MongoDB `products`—client-supplied prices are rejected (`extra="forbid"`).
2. **Product-specific consent scope:** Setting `notify_consent: "consented"` on a `lost_demand` row does **not** set `customers.opt_in_status = "opted_in"`. A customer who previously declined cannot be silently reactivated via the public API (`fresh_explicit_consent` is rejected with HTTP `422`).
3. **Cross-customer idempotency:** Unique partial index `uq_lost_demand_store_idempotency_key` on `(store_id, idempotency_key)` prevents duplicate entries from retried requests. If a different customer reuses an existing key in the same store, the API returns **HTTP `409`** (`idempotency_conflict`) without leaking data.
4. **FIFO restock allocation (service layer):** `LostDemandService.restock_and_allocate()` adds stock and atomically reserves units first-come, first-served to open, consenting, non-opted-out entries (`reserved_qty` never exceeds `stock_qty`). If 5 customers wait and 3 arrive, 3 get 2-hour holds and 2 remain waiting.
5. **2-hour reservation expiry & handover:** `expire_and_handover_reservations()` atomically expires overdue holds, marks the expired demand `dismissed`, releases `reserved_qty`, and allocates the unit to the next waiting customer.
6. **Atomic confirmation & recovered revenue:** `confirm_reservation()` checks customer ownership and executes a conditional customer opt-out write guard inside one MongoDB transaction, decrementing both `stock_qty` and `reserved_qty`. **Recovered revenue is counted only when an order is created from a ledger entry** (`status: "won_back"` with a string `recovered_order_id`).
7. **Atomic `STOP`:** `POST /api/customers/stop` runs in one MongoDB transaction to mark `customers.opt_in_status = "opted_out"`, cancel `pending` follow-ups, decline `open` lost demand, and release held reservations safely.

---

## Architecture

```mermaid
flowchart LR
    WA["WhatsApp Customer"] <-->|"Meta WhatsApp Cloud"| KIPPS["Kipps.AI WhatsApp Agent"]
    KIPPS -->|"HTTPS JSON + X-MunimAI-Api-Key"| API["FastAPI Backend (app/main.py)"]
    OWNER["Store Owner (Browser)"] -->|"HTTP Basic Auth"| DASH["/dashboard & /dashboard/api/data"]
    DASH --> MONGO["MongoDB Atlas (munimai DB)"]
    API --> ROUTES["app/api_routes.py"]
    ROUTES --> CAT["app/catalog.py (Read-only Search & Slots)"]
    ROUTES --> ORD["app/orders.py (Transactional Quotes & Orders)"]
    ROUTES --> LD["app/lost_demand.py (Lost Demand & Reservations)"]
    ROUTES --> FU["app/followups.py (STOP & Disabled Outbound Sender)"]
    CAT & ORD & LD & FU --> MONGO
    ROUTES -->|"Post-commit, non-blocking"| KC["app/kipps_client.py"]
    KC -->|"Documented Contacts/Tags API"| KIPPS_API["Kipps.AI REST API"]
    OWNER_API["POST /api/owner/command"] -.->|"HTTP 503 Fail-Closed"| ROUTES
    NLU["app/nlu.py (Gemini JSON Extractor)"] -.->|"Standalone module (eval/tests)"| GEM["Gemini REST API"]
```

See [`docs/architecture.md`](docs/architecture.md) for detailed component boundaries, transaction flows, and service lifecycle.

---

## Technology Stack

- **Language / Runtime:** Python (targeted for Python 3.12; tested locally on Python 3.15.2 — all `app/*.py` files parse cleanly under Python 3.12 AST).
- **Web Framework:** FastAPI (`>=0.115.0`) + Uvicorn (`>=0.32.0`) + Pydantic (`>=2.9.0`).
- **Database:** MongoDB Atlas via PyMongo (`>=4.9.0`) with strict `$jsonSchema` validators, multi-document ACID transactions, and 44 custom indexes across 10 core collections plus `raw_events`.
- **HTTP Client:** `httpx` (`>=0.27.0`) for Kipps Contacts/Tags/WhatsApp API and Gemini REST API.
- **Config:** `python-dotenv` (`>=1.0.1`).
- **Testing:** `pytest` (`>=8.3.0`).
- **LLM (standalone NLU layer):** Google Gemini (`gemini-3.5-flash-lite` default via `x-goog-api-key` header).
- **External Platform:** Kipps.AI WhatsApp Agent & Contacts API.

---

## Project Directory Structure

```text
e:\kipps\
├── app/
│   ├── __init__.py
│   ├── api_common.py        # Auth dependency, phone normalization, response envelope, masking
│   ├── api_routes.py        # All /api/* Kipps Agent Function routes
│   ├── catalog.py           # Read-only Hinglish product search, alternatives, open slots, ownership checks
│   ├── config.py            # Settings dataclass loaded from environment / .env
│   ├── dashboard.py         # Dashboard metric aggregation & HTML renderer (masked phones)
│   ├── db.py                # MongoClient factory & raw_events indexes
│   ├── events.py            # Idempotent MongoRawEventStore (payload SHA-256 / event_id dedupe)
│   ├── followups.py         # DemoClock, FollowupScheduler, atomic STOP transaction
│   ├── indexes.py           # Single source of truth for 10 core collections, validators & 44 indexes
│   ├── kipps_client.py      # Documented Kipps REST client (Contacts, Tags, WhatsApp templates)
│   ├── lost_demand.py       # LostDemandService (consent, idempotency, FIFO allocation, expiry, confirm)
│   ├── main.py              # FastAPI app factory, lifespan wiring, exception handlers, health/sniffer/dashboard
│   ├── nlu.py               # Standalone Gemini JSON intent/entity extractor (no DB access)
│   ├── nlu_schema.py        # Pydantic schemas, unit normalization, STOP & injection guardrails
│   ├── orders.py            # Transactional OrderService (quotes, confirmation, fulfill)
│   ├── owner.py             # Service-level owner commands & single-use discount approvals
│   ├── security.py          # SlidingWindowRateLimiter & sanitize_error_text()
│   └── webhook_auth.py      # Configurable HMAC-SHA256 webhook verification (OFF by default)
├── data/
│   └── sharma_kirana_demo.json  # Fictional Sharma Kirana Store seed data (DEMO_DATA)
├── docs/
│   ├── api_reference.md
│   ├── architecture.md
│   ├── database.md
│   ├── demo_rehearsal_checklist.md
│   ├── deployment.md
│   ├── kipps_agent_functions.md
│   ├── kipps_api.md
│   ├── limitations.md
│   ├── openapi.json         # Generated from FastAPI app.openapi()
│   ├── operations.md
│   ├── security.md
│   ├── setup.md
│   └── testing.md
├── scripts/
│   ├── eval_nlu_20.py       # Live 20-message Hinglish NLU evaluation (uses Gemini quota)
│   ├── seed_demo.py         # Idempotent demo seed reset/reload script
│   ├── setup_indexes.py     # Non-destructive validator & index setup script
│   └── verify_kipps.py      # Probes documented Kipps Contacts/Tags/WhatsApp endpoints
├── tests/                   # 15 test files (82 tests total: in-memory + live Atlas)
├── .env.example             # Sanitized environment template
├── .gitignore
├── audit1.md                # Earlier technical audit snapshot
├── requirements.txt
└── README.md
```

---

## Prerequisites

- **Python 3.12+** (tested on Windows with Python 3.15.2; all `app/*.py` files pass Python 3.12 syntax checks).
- **MongoDB Atlas** cluster (M0+ replica set required for multi-document transactions).
- **Kipps.AI account** with API key (optional for local unit tests; required for live CRM sync and WhatsApp Agent).
- **Gemini API key** (optional; only needed for `app/nlu.py` / `scripts/eval_nlu_20.py`).
- **Git**.
- *(Optional, dev/testing only)* **Cloudflare Tunnel (`cloudflared`)** to expose localhost HTTPS to Kipps during development.

---

## Installation

### Windows (PowerShell 5.1)

```powershell
git clone https://github.com/ManthanJain777/munimai.git
cd munimai

python -m venv .venv
.\.venv\Scripts\Activate.ps1

pip install --upgrade pip
pip install -r requirements.txt

Copy-Item .env.example .env
# Edit .env with your own values (never commit .env!)
```

> If your system runs multiple Python versions, invoke `.\.venv\Scripts\python.exe` explicitly.

### Linux / macOS (bash)

```bash
git clone https://github.com/ManthanJain777/munimai.git
cd munimai

python3.12 -m venv .venv
source .venv/bin/activate

pip install --upgrade pip
pip install -r requirements.txt

cp .env.example .env
# Edit .env with your own values (never commit .env!)
```

---

## MongoDB Atlas Configuration

1. Create a MongoDB Atlas cluster (replica set is enabled by default on Atlas, including M0).
2. Create a database user with read/write permissions on the `munimai` database.
3. Add your development IP (or host egress IP) to Atlas Network Access.
4. Copy the SRV connection string into `MONGODB_URI` in `.env` (no real credentials shown):
   ```env
   MONGODB_URI=mongodb+srv://<username>:<password>@<cluster>.mongodb.net/
   MONGODB_DB_NAME=munimai
   ```
5. Create all 10 collections, strict JSON schema validators, and 44 custom indexes:
   ```bash
   python scripts/setup_indexes.py
   ```
6. Seed the fictional **Sharma Kirana Store** demo catalogue, demo customer, and delivery slots (safe to run repeatedly):
   ```bash
   python scripts/seed_demo.py
   ```

> **Note:** `scripts/seed_demo.py` deletes and reloads **only** documents with `is_demo: true` for the target `store_id`. It leaves non-demo documents untouched. See [`docs/database.md`](docs/database.md) for the complete index inventory.

---

## Environment Variables

All configuration is read from environment variables / `.env` (see [`.env.example`](.env.example), [`app/config.py`](app/config.py), [`app/main.py`](app/main.py), and [`app/nlu.py`](app/nlu.py)).

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `MONGODB_URI` | Yes (for DB features) | `""` | MongoDB Atlas SRV connection string. |
| `MONGODB_DB_NAME` | No | `munimai` | Target MongoDB database name. |
| `STORE_ID` | No | `sharma-kirana-demo-001` | Tenant/store scope applied to every record and query. |
| `MUNIMAI_API_KEY` | **Yes (startup fails if empty)** | `""` | Shared secret expected in `X-MunimAI-Api-Key` for every `/api/*` route. |
| `KIPPS_API_BASE_URL` | No | `https://backend.kipps.ai` | Base URL for Kipps REST API. |
| `KIPPS_API_KEY` | No | `""` | Kipps API key used for optional post-commit CRM stage sync. |
| `KIPPS_AUTH_SCHEME` | No | `Api-Key` | `Authorization` header prefix (`Api-Key`, `Bearer`, `Token`, or `""`). |
| `GEMINI_API_KEY` | No | `""` | Gemini API key for standalone `app/nlu.py`. |
| `GEMINI_MODEL` | No | `gemini-3.5-flash-lite` | Gemini model ID for `app/nlu.py`. |
| `SNIFFER_ENABLED` | No | `false` | Enables temporary `POST /webhooks/sniffer` (`404` when `false`). |
| `WEBHOOK_VERIFY_SIGNATURE` | No | `false` | **Open risk:** stays `false` until Kipps documents webhook signing. |
| `WEBHOOK_SIGNATURE_HEADER` | No | `""` | Header name when `WEBHOOK_VERIFY_SIGNATURE=true`. |
| `WEBHOOK_SECRET` | No | `""` | HMAC-SHA256 secret when `WEBHOOK_VERIFY_SIGNATURE=true`. |
| `OWNER_PHONE` | No | `""` | Registered owner WhatsApp phone (note: `/api/owner/command` remains disabled `503`). |
| `DEMO_CLOCK_ENABLED` | No | `false` | Enables `/demo/clock*` endpoints (keep `false` in production). |
| `DASHBOARD_USERNAME` | No | `owner` | HTTP Basic Auth username for `/dashboard`. |
| `DASHBOARD_PASSWORD` | No (required for dashboard) | `""` | HTTP Basic Auth password (dashboard returns `503` when blank). |

---

## Running the Backend Locally

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Verify health:

```bash
curl http://127.0.0.1:8000/health
```

Expected response shape:

```json
{
  "status": "ok",
  "mongo_connected": true,
  "store_id": "sharma-kirana-demo-001",
  "sniffer_enabled": false,
  "webhook_verify_signature": false,
  "free_form_reply_status": "unresolved"
}
```

## Cloudflare Quick Tunnel (Development / Testing ONLY)

> **Warning:** A Cloudflare Quick Tunnel (`trycloudflare.com`) generates an ephemeral public URL and has **no SLA or stable hostname**. Use it **strictly for local development and hackathon testing**—never for production traffic.

```bash
# With uvicorn running on port 8000:
cloudflared tunnel --url http://127.0.0.1:8000
```

Configure the printed `https://<random>.trycloudflare.com` URL as the base URL for your Kipps API Functions, and always keep `MUNIMAI_API_KEY` set and `SNIFFER_ENABLED=false` unless actively discovering webhooks.

---

## Kipps.AI Integration Setup

Full copy-pasteable schemas, examples, and field tables are in [`docs/kipps_agent_functions.md`](docs/kipps_agent_functions.md) and [`docs/openapi.json`](docs/openapi.json).

1. Connect your WhatsApp Business number and agent in the Kipps dashboard.
2. Register these customer-facing API Functions pointing at your HTTPS backend URL, passing header `X-MunimAI-Api-Key: <MUNIMAI_API_KEY>`:
   - `GET /api/slots`
   - `POST /api/products/search`
   - `POST /api/quotes/create-single` *(flat primitive payload — recommended over `/api/quotes` for Kipps UI)*
   - `POST /api/quotes/confirm`
   - `POST /api/lost-demand`
   - `POST /api/lost-demand/consent`
   - `POST /api/reservations/confirm`
   - `POST /api/customers/stop`
3. Do **not** register `POST /api/owner/command` in the customer-facing agent (it intentionally returns `HTTP 503`).
4. **Verify manually in Kipps dashboard** before go-live:
   - Whether custom HTTP header `X-MunimAI-Api-Key` is sent on every API Function call.
   - Whether `customer_phone` can be injected from a trusted WhatsApp sender variable instead of LLM-parsed text.
   - That `max_results` on `POST /api/products/search` is typed as `Integer` (or omitted).
   - That Meta WhatsApp display-name / payment status on the connected number does not block delivery (e.g. Meta error `131037`).

---

## API Endpoint Overview

| Method | Path | Auth | Status | Summary |
| --- | --- | --- | --- | --- |
| `GET` | `/health` | Public | Active | Liveness, MongoDB ping, flags, reply status |
| `GET` | `/api/slots` | `X-MunimAI-Api-Key` | Active | Open delivery slots with remaining capacity |
| `POST` | `/api/products/search` | `X-MunimAI-Api-Key` | Active | Hinglish search, stock tiers, cheaper alternatives |
| `POST` | `/api/quotes` | `X-MunimAI-Api-Key` | Active | Multi-item quote creation (code-priced, 15m TTL) |
| `POST` | `/api/quotes/create-single` | `X-MunimAI-Api-Key` | Active | Flat single-SKU quote wrapper for Kipps |
| `POST` | `/api/quotes/confirm` | `X-MunimAI-Api-Key` | Active | Atomic quote confirmation & order creation |
| `POST` | `/api/lost-demand` | `X-MunimAI-Api-Key` | Active | Record lost demand (requires `consented: true`) |
| `POST` | `/api/lost-demand/consent` | `X-MunimAI-Api-Key` | Active | Update product-specific consent on open entry |
| `POST` | `/api/reservations/confirm` | `X-MunimAI-Api-Key` | Active | Convert held restock reservation into order |
| `POST` | `/api/customers/stop` | `X-MunimAI-Api-Key` | Active | Atomic, idempotent global opt-out (`STOP`) |
| `POST` | `/api/owner/command` | `X-MunimAI-Api-Key` | **Disabled (`503`)** | Fails closed (`owner_auth_unverified`) |
| `POST` | `/webhooks/sniffer` | Gated (`SNIFFER_ENABLED`) + key | Disabled by default | Raw-event discovery store (`404` when off) |
| `GET` | `/dashboard` | HTTP Basic Auth | Active | Self-contained HTML store dashboard |
| `GET` | `/dashboard/api/data` | HTTP Basic Auth | Active | Dashboard metrics JSON (masked phones) |
| `GET` | `/demo/clock` | Gated (`DEMO_CLOCK_ENABLED`) | Disabled by default | Demo test clock readout |
| `POST` | `/demo/clock/advance` | Gated (`DEMO_CLOCK_ENABLED`) | Disabled by default | Advance demo clock |
| `POST` | `/demo/clock/reset` | Gated (`DEMO_CLOCK_ENABLED`) | Disabled by default | Reset demo clock to UTC |

Detailed schemas and error codes: [`docs/api_reference.md`](docs/api_reference.md).

---

## Example WhatsApp Customer Journeys

### Order creation & confirmation
1. Customer: *"Bhaiya, 5 kilo atta chahiye"*
2. Kipps calls `POST /api/products/search` (`{"query": "atta"}`) → receives `ATTA-AASHIRVAAD-5KG` (`Rs 260`, `stock_status: "available"`).
3. Kipps calls `GET /api/slots` → offers open slots (e.g. `Today Evening`).
4. Kipps calls `POST /api/quotes/create-single` (`customer_phone`, `sku`, `qty`, `slot_id`) → receives `quote_id` and code-computed total.
5. Customer explicitly replies *"Haan confirm kar do"*.
6. Kipps calls `POST /api/quotes/confirm` (`quote_id`, `customer_phone`, `slot_id`, `idempotency_key`) → atomic MongoDB transaction creates the order, deducts stock, books the slot, and runs non-blocking CRM sync.

### Lost Demand workflow
1. Customer asks for `Basmati Rice 5 kg` (`stock_qty: 0`).
2. `POST /api/products/search` returns `status: "alternative_available"` with `India Gate Basmati 5 kg` (`Rs 520`, `Rs 40 zyada`).
3. If the customer declines the alternative, Kipps asks explicit permission: *"Kya stock aane par notify karein?"*
4. Only after *"Haan"*, Kipps calls `POST /api/lost-demand` with `consented: true` → saves entry (`notify_consent: "consented"`, product-specific only).
5. When restocked via `LostDemandService.restock_and_allocate()` *(service layer)*, waiting entries receive 2-hour atomic holds FIFO.
6. Customer confirms via `POST /api/reservations/confirm` → order created, `lost_demand.status = "won_back"`, recovered revenue incremented.

---

## Testing

Run the full suite (in-memory + live MongoDB Atlas tests):

```bash
pytest -v
```

Latest verified run (Increment 3): **`82 passed, 0 failed, 0 skipped, 1 warning`** (`491.79s`).

Run fast unit/in-memory tests only:

```bash
pytest tests/test_api_phase2a.py tests/test_api_phase2b.py tests/test_app.py tests/test_demo_metadata.py tests/test_lost_demand_increment1.py tests/test_nlu.py tests/test_search_validation_diag.py tests/test_dashboard_and_report.py tests/test_security_and_reliability.py -v
```

> Avoid running `scripts/eval_nlu_20.py` repeatedly on a free-tier Gemini key to prevent HTTP `429` quota exhaustion.

See [`docs/testing.md`](docs/testing.md) for the complete test matrix.

---

## Deployment Guidance

Do **not** deploy with a Cloudflare Quick Tunnel or `DEMO_CLOCK_ENABLED=true`. For production hosting (e.g., managed container/PaaS):
- Run `uvicorn app.main:app --host 0.0.0.0 --port $PORT` behind TLS termination.
- Inject all secrets via platform environment variables (never commit `.env`).
- Restrict MongoDB Atlas network access to your host's egress IPs.
- Keep `SNIFFER_ENABLED=false` and `DEMO_CLOCK_ENABLED=false`.
- Rotate any API keys or database passwords ever shared outside your secrets manager.
- Replace the in-memory `SlidingWindowRateLimiter` if running multiple replicas.

See [`docs/deployment.md`](docs/deployment.md) and [`docs/operations.md`](docs/operations.md).

---

## Security Considerations & Known Limitations

- `X-MunimAI-Api-Key` authenticates **Kipps as a caller**, not individual WhatsApp end-users. Trusted sender-phone injection from Kipps is still unconfirmed.
- `POST /api/owner/command` is **intentionally disabled (`HTTP 503`)** until trusted owner identity is available.
- Automatic outbound WhatsApp follow-ups are **disabled** (`_disabled_outbound_sender`).
- Kipps outbound webhook signing format and free-form reply API are **undocumented** in [`docs/kipps_api.md`](docs/kipps_api.md).
- Durable Kipps CRM sync retry queue is **not** implemented (post-commit failures return `crm_sync: "failed_non_blocking"`).
- Demo seed slots in `data/sharma_kirana_demo.json` use fixed dates (`2026-12-23`, `2026-12-24`) rather than dates relative to today.
- Meta WhatsApp integration issues (such as display-name approval error `131037` or billing/payment limits) are external to the FastAPI backend.

Full details: [`docs/security.md`](docs/security.md) and [`docs/limitations.md`](docs/limitations.md).

---

## Troubleshooting

- **Startup fails with `MUNIMAI_API_KEY is missing`:** Set `MUNIMAI_API_KEY` in `.env` or environment.
- **`GET /health` shows `mongo_connected: false`:** Verify `MONGODB_URI`, Atlas IP allowlist, and database user credentials.
- **`HTTP 401` on `/api/*`:** Confirm header name is exactly `X-MunimAI-Api-Key` and matches `MUNIMAI_API_KEY`.
- **`HTTP 404` on `/webhooks/sniffer`:** Expected when `SNIFFER_ENABLED=false`.
- **`HTTP 503` on `/dashboard`:** Set a non-empty `DASHBOARD_PASSWORD`.
- **`HTTP 503` on `/api/owner/command`:** Expected fail-closed behavior (`owner_auth_unverified`).
- **`HTTP 422` on `/api/products/search` (`max_results`):** Ensure Kipps passes an integer (`1`–`10`) or omits `max_results`.
- **Gemini `429`/`503` in `app/nlu.py`:** Free-tier quota hit; safe fallback triggers automatically.

See [`docs/operations.md`](docs/operations.md) for more runbooks.

---

## Roadmap

1. Verify Kipps custom-header support and trusted WhatsApp sender-phone variable injection.
2. Enable `POST /api/owner/command` **only** once Kipps provides cryptographically verifiable or platform-trusted owner identity.
3. Wire outbound WhatsApp follow-ups once Kipps documents free-form replies and/or approved templates are configured.
4. Implement a durable MongoDB retry queue for post-commit Kipps CRM stage sync.
5. Verify and enable webhook signature validation (`WEBHOOK_VERIFY_SIGNATURE=true`) once documented by Kipps.
6. Replace fixed seed slot dates in `data/sharma_kirana_demo.json` with relative-to-today generation.
7. Move rate limiting to a shared store (e.g., Redis) before horizontal scaling.

---

## License & Contributing

- **License:** No `LICENSE` file is currently present in this repository. All rights remain reserved by the repository owner unless a license is added.
- **Contributing:** No separate `CONTRIBUTING.md` exists yet. For changes, work in focused increments, keep business logic in services (never in routers or LLM prompts), preserve `store_id` isolation and secret scrubbing, run `pytest -v`, and run `git diff --check` before submitting a pull request.

