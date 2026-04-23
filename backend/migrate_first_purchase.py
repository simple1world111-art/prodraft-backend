"""
Migration: Add first-purchase special package
- Adds is_first_purchase column to credit_packages table
- Inserts the $5/1000 credits first-purchase package
"""
import os
import sys
from sqlalchemy import create_engine, text
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    print("Error: DATABASE_URL not found")
    sys.exit(1)

engine = create_engine(DATABASE_URL)

with engine.begin() as conn:
    # 1. Add is_first_purchase column if not exists
    conn.execute(text("""
        ALTER TABLE credit_packages
        ADD COLUMN IF NOT EXISTS is_first_purchase BOOLEAN DEFAULT FALSE
    """))
    print("✓ Added is_first_purchase column to credit_packages")

    # 2. Check if first-purchase package already exists
    existing = conn.execute(text(
        "SELECT id FROM credit_packages WHERE is_first_purchase = TRUE LIMIT 1"
    )).fetchone()

    if existing:
        print(f"⚠ First-purchase package already exists (id={existing[0]}), skipping insert")
    else:
        # 3. Insert the first-purchase package with sort_order = -1 (always first)
        conn.execute(text("""
            INSERT INTO credit_packages (name, credits, price_usd, discount_label, is_active, sort_order, is_first_purchase)
            VALUES (:name, :credits, :price, :label, TRUE, -1, TRUE)
        """), {
            "name": "First Purchase Special",
            "credits": 1000,
            "price": 5.00,
            "label": "First Purchase Special",
        })
        print("✓ Inserted first-purchase package: $5.00 / 1000 credits")

    print("\nDone!")
