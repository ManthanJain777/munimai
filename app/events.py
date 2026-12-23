from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Protocol

from pymongo.errors import DuplicateKeyError


def compute_payload_hash(raw_body: bytes) -> str:
    return f"sha256:{hashlib.sha256(raw_body).hexdigest()}"


def extract_event_id(parsed_body: Any, raw_body: bytes) -> tuple[str, str]:
    """Return (event_id, source).

    Falls back to a SHA-256 hash of the raw body when no event ID field exists.
    Kipps outbound webhook payload format is currently undocumented, so we only
    check generic top-level ID keys when present.
    """
    if isinstance(parsed_body, dict):
        for key in ("event_id", "id", "message_id", "webhook_id"):
            val = parsed_body.get(key)
            if isinstance(val, (str, int)) and str(val).strip():
                return str(val).strip(), f"payload.{key}"
    return compute_payload_hash(raw_body), "payload_sha256"


def try_parse_json(raw_body: bytes) -> Any:
    if not raw_body:
        return None
    try:
        return json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


class RawEventStoreProtocol(Protocol):
    def save_event(
        self,
        *,
        store_id: str,
        endpoint: str,
        method: str,
        query_params: dict[str, str],
        headers: dict[str, str],
        raw_body: bytes,
        signature_verified: bool | None,
    ) -> dict[str, Any]: ...


class MongoRawEventStore:
    def __init__(self, collection: Any) -> None:
        self._collection = collection

    def save_event(
        self,
        *,
        store_id: str,
        endpoint: str,
        method: str,
        query_params: dict[str, str],
        headers: dict[str, str],
        raw_body: bytes,
        signature_verified: bool | None,
    ) -> dict[str, Any]:
        parsed_body = try_parse_json(raw_body)
        event_id, id_source = extract_event_id(parsed_body, raw_body)
        doc = {
            "store_id": store_id,
            "event_id": event_id,
            "event_id_source": id_source,
            "endpoint": endpoint,
            "method": method,
            "query_params": query_params,
            "headers": headers,
            "raw_body": raw_body.decode("utf-8", errors="replace"),
            "parsed_body": parsed_body,
            "payload_sha256": compute_payload_hash(raw_body),
            "content_length": len(raw_body),
            "signature_verified": signature_verified,
            "received_at": datetime.now(timezone.utc),
        }
        try:
            res = self._collection.insert_one(doc)
            return {
                "stored": True,
                "duplicate": False,
                "event_id": event_id,
                "event_id_source": id_source,
                "mongo_id": str(res.inserted_id),
            }
        except DuplicateKeyError:
            return {
                "stored": False,
                "duplicate": True,
                "event_id": event_id,
                "event_id_source": id_source,
                "mongo_id": None,
            }

