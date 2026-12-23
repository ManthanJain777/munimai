# MunimAI Hackathon Demo Video — Final Report

**Status:** **COMPLETE — Final 1080p MP4 rendered and QC-verified.**
All 4 real Kipps.AI dashboard captures were taken read-only from the logged-in dashboard, cropped/redacted for privacy, verified visually, integrated into the final render, and inspected frame-by-frame directly from the encoded MP4.

---

## Deliverables in `e:\kipps\MunimAI_Hackathon_Demo_2026\`

| File | Size | Description |
| --- | --- | --- |
| `MunimAI_Hackathon_Demo_2026.mp4` | `9.07 MB` | **Final deliverable** — `1920×1080`, `30 fps`, H.264/AAC, `00:03:37.34`, `-16.0 LUFS`, burned-in English subtitles, zero background music, all 4 real Kipps captures included. |
| `narration_script.txt` | `6.0 KB` | Hinglish narration + English subtitles with exact measured timestamps for all 15 shots. |
| `subtitles.srt` | `2.0 KB` | `15` synchronized English subtitle blocks aligned to measured TTS durations. |
| `claims_ledger.csv` | `7.5 KB` | `21` factual claims mapped to verified evidence (code, saved pytest log, MongoDB read-only snapshots, Kipps API metadata, and real redacted screenshots). |
| `build_video.py` & `build/timeline.json` | `44.3 KB` / `13.3 KB` | Reproducible Python builder & editing timeline JSON. |
| `assets/kipps_captures/*.png` | `4` PNGs | Cropped & redacted real Kipps dashboard captures (zero secrets, emails, or unmasked phone numbers). |
| `assets/audio/*.mp3` | `15` MP3s | Cached `en-IN-PrabhatNeural` narration clips (`edge-tts`). |
| `assets/slides/*.png` | `30` PNGs | `15` rendered 1080p slides + `15` transparent subtitle overlays. |
| `report.md` | — | This final verification report. |

*(An earlier `MunimAI_Hackathon_Demo_2026_PREVIEW.mp4` remains in the folder from before the real Kipps captures were added; submit **`MunimAI_Hackathon_Demo_2026.mp4`**.)*

---

## Verified Media Specifications (`MunimAI_Hackathon_Demo_2026.mp4`)

- **Duration:** `00:03:37.34` (timeline `217.09s`, inside `3:00–3:45` target)
- **Video:** `H.264 (High)`, `yuv420p (progressive)`, `1920×1080`, `SAR 1:1 DAR 16:9`, `30 fps` (`30 tbr`), `168 kb/s`
- **Audio:** `AAC (LC)`, `48000 Hz`, stereo, `172 kb/s`
- **Integrated Loudness (EBU R128):** **`-16.0 LUFS`** (`LRA: 3.6 LU`, threshold `-26.2 LUFS`) — exact match to `-16 LUFS` target
- **Background Music:** **None** (zero licensing risk)
- **Narration Voice:** `en-IN-PrabhatNeural` (`edge-tts`, rate `+8%`), disclosed on footer of every content slide and closing title card (`"Narration generated with text-to-speech."`)

---

## Tools Used (Isolated Temp Environment Only)

- **Environment:** `C:\Users\manth\.gemini\antigravity\brain\002a8527-cf38-4629-b1f6-27cdd308c161\scratch\media_venv` (`uv venv`, CPython `3.14.9`)
- **Packages:** `imageio-ffmpeg 0.8.2` (`ffmpeg-win-x86_64-v9.0.2.exe`), `edge-tts 7.4.2`, `pillow 13.0.0`
- **Dashboard Capture:** Chrome DevTools MCP (read-only) against logged-in Kipps.AI session
- **Untouched:** `E:\kipps\.venv`, `requirements.txt`, application source code, MongoDB records, Kipps agents/functions/settings, and Git history. Pytest was **not** re-run (saved `task-685.log` used).

---

## What Was Shown & Every Scene Adjusted to Match Real Evidence

