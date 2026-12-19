"""
Fills the demo tenant with a worked example: synthetic receipts pushed through the real
OCR, matching, review, ERP and reconciliation code, stopping part-way so that every screen
has something to look at and something left to do.

The *data* and the *reviewer* are simulated: a script that knows the true values approves,
corrects or rejects. The dashboard says so. Run it from your own machine against the hosted
database, because OCR is slow on a free-tier server.

Usage:
    cd backend
    python scripts/seed_demo.py                                # first time
    python scripts/seed_demo.py --reset                        # wipe the demo tenant and rebuild
    DATABASE_URL="postgresql://..." FILE_STORAGE=database python scripts/seed_demo.py

It refuses to touch a database whose active tenant was not created by this script.
"""
import argparse
import os
import random
import sys
import tempfile
from datetime import datetime, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.connectors.mock_erp import MockErpConnector  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.models import models as m  # noqa: E402
from app.routes.review import DecisionRequest, decide  # noqa: E402
from app.services import reconcile_pipeline as rp  # noqa: E402
from app.services.demo import build_statement, render_receipt  # noqa: E402
from app.services.intake import DB_PREFIX, ingest_receipt  # noqa: E402
from app.services.matching import normalize_flags  # noqa: E402

VENDORS = ["KINABALU PAPER SUPPLIES SDN BHD", "SERI MELUR HARDWARE SDN BHD", "TANJUNG BIRU TRADING SDN BHD",
           "LEMBAH HIJAU CATERING SDN BHD", "PUTRA JAYA PRINTING SERVICES SDN BHD", "RIMBA TEKNIK ENTERPRISE"]

# (scenario, invoice age in days, what the simulated reviewer does, ERP behaviour)
PLAN = [
    ("clean", 75, "review", []), ("clean", 70, "review", []), ("clean", 66, "review", []),
    ("clean", 61, "review", ["unavailable", "ok"]),
    ("clean", 57, "review", ["timeout_after_write", "ok"]),
    ("clean", 52, "review", []), ("clean", 48, "review", []), ("hard", 46, "review", []),
    ("hard", 44, "review", []), ("over_po", 42, "review", []), ("no_po", 40, "review", []),
    ("clean", 20, "review", []), ("clean", 14, "review", []),
    ("duplicate", 75, "reject", []), ("unknown_vendor", 30, "reject", []),
    ("clean", 10, "review", ["unavailable"] * 3),
    ("clean", 8, "leave", []), ("over_po", 7, "leave", []), ("unknown_vendor", 5, "leave", []),
    ("hard", 4, "leave", []),
]


def wipe(db, tenant):
    files = [i.source_file_url for i in db.query(m.Invoice).filter(m.Invoice.tenant_id == tenant.id)]
    invoice_ids = [i for (i,) in db.query(m.Invoice.id).filter(m.Invoice.tenant_id == tenant.id)]
    db.query(m.ReviewDecision).filter(m.ReviewDecision.invoice_id.in_(invoice_ids)).delete(synchronize_session=False)
    for model in (m.ReconciliationMatch, m.BankTransaction, m.ExpectedPayment, m.ErpPosting, m.MockErpDocument,
                  m.AuditLog, m.Invoice, m.StoredFile, m.PurchaseOrder, m.Vendor, m.User):
        db.query(model).filter(model.tenant_id == tenant.id).delete(synchronize_session=False)
    db.delete(tenant)
    db.commit()
    for path in files:
        if path and not path.startswith(DB_PREFIX) and os.path.exists(path):
            os.remove(path)


def review(db, inv, truth, action, script):
    if action == "reject":
        body = DecisionRequest(action="reject", reviewer="simulated-reviewer",
                               reason="Duplicate or unknown supplier (simulated decision)")
    else:
        wrong = {k: str(v) for k, v in truth.items() if
                 (inv.extracted_total != v if k == "total" else getattr(inv, f"extracted_{k}") != v)}
        body = DecisionRequest(action="edit" if wrong else "approve", edited_fields=wrong or None,
                               reviewer="simulated-reviewer", reason="Checked against the receipt (simulated decision)")
    return decide(inv.id, body, db, lambda cfg: MockErpConnector(SessionLocal, script=script))


