from pymongo import ASCENDING, MongoClient
from pymongo.database import Database


def create_mongo_client(uri: str, server_selection_timeout_ms: int = 5000) -> MongoClient:
    return MongoClient(uri, serverSelectionTimeoutMS=server_selection_timeout_ms)


def ensure_indexes(db: Database) -> None:
    """Create indexes required for idempotent event ingestion."""
    db["raw_events"].create_index(
        [("store_id", ASCENDING), ("event_id", ASCENDING)],
        unique=True,
        name="uq_raw_events_store_event_id",
    )
    db["raw_events"].create_index(
        [("store_id", ASCENDING), ("received_at", ASCENDING)],
        name="idx_raw_events_store_received_at",
    )

