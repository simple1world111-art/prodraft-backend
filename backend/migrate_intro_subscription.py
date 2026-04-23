"""
Migration: Create the user_intro_subscription table for tracking
per-user per-tier first-month intro discount usage.
"""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.database import engine
from backend.models import UserIntroSubscription

def migrate():
    UserIntroSubscription.__table__.create(engine, checkfirst=True)
    print("✅ user_intro_subscription table created (or already exists)")

if __name__ == "__main__":
    migrate()
