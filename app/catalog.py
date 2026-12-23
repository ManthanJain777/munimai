"""Thin, read-only catalogue & slot lookup helper (Phase 2a).

No order, quote, or inventory mutation logic lives here — strictly read queries
scoped by `store_id`.
"""

import re
from typing import Any

from app.dashboard import format_rupees

LOW_STOCK_THRESHOLD = 3

# Common Hinglish spelling synonyms expanded during query normalization.
HINGLISH_SYNONYMS: dict[str, set[str]] = {
    "atta": {"atta", "aata", "ata", "gehu", "wheat", "flour"},
    "rice": {"rice", "chawal", "chaval", "chawl", "basmati"},
    "oil": {"oil", "tel", "tail", "refined"},
    "salt": {"salt", "namak", "namk"},
    "sugar": {"sugar", "cheeni", "chini"},
    "dal": {"dal", "daal", "lentil"},
    "milk": {"milk", "doodh", "dudh"},
    "tea": {"tea", "chai", "patti"},
}

# Precomputed token -> canonical group lookup.
_TOKEN_TO_CANONICAL: dict[str, str] = {}
for _canon, _forms in HINGLISH_SYNONYMS.items():
    for _form in _forms:
        _TOKEN_TO_CANONICAL[_form] = _canon

_STOPWORDS = {
    "kg", "kilo", "g", "gm", "gram", "l", "ltr", "liter", "litre",
    "packet", "pkt", "pack", "bag", "bhej", "do", "de", "dena",
    "chahiye", "hai", "kya", "kitne", "ka", "ki", "ke", "bhai", "bhaiya",
    "me", "mein", "please", "pls",
}


def stock_tier(stock_qty: int, reserved_qty: int) -> str:
    """Return stock status WITHOUT leaking exact counts."""
    avail = int(stock_qty) - int(reserved_qty)
    if avail <= 0:
        return "out_of_stock"
    if avail <= LOW_STOCK_THRESHOLD:
        return "low_stock"
    return "available"


def _tokenize(text: str) -> list[str]:
    cleaned = re.sub(r"[^a-z0-9\s]+", " ", (text or "").lower())
    return [t for t in cleaned.split() if t and t not in _STOPWORDS]


def _expand_tokens(tokens: list[str]) -> set[str]:
    expanded: set[str] = set()
    for t in tokens:
        expanded.add(t)
        canon = _TOKEN_TO_CANONICAL.get(t)
        if canon:
            expanded.add(canon)
            expanded.update(HINGLISH_SYNONYMS[canon])
    return expanded


def _product_summary(doc: dict[str, Any]) -> dict[str, Any]:
    price_paise = int(doc["price_paise"])
    tier = stock_tier(int(doc.get("stock_qty", 0)), int(doc.get("reserved_qty", 0)))
    return {
        "sku": doc["sku"],
        "name": doc["name"],
        "brand": doc.get("brand"),
        "category": doc.get("category"),
        "pack_size": doc.get("pack_size"),
        "unit": doc.get("unit"),
        "price_paise": price_paise,
        "price_rupees": format_rupees(price_paise),
        "in_stock": tier != "out_of_stock",
        "stock_status": tier,
    }


def _find_cheaper_alternatives(
    primary: dict[str, Any],
    all_products: list[dict[str, Any]],
    *,
    limit: int = 3,
) -> list[dict[str, Any]]:
    cat = primary.get("category")
    if not cat:
        return []
    primary_price = int(primary["price_paise"])
    alts: list[dict[str, Any]] = []
    for doc in all_products:
        if doc["sku"] == primary["sku"]:
            continue
        if doc.get("category") != cat:
            continue
        tier = stock_tier(int(doc.get("stock_qty", 0)), int(doc.get("reserved_qty", 0)))
        if tier == "out_of_stock":
            continue
        alt_price = int(doc["price_paise"])
        if alt_price < primary_price:
            diff = primary_price - alt_price
            alts.append(
                {
                    **_product_summary(doc),
                    "price_diff_paise": diff,
                    "price_diff_rupees": format_rupees(diff),
                    "savings_note": f"{format_rupees(diff)} sasta",
                }
            )
    alts.sort(key=lambda x: x["price_paise"])
    return alts[:limit]


