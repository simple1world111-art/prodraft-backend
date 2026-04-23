"""
Database migration: Create daily_task_progress table.
Run: cd backend && python -m backend.migrate_daily_task
Or:  cd /home/ubuntu && python -c "from backend.migrate_daily_task import migrate; migrate()"
"""

from .database import engine
from . import models

def migrate():
    models.DailyTaskProgress.__table__.create(engine, checkfirst=True)
    print("✅ daily_task_progress table created (or already exists)")

if __name__ == "__main__":
    migrate()
