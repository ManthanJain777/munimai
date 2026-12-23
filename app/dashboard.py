"""Password-protected MunimAI Dashboard data builder & HTML renderer.

All numbers are computed in code from MongoDB scoped by `store_id`.
Phone numbers are ALWAYS masked before leaving this module.
"""

from datetime import datetime
import html
import re
from typing import Any


def mask_phone(phone: str | None) -> str:
    """Mask middle digits of a phone number while keeping country hint + last 4."""
    if not phone:
        return "—"
    raw = str(phone).strip()
    digits = re.sub(r"\D+", "", raw)
    if len(digits) <= 4:
        return "****"
    last4 = digits[-4:]
    if raw.startswith("+") and len(digits) >= 11:
        prefix = f"+{digits[:2]}"
        hidden = max(4, len(digits) - 6)
        return f"{prefix}{'*' * hidden}{last4}"
    hidden = max(4, len(digits) - 4)
    return f"{'*' * hidden}{last4}"


def format_rupees(paise: int) -> str:
    val = int(paise)
    rupees = val // 100
    rem = abs(val) % 100
    return f"Rs {rupees}" if rem == 0 else f"Rs {rupees}.{rem:02d}"


def _iso(dt: Any) -> str:
    if isinstance(dt, datetime):
        return dt.isoformat()
    return str(dt) if dt is not None else ""


