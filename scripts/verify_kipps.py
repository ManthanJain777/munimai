"""Verify documented Kipps API endpoints (Contacts, Tags, WhatsApp agents/templates).

Never prints KIPPS_API_KEY or secrets. Uses clearly labelled demo data for the
contact/tag upsert proof (Hard Rule 10).
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx
from app.config import get_settings
from app.dashboard import mask_phone
from app.kipps_client import KippsClient

DEMO_PHONE = "+919999900001"
DEMO_TAG = "munimai-demo-probe"


def detect_auth_scheme(base_url: str, api_key: str) -> str | None:
    """Try common Authorization header formats against documented GET /api/v1/contacts/tags/."""
    for scheme in ("Api-Key", "Bearer", "Token", ""):
        header_val = f"{scheme} {api_key}".strip() if scheme else api_key
        resp = httpx.get(
            f"{base_url}/api/v1/contacts/tags/",
            headers={"Authorization": header_val, "Accept": "application/json"},
            timeout=15.0,
        )
        print(f"Auth probe scheme={scheme!r}: HTTP {resp.status_code}")
        if resp.status_code == 200:
            return scheme
    return None


def main() -> int:
    cfg = get_settings()
    if not cfg.kipps_api_key:
        print("ERROR: KIPPS_API_KEY is missing from environment.")
        return 1

    print(f"Base URL: {cfg.kipps_api_base_url}")
    print(f"Store ID: {cfg.store_id}")

    scheme = detect_auth_scheme(cfg.kipps_api_base_url, cfg.kipps_api_key)
    if scheme is None:
        print("ERROR: None of the tested Authorization formats returned 200.")
        return 1
    print(f"Working auth scheme: {scheme!r}")

    with KippsClient(
        base_url=cfg.kipps_api_base_url,
        api_key=cfg.kipps_api_key,
        auth_scheme=scheme,
    ) as client:
        # 1. Existing tags
        tags = client.list_tags()
        print(f"\nExisting tags count: {len(tags)}")

        # 2. Ensure demo tag
        tag_action, tag_obj = client.ensure_tag(DEMO_TAG)
        print(f"Tag {DEMO_TAG!r}: {tag_action} (id={tag_obj.get('id')})")

        # 3. Existing contacts count
        contacts_page = client.list_contacts(page=1, page_size=5)
        print(f"Existing contacts count: {contacts_page.get('count')}")

        # 4. Upsert clearly labelled demo contact and attach demo tag
        upsert_res = client.upsert_contact_with_tag(
            phone_number=DEMO_PHONE,
            country_code="+91",
            national_number="9999900001",
            first_name="Demo",
            last_name="MunimAI Probe",
            tag_name=DEMO_TAG,
            source="MANUAL",
            custom_fields={"demo_data": True, "store_id": cfg.store_id},
        )
        c = upsert_res["contact"]
        tag_names = [t.get("name") for t in c.get("tags", []) if isinstance(t, dict)]
        print(
            f"Contact upsert: action={upsert_res['action']}, id={c.get('id')}, "
            f"phone={mask_phone(c.get('phone_number'))}, tags={tag_names}"
        )

        # 5. List WhatsApp agents and templates (read-only discovery)
        try:
            agents = client.list_whatsapp_agents()
            print(f"\nWhatsApp agents count: {len(agents)}")
            print(json.dumps(agents, indent=2))
        except httpx.HTTPStatusError as exc:
            print(f"\nWhatsApp agents failed: HTTP {exc.response.status_code} {exc.response.text[:300]}")
            agents = []

        try:
            templates = client.list_whatsapp_templates()
            print(f"\nWhatsApp templates (no agent_uuid) count: {len(templates)}")
            print(json.dumps(templates[:10], indent=2))
        except httpx.HTTPStatusError as exc:
            print(f"\nWhatsApp templates failed: HTTP {exc.response.status_code} {exc.response.text[:300]}")

        for ag in agents[:3]:
            ag_id = ag.get("id")
            if not ag_id:
                continue
            try:
                ag_tpls = client.list_whatsapp_templates(agent_uuid=ag_id)
                print(f"\nTemplates for agent {ag.get('name')!r} ({ag_id}): {len(ag_tpls)}")
                print(json.dumps(ag_tpls[:10], indent=2))
                for tpl in ag_tpls[:3]:
                    tpl_name = tpl.get("name") or tpl.get("id")
                    if tpl_name:
                        try:
                            fields = client.get_whatsapp_template_fields(
                                template_id=tpl_name,
                                agent_uuid=ag_id,
                            )
                            print(f"  Fields for {tpl_name!r}: {json.dumps(fields)}")
                        except httpx.HTTPStatusError as fexc:
                            print(
                                f"  Fields for {tpl_name!r} failed: HTTP {fexc.response.status_code}"
                            )
            except httpx.HTTPStatusError as exc:
                print(
                    f"\nTemplates for agent {ag_id} failed: HTTP {exc.response.status_code} "
                    f"{exc.response.text[:200]}"
                )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