def _score_product(doc: dict[str, Any], raw_query: str, q_tokens: list[str], expanded: set[str]) -> int:
    sku_l = str(doc.get("sku", "")).lower()
    name_l = str(doc.get("name", "")).lower()
    brand_l = str(doc.get("brand", "")).lower()
    cat_l = str(doc.get("category", "")).lower()
    aliases = [str(a).lower() for a in (doc.get("aliases") or [])]

    q_clean = raw_query.strip().lower()
    score = 0
    if q_clean == sku_l:
        return 100
    if q_clean == name_l:
        return 95
    if q_clean in name_l:
        score += 30
    if brand_l and q_clean in brand_l:
        score += 25
    if any(q_clean == a for a in aliases):
        score += 40
    elif any(q_clean in a for a in aliases):
        score += 20

    doc_tokens = set(_tokenize(f"{name_l} {brand_l} {cat_l} {' '.join(aliases)}"))
    direct_overlap = len(set(q_tokens) & doc_tokens)
    score += direct_overlap * 15

    # Hinglish / synonym category match (e.g., "aata" -> category "atta").
    if cat_l and cat_l in expanded:
        score += 12
    # Extra weight when query contains brand token explicitly.
    if brand_l:
        brand_tokens = set(_tokenize(brand_l))
        if brand_tokens and (set(q_tokens) & brand_tokens):
            score += 20

    return score


def search_products(
    db: Any,
    *,
    store_id: str,
    query: str,
    max_results: int = 5,
) -> dict[str, Any]:
    """Read-only product search with Hinglish variants & cheaper alternatives."""
    raw_query = (query or "").strip()
    if not raw_query:
        return {
            "status": "no_match",
            "products": [],
            "alternatives": [],
            "ambiguous": False,
            "message_for_customer": "Kaun sa product dhoondh rahe hain?",
            "next_action": "ask_clarifying_question",
        }

    all_products = list(
        db["products"].find(
            {"store_id": store_id, "is_active": True},
            {"_id": 0},
        )
    )
    q_tokens = _tokenize(raw_query)
    if not q_tokens:
        q_tokens = [raw_query.lower()]
    expanded = _expand_tokens(q_tokens)

    scored: list[tuple[int, dict[str, Any]]] = []
    for doc in all_products:
        sc = _score_product(doc, raw_query, q_tokens, expanded)
        if sc > 0:
            scored.append((sc, doc))

    if not scored:
        return {
            "status": "not_found",
            "products": [],
            "alternatives": [],
            "ambiguous": False,
            "message_for_customer": f"'{raw_query}' humare store mein abhi nahi mila.",
            "next_action": "ask_clarifying_question",
        }

    scored.sort(key=lambda pair: (-pair[0], int(pair[1]["price_paise"]), pair[1]["name"]))
    top_score = scored[0][0]
    top_matches = [doc for sc, doc in scored if sc >= max(1, top_score - 5)]

    # Generic category-only query (e.g. "tel", "oil", "chawal", "rice") with no brand/SKU/size
    # is ambiguous whenever multiple active products belong to that category.
    q_canons = {_TOKEN_TO_CANONICAL.get(t) for t in q_tokens}
    if len(q_tokens) == 1 and None not in q_canons and len(q_canons) == 1:
        canon_cat = next(iter(q_canons))
        same_cat = [doc for _, doc in scored if doc.get("category") == canon_cat]
        if len(same_cat) > 1:
            top_matches = same_cat

    limited_docs = [doc for _, doc in scored[: max(1, min(int(max_results), 10))]]

    products_out = [_product_summary(d) for d in limited_docs]
    primary_doc = limited_docs[0]
    primary_out = products_out[0]
    cheaper_alts = _find_cheaper_alternatives(primary_doc, all_products, limit=3)

    # Multiple close matches (e.g. generic "oil" or "basmati") -> ask clarifying question.
    if len(top_matches) > 1:
        options = ", ".join(
            f"{_product_summary(d)['name']} ({_product_summary(d)['price_rupees']})"
            for d in top_matches[:3]
        )
        return {
            "status": "ambiguous",
            "products": products_out,
            "alternatives": cheaper_alts,
            "ambiguous": True,
            "message_for_customer": f"Aapka matlab kaun sa product hai: {options}?",
            "next_action": "ask_clarifying_question",
        }

    # Clear single primary match.
    if not primary_out["in_stock"]:
        if cheaper_alts:
            alt_text = ", ".join(
                f"{a['name']} ({a['price_rupees']}, {a['savings_note']})"
                for a in cheaper_alts
            )
            return {
                "status": "alternative_available",
                "products": products_out,
                "alternatives": cheaper_alts,
                "ambiguous": False,
                "message_for_customer": (
                    f"{primary_out['name']} abhi out of stock hai. "
                    f"Sasta option available hai: {alt_text}."
                ),
                "next_action": "offer_alternative_or_record_lost_demand",
            }
        # Also look for any in-stock same-category item (even higher priced, e.g. Basmati -> India Gate).
        same_cat_in_stock = [
            _product_summary(d)
            for d in all_products
            if d["sku"] != primary_doc["sku"]
            and d.get("category") == primary_doc.get("category")
            and stock_tier(int(d.get("stock_qty", 0)), int(d.get("reserved_qty", 0))) != "out_of_stock"
        ]
        same_cat_in_stock.sort(key=lambda x: x["price_paise"])
        if same_cat_in_stock:
            alt = same_cat_in_stock[0]
            diff = int(alt["price_paise"]) - int(primary_doc["price_paise"])
            alt["price_diff_paise"] = diff
            alt["price_diff_rupees"] = format_rupees(abs(diff))
            alt["savings_note"] = (
                f"{format_rupees(diff)} sasta" if diff < 0 else f"{format_rupees(abs(diff))} zyada"
            )
            return {
                "status": "alternative_available",
                "products": products_out,
                "alternatives": [alt],
                "ambiguous": False,
                "message_for_customer": (
                    f"{primary_out['name']} abhi out of stock hai. "
                    f"Iski jagah {alt['name']} ({alt['price_rupees']}) available hai."
                ),
                "next_action": "offer_alternative_or_record_lost_demand",
            }
        return {
            "status": "out_of_stock",
            "products": products_out,
            "alternatives": [],
            "ambiguous": False,
            "message_for_customer": (
                f"{primary_out['name']} abhi out of stock hai. "
                "Kya stock aane par aapko notify karein?"
            ),
            "next_action": "record_lost_demand",
        }

    # In stock — include cheaper in-stock alternatives if any exist.
    msg = f"{primary_out['name']} {primary_out['price_rupees']} mein available hai."
    if cheaper_alts:
        alt_txt = ", ".join(
            f"{a['name']} ({a['price_rupees']}, {a['savings_note']})"
            for a in cheaper_alts
        )
        msg += f" Sasta option: {alt_txt}."
    return {
        "status": "available",
        "products": products_out,
        "alternatives": cheaper_alts,
        "ambiguous": False,
        "message_for_customer": msg,
        "next_action": "create_quote",
    }


