# MunimAI Demo-Day Rehearsal Checklist

> Updated to match the verified repository state (Phase 2b / Increment 3 + Kipps dashboard verification, 23 Dec 2026).

## 1. Security & Environment Prep (T-24h)
- [ ] **Rotate credentials** previously shared in chat (`MONGODB_PASSWORD`, `GEMINI_API_KEY`, `KIPPS_API_KEY`) before final judging or public rollout.
- [ ] Confirm `.env` is ignored (`git status` must never show `.env`).
- [ ] Set `MUNIMAI_API_KEY` (startup fails closed if blank).
- [ ] Set strong `DASHBOARD_USERNAME` and `DASHBOARD_PASSWORD` in `.env` (dashboard returns `503` if blank).
- [ ] Set `OWNER_PHONE` *(note: canonical var is `OWNER_PHONE`, not `OWNER_PHONE_NUMBER`)* — `POST /api/owner/command` intentionally **fails closed with `HTTP 503` (`owner_auth_unverified`)** until Kipps provides verified sender identity.
- [ ] Set `STORE_ID=sharma-kirana-demo-001` (matches demo seed data).
- [ ] Keep `SNIFFER_ENABLED=false` and `DEMO_CLOCK_ENABLED=false` outside controlled demos/discovery.
- [ ] Do **not** expose `/webhooks/sniffer` publicly without a tunnel/proxy secret until Kipps documents webhook signing.

## 2. Database & Seed Data (T-2h)
- [ ] Run `python scripts/setup_indexes.py` — verify all **10 core collections + 44 custom indexes** exist cleanly (including `uq_lost_demand_store_idempotency_key`), plus `raw_events`.
- [ ] Run `python scripts/seed_demo.py` **twice** — confirm counts match identically (`is_demo: true`, `demo_label: "DEMO_DATA"`). *(Note: seed script leaves non-demo documents untouched, such as historical test order `ORD-710AA4CEBB`.)*
- [ ] Spot-check cheaper second oil (`OIL-CHEAPER-1L`) and `India Gate Basmati 5 kg` (`RICE-INDIAGATE-5KG`) in `products`, and `Basmati Rice 5 kg` (`RICE-BASMATI-5KG`, `stock_qty: 0`).
- [ ] Note that seed slot dates in `data/sharma_kirana_demo.json` are currently static (`2026-12-23`, `2026-12-24`).

## 3. Kipps & WhatsApp Verification (T-1h)
- [ ] Confirm the `Munim` AI WhatsApp Agent lists its `7` configured functions (`assign_to_human_agent`, `tag_contact_pending_complaint`, `get_slots`, `confirm_order`, `create_quote`, `search_products`, `record_lost_demand`).
- [ ] Confirm current **`record_lost_demand` status**: registered (`is_active: true`) in Kipps Functions (`POST /api/lost-demand`), **explicitly disabled in `Munim`'s active instructions** (`"Currently inactive. Never call."`), `0` execution traces, and outbound restock alerts remain disabled.
- [ ] Check Meta WhatsApp delivery status: historical confirmation for `ORD-710AA4CEBB` (`23 Dec 2026, 5:27 PM`) failed with **Meta error `131037`** (*display name approval needed*), while earlier `18:55 IST` Amul butter messages showed `delivery_status: "read"`.
- [ ] Note current Kipps OpenAPI gaps: **free-form replies** and **webhook signature verification** remain undocumented in [`docs/kipps_api.md`](./kipps_api.md).
- [ ] Note current sender-identity gap: historical `create_quote` / `confirm_order` traces sent a placeholder phone (`ending 3210`), not the real WhatsApp sender (`ending 0239`).
- [ ] Verify `GET /health` returns `status: "ok"`, `mongo_connected: true`.
- [ ] Open `GET /dashboard` with Basic Auth and confirm masked phone numbers (`+91******3210`).

## 4. Gemini Quota Guard (T-30m)
- [ ] Confirm `GEMINI_MODEL=gemini-3.5-flash-lite` (avoid bursts on free tier; `429` triggers safe fallback).
- [ ] Do **not** run `scripts/eval_nlu_20.py` right before a live presentation.

## 5. Honest Walkthrough Script (matching current verified state)
1. **Recorded demo video:** Play [`MunimAI_Hackathon_Demo_2026/MunimAI_Hackathon_Demo_2026.mp4`](../MunimAI_Hackathon_Demo_2026/MunimAI_Hackathon_Demo_2026.mp4) (`3:37`, 1080p, captions, all 4 real redacted Kipps captures) — or [Watch on YouTube](https://youtu.be/JTVmA311xWM).
2. **Product search & honesty:** Show `search_products` returning `not_found` for `"Amul butter 500g"` (not in catalogue, not necessarily out of stock) with zero hallucinated price.
3. **Order workflow (historical):** Show `ORD-710AA4CEBB` (`2 × Aashirvaad Atta 5 kg @ Rs 260 = Rs 520`, `Today Evening`) as a **historical backend-verified transaction with unverified sender identity** (placeholder phone `ending 3210`).
4. **Lost Demand Ledger:** Walk through backend implementation (`POST /api/lost-demand`, consent separation, `409` idempotency conflict, atomic `STOP`, service-layer FIFO & 2-hour expiry). State plainly that `record_lost_demand` is **registered in Kipps Functions but disabled in `Munim`'s prompt** and automatic outbound alerts are disabled.
5. **Owner gate & reliability:** Show `POST /api/owner/command` failing closed (`HTTP 503`, `owner_auth_unverified`), `/dashboard` metrics, and the saved pytest report (`82 passed, 0 failed, 1 warning`).

## 6. Fallback Plan
- Never run the live pytest suite during a timed demo (it writes to MongoDB Atlas and takes ~8 minutes). Show the saved test summary (`docs/testing.md`) or the recorded MP4 instead.
- If WhatsApp delivery lags or hits Meta error `131037`, show the real captured `Message Details` evidence in `MunimAI_Hackathon_Demo_2026/assets/kipps_captures/scene6_error_131037_message.png`.
