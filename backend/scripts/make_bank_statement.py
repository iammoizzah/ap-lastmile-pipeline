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
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.database import SessionLocal  # noqa: E402
from app.services.demo import build_statement  # noqa: E402
from app.services.tenancy import get_demo_tenant  # noqa: E402


def main(out: str, paid_share: float, seed: int):
    with SessionLocal() as db:
        text, summary = build_statement(db, get_demo_tenant(db), paid_share, seed)
    if text is None:
        raise SystemExit(summary)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", newline="") as f:
        f.write(text)
    print(f"Wrote {out}: {summary}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/demo_statement.csv")
    ap.add_argument("--paid-share", type=float, default=0.8, help="share of expected payments that get paid")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    main(a.out, a.paid_share, a.seed)
