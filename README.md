# MunimAI

**AI-assisted WhatsApp sales backend and Lost Demand Ledger for Indian kirana stores**
*Kipps.AI Developer Hackathon – Season 2, 2026 (Sales Track)*

<p align="center">
  <img src="docs/images/munimai_banner.jpg" alt="MunimAI conceptual banner illustration" width="900" />
</p>

<p align="center">
  <em>Illustration: Conceptual project banner artwork (not a real WhatsApp screenshot). Verified Kipps.AI screenshots are embedded under <a href="#visual-workflows--screenshots">Visual Workflows &amp; Screenshots</a>.</em>
</p>

<p align="center">
  <a href="https://youtu.be/JTVmA311xWM"><strong>▶ Watch MunimAI Demo on YouTube</strong></a> ·
  <a href="MunimAI_Hackathon_Demo_2026/MunimAI_Hackathon_Demo_2026.mp4"><strong>Final MP4 (3:37, 1080p)</strong></a> ·
  <a href="docs/api_reference.md"><strong>API Reference</strong></a> ·
  <a href="docs/openapi.json"><strong>OpenAPI Spec</strong></a> ·
  <a href="docs/limitations.md"><strong>Limitations &amp; Status</strong></a>
</p>

> **Honest status summary:** MunimAI's FastAPI backend, transactional ordering engine, Lost Demand Ledger backend, idempotency guarantees, and owner dashboard are **implemented and verified (`82 passed, 0 failed, 0 skipped, 1 warning`)**. It is **not yet production-ready** for unattended deployment: `record_lost_demand` is registered in Kipps Functions (`is_active: true`) but **explicitly disabled in `Munim`'s active prompt** (`0` execution traces), `/api/owner/command` fails closed (`HTTP 503`, `owner_auth_unverified`), automatic outbound WhatsApp follow-ups are disabled, and webhook signature verification is off by default. See [Project Limitations & Current Implementation Status](#project-limitations--current-implementation-status).

---

## Table of Contents

1. [Problem Statement](#problem-statement)
2. [Our Solution](#our-solution)
3. [Key Features](#key-features)
4. [How MunimAI Works](#how-munimai-works)
5. [System Architecture](#system-architecture)
6. [Visual Workflows & Screenshots](#visual-workflows--screenshots)
7. [Kipps.AI Integration](#kippsai-integration)
8. [Technology Stack](#technology-stack)
9. [Backend Implementation](#backend-implementation)
10. [API Documentation](#api-documentation)
11. [Security & Reliability](#security--reliability)
12. [Testing Results](#testing-results)
13. [Demo Video](#demo-video)
14. [Setup & Installation](#setup--installation)
15. [Project Limitations & Current Implementation Status](#project-limitations--current-implementation-status)
16. [Future Improvements](#future-improvements)
17. [Project Structure](#project-structure)
18. [Conclusion](#conclusion)

---

## Problem Statement

Neighbourhood kirana stores in India handle dozens of customer enquiries over WhatsApp every day in a mix of **Hindi, Hinglish, and English**—complete with spelling variants, typos, and informal units (*"5 kilo aata"*, *"2 litre tel"*, *"basmati chawal"*).

On a busy shop counter:
- Customers ask for products that are temporarily out of stock or not listed.
- Delivery slots fill up during peak evening hours.
- Missed requests stay buried in chat history, so the shopkeeper loses track of **what demand was missed**, **who wanted it**, and **how to win it back** after restocking.

## Our Solution

**MunimAI** separates **conversational AI** from **deterministic business truth**:

- **Kipps.AI (`Munim` agent + Gemini)** handles natural WhatsApp conversation in Hindi, Hinglish, and English.
- **MunimAI's FastAPI backend** owns catalogue search, exact integer-paise pricing, stock availability tiers, expiring quotes, delivery slot capacity, atomic order confirmation, consent-gated Lost Demand records, and opt-out (`STOP`) compliance.
- **MongoDB Atlas** stores all application state with strict `$jsonSchema` validators, multi-document ACID transactions, and `store_id` isolation.
- **The LLM never touches the database** and never decides prices, stock, discounts, slots, or orders.

## Key Features

| Feature | Backend Status | Kipps Agent Status | Summary |
| --- | --- | --- | --- |
| Hinglish/English Product Search | Implemented & tested | **Active (`search_products`)** | Expands spelling variants (`atta`/`aata`, `chawal`/`rice`, `tel`/`oil`, `namak`/`salt`), suggests up to 3 cheaper in-stock alternatives, masks exact stock counts (`available` / `low_stock` / `out_of_stock`), and handles generic queries as `ambiguous`. |
| Delivery Slot Lookup | Implemented & tested | **Active (`get_slots`)** | Returns only open delivery slots where `booked_count < capacity`. |
| Code-Priced Expiring Quotes | Implemented & tested | **Active (`create_quote`)** | Prices from MongoDB in integer paise, binds quote to `(store_id, customer_id)`, sets 15-minute TTL. Includes flat `/api/quotes/create-single` for Kipps primitive-attribute UI. |
| Transactional Order Confirmation | Implemented & tested | **Active (`confirm_order`)** | Rechecks price, stock, and slot capacity inside **one MongoDB ACID transaction** with idempotency key and ownership check (`not_your_quote`). |
| **Lost Demand Ledger** | Implemented & tested | **Registered (`is_active: true`), prompt-disabled (`0` traces)** | Requires explicit `consented: true`, stores product-specific consent separately from marketing opt-in, rejects client-supplied prices, enforces `HTTP 409` cross-customer idempotency conflict, plus service-layer FIFO & 2h reservation expiry/handover. |
| Atomic `STOP` / Opt-Out | Implemented & tested | Not registered | Single MongoDB transaction opts out customer, cancels pending follow-ups, declines open demand, and releases held reservations safely. |
| Password-Protected Owner Dashboard | Implemented & tested | Direct DB read (Basic Auth) | `GET /dashboard` & `/dashboard/api/data` show funnel, orders, lost value by reason, waiting demand per product, recovered revenue, and masked automation timeline. |
| Standalone NLU Extractor (`app/nlu.py`) | Implemented & unit-tested | Not called by `/api/*` | Gemini JSON extractor with `extra="forbid"`, retry-once fallback, delimiter escaping, and deterministic `STOP`/injection guardrails. |
| Non-Blocking Kipps CRM Stage Sync | Implemented (post-commit) | Runs after order commit | Updates Kipps contact stage tag & custom fields via documented APIs without ever rolling back the committed order. No durable retry queue yet. |
| Owner Command API (`POST /api/owner/command`) | **Disabled (fail-closed `503`)** | Do not register | Returns `owner_auth_unverified` until Kipps provides trusted sender identity. |
| Automatic Outbound WhatsApp Follow-ups | **Disabled / unwired** | Disabled | `FollowupScheduler` uses `_disabled_outbound_sender` in `app/main.py`; no background worker runs. |

## How MunimAI Works

1. **Customer sends a WhatsApp message** in Hindi, Hinglish, or English (e.g., *"Amul butter 500g hai?"* or *"5 kilo aata chahiye"*).
2. **`Munim` (Kipps.AI AI WhatsApp Agent)** powered by Gemini interprets intent and invokes flat primitive **API Functions**.
3. **FastAPI validates & authenticates** every request using `X-MunimAI-Api-Key` (`hmac.compare_digest`), rate limiting, `extra="forbid"` Pydantic models, and Indian mobile normalization.
4. **MongoDB Atlas serves business truth** strictly scoped to `STORE_ID` (`sharma-kirana-demo-001` for demo data).
5. **Validated JSON returns to Kipps** with a stable `status`, masked `customer_ref`, `message_for_customer`, and `next_action`.
6. **Orders require explicit customer approval** and execute atomically inside one MongoDB transaction so price, stock, and slot capacity never drift or go negative.

## System Architecture

![MunimAI Overall System Architecture](docs/images/workflows/overall_system_architecture.png)

- **Green** components are active and verified in `Munim` and the backend.
- **Amber** components are implemented (and `record_lost_demand` is registered in Kipps), **but disabled in `Munim`'s active prompt / not runtime-validated via Kipps**.
- **Red / Dashed** components are intentionally disabled (`HTTP 503` owner gate, disabled outbound follow-up sender) or standalone (`app/nlu.py`).

Detailed component boundaries and sequence diagrams: [`docs/architecture.md`](docs/architecture.md).

## Visual Workflows & Screenshots

### Workflow Diagrams

#### Product Discovery Workflow
![Product Discovery Workflow](docs/images/workflows/product_discovery_workflow.png)
*`not_found` indicates the item was not found in the store's catalogue — it does **not** necessarily mean the item is out of stock.*

#### Order Creation & Confirmation Workflow
![Order Creation and Confirmation Workflow](docs/images/workflows/order_creation_confirmation_workflow.png)
*Orders are confirmed **only** after explicit customer approval (`Haan / Confirm`) and an atomic MongoDB transaction validating price, stock, and slot capacity.*

#### Lost Demand Ledger Workflow *(Intended Backend Flow — Prompt-Disabled in `Munim`)*
![Lost Demand Ledger Workflow](docs/images/workflows/lost_demand_workflow.png)
*Backend implementation and tests are complete. `record_lost_demand` is registered in Kipps (`is_active: true`), **but `Munim`'s active prompt forbids calling it** (`0` live execution traces; automatic outbound restock alerts are disabled).*

---

### Genuine Kipps.AI Dashboard Screenshots *(Read-Only, Redacted)*

#### 1. `Munim` AI WhatsApp Agent — Configured Functions
![MunimAI Kipps Functions list](MunimAI_Hackathon_Demo_2026/assets/kipps_captures/scene2_kipps_agent_and_functions.png)

*Shows the real `Munim` agent `Functions` tab with all 7 configured functions: `assign_to_human_agent`, `tag_contact_pending_complaint`, `get_slots`, `confirm_order`, `create_quote`, `search_products`, and `record_lost_demand` (no secrets or phone numbers visible).*

#### 2. Real `search_products` Execution Trace — `Amul butter 500g` (`23 Dec 2026, 18:55 IST`)
![Amul butter search_products execution trace](MunimAI_Hackathon_Demo_2026/assets/kipps_captures/scene3_amul_butter_search_trace.png)

*Genuine Kipps execution trace showing `search_products({"query": "Amul butter 500g"})` returning `ok: false, status: "not_found"` with zero hallucinated price. This conversation turn showed `delivery_status: "read"` (customer header cropped out).*

#### 3. Real Order Traces — `get_slots`, `create_quote` & `confirm_order` (`ORD-710AA4CEBB`, `23 Dec 2026, 17:27 IST`)
![Redacted slots, quote, and order confirmation traces](MunimAI_Hackathon_Demo_2026/assets/kipps_captures/scene4_slots_quote_confirm_traces.png)

*Previously completed demonstration (`23 Dec 2026`, `2 × Aashirvaad Atta 5 kg @ Rs 260 = Rs 520`, `Today Evening`). **Transparency note:** both traces sent a **placeholder `customer_phone` (`ending 3210`)**, NOT the real WhatsApp sender (`ending 0239`). Raw phone values are redacted in `PARAMS SENT`; sender identity is unverified.*

#### 4. Genuine WhatsApp Delivery Failure — Meta Error `131037` (`12/23/2026, 5:27:46 PM`)
![Message Details modal showing Meta Error 131037](MunimAI_Hackathon_Demo_2026/assets/kipps_captures/scene6_error_131037_message.png)

*Real `Message Details` dialog for `ORD-710AA4CEBB` showing `Delivery Failed` with `Error Code: 131037` ("WhatsApp provided number needs display name approval before message can be sent."). Test business number is redacted (`ending 4078`).*

## Kipps.AI Integration

- **Agent:** `Munim` (AI WhatsApp Agent in Kipps.AI, active version `2026-12-23 13:24:30 UTC` / `18:54 IST`).
- **Conversational AI:** Gemini (`Gemini 3.5 flash lite`) inside Kipps.AI handles dialogue; backend code handles all pricing, inventory, quotes, slots, and orders.
- **Data Persistence:** MongoDB Atlas stores products, customers, quotes, orders, slots, lost demand, reservations, approvals, follow-ups, events, and raw webhook captures.
- **Core Configured & Tested API Functions:**

| Function | Method & Path | Purpose |
| --- | --- | --- |
| `search_products` | `POST /api/products/search` | Search the actual product catalogue and inventory (returns stock tiers, not exact counts) |
| `get_slots` | `GET /api/slots` | Retrieve open delivery slots with remaining capacity |
| `create_quote` | `POST /api/quotes/create-single` | Create a code-priced, expiring order quote (flat primitive payload for Kipps UI) |
| `confirm_order` | `POST /api/quotes/confirm` | Confirm an order atomically after explicit customer approval |

- **Additional Kipps-side entries:**
  - `assign_to_human_agent` & `tag_contact_pending_complaint` — built-in Kipps functions.
  - `record_lost_demand` (`POST /api/lost-demand`, created `2026-12-23T13:14:18Z`) — registered with `is_active: true`, **explicitly disabled in `Munim`'s active system prompt** (`"Currently inactive. Never call."`), **`0` execution traces**.
- **Privacy:** API keys, secret header values, tunnel credentials, and customer phone numbers are **never** published in this repository.
- **Evidence note:** Only the four core API functions above (`search_products`, `get_slots`, `create_quote`, `confirm_order`) have verified Kipps execution traces. Other documented backend endpoints are tested via automated unit/integration tests.

See [`docs/kipps_agent_functions.md`](docs/kipps_agent_functions.md) for flat JSON schemas and [`docs/kipps_api.md`](docs/kipps_api.md) for the documented Kipps OpenAPI subset.

## Technology Stack

- **Backend:** Python (targeted for 3.12; tested locally on 3.15.2 — all `app/*.py` files pass Python 3.12 AST checks), FastAPI (`>=0.115.0`), Uvicorn (`>=0.32.0`), Pydantic (`>=2.9.0`).
- **Database:** MongoDB Atlas via PyMongo (`>=4.9.0`) with strict `$jsonSchema` validation, multi-document ACID transactions, and **44 custom indexes** across **10 core collections** + `raw_events`.
- **AI / Conversation:** Kipps.AI WhatsApp Agent (`Gemini 3.5 flash lite`); standalone `app/nlu.py` module using Gemini REST API (`x-goog-api-key` header).
- **HTTP / Config / Testing:** `httpx` (`>=0.27.0`), `python-dotenv` (`>=1.0.1`), `pytest` (`>=8.3.0`).
- **Dashboard:** Self-contained HTML/JSON dashboard (`app/dashboard.py`) with HTTP Basic Auth and masked phone numbers.

## Backend Implementation

- **`app/catalog.py`** — Read-only Hinglish/English product matching, cheaper alternative lookup, stock-tier masking (`available`, `low_stock` ≤ 3, `out_of_stock`), open slot queries, and read-only ownership lookups.
- **`app/orders.py` (`OrderService`)** — Code-calculated quotes (15m TTL), slot override, explicit confirmation in one ACID transaction (price/stock/slot recheck, non-negative counters, idempotency key, demo-metadata propagation).
- **`app/lost_demand.py` (`LostDemandService`)** — Explicit consent gate (`require_consent=True`), DB-only pricing, cross-customer `idempotency_conflict` (`HTTP 409`), consent-scope isolation, service-layer FIFO restock allocation, 2-hour reservation expiry & handover, and conditional customer opt-out guard during confirmation.
- **`app/followups.py` (`FollowupScheduler`)** — Atomic single-transaction `handle_stop()`, retry-limited scheduling, 24-hour window / template checks, demo offset clock. Wired with `_disabled_outbound_sender` in `app/main.py`.
- **`app/owner.py` (`OwnerService`)** — Constant-time owner command logic & single-use discount approvals (service layer only; HTTP route intentionally returns `HTTP 503`).
- **`app/dashboard.py`** — Computes funnel, orders, lost value by reason, waiting demand per product, recovered revenue (only from won-back orders), and automation timeline with masked phones.
- **`app/kipps_client.py`** — Calls strictly documented Kipps Contacts, Tags, and WhatsApp template endpoints; `send_free_form_reply()` raises `FreeFormReplyUnresolvedError`.

Full database schema and index list: [`docs/database.md`](docs/database.md).

## API Documentation

Complete schemas, constraints, envelopes, and error codes: [`docs/api_reference.md`](docs/api_reference.md) and [`docs/openapi.json`](docs/openapi.json) (`17` paths, `13` schemas).

| Method | Path | Auth | Backend Status | Kipps Status | Purpose |
| --- | --- | --- | --- | --- | --- |
| `GET` | `/health` | Public | Active | — | Liveness, MongoDB ping, flags, reply status |
| `GET` | `/api/slots` | `X-MunimAI-Api-Key` | Active | Active (`get_slots`) | Open delivery slots (`booked_count < capacity`) |
| `POST` | `/api/products/search` | `X-MunimAI-Api-Key` | Active | Active (`search_products`) | Hinglish search, stock tiers, cheaper options |
| `POST` | `/api/quotes` | `X-MunimAI-Api-Key` | Active | Not used (nested array) | Multi-item code-priced quote |
| `POST` | `/api/quotes/create-single` | `X-MunimAI-Api-Key` | Active | Active (`create_quote`) | Flat single-SKU quote wrapper for Kipps |
| `POST` | `/api/quotes/confirm` | `X-MunimAI-Api-Key` | Active | Active (`confirm_order`) | Atomic confirmation & order creation |
| `POST` | `/api/lost-demand` | `X-MunimAI-Api-Key` | Active & tested | Registered, **prompt-disabled** (`0` traces) | Record lost demand (`consented: true` required) |
| `POST` | `/api/lost-demand/consent` | `X-MunimAI-Api-Key` | Active & tested | Not registered | Update product-specific consent on open entry |
| `POST` | `/api/reservations/confirm` | `X-MunimAI-Api-Key` | Active & tested | Not registered | Convert held reservation to order atomically |
| `POST` | `/api/customers/stop` | `X-MunimAI-Api-Key` | Active & tested | Not registered | Atomic, idempotent global opt-out (`STOP`) |
| `POST` | `/api/owner/command` | `X-MunimAI-Api-Key` | **Disabled (`503`)** | Do not register | Fails closed (`owner_auth_unverified`) |
| `POST` | `/webhooks/sniffer` | Gated + API key | Disabled by default | — | Discovery event store (`404` when off) |
| `GET` | `/dashboard` | HTTP Basic Auth | Active | — | HTML store dashboard (masked phones) |
| `GET` | `/dashboard/api/data` | HTTP Basic Auth | Active | — | Dashboard metrics JSON (masked phones) |
| `GET/POST` | `/demo/clock*` | Gated (`DEMO_CLOCK_ENABLED`) | Disabled by default | — | In-process demo clock (`403` when off) |

## Security & Reliability

- **API Authentication:** Startup fails closed if `MUNIMAI_API_KEY` is blank. Every `/api/*` route checks `X-MunimAI-Api-Key` with constant-time `hmac.compare_digest` (`HTTP 401` otherwise).
- **Rate Limiting & Payload Caps:** In-memory sliding-window rate limiter (`60/60s` on `/api/*` and `/webhooks/sniffer`, `20/60s` on `/dashboard*`); sniffer body capped at `1 MiB`.
- **Store Isolation & Atomic Invariants:** Every core collection requires `store_id`; strict `$jsonSchema` validators and transactional predicates prevent negative stock, negative reservations, or overbooked slots.
- **Ownership & Idempotency:** Foreign quotes (`not_your_quote`) and foreign reservations (`not_your_reservation`) are rejected without leaking data. Cross-customer `idempotency_key` reuse on `/api/lost-demand` returns `HTTP 409`.
- **Consent & `STOP`:** Product-specific Lost Demand consent is separate from general marketing opt-in. `fresh_explicit_consent` is rejected (`HTTP 422`). `STOP` runs atomically in one transaction and serializes against `confirm_reservation()`.
- **Privacy & Secret Scrubbing:** `mask_phone()` hides phone digits in API/dashboard outputs and logs. `RequestValidationError` omits submitted values. `sanitize_error_text()` redacts API keys, auth headers, MongoDB URIs, and Indian mobile numbers.
- **Fail-Closed Owner Gate:** `POST /api/owner/command` always returns `HTTP 503` (`owner_auth_unverified`) until trusted sender identity is verified.
- **Known Trust Gap:** `X-MunimAI-Api-Key` authenticates *Kipps as a caller*, **not** individual WhatsApp senders. Historical `ORD-710AA4CEBB` traces sent placeholder `ending 3210` instead of sender `ending 0239`.

Full details: [`docs/security.md`](docs/security.md).

## Testing Results

Latest verified full regression run (`pytest -v`, saved report `2026-12-23`):

```text
82 passed, 0 failed, 0 skipped, 1 warning in 491.79s (0:08:11)
```

- **Warning:** 1 non-blocking `StarletteDeprecationWarning` (`httpx` vs `httpx2` inside `starlette.testclient`).
- **Coverage across 15 test files:** API behaviour (`test_api_phase2a.py`, `test_api_phase2b.py`), business logic & ACID transactions (`test_orders_live.py`, `test_demo_metadata.py`), Lost Demand Ledger (`test_lost_demand_increment1.py`, `test_lost_demand_live.py`, `test_lost_demand_phase2b_live.py`), follow-ups & `STOP` (`test_followups_live.py`), owner auth & approvals (`test_owner_live.py`), NLU guardrails (`test_nlu.py`), dashboard (`test_dashboard_and_report.py`), schema/indexes/idempotent seed (`test_indexes.py`), Kipps client & sniffer (`test_app.py`), validation diagnostics (`test_search_validation_diag.py`), and security/reliability stress tests (`test_security_and_reliability.py`).
- **Atlas vs unit split:** `24` tests in `*_live.py` + `3` in `test_indexes.py` + `1` live stress test = **`28` Atlas-backed**; **`54` in-memory/unit**.

Full matrix and commands: [`docs/testing.md`](docs/testing.md).

## Demo Video

<p align="center">
  <a href="https://youtu.be/JTVmA311xWM">
    <img src="https://img.youtube.com/vi/JTVmA311xWM/maxresdefault.jpg" alt="Watch MunimAI Demo on YouTube" width="800" />
  </a>
</p>

<p align="center">
  <a href="https://youtu.be/JTVmA311xWM"><strong>▶ Watch MunimAI Demo on YouTube</strong></a> ·
  <a href="MunimAI_Hackathon_Demo_2026/MunimAI_Hackathon_Demo_2026.mp4"><strong>Download / View Final MP4 in Repository</strong></a>
</p>

The **`3:37` (`1920×1080`, `30 fps`, English subtitles, `-16.0 LUFS`)** demo walks through:
- Problem statement and MunimAI solution
- Overall system architecture
- Kipps.AI integration (`Munim` agent & real configured functions)
- WhatsApp conversational workflow & product discovery (`Amul butter 500g` → `not_found`)
- Order management & historical traces (`ORD-710AA4CEBB`, with placeholder-phone honesty note)
- Lost Demand Ledger backend implementation, consent & atomic `STOP`
- Testing results (`82 passed`) and reliability
- Current limitations (including Meta Error `131037` and disabled outbound alerts/owner API)

Supporting demo artifacts: [`claims_ledger.csv`](MunimAI_Hackathon_Demo_2026/claims_ledger.csv) · [`subtitles.srt`](MunimAI_Hackathon_Demo_2026/subtitles.srt) · [`narration_script.txt`](MunimAI_Hackathon_Demo_2026/narration_script.txt) · [`report.md`](MunimAI_Hackathon_Demo_2026/report.md).

## Setup & Installation

### Windows (PowerShell 5.1)
```powershell
git clone https://github.com/ManthanJain777/munimai.git
cd munimai
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

### Linux / macOS (bash)
```bash
git clone https://github.com/ManthanJain777/munimai.git
cd munimai
python3.12 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
```

### Configure MongoDB Atlas & Run
1. Fill `.env` from [`.env.example`](.env.example) (never commit `.env`):
   ```env
   MONGODB_URI=mongodb+srv://<username>:<password>@<cluster>.mongodb.net/
   MONGODB_DB_NAME=munimai
   STORE_ID=sharma-kirana-demo-001
   MUNIMAI_API_KEY=<generate-random-secret>
   DASHBOARD_USERNAME=owner
   DASHBOARD_PASSWORD=<strong-password>
   ```
2. Create validated collections & indexes, seed demo data, and start the server:
   ```bash
   python scripts/setup_indexes.py
   python scripts/seed_demo.py
   uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
   curl http://127.0.0.1:8000/health
   ```
3. *(Development/testing only)* Expose localhost HTTPS with a Cloudflare Quick Tunnel:
   ```bash
   cloudflared tunnel --url http://127.0.0.1:8000
   ```
   Do **not** use Quick Tunnels for production. See [`docs/setup.md`](docs/setup.md) and [`docs/deployment.md`](docs/deployment.md).

### Run Tests
```bash
# Full suite (includes live MongoDB Atlas tests)
pytest -v

# Fast in-memory subset only
pytest tests/test_api_phase2a.py tests/test_api_phase2b.py tests/test_app.py tests/test_dashboard_and_report.py tests/test_demo_metadata.py tests/test_lost_demand_increment1.py tests/test_nlu.py tests/test_search_validation_diag.py tests/test_security_and_reliability.py -v
```

## Project Limitations & Current Implementation Status

| Area | Current Status | Detail |
| --- | --- | --- |
| `record_lost_demand` in Kipps | Registered, **prompt-disabled** | Tool config has `is_active: true` (`2026-12-23T13:14:18Z`), while `Munim`'s active prompt (`13:24:30Z`) forbids calling it (`"Currently inactive. Never call."`). Zero live traces; demo DB count `0`. |
| WhatsApp sender identity | **Unverified** | Historical `ORD-710AA4CEBB` traces sent placeholder phone `ending 3210`, not the WhatsApp Inbox contact `ending 0239`. |
| Meta WhatsApp delivery | **External error `131037`** | `ORD-710AA4CEBB` confirmation failed (`12/23/2026, 5:27:46 PM`) needing Meta display-name approval; earlier `18:55 IST` Amul butter messages showed `read`. |
| `POST /api/owner/command` | **Disabled (`HTTP 503`)** | Fails closed (`owner_auth_unverified`) until trusted owner identity is available. |
| Outbound follow-up alerts | **Disabled / unwired** | Uses `_disabled_outbound_sender`; no background worker; Kipps free-form reply API undocumented. |
| Webhook signature verification | **OFF by default** | Outbound Kipps webhook signing format is undocumented in [`docs/kipps_api.md`](docs/kipps_api.md). |
| CRM sync retries | **Not durable** | Post-commit `update_contact_stage()` failure returns `failed_non_blocking`; no retry queue exists. |
| Rate limiting / Seed slots | Single-process / static | In-memory limiter per process; `data/sharma_kirana_demo.json` uses fixed dates (`2026-12-23`, `2026-12-24`). |

Full details: [`docs/limitations.md`](docs/limitations.md) and [`docs/operations.md`](docs/operations.md).

## Future Improvements

1. Obtain platform-verified WhatsApp sender identity (or terminate Meta Cloud webhooks directly with `X-Hub-Signature-256`).
2. Enable `record_lost_demand` in `Munim`'s live prompt and register consent/reservation/`STOP` functions after sender identity is verified.
3. Resolve Meta display-name approval (`131037`) and configure approved WhatsApp templates for outside-24h messages.
4. Wire outbound follow-ups and a background reservation-expiry sweep once free-form/template dispatch is verified.
5. Enable `POST /api/owner/command` only after cryptographic/platform-verified owner authentication.
6. Add a durable MongoDB retry queue for post-commit Kipps CRM sync.
7. Move rate limiting to Redis and replace static demo slot dates with relative-to-today dates.
8. Add a `Dockerfile`, CI workflow, `LICENSE`, and `CONTRIBUTING.md`.

## Project Structure

```text
e:\kipps\
├── app/                         # FastAPI app, routers, services, schemas, security
│   ├── api_common.py            # Auth dependency, phone normalization, masking, envelope
│   ├── api_routes.py            # All /api/* Kipps API Function endpoints
│   ├── catalog.py               # Read-only Hinglish search, alternatives, slots, ownership
│   ├── config.py                # Settings loader from env / .env
│   ├── dashboard.py             # Dashboard aggregation & HTML renderer (masked phones)
│   ├── db.py                    # MongoClient factory & raw_events indexes
│   ├── events.py                # Idempotent MongoRawEventStore
│   ├── followups.py             # DemoClock, FollowupScheduler, atomic STOP transaction
│   ├── indexes.py               # 10 core collections, strict validators, 44 custom indexes
│   ├── kipps_client.py          # Documented Kipps REST client (Contacts/Tags/Templates)
│   ├── lost_demand.py           # LostDemandService (consent, idempotency, FIFO, expiry)
│   ├── main.py                  # App factory, lifespan, health/sniffer/dashboard
│   ├── nlu.py                   # Standalone Gemini JSON extractor (no DB access)
│   ├── nlu_schema.py            # Pydantic NLU schemas, unit normalization, guardrails
│   ├── orders.py                # Transactional OrderService (quotes, confirm, fulfill)
│   ├── owner.py                 # Service-level owner commands & single-use approvals
│   ├── security.py              # SlidingWindowRateLimiter & sanitize_error_text()
│   └── webhook_auth.py          # Configurable HMAC-SHA256 verification (OFF by default)
├── data/
│   └── sharma_kirana_demo.json  # Fictional Sharma Kirana Store seed data (DEMO_DATA)
├── docs/
│   ├── images/
│   │   ├── munimai_banner.jpg   # Conceptual illustration banner
│   │   └── workflows/           # 4 technical workflow diagrams (PNG)
│   ├── api_reference.md         # Complete HTTP API reference
│   ├── architecture.md          # Component & transaction architecture
│   ├── database.md              # Collections, validators, and 44 custom indexes
│   ├── demo_rehearsal_checklist.md
│   ├── deployment.md            # Production hosting checklist & Quick Tunnel warning
│   ├── kipps_agent_functions.md # Kipps primitive-schema setup guide
│   ├── kipps_api.md             # Synced Kipps OpenAPI subset & gaps
│   ├── limitations.md           # Honest disabled/unverified gaps
│   ├── openapi.json             # Generated from app.main.app.openapi()
│   ├── operations.md            # Runbook & troubleshooting
│   ├── security.md              # Security controls & threat model
│   ├── setup.md                 # Windows & Linux setup guide
│   └── testing.md               # Test matrix & commands (82 passed)
├── MunimAI_Hackathon_Demo_2026/
│   ├── MunimAI_Hackathon_Demo_2026.mp4  # Final 3:37 1080p demo video
│   ├── assets/kipps_captures/           # 4 genuine redacted Kipps screenshots
│   ├── build_video.py                   # Reproducible video builder
│   ├── claims_ledger.csv                # Claim-to-evidence ledger
│   ├── narration_script.txt
│   ├── report.md
│   └── subtitles.srt
├── scripts/                     # setup_indexes, seed_demo, verify_kipps, eval_nlu_20
├── tests/                       # 15 test files (82 tests)
├── .env.example                 # Sanitized env template (placeholders only)
├── .gitignore
├── audit1.md                    # ARCHIVED historical pre-Phase-2a snapshot
├── requirements.txt
└── README.md
```

## Conclusion

MunimAI demonstrates a **safe, deterministic, transaction-backed architecture** for kirana-store commerce over WhatsApp: conversational AI through Kipps.AI and Gemini handles messy Hindi/Hinglish/English enquiries, while FastAPI and MongoDB Atlas strictly enforce pricing, stock invariants, explicit approvals, consent boundaries, and privacy—with every implemented feature, test count, and remaining limitation documented transparently.

*No `LICENSE` file is currently present in this repository; all rights remain reserved unless a license is added.*
