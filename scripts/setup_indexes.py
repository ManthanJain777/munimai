"""Idempotent MongoDB collection validator and index setup script for MunimAI."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings
from app.db import create_mongo_client
from app.indexes import setup_collections_and_indexes


def main() -> int:
    cfg = get_settings()
    if not cfg.mongodb_uri:
        print("ERROR: MONGODB_URI is not set in environment.")
        return 1

    client = create_mongo_client(cfg.mongodb_uri)
    try:
        db = client[cfg.mongodb_db_name]
        summary = setup_collections_and_indexes(db)
        total_indexes = sum(len(v) for v in summary.values())
        print(f"Database: {cfg.mongodb_db_name}")
        print(f"Collections configured: {len(summary)} ({total_indexes} custom indexes)")
        for col_name, indexes in summary.items():
            print(f"\n[{col_name}]")
            for idx in indexes:
                u = "UNIQUE " if idx["unique"] else ""
                p = (
                    f" partial={idx['partial_filter_expression']}"
                    if idx["partial_filter_expression"]
                    else ""
                )
                print(f"  - {u}{idx['name']} {idx['keys']}{p}")
                print(f"      reason: {idx['reason']}")
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())

