"""
Reconciliation pipeline: the database side of bank reconciliation.

  import_statement     parse an uploaded CSV, skip rows already imported, store the rest
  run_reconciliation   suggest matches for unmatched outflows against expected payments
  confirm / reject     a reviewer's decision on a suggestion
  manual_match         a reviewer pairs a transaction and a payment the matcher missed

Like the review flow: nothing is confirmed automatically unless the tenant opts in
(`recon_auto_confirm_min_confidence`), every decision is audited with before/after state,
and confirming updates the bank transaction, the expected payment and the invoice together.
None of these functions commit; the route owns the transaction.
"""
import re
import uuid
from collections import Counter
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from app.models.models import (
    BankTransaction, ErpPosting, ExpectedPayment, Invoice, PurchaseOrder, ReconciliationMatch, Tenant,
)
from app.services.audit import invoice_snapshot, log_event
from app.services.bank_csv import parse_statement
from app.services.matching import get_config
from app.services.reconciliation import DEFAULT_RECON_CONFIG, is_overdue, suggest_matches


class ReconcileError(Exception):
    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


def recon_config(tenant: Tenant) -> dict:
    return {**DEFAULT_RECON_CONFIG, **get_config(tenant.config)}


def _dedupe_key(txn_date: datetime, amount: float, description: str, reference: str) -> tuple:
    text = re.sub(r"[^A-Z0-9]", "", f"{description}{reference}".upper())
    return (txn_date.date().isoformat(), round(amount, 2), text)


def import_statement(db: Session, tenant: Tenant, content: bytes, filename: str,
                     actor: str) -> dict:
    """Store new rows from a statement. Re-uploading the same file (or an overlapping
    statement period) does not duplicate rows: each identical row is imported only as many
    times as it appears beyond what is already stored, so two genuine same-day payments of
    the same amount still both count."""
    parsed = parse_statement(content, (tenant.config or {}).get("bank_csv") or {})
    if not parsed.transactions and parsed.errors and parsed.errors[0]["row"] == 0:
        raise ReconcileError(parsed.errors[0]["error"], status_code=422)

    existing = Counter(
        _dedupe_key(t.txn_date, t.amount, t.description_raw or "", t.reference_raw or "")
        for t in db.query(BankTransaction).filter(BankTransaction.tenant_id == tenant.id).all())
    seen = Counter()
    batch_id = f"stmt-{uuid.uuid4().hex[:8]}"
    inserted, duplicates = [], 0
    for t in parsed.transactions:
        key = _dedupe_key(t.txn_date, t.amount, t.description, t.reference)
        seen[key] += 1
        if seen[key] <= existing[key]:
            duplicates += 1
            continue
        row = BankTransaction(tenant_id=tenant.id, upload_batch_id=batch_id, txn_date=t.txn_date,
                              amount=t.amount, description_raw=t.description,
                              reference_raw=t.reference, status="unmatched", raw_row=t.raw)
        db.add(row)
        inserted.append(row)
    db.flush()

    summary = {"batch_id": batch_id, "filename": filename, "rows_read": parsed.rows_read,
               "inserted": len(inserted), "duplicates_skipped": duplicates,
               "errors": parsed.errors, "columns": parsed.columns}
    log_event(db, tenant_id=tenant.id, actor=actor, action="bank_statement_imported",
              entity_type="bank_statement", entity_id=batch_id, after=summary)
    return summary


def _payment_rows(db: Session, tenant: Tenant, statuses=("expected",)) -> list:
    rows = []
    q = (db.query(ExpectedPayment, Invoice)
         .join(Invoice, Invoice.id == ExpectedPayment.invoice_id)
         .filter(ExpectedPayment.tenant_id == tenant.id, ExpectedPayment.status.in_(statuses)))
    for p, inv in q.all():
        posting = db.query(ErpPosting).filter(ErpPosting.invoice_id == inv.id).first()
        po = (db.query(PurchaseOrder).filter(PurchaseOrder.id == inv.matched_po_id).first()
              if inv.matched_po_id else None)
        rows.append({"id": p.id, "invoice_id": inv.id, "amount": p.amount,
                     "expected_date": p.expected_date.date() if p.expected_date else None,
                     "status": p.status, "vendor_name": inv.extracted_vendor,
                     "po_number": po.po_number if po else None,
                     "erp_document_id": posting.erp_document_id if posting else None})
    return rows


def _txn_row(t: BankTransaction) -> dict:
    return {"id": t.id, "amount": t.amount, "date": t.txn_date.date(),
            "text": f"{t.description_raw or ''} {t.reference_raw or ''}".strip()}


