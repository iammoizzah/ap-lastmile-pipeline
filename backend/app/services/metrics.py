"""
Outcome metrics, computed from the same rows the pipeline writes (nothing is counted
separately, so the dashboard cannot drift from the audit trail).

Rates are None, not 0, when there is nothing to divide by. The savings figure is an
estimate against published benchmarks and is deliberately conservative: see `_savings`.
"""
from collections import Counter
from statistics import mean, median
from typing import Optional

from sqlalchemy.orm import Session

from app.models.models import (
    AuditLog, ErpPosting, ExpectedPayment, Invoice, ReconciliationMatch, Tenant,
)
from app.services.matching import get_config, normalize_flags

REACHED_APPROVED = {"approved", "post_failed", "posted", "paid"}
REACHED_POSTED = {"posted", "paid"}


def _rate(part: int, whole: int) -> Optional[float]:
    return round(part / whole, 4) if whole else None


def _savings(invoices: list, routes: dict, changed: set, cfg: dict) -> dict:
    """Only invoices that were fast-tracked, posted, and left unchanged by the reviewer count
    as automated. Every other invoice is assumed to cost as much as manual processing."""
    qualifying = sum(1 for i in invoices if i.status in REACHED_POSTED
                     and routes.get(i.id) == "fast_track" and i.id not in changed)
    manual, automated = float(cfg["benchmark_manual_cost"]), float(cfg["benchmark_automated_cost"])
    return {"qualifying_invoices": qualifying, "manual_cost": manual, "automated_cost": automated,
            "currency": "USD", "estimated_saving": round(qualifying * (manual - automated), 2)}


def compute_metrics(db: Session, tenant: Tenant) -> dict:
    cfg = get_config(tenant.config)
    invoices = db.query(Invoice).filter(Invoice.tenant_id == tenant.id).all()
    postings = db.query(ErpPosting).filter(ErpPosting.tenant_id == tenant.id).all()
    payments = db.query(ExpectedPayment).filter(ExpectedPayment.tenant_id == tenant.id).all()
    matches = db.query(ReconciliationMatch).filter(ReconciliationMatch.tenant_id == tenant.id).all()
    events = (db.query(AuditLog)
              .filter(AuditLog.tenant_id == tenant.id, AuditLog.action.in_(
                  ["invoice_matched", "invoice_approve", "invoice_edit", "invoice_reject", "erp_posted"]))
              .order_by(AuditLog.created_at).all())

    # The route the system chose on arrival, before any human touched the invoice.
    routes = {e.entity_id: (e.after_state or {}).get("route") for e in events if e.action == "invoice_matched"}
    fast = sum(1 for r in routes.values() if r == "fast_track")

    decisions = {e.entity_id: e for e in events if e.action in ("invoice_approve", "invoice_edit", "invoice_reject")}
    kinds = Counter(e.action for e in decisions.values())
    overrides = sum(1 for e in decisions.values() if (e.after_state or {}).get("overrode_flags"))
    approvals = kinds["invoice_approve"] + kinds["invoice_edit"]
    changed = {i for i, e in decisions.items() if e.action != "invoice_approve"}
    fast_decided = [i for i in decisions if routes.get(i) == "fast_track"]

    status = Counter(i.status for i in invoices)
    by_id = {i.id: i for i in invoices}
    done = [p for p in postings if p.status == "posted"]
    seconds = [(p.posted_at - by_id[p.invoice_id].uploaded_at).total_seconds()
               for p in done if p.posted_at and p.invoice_id in by_id]
    replayed = sum(1 for e in events if e.action == "erp_posted" and (e.after_state or {}).get("replayed"))

    confidences = [i.extraction_confidence for i in invoices if i.extraction_confidence is not None]
    flags = Counter(f.code for i in invoices for f in normalize_flags(i.anomaly_flags))

    matched = [p for p in payments if p.status == "matched"]
    judged = [m for m in matches if m.match_type == "suggested" and m.status in ("confirmed", "rejected")]
    accepted = sum(1 for m in judged if m.status == "confirmed")

    return {
        "simulated_activity": bool((tenant.config or {}).get("demo")),
        "invoices": {
            "total": len(invoices), "by_status": dict(status),
            "average_extraction_confidence": round(mean(confidences), 3) if confidences else None,
            "stages": [
                {"stage": "Received", "count": len(invoices)},
                {"stage": "Approved", "count": sum(status[s] for s in REACHED_APPROVED)},
                {"stage": "Posted to ERP", "count": sum(status[s] for s in REACHED_POSTED)},
                {"stage": "Paid", "count": status["paid"]},
            ]},
        "routing": {"fast_track": fast, "review": len(routes) - fast,
                    "fast_track_rate": _rate(fast, len(routes)),
                    "fast_track_decided": len(fast_decided),
                    "fast_track_changed": sum(1 for i in fast_decided if i in changed)},
        "review": {"decided": len(decisions), "approved_unchanged": kinds["invoice_approve"],
                   "corrected": kinds["invoice_edit"], "rejected": kinds["invoice_reject"],
                   "human_override_rate": _rate(len(changed), len(decisions)),
                   "flag_overrides": overrides, "flag_override_rate": _rate(overrides, approvals)},
        "flags": [{"code": c, "count": n} for c, n in flags.most_common()],
        "erp": {"posted": len(done), "failed": sum(1 for p in postings if p.status == "failed"),
                "attempts": sum(p.attempts or 0 for p in postings),
                "posted_first_try": sum(1 for p in done if p.attempts == 1),
                "duplicates_prevented": replayed},
        "cycle_time": {"invoices": len(seconds),
                       "average_seconds": round(mean(seconds), 1) if seconds else None,
                       "median_seconds": round(median(seconds), 1) if seconds else None},
        "reconciliation": {
            "expected_payments": len(payments), "matched": len(matched),
            "match_rate": _rate(len(matched), len(payments)),
            "suggestions_decided": len(judged), "suggestions_accepted": accepted,
            "suggestion_acceptance_rate": _rate(accepted, len(judged)),
            "manual_matches": sum(1 for m in matches if m.match_type == "manual" and m.status == "confirmed")},
        "savings": _savings(invoices, routes, changed, cfg),
    }
