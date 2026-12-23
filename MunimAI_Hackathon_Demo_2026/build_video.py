"""Reproducible 1080p 30fps demo video builder for MunimAI (Kipps.AI Hackathon S2).

Strict truth rules:
  - Uses ONLY verified repo files, saved pytest log (task-685.log), and read-only
    MongoDB metadata provided via pre-verified JSON snapshot (zero secrets/phones).
  - Never invents or simulates Kipps dashboard screenshots or execution traces.
  - When real Kipps captures are absent from assets/kipps_captures/, renders
    explicit "AWAITING REAL KIPPS CAPTURE" slate cards and outputs
    MunimAI_Hackathon_Demo_2026_PREVIEW.mp4.
  - Once all 4 real captures are dropped in assets/kipps_captures/, outputs
    MunimAI_Hackathon_Demo_2026.mp4 automatically.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import edge_tts
import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"e:\kipps")
OUT_DIR = ROOT / "MunimAI_Hackathon_Demo_2026"
SLIDES_DIR = OUT_DIR / "assets" / "slides"
AUDIO_DIR = OUT_DIR / "assets" / "audio"
KIPPS_DIR = OUT_DIR / "assets" / "kipps_captures"
BUILD_DIR = OUT_DIR / "build"

TEST_LOG = Path(
    r"C:\Users\manth\.gemini\antigravity\brain\002a8527-cf38-4629-b1f6-27cdd308c161\.system_generated\tasks\task-685.log"
)

W, H = 1920, 1080
FPS = 30
VOICE = "en-IN-PrabhatNeural"
VOICE_RATE = "+12%"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

# Palette — clean dark startup product demo
BG = (11, 16, 29)
CARD = (20, 29, 48)
CARD_ALT = (26, 38, 62)
BORDER = (48, 66, 98)
TEXT = (238, 243, 250)
MUTED = (148, 163, 184)
ACCENT = (56, 189, 248)     # sky blue
GREEN = (52, 211, 153)      # emerald
AMBER = (251, 191, 36)      # amber
RED = (248, 113, 113)       # coral red
PURPLE = (167, 139, 250)    # violet

FONT_REG = r"C:\Windows\Fonts\segoeui.ttf"
FONT_SEMI = r"C:\Windows\Fonts\seguisb.ttf"
FONT_BOLD = r"C:\Windows\Fonts\segoeuib.ttf"
FONT_MONO = r"C:\Windows\Fonts\consola.ttf"
FONT_MONOB = r"C:\Windows\Fonts\consolab.ttf"


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


# Every shot: id, scene_num, scene_title, tts_text, subtitle_text, pause_after_s, visual_type, kipps_file
SHOTS: list[dict[str, Any]] = [
    {
        "id": "s01_intro_problem",
        "scene": 1,
        "scene_title": "The Problem",
        "tts": (
            "Har roz kirana stores WhatsApp par kai enquiries handle karte hain. "
            "Kabhi atta, kabhi tel, aur aksar item stock mein nahi hota."
        ),
        "sub": "Every day, kirana stores handle many WhatsApp enquiries — and items are often out of stock.",
        "pause": 0.4,
        "visual": "s01_problem_a",
    },
    {
        "id": "s01_problem_lost",
        "scene": 1,
        "scene_title": "The Problem",
        "tts": (
            "Busy counter par yeh missed requests chat history mein kho jaate hain, "
            "aur restock ke baad sale recover nahi hoti."
        ),
        "sub": "Missed requests get buried in chat history — lost demand is rarely tracked or recovered.",
        "pause": 0.6,
        "visual": "s01_problem_b",
    },
    {
        "id": "s02_intro_munimai",
        "scene": 2,
        "scene_title": "Introducing MunimAI",
        "tts": (
            "Isi problem ke liye humne banaya hai MunimAI: ek FastAPI aur MongoDB Atlas backend, "
            "Kipps.AI WhatsApp agent ke peeche."
        ),
        "sub": "MunimAI is a FastAPI and MongoDB Atlas backend powering sales logic behind Kipps.AI.",
        "pause": 0.4,
        "visual": "s02_intro_card",
    },
    {
        "id": "s02_kipps_dashboard",
        "scene": 2,
        "scene_title": "Introducing MunimAI",
        "tts": (
            "Kipps chat handle karta hai, jabki prices, stock, quotes aur orders backend code decide karta hai. "
            "LLM ko direct database access nahi milta."
        ),
        "sub": "Kipps handles chat; backend code decides prices, stock, quotes, and orders. Zero LLM DB access.",
        "pause": 0.6,
        "visual": "kipps_placeholder",
        "kipps_slot": "scene2_kipps_agent_and_functions",
        "kipps_label": "Kipps Dashboard: Munim Agent & Functions Tab",
        "kipps_needed": (
            "Real screenshot or clip of the logged-in Kipps dashboard showing the Munim agent\n"
            "and its Functions list with the exact configured function names visible.\n"
            "Blur or crop any API keys, tokens, emails, or unrelated tabs."
        ),
    },
    {
        "id": "s03_product_discovery",
        "scene": 3,
        "scene_title": "Product Discovery",
        "tts": (
            "Customer Hindi, Hinglish, ya English mein pooch sakta hai — jaise atta, chawal, ya tel. "
            "Search cheaper alternatives deta hai aur exact stock count hide rakhta hai."
        ),
        "sub": "Search supports Hindi/Hinglish/English spellings, cheaper alternatives, and masked stock tiers.",
        "pause": 0.4,
        "visual": "s03_search_code",
    },
    {
        "id": "s03_amul_trace",
        "scene": 3,
        "scene_title": "Product Discovery",
        "tts": (
            "23 December, 13:25 UTC par Amul butter messages ka status read tha, error none. "
            "Detailed execution trace capture abhi pending hai."
        ),
        "sub": "Amul butter messages (23 Dec 2026, 13:25 UTC) show status='read'. Trace capture pending.",
        "pause": 0.6,
        "visual": "kipps_placeholder",
        "kipps_slot": "scene3_amul_butter_search_trace",
        "kipps_label": "Kipps Execution Trace: Amul Butter Product Search",
        "kipps_needed": (
            "Real screenshot or clip of the Amul butter product search execution trace in Kipps,\n"
            "showing the real date, input arguments, and JSON output returned by MunimAI.\n"
            "Hide any phone numbers, API keys, or headers."
        ),
    },
    {
        "id": "s04_order_record",
        "scene": 4,
        "scene_title": "Order Workflow",
        "tts": (
            "Confirmation ek MongoDB transaction mein price, stock aur slot recheck karta hai, idempotency ke saath. "
            "Historical record ORD-710AA4CEBB, 23 December 2026."
        ),
        "sub": "One MongoDB transaction rechecks price, stock, slot & idempotency. Record: ORD-710AA4CEBB (23 Dec 2026).",
        "pause": 0.4,
        "visual": "s04_order_snapshot",
    },
    {
        "id": "s04_order_honesty",
        "scene": 4,
        "scene_title": "Order Workflow",
        "tts": (
            "2 bags Aashirvaad Atta 5 kg, 260 each, total 520 rupees, Today Evening slot. "
            "Dhyan rahe: stored phone ek placeholder hai, sender identity unverified hai."
        ),
        "sub": "2x Aashirvaad Atta 5 kg @ Rs 260 = Rs 520, Today Evening. Placeholder phone — sender unverified.",
        "pause": 0.6,
        "visual": "kipps_placeholder",
        "kipps_slot": "scene4_slots_quote_confirm_traces",
        "kipps_label": "Kipps Execution Traces: Slots, Quote & Confirmation",
        "kipps_needed": (
            "Real screenshots or clip showing Kipps execution traces for slots, quote creation,\n"
            "and order confirmation (ORD-710AA4CEBB) with real date, inputs, and outputs.\n"
            "Blur or crop any phone numbers, API keys, or headers."
        ),
    },
    {
        "id": "s05_lost_demand_intro",
        "scene": 5,
        "scene_title": "Lost Demand Ledger",
        "tts": (
            "Core differentiator hai Lost Demand Ledger. "
            "Backend implement aur test ho chuka hai, lekin Kipps function abhi publish nahi hua."
        ),
        "sub": "Lost Demand Ledger: backend implemented and tested. Kipps function not yet published.",
        "pause": 0.4,
        "visual": "s05_ld_endpoints",
    },
    {
        "id": "s05_lost_demand_safety",
        "scene": 5,
        "scene_title": "Lost Demand Ledger",
        "tts": (
            "POST /api/lost-demand explicit consent maangta hai, marketing opt-in alag rakhta hai, "
            "price DB se leta hai, aur cross-customer key reuse par 409 conflict deta hai."
        ),
        "sub": "Requires consented=true; separate marketing opt-in; DB-only price; HTTP 409 on cross-customer key reuse.",
        "pause": 0.4,
        "visual": "s05_ld_code",
    },
    {
        "id": "s05_stop_and_fifo",
        "scene": 5,
        "scene_title": "Lost Demand Ledger",
        "tts": (
            "Atomic STOP transaction holds release aur follow-ups cancel karta hai. "
            "FIFO aur 2-hour expiry service layer par tested hain; outbound alerts abhi disabled hain."
        ),
        "sub": "Atomic STOP releases holds. FIFO & 2h expiry tested at service layer; outbound alerts disabled.",
        "pause": 0.6,
        "visual": "s05_ld_model",
    },
    {
        "id": "s06_architecture",
        "scene": 6,
        "scene_title": "Technology & Reliability",
        "tts": (
            "Architecture clean hai: Customer, WhatsApp, Kipps.AI, FastAPI backend, aur MongoDB Atlas. "
            "Gemini NLU module alag se schema-validated JSON nikaalta hai."
        ),
        "sub": "Architecture: Customer -> WhatsApp -> Kipps.AI (& Gemini NLU) -> FastAPI -> MongoDB Atlas.",
        "pause": 0.4,
        "visual": "s06_arch_diagram",
    },
    {
        "id": "s06_tests",
        "scene": 6,
        "scene_title": "Technology & Reliability",
        "tts": (
            "Saved pytest report, 23 December 2026: 82 passed, 0 failed, 1 warning. "
            "24 tests live underscore files mein, kul 28 MongoDB Atlas-backed."
        ),
        "sub": "Saved pytest report (23 Dec 2026): 82 passed, 0 failed, 1 warning (24 in *_live.py; 28 Atlas-backed).",
        "pause": 0.4,
        "visual": "s06_test_report",
    },
    {
        "id": "s06_delivery_status",
        "scene": 6,
        "scene_title": "Technology & Reliability",
        "tts": (
            "Honest status: earlier Amul messages read hue, par baad ke Atta replies par Meta error 131037 aaya — "
            "display name approval pending. Owner API 503 par disabled hai."
        ),
        "sub": "Later Atta replies hit Meta error 131037 (display name approval). Owner API fails closed (503).",
        "pause": 0.6,
        "visual": "kipps_placeholder",
        "kipps_slot": "scene6_error_131037_message",
        "kipps_label": "Kipps Failed Message Detail: Meta Error 131037",
        "kipps_needed": (
            "Real screenshot showing the failed outbound message detail with Meta error code 131037\n"
            "('WhatsApp provided number needs display name approval before message can be sent.').\n"
            "Blur or crop phone numbers and unrelated messages."
        ),
    },
    {
        "id": "s07_closing",
        "scene": 7,
        "scene_title": "MunimAI",
        "tts": (
            "Yeh tha MunimAI: kirana stores ke liye reliable WhatsApp order backend aur Lost Demand Ledger. "
            "Dhanyavaad."
        ),
        "sub": "MunimAI — reliable WhatsApp order backend & Lost Demand Ledger for kirana stores. Thank you.",
        "pause": 0.8,
        "visual": "s07_closing",
    },
]


# --- Drawing helpers ---

def draw_rounded_box(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int, int, int],
    *,
    radius: int = 18,
    fill: tuple[int, int, int] = CARD,
    outline: tuple[int, int, int] | None = BORDER,
    width: int = 2,
) -> None:
    draw.rounded_rectangle(xy, radius=radius, fill=fill, outline=outline, width=width)


def draw_badge(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    *,
    bg: tuple[int, int, int],
    fg: tuple[int, int, int] = BG,
) -> int:
    f = font(FONT_BOLD, 19)
    bb = draw.textbbox((0, 0), text, font=f)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    pad_x, pad_y = 22, 10
    draw.rounded_rectangle(
        (x, y, x + tw + 2 * pad_x, y + th + 2 * pad_y),
        radius=999,
        fill=bg,
    )
    draw.text((x + pad_x, y + pad_y - bb[1]), text, font=f, fill=fg)
    return x + tw + 2 * pad_x


def base_canvas(scene_num: int, scene_title: str, badge_text: str, badge_color: tuple[int, int, int]) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    # Subtle top gradient band
    draw.rectangle((0, 0, W, 6), fill=ACCENT)
    # Header bar
    draw.text((70, 42), f"MunimAI  ·  0{scene_num}  {scene_title}", font=font(FONT_SEMI, 28), fill=MUTED)
    # Right-aligned badge
    bf = font(FONT_BOLD, 19)
    bb = draw.textbbox((0, 0), badge_text, font=bf)
    bw = bb[2] - bb[0] + 44
    draw_badge(draw, W - 70 - bw, 38, badge_text, bg=badge_color, fg=BG)
    # Footer subtle rule above subtitle safe zone (subtitles occupy y=940..1045)
    draw.line((70, 916, W - 70, 916), fill=(32, 45, 70), width=1)
    draw.text((70, 926), "Kipps.AI Developer Hackathon Season 2  ·  Narration generated with text-to-speech.", font=font(FONT_REG, 18), fill=(100, 116, 139))
    return img, draw


def wrap_lines(draw: ImageDraw.ImageDraw, text: str, f: ImageFont.FreeTypeFont, max_w: int) -> list[str]:
    out: list[str] = []
    for para in text.split("\n"):
        words = para.split(" ")
        cur = ""
        for w in words:
            cand = f"{cur} {w}".strip()
            if draw.textbbox((0, 0), cand, font=f)[2] <= max_w:
                cur = cand
            else:
                if cur:
                    out.append(cur)
                cur = w
        if cur:
            out.append(cur)
    return out


# --- Slide renderers ---

def render_s01_problem_a(path: Path) -> None:
    img, draw = base_canvas(1, "The Problem", "ILLUSTRATION", AMBER)
    draw.text((70, 140), "A Busy Kirana Store on WhatsApp", font=font(FONT_BOLD, 56), fill=TEXT)
    draw.text((70, 215), "Illustrative graphic — no real customer chats or store photos shown.", font=font(FONT_REG, 24), fill=MUTED)

    # 3 illustrative chat bubbles
    bubbles = [
        (110, 320, 760, 440, '"Bhaiya, 5 kilo aata bhej dena"', ACCENT),
        (110, 480, 760, 600, '"Fortune oil 1 L hai kya?"', GREEN),
        (110, 640, 760, 760, '"Basmati rice 5 kg milega?"', AMBER),
    ]
    for x1, y1, x2, y2, msg, col in bubbles:
        draw_rounded_box(draw, (x1, y1, x2, y2), radius=24, fill=CARD, outline=col, width=3)
        draw.text((x1 + 36, y1 + 38), msg, font=font(FONT_SEMI, 32), fill=TEXT)

    # Right summary card
    draw_rounded_box(draw, (900, 320, 1810, 760), radius=24, fill=CARD_ALT, outline=BORDER, width=2)
    draw.text((960, 380), "Common Daily Friction", font=font(FONT_BOLD, 38), fill=AMBER)
    pts = [
        "•  Mixed Hindi, Hinglish & English messages",
        "•  Informal units (kilo, litre, pkt) and typos",
        "•  Frequent out-of-stock or busy-slot enquiries",
        "•  Manual replies miss follow-ups and prices",
    ]
    yy = 465
    for p in pts:
        draw.text((960, yy), p, font=font(FONT_REG, 30), fill=TEXT)
        yy += 64
    img.save(path)


def render_s01_problem_b(path: Path) -> None:
    img, draw = base_canvas(1, "The Problem", "ILLUSTRATION", AMBER)
    draw.text((70, 140), "Missed Enquiries Disappear in Chat History", font=font(FONT_BOLD, 54), fill=TEXT)
    draw.text((70, 215), "Illustrative flow — general kirana domain problem.", font=font(FONT_REG, 24), fill=MUTED)

    steps = [
        (90, "1. Out of Stock", "Customer asks for\nan unavailable item", RED),
        (555, "2. No Record", "Busy counter forgets\nto note the request", AMBER),
        (1020, "3. Restock Arrives", "Shopkeeper has no\nlist of waiting buyers", MUTED),
        (1485, "4. Lost Sale", "Demand is never\nrecovered systematically", RED),
    ]
    for i, (x, title, body, col) in enumerate(steps):
        draw_rounded_box(draw, (x, 360, x + 350, 680), radius=22, fill=CARD, outline=col, width=3)
        draw.text((x + 28, 405), title, font=font(FONT_BOLD, 32), fill=col)
        draw.text((x + 28, 475), body, font=font(FONT_REG, 28), fill=TEXT)
        if i < 3:
            ax = x + 365
            draw.polygon([(ax, 505), (ax + 65, 505), (ax + 65, 490), (ax + 85, 520), (ax + 65, 550), (ax + 65, 535), (ax, 535)], fill=ACCENT)

    draw_rounded_box(draw, (310, 745, 1610, 855), radius=18, fill=CARD_ALT, outline=ACCENT, width=2)
    draw.text((370, 778), "Goal: Capture orders safely — and turn missed requests into a structured ledger.", font=font(FONT_SEMI, 30), fill=TEXT)
    img.save(path)


def render_s02_intro_card(path: Path) -> None:
    img, draw = base_canvas(2, "Introducing MunimAI", "VERIFIED ARCHITECTURE", GREEN)
    draw.text((70, 140), "MunimAI: Deterministic Backend for Kirana Sales", font=font(FONT_BOLD, 52), fill=TEXT)
    draw.text((70, 212), "Built with Python, FastAPI, MongoDB Atlas, and Kipps.AI.", font=font(FONT_REG, 26), fill=MUTED)

    cols = [
        (70, "Kipps.AI Handles", ACCENT, [
            "•  Customer WhatsApp chat",
            "•  Natural Hindi/Hinglish flow",
            "•  Calls FastAPI API Functions",
            "•  Presents backend replies",
        ]),
        (680, "MunimAI Backend Decides", GREEN, [
            "•  Catalogue & cheaper options",
            "•  Exact integer-paise pricing",
            "•  Expiring customer quotes",
            "•  Atomic orders & slot capacity",
        ]),
        (1290, "Hard Safety Boundaries", PURPLE, [
            "•  Zero LLM database access",
            "•  X-MunimAI-Api-Key auth",
            "•  Every record carries store_id",
            "•  Secrets only in environment",
        ]),
    ]
    for x, heading, col, items in cols:
        draw_rounded_box(draw, (x, 310, x + 560, 760), radius=22, fill=CARD, outline=col, width=3)
        draw.text((x + 36, 355), heading, font=font(FONT_BOLD, 32), fill=col)
        yy = 435
        for it in items:
            draw.text((x + 36, yy), it, font=font(FONT_REG, 28), fill=TEXT)
            yy += 72
    draw.text((70, 815), "Source: app/main.py · app/api_routes.py · docs/architecture.md", font=font(FONT_MONO, 22), fill=MUTED)
    img.save(path)


def render_kipps_placeholder(path: Path, title: str, slot_name: str, desc: str) -> None:
    img, draw = base_canvas(0, title, "AWAITING REAL KIPPS CAPTURE", AMBER)
    # Overwrite header cleanly without "00"
    draw.rectangle((0, 6, W, 100), fill=BG)
    draw.text((70, 42), f"MunimAI  ·  {title}", font=font(FONT_SEMI, 28), fill=MUTED)
    bf = font(FONT_BOLD, 19)
    bw = draw.textbbox((0, 0), "AWAITING REAL KIPPS CAPTURE", font=bf)[2] + 44
    draw_badge(draw, W - 70 - bw, 38, "AWAITING REAL KIPPS CAPTURE", bg=AMBER, fg=BG)

    draw_rounded_box(draw, (140, 190, 1780, 820), radius=28, fill=CARD, outline=AMBER, width=4)
    draw.text((210, 260), "Real Screen Capture Required — Never Simulated", font=font(FONT_BOLD, 44), fill=AMBER)
    draw.text((210, 338), title, font=font(FONT_SEMI, 34), fill=TEXT)
    yy = 425
    for line in desc.split("\n"):
        draw.text((210, yy), line, font=font(FONT_REG, 29), fill=MUTED)
        yy += 48

    draw_rounded_box(draw, (210, 620, 1710, 745), radius=16, fill=BG, outline=BORDER, width=2)
    draw.text((245, 646), "DROP REAL FILE HERE (.png / .jpg / .mp4) AND RE-RUN build_video.py:", font=font(FONT_SEMI, 20), fill=ACCENT)
    draw.text((245, 684), f"MunimAI_Hackathon_Demo_2026\\assets\\kipps_captures\\{slot_name}.png", font=font(FONT_MONOB, 24), fill=TEXT)
    img.save(path)


def render_s03_search_code(path: Path) -> None:
    img, draw = base_canvas(3, "Product Discovery", "VERIFIED CODE SNAPSHOT", GREEN)
    draw.text((70, 130), "Hinglish Catalogue Search & Stock Privacy (app/catalog.py)", font=font(FONT_BOLD, 44), fill=TEXT)

    # Left verbatim code box read directly from app/catalog.py
    cat_lines = (ROOT / "app" / "catalog.py").read_text(encoding="utf-8").splitlines()
    snippet = "\n".join(cat_lines[11:46])
    draw_rounded_box(draw, (70, 210, 1140, 835), radius=18, fill=(13, 19, 34), outline=BORDER, width=2)
    draw.text((100, 232), "app/catalog.py (lines 12-46 — verbatim)", font=font(FONT_MONOB, 20), fill=ACCENT)
    yy = 272
    mf = font(FONT_MONO, 17)
    for ln in snippet.splitlines():
        draw.text((100, yy), ln[:76], font=mf, fill=TEXT)
        yy += 21 if yy < 800 else 0
        if yy >= 805:
            break

    # Right highlights
    draw_rounded_box(draw, (1185, 210, 1850, 835), radius=18, fill=CARD, outline=ACCENT, width=2)
    draw.text((1225, 250), "POST /api/products/search", font=font(FONT_MONOB, 26), fill=ACCENT)
    pts = [
        ("Hinglish synonyms", "atta/aata, chawal/rice,\ntel/oil, namak/salt, etc."),
        ("Cheaper alternatives", "Suggests up to 3 cheaper\nin-stock same-category SKUs."),
        ("No stock leaks", "Returns only 'available',\n'low_stock' (<=3), or\n'out_of_stock'."),
        ("Ambiguity guard", "Generic terms like 'tel'\nask one clarifying question."),
    ]
    yy = 325
    for title, desc in pts:
        draw.text((1225, yy), title, font=font(FONT_BOLD, 26), fill=GREEN)
        draw.text((1225, yy + 36), desc, font=font(FONT_REG, 22), fill=TEXT)
        yy += 126
    img.save(path)


def render_s04_order_snapshot(path: Path) -> None:
    img, draw = base_canvas(4, "Order Workflow", "PREVIOUSLY COMPLETED DEMO · 23 DEC 2026", PURPLE)
    draw.text((70, 128), "Historical Backend-Verified Order Record", font=font(FONT_BOLD, 46), fill=TEXT)
    draw.text((70, 190), "Read-only MongoDB snapshot (sharma-kirana-demo-001)  ·  Previously completed demonstration, 23 Dec 2026", font=font(FONT_REG, 23), fill=MUTED)

    rows = [
        ("Order ID", "ORD-710AA4CEBB"),
        ("Linked Quote ID", "QT-6810F10E23  (created 2026-12-23 11:57:00 UTC)"),
        ("Confirmed At", "2026-12-23 11:57:04 UTC  ·  status: confirmed"),
        ("Item & SKU", "Aashirvaad Atta 5 kg  (ATTA-AASHIRVAAD-5KG)"),
        ("Quantity & Price", "2 × Rs 260 (26000 paise)  =  Rs 520  (discount: Rs 0)"),
        ("Delivery Slot", "2026-12-23_EVENING  (Today Evening, 17:00-20:00)"),
        ("Idempotency Key", "order-confirm-20261223-115726"),
        ("Customer Ref (Masked)", "+91******3210  (placeholder — see notice below)"),
    ]
    draw_rounded_box(draw, (70, 248, 1850, 725), radius=20, fill=CARD, outline=BORDER, width=2)
    yy = 282
    for label, val in rows:
        draw.text((115, yy), label, font=font(FONT_SEMI, 25), fill=ACCENT)
        draw.text((520, yy), val, font=font(FONT_MONOB, 25), fill=TEXT)
        if yy < 660:
            draw.line((115, yy + 42, 1805, yy + 42), fill=(36, 50, 76), width=1)
        yy += 54

    # Honest identity caveat banner
    draw_rounded_box(draw, (70, 752, 1850, 868), radius=16, fill=(46, 33, 14), outline=AMBER, width=3)
    draw.text((110, 774), "HONESTY NOTICE — UNVERIFIED SENDER IDENTITY", font=font(FONT_BOLD, 24), fill=AMBER)
    draw.text(
        (110, 812),
        "Stored phone matches a placeholder number (ending 3210), NOT the Kipps WhatsApp Inbox contact (ending 0239).",
        font=font(FONT_REG, 22),
        fill=TEXT,
    )
    img.save(path)


def render_s05_ld_endpoints(path: Path) -> None:
    img, draw = base_canvas(5, "Lost Demand Ledger", "BACKEND ONLY · NOT PUBLISHED IN KIPPS", AMBER)
    draw.text((70, 130), "Lost Demand Ledger — Implemented Backend APIs", font=font(FONT_BOLD, 46), fill=TEXT)
    draw.text((70, 194), "Backend implemented and tested. Kipps function not yet published.", font=font(FONT_SEMI, 26), fill=AMBER)

    cards = [
        ("POST /api/lost-demand", "Requires explicit consented=true.\nReads price only from MongoDB products.\nHTTP 409 on cross-customer key conflict.", GREEN),
        ("POST /api/lost-demand/consent", "Updates product-specific notify_consent.\nDoes NOT grant marketing opt-in.\nRejects fresh_explicit_consent (HTTP 422).", ACCENT),
        ("POST /api/reservations/confirm", "Checks reservation ownership.\nAtomic customer opt-out guard vs STOP.\nRecovered revenue only on order create.", PURPLE),
        ("POST /api/customers/stop", "Single MongoDB transaction: opts out,\ncancels pending follow-ups, declines open\ndemand, releases held reservations.", RED),
    ]
    positions = [(70, 270), (985, 270), (70, 565), (985, 565)]
    for (x, y), (ep, desc, col) in zip(positions, cards):
        draw_rounded_box(draw, (x, y, x + 865, y + 255), radius=20, fill=CARD, outline=col, width=3)
        draw.text((x + 36, y + 36), ep, font=font(FONT_MONOB, 29), fill=col)
        draw.text((x + 36, y + 100), desc, font=font(FONT_REG, 25), fill=TEXT)

    draw.text((70, 860), "Source: app/api_routes.py · docs/openapi.json (17 paths, 13 schemas) · Demo store lost_demand count = 0", font=font(FONT_MONO, 21), fill=MUTED)
    img.save(path)


def render_s05_ld_code(path: Path) -> None:
    img, draw = base_canvas(5, "Lost Demand Ledger", "BACKEND ONLY · NOT PUBLISHED IN KIPPS", AMBER)
    draw.text((70, 130), "Explicit Consent & Idempotency Guard (app/api_routes.py)", font=font(FONT_BOLD, 44), fill=TEXT)
    draw.text((70, 190), "Backend implemented and tested. Kipps function not yet published.", font=font(FONT_SEMI, 23), fill=AMBER)

    ar_lines = (ROOT / "app" / "api_routes.py").read_text(encoding="utf-8").splitlines()
    # Read verbatim lines from CreateLostDemandRequest
    snippet = "\n".join(ar_lines[354:384])
    draw_rounded_box(draw, (70, 240, 1000, 855), radius=18, fill=(13, 19, 34), outline=BORDER, width=2)
    draw.text((98, 260), "app/api_routes.py — CreateLostDemandRequest", font=font(FONT_MONOB, 20), fill=ACCENT)
    yy = 298
    mf = font(FONT_MONO, 15)
    for ln in snippet.splitlines():
        draw.text((98, yy), ln[:92], font=mf, fill=TEXT)
        yy += 18
        if yy > 830:
            break

    # Verbatim index spec on the right
    idx_lines = (ROOT / "app" / "indexes.py").read_text(encoding="utf-8").splitlines()
    import textwrap
    idx_snip = textwrap.dedent("\n".join(idx_lines[303:310]))
    draw_rounded_box(draw, (1035, 240, 1850, 520), radius=18, fill=(13, 19, 34), outline=GREEN, width=2)
    draw.text((1065, 262), "app/indexes.py — Unique Partial Index", font=font(FONT_MONOB, 20), fill=GREEN)
    yy = 304
    for ln in idx_snip.splitlines():
        draw.text((1065, yy), ln[:76], font=font(FONT_MONO, 14), fill=TEXT)
        yy += 24

    draw_rounded_box(draw, (1035, 550, 1850, 855), radius=18, fill=CARD, outline=PURPLE, width=2)
    draw.text((1065, 582), "Verified Protections", font=font(FONT_BOLD, 28), fill=PURPLE)
    bullets = [
        "•  extra='forbid' rejects client price fields",
        "•  consented=false performs zero DB writes",
        "•  Product consent ≠ general marketing opt-in",
        "•  Cross-customer key reuse -> HTTP 409",
        "•  fresh_explicit_consent rejected (HTTP 422)",
    ]
    yy = 640
    for b in bullets:
        draw.text((1065, yy), b, font=font(FONT_REG, 24), fill=TEXT)
        yy += 42
    img.save(path)


def render_s05_ld_model(path: Path) -> None:
    img, draw = base_canvas(5, "Lost Demand Ledger", "BACKEND ONLY · NOT PUBLISHED IN KIPPS", AMBER)
    draw.text((70, 130), "Data Model, Atomic STOP & Service-Layer FIFO", font=font(FONT_BOLD, 44), fill=TEXT)
    draw.text((70, 190), "Backend implemented and tested. Outbound WhatsApp restock alerts are disabled.", font=font(FONT_SEMI, 23), fill=AMBER)

    cols = [
        (70, "lost_demand", ACCENT, [
            "store_id (required)",
            "lost_demand_id (unique)",
            "idempotency_key (partial unique)",
            "customer_id / customer_phone",
            "sku, qty, value_paise",
            "reason, recovery_trigger",
            "notify_consent (product-only)",
            "status: open -> reserved ->",
            "  won_back | dismissed",
        ]),
        (680, "reservations", GREEN, [
            "store_id (required)",
            "reservation_id (unique)",
            "quote_id + resource (unique)",
            "lost_demand_id, customer_id",
            "resource_type: product | slot",
            "qty (>= 1, schema validator)",
            "status: held | committed |",
            "  released | expired",
            "2-hour TTL (service layer)",
        ]),
        (1290, "Atomic STOP Transaction", RED, [
            "Single MongoDB session:",
            "1. customers.opt_in_status",
            "   = 'opted_out'",
            "2. followups 'pending'",
            "   -> 'cancelled'",
            "3. open lost_demand",
            "   -> notify_consent='declined'",
            "4. held reservations released",
            "   (reserved_qty >= 0)",
        ]),
    ]
    for x, title, col, lines in cols:
        draw_rounded_box(draw, (x, 260, x + 560, 775), radius=20, fill=CARD, outline=col, width=3)
        draw.text((x + 32, 296), title, font=font(FONT_BOLD, 30), fill=col)
        yy = 365
        for ln in lines:
            draw.text((x + 32, yy), ln, font=font(FONT_MONO, 21), fill=TEXT)
            yy += 42

    draw_rounded_box(draw, (70, 800, 1850, 875), radius=14, fill=CARD_ALT, outline=BORDER, width=2)
    draw.text((105, 822), "No live restock WhatsApp notification is claimed: FollowupScheduler uses _disabled_outbound_sender in app/main.py.", font=font(FONT_SEMI, 23), fill=TEXT)
    img.save(path)


def render_s06_arch_diagram(path: Path) -> None:
    img, draw = base_canvas(6, "Technology & Reliability", "DIAGRAM", ACCENT)
    draw.text((70, 130), "MunimAI System Architecture", font=font(FONT_BOLD, 48), fill=TEXT)
    draw.text((70, 194), "Diagram — verified components from README.md and docs/architecture.md", font=font(FONT_REG, 24), fill=MUTED)

    nodes = [
        (70, 380, 340, 560, "Customer", "WhatsApp user\nHI / Hinglish / EN", ACCENT),
        (430, 380, 700, 560, "WhatsApp", "Meta Cloud\n(131037 pending)", AMBER),
        (790, 300, 1110, 500, "Kipps.AI", "Agent & API Functions\n(Contacts/Tags API)", PURPLE),
        (790, 550, 1110, 720, "Gemini NLU", "Standalone module\napp/nlu.py (no DB)", MUTED),
        (1200, 350, 1510, 590, "FastAPI", "app/main.py\nAuth · Tx · Ledger\nOwner API = 503", GREEN),
        (1585, 350, 1855, 590, "MongoDB Atlas", "10 collections\n44 custom indexes\nACID transactions", GREEN),
    ]
    for x1, y1, x2, y2, title, sub, col in nodes:
        draw_rounded_box(draw, (x1, y1, x2, y2), radius=20, fill=CARD, outline=col, width=3)
        draw.text((x1 + 22, y1 + 30), title, font=font(FONT_BOLD, 27), fill=col)
        draw.text((x1 + 22, y1 + 88), sub, font=font(FONT_REG, 21), fill=TEXT)

    arrows = [
        ((340, 470), (430, 470), ACCENT),
        ((700, 440), (790, 410), AMBER),
        ((1110, 415), (1200, 440), PURPLE),
        ((1510, 470), (1585, 470), GREEN),
    ]
    for (x1, y1), (x2, y2), col in arrows:
        draw.line((x1, y1, x2, y2), fill=col, width=5)
        draw.polygon([(x2, y2), (x2 - 14, y2 - 9), (x2 - 14, y2 + 9)], fill=col)
    # Dashed link between FastAPI and standalone Gemini NLU
    for dx in range(1115, 1195, 16):
        draw.line((dx, 630, dx + 8, 630), fill=MUTED, width=3)
    draw.text((790, 755), "Note: Owner dashboard (/dashboard) uses HTTP Basic Auth + masked phones directly from MongoDB Atlas.", font=font(FONT_REG, 22), fill=MUTED)
    img.save(path)


def render_s06_test_report(path: Path) -> None:
    img, draw = base_canvas(6, "Technology & Reliability", "SAVED TEST REPORT · 23 DEC 2026", GREEN)
    draw.text((70, 128), "Saved pytest Report (NOT re-run during video prep)", font=font(FONT_BOLD, 44), fill=TEXT)
    draw.text((70, 188), "Source: task-685.log  ·  Completed 2026-12-23  ·  Python 3.15.2 / pytest 9.2.0", font=font(FONT_MONO, 21), fill=MUTED)

    kpis = [
        (70, "82", "PASSED", GREEN),
        (430, "0", "FAILED", GREEN),
        (790, "24", "IN *_live.py", ACCENT),
        (1150, "28 / 54", "ATLAS / UNIT", PURPLE),
        (1510, "491.8s", "DURATION", MUTED),
    ]
    for x, val, lbl, col in kpis:
        draw_rounded_box(draw, (x, 240, x + 340, 395), radius=18, fill=CARD, outline=col, width=3)
        draw.text((x + 30, 266), val, font=font(FONT_BOLD, 52), fill=col)
        draw.text((x + 30, 338), lbl, font=font(FONT_BOLD, 20), fill=MUTED)

    # Parse real per-file counts from task-685.log
    by_file: dict[str, int] = {}
    if TEST_LOG.exists():
        for ln in TEST_LOG.read_text(encoding="utf-8", errors="replace").splitlines():
            if "::" in ln and "PASSED" in ln:
                fn = ln.split("::", 1)[0].strip()
                by_file[fn] = by_file.get(fn, 0) + 1
    items = sorted(by_file.items())

    draw_rounded_box(draw, (70, 425, 1850, 810), radius=18, fill=(13, 19, 34), outline=BORDER, width=2)
    draw.text((100, 446), "Per-file pass counts from task-685.log:", font=font(FONT_MONOB, 22), fill=ACCENT)
    mid = (len(items) + 1) // 2
    mf = font(FONT_MONO, 22)
    for idx, (fn, cnt) in enumerate(items):
        col_x = 100 if idx < mid else 980
        row_y = 492 + (idx % mid) * 37
        draw.text((col_x, row_y), f"{fn:<42} {cnt:>2} passed", font=mf, fill=GREEN if "_live" in fn else TEXT)

    draw.text((70, 835), "Exact summary line:  82 passed, 1 warning in 491.79s (0:08:11)  ·  Warning: StarletteDeprecationWarning (httpx/httpx2)", font=font(FONT_MONO, 20), fill=AMBER)
    img.save(path)


def render_s07_closing(path: Path) -> None:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, W, 8), fill=ACCENT)
    draw.rectangle((0, H - 8, W, H), fill=GREEN)

    # Centered title card
    t = "MunimAI"
    tf = font(FONT_BOLD, 128)
    tb = draw.textbbox((0, 0), t, font=tf)
    draw.text(((W - (tb[2] - tb[0])) // 2, 290), t, font=tf, fill=TEXT)

    sub = "WhatsApp order backend & Lost Demand Ledger for kirana stores"
    sf = font(FONT_SEMI, 38)
    sb = draw.textbbox((0, 0), sub, font=sf)
    draw.text(((W - (sb[2] - sb[0])) // 2, 465), sub, font=sf, fill=ACCENT)

    meta = "Kipps.AI Developer Hackathon Season 2  ·  Sales Track"
    mf = font(FONT_REG, 28)
    mb = draw.textbbox((0, 0), meta, font=mf)
    draw.text(((W - (mb[2] - mb[0])) // 2, 545), meta, font=mf, fill=MUTED)

    tts = "Narration generated with text-to-speech."
    ttf = font(FONT_REG, 24)
    ttb = draw.textbbox((0, 0), tts, font=ttf)
    draw.text(((W - (ttb[2] - ttb[0])) // 2, 690), tts, font=ttf, fill=(148, 163, 184))
    img.save(path)


def render_subtitle_overlay(path: Path, text: str) -> None:
    """Transparent 1920x1080 PNG with crisp bottom-centered subtitle bar."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if not text.strip():
        img.save(path)
        return
    f = font(FONT_SEMI, 30)
    lines = wrap_lines(draw, text, f, 1580)[:2]
    line_h = 40
    total_h = len(lines) * line_h + 22
    max_w = max(draw.textbbox((0, 0), ln, font=f)[2] for ln in lines)
    box_w = max_w + 52
    x1 = (W - box_w) // 2
    y1 = H - 30 - total_h
    draw.rounded_rectangle((x1, y1, x1 + box_w, y1 + total_h), radius=14, fill=(8, 12, 22, 220), outline=(56, 76, 110, 180), width=1)
    for i, ln in enumerate(lines):
        lw = draw.textbbox((0, 0), ln, font=f)[2]
        draw.text(((W - lw) // 2, y1 + 10 + i * line_h), ln, font=f, fill=(248, 250, 252, 255))
    img.save(path)


# --- Audio & ffmpeg helpers ---

async def generate_tts(text: str, out_mp3: Path) -> None:
    clean_text = text.replace("—", ",").replace("  ", " ").strip()
    last_exc: Exception | None = None
    for attempt in range(1, 5):
        try:
            comm = edge_tts.Communicate(text=clean_text, voice=VOICE, rate=VOICE_RATE)
            await comm.save(str(out_mp3))
            if out_mp3.exists() and out_mp3.stat().st_size > 1000:
                return
        except Exception as exc:
            last_exc = exc
            if out_mp3.exists():
                out_mp3.unlink()
            print(f"  TTS retry {attempt}/4 for {out_mp3.name}: {type(exc).__name__}")
            await asyncio.sleep(2.0 * attempt)
    if last_exc:
        raise last_exc
    raise RuntimeError(f"TTS failed to produce audio for {out_mp3.name}")


def probe_duration_seconds(media_path: Path) -> float:
    proc = subprocess.run(
        [FFMPEG, "-hide_banner", "-i", str(media_path)],
        capture_output=True,
        text=True,
    )
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr)
    if not m:
        raise RuntimeError(f"Could not read duration for {media_path}: {proc.stderr[-300:]}")
    hrs, mins, secs = int(m.group(1)), int(m.group(2)), float(m.group(3))
    return hrs * 3600 + mins * 60 + secs


def find_kipps_capture(slot: str) -> Path | None:
    for ext in (".mp4", ".mov", ".mkv", ".png", ".jpg", ".jpeg", ".webp"):
        cand = KIPPS_DIR / f"{slot}{ext}"
        if cand.exists():
            return cand
    return None


def fmt_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hrs = ms_total // 3_600_000
    ms_total %= 3_600_000
    mins = ms_total // 60_000
    ms_total %= 60_000
    secs = ms_total // 1000
    ms = ms_total % 1000
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def build_slide_for_shot(shot: dict[str, Any], out_png: Path) -> tuple[str, Path | None]:
    vis = shot["visual"]
    if vis == "kipps_placeholder":
        cap = find_kipps_capture(shot["kipps_slot"])
        if cap is not None:
            if cap.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                img, draw = base_canvas(shot["scene"], shot["scene_title"], "REAL KIPPS CAPTURE", GREEN)
                src = Image.open(cap).convert("RGB")
                max_w, max_h = W - 140, 770
                scale = min(max_w / src.width, max_h / src.height)
                nw, nh = int(src.width * scale), int(src.height * scale)
                src_r = src.resize((nw, nh), Image.Resampling.LANCZOS)
                px = (W - nw) // 2
                py = 120 + (max_h - nh) // 2
                draw_rounded_box(draw, (px - 6, py - 6, px + nw + 6, py + nh + 6), radius=12, fill=CARD, outline=GREEN, width=2)
                img.paste(src_r, (px, py))
                img.save(out_png)
                return "image", None
            return "video", cap
        render_kipps_placeholder(out_png, shot["kipps_label"], shot["kipps_slot"], shot["kipps_needed"])
        return "placeholder", None

    renderers = {
        "s01_problem_a": render_s01_problem_a,
        "s01_problem_b": render_s01_problem_b,
        "s02_intro_card": render_s02_intro_card,
        "s03_search_code": render_s03_search_code,
        "s04_order_snapshot": render_s04_order_snapshot,
        "s05_ld_endpoints": render_s05_ld_endpoints,
        "s05_ld_code": render_s05_ld_code,
        "s05_ld_model": render_s05_ld_model,
        "s06_arch_diagram": render_s06_arch_diagram,
        "s06_test_report": render_s06_test_report,
        "s07_closing": render_s07_closing,
    }
    renderers[vis](out_png)
    return "image", None


def run_ff(args: list[str]) -> None:
    proc = subprocess.run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error", *args], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed:\n{' '.join(args)}\n{proc.stderr}")


