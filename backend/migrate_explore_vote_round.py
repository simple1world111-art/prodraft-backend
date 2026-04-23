"""
Migration: Create explore_vote_rounds and explore_vote_snapshots tables.
"""
import os, sys
from sqlalchemy import create_engine
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.models import ExploreVoteRound, ExploreVoteSnapshot

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    print("Error: DATABASE_URL not found")
    sys.exit(1)

engine = create_engine(DATABASE_URL)

ExploreVoteRound.__table__.create(engine, checkfirst=True)
print("✅ explore_vote_rounds table ready")

ExploreVoteSnapshot.__table__.create(engine, checkfirst=True)
print("✅ explore_vote_snapshots table ready")

print("Migration complete.")
