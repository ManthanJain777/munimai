"""Thin FastAPI API-Function router for Kipps.AI WhatsApp Agent (Phase 2a).

Scope of Phase 2a:
  - GET  /api/slots
  - POST /api/products/search
  - POST /api/quotes
  - POST /api/quotes/confirm

Rules:
  - Every route requires `X-MunimAI-Api-Key` (constant-time) + rate limiting.
  - Never sends outbound WhatsApp messages.
  - Never returns full phone numbers, secrets, stack traces, or DB errors.
  - Wraps existing `OrderService` and read-only `app.catalog` helpers.
"""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api_common import (
    api_response,
    customer_id_from_phone,
    log_crm_sync_failure,
    normalize_indian_phone,
    require_munimai_api_key,
    sanitize_order_dict,
    sanitize_quote_dict,
)
from app.catalog import get_quote_owner_id, list_open_slots, search_products
from app.orders import OrderService

router = APIRouter(prefix="/api", dependencies=[Depends(require_munimai_api_key)])


class ProductSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1, max_length=120)
    max_results: int = Field(default=5, ge=1, le=10, strict=False)


class QuoteItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str = Field(..., min_length=1, max_length=80)
    qty: int = Field(..., ge=1, le=500)


class CreateQuoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_phone: str = Field(..., min_length=10, max_length=25)
    items: list[QuoteItemInput] = Field(..., min_length=1, max_length=30)
    slot_id: str | None = Field(default=None, max_length=80)

    @field_validator("customer_phone")
    @classmethod
    def _validate_phone(cls, v: str) -> str:
        return normalize_indian_phone(v)


class CreateSingleQuoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_phone: str = Field(..., min_length=10, max_length=25)
    sku: str = Field(..., min_length=1, max_length=80)
    qty: int = Field(..., ge=1, le=500)
    slot_id: str | None = Field(default=None, max_length=80)

    @field_validator("customer_phone")
    @classmethod
    def _validate_phone(cls, v: str) -> str:
        return normalize_indian_phone(v)

    @field_validator("sku", mode="before")
    @classmethod
    def _strip_sku(cls, v: Any) -> Any:
        return v.strip() if isinstance(v, str) else v

    @field_validator("slot_id", mode="before")
    @classmethod
    def _empty_slot_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v.strip() if isinstance(v, str) else v


class ConfirmQuoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quote_id: str = Field(..., min_length=1, max_length=80)
    customer_phone: str = Field(..., min_length=10, max_length=25)
    slot_id: str | None = Field(default=None, max_length=80)
    idempotency_key: str | None = Field(default=None, max_length=120)

    @field_validator("customer_phone")
    @classmethod
    def _validate_phone(cls, v: str) -> str:
        return normalize_indian_phone(v)


def _get_db(request: Request) -> Any:
    db = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=api_response(
                ok=False,
                status_code="service_unavailable",
                message_for_customer="Service abhi unavailable hai. Thodi der baad try karein.",
                next_action="retry_later",
                error={"code": "db_unavailable", "message": "Database is not configured."},
            ),
        )
    return db


def _get_order_service(request: Request) -> OrderService:
    svc: OrderService | None = getattr(request.app.state, "order_service", None)
    if svc is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=api_response(
                ok=False,
                status_code="service_unavailable",
                message_for_customer="Order service abhi unavailable hai.",
                next_action="retry_later",
                error={"code": "service_unavailable", "message": "Order service is not initialized."},
            ),
        )
    return svc


@router.get("/slots")
def api_list_slots(request: Request) -> dict[str, Any]:
    """List only open delivery slots that still have remaining capacity."""
    db = _get_db(request)
    store_id = request.app.state.settings.store_id
    slots = list_open_slots(db, store_id=store_id)
    if not slots:
        return api_response(
            ok=True,
            status_code="slot_full",
            data={"slots": []},
            message_for_customer="Abhi koi delivery slot khali nahi hai.",
            next_action="record_lost_demand",
        )
    slot_labels = ", ".join(f"{s['label']} ({s['slot_id']})" for s in slots)
    return api_response(
        ok=True,
        status_code="available",
        data={"slots": slots},
        message_for_customer=f"Available delivery slots: {slot_labels}. Kaun sa slot chahiye?",
        next_action="ask_slot_preference",
    )


@router.post("/products/search")
def api_search_products(request: Request, body: ProductSearchRequest) -> dict[str, Any]:
    """Search store catalogue with Hinglish variants and cheaper alternatives."""
    db = _get_db(request)
    store_id = request.app.state.settings.store_id
    res = search_products(db, store_id=store_id, query=body.query, max_results=body.max_results)
    return api_response(
        ok=res["status"] not in {"not_found"},
        status_code=res["status"],
        data={
            "products": res["products"],
            "alternatives": res["alternatives"],
            "ambiguous": res["ambiguous"],
        },
        message_for_customer=res["message_for_customer"],
        next_action=res["next_action"],
    )


