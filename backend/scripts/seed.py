"""
Seeds a demo tenant with vendors and purchase orders.

Bank transactions are no longer seeded here. They come from uploading a statement
(Milestone 5): scripts/make_bank_statement.py builds a deliberately messy one from the
tenant's real expected payments, so reconciliation has something meaningful to match.

Usage:
    cd backend
    python scripts/init_db.py   # run once first
    python scripts/seed.py
"""
import sys
import os
import random


sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from faker import Faker
from app.database import SessionLocal
from app.models.models import Tenant, Vendor, PurchaseOrder

fake = Faker()
random.seed(42)
Faker.seed(42)

NUM_VENDORS = 12
POS_PER_VENDOR = (1, 4)  # random range


def main():
    db = SessionLocal()
    try:
        tenant = Tenant(
            name="Acme Demo Corp",
            config={"approval_threshold": 0.9, "field_mapping_overrides": {}},
        )
        db.add(tenant)
        db.flush()  # get tenant.id without committing yet

        vendors = []
        for _ in range(NUM_VENDORS):
            company = fake.company()
            v = Vendor(
                tenant_id=tenant.id,
                name=company,
                known_aliases=[company.upper(), company.replace(",", "").replace(".", "")],
            )
            db.add(v)
            vendors.append(v)
        db.flush()

        pos = []
        for v in vendors:
            for i in range(random.randint(*POS_PER_VENDOR)):
                po_number = f"PO-{fake.random_number(digits=5, fix_len=True)}"
                amount = round(random.uniform(150, 15000), 2)
                po = PurchaseOrder(
                    tenant_id=tenant.id,
                    po_number=po_number,
                    vendor_id=v.id,
                    expected_amount=amount,
                    status="open",
                )
                db.add(po)
                pos.append(po)
        db.flush()

        db.commit()
        print(f"Seeded tenant: {tenant.name} ({tenant.id})")
        print(f"  Vendors: {len(vendors)}")
        print(f"  Purchase orders: {len(pos)}")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    main()

