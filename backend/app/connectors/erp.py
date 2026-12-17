"""
ERP connector interface.

The pipeline only ever talks to an `ErpConnector`. The mock in mock_erp.py implements it
today; a real connector (SAP, Oracle, NetSuite, Xero ...) would implement the same two
things: post an approved invoice, and raise an `ErpError` that says whether a retry can help.

Contract every implementation must honour:
  * `post_invoice` is idempotent on `request.idempotency_key`. Posting the same key twice
    returns the original document (with `replayed=True`) and never books a second one.
    Most real ERPs/AP APIs support this directly or via an external-reference field.
  * Transient failures (timeouts, 5xx, rate limits) raise an error with `retryable=True`.
    A timeout can happen *after* the ERP has recorded the document, which is exactly why
    the key matters: the retry must find the original, not create a duplicate.
  * Business rejections (unknown vendor, closed period, invalid amount) raise an error with
    `retryable=False`. Retrying those only spams the ERP; a person has to fix the data.
"""
from dataclasses import dataclass
from typing import Optional, Protocol


@dataclass(frozen=True)
class ErpInvoiceRequest:
    tenant_id: str
    idempotency_key: str
    source_invoice_id: str
    vendor_name: str
    amount: float
    invoice_date: Optional[str] = None
    po_number: Optional[str] = None
    currency: str = "MYR"


@dataclass(frozen=True)
class ErpPostResult:
    document_id: str
    replayed: bool = False  # True when the ERP already had this idempotency key


class ErpError(Exception):
    retryable = False


class ErpTransientError(ErpError):
    """Timeout, 5xx, rate limit: the same request may succeed later."""
    retryable = True


class ErpRejectedError(ErpError):
    """The ERP refused the document on business grounds. Retrying will not help."""
    retryable = False


class ErpConnector(Protocol):
    name: str

    def post_invoice(self, request: ErpInvoiceRequest) -> ErpPostResult:
        ...
