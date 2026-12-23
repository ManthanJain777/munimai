# Testing Guide

## Latest Verified Result (Increment 3)

```text
pytest -v
82 passed, 0 failed, 0 skipped, 1 warning in 491.79s (0:08:11)
```

The single warning is a non-blocking `StarletteDeprecationWarning` from `fastapi.testclient` regarding `httpx` vs `httpx2`.

## Running Tests

### Full Suite (in-memory + live MongoDB Atlas)

```bash
pytest -v
```

> Requires `MONGODB_URI` in `.env` for `*_live.py` and `test_indexes.py` tests. Live Increment 3 tests use unique temporary `store_id`s and clean up strictly those IDs in teardown—they never touch `sharma-kirana-demo-001`.

### Fast In-Memory / Unit Subset (no Atlas writes)

```bash
pytest tests/test_api_phase2a.py tests/test_api_phase2b.py tests/test_app.py tests/test_dashboard_and_report.py tests/test_demo_metadata.py tests/test_lost_demand_increment1.py tests/test_nlu.py tests/test_search_validation_diag.py tests/test_security_and_reliability.py -v
```

### Individual Increment 3 / Phase 2b Suites

```bash
# Core Lost Demand safety (7 pure in-memory tests)
pytest tests/test_lost_demand_increment1.py -v

# Phase 2b API routes, auth, consent security, STOP & sanitization (8 pure in-memory tests)
pytest tests/test_api_phase2b.py -v

# Live Atlas concurrency, idempotency, STOP vs confirm, expiry & rollback (5 live tests)
pytest tests/test_lost_demand_phase2b_live.py -v
```

## Complete Test File Matrix (`15` files, `82` tests)

| File | Tests | Mode | Coverage |
| --- | --- | --- | --- |
| `tests/test_api_phase2a.py` | 11 | In-memory | Startup key requirement, sniffer gating, phone normalization, auth/422, Hinglish search/alternatives/stock tiers/isolation, open slots, quote confirm/foreign/duplicate/slot override/CRM sync, expiry/price change (`auto_requote=False`), concurrent last-unit & last-seat races, `POST /api/quotes/create-single`. |
| `tests/test_api_phase2b.py` | 8 | In-memory | `sanitize_error_text()` phones & standalone Kipps keys, safe invariant logging, auth/validation on 5 Phase 2b endpoints, `/api/owner/command` fail-closed `503`, explicit consent/idempotency conflict/`fresh_explicit_consent` `422`/consent scope, atomic `STOP` single session & confirm write guard, reservation ownership/opt-out protection, ordering regression & disabled outbound sender. |
| `tests/test_app.py` | 7 | In-memory | `/health`, sniffer raw storage & SHA-256/`event_id` dedupe, HMAC verification when enabled, `KippsClient` upsert/template/unresolved free-form/stage tag swap. |
| `tests/test_dashboard_and_report.py` | 3 | In-memory | `mask_phone()`, Basic Auth/metrics/masked phones on `/dashboard`, weekly lost-sales report & phraser guardrail. |
| `tests/test_demo_metadata.py` | 5 | In-memory | Demo metadata propagation on product/slot/non-demo, custom label preservation, slot override propagation in `confirm_quote()`. |
| `tests/test_followups_live.py` | 5 | Live Atlas | `STOP` cancels future pending follow-ups, concurrent atomic claim sends once, 24h free-form vs template vs missing template, retry limit, demo clock endpoints. |
| `tests/test_indexes.py` | 3 | Live Atlas | 10 collections + `store_id` + unique indexes, negative-counter validators, idempotent `seed_demo` run twice. |
| `tests/test_lost_demand_increment1.py` | 7 | In-memory | Unique partial idempotency index spec, `require_consent=True`, `DuplicateKeyError` race handling, demo metadata propagation, `STOP` releases held reservation & blocks FIFO (idempotent), sanitized `last_error`, `get_reservation_owner_id()` store scoping. |
| `tests/test_lost_demand_live.py` | 3 | Live Atlas | Partial restock (5 waiting / 3 arrive) & consent gate, 2-hour expiry & FIFO handover, no overselling under concurrent confirmations. |
| `tests/test_lost_demand_phase2b_live.py` | 5 | Live Atlas | Concurrent duplicate Lost Demand (5 threads), cross-customer `409` conflict + store isolation + `fresh_explicit_consent` `422`, `STOP` vs `confirm_reservation()` race (3 rounds), expiry handover & recovered revenue, atomic `STOP` & tx abort rollback. |
| `tests/test_nlu.py` | 8 | In-memory | Unit normalization, retry-once JSON recovery, extra price field rejection, deterministic `STOP`, single clarifying question, delimiter escaping, no price/discount schema fields, injection signal & `x-goog-api-key` header. |
| `tests/test_orders_live.py` | 6 | Live Atlas | Duplicate webhook & stage progression, 2-buyer last-unit race, full slot abort/requote, expired quote abort/requote, price change abort/requote, ambiguous `"Haan"` across multiple active quotes. |
| `tests/test_owner_live.py` | 5 | Live Atlas | Phone normalization, spoofed customer commands routed as chat, owner `STOCK`/`WAITING`, approval reuse/fake/reject, expired approval timeout notification. |
| `tests/test_search_validation_diag.py` | 1 | In-memory | Reproduces Kipps `max_results` inputs (`"5"`, `""`, `"5.0"`, `"undefined"`, `null`, missing) and asserts `TEMP_DIAG` is removed. |
| `tests/test_security_and_reliability.py` | 5 | In-memory / Live | Error sanitizer, sniffer rate limit/size/warning, dashboard rate limit, generic `500` without traceback, cross-store isolation & 5-buyer concurrency stress. |

## Optional Live Gemini NLU Eval (Uses Quota)

```bash
python scripts/eval_nlu_20.py
```

Runs 20 Hinglish test cases (typos, mixed units, ambiguity, `STOP`, injection attempts) directly against Gemini. **Avoid running repeatedly on free-tier quota** to prevent HTTP `429` throttling.

