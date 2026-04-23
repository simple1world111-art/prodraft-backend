"""
Repair script for 3 credit tracking bugs:
1. SPIN_PAID credits went to free_credits instead of paid_credits (14 records, 6 users)
2. DAILY_TASK records missing expires_at (30 records)
3. ADMIN records treated as free (is_free=True) when they should be paid (5 records, 5 users)

Strategy: fix transaction records, then replay all affected users' balances.
"""
import os, sys
sys.path.insert(0, os.path.dirname(__file__))

from datetime import datetime, timedelta
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

DATABASE_URL = os.environ["DATABASE_URL"]
engine = create_engine(DATABASE_URL)
Session = sessionmaker(bind=engine)

PAID_TYPES = {"PURCHASE", "SUBSCRIBE", "SPIN_PAID", "ADMIN"}


def fix_transaction_records(session):
    """Fix metadata on transaction records."""
    conn = session.connection()

    # 1) ADMIN records: set is_free=False, expires_at=NULL
    r = conn.execute(text(
        "UPDATE credit_transactions SET is_free = FALSE, expires_at = NULL "
        "WHERE type = 'ADMIN' AND (is_free = TRUE OR expires_at IS NOT NULL)"
    ))
    print(f"[1] Fixed ADMIN records: {r.rowcount} rows set to is_free=False, expires_at=NULL")

    # 2) DAILY_TASK records missing expires_at: set based on (created_at date) + 15 days at UTC midnight
    r = conn.execute(text(
        "UPDATE credit_transactions "
        "SET expires_at = date_trunc('day', created_at) + INTERVAL '15 days' "
        "WHERE type = 'DAILY_TASK' AND amount > 0 AND expires_at IS NULL"
    ))
    print(f"[2] Fixed DAILY_TASK expires_at: {r.rowcount} rows")

    # 3) SPIN_PAID: metadata is already correct (is_free=False, expires_at=NULL), no fix needed
    print("[3] SPIN_PAID transaction metadata already correct (is_free=False, expires_at=NULL)")

    session.flush()


