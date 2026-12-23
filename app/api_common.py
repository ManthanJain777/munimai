"""Shared helpers for MunimAI Kipps API Function endpoints (Phase 2a).

Enforces:
  - Constant-time `X-MunimAI-Api-Key` verification with standard 401 body.
  - Strict Indian phone normalization to E.164 (`+91XXXXXXXXXX`).
  - Masked phone identifiers everywhere in responses and logs (never raw numbers).
  - Standard JSON response envelope across every `/api/*` endpoint.
"""

import hashlib
import hmac
import logging
import re
from typing import Any

from fastapi import HTTPException, Request, status

from app.dashboard import format_rupees, mask_phone
from app.security import SlidingWindowRateLimiter, sanitize_error_text

logger = logging.getLogger("munimai.api")

API_KEY_HEADER = "X-MunimAI-Api-Key"

_INDIAN_E164_RE = re.compile(r"^\+91[6-9]\d{9}$")


def normalize_indian_phone(raw_phone: str) -> str:
    """Accept common Indian formats (10-digit, +91, 91, 0-prefix, spaces/dashes).

    Returns canonical E.164 `+91XXXXXXXXXX` or raises ValueError.
    """
    if not isinstance(raw_phone, str) or not raw_phone.strip():
        raise ValueError("Invalid phone number: must be a non-empty Indian mobile number.")

    stripped = raw_phone.strip()
    if re.search(r"[A-Za-z]", stripped):
        raise ValueError("Invalid phone number: letters are not allowed.")

    digits = re.sub(r"[\s\-\(\)\.\+]+", "", stripped)
    if not digits.isdigit():
        raise ValueError("Invalid phone number format.")

    if len(digits) == 10:
        e164 = f"+91{digits}"
    elif len(digits) == 11 and digits.startswith("0"):
        e164 = f"+91{digits[1:]}"
    elif len(digits) == 12 and digits.startswith("91"):
        e164 = f"+{digits}"
    else:
        raise ValueError(
            "Invalid Indian phone number. Use 10 digits, 0-prefixed, or +91 format."
        )

    if not _INDIAN_E164_RE.match(e164):
        raise ValueError("Invalid Indian mobile number (must start with 6-9).")
    return e164


def customer_id_from_phone(store_id: str, e164_phone: str) -> str:
    """Derive a stable, non-PII per-store customer_id from E.164 phone."""
    digest = hashlib.sha256(f"{store_id}:{e164_phone}".encode("utf-8")).hexdigest()[:16]
    return f"cust-{digest}"


def api_response(
    *,
    ok: bool,
    status_code: str,
    data: dict[str, Any] | None = None,
    message_for_customer: str = "",
    next_action: str = "respond_to_customer",
    error: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "ok": ok,
        "status": status_code,
        "data": data if data is not None else {},
        "message_for_customer": message_for_customer,
        "next_action": next_action,
        "error": error,
    }


def unauthorized_payload() -> dict[str, Any]:
    return {
        "ok": False,
        "error": {
            "code": "unauthorized",
            "message": "Invalid or missing API key.",
        },
    }


def check_rate_limit(request: Request, limiter: SlidingWindowRateLimiter) -> None:
    client_ip = request.client.host if request.client else "unknown"
    allowed, retry_after = limiter.allow(client_ip)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=api_response(
                ok=False,
                status_code="rate_limited",
                data={},
                message_for_customer="Thodi der baad dobara try karein.",
                next_action="retry_later",
                error={"code": "rate_limited", "message": "Rate limit exceeded. Try again later."},
            ),
            headers={"Retry-After": str(retry_after)},
        )


def require_munimai_api_key(request: Request) -> None:
    """Verify `X-MunimAI-Api-Key` with constant-time comparison + rate limit."""
    limiter: SlidingWindowRateLimiter | None = getattr(request.app.state, "api_limiter", None)
    if limiter is not None:
        check_rate_limit(request, limiter)

    expected = (request.app.state.settings.munimai_api_key or "").strip()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=unauthorized_payload(),
        )

    provided = (request.headers.get(API_KEY_HEADER) or "").strip()
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=unauthorized_payload(),
        )


def sanitize_quote_dict(quote: dict[str, Any]) -> dict[str, Any]:
    """Return a JSON-safe quote dict with masked phone and rupee strings."""
    items_out = [
        {
            "sku": it["sku"],
            "name": it["name"],
            "qty": int(it["qty"]),
            "unit_price_paise": int(it["unit_price_paise"]),
            "unit_price_rupees": format_rupees(int(it["unit_price_paise"])),
            "line_total_paise": int(it["line_total_paise"]),
            "line_total_rupees": format_rupees(int(it["line_total_paise"])),
        }
        for it in quote.get("items") or []
    ]
    expires_at = quote.get("expires_at")
    return {
        "quote_id": quote["quote_id"],
        "customer_id": quote["customer_id"],
        "customer_ref": mask_phone(quote.get("customer_phone")),
        "items": items_out,
        "slot_id": quote.get("slot_id"),
        "subtotal_paise": int(quote.get("subtotal_paise", 0)),
        "discount_paise": int(quote.get("discount_paise", 0)),
        "total_paise": int(quote.get("total_paise", 0)),
        "total_rupees": format_rupees(int(quote.get("total_paise", 0))),
        "status": quote.get("status"),
        "expires_at": expires_at.isoformat() if hasattr(expires_at, "isoformat") else str(expires_at),
    }


def sanitize_order_dict(order: dict[str, Any]) -> dict[str, Any]:
    """Return a JSON-safe order dict with masked phone and rupee strings."""
    items_out = [
        {
            "sku": it["sku"],
            "name": it["name"],
            "qty": int(it["qty"]),
            "unit_price_paise": int(it["unit_price_paise"]),
            "unit_price_rupees": format_rupees(int(it["unit_price_paise"])),
            "line_total_paise": int(it["line_total_paise"]),
            "line_total_rupees": format_rupees(int(it["line_total_paise"])),
        }
        for it in order.get("items") or []
    ]
    confirmed_at = order.get("confirmed_at")
    return {
        "order_id": order["order_id"],
        "quote_id": order["quote_id"],
        "customer_id": order["customer_id"],
        "customer_ref": mask_phone(order.get("customer_phone")),
        "items": items_out,
        "slot_id": order.get("slot_id"),
        "total_paise": int(order.get("total_paise", 0)),
        "total_rupees": format_rupees(int(order.get("total_paise", 0))),
        "status": order.get("status"),
        "confirmed_at": (
            confirmed_at.isoformat() if hasattr(confirmed_at, "isoformat") else str(confirmed_at)
        ),
    }


def log_crm_sync_failure(phone: str, stage: str, exc: Exception) -> None:
    """Log Kipps CRM sync error safely with masked phone and scrubbed error text."""
    logger.warning(
        "crm_sync_failed stage=%s customer=%s error=%s",
        stage,
        mask_phone(phone),
        sanitize_error_text(f"{type(exc).__name__}: {exc}"),
    )

