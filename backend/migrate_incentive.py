"""
Migration script: Create incentive system tables.
Tables: user_checkins, user_checkin_status, user_milestones, streak_bonus_claims

Run: python -m backend.migrate_incentive
"""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv
load_dotenv()

from backend.database import engine, SessionLocal
from backend.models import Base, UserCheckin, UserCheckinStatus, UserMilestone, StreakBonusClaim
from sqlalchemy import inspect, text


def run_migration():
    inspector = inspect(engine)
    existing_tables = inspector.get_table_names()

    tables_to_create = {
        "user_checkins": UserCheckin,
        "user_checkin_status": UserCheckinStatus,
        "user_milestones": UserMilestone,
        "streak_bonus_claims": StreakBonusClaim,
    }

    created = []
    skipped = []

    for table_name, model_cls in tables_to_create.items():
        if table_name in existing_tables:
            skipped.append(table_name)
            print(f"  [SKIP] Table '{table_name}' already exists.")
        else:
            model_cls.__table__.create(engine)
            created.append(table_name)
            print(f"  [CREATE] Table '{table_name}' created successfully.")

    print(f"\n{'='*50}")
    print(f"Migration completed:")
    print(f"  Created: {len(created)} table(s) — {', '.join(created) if created else 'none'}")
    print(f"  Skipped: {len(skipped)} table(s) — {', '.join(skipped) if skipped else 'none'}")

    # Verify all tables exist
    inspector = inspect(engine)
    final_tables = inspector.get_table_names()
    for table_name in tables_to_create:
        assert table_name in final_tables, f"ERROR: Table '{table_name}' not found after migration!"
    print(f"\n  All {len(tables_to_create)} incentive tables verified.\n")


if __name__ == "__main__":
    print("="*50)
    print("Incentive System — Database Migration")
    print("="*50)
    run_migration()
