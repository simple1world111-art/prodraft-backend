"""Create user_achievements table."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.database import engine
from backend.models import Base, UserAchievement

UserAchievement.__table__.create(bind=engine, checkfirst=True)
print("✅ user_achievements table created (or already exists).")
