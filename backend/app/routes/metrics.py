"""GET /metrics: outcome metrics for the dashboard."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.metrics import compute_metrics
from app.services.tenancy import get_demo_tenant

router = APIRouter()


@router.get("")
def metrics(db: Session = Depends(get_db)):
    return compute_metrics(db, get_demo_tenant(db))
