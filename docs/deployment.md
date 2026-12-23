# Deployment Guide

> **Production readiness notice:** MunimAI is **not ready for unattended production traffic** until the open blockers in [`docs/limitations.md`](./limitations.md) and [`docs/security.md`](./security.md) are resolved (especially Kipps custom-header verification, trusted sender-phone injection, owner authentication, outbound WhatsApp sending, and webhook signature verification).

## Development / Testing Only: Cloudflare Quick Tunnel

A Cloudflare Quick Tunnel (`cloudflared tunnel --url http://127.0.0.1:8000`) provides a quick temporary HTTPS URL for local testing with Kipps.AI.

**Do NOT use Quick Tunnel for production:**
- Random ephemeral hostname changes every restart.
- No SLA, uptime guarantee, or custom domain control.
- Ties availability to a developer's laptop.

Local dev usage:

```bash
# Terminal 1 — FastAPI backend
uvicorn app.main:app --host 127.0.0.1 --port 8000

# Terminal 2 — Temporary HTTPS tunnel (dev/test only)
cloudflared tunnel --url http://127.0.0.1:8000
```

---

## Target Production Deployment Checklist

No `Dockerfile`, CI/CD workflow, or PaaS manifest currently exists in this repository. When hosting on a managed container platform, VM, or PaaS (with HTTPS termination in front of Uvicorn):

1. **Runtime & Start Command:**
   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
   ```
   (Use Python 3.12+ and install from `requirements.txt`.)
2. **Environment Variables (via secrets manager, never `.env` in git):**
   - `MONGODB_URI` (dedicated Atlas DB user with least privilege on `munimai`)
   - `MONGODB_DB_NAME=munimai`
   - `STORE_ID=<your-store-id>`
   - `MUNIMAI_API_KEY=<strong-random-secret>` (rotated regularly)
   - `KIPPS_API_BASE_URL=https://backend.kipps.ai`
   - `KIPPS_API_KEY=<rotated-kipps-key>`
   - `KIPPS_AUTH_SCHEME=Api-Key`
   - `DASHBOARD_USERNAME=<non-default-username>`
   - `DASHBOARD_PASSWORD=<strong-password>`
   - `SNIFFER_ENABLED=false`
   - `DEMO_CLOCK_ENABLED=false`
   - `WEBHOOK_VERIFY_SIGNATURE=false` *(keep sniffer off until Kipps documents signing)*
3. **Database Prep:**
   - Restrict MongoDB Atlas Network Access to host egress IPs (avoid `0.0.0.0/0` in production).
   - Run `python scripts/setup_indexes.py` once before serving traffic.
   - Do **not** run `scripts/seed_demo.py` against a live store ID.
4. **TLS & Reverse Proxy:**
   - Terminate HTTPS at a reverse proxy/load balancer.
   - Do not expose port `8000` publicly over plain HTTP.
   - Note that the current `SlidingWindowRateLimiter` uses `request.client.host` in-memory per process—for multi-replica or proxied deployments, move rate limiting to Redis and configure trusted proxy headers.
5. **Health Check Probe:**
   - Configure platform liveness/readiness check to `GET /health` (returns `status: "ok"` when MongoDB ping succeeds, `"degraded"` otherwise).
6. **Pre-Go-Live Credential Rotation:**
   - Rotate any `MONGODB_PASSWORD`, `GEMINI_API_KEY`, or `KIPPS_API_KEY` ever shared outside your secrets manager.

