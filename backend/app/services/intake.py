"""
Invoice intake: image file -> OCR and extraction -> matching and routing -> saved invoice.

Shared by the upload route and the demo seeder, so seeded invoices go through exactly the
same code as uploaded ones. Does not commit: the caller owns the transaction.

Storage: images stay on disk by default. With FILE_STORAGE=database they are kept in
Postgres instead, for hosts whose disk is wiped on restart (free hosting tiers).
"""
import os
from typing import Optional

from PIL import Image
from sqlalchemy.orm import Session

from app.models.models import Invoice, StoredFile, Tenant
from app.services.audit import invoice_snapshot, log_event
from app.services.extraction import extract_from_image
from app.services.matching import get_config
from app.services.pipeline import run_matching

DB_PREFIX = "db:"
MAX_PIXELS = 25_000_000  # a small file can unpack to a huge image; OCR would exhaust memory


class UnreadableImage(Exception):
    pass


def _image_type(path: str) -> str:
    """Content type from the image itself, not from the file name a client sent."""
    try:
        with Image.open(path) as img:
            width, height = img.size
            content_type = Image.MIME.get(img.format or "", "")
            img.verify()
    except Exception as e:
        raise UnreadableImage(f"not a readable image ({e})")
    if width * height > MAX_PIXELS:
        raise UnreadableImage(f"image is too large ({width} x {height} pixels)")
    if not content_type.startswith("image/"):
        raise UnreadableImage("unsupported image format")
    return content_type


def store_file(db: Session, tenant_id: str, path: str, content_type: str) -> str:
    """Returns the reference kept on the invoice: a local path, or "db:<id>"."""
    if os.getenv("FILE_STORAGE", "local") != "database":
        return path
    with open(path, "rb") as f:
        stored = StoredFile(tenant_id=tenant_id, content_type=content_type, content=f.read())
    db.add(stored)
    db.flush()
    os.remove(path)
    return f"{DB_PREFIX}{stored.id}"


def load_stored_file(db: Session, tenant_id: str, reference: str) -> Optional[StoredFile]:
    return (db.query(StoredFile)
            .filter(StoredFile.id == reference[len(DB_PREFIX):], StoredFile.tenant_id == tenant_id)
            .first())


def ingest_receipt(db: Session, tenant: Tenant, saved_path: str):
    """Returns (invoice, extraction, match). Raises UnreadableImage if nothing can be read."""
    content_type = _image_type(saved_path)
    try:
        extraction = extract_from_image(saved_path)
    except Exception as e:  # tesseract missing, timeout, etc.
        raise UnreadableImage(str(e))

    total_value = None
    if extraction.total.value is not None:
        try:
            total_value = float(extraction.total.value)
        except ValueError:
            pass

    invoice = Invoice(
        tenant_id=tenant.id,
        source_file_url=store_file(db, tenant.id, saved_path, content_type),
        extracted_vendor=extraction.company.value,
        extracted_date=extraction.date.value,
        extracted_total=total_value,
        extracted_line_items=[],
        extraction_confidence=extraction.overall_confidence,
        extraction_method="ocr_rules",
        status="pending_review",
    )
    db.add(invoice)
    db.flush()  # assigns invoice.id

    log_event(
        db, tenant_id=tenant.id, actor="system", action="invoice_extracted",
        entity_type="invoice", entity_id=invoice.id, before=None,
        after={
            "vendor": {"value": extraction.company.value, "confidence": extraction.company.confidence,
                       "reason": extraction.company.reason},
            "date": {"value": extraction.date.value, "confidence": extraction.date.confidence,
                     "reason": extraction.date.reason},
            "total": {"value": extraction.total.value, "confidence": extraction.total.confidence,
                      "reason": extraction.total.reason},
            "overall_confidence": extraction.overall_confidence,
            "method": "ocr_rules",
        })

    # --- validate against the system of record, then route ---
    match = run_matching(db, invoice, tenant)
    log_event(
        db, tenant_id=tenant.id, actor="system", action="invoice_matched",
        entity_type="invoice", entity_id=invoice.id, before=None, after=match.to_dict())

    # Fast-track invoices still wait for a human unless the tenant opted in.
    if match.route == "fast_track" and get_config(tenant.config)["auto_approve_enabled"]:
        before = invoice_snapshot(invoice)
        invoice.status = "approved"
        log_event(
            db, tenant_id=tenant.id, actor="system", action="invoice_auto_approved",
            entity_type="invoice", entity_id=invoice.id, before=before,
            after=invoice_snapshot(invoice))

    return invoice, extraction, match
