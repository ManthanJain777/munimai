from dataclasses import dataclass
import os
from dotenv import load_dotenv

load_dotenv()


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    mongodb_uri: str
    mongodb_db_name: str
    store_id: str
    kipps_api_base_url: str
    kipps_api_key: str
    kipps_auth_scheme: str
    webhook_verify_signature: bool
    webhook_signature_header: str
    webhook_secret: str
    munimai_api_key: str = ""
    sniffer_enabled: bool = False
    owner_phone: str = ""
    dashboard_username: str = "owner"
    dashboard_password: str = ""


def get_settings() -> Settings:
    return Settings(
        mongodb_uri=os.getenv("MONGODB_URI", "").strip(),
        mongodb_db_name=os.getenv("MONGODB_DB_NAME", "munimai").strip() or "munimai",
        store_id=os.getenv("STORE_ID", "sharma-kirana-demo-001").strip() or "sharma-kirana-demo-001",
        kipps_api_base_url=(
            os.getenv("KIPPS_API_BASE_URL", "https://backend.kipps.ai").strip().rstrip("/")
        ),
        kipps_api_key=os.getenv("KIPPS_API_KEY", "").strip(),
        kipps_auth_scheme=os.getenv("KIPPS_AUTH_SCHEME", "Api-Key").strip(),
        webhook_verify_signature=_parse_bool(os.getenv("WEBHOOK_VERIFY_SIGNATURE"), default=False),
        webhook_signature_header=os.getenv("WEBHOOK_SIGNATURE_HEADER", "").strip(),
        webhook_secret=os.getenv("WEBHOOK_SECRET", "").strip(),
        munimai_api_key=os.getenv("MUNIMAI_API_KEY", "").strip(),
        sniffer_enabled=_parse_bool(os.getenv("SNIFFER_ENABLED"), default=False),
        owner_phone=os.getenv("OWNER_PHONE", "").strip(),
        dashboard_username=os.getenv("DASHBOARD_USERNAME", "owner").strip() or "owner",
        dashboard_password=os.getenv("DASHBOARD_PASSWORD", "").strip(),
    )

