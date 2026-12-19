"""
Demo support: synthetic receipts and bank statements, and limits for a public demo.

The evaluation uses real SROIE receipts. A public site should not republish those (some
show people's names), so the hosted demo renders its own receipts for invented vendors.
They go through the same OCR and pipeline as any upload, but they are far cleaner than
real scans: demo accuracy says nothing about real accuracy (see docs/EVALUATION.md).
"""
import csv
import io
import os
import random
import re
from datetime import datetime, timedelta

from fastapi import HTTPException
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from sqlalchemy.orm import Session

from app.models.models import (
    ErpPosting, ExpectedPayment, Invoice, PurchaseOrder, ReconciliationMatch, Tenant,
)

DEMO_MAX_STATEMENT_BYTES = 100 * 1024


def demo_mode() -> bool:
    return os.getenv("DEMO_MODE", "false").lower() in ("1", "true", "yes")


def check_demo_capacity(db: Session, tenant_id: str) -> None:
    """A public demo has no login, so cap what visitors can store."""
    limit = int(os.getenv("DEMO_MAX_INVOICES", "300"))
    if demo_mode() and db.query(Invoice).filter(Invoice.tenant_id == tenant_id).count() >= limit:
        raise HTTPException(status_code=429, detail="The demo is full right now. Please try again later.")


# --- Synthetic receipts --------------------------------------------------------

