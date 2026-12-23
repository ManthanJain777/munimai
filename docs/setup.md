# Setup Guide

Step-by-step setup for a fresh developer environment on **Windows (PowerShell 5.1)** or **Linux / macOS (bash)**.

## 1. Prerequisites

- Python **3.12+** (machine verification used Python 3.15.2; all `app/*.py` files pass Python 3.12 AST parsing)
- Git
- MongoDB Atlas cluster (M0 or higher — replica set required for ACID transactions)
- *(Optional)* Kipps.AI API key (for live CRM sync and `scripts/verify_kipps.py`)
- *(Optional)* Gemini API key (for `app/nlu.py` and `scripts/eval_nlu_20.py`)
- *(Optional, dev/test only)* `cloudflared` binary for temporary HTTPS tunneling

## 2. Clone & Virtual Environment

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

> If PowerShell execution policy blocks activation, you can run commands directly with `.\.venv\Scripts\python.exe` and `.\.venv\Scripts\uvicorn.exe`.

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

## 3. Installed Dependencies (`requirements.txt`)

- `fastapi>=0.115.0`
- `uvicorn>=0.32.0`
- `pymongo>=4.9.0`
- `httpx>=0.27.0`
- `pydantic>=2.9.0`
- `python-dotenv>=1.0.1`
- `pytest>=8.3.0`

## 4. Configure `.env`

Fill in `.env` based on [`.env.example`](../.env.example). Minimum required for local server startup:

```env
MONGODB_URI=mongodb+srv://<username>:<password>@<cluster>.mongodb.net/
MONGODB_DB_NAME=munimai
STORE_ID=sharma-kirana-demo-001
MUNIMAI_API_KEY=<generate-a-strong-random-key>
DASHBOARD_USERNAME=owner
DASHBOARD_PASSWORD=<strong-password>
```

Generate a random `MUNIMAI_API_KEY`:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Keep these flags off unless specifically needed:

```env
SNIFFER_ENABLED=false
WEBHOOK_VERIFY_SIGNATURE=false
DEMO_CLOCK_ENABLED=false
```

> Never commit `.env`. `.gitignore` excludes `.env`, `.env.*`, `*.env` (except `.env.example`), and `*.exe`.

## 5. Set Up MongoDB Atlas Indexes & Seed Demo Data

```bash
# 1. Create/update 10 validated collections and 44 custom indexes (non-destructive)
python scripts/setup_indexes.py

# 2. Seed Sharma Kirana Store demo data (safe to run multiple times)
python scripts/seed_demo.py
```

Seeded demo records in `data/sharma_kirana_demo.json` (all tagged `is_demo: true`, `demo_label: "DEMO_DATA"`):
- `ATTA-AASHIRVAAD-5KG` — Aashirvaad Atta 5 kg (`Rs 260`, stock `8`)
- `OIL-FORTUNE-1L` — Fortune Oil 1 L (`Rs 150`, stock `12`)
- `OIL-CHEAPER-1L` — Cheaper Oil 1 L (`Rs 130`, stock `10`)
- `SALT-TATA-1KG` — Tata Salt 1 kg (`Rs 28`, stock `20`)
- `RICE-BASMATI-5KG` — Basmati Rice 5 kg (`Rs 480`, stock `0`)
- `RICE-INDIAGATE-5KG` — India Gate Basmati 5 kg (`Rs 520`, stock `6`)
- 1 opted-in demo customer placeholder
- 3 slots (capacity `3` each): `2026-12-23_EVENING`, `2026-12-24_MORNING`, `2026-12-24_EVENING`

> **Caveat:** Slot dates in `data/sharma_kirana_demo.json` are currently static dates rather than generated relative to today.

## 6. Start the Backend

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Confirm startup:

```bash
curl http://127.0.0.1:8000/health
```

Dashboard URL (HTTP Basic Auth using `DASHBOARD_USERNAME` / `DASHBOARD_PASSWORD`):
- `http://127.0.0.1:8000/dashboard`

## 7. Verify Optional Integrations

### Kipps Contacts / Tags / WhatsApp discovery (read/demo-probe)

```bash
python scripts/verify_kipps.py
```

Probes `Authorization` scheme (`Api-Key`, `Bearer`, `Token`, raw), lists tags/contacts/agents/templates, and upserts a clearly labelled demo probe contact (`munimai-demo-probe`).

### Development tunnel (Cloudflare Quick Tunnel — dev/testing only)

```bash
cloudflared tunnel --url http://127.0.0.1:8000
```

Do **not** use Quick Tunnels for production. See [`docs/deployment.md`](./deployment.md).

## 8. Run Tests

```bash
pytest -v
```

See [`docs/testing.md`](./testing.md) for fast in-memory subsets vs live Atlas tests.

