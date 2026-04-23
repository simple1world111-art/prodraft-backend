"""Add error_reason column to tasks table."""
import sys, os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from sqlalchemy import text, inspect
from database import engine

def migrate():
    inspector = inspect(engine)
    columns = [c['name'] for c in inspector.get_columns('tasks')]

    with engine.connect() as conn:
        if 'error_reason' not in columns:
            print("Adding error_reason column to tasks...")
            conn.execute(text("ALTER TABLE tasks ADD COLUMN error_reason VARCHAR(500)"))
            conn.commit()
            print("Done.")
        else:
            print("error_reason column already exists.")

if __name__ == "__main__":
    migrate()
