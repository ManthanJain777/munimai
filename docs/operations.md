# Operations & Runbook

## Day-to-Day Checks

### 1. Health Check
```bash
curl http://127.0.0.1:8000/health
```
- `status: "ok"` and `mongo_connected: true` confirm API + MongoDB Atlas connectivity.
- `sniffer_enabled` should be `false` outside active webhook discovery.
- `webhook_verify_signature: false` and `free_form_reply_status: "unresolved"` reflect current Kipps documentation gaps.

### 2. Index Preflight & Verification
Before applying index changes on a database with existing data, check for duplicate non-empty `idempotency_key`s in `lost_demand`:
- Ensure 0 duplicate `(store_id, idempotency_key)` groups exist before applying `uq_lost_demand_store_idempotency_key`.
- Run `python scripts/setup_indexes.py` (non-destructive and idempotent) to ensure all 10 collections and 44 custom indexes match `app/indexes.py`.

### 3. Demo Data Management
- Reset and reload fictional Sharma Kirana Store demo records:
  ```bash
  python scripts/seed_demo.py
  ```
- Deletes and reloads **only** `is_demo: true` documents for the target `store_id`. Non-demo orders (such as historical test order `ORD-710AA4CEBB`) are untouched.

### 4. Owner Dashboard
- URL: `http://127.0.0.1:8000/dashboard` (JSON: `/dashboard/api/data`)
- Auth: HTTP Basic (`DASHBOARD_USERNAME` / `DASHBOARD_PASSWORD`; returns `503` if password is blank).
- All displayed phone numbers are masked (`+91******3210`).
- Rate-limited to `20` requests / `60s` per client IP.

### 5. Disabled / Manual Operations
- **Owner WhatsApp commands (`POST /api/owner/command`):** Always returns `HTTP 503` (`owner_auth_unverified`). Do **not** bypass this gate without verified trusted sender identity from Kipps.
- **Restock allocation (`LostDemandService.restock_and_allocate`):** Currently callable only at the Python service layer (no active owner HTTP route).
- **Reservation expiry handover (`LostDemandService.expire_and_handover_reservations`):** Currently callable at the Python service layer; no background cron/worker is wired inside `app/main.py`.
- **Outbound follow-up delivery:** Disabled (`_disabled_outbound_sender` in `app/main.py`). No background worker runs `FollowupScheduler.run_due()`.
- **CRM stage sync failures:** Logged with masked phone and scrubbed error text (`crm_sync_failed`). No durable retry queue exists; failed syncs return `data.crm_sync: "failed_non_blocking"` while keeping the confirmed order intact.

### 6. Demo Clock (Demo Environments Only)
Only active when `DEMO_CLOCK_ENABLED=true` (returns `403` otherwise):
- `GET /demo/clock`
- `POST /demo/clock/advance` (`{"hours": 2, "minutes": 1, "seconds": 0}`)
- `POST /demo/clock/reset`
Reset back to UTC and disable `DEMO_CLOCK_ENABLED=false` after demos.

## Troubleshooting

| Symptom | Likely Cause | Action |
| --- | --- | --- |
| Server exits with `MUNIMAI_API_KEY is missing` | Missing/blank env var | Set `MUNIMAI_API_KEY` in `.env` or environment. |
| `HTTP 401` on `/api/*` | Wrong or missing `X-MunimAI-Api-Key` header | Check exact header name and key value; verify Kipps sends custom headers. |
| `HTTP 422` on `/api/products/search` (`max_results`) | Kipps sent non-numeric string (e.g. `""`, `"undefined"`) or `null` | Configure `max_results` as `Integer` in Kipps or omit it (defaults to `5`). |
| `HTTP 422` on `/api/lost-demand/consent` | Caller included `fresh_explicit_consent` or extra field | Remove disallowed fields (`extra="forbid"`). |
| `HTTP 409` on `/api/lost-demand` | Different customer reused an existing `idempotency_key` | Generate a unique `idempotency_key` per customer request. |
| `HTTP 503` on `/api/owner/command` | Expected fail-closed behavior | Owner auth is unverified and intentionally disabled. |
| `HTTP 503` on `/dashboard` | `DASHBOARD_PASSWORD` unset | Set `DASHBOARD_PASSWORD` and restart. |
| `HTTP 404` on `/webhooks/sniffer` | Expected when `SNIFFER_ENABLED=false` | Keep `false` unless actively capturing webhook payloads. |
| `mongo_connected: false` on `/health` | Atlas network access / URI / credentials | Check `MONGODB_URI`, DB user permissions, and Atlas IP allowlist. |
| Meta error `131037` / WhatsApp delivery failure | External Meta WhatsApp display-name / approval issue | Resolve in Meta WhatsApp Manager / Kipps dashboard (not a FastAPI bug). |
| Gemini `429` / `503` in `app/nlu.py` | Free-tier quota/availability | Safe fallback activates automatically; avoid running `eval_nlu_20.py` repeatedly. |

## Rollback Notes

- Code changes are tracked in Git (`main` branch).
- `scripts/setup_indexes.py` is additive/idempotent.
- For database recovery, rely on MongoDB Atlas automated backups / snapshots (configured in Atlas, outside this repo).

