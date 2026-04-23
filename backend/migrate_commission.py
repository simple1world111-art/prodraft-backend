"""
python -m backend.migrate_commission
Creates commission tables: commission_wallet, commission_record, commission_withdrawal
And inserts default SiteConfig entries.
"""
from sqlalchemy import text, inspect
from .database import engine
from .models import Base, CommissionWallet, CommissionRecord, CommissionWithdrawal


def migrate():
    inspector = inspect(engine)
    existing = inspector.get_table_names()

    if "commission_wallet" not in existing:
        CommissionWallet.__table__.create(engine, checkfirst=True)
        print("✅ commission_wallet table created")
    else:
        print("⏭️  commission_wallet already exists")

    if "commission_record" not in existing:
        CommissionRecord.__table__.create(engine, checkfirst=True)
        print("✅ commission_record table created")
    else:
        print("⏭️  commission_record already exists")

    if "commission_withdrawal" not in existing:
        CommissionWithdrawal.__table__.create(engine, checkfirst=True)
        print("✅ commission_withdrawal table created")
    else:
        print("⏭️  commission_withdrawal already exists")

    # Create partial index for cooling period release (PostgreSQL)
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                CREATE INDEX IF NOT EXISTS ix_commission_pending_release
                ON commission_record (status, available_at)
                WHERE status = 'PENDING'
            """))
        print("✅ Partial index ix_commission_pending_release created")
    except Exception as e:
        print(f"⚠️  Partial index creation skipped (may not be supported): {e}")

    # Insert default SiteConfig entries
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO site_configs (key, value) VALUES
                ('commission_tax_rate', '0.10'),
                ('commission_rate', '0.40'),
                ('commission_enabled', 'true'),
                ('commission_include_subscription', 'true'),
                ('commission_max_per_order_usd', '0'),
                ('commission_min_withdrawal_usd', '10.00'),
                ('commission_cooling_days', '10'),
                ('commission_coexist_first_purchase', 'true')
            ON CONFLICT (key) DO NOTHING
        """))
    print("✅ SiteConfig defaults inserted")


if __name__ == "__main__":
    migrate()
