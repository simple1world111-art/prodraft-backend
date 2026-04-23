"""
Migration: Create external_shares table for tracking social media shares.
"""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.database import engine
from sqlalchemy import text

def migrate():
    with engine.connect() as conn:
        # Check if table already exists
        result = conn.execute(text(
            "SELECT EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name = 'external_shares')"
        ))
        if result.scalar():
            print("Table 'external_shares' already exists, skipping.")
            return

        conn.execute(text("""
            CREATE TABLE external_shares (
                id SERIAL PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                platform VARCHAR(30) NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """))
        conn.execute(text("CREATE INDEX ix_external_shares_id ON external_shares (id)"))
        conn.execute(text("CREATE INDEX ix_external_shares_user_id ON external_shares (user_id)"))
        conn.execute(text("CREATE INDEX ix_external_shares_task_id ON external_shares (task_id)"))
        conn.execute(text("CREATE INDEX ix_external_shares_created_at ON external_shares (created_at)"))
        conn.commit()
        print("Created 'external_shares' table successfully.")

if __name__ == "__main__":
    migrate()