def run_reconciliation(db: Session, tenant: Tenant, actor: str = "system") -> dict:
    cfg = recon_config(tenant)
    txns = db.query(BankTransaction).filter(BankTransaction.tenant_id == tenant.id,
                                            BankTransaction.status == "unmatched").all()
    pending_payment_ids = {m.expected_payment_id for m in db.query(ReconciliationMatch).filter(
        ReconciliationMatch.tenant_id == tenant.id, ReconciliationMatch.status == "suggested")}
    payments = [p for p in _payment_rows(db, tenant) if p["id"] not in pending_payment_ids]
    rejected = frozenset(
        (m.bank_transaction_id, m.expected_payment_id) for m in db.query(ReconciliationMatch).filter(
            ReconciliationMatch.tenant_id == tenant.id, ReconciliationMatch.status == "rejected"))

    by_id = {t.id: t for t in txns}
    created = auto_confirmed = 0
    for s in suggest_matches([_txn_row(t) for t in txns], payments, cfg, rejected):
        match = ReconciliationMatch(
            tenant_id=tenant.id, bank_transaction_id=s.transaction_id,
            expected_payment_id=s.payment_id, match_confidence=s.confidence,
            match_reason=s.reason, amount_difference=s.amount_difference,
            match_type="suggested", status="suggested")
        db.add(match)
        by_id[s.transaction_id].status = "suggested"
        db.flush()
        created += 1
        log_event(db, tenant_id=tenant.id, actor=actor, action="reconciliation_suggested",
                  entity_type="reconciliation_match", entity_id=match.id,
                  after={"confidence": s.confidence, "reason": s.reason, "ambiguous": s.ambiguous,
                         "bank_transaction_id": s.transaction_id, "expected_payment_id": s.payment_id})
        threshold = cfg.get("recon_auto_confirm_min_confidence")
        if threshold is not None and s.confidence >= threshold and not s.ambiguous:
            confirm_match(db, tenant, match, actor="system:auto-confirm",
                          reason=f"auto-confirmed: confidence {s.confidence:.2f} >= {threshold}")
            auto_confirmed += 1
    return {"suggestions_created": created, "auto_confirmed": auto_confirmed}


def _apply_confirmation(db: Session, tenant: Tenant, match: ReconciliationMatch,
                        txn: BankTransaction, payment: ExpectedPayment, actor: str,
                        reason: Optional[str]):
    inv = db.query(Invoice).filter(Invoice.id == payment.invoice_id).first()
    before = {"invoice": invoice_snapshot(inv), "payment_status": payment.status,
              "bank_transaction_status": txn.status}
    match.status = "confirmed"
    match.decision_reason = reason
    match.decided_at = datetime.utcnow()
    txn.status = "matched"
    payment.status = "matched"
    inv.status = "paid"
    log_event(db, tenant_id=tenant.id, actor=actor, action="payment_reconciled",
              entity_type="invoice", entity_id=inv.id, before=before,
              after={"invoice": invoice_snapshot(inv), "payment_status": payment.status,
                     "bank_transaction_status": txn.status, "match_type": match.match_type,
                     "confidence": match.match_confidence, "match_reason": match.match_reason,
                     "amount_difference": match.amount_difference, "decision_reason": reason,
                     "bank_line": {"date": txn.txn_date.date().isoformat(), "amount": txn.amount,
                                   "description": txn.description_raw,
                                   "reference": txn.reference_raw}})


def _load_pair(db: Session, tenant: Tenant, txn_id: str, payment_id: str):
    txn = db.query(BankTransaction).filter(BankTransaction.id == txn_id,
                                           BankTransaction.tenant_id == tenant.id).first()
    payment = db.query(ExpectedPayment).filter(ExpectedPayment.id == payment_id,
                                               ExpectedPayment.tenant_id == tenant.id).first()
    if txn is None or payment is None:
        raise ReconcileError("Bank transaction or expected payment not found", status_code=404)
    if txn.status == "matched":
        raise ReconcileError("This bank transaction is already matched.")
    if payment.status == "matched":
        raise ReconcileError("This expected payment is already matched to another transaction.")
    return txn, payment


def confirm_match(db: Session, tenant: Tenant, match: ReconciliationMatch, actor: str,
                  reason: Optional[str] = None):
    if match.status != "suggested":
        raise ReconcileError(f"This suggestion is already '{match.status}'.")
    txn, payment = _load_pair(db, tenant, match.bank_transaction_id, match.expected_payment_id)
    _apply_confirmation(db, tenant, match, txn, payment, actor, reason)


def reject_match(db: Session, tenant: Tenant, match: ReconciliationMatch, actor: str, reason: str):
    if match.status != "suggested":
        raise ReconcileError(f"This suggestion is already '{match.status}'.")
    if not reason:
        raise ReconcileError("A reason is required to reject a suggested match.", status_code=422)
    txn = db.query(BankTransaction).filter(BankTransaction.id == match.bank_transaction_id).first()
    match.status = "rejected"
    match.decision_reason = reason
    match.decided_at = datetime.utcnow()
    txn.status = "unmatched"  # back in the pool; this exact pairing will not be suggested again
    log_event(db, tenant_id=tenant.id, actor=actor, action="reconciliation_rejected",
              entity_type="reconciliation_match", entity_id=match.id,
              after={"reason": reason, "bank_transaction_id": txn.id,
                     "expected_payment_id": match.expected_payment_id})