def build_dashboard_snapshot(db: Any, *, store_id: str, timeline_limit: int = 30) -> dict[str, Any]:
    """Compute all dashboard metrics strictly in code, scoped to `store_id`."""
    scoped = {"store_id": store_id}

    # 1. Funnel counts
    customers_total = db["customers"].count_documents(scoped)
    quotes_created = db["quotes"].count_documents(scoped)
    orders_confirmed = db["orders"].count_documents(
        {"store_id": store_id, "status": {"$in": ["confirmed", "fulfilled"]}}
    )
    orders_fulfilled = db["orders"].count_documents({"store_id": store_id, "status": "fulfilled"})
    lost_demand_entries = db["lost_demand"].count_documents(scoped)
    won_back_entries = db["lost_demand"].count_documents(
        {
            "store_id": store_id,
            "status": "won_back",
            "recovered_order_id": {"$type": "string"},
        }
    )

    # 2. Recent orders (masked phone numbers)
    orders_raw = list(
        db["orders"].find(scoped, {"_id": 0}).sort("created_at", -1).limit(20)
    )
    orders = [
        {
            "order_id": o.get("order_id"),
            "quote_id": o.get("quote_id"),
            "customer_phone": mask_phone(o.get("customer_phone")),
            "item_count": len(o.get("items") or []),
            "total_paise": int(o.get("total_paise", 0)),
            "total_rupees": format_rupees(int(o.get("total_paise", 0))),
            "slot_id": o.get("slot_id") or "—",
            "status": o.get("status"),
            "confirmed_at": _iso(o.get("confirmed_at")),
            "is_demo": bool(o.get("is_demo", False)),
        }
        for o in orders_raw
    ]

    # 3. Lost value by reason
    reason_rows = list(
        db["lost_demand"].aggregate(
            [
                {"$match": scoped},
                {
                    "$group": {
                        "_id": "$reason",
                        "count": {"$sum": 1},
                        "total_qty": {"$sum": "$qty"},
                        "total_value_paise": {"$sum": "$value_paise"},
                    }
                },
                {"$sort": {"total_value_paise": -1}},
            ]
        )
    )
    lost_by_reason = [
        {
            "reason": r["_id"] or "other",
            "count": int(r["count"]),
            "total_qty": int(r["total_qty"]),
            "total_value_paise": int(r["total_value_paise"]),
            "total_value_rupees": format_rupees(int(r["total_value_paise"])),
        }
        for r in reason_rows
    ]
    total_lost_paise = sum(r["total_value_paise"] for r in lost_by_reason)

    # 4. Waiting demand per product (open + reserved)
    waiting_rows = list(
        db["lost_demand"].aggregate(
            [
                {"$match": {"store_id": store_id, "status": {"$in": ["open", "reserved"]}}},
                {
                    "$group": {
                        "_id": "$sku",
                        "product_name": {"$first": "$product_name"},
                        "waiting_count": {"$sum": 1},
                        "open_count": {
                            "$sum": {"$cond": [{"$eq": ["$status", "open"]}, 1, 0]}
                        },
                        "reserved_count": {
                            "$sum": {"$cond": [{"$eq": ["$status", "reserved"]}, 1, 0]}
                        },
                        "total_qty": {"$sum": "$qty"},
                        "total_value_paise": {"$sum": "$value_paise"},
                    }
                },
                {"$sort": {"total_value_paise": -1}},
            ]
        )
    )
    waiting_by_product = [
        {
            "sku": r["_id"] or "—",
            "product_name": r.get("product_name") or r["_id"] or "Unknown",
            "waiting_count": int(r["waiting_count"]),
            "open_count": int(r["open_count"]),
            "reserved_count": int(r["reserved_count"]),
            "total_qty": int(r["total_qty"]),
            "total_value_paise": int(r["total_value_paise"]),
            "total_value_rupees": format_rupees(int(r["total_value_paise"])),
        }
        for r in waiting_rows
    ]

    # 5. Recovered revenue (ONLY when order created from ledger entry)
    rec_rows = list(
        db["lost_demand"].aggregate(
            [
                {
                    "$match": {
                        "store_id": store_id,
                        "status": "won_back",
                        "recovered_order_id": {"$type": "string"},
                    }
                },
                {
                    "$group": {
                        "_id": None,
                        "count": {"$sum": 1},
                        "total_paise": {"$sum": "$recovered_value_paise"},
                    }
                },
            ]
        )
    )
    recovered_paise = int(rec_rows[0]["total_paise"]) if rec_rows else 0
    recovered_count = int(rec_rows[0]["count"]) if rec_rows else 0

    # 6. Automation timeline (masked phones)
    timeline: list[dict[str, Any]] = []
    for doc in db["followups"].find(scoped, {"_id": 0}).sort("updated_at", -1).limit(15):
        timeline.append(
            {
                "timestamp": _iso(doc.get("updated_at") or doc.get("created_at")),
                "kind": "followup",
                "summary": f"{doc.get('followup_type')} [{doc.get('status')}] via {doc.get('channel')}",
                "customer_phone": mask_phone(doc.get("customer_phone")),
                "ref_id": doc.get("followup_id"),
                "is_demo": bool(doc.get("is_demo", False)),
            }
        )
    for doc in db["reservations"].find(scoped, {"_id": 0}).sort("updated_at", -1).limit(15):
        timeline.append(
            {
                "timestamp": _iso(doc.get("updated_at") or doc.get("created_at")),
                "kind": "reservation",
                "summary": f"Hold {doc.get('resource_id')} x{doc.get('qty')} [{doc.get('status')}]",
                "customer_phone": mask_phone(doc.get("customer_phone")),
                "ref_id": doc.get("reservation_id"),
                "is_demo": bool(doc.get("is_demo", False)),
            }
        )
    for doc in db["approvals"].find(scoped, {"_id": 0}).sort("updated_at", -1).limit(15):
        timeline.append(
            {
                "timestamp": _iso(doc.get("updated_at") or doc.get("created_at")),
                "kind": "approval",
                "summary": f"Approval {doc.get('action_type')} {doc.get('order_or_quote_id')} [{doc.get('status')}]",
                "customer_phone": mask_phone(doc.get("customer_phone")),
                "ref_id": doc.get("approval_id"),
                "is_demo": bool(doc.get("is_demo", False)),
            }
        )
    for doc in db["events"].find(scoped, {"_id": 0}).sort("received_at", -1).limit(15):
        timeline.append(
            {
                "timestamp": _iso(doc.get("received_at")),
                "kind": "event",
                "summary": f"Event {doc.get('event_type')}",
                "customer_phone": mask_phone(doc.get("customer_phone")),
                "ref_id": doc.get("event_id"),
                "is_demo": bool(doc.get("is_demo", False)),
            }
        )
    timeline.sort(key=lambda x: x["timestamp"], reverse=True)
    timeline = timeline[:timeline_limit]

    has_demo = any(
        bool(d.get("is_demo"))
        for d in (orders + timeline)
    )

    return {
        "store_id": store_id,
        "demo_data_present": has_demo,
        "funnel": {
            "customers_total": customers_total,
            "quotes_created": quotes_created,
            "orders_confirmed": orders_confirmed,
            "orders_fulfilled": orders_fulfilled,
            "lost_demand_entries": lost_demand_entries,
            "won_back_entries": won_back_entries,
        },
        "summary": {
            "total_lost_value_paise": total_lost_paise,
            "total_lost_value_rupees": format_rupees(total_lost_paise),
            "recovered_orders_count": recovered_count,
            "recovered_revenue_paise": recovered_paise,
            "recovered_revenue_rupees": format_rupees(recovered_paise),
        },
        "orders": orders,
        "lost_by_reason": lost_by_reason,
        "waiting_by_product": waiting_by_product,
        "automation_timeline": timeline,
    }