def replay_user_balances(session):
    """Replay ALL users' transaction histories to recalculate correct free/paid balances."""
    conn = session.connection()

    # Get all users with credit accounts
    rows = conn.execute(text("SELECT user_id FROM user_credits")).fetchall()
    user_ids = [r[0] for r in rows]
    print(f"\nReplaying {len(user_ids)} users...")

    fixed_count = 0
    for uid in user_ids:
        # Get all transactions for this user, ordered by creation
        txs = conn.execute(text(
            "SELECT id, amount, type, is_free FROM credit_transactions "
            "WHERE user_id = :uid ORDER BY created_at, id"
        ), {"uid": uid}).fetchall()

        # Replay to compute correct free_credits and paid_credits
        free_credits = 0
        paid_credits = 0
        credits = 0
        total_earned = 0
        total_purchased = 0
        total_spent = 0

        for tx_id, amount, tx_type, is_free in txs:
            if tx_type == "EXPIRED":
                # EXPIRED reduces free_credits and total credits
                credits += amount  # amount is negative
                free_credits += amount  # reduces free
                continue

            if tx_type == "REFUND":
                # Look up the free_amount/paid_amount on this REFUND record
                ref = conn.execute(text(
                    "SELECT free_amount, paid_amount FROM credit_transactions WHERE id = :tid"
                ), {"tid": tx_id}).fetchone()
                free_ref = ref[0] or 0
                paid_ref = ref[1] or 0
                credits += amount
                if amount > 0:
                    if free_ref or paid_ref:
                        # New-style refund with split data
                        free_credits += free_ref
                        paid_credits += paid_ref
                    else:
                        # Old-style refund: all went to free_credits (old behavior)
                        free_credits += amount
                elif amount < 0:
                    # PayPal refund (deduction) — uses split data or free-first
                    if free_ref or paid_ref:
                        free_credits -= free_ref
                        paid_credits -= paid_ref
                    else:
                        deduct = abs(amount)
                        fd = min(deduct, max(free_credits, 0))
                        pd = deduct - fd
                        free_credits -= fd
                        paid_credits -= pd
                continue

            credits += amount

            if amount > 0:
                # Income
                if tx_type in ("PURCHASE", "SUBSCRIBE"):
                    total_purchased += amount
                    paid_credits += amount
                elif tx_type in PAID_TYPES:
                    # SPIN_PAID, ADMIN
                    total_earned += amount
                    paid_credits += amount
                else:
                    # Free types: WELCOME, REFERRAL, CHECKIN, STREAK, MILESTONE, 
                    # DAILY_TASK, ACHIEVEMENT, SPIN_FREE, etc.
                    total_earned += amount
                    free_credits += amount
            elif amount < 0:
                # Spending (TASK_IMG, TASK_VID, TASK_V2V, or negative ADMIN)
                total_spent += abs(amount)
                # Look up the free_amount/paid_amount on this spending record
                ref = conn.execute(text(
                    "SELECT free_amount, paid_amount FROM credit_transactions WHERE id = :tid"
                ), {"tid": tx_id}).fetchone()
                free_spend = ref[0] or 0
                paid_spend = ref[1] or 0
                if free_spend or paid_spend:
                    free_credits -= free_spend
                    paid_credits -= paid_spend
                else:
                    # Old records without split data: deduct free-first
                    deduct = abs(amount)
                    free_deduct = min(deduct, max(free_credits, 0))
                    paid_deduct = deduct - free_deduct
                    free_credits -= free_deduct
                    paid_credits -= paid_deduct

        # Get current DB values
        cur = conn.execute(text(
            "SELECT credits, free_credits, paid_credits, credits_total_earned, "
            "credits_total_purchased, credits_total_spent "
            "FROM user_credits WHERE user_id = :uid"
        ), {"uid": uid}).fetchone()

        db_credits, db_free, db_paid, db_earned, db_purchased, db_spent = cur

        # Check for mismatches
        mismatches = []
        if db_credits != credits:
            mismatches.append(f"credits: {db_credits}->{credits}")
        if db_free != free_credits:
            mismatches.append(f"free: {db_free}->{free_credits}")
        if db_paid != paid_credits:
            mismatches.append(f"paid: {db_paid}->{paid_credits}")
        if db_earned != total_earned:
            mismatches.append(f"earned: {db_earned}->{total_earned}")
        if db_purchased != total_purchased:
            mismatches.append(f"purchased: {db_purchased}->{total_purchased}")
        if db_spent != total_spent:
            mismatches.append(f"spent: {db_spent}->{total_spent}")

        if mismatches:
            print(f"  User {uid}: {', '.join(mismatches)}")
            conn.execute(text(
                "UPDATE user_credits SET credits=:c, free_credits=:f, paid_credits=:p, "
                "credits_total_earned=:e, credits_total_purchased=:pu, credits_total_spent=:s "
                "WHERE user_id=:uid"
            ), {
                "c": credits, "f": free_credits, "p": paid_credits,
                "e": total_earned, "pu": total_purchased, "s": total_spent,
                "uid": uid
            })
            fixed_count += 1

    print(f"\nDone! Fixed {fixed_count} / {len(user_ids)} users")
    return fixed_count


def validate(session):
    """Validate that credits == free_credits + paid_credits for all users."""
    conn = session.connection()
    bad = conn.execute(text(
        "SELECT user_id, credits, free_credits, paid_credits "
        "FROM user_credits WHERE credits != free_credits + paid_credits"
    )).fetchall()
    if bad:
        print(f"\n⚠️  {len(bad)} users STILL have credits != free + paid:")
        for r in bad:
            print(f"  User {r[0]}: credits={r[1]}, free={r[2]}, paid={r[3]}, sum={r[2]+r[3]}")
    else:
        print("\n✅ All users pass: credits == free_credits + paid_credits")


if __name__ == "__main__":
    session = Session()
    try:
        print("=== Phase 1: Fix transaction record metadata ===")
        fix_transaction_records(session)

        print("\n=== Phase 2: Replay all user balances ===")
        replay_user_balances(session)

        print("\n=== Phase 3: Validate ===")
        validate(session)

        session.commit()
        print("\n✅ All changes committed.")
    except Exception as e:
        session.rollback()
        print(f"\n❌ Error: {e}")
        raise
    finally:
        session.close()