def render_receipt(vendor: str, date_text: str, total: float, *, rng: random.Random,
                   hard: bool = False) -> bytes:
    """A till receipt as PNG bytes. `hard` blurs, fades and tilts it like a poor scan."""
    net = round(total / 1.06, 2)
    first = round(net * rng.uniform(0.3, 0.7), 2)
    tendered = float(int(total / 50) * 50 + 50)
    rows = [(vendor, None), (f"NO {rng.randint(2, 98)} JALAN CONTOH 5", None), ("50000 KUALA LUMPUR", None),
            ("", None), ("TAX INVOICE", None), (f"Date: {date_text}", None), ("", None),
            ("Item A", first), ("Item B", round(net - first, 2)), ("", None),
            ("Subtotal", net), ("GST 6%", round(total - net, 2)), ("TOTAL", total),
            ("CASH", tendered), ("CHANGE", round(tendered - total, 2)), ("", None),
            ("SYNTHETIC DEMO DATA", None)]
    img = Image.new("RGB", (640, 40 + 40 * len(rows)), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=25)
    for n, (label, value) in enumerate(rows):
        y = 24 + 40 * n
        draw.text((30, y), label, font=font, fill="black")
        if value is not None:
            draw.text((610, y), f"{value:,.2f}", font=font, fill="black", anchor="ra")
    if hard:
        img = img.resize((img.width // 2, img.height // 2)).filter(ImageFilter.GaussianBlur(0.8))
        img = img.rotate(rng.uniform(-1.2, 1.2), fillcolor="white", expand=True)
        img = Image.blend(img, Image.new("RGB", img.size, "#cfcfcf"), 0.45)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# --- Synthetic bank statement ----------------------------------------------------

def compact_vendor(name: str, rng: random.Random) -> str:
    letters = re.sub(r"[^A-Z0-9 ]", "", (name or "VENDOR").upper())
    letters = re.sub(r"\b(SDN|BHD|S/B|ENTERPRISE)\b", "", letters).strip()
    squashed = letters.replace(" ", "") if rng.random() < 0.5 else letters
    return squashed[: rng.randint(10, 16)].strip()


def money(v: float, rng: random.Random) -> str:
    s = f"{v:,.2f}"
    return f"RM {s}" if rng.random() < 0.3 else s


def build_statement(db: Session, tenant: Tenant, paid_share: float = 0.8, seed: int = 7) -> tuple:
    """Returns (csv_text, summary) for payments that are due, or (None, reason)."""
    rng = random.Random(seed)
    in_review = {m.expected_payment_id for m in db.query(ReconciliationMatch).filter(
        ReconciliationMatch.tenant_id == tenant.id, ReconciliationMatch.status == "suggested")}
    payments = [p for p in db.query(ExpectedPayment)
                .filter(ExpectedPayment.tenant_id == tenant.id, ExpectedPayment.status == "expected")
                .order_by(ExpectedPayment.expected_date).all() if p.id not in in_review]
    if not payments:
        return None, "No expected payments yet. Approve some invoices so they post to the ERP first."

    today = datetime.utcnow()
    paid = [p for p in payments
            if p.expected_date and p.expected_date + timedelta(days=6) < today
            and rng.random() <= paid_share]
    double_paid = rng.choice(paid) if len(paid) >= 3 else None

    lines = []  # (date, description, reference, signed amount)
    for p in paid:
        inv = db.query(Invoice).filter(Invoice.id == p.invoice_id).first()
        posting = db.query(ErpPosting).filter(ErpPosting.invoice_id == inv.id).first()
        po = (db.query(PurchaseOrder).filter(PurchaseOrder.id == inv.matched_po_id).first()
              if inv.matched_po_id else None)
        when = p.expected_date + timedelta(days=rng.randint(-3, 6))
        fee = rng.choice([0.0, 0.0, 0.0, 0.50, 1.00]) * rng.choice([1, 1, -1])
        amount = -(round(p.amount + fee, 2))
        ref_kind = rng.random()
        if ref_kind < 0.4 and posting and posting.erp_document_id:
            ref = posting.erp_document_id
        elif ref_kind < 0.65 and po:
            ref = po.po_number if rng.random() < 0.6 else po.po_number.replace("-", "")[:-1]
        else:
            ref = ""
        desc = f"{rng.choice(['IBG TRF', 'DUITNOW TRF', 'IBFT', 'GIRO'])} {compact_vendor(inv.extracted_vendor, rng)}"
        lines.append((when, desc, ref, amount))
        if p is double_paid:
            lines.append((when + timedelta(days=rng.randint(2, 6)), desc, ref, amount))

    start = min(l[0] for l in lines) if lines else datetime.utcnow()
    end = max(l[0] for l in lines) if lines else datetime.utcnow()
    for _ in range(max(3, len(lines) // 4)):
        when = start + timedelta(days=rng.randint(0, max(1, (end - start).days)))
        lines.append(rng.choice([
            (when, "SERVICE CHARGE", "", -rng.choice([5.00, 10.60])),
            (when, "SALARY PAYMENT BATCH", f"PAY{rng.randint(1000, 9999)}", -round(rng.uniform(800, 4000), 2)),
            (when, "CUSTOMER RECEIPT IBG", f"INV{rng.randint(10000, 99999)}", round(rng.uniform(50, 2500), 2)),
        ]))
    lines.sort(key=lambda l: l[0])
    start, end = lines[0][0], lines[-1][0]

    balance = 50_000.00
    f = io.StringIO(newline="")
    f.write("Account Name: ACME DEMO CORP\nAccount No: 5140-XXXX-2231\n")
    f.write(f"Statement Period: {start:%d/%m/%Y} - {end:%d/%m/%Y}\n\n")
    w = csv.writer(f)
    w.writerow(["Posting Date", "Transaction Description", "Reference", "Withdrawals", "Deposits", "Balance"])
    w.writerow(["", "OPENING BALANCE", "", "", "", f"{balance:,.2f}"])
    for when, desc, ref, amount in lines:
        balance += amount
        w.writerow([when.strftime("%d/%m/%Y"), desc, ref,
                    money(-amount, rng) if amount < 0 else "",
                    money(amount, rng) if amount > 0 else "", f"{balance:,.2f}"])
    w.writerow(["", "CLOSING BALANCE", "", "", "", f"{balance:,.2f}"])
    summary = (f"{len(lines)} lines. {len(paid)} of {len(payments)} expected payments paid"
               f"{', one of them twice' if double_paid else ''}; the rest stay outstanding.")
    return f.getvalue(), summary
