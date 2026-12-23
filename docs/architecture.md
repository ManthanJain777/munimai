# Architecture

MunimAI separates **conversational orchestration** (Kipps.AI) from **deterministic business truth** (FastAPI + MongoDB Atlas).

## High-Level Component Diagram

```mermaid
flowchart TB
    subgraph External
        WA["WhatsApp User"]
        KIPPS_AGENT["Kipps.AI WhatsApp Agent"]
        KIPPS_REST["Kipps.AI REST API (Contacts/Tags/Templates)"]
        GEMINI["Gemini REST API (generateContent)"]
    end

    subgraph MunimAI["MunimAI FastAPI App (app/main.py)"]
        LIFE["Lifespan Wiring (services, MongoClient, rate limiters)"]
        AUTH["API Key Auth + Rate Limiter (app/api_common.py)"]
        API["API Function Router (app/api_routes.py)"]
        OPS["Health / Sniffer (gated) / Demo Clock (gated) / Dashboard (Basic Auth)"]

        CAT["app/catalog.py (read-only)"]
        ORD["app/orders.py (OrderService)"]
        LD["app/lost_demand.py (LostDemandService)"]
        FU["app/followups.py (FollowupScheduler + _disabled_outbound_sender)"]
        OWN["app/owner.py (OwnerService — NOT exposed via HTTP)"]
        KC["app/kipps_client.py (KippsClient)"]
        NLU["app/nlu.py + app/nlu_schema.py (standalone)"]
    end

    subgraph Storage["MongoDB Atlas (munimai)"]
        CORE["10 Validated Collections (44 custom indexes)"]
        RAW["raw_events (sniffer dedupe)"]
    end

    WA <--> KIPPS_AGENT
    KIPPS_AGENT -->|"X-MunimAI-Api-Key"| AUTH --> API
    API --> CAT & ORD & LD & FU
    API -.->|"POST /api/owner/command -> HTTP 503"| OWN
    API -->|"Post-commit, non-blocking"| KC --> KIPPS_REST
    OPS --> RAW & CORE
    CAT & ORD & LD & FU & OWN --> CORE
    NLU -.->|"x-goog-api-key header"| GEM
```

## Core Design Rules

1. **Zero LLM DB access:** Neither Kipps nor `app/nlu.py` queries MongoDB or calculates prices, stock, discounts, or slots.
2. **Documented Kipps endpoints only:** `app/kipps_client.py` calls only endpoints documented in [`docs/kipps_api.md`](./kipps_api.md). Calling `send_free_form_reply()` raises `FreeFormReplyUnresolvedError`.
3. **Store isolation:** Every query, insert, update, and index is scoped to `STORE_ID` (`sharma-kirana-demo-001` by default).
4. **Atomic non-negative counters:** `stock_qty`, `reserved_qty`, and slot `booked_count` are guarded by both MongoDB `$jsonSchema` validators and conditional update predicates inside transactions.
5. **Single lifecycle instantiation:** `create_app()`'s FastAPI `lifespan` validates `MUNIMAI_API_KEY`, opens one `MongoClient`, creates `OrderService`, `LostDemandService`, `FollowupScheduler` (with `_disabled_outbound_sender`), optional `KippsClient`, and rate limiters on `app.state`, and closes clients cleanly on shutdown.
6. **Dependency-injectable for testing:** `create_app()` accepts optional overrides (`settings`, `event_store`, `ping_fn`, `dashboard_db`, `order_service`, `lost_demand_service`, `followup_scheduler`, `kipps_client`, `demo_clock`), allowing pure in-memory testing without Atlas.

## Order Confirmation Flow

```mermaid
sequenceDiagram
    participant C as Customer (WhatsApp)
    participant K as Kipps Agent
    participant A as FastAPI /api/*
    participant M as MongoDB Atlas
    participant CRM as Kipps Contacts API

    C->>K: "5 kilo atta bhej do"
    K->>A: POST /api/products/search
    A->>M: Read active products (store_id)
    A-->>K: available (stock tier only, no exact count)
    K->>A: GET /api/slots
    A-->>K: Open slots (remaining_capacity > 0)
    K->>A: POST /api/quotes/create-single
    A->>M: Read product price + slot, insert quote (15m TTL)
    A-->>K: quote_created (quote_id, total_rupees)
    K-->>C: Share total & slot, ask for explicit "Haan"
    C->>K: "Haan confirm kar do"
    K->>A: POST /api/quotes/confirm
    A->>M: Read-only ownership check (get_quote_owner_id)
    A->>M: Transaction: check idempotency, price, stock, slot -> update quote + insert order
    A->>CRM: update_contact_stage("ordered") [non-blocking]
    A-->>K: confirmed (or already_confirmed / price_changed / slot_full)
```

## Lost Demand & `STOP` Concurrency Model

- **Lost Demand recording:** `POST /api/lost-demand` checks `consented == true`, reads `products.price_paise` and demo metadata from MongoDB, checks `customers.opt_in_status != "opted_out"`, checks `(store_id, idempotency_key)` ownership, and inserts `lost_demand` with `notify_consent: "consented"` without modifying `customers.opt_in_status`.
- **`STOP` vs reservation confirmation serialization:**
  - `FollowupScheduler.handle_stop()` runs inside **one MongoDB transaction**: upserts `customers.opt_in_status = "opted_out"`, cancels `pending` `followups`, declines `open` `lost_demand` rows (`notify_consent != "declined"`), and calls `release_held_reservations_for_customer(..., session=session)`.
  - `LostDemandService.confirm_reservation()` checks `customers.opt_in_status == "opted_out"` and performs a conditional write (`$set: {last_order_check_at: now}` where `opt_in_status != "opted_out"`) inside the same transaction when the customer document exists. MongoDB write-conflict detection guarantees **STOP and order confirmation cannot both commit inconsistently**.

## Modules NOT Exposed as Public HTTP Routes

- **`app/owner.py` (`OwnerService`):** Implements `STOCK`, `APPROVE`, `REJECT`, `WAITING`, and weekly lost-sales reporting with constant-time owner phone comparison and single-use approvals. Intentionally **not** wired to `POST /api/owner/command`, which always returns `HTTP 503` (`owner_auth_unverified`).
- **`app/nlu.py` (`understand_message`):** Standalone Gemini JSON extractor used by unit tests and `scripts/eval_nlu_20.py`; not invoked by `/api/*` endpoints (Kipps handles live conversation understanding).
- **`FollowupScheduler.run_due()`:** Tested against mock/fake senders in `tests/test_followups_live.py`, but wired with `_disabled_outbound_sender` in `app/main.py` with no background worker.

## Related Documents

- [`docs/database.md`](./database.md) — collections, validators, and indexes
- [`docs/api_reference.md`](./api_reference.md) — complete HTTP API specification
- [`docs/security.md`](./security.md) — threat model, auth gaps, privacy controls
- [`docs/limitations.md`](./limitations.md) — disabled/unverified functionality

