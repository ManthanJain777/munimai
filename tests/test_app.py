import hashlib
import hmac
import json
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest
from pymongo.errors import DuplicateKeyError

from app.config import Settings
from app.events import MongoRawEventStore, compute_payload_hash, extract_event_id
from app.kipps_client import FreeFormReplyUnresolvedError, KippsClient
from app.main import create_app


class FakeCollection:
    """In-memory Mongo collection enforcing unique (store_id, event_id)."""

    def __init__(self) -> None:
        self.docs: list[dict[str, Any]] = []
        self._keys: set[tuple[str, str]] = set()

    def insert_one(self, doc: dict[str, Any]) -> Any:
        key = (doc["store_id"], doc["event_id"])
        if key in self._keys:
            raise DuplicateKeyError("E11000 duplicate key error")
        self._keys.add(key)
        self.docs.append(doc)

        class _Result:
            inserted_id = f"fake-{len(self.docs)}"

        return _Result()


def make_settings(**overrides: Any) -> Settings:
    defaults = dict(
        mongodb_uri="",
        mongodb_db_name="munimai_test",
        store_id="sharma-kirana-demo-001",
        kipps_api_base_url="https://backend.kipps.ai",
        kipps_api_key="test-key",
        kipps_auth_scheme="Api-Key",
        webhook_verify_signature=False,
        webhook_signature_header="",
        webhook_secret="",
        munimai_api_key="test-munimai-key",
        sniffer_enabled=True,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def test_health_endpoint() -> None:
    store = MongoRawEventStore(FakeCollection())
    app = create_app(settings=make_settings(), event_store=store, ping_fn=lambda: True)
    with TestClient(app) as client:
        resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["mongo_connected"] is True
    assert body["store_id"] == "sharma-kirana-demo-001"
    assert body["webhook_verify_signature"] is False
    assert body["free_form_reply_status"] == "unresolved"


def test_sniffer_stores_raw_headers_and_body_and_dedupes_by_hash() -> None:
    col = FakeCollection()
    store = MongoRawEventStore(col)
    app = create_app(settings=make_settings(), event_store=store, ping_fn=lambda: True)
    payload = b'{"msg": "namaste", "from": "+919999900001"}'

    with TestClient(app) as client:
        r1 = client.post(
            "/webhooks/sniffer?foo=bar",
            content=payload,
            headers={
                "Content-Type": "application/json",
                "X-Custom-Header": "abc123",
                "X-MunimAI-Api-Key": "test-munimai-key",
            },
        )
        r2 = client.post(
            "/webhooks/sniffer?foo=bar",
            content=payload,
            headers={
                "Content-Type": "application/json",
                "X-Custom-Header": "abc123",
                "X-MunimAI-Api-Key": "test-munimai-key",
            },
        )

    assert r1.status_code == 200
    assert r1.json()["stored"] is True
    assert r1.json()["duplicate"] is False
    assert r1.json()["event_id_source"] == "payload_sha256"
    assert r1.json()["event_id"] == compute_payload_hash(payload)

    assert r2.status_code == 200
    assert r2.json()["stored"] is False
    assert r2.json()["duplicate"] is True

    assert len(col.docs) == 1
    saved = col.docs[0]
    assert saved["store_id"] == "sharma-kirana-demo-001"
    assert saved["raw_body"] == payload.decode("utf-8")
    assert saved["headers"]["x-custom-header"] == "abc123"
    assert saved["query_params"] == {"foo": "bar"}
    assert saved["signature_verified"] is None


def test_sniffer_dedupes_by_explicit_event_id_even_if_body_changes() -> None:
    col = FakeCollection()
    store = MongoRawEventStore(col)
    app = create_app(settings=make_settings(), event_store=store, ping_fn=lambda: True)
    auth_headers = {"X-MunimAI-Api-Key": "test-munimai-key"}

    with TestClient(app) as client:
        r1 = client.post("/webhooks/sniffer", json={"event_id": "evt-1", "text": "first"}, headers=auth_headers)
        r2 = client.post("/webhooks/sniffer", json={"event_id": "evt-1", "text": "retry"}, headers=auth_headers)

    assert r1.json()["stored"] is True
    assert r1.json()["event_id"] == "evt-1"
    assert r1.json()["event_id_source"] == "payload.event_id"
    assert r2.json()["stored"] is False
    assert r2.json()["duplicate"] is True
    assert len(col.docs) == 1


def test_sniffer_signature_verification_when_enabled() -> None:
    col = FakeCollection()
    store = MongoRawEventStore(col)
    secret = "my-webhook-secret"
    app = create_app(
        settings=make_settings(
            webhook_verify_signature=True,
            webhook_signature_header="X-Kipps-Signature",
            webhook_secret=secret,
        ),
        event_store=store,
        ping_fn=lambda: True,
    )
    body = b'{"event_id": "evt-sig-1"}'
    good_sig = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    base_headers = {"X-MunimAI-Api-Key": "test-munimai-key"}

    with TestClient(app) as client:
        missing = client.post("/webhooks/sniffer", content=body, headers=base_headers)
        bad = client.post(
            "/webhooks/sniffer",
            content=body,
            headers={**base_headers, "X-Kipps-Signature": "sha256=deadbeef"},
        )
        ok = client.post(
            "/webhooks/sniffer",
            content=body,
            headers={**base_headers, "X-Kipps-Signature": f"sha256={good_sig}"},
        )

    assert missing.status_code == 401
    assert bad.status_code == 401
    assert ok.status_code == 200
    assert ok.json()["stored"] is True
    assert col.docs[0]["signature_verified"] is True


def test_extract_event_id_fallback() -> None:
    raw = b"plain-text-webhook"
    eid, src = extract_event_id(None, raw)
    assert src == "payload_sha256"
    assert eid == compute_payload_hash(raw)


def test_kipps_client_upsert_contact_and_send_template_and_unresolved_freeform() -> None:
    seen: list[tuple[str, str, str | None, Any]] = []
    contacts_db: dict[str, dict[str, Any]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        seen.append((request.method, str(request.url), request.headers.get("Authorization"), body))

        if request.method == "GET" and request.url.path == "/api/v1/contacts/contacts/":
            search = request.url.params.get("search", "")
            matches = [c for c in contacts_db.values() if search in c["phone_number"]]
            return httpx.Response(200, json={"count": len(matches), "results": matches})

        if request.method == "POST" and request.url.path == "/api/v1/contacts/contacts/":
            cid = "c-1"
            contacts_db[cid] = {
                "id": cid,
                "phone_number": body["phone_number"],
                "tags": [{"id": "t-1", "name": name} for name in body.get("tags", [])],
            }
            return httpx.Response(201, json=body)

        if request.method == "PATCH" and request.url.path == "/api/v1/contacts/contacts/c-1/":
            contacts_db["c-1"]["tags"] = [
                {"id": f"t-{i}", "name": name} for i, name in enumerate(body.get("tags", []))
            ]
            return httpx.Response(200, json=body)

        if request.method == "GET" and request.url.path == "/api/v1/contacts/contacts/c-1/":
            return httpx.Response(200, json=contacts_db["c-1"])

        if (
            request.method == "POST"
            and request.url.path == "/integrations/external/whatsapp/send-template/"
        ):
            return httpx.Response(200, json={"status": "queued"})

        return httpx.Response(404, json={"detail": "not found"})

    client = KippsClient(
        base_url="https://backend.kipps.ai",
        api_key="secret-123",
        auth_scheme="Api-Key",
        transport=httpx.MockTransport(handler),
    )

    res1 = client.upsert_contact_with_tag(phone_number="+919999900001", tag_name="tag-a")
    assert res1["action"] == "created"
    assert [t["name"] for t in res1["contact"]["tags"]] == ["tag-a"]

    res2 = client.upsert_contact_with_tag(phone_number="+919999900001", tag_name="tag-b")
    assert res2["action"] == "updated"
    assert [t["name"] for t in res2["contact"]["tags"]] == ["tag-a", "tag-b"]

    tpl_resp = client.send_external_whatsapp_template(
        to="+919999900001",
        template_name="demo_tpl",
    )
    assert tpl_resp == {"status": "queued"}

    with pytest.raises(FreeFormReplyUnresolvedError):
        client.send_free_form_reply(to="+919999900001", text="hi")

    assert all(auth == "Api-Key secret-123" for _, _, auth, _ in seen)


def test_kipps_client_update_contact_stage_replaces_only_stage_tag() -> None:
    contact_state: dict[str, Any] = {
        "id": "c-stage-1",
        "phone_number": "+919999900099",
        "tags": [
            {"id": "t-1", "name": "vip"},
            {"id": "t-2", "name": "munimai:stage:quoted"},
        ],
        "custom_fields": {"store_id": "sharma-kirana-demo-001"},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        if request.method == "GET" and request.url.path == "/api/v1/contacts/contacts/":
            return httpx.Response(200, json={"count": 1, "results": [contact_state]})
        if request.method == "PATCH" and request.url.path == "/api/v1/contacts/contacts/c-stage-1/":
            contact_state["tags"] = [
                {"id": f"t-{i}", "name": name} for i, name in enumerate(body["tags"])
            ]
            contact_state["custom_fields"] = body["custom_fields"]
            return httpx.Response(200, json=body)
        if request.method == "GET" and request.url.path == "/api/v1/contacts/contacts/c-stage-1/":
            return httpx.Response(200, json=contact_state)
        return httpx.Response(404)

    client = KippsClient(
        base_url="https://backend.kipps.ai",
        api_key="k",
        transport=httpx.MockTransport(handler),
    )

    r1 = client.update_contact_stage(phone_number="+919999900099", stage="ordered")
    assert r1["stage"] == "ordered"
    assert [t["name"] for t in r1["contact"]["tags"]] == ["munimai:stage:ordered", "vip"]
    assert r1["contact"]["custom_fields"]["order_stage"] == "ordered"
    assert r1["contact"]["custom_fields"]["store_id"] == "sharma-kirana-demo-001"

    r2 = client.update_contact_stage(phone_number="+919999900099", stage="won")
    assert [t["name"] for t in r2["contact"]["tags"]] == ["munimai:stage:won", "vip"]
    assert r2["contact"]["custom_fields"]["order_stage"] == "won"

