"""
Public-demo helpers, active only with DEMO_MODE=true, so a visitor with no Malaysian
receipt or bank statement at hand can still try the whole flow.

  GET /demo/status      is this a public demo?
  GET /demo/receipt     a synthetic receipt for one of the tenant's open purchase orders
  GET /demo/statement   a messy bank statement built from the payments now due
"""
import random
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.models import Invoice, PurchaseOrder, Vendor
from app.services.demo import build_statement, demo_mode, render_receipt
from app.services.tenancy import get_demo_tenant

router = APIRouter()


def _require_demo():
    if not demo_mode():
        raise HTTPException(status_code=404, detail="Not available outside demo mode")


@router.get("/status")
def status():
    return {"demo": demo_mode()}


@router.get("/receipt", dependencies=[Depends(_require_demo)])
def sample_receipt(db: Session = Depends(get_db)):
    tenant = get_demo_tenant(db)
    rows = (db.query(PurchaseOrder, Vendor).join(Vendor, Vendor.id == PurchaseOrder.vendor_id)
            .filter(PurchaseOrder.tenant_id == tenant.id, PurchaseOrder.status == "open").all())
    used = {i.matched_po_id for i in db.query(Invoice).filter(Invoice.tenant_id == tenant.id)}
    if not rows:
        raise HTTPException(status_code=409, detail="No open purchase orders. Run scripts/seed_demo.py.")
    rng = random.Random()
    po, vendor = rng.choice([r for r in rows if r[0].id not in used] or rows)
    day = datetime.utcnow() - timedelta(days=rng.randint(38, 60))  # old enough to be due already
    png = render_receipt(vendor.name, day.strftime("%d/%m/%Y"), po.expected_amount, rng=rng)
    return Response(png, media_type="image/png",
                    headers={"Content-Disposition": 'attachment; filename="sample_receipt.png"'})


@router.get("/statement", dependencies=[Depends(_require_demo)])
def sample_statement(db: Session = Depends(get_db)):
    text, summary = build_statement(db, get_demo_tenant(db), paid_share=1.0)
    if text is None:
        raise HTTPException(status_code=409, detail=summary)
    return Response(text, media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="sample_statement.csv"'})
