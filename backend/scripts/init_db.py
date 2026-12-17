"""
Creates all tables defined in app/models/models.py.

MVP uses create_all() for speed. Swap to Alembic migrations before this
goes anywhere near a real environment with data you care about.

Usage:
    cd backend
    python scripts/init_db.py
"""
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from sqlalchemy import text

from app.database import Base, engine
from app.models import models  # noqa: F401  (import registers models with Base)

# create_all() never alters a table that already exists, so columns added by later
# milestones are listed here and added if missing. A stopgap until Alembic migrations.
ADDED_COLUMNS = [
    ("bank_transactions", "status", "VARCHAR DEFAULT 'unmatched'"),
    ("bank_transactions", "raw_row", "JSON"),
    ("reconciliation_matches", "amount_difference", "DOUBLE PRECISION"),
    ("reconciliation_matches", "match_type", "VARCHAR DEFAULT 'suggested'"),
    ("reconciliation_matches", "decision_reason", "TEXT"),
]


def add_missing_columns():
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        for table, column, ddl in ADDED_COLUMNS:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {ddl}"))


def main():
    print(f"Creating tables at {engine.url} ...")
    Base.metadata.create_all(bind=engine)
    add_missing_columns()
    print("Done. Tables created:")
    for table in Base.metadata.sorted_tables:
        print(f"  - {table.name}")


if __name__ == "__main__":
    main()