def render_dashboard_html(snapshot: dict[str, Any]) -> str:
    """Render a self-contained HTML dashboard (no external CDN, all values escaped)."""
    e = html.escape
    f = snapshot["funnel"]
    s = snapshot["summary"]
    demo_badge = (
        '<span class="badge demo">DEMO DATA</span>' if snapshot["demo_data_present"] else ""
    )

    max_funnel = max(
        f["customers_total"],
        f["quotes_created"],
        f["orders_confirmed"],
        f["orders_fulfilled"],
        1,
    )

    def bar_row(label: str, val: int, color: str) -> str:
        pct = max(4, int((val / max_funnel) * 100)) if val else 0
        return (
            f'<div class="bar-row"><span class="bar-label">{e(label)}</span>'
            f'<div class="bar-track"><div class="bar-fill" style="width:{pct}%;background:{color}"></div></div>'
            f'<span class="bar-val">{val}</span></div>'
        )

    reason_rows = "".join(
        f"<tr><td>{e(r['reason'])}</td><td>{r['count']}</td><td>{r['total_qty']}</td>"
        f"<td>{e(r['total_value_rupees'])}</td></tr>"
        for r in snapshot["lost_by_reason"]
    ) or '<tr><td colspan="4" class="muted">No lost demand recorded yet.</td></tr>'

    waiting_rows = "".join(
        f"<tr><td>{e(r['product_name'])} <span class='muted'>({e(r['sku'])})</span></td>"
        f"<td>{r['open_count']}</td><td>{r['reserved_count']}</td>"
        f"<td>{r['total_qty']}</td><td>{e(r['total_value_rupees'])}</td></tr>"
        for r in snapshot["waiting_by_product"]
    ) or '<tr><td colspan="5" class="muted">No waiting customers.</td></tr>'

    order_rows = "".join(
        f"<tr><td>{e(str(o['order_id']))}</td><td>{e(o['customer_phone'])}</td>"
        f"<td>{o['item_count']}</td><td>{e(o['total_rupees'])}</td>"
        f"<td>{e(str(o['slot_id']))}</td><td><span class='pill'>{e(str(o['status']))}</span></td></tr>"
        for o in snapshot["orders"]
    ) or '<tr><td colspan="6" class="muted">No orders yet.</td></tr>'

    timeline_rows = "".join(
        f"<tr><td class='muted'>{e(t['timestamp'][:19].replace('T', ' '))}</td>"
        f"<td><span class='pill'>{e(t['kind'])}</span></td>"
        f"<td>{e(t['summary'])}</td><td>{e(t['customer_phone'])}</td>"
        f"<td class='muted'>{e(str(t['ref_id']))}</td></tr>"
        for t in snapshot["automation_timeline"]
    ) or '<tr><td colspan="5" class="muted">No automation events yet.</td></tr>'

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>MunimAI Dashboard — {e(snapshot['store_id'])}</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; margin: 0; background: #0f172a; color: #e2e8f0; }}
  .wrap {{ max-width: 1120px; margin: 0 auto; padding: 24px; }}
  header {{ display: flex; align-items: center; justify-content: space-between; margin-bottom: 20px; }}
  h1 {{ margin: 0; font-size: 22px; }}
  h2 {{ margin: 0 0 12px; font-size: 16px; color: #cbd5e1; }}
  .muted {{ color: #94a3b8; font-size: 13px; }}
  .badge {{ font-size: 11px; padding: 3px 8px; border-radius: 999px; font-weight: 600; }}
  .demo {{ background: #f59e0b22; color: #fbbf24; border: 1px solid #f59e0b66; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; margin-bottom: 20px; }}
  .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 16px; }}
  .kpi-val {{ font-size: 26px; font-weight: 700; margin-top: 6px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(460px, 1fr)); gap: 16px; margin-bottom: 16px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px 6px; border-bottom: 1px solid #334155; }}
  th {{ color: #94a3b8; font-weight: 600; }}
  .bar-row {{ display: grid; grid-template-columns: 140px 1fr 48px; align-items: center; gap: 10px; margin: 8px 0; font-size: 13px; }}
  .bar-track {{ background: #0f172a; border-radius: 999px; height: 10px; overflow: hidden; }}
  .bar-fill {{ height: 100%; border-radius: 999px; }}
  .bar-val {{ text-align: right; font-weight: 600; }}
  .pill {{ background: #334155; padding: 2px 8px; border-radius: 999px; font-size: 11px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>MunimAI Dashboard</h1>
      <div class="muted">Store: {e(snapshot['store_id'])} · Phone numbers masked</div>
    </div>
    {demo_badge}
  </header>

  <section class="kpis">
    <div class="card"><div class="muted">Recovered Revenue</div><div class="kpi-val" style="color:#4ade80">{e(s['recovered_revenue_rupees'])}</div><div class="muted">{s['recovered_orders_count']} won-back orders</div></div>
    <div class="card"><div class="muted">Total Lost Demand</div><div class="kpi-val" style="color:#f87171">{e(s['total_lost_value_rupees'])}</div><div class="muted">{f['lost_demand_entries']} entries</div></div>
    <div class="card"><div class="muted">Orders Confirmed</div><div class="kpi-val">{f['orders_confirmed']}</div><div class="muted">{f['orders_fulfilled']} fulfilled</div></div>
    <div class="card"><div class="muted">Quotes Created</div><div class="kpi-val">{f['quotes_created']}</div><div class="muted">{f['customers_total']} customers</div></div>
  </section>

  <section class="card" style="margin-bottom:16px">
    <h2>Sales Funnel</h2>
    {bar_row('Customers', f['customers_total'], '#60a5fa')}
    {bar_row('Quotes Created', f['quotes_created'], '#a78bfa')}
    {bar_row('Orders Confirmed', f['orders_confirmed'], '#34d399')}
    {bar_row('Orders Fulfilled', f['orders_fulfilled'], '#22c55e')}
  </section>

  <div class="grid">
    <section class="card">
      <h2>Lost Value by Reason</h2>
      <table><thead><tr><th>Reason</th><th>Count</th><th>Qty</th><th>Value</th></tr></thead><tbody>{reason_rows}</tbody></table>
    </section>
    <section class="card">
      <h2>Waiting Demand per Product</h2>
      <table><thead><tr><th>Product</th><th>Open</th><th>Held</th><th>Qty</th><th>Value</th></tr></thead><tbody>{waiting_rows}</tbody></table>
    </section>
  </div>

  <section class="card" style="margin-bottom:16px">
    <h2>Recent Orders</h2>
    <table><thead><tr><th>Order</th><th>Customer</th><th>Items</th><th>Total</th><th>Slot</th><th>Status</th></tr></thead><tbody>{order_rows}</tbody></table>
  </section>

  <section class="card">
    <h2>Automation Timeline</h2>
    <table><thead><tr><th>Time (UTC)</th><th>Type</th><th>Summary</th><th>Customer</th><th>Ref</th></tr></thead><tbody>{timeline_rows}</tbody></table>
  </section>
</div>
</body>
</html>"""

