from typing import Any
import httpx


class FreeFormReplyUnresolvedError(NotImplementedError):
    """Raised because docs/kipps_api.md does not document a free-form WhatsApp reply API."""


class KippsClient:
    """Client for strictly documented Kipps AI API endpoints (see docs/kipps_api.md).

    Uses the documented OpenAPI security scheme:
      ApiKey (apiKey in header `Authorization`).
    Because the prefix format is not specified in the OpenAPI schema, `auth_scheme`
    is configurable (e.g. "Api-Key", "Bearer", or "" for raw key).
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        auth_scheme: str = "Api-Key",
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("KIPPS_API_KEY is required.")
        self.base_url = base_url.rstrip("/")
        auth_value = f"{auth_scheme} {api_key}".strip() if auth_scheme else api_key
        self._client = httpx.Client(
            base_url=self.base_url,
            headers={
                "Authorization": auth_value,
                "Accept": "application/json",
            },
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "KippsClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # --- Contacts (documented in docs/kipps_api.md) ---

    def list_contacts(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        search: str | None = None,
    ) -> dict[str, Any]:
        """GET /api/v1/contacts/contacts/"""
        params: dict[str, Any] = {"page": page, "page_size": page_size}
        if search:
            params["search"] = search
        resp = self._client.get("/api/v1/contacts/contacts/", params=params)
        resp.raise_for_status()
        return resp.json()

    def get_contact(self, contact_id: str) -> dict[str, Any]:
        """GET /api/v1/contacts/contacts/{id}/"""
        resp = self._client.get(f"/api/v1/contacts/contacts/{contact_id}/")
        resp.raise_for_status()
        return resp.json()

    def create_contact(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST /api/v1/contacts/contacts/"""
        resp = self._client.post("/api/v1/contacts/contacts/", json=payload)
        resp.raise_for_status()
        return resp.json()

    def update_contact(self, contact_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """PATCH /api/v1/contacts/contacts/{id}/"""
        resp = self._client.patch(f"/api/v1/contacts/contacts/{contact_id}/", json=payload)
        resp.raise_for_status()
        return resp.json()

    def upsert_contact_with_tag(
        self,
        *,
        phone_number: str,
        tag_name: str,
        first_name: str | None = None,
        last_name: str | None = None,
        country_code: str | None = None,
        national_number: str | None = None,
        email: str | None = None,
        source: str | None = "MANUAL",
        custom_fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Find contact by phone_number via search; create or patch with tag attached."""
        existing = None
        results = self.list_contacts(search=phone_number, page_size=20).get("results", [])
        for row in results:
            if row.get("phone_number") == phone_number:
                existing = row
                break

        existing_tags = [t["name"] for t in (existing or {}).get("tags", []) if isinstance(t, dict) and t.get("name")]
        merged_tags = sorted(set(existing_tags + [tag_name]))

        payload: dict[str, Any] = {"tags": merged_tags}
        if first_name is not None:
            payload["first_name"] = first_name
        if last_name is not None:
            payload["last_name"] = last_name
        if country_code is not None:
            payload["country_code"] = country_code
        if national_number is not None:
            payload["national_number"] = national_number
        if email is not None:
            payload["email"] = email
        if source is not None:
            payload["source"] = source
        if custom_fields is not None:
            payload["custom_fields"] = custom_fields

        if existing and existing.get("id"):
            contact_id = existing["id"]
            self.update_contact(contact_id, payload)
            return {"action": "updated", "contact": self.get_contact(contact_id)}

        payload["phone_number"] = phone_number
        self.create_contact(payload)
        created_matches = self.list_contacts(search=phone_number, page_size=20).get("results", [])
        for row in created_matches:
            if row.get("phone_number") == phone_number:
                return {"action": "created", "contact": row}
        return {"action": "created", "contact": payload}

    def update_contact_stage(
        self,
        *,
        phone_number: str,
        stage: str,
        extra_tags: list[str] | None = None,
        extra_custom_fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Update contact stage using documented tags + custom_fields fields.

        Docs/OpenAPI do not define a separate `stage` field on Contact, so we
        persist `custom_fields.order_stage` and swap `munimai:stage:*` tags
        while preserving all unrelated tags.
        """
        stage_clean = stage.strip().lower()
        stage_tag = f"munimai:stage:{stage_clean}"

        existing = None
        results = self.list_contacts(search=phone_number, page_size=20).get("results", [])
        for row in results:
            if row.get("phone_number") == phone_number:
                existing = row
                break

        existing_tags = [
            t["name"]
            for t in (existing or {}).get("tags", [])
            if isinstance(t, dict) and t.get("name") and not t["name"].startswith("munimai:stage:")
        ]
        merged_tags = sorted(set(existing_tags + [stage_tag] + (extra_tags or [])))

        existing_cf = (existing or {}).get("custom_fields")
        cf: dict[str, Any] = dict(existing_cf) if isinstance(existing_cf, dict) else {}
        cf["order_stage"] = stage_clean
        if extra_custom_fields:
            cf.update(extra_custom_fields)

        payload: dict[str, Any] = {"tags": merged_tags, "custom_fields": cf}
        if existing and existing.get("id"):
            contact_id = existing["id"]
            self.update_contact(contact_id, payload)
            return {"action": "updated", "stage": stage_clean, "contact": self.get_contact(contact_id)}

        payload["phone_number"] = phone_number
        payload["source"] = "WHATSAPP"
        self.create_contact(payload)
        created_matches = self.list_contacts(search=phone_number, page_size=20).get("results", [])
        for row in created_matches:
            if row.get("phone_number") == phone_number:
                return {"action": "created", "stage": stage_clean, "contact": row}
        return {"action": "created", "stage": stage_clean, "contact": payload}

    # --- Tags (documented in docs/kipps_api.md) ---

    def list_tags(self) -> list[dict[str, Any]]:
        """GET /api/v1/contacts/tags/"""
        resp = self._client.get("/api/v1/contacts/tags/")
        resp.raise_for_status()
        return resp.json()

    def create_tag(self, name: str) -> dict[str, Any]:
        """POST /api/v1/contacts/tags/"""
        resp = self._client.post("/api/v1/contacts/tags/", json={"name": name})
        resp.raise_for_status()
        return resp.json()

    def ensure_tag(self, name: str) -> tuple[str, dict[str, Any]]:
        for tag in self.list_tags():
            if tag.get("name") == name:
                return "existing", tag
        return "created", self.create_tag(name)

    # --- WhatsApp (documented in docs/kipps_api.md) ---

    def list_whatsapp_agents(self) -> list[dict[str, Any]]:
        """GET /integrations/external/whatsapp/agents/"""
        resp = self._client.get("/integrations/external/whatsapp/agents/")
        resp.raise_for_status()
        return resp.json()

    def list_whatsapp_templates(self, agent_uuid: str | None = None) -> list[dict[str, Any]]:
        """GET /integrations/external/whatsapp/templates/"""
        params = {"agent_uuid": agent_uuid} if agent_uuid else None
        resp = self._client.get("/integrations/external/whatsapp/templates/", params=params)
        resp.raise_for_status()
        return resp.json()

    def get_whatsapp_template_fields(
        self,
        *,
        template_id: str,
        agent_uuid: str | None = None,
    ) -> list[dict[str, Any]]:
        """GET /integrations/external/whatsapp/template-fields/"""
        params: dict[str, str] = {"template_id": template_id}
        if agent_uuid:
            params["agent_uuid"] = agent_uuid
        resp = self._client.get("/integrations/external/whatsapp/template-fields/", params=params)
        resp.raise_for_status()
        return resp.json()

    def send_external_whatsapp_template(
        self,
        *,
        to: str | list[str],
        template_name: str,
        agent_uuid: str | None = None,
        parameters: Any = None,
        conversation_id: str | None = None,
        template_components: Any = None,
    ) -> dict[str, Any]:
        """POST /integrations/external/whatsapp/send-template/"""
        payload: dict[str, Any] = {"to": to, "template_name": template_name}
        if agent_uuid is not None:
            payload["agent_uuid"] = agent_uuid
        if parameters is not None:
            payload["parameters"] = parameters
        if conversation_id is not None:
            payload["conversation_id"] = conversation_id
        if template_components is not None:
            payload["template_components"] = template_components
        resp = self._client.post("/integrations/external/whatsapp/send-template/", json=payload)
        resp.raise_for_status()
        return resp.json()

    def send_agent_whatsapp_template(
        self,
        *,
        to: str | list[str],
        template_name: str,
        whatsapp_number: str | None = None,
        agent_uuid: str | None = None,
        parameters: Any = None,
        conversation_id: str | None = None,
        template_components: Any = None,
    ) -> dict[str, Any]:
        """POST /integrations/whatsapp-agent/send-template/"""
        payload: dict[str, Any] = {"to": to, "template_name": template_name}
        if whatsapp_number is not None:
            payload["whatsapp_number"] = whatsapp_number
        if agent_uuid is not None:
            payload["agent_uuid"] = agent_uuid
        if parameters is not None:
            payload["parameters"] = parameters
        if conversation_id is not None:
            payload["conversation_id"] = conversation_id
        if template_components is not None:
            payload["template_components"] = template_components
        resp = self._client.post("/integrations/whatsapp-agent/send-template/", json=payload)
        resp.raise_for_status()
        return resp.json()

    def send_free_form_reply(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """Unresolved: no free-form WhatsApp reply endpoint is documented."""
        raise FreeFormReplyUnresolvedError(
            "Free-form WhatsApp replies are UNRESOLVED: docs/kipps_api.md and OpenAPI "
            "/api/schema/ only document send-template endpoints."
        )

