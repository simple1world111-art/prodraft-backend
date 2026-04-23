"""Create user_bundle_purchases table."""
import os, sys
from dotenv import load_dotenv
load_dotenv()

from sqlalchemy import create_engine, text

DATABASE_URL = os.getenv("DATABASE_URL")
engine = create_engine(DATABASE_URL)

def migrate():
    with engine.begin() as conn:
        # Check if table already exists
        result = conn.execute(text(
            "SELECT EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name = 'user_bundle_purchases')"
        ))
        if result.scalar():
            print("Table user_bundle_purchases already exists, skipping.")
            return

        conn.execute(text("""
            CREATE TABLE user_bundle_purchases (
                id SERIAL PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                bundle_level INTEGER NOT NULL,
                bonus_credits INTEGER NOT NULL,
                provider VARCHAR(20),
                external_id VARCHAR(100),
                created_at TIMESTAMP DEFAULT NOW()
            )
        """))
        conn.execute(text("CREATE INDEX idx_bundle_user ON user_bundle_purchases(user_id)"))
        print("Created table user_bundle_purchases")

if __name__ == "__main__":
    migrate()
