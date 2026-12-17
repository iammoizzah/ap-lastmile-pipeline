"""
Mock ERP: a stand-in for the customer's legacy accounts-payable ledger.

It behaves like an external system, not like part of our app:
  * It keeps its own storage (`mock_erp_documents`) and commits through its own session,
    so a rollback in the pipeline cannot undo a document the "ERP" already accepted.
  * It honours idempotency keys: a repeated key returns the original document number.
  * It fails on purpose. Outcomes come from a script (deterministic, for tests and demos)
    or from per-tenant failure rates (for a realistic demo run):

      "ok"                   accept the document
      "unavailable"          503 before anything is written (safe to retry)
      "timeout_after_write"  the document IS written, then the response is lost
                             (the dangerous case that idempotency keys exist for)
      "reject"               business rejection (not retryable)
"""
import random
from typing import Callable, Iterable, Optional

from sqlalchemy.orm import Session

from app.connectors.erp import (
    ErpInvoiceRequest, ErpPostResult, ErpRejectedError, ErpTransientError,
)
from app.models.models import MockErpDocument

OUTCOMES = ("ok", "unavailable", "timeout_after_write", "reject")


class MockErpConnector:
    name = "mock_erp"

    def __init__(self, session_factory: Callable[[], Session], *, failure_rate: float = 0.0,
                 timeout_rate: float = 0.0, script: Optional[Iterable[str]] = None,
                 rng: Optional[random.Random] = None):
        self._session_factory = session_factory
        self.failure_rate = failure_rate
        self.timeout_rate = timeout_rate
        self.script = list(script or [])
        self._rng = rng or random.Random()

    def _next_outcome(self) -> str:
        if self.script:
            outcome = self.script.pop(0)
            if outcome not in OUTCOMES:
                raise ValueError(f"unknown mock ERP outcome {outcome!r}")
            return outcome
        roll = self._rng.random()
        if roll < self.failure_rate:
            return "unavailable"
        if roll < self.failure_rate + self.timeout_rate:
            return "timeout_after_write"
        return "ok"

    def post_invoice(self, request: ErpInvoiceRequest) -> ErpPostResult:
        outcome = self._next_outcome()
        if outcome == "unavailable":
            raise ErpTransientError("Mock ERP returned 503 Service Unavailable")
        if outcome == "reject":
            raise ErpRejectedError("Mock ERP rejected the document: posting period is closed")
        if not request.vendor_name:
            raise ErpRejectedError("Mock ERP rejected the document: vendor name is required")
        if request.amount is None or request.amount <= 0:
            raise ErpRejectedError("Mock ERP rejected the document: amount must be positive")

        with self._session_factory() as s:
            existing = (s.query(MockErpDocument)
                        .filter(MockErpDocument.tenant_id == request.tenant_id,
                                MockErpDocument.idempotency_key == request.idempotency_key)
                        .first())
            if existing:
                result = ErpPostResult(existing.document_number, replayed=True)
            else:
                n = s.query(MockErpDocument).filter(
                    MockErpDocument.tenant_id == request.tenant_id).count() + 1
                doc = MockErpDocument(
                    tenant_id=request.tenant_id, document_number=f"AP-{n:06d}",
                    idempotency_key=request.idempotency_key, vendor_name=request.vendor_name,
                    invoice_date=request.invoice_date, amount=request.amount,
                    currency=request.currency, po_number=request.po_number,
                    source_invoice_id=request.source_invoice_id)
                s.add(doc)
                s.commit()
                result = ErpPostResult(doc.document_number, replayed=False)

        if outcome == "timeout_after_write":
            raise ErpTransientError("Mock ERP timed out after 30s (the document may have been recorded)")
        return result
