"""
Add Stripe fields to User, SpinPurchase, UserPromotionLog tables.
Run: python -m backend.migrate_stripe
"""
from backend.database import engine
from sqlalchemy import text

STATEMENTS = [
    # User table
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS stripe_customer_id VARCHAR(100) UNIQUE",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS stripe_subscription_id VARCHAR(100)",
    "CREATE INDEX IF NOT EXISTS ix_users_stripe_customer_id ON users (stripe_customer_id)",
    "CREATE INDEX IF NOT EXISTS ix_users_stripe_subscription_id ON users (stripe_subscription_id)",

    # SpinPurchase table
    "ALTER TABLE spin_purchases ADD COLUMN IF NOT EXISTS provider VARCHAR(20) DEFAULT 'PAYPAL'",
    "ALTER TABLE spin_purchases ADD COLUMN IF NOT EXISTS stripe_session_id VARCHAR(255) UNIQUE",
    "ALTER TABLE spin_purchases ADD COLUMN IF NOT EXISTS stripe_payment_intent_id VARCHAR(255) UNIQUE",

    # UserPromotionLog table
    "ALTER TABLE user_promotion_logs ADD COLUMN IF NOT EXISTS provider VARCHAR(20) DEFAULT 'PAYPAL'",
    "ALTER TABLE user_promotion_logs ADD COLUMN IF NOT EXISTS stripe_payment_intent_id VARCHAR(255)",
]


def run():
    with engine.begin() as conn:
        for stmt in STATEMENTS:
            try:
                conn.execute(text(stmt))
                print(f"OK: {stmt[:80]}...")
            except Exception as e:
                print(f"SKIP: {stmt[:60]}... ({e})")
    print("Migration complete.")


if __name__ == "__main__":
    run()
