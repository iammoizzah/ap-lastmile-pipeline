import uuid
from datetime import datetime

from sqlalchemy import (
    Column, String, Float, DateTime, ForeignKey, Integer, JSON, LargeBinary, Text, Boolean,
    UniqueConstraint
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.database import Base


def gen_uuid():
    return str(uuid.uuid4())


class Tenant(Base):
    __tablename__ = "tenants"
    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    name = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    # approval_threshold: float 0-1 confidence above which auto-approval is allowed
    # field_mapping_overrides: dict of per-tenant field name remaps
    config = Column(JSON, default=dict)

    users = relationship("User", back_populates="tenant")
    vendors = relationship("Vendor", back_populates="tenant")


class User(Base):
    __tablename__ = "users"
    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    tenant_id = Column(UUID(as_uuid=False), ForeignKey("tenants.id"), nullable=False)
    email = Column(String, unique=True, nullable=False)
    password_hash = Column(String, nullable=False)
    role = Column(String, default="reviewer")  # admin | reviewer
    created_at = Column(DateTime, default=datetime.utcnow)

    tenant = relationship("Tenant", back_populates="users")


class Vendor(Base):
    __tablename__ = "vendors"
    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    tenant_id = Column(UUID(as_uuid=False), ForeignKey("tenants.id"), nullable=False)
    name = Column(String, nullable=False)
    known_aliases = Column(JSON, default=list)

    tenant = relationship("Tenant", back_populates="vendors")
    purchase_orders = relationship("PurchaseOrder", back_populates="vendor")


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    tenant_id = Column(UUID(as_uuid=False), ForeignKey("tenants.id"), nullable=False)
    po_number = Column(String, nullable=False)
    vendor_id = Column(UUID(as_uuid=False), ForeignKey("vendors.id"), nullable=False)
    expected_amount = Column(Float, nullable=False)
    status = Column(String, default="open")  # open | matched | closed

    vendor = relationship("Vendor", back_populates="purchase_orders")


class Invoice(Base):
    __tablename__ = "invoices"
    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    tenant_id = Column(UUID(as_uuid=False), ForeignKey("tenants.id"), nullable=False)
    source_file_url = Column(String, nullable=True)
    uploaded_at = Column(DateTime, default=datetime.utcnow)

    extracted_vendor = Column(String, nullable=True)
    extracted_date = Column(String, nullable=True)
    extracted_total = Column(Float, nullable=True)
    extracted_line_items = Column(JSON, default=list)
    extraction_confidence = Column(Float, nullable=True)
    extraction_method = Column(String, default="ocr_rules")  # ocr_rules | llm

    matched_po_id = Column(UUID(as_uuid=False), ForeignKey("purchase_orders.id"), nullable=True)
    match_confidence = Column(Float, nullable=True)
    anomaly_flags = Column(JSON, default=list)  # e.g. ["no_po_match", "amount_mismatch", "duplicate"]

    status = Column(String, default="pending_review")
    # pending_review | approved | rejected | posted | post_failed | paid


class StoredFile(Base):
    """Uploaded images kept in the database (FILE_STORAGE=database). Used where the server's
    disk is wiped on every restart, as on free hosting tiers."""
    __tablename__ = "stored_files"
    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    tenant_id = Column(UUID(as_uuid=False), ForeignKey("tenants.id"), nullable=False)
    content_type = Column(String, nullable=False)
    content = Column(LargeBinary, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class ReviewDecision(Base):
    __tablename__ = "review_decisions"
    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    invoice_id = Column(UUID(as_uuid=False), ForeignKey("invoices.id"), nullable=False)
    reviewer_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=True)
    action = Column(String, nullable=False)  # approve | edit | reject
    edited_fields = Column(JSON, nullable=True)
    reason = Column(Text, nullable=True)
    decided_at = Column(DateTime, default=datetime.utcnow)


class ExpectedPayment(Base):
    __tablename__ = "expected_payments"
    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    tenant_id = Column(UUID(as_uuid=False), ForeignKey("tenants.id"), nullable=False)
    invoice_id = Column(UUID(as_uuid=False), ForeignKey("invoices.id"), nullable=False)
    vendor_id = Column(UUID(as_uuid=False), ForeignKey("vendors.id"), nullable=True)
    amount = Column(Float, nullable=False)
    expected_date = Column(DateTime, nullable=True)
    status = Column(String, default="expected")  # expected | matched | overdue


class BankTransaction(Base):
    __tablename__ = "bank_transactions"
    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    tenant_id = Column(UUID(as_uuid=False), ForeignKey("tenants.id"), nullable=False)
    upload_batch_id = Column(String, nullable=True)
    txn_date = Column(DateTime, nullable=False)
    amount = Column(Float, nullable=False)  # signed: negative = money out of our account
    description_raw = Column(String, nullable=True)
    reference_raw = Column(String, nullable=True)
    status = Column(String, default="unmatched")  # unmatched | suggested | matched
    raw_row = Column(JSON, nullable=True)  # the statement row exactly as uploaded


class ReconciliationMatch(Base):
    __tablename__ = "reconciliation_matches"
    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    tenant_id = Column(UUID(as_uuid=False), ForeignKey("tenants.id"), nullable=False)
    bank_transaction_id = Column(UUID(as_uuid=False), ForeignKey("bank_transactions.id"), nullable=False)
    expected_payment_id = Column(UUID(as_uuid=False), ForeignKey("expected_payments.id"), nullable=True)
    match_confidence = Column(Float, nullable=True)
    match_reason = Column(Text, nullable=True)
    amount_difference = Column(Float, nullable=True)  # bank amount minus expected (fees)
    match_type = Column(String, default="suggested")  # suggested (by the matcher) | manual
    status = Column(String, default="suggested")  # suggested | confirmed | rejected
    decision_reason = Column(Text, nullable=True)
    reviewer_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=True)
    decided_at = Column(DateTime, nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    tenant_id = Column(UUID(as_uuid=False), ForeignKey("tenants.id"), nullable=False)
    actor = Column(String, nullable=False)  # "system" or a user_id
    action = Column(String, nullable=False)
    entity_type = Column(String, nullable=False)
    entity_id = Column(String, nullable=False)
    before_state = Column(JSON, nullable=True)
    after_state = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)