def manual_match(db: Session, tenant: Tenant, txn_id: str, payment_id: str, actor: str,
                 reason: str) -> ReconciliationMatch:
    if not reason:
        raise ReconcileError("A reason is required for a manual match.", status_code=422)
    txn, payment = _load_pair(db, tenant, txn_id, payment_id)
    if txn.amount >= 0:
        raise ReconcileError("Only money leaving the account can settle a vendor payment.",
                             status_code=422)
    # any pending suggestion involving either side is superseded by the human's choice
    for m in db.query(ReconciliationMatch).filter(
            ReconciliationMatch.tenant_id == tenant.id, ReconciliationMatch.status == "suggested",
            (ReconciliationMatch.bank_transaction_id == txn.id)
            | (ReconciliationMatch.expected_payment_id == payment.id)).all():
        m.status = "rejected"
        m.decision_reason = "superseded by a manual match"
        m.decided_at = datetime.utcnow()
        other = db.query(BankTransaction).filter(BankTransaction.id == m.bank_transaction_id).first()
        if other and other.id != txn.id:
            other.status = "unmatched"
    match = ReconciliationMatch(
        tenant_id=tenant.id, bank_transaction_id=txn.id, expected_payment_id=payment.id,
        match_confidence=None, match_reason="matched by a reviewer",
        amount_difference=round(-txn.amount - payment.amount, 2), match_type="manual",
        status="suggested")
    db.add(match)
    db.flush()
    _apply_confirmation(db, tenant, match, txn, payment, actor, reason)
    return match


def reconciliation_view(db: Session, tenant: Tenant) -> dict:
    """Everything a reviewer needs: pending suggestions, unmatched bank lines, and payments
    still outstanding (overdue once past the date window, as of the latest bank date)."""
    cfg = recon_config(tenant)
    txns = {t.id: t for t in db.query(BankTransaction).filter(BankTransaction.tenant_id == tenant.id)}
    payments = {p["id"]: p for p in _payment_rows(db, tenant, statuses=("expected", "matched"))}
    as_of = max((t.txn_date.date() for t in txns.values()), default=datetime.utcnow().date())

    def txn_dict(t):
        return {"id": t.id, "date": t.txn_date.date().isoformat(), "amount": t.amount,
                "description": t.description_raw, "reference": t.reference_raw,
                "status": t.status, "batch_id": t.upload_batch_id}

    def pay_dict(p):
        return {"id": p["id"], "invoice_id": p["invoice_id"], "amount": p["amount"],
                "expected_date": p["expected_date"].isoformat() if p["expected_date"] else None,
                "vendor": p["vendor_name"], "po_number": p["po_number"],
                "erp_document_id": p["erp_document_id"], "status": p["status"],
                "overdue": p["status"] == "expected" and is_overdue(p["expected_date"], as_of, cfg)}

    matches = db.query(ReconciliationMatch).filter(ReconciliationMatch.tenant_id == tenant.id).all()
    suggestions = sorted(
        [{"id": m.id, "confidence": m.match_confidence, "reason": m.match_reason,
          "amount_difference": m.amount_difference, "ambiguous": "ambiguous" in (m.match_reason or ""),
          "transaction": txn_dict(txns[m.bank_transaction_id]),
          "payment": pay_dict(payments[m.expected_payment_id])}
         for m in matches if m.status == "suggested" and m.expected_payment_id in payments],
        key=lambda s: s["confidence"] or 0)  # least certain first: they need the most attention
    confirmed = [{"id": m.id, "match_type": m.match_type, "confidence": m.match_confidence,
                  "amount_difference": m.amount_difference, "decision_reason": m.decision_reason,
                  "transaction": txn_dict(txns[m.bank_transaction_id]),
                  "payment": pay_dict(payments[m.expected_payment_id])}
                 for m in matches if m.status == "confirmed" and m.expected_payment_id in payments]
    unmatched = sorted([txn_dict(t) for t in txns.values() if t.status == "unmatched"],
                       key=lambda t: t["date"])
    outstanding = sorted([pay_dict(p) for p in payments.values() if p["status"] == "expected"
                          and not any(s["payment"]["id"] == p["id"] for s in suggestions)],
                         key=lambda p: p["expected_date"] or "")
    return {
        "as_of": as_of.isoformat(),
        "summary": {"suggested": len(suggestions), "confirmed": len(confirmed),
                    "unmatched_transactions": len(unmatched),
                    "unmatched_outflows": sum(1 for t in unmatched if t["amount"] < 0),
                    "outstanding_payments": len(outstanding),
                    "overdue_payments": sum(1 for p in outstanding if p["overdue"])},
        "suggestions": suggestions, "confirmed": confirmed,
        "unmatched_transactions": unmatched, "outstanding_payments": outstanding,
    }