| Scene | Timestamp | Real Evidence & Honesty Adjustments |
| --- | --- | --- |
| **1. Problem** | `00:00 – 00:19` | Illustrative graphics clearly badged **`ILLUSTRATION`** (no real store photos or fake stats). |
| **2. Introducing MunimAI** | `00:19 – 00:49` | Architecture split + **real Kipps `Munim -> Functions` capture** showing exact 7 configured functions: `assign_to_human_agent`, `tag_contact_pending_complaint`, `get_slots`, `confirm_order`, `create_quote`, `search_products`, and `record_lost_demand`. |
| **3. Product Discovery** | `00:49 – 01:20` | Verbatim `app/catalog.py` snippet + **real `search_products` trace** (`23 Dec 2026, 18:55 IST`, `query: "Amul butter 500g"`, `status: "not_found"`). Explicitly states `not_found` means **not in catalogue, not necessarily out of stock**. Message shows delivered & read. |
| **4. Order Workflow** | `01:20 – 01:57` | Historical MongoDB record `ORD-710AA4CEBB` (`QT-6810F10E23`, `2 × Aashirvaad Atta 5 kg @ Rs 260 = Rs 520`, `Today Evening`) badged **`PREVIOUSLY COMPLETED DEMO · 23 DEC 2026`** + **real composite trace** (`get_slots`, `create_quote`, `confirm_order` at `17:27 IST`). **Directly shows and states that both traces sent a placeholder phone (`ending 3210`), NOT the real WhatsApp sender (`ending 0239`), so sender identity is unverified.** |
| **5. Lost Demand Ledger** | `01:57 – 02:38` | Verbatim `app/api_routes.py` & `app/indexes.py` + data model + atomic `STOP` transaction, badged **`REGISTERED IN KIPPS · DISABLED IN PROMPT`**. Accurately reflects the real discrepancy: `record_lost_demand` (id `3435`, created `2026-12-23T13:14:18Z` / `18:44 IST`) has `is_active: true` in Kipps Functions, while `Munim`'s active AI version (`13:24:30Z` / `18:54 IST`) explicitly forbids calling it (`"Currently inactive. Never call."`), with `0` execution traces, demo DB `lost_demand` count `0`, and outbound restock alerts disabled. |
| **6. Technology & Reliability** | `02:38 – 03:28` | System architecture **`DIAGRAM`**, saved pytest report (`23 Dec 2026`: **`82 passed, 0 failed, 1 warning in 491.79s`**, `24` in `*_live.py`, `28` Atlas-backed / `54` unit), and **real unclipped `Message Details` capture** showing `ORD-710AA4CEBB` sent `12/23/2026, 5:27:46 PM` failing with Meta **Error Code `131037`** (*"WhatsApp provided number needs display name approval before message can be sent."*). Notes `/api/owner/command` fails closed (`HTTP 503`). |
| **7. Closing** | `03:28 – 03:37` | Clean title card with TTS disclosure; no new factual claims. |

---

## Privacy & QC Verification Summary

- **Visual frame-by-frame QC:** Extracted **all `15` mid-speech frames** directly from the final encoded `MunimAI_Hackathon_Demo_2026.mp4` and visually inspected every single frame via `read_file`.
  - **API keys / header values / tokens / passwords / emails:** **`0` visible**.
  - **Customer header phone (`ending 0239`):** cropped out on both `scene3` and `scene4`.
  - **Placeholder `customer_phone` in `PARAMS SENT`:** cleanly masked (`MASKED (end 3210)`) on both `create_quote` and `confirm_order`. (Backend-masked `customer_ref: "+91******3210"` and opaque hashed `customer_id: "cust-9532d33c1ba1ab18"` remain visible in `RESPONSE`.)
  - **Test WhatsApp business number (`ending 4078`):** redacted (`REDACTED (ending 4078)`) in `scene6`.
  - **Text deliverables privacy scan (`narration_script.txt`, `subtitles.srt`, `claims_ledger.csv`):** `phones=0`, `gemini_keys=0`, `kipps_keys=0`.
- **Minor non-blocking visual note:** On `s02_kipps_dashboard.png`, the 2-line subtitle box sits slightly close to the footer line (fully legible, zero overlap). On `s04_order_honesty.png`, the bottom preview line of the chat bubble in Panels 2 & 3 is slightly cropped at the panel edge (trace fields and `ORD-710AA4CEBB` are fully legible).

---

## Known Open Blockers / Limitations (Not Hidden)

- **Meta WhatsApp display-name approval (`Error Code: 131037`):** Pending on the connected WhatsApp number; prevented delivery of the `ORD-710AA4CEBB` confirmation message (while earlier `18:55 IST` Amul butter messages showed `read`).
- **Sender identity verification:** Both historical `create_quote` and `confirm_order` traces sent a placeholder phone (`ending 3210`), not the real WhatsApp sender (`ending 0239`).
- **`record_lost_demand` runtime enablement:** Registered active in Kipps Functions (`18:44 IST`) but explicitly forbidden by `Munim`'s active instructions (`18:54 IST`); zero execution traces and not runtime-tested via Kipps.
- **Owner command API (`POST /api/owner/command`):** Intentionally disabled / fail-closed (`HTTP 503`, `owner_auth_unverified`).
- **Automatic outbound WhatsApp follow-ups:** Disabled (`_disabled_outbound_sender`).