def list_open_slots(db: Any, *, store_id: str) -> list[dict[str, Any]]:
    """Return ONLY open delivery slots with remaining capacity > 0."""
    rows = list(
        db["slots"]
        .find(
            {
                "store_id": store_id,
                "status": "open",
                "$expr": {"$lt": ["$booked_count", "$capacity"]},
            },
            {"_id": 0},
        )
        .sort([("slot_date", 1), ("slot_id", 1)])
    )
    return [
        {
            "slot_id": s["slot_id"],
            "label": s.get("label") or s["slot_id"],
            "slot_date": s.get("slot_date"),
            "window": s.get("window"),
            "remaining_capacity": max(0, int(s["capacity"]) - int(s["booked_count"])),
        }
        for s in rows
    ]


def get_quote_owner_id(db: Any, *, store_id: str, quote_id: str) -> str | None:
    """Read-only ownership check returning ONLY `customer_id` (no quote details leaked)."""
    doc = db["quotes"].find_one(
        {"store_id": store_id, "quote_id": quote_id},
        {"_id": 0, "customer_id": 1},
    )
    return doc.get("customer_id") if doc else None


def get_reservation_owner_id(db: Any, *, store_id: str, reservation_id: str) -> str | None:
    """Read-only ownership check returning ONLY `customer_id` (no reservation details leaked)."""
    doc = db["reservations"].find_one(
        {"store_id": store_id, "reservation_id": reservation_id},
        {"_id": 0, "customer_id": 1},
    )
    return doc.get("customer_id") if doc else None

