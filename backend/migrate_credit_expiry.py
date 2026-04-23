"""
Migration: Add free/paid credit tracking and expiration support.

Adds columns:
- user_credits.free_credits (default 0)
- user_credits.paid_credits (default 0)
- credit_transactions.is_free (default true)
- credit_transactions.expires_at (nullable)

Then backfills existing data:
- Paid types (PURCHASE, SUBSCRIBE) → is_free=false
- Recalculates free_credits and paid_credits for all users
"""

import os, sys
sys.path.insert(0, os.path.dirname(__file__))

from sqlalchemy import create_engine, text
from dotenv import load_dotenv
load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")
engine = create_engine(DATABASE_URL)

def migrate():
    with engine.begin() as conn:
        # 1. Add columns to user_credits
        conn.execute(text("""
            ALTER TABLE user_credits
            ADD COLUMN IF NOT EXISTS free_credits INTEGER DEFAULT 0,
            ADD COLUMN IF NOT EXISTS paid_credits INTEGER DEFAULT 0
        """))
        print("[OK] user_credits: added free_credits, paid_credits columns")

        # 2. Add columns to credit_transactions
        conn.execute(text("""
            ALTER TABLE credit_transactions
            ADD COLUMN IF NOT EXISTS is_free BOOLEAN DEFAULT true,
            ADD COLUMN IF NOT EXISTS expires_at TIMESTAMP NULL
        """))
        print("[OK] credit_transactions: added is_free, expires_at columns")

        # 3. Mark paid transactions
        result = conn.execute(text("""
            UPDATE credit_transactions
            SET is_free = false
            WHERE type IN ('PURCHASE', 'SUBSCRIBE')
            AND is_free = true
        """))
        print(f"[OK] Marked {result.rowcount} PURCHASE/SUBSCRIBE transactions as paid (is_free=false)")

        # 4. Set expires_at for existing free credit income (15 days from created_at)
        result = conn.execute(text("""
            UPDATE credit_transactions
            SET expires_at = created_at + INTERVAL '15 days'
            WHERE is_free = true
            AND amount > 0
            AND expires_at IS NULL
        """))
        print(f"[OK] Set expires_at for {result.rowcount} existing free credit income transactions")

        # 5. Backfill free_credits and paid_credits for all users
        # For each user, calculate: paid income - spending allocated to paid
        conn.execute(text("""
            WITH user_paid AS (
                SELECT user_id, COALESCE(SUM(amount), 0) AS paid_total
                FROM credit_transactions
                WHERE is_free = false AND amount > 0
                GROUP BY user_id
            ),
            user_free_valid AS (
                SELECT user_id, COALESCE(SUM(amount), 0) AS free_valid_total
                FROM credit_transactions
                WHERE is_free = true AND amount > 0
                AND (expires_at IS NULL OR expires_at > NOW())
                GROUP BY user_id
            )
            UPDATE user_credits uc
            SET
                paid_credits = GREATEST(COALESCE(up.paid_total, 0), 0),
                free_credits = GREATEST(uc.credits - GREATEST(COALESCE(up.paid_total, 0), 0), 0)
            FROM (SELECT user_id, paid_total FROM user_paid) up
            WHERE uc.user_id = up.user_id
        """))

        # For users with no paid transactions, all credits are free
        conn.execute(text("""
            UPDATE user_credits uc
            SET free_credits = GREATEST(uc.credits, 0),
                paid_credits = 0
            WHERE NOT EXISTS (
                SELECT 1 FROM credit_transactions ct
                WHERE ct.user_id = uc.user_id AND ct.is_free = false AND ct.amount > 0
            )
        """))
        print("[OK] Backfilled free_credits and paid_credits for all users")

        # 6. Add index on expires_at for efficient expiration queries
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_credit_transactions_expires_at
            ON credit_transactions (expires_at)
            WHERE expires_at IS NOT NULL
        """))
        print("[OK] Created partial index on credit_transactions.expires_at")

    print("\n✅ Migration complete!")

if __name__ == "__main__":
    migrate()