@router.post("/quotes")
def api_create_quote(request: Request, body: CreateQuoteRequest) -> dict[str, Any]:
    """Create a code-priced, expiring quote bound to the customer."""
    db = _get_db(request)
    svc = _get_order_service(request)
    store_id = request.app.state.settings.store_id
    customer_id = customer_id_from_phone(store_id, body.customer_phone)

    res = svc.create_quote(
        customer_id=customer_id,
        customer_phone=body.customer_phone,
        items_request=[{"sku": it.sku, "qty": it.qty} for it in body.items],
        slot_id=body.slot_id,
    )
    open_slots = list_open_slots(db, store_id=store_id)

    if res["status"] == "quoted" and res.get("quote"):
        q_out = sanitize_quote_dict(res["quote"])
        msg = (
            f"Quote {q_out['quote_id']} ready hai. Total: {q_out['total_rupees']}. "
            + (
                f"Slot: {q_out['slot_id']}. Confirm karne ke liye 'Haan' likhein."
                if q_out["slot_id"]
                else "Kripya delivery slot chun kar confirm karein."
            )
        )
        return api_response(
            ok=True,
            status_code="quote_created",
            data={"quote": q_out, "available_slots": open_slots},
            message_for_customer=msg,
            next_action="ask_confirmation" if q_out["slot_id"] else "ask_slot_preference",
        )

    changes = res.get("changes") or []
    primary_status = changes[0]["type"] if changes else res["status"]
    return api_response(
        ok=False,
        status_code=primary_status,
        data={"changes": changes, "available_slots": open_slots},
        message_for_customer=res.get("message", "Quote nahi ban saka."),
        next_action="offer_alternative_or_record_lost_demand",
        error={"code": primary_status, "message": res.get("message", "Cannot create quote.")},
    )


@router.post("/quotes/create-single")
def api_create_single_quote(request: Request, body: CreateSingleQuoteRequest) -> dict[str, Any]:
    """Flat-payload wrapper around POST /api/quotes for Kipps API Functions."""
    quote_req = CreateQuoteRequest(
        customer_phone=body.customer_phone,
        items=[QuoteItemInput(sku=body.sku, qty=body.qty)],
        slot_id=body.slot_id,
    )
    return api_create_quote(request, quote_req)


@router.post("/quotes/confirm")
def api_confirm_quote(request: Request, body: ConfirmQuoteRequest) -> dict[str, Any]:
    """Confirm a quote atomically inside one MongoDB transaction."""
    db = _get_db(request)
    svc = _get_order_service(request)
    store_id = request.app.state.settings.store_id
    customer_id = customer_id_from_phone(store_id, body.customer_phone)

    # Read-only ownership check BEFORE calling confirm_quote so foreign quotes
    # return `not_your_quote` without leaking ANY details of the other customer's quote.
    owner_customer_id = get_quote_owner_id(db, store_id=store_id, quote_id=body.quote_id)
    if owner_customer_id is None:
        return api_response(
            ok=False,
            status_code="quote_not_found",
            data={},
            message_for_customer="Yeh quote nahi mila. Kripya naya quote banwayein.",
            next_action="create_quote",
            error={"code": "quote_not_found", "message": "Quote not found for this store."},
        )
    if owner_customer_id != customer_id:
        return api_response(
            ok=False,
            status_code="not_your_quote",
            data={},
            message_for_customer="Yeh quote aapke number se linked nahi hai.",
            next_action="create_quote",
            error={"code": "not_your_quote", "message": "Quote belongs to a different customer."},
        )

    idem_key = (body.idempotency_key or "").strip() or f"api-confirm:{body.quote_id}:{customer_id}"

    # Capture CRM sync status ONLY for this request (never fails or rolls back order).
    crm_state: dict[str, str] = {"status": "skipped"}
    kipps_client = getattr(request.app.state, "kipps_client", None)

    def _run_confirm_with_crm() -> dict[str, Any]:
        res = svc.confirm_quote(
            customer_id=customer_id,
            quote_id=body.quote_id,
            idempotency_key=idem_key,
            slot_id=body.slot_id,
            require_slot=True,
            auto_requote=False,
        )
        if res.get("created") and res.get("order") and kipps_client is not None:
            order = res["order"]
            try:
                kipps_client.update_contact_stage(
                    phone_number=body.customer_phone,
                    stage="ordered",
                    extra_custom_fields={
                        "store_id": store_id,
                        "last_order_id": order["order_id"],
                    },
                )
                crm_state["status"] = "ok"
            except Exception as exc:
                log_crm_sync_failure(body.customer_phone, "ordered", exc)
                crm_state["status"] = "failed_non_blocking"
        return res

    res = _run_confirm_with_crm()
    svc_status = res["status"]

    if svc_status in {"confirmed", "duplicate_ignored"} and res.get("order"):
        order_out = sanitize_order_dict(res["order"])
        is_dup = svc_status == "duplicate_ignored"
        return api_response(
            ok=True,
            status_code="already_confirmed" if is_dup else "confirmed",
            data={
                "order": order_out,
                "crm_sync": "skipped" if is_dup else crm_state["status"],
            },
            message_for_customer=(
                f"Order {order_out['order_id']} pehle hi confirm ho chuka hai."
                if is_dup
                else f"Order {order_out['order_id']} confirm ho gaya! Total: {order_out['total_rupees']}."
            ),
            next_action="respond_to_customer",
        )

    if svc_status == "slot_required":
        slots = list_open_slots(db, store_id=store_id)
        return api_response(
            ok=False,
            status_code="slot_required",
            data={"available_slots": slots},
            message_for_customer=res.get("message", "Kripya delivery slot chunein."),
            next_action="ask_slot_preference",
            error={"code": "slot_required", "message": "A delivery slot_id is required to confirm."},
        )

    # price_changed, insufficient_stock, slot_full, quote_expired, item_unavailable
    extra: dict[str, Any] = {"changes": res.get("changes") or []}
    if svc_status == "slot_full":
        extra["available_slots"] = list_open_slots(db, store_id=store_id)
    return api_response(
        ok=False,
        status_code=svc_status,
        data=extra,
        message_for_customer=res.get("message", "Quote confirm nahi ho saka. Kripya naya quote lein."),
        next_action="create_quote" if svc_status in {"price_changed", "quote_expired"} else "ask_slot_preference" if svc_status == "slot_full" else "offer_alternative_or_record_lost_demand",
        error={"code": svc_status, "message": res.get("message", f"Confirmation failed: {svc_status}")},
    )