def main(reset: bool):
    rng = random.Random(11)
    upload_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data", "uploads"))
    os.makedirs(upload_dir, exist_ok=True)
    db = SessionLocal()
    active = db.query(m.Tenant).order_by(m.Tenant.created_at).first()
    if active is not None:
        if not (active.config or {}).get("demo"):
            raise SystemExit(f"This database already has a tenant ('{active.name}') that this script did not "
                             "create. Use an empty database for the demo.")
        if not reset:
            raise SystemExit("The demo tenant already exists. Use --reset to wipe and rebuild it.")
        wipe(db, active)

    tenant = m.Tenant(name="Demo Corp (synthetic data)", config={"demo": True, "erp_retry_backoff_seconds": 0.1})
    db.add(tenant)
    db.flush()
    vendors = [m.Vendor(tenant_id=tenant.id, name=v, known_aliases=[]) for v in VENDORS]
    db.add_all(vendors)
    db.flush()

    po_number = 4100
    def add_po(vendor, amount):
        nonlocal po_number
        po_number += 1
        db.add(m.PurchaseOrder(tenant_id=tenant.id, po_number=f"PO-{po_number}", vendor_id=vendor.id,
                               expected_amount=amount, status="open"))

    receipts = []
    for n, (scenario, age, action, script) in enumerate(PLAN):
        if scenario == "duplicate":
            receipts.append((*receipts[0][:2], action, script))
            continue
        vendor, total = vendors[n % len(vendors)], round(rng.uniform(60, 1900), 2)
        name = "AWAN KELABU VENTURES SDN BHD" if scenario == "unknown_vendor" else vendor.name
        if scenario in ("clean", "hard"):
            add_po(vendor, total)
        elif scenario == "over_po":
            add_po(vendor, round(total / 1.12, 2))
        date_text = (datetime.utcnow() - timedelta(days=age)).strftime("%d/%m/%Y")
        receipts.append(({"vendor": name, "date": date_text, "total": total},
                         render_receipt(name, date_text, total, rng=rng, hard=scenario == "hard"), action, script))
    for vendor in vendors:  # spare purchase orders for visitors' sample receipts
        add_po(vendor, round(rng.uniform(60, 900), 2))
    db.commit()

    for truth, png, action, script in receipts:
        fd, path = tempfile.mkstemp(suffix=".png", dir=upload_dir)
        with os.fdopen(fd, "wb") as f:
            f.write(png)
        inv, _, match = ingest_receipt(db, tenant, path)
        db.commit()
        flags = [f.code for f in normalize_flags(inv.anomaly_flags)]
        outcome = "left for a visitor"
        if action != "leave":
            result = review(db, inv, truth, action, list(script))
            outcome = f"{result['action']} -> {result['status']}"
        print(f"  {truth['vendor'][:30]:30s} {truth['total']:>9,.2f}  read {inv.extracted_total}  "
              f"{match.route:10s} {','.join(flags) or '-'}  {outcome}")

    text, summary = build_statement(db, tenant, paid_share=0.85)
    print("Bank statement:", summary)
    rp.import_statement(db, tenant, text.encode(), "demo_statement.csv", actor="reviewer:simulated-reviewer")
    rp.run_reconciliation(db, tenant)
    db.commit()
    suggested = (db.query(m.ReconciliationMatch)
                 .filter(m.ReconciliationMatch.tenant_id == tenant.id, m.ReconciliationMatch.status == "suggested")
                 .order_by(m.ReconciliationMatch.match_confidence.desc()).all())
    for match in suggested[:-2]:  # leave the two least certain for a visitor
        rp.confirm_match(db, tenant, match, actor="reviewer:simulated-reviewer", reason="simulated decision")
    db.commit()
    print(f"Reconciliation: {len(suggested)} suggested, {max(0, len(suggested) - 2)} confirmed")
    db.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true", help="delete the existing demo tenant first")
    main(ap.parse_args().reset)
