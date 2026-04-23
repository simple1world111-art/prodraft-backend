"""
Migration: Create task_votes table for explore voting feature.
Run: python -m backend.migrate_task_vote
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.database import engine
from backend.models import TaskVote

def migrate():
    TaskVote.__table__.create(engine, checkfirst=True)
    print("✅ task_votes table created (or already exists)")

if __name__ == "__main__":
    migrate()
