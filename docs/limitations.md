# Known Limitations & Gaps

Every item below reflects the **actual state of the repository** as verified in Increment 3.

## 1. Disabled / Unwired Features (By Design Until Verified)

| Feature | Current State | Why |
| --- | --- | --- |
| `POST /api/owner/command` | **Disabled (`HTTP 503`, `owner_auth_unverified`)** | Kipps does not yet provide verified, tamper-proof sender identity. Accepting `sender_phone` from the LLM/body is unsafe, and no `OWNER_API_KEY` substitute was added. |
| Automatic outbound WhatsApp follow-ups | **Disabled / unwired** | `FollowupScheduler` is instantiated with `_disabled_outbound_sender` (always raises `RuntimeError`). No background worker runs `run_due()`. |
| Background reservation expiry sweep | **No background worker** | `LostDemandService.expire_and_handover_reservations()` is implemented and tested, but nothing invokes it on a schedule inside `app/main.py`. |
| Restock HTTP endpoint | **Service layer only** | `LostDemandService.restock_and_allocate()` exists and is tested, but there is no active public HTTP route while owner auth is unverified. |
| Durable CRM sync retry queue | **Not implemented** | `POST /api/quotes/confirm` calls `KippsClient.update_contact_stage()` synchronously after commit. Failures return `crm_sync: "failed_non_blocking"` and are logged, but **not** persisted or retried. |

## 2. External Kipps.AI & Meta WhatsApp Limitations

*(These are external platform/documentation limitations, not FastAPI backend bugs.)*

- **Undocumented free-form outbound reply API:** [`docs/kipps_api.md`](./kipps_api.md) and OpenAPI `/api/schema/` document only `send-template` endpoints. `KippsClient.send_free_form_reply()` intentionally raises `FreeFormReplyUnresolvedError`.
- **Undocumented webhook signature format:** Outbound Kipps webhook signing header and algorithm are not documented. `WEBHOOK_VERIFY_SIGNATURE` remains `false` by default (open risk).
- **Unconfirmed custom header support in Kipps dashboard:** Manual verification is required to confirm Kipps sends `X-MunimAI-Api-Key` on API Function requests.
- **Unconfirmed trusted sender-phone variable:** Manual verification is required to confirm Kipps injects the actual WhatsApp sender number as a trusted system parameter rather than letting the LLM populate `customer_phone`.
- **Kipps API Function primitive-only constraint:** Kipps UI cannot build nested arrays/objects, which is why `POST /api/quotes/create-single` and flat Phase 2b schemas are required.
- **Meta WhatsApp display-name / payment status (e.g. error `131037`):** External Meta Business / WhatsApp Cloud configuration issues (such as display-name approval or payment/billing status) can block outbound WhatsApp delivery even when FastAPI returns `200 OK`.
- **Historical Kipps `max_results` HTTP `422`:** Previously observed `int_parsing` error on `POST /api/products/search` from Kipps; temporary `TEMP_DIAG` logging was removed in Increment 2 hardening. Confirm `max_results` is typed as `Integer` (or omitted) in Kipps.
- **Zero approved WhatsApp templates observed earlier:** `GET /integrations/external/whatsapp/templates/` returned `[]` during earlier inspection; outside-24h messages require approved templates.

## 3. Application & Data Limitations

- **Single-process in-memory rate limiting:** `SlidingWindowRateLimiter` does not share state across multiple workers or restarts.
- **Static demo seed slot dates:** `data/sharma_kirana_demo.json` uses fixed dates (`2026-12-23`, `2026-12-24`) rather than dates generated relative to today.
- **Raw slot ID in quote confirmation message:** `POST /api/quotes` customer-facing text currently displays `Slot: <slot_id>` rather than the human-readable slot `label`.
- **Minor lock-ordering / wording quirks (non-blocking, verified safe):**
  - In `release_held_reservations_for_customer()`, `products.reserved_qty` is decremented before `reservations.status` is flipped (safe inside transactions via `WriteConflict` handling, minor inversion vs `confirm_reservation()`).
  - When `STOP` releases a reservation just before `confirm_reservation()` checks `status != "held"`, `confirm_reservation()` returns `reservation_expired` instead of `customer_opted_out` (still prevents order creation safely).
- **Historical demo order metadata:** Existing test order `ORD-710AA4CEBB` in `sharma-kirana-demo-001` was placed before the demo-metadata propagation fix and intentionally left untouched (`is_demo: false`, `demo_label: null`).
- **Gemini free-tier quota:** `app/nlu.py` defaults to `gemini-3.5-flash-lite`; free-tier bursts can return HTTP `429`/`503` (handled cleanly via safe fallback).
- **No deployment manifests or license file:** The repo does not yet contain a `Dockerfile`, CI workflow, `CONTRIBUTING.md`, or `LICENSE`.
- **Minor stale checklist notes:** [`docs/demo_rehearsal_checklist.md`](./demo_rehearsal_checklist.md) still references legacy `OWNER_PHONE_NUMBER` (canonical var is `OWNER_PHONE`) and `43` custom indexes (current count is `44` after adding `uq_lost_demand_store_idempotency_key`).
- **Python version note:** Project targets Python 3.12+; local testing ran on Python 3.15.2 (all `app/*.py` files pass `ast.parse(..., feature_version=(3, 12))`).

