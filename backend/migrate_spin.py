"""
Database migration script for Spin Wheel feature.
Run this to create spin-related tables.

Usage:
    python3 -m backend.migrate_spin
    OR
    cd backend && python3 migrate_spin.py
"""

import os
import sys

# Add parent directory to path for module imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import inspect
from backend.database import engine, SessionLocal
from backend import models


def migrate():
    """Create spin wheel tables if they don't exist."""
    inspector = inspect(engine)
    existing_tables = inspector.get_table_names()

    tables_to_create = [
        ("user_spin_balance", models.UserSpinBalance),
        ("spin_purchases", models.SpinPurchase),
        ("spin_records", models.SpinRecord),
    ]

    created = []
    for table_name, model_class in tables_to_create:
        if table_name not in existing_tables:
            model_class.__table__.create(engine)
            created.append(table_name)
            print(f"  ✓ Created table: {table_name}")
        else:
            print(f"  - Table already exists: {table_name}")

    # Seed default spin config into site_configs if not present
    db = SessionLocal()
    try:
        from backend.spin import DEFAULT_SPIN_CONFIG
        from backend.crud import get_site_config, set_site_config

        seeded = 0
        for key, default_value in DEFAULT_SPIN_CONFIG.items():
            existing = get_site_config(db, key, "")
            if not existing:
                set_site_config(db, key, default_value, description=f"Spin wheel: {key}")
                seeded += 1

        if seeded > 0:
            db.commit()
            print(f"  ✓ Seeded {seeded} spin config entries into site_configs")
        else:
            print(f"  - All spin config entries already exist")
    except Exception as e:
        print(f"  ⚠ Config seeding error (non-fatal): {e}")
        db.rollback()
    finally:
        db.close()

    if created:
        print(f"\n✅ Migration complete. Created {len(created)} tables.")
    else:
        print(f"\n✅ All tables already exist. No changes needed.")


if __name__ == "__main__":
    print("=== Spin Wheel Migration ===\n")
    migrate()
