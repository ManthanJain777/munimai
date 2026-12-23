"""Idempotent demo seed script for Sharma Kirana Store (DEMO DATA ONLY).

Resets ONLY documents belonging to `store_id` with `is_demo: true`, then reloads
from `data/sharma_kirana_demo.json`. Re-running twice produces zero duplicates.

Usage:
  python scripts/seed_demo.py
  python scripts/seed_demo.py --data path/to/catalogue.json
"""

import argparse
from datetime import datetime, timezone
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings
from app.db import create_mongo_client
from app.indexes import setup_collections_and_indexes

DEFAULT_DATA_PATH = ROOT / "data" / "sharma_kirana_demo.json"
DEMO_STORE_ID = "sharma-kirana-demo-001"
DEMO_LABEL = "DEMO_DATA"

DEMO_COLLECTIONS = [
    "products",
    "customers",
    "quotes",
    "orders",
    "slots",
    "lost_demand",
    "reservations",
    "approvals",
    "followups",
    "events",
]


def _stamp_demo_doc(doc: dict[str, Any], *, store_id: str, now: datetime) -> dict[str, Any]:
    stamped = dict(doc)
    stamped["store_id"] = store_id
    stamped["is_demo"] = True
    stamped["demo_label"] = DEMO_LABEL
    stamped.setdefault("created_at", now)
    stamped["updated_at"] = now
    return stamped


def reset_and_seed_demo(db: Any, payload: dict[str, Any]) -> dict[str, int]:
    """Reset demo rows for the target store_id and reload cleanly via upserts."""
    store_id = payload.get("store_id") or DEMO_STORE_ID
    now = datetime.now(timezone.utc)

    # Ensure validators and unique indexes exist before seeding.
    setup_collections_and_indexes(db)

    # Reset ONLY demo-labelled records for this store_id.
    for col_name in DEMO_COLLECTIONS:
        db[col_name].delete_many({"store_id": store_id, "is_demo": True})

    counts: dict[str, int] = {}

    for doc in payload.get("products", []):
        stamped = _stamp_demo_doc(doc, store_id=store_id, now=now)
        db["products"].update_one(
            {"store_id": store_id, "sku": stamped["sku"]},
            {"$set": stamped},
            upsert=True,
        )
    counts["products"] = db["products"].count_documents({"store_id": store_id, "is_demo": True})

    for doc in payload.get("customers", []):
        stamped = _stamp_demo_doc(doc, store_id=store_id, now=now)
        db["customers"].update_one(
            {"store_id": store_id, "phone_number": stamped["phone_number"]},
            {"$set": stamped},
            upsert=True,
        )
    counts["customers"] = db["customers"].count_documents({"store_id": store_id, "is_demo": True})

    for doc in payload.get("slots", []):
        stamped = _stamp_demo_doc(doc, store_id=store_id, now=now)
        db["slots"].update_one(
            {"store_id": store_id, "slot_id": stamped["slot_id"]},
            {"$set": stamped},
            upsert=True,
        )
    counts["slots"] = db["slots"].count_documents({"store_id": store_id, "is_demo": True})

    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Reset and reload Sharma Kirana demo data.")
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_PATH)
    args = parser.parse_args()

    if not args.data.exists():
        print(
            f"BLOCKED: Demo catalogue file not found at {args.data}.\n"
            "Provide the Sharma Kirana Store catalogue first (no prices/items invented)."
        )
        return 1

    cfg = get_settings()
    if not cfg.mongodb_uri:
        print("ERROR: MONGODB_URI is not set in environment.")
        return 1

    payload = json.loads(args.data.read_text(encoding="utf-8"))
    client = create_mongo_client(cfg.mongodb_uri)
    try:
        db = client[cfg.mongodb_db_name]
        counts = reset_and_seed_demo(db, payload)
        print(f"Seeded DEMO_DATA into store_id={payload.get('store_id', DEMO_STORE_ID)}: {counts}")
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())