class ErpPosting(Base):
    """Our side of a write to the ERP: one row per invoice, however many attempts it takes.
    The idempotency key is derived from the invoice, so every retry (automatic or manual)
    sends the same key and the ERP can recognise a repeat instead of booking it twice."""
    __tablename__ = "erp_postings"
    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    tenant_id = Column(UUID(as_uuid=False), ForeignKey("tenants.id"), nullable=False)
    invoice_id = Column(UUID(as_uuid=False), ForeignKey("invoices.id"), nullable=False, unique=True)
    connector = Column(String, nullable=False)
    idempotency_key = Column(String, nullable=False, unique=True)
    status = Column(String, default="pending")  # pending | posted | failed
    attempts = Column(Integer, default=0)
    last_error = Column(Text, nullable=True)
    erp_document_id = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    posted_at = Column(DateTime, nullable=True)


class MockErpDocument(Base):
    """Storage owned by the mock ERP, standing in for the AP ledger of SAP, NetSuite or
    similar. Only app/connectors/mock_erp.py writes here; the pipeline never reads it
    directly, just as it could not read a real ERP's tables."""
    __tablename__ = "mock_erp_documents"
    __table_args__ = (UniqueConstraint("tenant_id", "idempotency_key", name="uq_mock_erp_idempotency"),)
    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    tenant_id = Column(UUID(as_uuid=False), nullable=False)
    document_number = Column(String, nullable=False)
    idempotency_key = Column(String, nullable=False)
    vendor_name = Column(String, nullable=False)
    invoice_date = Column(String, nullable=True)
    amount = Column(Float, nullable=False)
    currency = Column(String, default="MYR")
    po_number = Column(String, nullable=True)
    source_invoice_id = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
