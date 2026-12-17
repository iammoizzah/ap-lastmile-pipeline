"""
Generates a realistic, messy bank statement CSV from the demo tenant's expected payments,
for demoing and testing reconciliation. Real bank data cannot be published, so this
stands in for it; the case study should say so plainly.

The mess is the kind a reconciliation matcher meets in practice:
  * preamble lines before the header, separate Withdrawals/Deposits columns, "RM 1,234.50"
  * payments made a few days before or after the due date
  * bank fees added to (or deducted from) some transfers
  * truncated descriptions ("IBG TRF OJCMARKETI"), references that are sometimes the ERP
    document number, sometimes the PO number, sometimes missing
  * some invoices left unpaid (they show up as outstanding / overdue); invoices not due
    yet are never paid, since a statement cannot contain future transactions
  * one invoice paid twice (the second payment should stay unmatched for a human)
  * unrelated lines: service fees, salary, customer receipts

Usage (after approving and posting some invoices):
    cd backend
    python scripts/make_bank_statement.py --out data/demo_statement.csv
    # then upload it on the Reconciliation screen, or:
    curl -F "file=@data/demo_statement.csv" localhost:8000/reconcile/statements
"""
import argparse
import csv
import os
import random
import re
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.database import SessionLocal  # noqa: E402
from app.models.models import ErpPosting, ExpectedPayment, Invoice, PurchaseOrder  # noqa: E402
from app.services.tenancy import get_demo_tenant  # noqa: E402


def compact_vendor(name: str, rng: random.Random) -> str:
    letters = re.sub(r"[^A-Z0-9 ]", "", (name or "VENDOR").upper())
    letters = re.sub(r"\b(SDN|BHD|S/B|ENTERPRISE)\b", "", letters).strip()
    squashed = letters.replace(" ", "") if rng.random() < 0.5 else letters
    return squashed[: rng.randint(10, 16)].strip()


def money(v: float, rng: random.Random) -> str:
    s = f"{v:,.2f}"
    return f"RM {s}" if rng.random() < 0.3 else s


def main(out: str, paid_share: float, seed: int):
    rng = random.Random(seed)
    db = SessionLocal()
    tenant = get_demo_tenant(db)
    payments = (db.query(ExpectedPayment).filter(ExpectedPayment.tenant_id == tenant.id,
                                                 ExpectedPayment.status == "expected")
                .order_by(ExpectedPayment.expected_date).all())
    if not payments:
        raise SystemExit("No expected payments yet. Approve some invoices so they post to the ERP first.")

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

    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    balance = 50_000.00
    with open(out, "w", newline="") as f:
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
    print(f"Wrote {out}: {len(lines)} lines. {len(paid)} of {len(payments)} expected payments paid"
          f"{', one of them twice' if double_paid else ''}; the rest stay outstanding.")
    db.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/demo_statement.csv")
    ap.add_argument("--paid-share", type=float, default=0.8, help="share of expected payments that get paid")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    main(a.out, a.paid_share, a.seed)
