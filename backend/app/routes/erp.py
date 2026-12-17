"""
ERP write-back API.

  POST /erp/invoices/{id}/post   post (or retry) an approved / post_failed invoice;
                                 an already-posted invoice returns its existing posting
  GET  /erp/postings             our record of every posting and its attempts
  GET  /erp/expected-payments    payments we expect to see on the bank statement (Milestone 5)
  GET  /erp/mock/documents       the mock ERP's own ledger, to show that retries and
                                 replays never created a duplicate document
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.connectors.registry import ConnectorFactory, get_erp_connector_factory
from app.database import get_db
from app.models.models import ErpPosting, ExpectedPayment, Invoice, MockErpDocument
from app.services.matching import get_config
from app.services.posting import PostingNotAllowed, payment_summary, post_invoice, posting_summary
from app.services.tenancy import get_demo_tenant

router = APIRouter()


class PostRequest(BaseModel):
    reviewer: str = "demo-reviewer"


@router.post("/invoices/{invoice_id}/post")
def post_to_erp(invoice_id: str, body: Optional[PostRequest] = None, db: Session = Depends(get_db),
                erp_factory: ConnectorFactory = Depends(get_erp_connector_factory)):
    tenant = get_demo_tenant(db)
    inv = db.query(Invoice).filter(Invoice.id == invoice_id, Invoice.tenant_id == tenant.id).first()
    if inv is None:
        raise HTTPException(status_code=404, detail="Invoice not found")
    already_posted = inv.status == "posted"
    try:
        posting = post_invoice(db, inv, tenant, erp_factory(get_config(tenant.config)),
                               actor=f"reviewer:{(body or PostRequest()).reviewer}")
    except PostingNotAllowed as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"invoice_id": inv.id, "status": inv.status, "already_posted": already_posted,
            "erp": posting_summary(posting)}


@router.get("/postings")
def list_postings(status: Optional[str] = Query(None), db: Session = Depends(get_db)):
    tenant = get_demo_tenant(db)
    q = db.query(ErpPosting).filter(ErpPosting.tenant_id == tenant.id)
    if status:
        q = q.filter(ErpPosting.status == status)
    rows = q.order_by(ErpPosting.created_at.desc()).all()
    return {"count": len(rows),
            "items": [{"invoice_id": p.invoice_id, **posting_summary(p)} for p in rows]}


@router.get("/expected-payments")
def list_expected_payments(db: Session = Depends(get_db)):
    tenant = get_demo_tenant(db)
    rows = (db.query(ExpectedPayment).filter(ExpectedPayment.tenant_id == tenant.id)
            .order_by(ExpectedPayment.expected_date).all())
    return {"count": len(rows),
            "items": [{"invoice_id": p.invoice_id, **payment_summary(p)} for p in rows]}


@router.get("/mock/documents")
def mock_erp_ledger(db: Session = Depends(get_db)):
    tenant = get_demo_tenant(db)
    rows = (db.query(MockErpDocument).filter(MockErpDocument.tenant_id == tenant.id)
            .order_by(MockErpDocument.document_number).all())
    return {"count": len(rows), "items": [
        {"document_number": d.document_number, "vendor": d.vendor_name, "amount": d.amount,
         "invoice_date": d.invoice_date, "po_number": d.po_number,
         "source_invoice_id": d.source_invoice_id, "idempotency_key": d.idempotency_key,
         "created_at": d.created_at.isoformat() if d.created_at else None}
        for d in rows]}
