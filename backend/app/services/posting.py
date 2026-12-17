"""
ERP write-back: post an approved invoice to the customer's ERP through a connector, then
record the payment we now expect to see leave the bank.

Why it is built this way:
  * Idempotency. The key is derived from the invoice id, so every attempt for the same
    invoice (automatic retries now, a manual retry tomorrow) sends the same key. If the
    ERP recorded the document but the response was lost, the next attempt gets the
    original document back instead of booking the invoice twice.
  * Retries only where they can help. Transient errors (timeouts, 503s) are retried with
    exponential backoff, up to `erp_max_attempts`. Business rejections are not retried;
    the invoice goes to `post_failed` for a person to look at.
  * Every attempt is audited, successful or not, with the error the ERP gave.
  * The decision and the posting are separate steps. A reviewer's approval stands even if
    the ERP is down; the invoice then sits in `post_failed` and can be retried.
  * Unlike the rest of the pipeline, this service commits, because it talks to an external
    system and must never hold a database transaction open across a network call (locks
    held for the length of an ERP timeout). The pending posting is committed before the
    first call, and each attempt's outcome is committed with its audit entry as it happens,
    so a crash mid-retry still leaves an accurate record and a postable invoice. If our
    commit fails after the ERP accepted the document, the next attempt replays it through
    the idempotency key rather than duplicating it.
"""
import time
from datetime import datetime, timedelta
from typing import Callable, Optional

from sqlalchemy.orm import Session

from app.connectors.erp import ErpConnector, ErpError, ErpInvoiceRequest
from app.models.models import ErpPosting, ExpectedPayment, Invoice, PurchaseOrder, Tenant
from app.services.audit import invoice_snapshot, log_event
from app.services.matching import get_config, parse_date

POSTABLE_STATUSES = {"approved", "post_failed"}


class PostingNotAllowed(Exception):
    pass


def idempotency_key(invoice: Invoice) -> str:
    return f"ap-invoice-{invoice.id}"


def posting_summary(posting: Optional[ErpPosting]) -> Optional[dict]:
    if posting is None:
        return None
    return {
        "status": posting.status, "connector": posting.connector,
        "erp_document_id": posting.erp_document_id, "attempts": posting.attempts,
        "last_error": posting.last_error, "idempotency_key": posting.idempotency_key,
        "posted_at": posting.posted_at.isoformat() if posting.posted_at else None,
    }


def payment_summary(payment: Optional[ExpectedPayment]) -> Optional[dict]:
    if payment is None:
        return None
    return {
        "id": payment.id, "amount": payment.amount, "status": payment.status,
        "expected_date": payment.expected_date.date().isoformat() if payment.expected_date else None,
    }


def _build_request(db: Session, invoice: Invoice, key: str) -> ErpInvoiceRequest:
    po = (db.query(PurchaseOrder).filter(PurchaseOrder.id == invoice.matched_po_id).first()
          if invoice.matched_po_id else None)
    return ErpInvoiceRequest(
        tenant_id=invoice.tenant_id, idempotency_key=key, source_invoice_id=invoice.id,
        vendor_name=invoice.extracted_vendor or "", amount=invoice.extracted_total,
        invoice_date=invoice.extracted_date, po_number=po.po_number if po else None)


def _create_expected_payment(db: Session, invoice: Invoice, cfg: dict) -> ExpectedPayment:
    existing = db.query(ExpectedPayment).filter(ExpectedPayment.invoice_id == invoice.id).first()
    if existing:
        return existing
    po = (db.query(PurchaseOrder).filter(PurchaseOrder.id == invoice.matched_po_id).first()
          if invoice.matched_po_id else None)
    invoice_date = parse_date(invoice.extracted_date)
    base = datetime.combine(invoice_date, datetime.min.time()) if invoice_date else datetime.utcnow()
    payment = ExpectedPayment(
        tenant_id=invoice.tenant_id, invoice_id=invoice.id,
        vendor_id=po.vendor_id if po else None, amount=invoice.extracted_total,
        expected_date=base + timedelta(days=int(cfg["payment_terms_days"])), status="expected")
    db.add(payment)
    db.flush()
    return payment


def post_invoice(db: Session, invoice: Invoice, tenant: Tenant, connector: ErpConnector, *,
                 actor: str = "system", sleep: Callable[[float], None] = time.sleep) -> ErpPosting:
    """Post `invoice` to the ERP, retrying transient failures. Returns the ErpPosting row.
    Re-posting an invoice that is already posted is a no-op that returns the same row."""
    posting = db.query(ErpPosting).filter(ErpPosting.invoice_id == invoice.id).first()
    if posting is not None and posting.status == "posted":
        return posting
    if invoice.status not in POSTABLE_STATUSES:
        raise PostingNotAllowed(f"Only approved invoices can be posted (this one is '{invoice.status}').")

    cfg = get_config(tenant.config)
    if posting is None:
        posting = ErpPosting(tenant_id=tenant.id, invoice_id=invoice.id, connector=connector.name,
                             idempotency_key=idempotency_key(invoice), status="pending", attempts=0)
        db.add(posting)
        db.flush()

    request = _build_request(db, invoice, posting.idempotency_key)
    db.commit()  # the approval and the pending posting are on record before we call out
    backoff = float(cfg["erp_retry_backoff_seconds"])
    max_attempts = max(1, int(cfg["erp_max_attempts"]))

    for n in range(max_attempts):
        if n > 0:
            sleep(backoff * 2 ** (n - 1))
        posting.attempts = (posting.attempts or 0) + 1
        attempt = posting.attempts
        db.commit()  # no transaction is held open while the ERP call is in flight
        try:
            result = connector.post_invoice(request)
        except Exception as e:  # noqa: BLE001  anything a connector raises is recorded
            retryable = isinstance(e, ErpError) and e.retryable
            error = str(e) if isinstance(e, ErpError) else f"Unexpected connector error: {e!r}"
            posting.last_error = error
            log_event(db, tenant_id=tenant.id, actor=actor, action="erp_post_attempt_failed",
                      entity_type="invoice", entity_id=invoice.id,
                      after={"attempt": attempt, "connector": connector.name,
                             "error": error, "retryable": retryable,
                             "idempotency_key": posting.idempotency_key})
            db.commit()
            if not retryable:
                break
            continue

        before = invoice_snapshot(invoice)
        posting.status = "posted"
        posting.erp_document_id = result.document_id
        posting.posted_at = datetime.utcnow()
        posting.last_error = None
        invoice.status = "posted"
        payment = _create_expected_payment(db, invoice, cfg)
        log_event(db, tenant_id=tenant.id, actor=actor, action="erp_posted",
                  entity_type="invoice", entity_id=invoice.id, before=before,
                  after={**invoice_snapshot(invoice), "erp_document_id": result.document_id,
                         "attempt": posting.attempts, "replayed": result.replayed,
                         "connector": connector.name, "idempotency_key": posting.idempotency_key,
                         "expected_payment": payment_summary(payment)})
        db.commit()
        return posting

    before = invoice_snapshot(invoice)
    posting.status = "failed"
    invoice.status = "post_failed"
    log_event(db, tenant_id=tenant.id, actor=actor, action="erp_post_failed",
              entity_type="invoice", entity_id=invoice.id, before=before,
              after={**invoice_snapshot(invoice), "attempts": posting.attempts,
                     "last_error": posting.last_error})
    db.commit()
    return posting
