"""
Migration: create user_download_records table.
Run: python -m backend.migrate_download
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.database import engine
from backend.models import UserDownloadRecord

def migrate():
    print("Creating user_download_records table...")
    UserDownloadRecord.__table__.create(bind=engine, checkfirst=True)
    print("Done!")

if __name__ == "__main__":
    migrate()
