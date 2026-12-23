# MunimAI Demo-Day Rehearsal Checklist

## 1. Security & Environment Prep (T-24h)
- [ ] **Rotate credentials** previously shared in chat (`MONGODB_PASSWORD`, `GEMINI_API_KEY`, `KIPPS_API_KEY`) before final judging/production.
- [ ] Confirm `.env` is ignored if initializing git (`git status` must never show `.env`).
- [ ] Set strong `DASHBOARD_USERNAME` and `DASHBOARD_PASSWORD` in `.env` (dashboard returns `503` if blank).
- [ ] Set `OWNER_PHONE_NUMBER` to the exact registered demo owner WhatsApp number.
- [ ] Set `STORE_ID=sharma-kirana-demo-001` (matches demo seed data).
- [ ] Keep `DEMO_CLOCK_ENABLED=true` **only** during the demo; revert to `false` afterward.
- [ ] Do **not** expose `/webhooks/sniffer` publicly without a tunnel/proxy secret until Kipps documents webhook signing.

## 2. Database & Seed Data (T-2h)
- [ ] Run `python scripts/setup_indexes.py` — verify all 10 collections + 43 custom indexes exist cleanly.
- [ ] Run `python scripts/seed_demo.py` **twice** — confirm counts match identically (`is_demo: true`, `demo_label: "DEMO_DATA"`).
- [ ] Spot-check cheaper second cooking oil and India Gate Basmati 5 kg are in `products` with realistic stock.
- [ ] Ensure at least one delivery slot is open and one is near capacity (`capacity - booked_count = 1`).

## 3. Kipps & WhatsApp Verification (T-1h)
- [ ] Confirm a WhatsApp number/agent is connected in Kipps (`GET /integrations/external/whatsapp/agents/` non-empty).
- [ ] Confirm approved templates exist for outside-24h messages (`pending_order_reminder`, `back_in_stock`, `post_order_feedback`).
- [ ] Note current Kipps reply status: **free-form replies remain unresolved** in Kipps OpenAPI docs — confirm live send path before presenting.
- [ ] Verify `GET /health` returns `status: "ok"`, `mongo_connected: true`.
- [ ] Open `GET /dashboard` with Basic Auth and confirm `DEMO DATA` badge + masked phone numbers (`+91******3210`).

## 4. Gemini Quota Guard (T-30m)
- [ ] Confirm `GEMINI_MODEL=gemini-3.5-flash-lite` (avoid bursts on free tier; `429` triggers safe fallback).
- [ ] Do **not** run `scripts/eval_nlu_20.py` right before the live demo.
- [ ] Keep 1–2 rehearsed Hinglish demo messages ready (e.g. `"5 kilo aata aur 2 litre tel bhej do"`).

## 5. Live Demo Script (5 min walkthrough)
1. **Customer order (Hinglish + typo/mixed units):** Show structured JSON extraction with zero LLM price/DB access.
2. **Quote & atomic confirmation:** Show `"Haan"` confirming the single active quote; replay duplicate webhook → 1 order only.
3. **Lost Demand Ledger (core differentiator):**
   - Ask for out-of-stock India Gate Basmati 5 kg → logged in `lost_demand`, consent prompt sent.
   - Show 5 consenting customers waiting; owner sends `STOCK RICE-5KG 3` → 3 reserved (2h hold), 2 stay waiting.
   - Advance demo clock (`POST /demo/clock/advance` +2h1m) → show 1 expired hold handed over FIFO to customer #4.
   - Customer #4 confirms → show **Recovered Revenue** jump on `/dashboard` (only after order creation!).
4. **Owner governance:**
   - Customer tries `STOCK RICE-5KG 100` / `APPROVE APR-... 50` → treated as normal chat (0 DB changes).
   - Owner asks `"kitni sale miss hui is hafte?"` → exact code-computed totals by reason + top restock item.
5. **Compliance:**
   - Show `STOP` cancelling pending follow-ups immediately.
   - Show outside-24h message switching to an approved template.
   - Reset demo clock (`POST /demo/clock/reset`) after demo.

## 6. Fallback Plan
- If Gemini returns `429`/`503` live, show the safe fallback response + explain retry-once protection.
- If Wi-Fi/WhatsApp lags, switch smoothly to `/dashboard` + local pytest output (`tests/test_orders_live.py`, `tests/test_lost_demand_live.py`, `tests/test_owner_live.py`, `tests/test_followups_live.py`).

