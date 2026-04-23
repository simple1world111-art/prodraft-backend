"""Add show_favorites_publicly column to users table."""
import os, sys
from dotenv import load_dotenv
load_dotenv()

from sqlalchemy import create_engine, text

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    print("Error: DATABASE_URL not found")
    sys.exit(1)

engine = create_engine(DATABASE_URL)

def migrate():
    with engine.begin() as conn:
        # Check if column already exists
        result = conn.execute(text(
            "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'users' AND column_name = 'show_favorites_publicly')"
        ))
        if result.scalar():
            print("Column show_favorites_publicly already exists, skipping.")
            return

        conn.execute(text(
            "ALTER TABLE users ADD COLUMN show_favorites_publicly BOOLEAN DEFAULT FALSE"
        ))
        print("Added column show_favorites_publicly to users table")

if __name__ == "__main__":
    migrate()