def main() -> int:
    SLIDES_DIR.mkdir(parents=True, exist_ok=True)
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    KIPPS_DIR.mkdir(parents=True, exist_ok=True)
    BUILD_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Generate TTS clips & measure real durations
    print(f"Using ffmpeg: {FFMPEG}")
    print(f"Using voice:  {VOICE} (rate={VOICE_RATE})")

    missing_captures: list[str] = []
    timings: list[dict[str, Any]] = []
    cursor = 0.0

    for shot in SHOTS:
        mp3_path = AUDIO_DIR / f"{shot['id']}.mp3"
        if not mp3_path.exists() or mp3_path.stat().st_size < 1000:
            print(f"TTS: {shot['id']}")
            asyncio.run(generate_tts(shot["tts"], mp3_path))
        speech_dur = probe_duration_seconds(mp3_path)
        seg_dur = speech_dur + float(shot["pause"])

        slide_png = SLIDES_DIR / f"{shot['id']}.png"
        sub_png = SLIDES_DIR / f"{shot['id']}_sub.png"
        kind, video_cap = build_slide_for_shot(shot, slide_png)
        if kind == "placeholder":
            missing_captures.append(shot["kipps_slot"])
        render_subtitle_overlay(sub_png, shot["sub"])

        timings.append(
            {
                "id": shot["id"],
                "scene": shot["scene"],
                "scene_title": shot["scene_title"],
                "start": round(cursor, 3),
                "speech_end": round(cursor + speech_dur, 3),
                "end": round(cursor + seg_dur, 3),
                "speech_dur": round(speech_dur, 3),
                "seg_dur": round(seg_dur, 3),
                "pause": float(shot["pause"]),
                "kind": kind,
                "mp3": str(mp3_path),
                "slide_png": str(slide_png),
                "sub_png": str(sub_png),
                "video_cap": str(video_cap) if video_cap else None,
                "tts": shot["tts"],
                "sub": shot["sub"],
            }
        )
        cursor += seg_dur

    total_dur = cursor
    print(f"TOTAL_DURATION_S={total_dur:.2f} ({int(total_dur//60)}:{total_dur%60:05.2f})")
    print(f"MISSING_KIPPS_CAPTURES={missing_captures}")

    # 2. Write narration_script.txt (measured timestamps!)
    script_lines = [
        f"# MunimAI — Kipps.AI Developer Hackathon Season 2 Narration Script",
        f"# Voice: {VOICE} (rate={VOICE_RATE}) | Music: None | Total duration: {int(total_dur//60)}:{total_dur%60:05.2f}",
        f"# Narration generated with text-to-speech.",
        "",
    ]
    for t in timings:
        script_lines.append(
            f"[{fmt_srt_time(t['start'])[:8]} -> {fmt_srt_time(t['end'])[:8]}] "
            f"Scene {t['scene']} ({t['scene_title']}) — {t['id']} ({t['kind']})"
        )
        script_lines.append(f"  NARRATION (Hinglish): {t['tts']}")
        script_lines.append(f"  SUBTITLE  (English):  {t['sub']}")
        script_lines.append("")
    (OUT_DIR / "narration_script.txt").write_text("\n".join(script_lines), encoding="utf-8")

    # 3. Write subtitles.srt (synced to real measured TTS timings)
    srt_blocks = []
    for i, t in enumerate(timings, 1):
        srt_blocks.append(
            f"{i}\n{fmt_srt_time(t['start'])} --> {fmt_srt_time(t['speech_end'])}\n{t['sub']}\n"
        )
    (OUT_DIR / "subtitles.srt").write_text("\n".join(srt_blocks), encoding="utf-8")

    # 4. Save timeline project JSON
    (BUILD_DIR / "timeline.json").write_text(
        json.dumps({"voice": VOICE, "total_duration_s": round(total_dur, 3), "missing_captures": missing_captures, "shots": timings}, indent=2),
        encoding="utf-8",
    )

    # 5. Render each segment at 1920x1080, 30 fps, H.264 yuv420p, AAC 48kHz stereo
    seg_files: list[Path] = []
    for t in timings:
        seg_mp4 = BUILD_DIR / f"seg_{t['id']}.mp4"
        dur = t["seg_dur"]
        fade_out_start = max(0.0, dur - 0.30)

        if t["kind"] == "video" and t["video_cap"]:
            # Scale & pad real Kipps video clip, loop/trim cleanly to audio duration
            vf = (
                f"[0:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
                f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=#0b101d,fps={FPS},setsar=1[bg];"
                f"[bg][1:v]overlay=0:0,fade=t=in:st=0:d=0.25,fade=t=out:st={fade_out_start:.3f}:d=0.25,format=yuv420p[vout]"
            )
            run_ff([
                "-stream_loop", "-1", "-i", t["video_cap"],
                "-loop", "1", "-i", t["sub_png"],
                "-i", t["mp3"],
                "-filter_complex", vf,
                "-map", "[vout]", "-map", "2:a",
                "-af", f"apad=whole_dur={dur:.3f}",
                "-t", f"{dur:.3f}",
                "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-r", str(FPS),
                "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
                str(seg_mp4),
            ])
        else:
            vf = (
                f"[0:v]scale={W}:{H},fps={FPS},setsar=1[bg];"
                f"[bg][1:v]overlay=0:0,fade=t=in:st=0:d=0.25,fade=t=out:st={fade_out_start:.3f}:d=0.25,format=yuv420p[vout]"
            )
            run_ff([
                "-loop", "1", "-t", f"{dur:.3f}", "-i", t["slide_png"],
                "-loop", "1", "-t", f"{dur:.3f}", "-i", t["sub_png"],
                "-i", t["mp3"],
                "-filter_complex", vf,
                "-map", "[vout]", "-map", "2:a",
                "-af", f"apad=whole_dur={dur:.3f}",
                "-t", f"{dur:.3f}",
                "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-r", str(FPS),
                "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
                str(seg_mp4),
            ])
        seg_files.append(seg_mp4)
        print(f"SEGMENT_OK: {seg_mp4.name} ({dur:.2f}s, {t['kind']})")

    # 6. Concatenate all segments & normalize audio to -16 LUFS
    concat_txt = BUILD_DIR / "concat.txt"
    concat_txt.write_text("\n".join(f"file '{p.as_posix()}'" for p in seg_files), encoding="utf-8")

    raw_mp4 = BUILD_DIR / "raw_concat.mp4"
    run_ff(["-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", str(raw_mp4)])

    out_name = "MunimAI_Hackathon_Demo_2026.mp4" if not missing_captures else "MunimAI_Hackathon_Demo_2026_PREVIEW.mp4"
    final_mp4 = OUT_DIR / out_name
    run_ff([
        "-i", str(raw_mp4),
        "-c:v", "copy",
        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
        "-movflags", "+faststart",
        str(final_mp4),
    ])
    print(f"EXPORTED: {final_mp4} ({final_mp4.stat().st_size / (1024*1024):.2f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

