import hashlib
import hmac
from typing import Mapping


class WebhookVerificationError(ValueError):
    pass


def verify_webhook_signature(
    *,
    enabled: bool,
    header_name: str,
    secret: str,
    headers: Mapping[str, str],
    raw_body: bytes,
) -> bool | None:
    """Verify webhook authenticity when explicitly enabled.

    OPEN RISK: Kipps outbound webhook signing is undocumented in docs/kipps_api.md
    and OpenAPI /api/schema/. Verification MUST remain OFF (enabled=False) until
    Kipps documents the exact header name and signing algorithm.

    Returns:
      - None when verification is disabled.
      - True when enabled and HMAC-SHA256 matches.
    Raises:
      - WebhookVerificationError when enabled and missing/invalid.
    """
    if not enabled:
        return None

    if not header_name or not secret:
        raise WebhookVerificationError(
            "Signature verification is enabled, but WEBHOOK_SIGNATURE_HEADER or WEBHOOK_SECRET is missing."
        )

    lower_headers = {k.lower(): v for k, v in headers.items()}
    provided = lower_headers.get(header_name.lower(), "").strip()
    if not provided:
        raise WebhookVerificationError(f"Missing signature header: {header_name}")

    if provided.lower().startswith("sha256="):
        provided = provided.split("=", 1)[1].strip()

    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, provided.lower()):
        raise WebhookVerificationError("Invalid webhook signature.")

    return True

