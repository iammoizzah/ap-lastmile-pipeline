"""
Bank reconciliation API.

  POST /reconcile/statements                      upload a bank CSV; new rows are matched at once
  POST /reconcile/run                             re-run matching (e.g. after more invoices posted)
  GET  /reconcile                                 suggestions, confirmed matches, unmatched lines,
                                                  outstanding and overdue payments
  POST /reconcile/matches/{id}/decision           confirm or reject a suggestion
  POST /reconcile/transactions/{id}/match         manual match chosen by a reviewer
"""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.models import ReconciliationMatch
from app.services import reconcile_pipeline as rp
from app.services.demo import DEMO_MAX_STATEMENT_BYTES, demo_mode
from app.services.tenancy import get_demo_tenant

router = APIRouter()
MAX_STATEMENT_BYTES = 5 * 1024 * 1024


class MatchDecision(BaseModel):
    action: Literal["confirm", "reject"]
    reason: Optional[str] = None
    reviewer: str = "demo-reviewer"


class ManualMatch(BaseModel):
    expected_payment_id: str
    reason: str
    reviewer: str = "demo-reviewer"


def _fail(e: rp.ReconcileError):
    raise HTTPException(status_code=e.status_code, detail=str(e))


@router.post("/statements")
def upload_statement(file: UploadFile = File(...), db: Session = Depends(get_db)):
    tenant = get_demo_tenant(db)
    if not (file.filename or "").lower().endswith((".csv", ".txt")):
        raise HTTPException(status_code=415, detail="Upload the bank statement as a .csv file.")
    limit = DEMO_MAX_STATEMENT_BYTES if demo_mode() else MAX_STATEMENT_BYTES
    content = file.file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(status_code=413, detail=f"Statement too large ({limit // 1024} KB max).")
    try:
        summary = rp.import_statement(db, tenant, content, file.filename, actor="reviewer:demo-reviewer")
    except rp.ReconcileError as e:
        _fail(e)
    summary.update(rp.run_reconciliation(db, tenant))
    db.commit()
    return summary


@router.post("/run")
def rerun(db: Session = Depends(get_db)):
    tenant = get_demo_tenant(db)
    result = rp.run_reconciliation(db, tenant)
    db.commit()
    return result


@router.get("")
def view(db: Session = Depends(get_db)):
    return rp.reconciliation_view(db, get_demo_tenant(db))


@router.post("/matches/{match_id}/decision")
def decide(match_id: str, body: MatchDecision, db: Session = Depends(get_db)):
    tenant = get_demo_tenant(db)
    match = db.query(ReconciliationMatch).filter(ReconciliationMatch.id == match_id,
                                                 ReconciliationMatch.tenant_id == tenant.id).first()
    if match is None:
        raise HTTPException(status_code=404, detail="Suggestion not found")
    reason = (body.reason or "").strip() or None
    try:
        if body.action == "confirm":
            rp.confirm_match(db, tenant, match, actor=f"reviewer:{body.reviewer}", reason=reason)
        else:
            rp.reject_match(db, tenant, match, actor=f"reviewer:{body.reviewer}", reason=reason)
    except rp.ReconcileError as e:
        _fail(e)
    db.commit()
    return {"match_id": match.id, "status": match.status}


@router.post("/transactions/{transaction_id}/match")
def match_manually(transaction_id: str, body: ManualMatch, db: Session = Depends(get_db)):
    tenant = get_demo_tenant(db)
    try:
        match = rp.manual_match(db, tenant, transaction_id, body.expected_payment_id,
                                actor=f"reviewer:{body.reviewer}", reason=body.reason.strip())
    except rp.ReconcileError as e:
        _fail(e)
    db.commit()
    return {"match_id": match.id, "status": match.status}
