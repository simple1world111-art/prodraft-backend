"""
Migration: Create image_age_audit table for AI age-screening verdict logging.

Run:
    python -m backend.migrate_age_audit
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text, inspect
from backend.database import engine


def migrate():
    inspector = inspect(engine)
    if inspector.has_table("image_age_audit"):
        print("Table 'image_age_audit' already exists, skipping.")
        return

    dialect = engine.dialect.name
    print(f"Database dialect: {dialect}")

    if dialect == "sqlite":
        pk = "INTEGER PRIMARY KEY AUTOINCREMENT"
        ts_default = "DEFAULT CURRENT_TIMESTAMP"
    elif dialect == "postgresql":
        pk = "SERIAL PRIMARY KEY"
        ts_default = "DEFAULT NOW()"
    else:  # mysql
        pk = "BIGINT PRIMARY KEY AUTO_INCREMENT"
        ts_default = "DEFAULT CURRENT_TIMESTAMP"

    with engine.begin() as conn:
        conn.execute(text(f"""
            CREATE TABLE image_age_audit (
                id            {pk},
                user_id       INTEGER NULL,
                task_id       INTEGER NULL,
                source        VARCHAR(16) NOT NULL,
                s3_key_hash   VARCHAR(64) NULL,
                phash         VARCHAR(16) NULL,
                verdict       VARCHAR(16) NOT NULL,
                reason        VARCHAR(32) NULL,
                age_low       INTEGER NULL,
                age_high      INTEGER NULL,
                score         FLOAT NULL,
                face_count    INTEGER NULL,
                model         VARCHAR(64) NOT NULL,
                latency_ms    INTEGER NULL,
                created_at    TIMESTAMP {ts_default}
            )
        """))
        conn.execute(text("CREATE INDEX ix_age_audit_user ON image_age_audit (user_id, created_at)"))
        conn.execute(text("CREATE INDEX ix_age_audit_phash ON image_age_audit (phash)"))
        conn.execute(text("CREATE INDEX ix_age_audit_verdict ON image_age_audit (verdict, created_at)"))

    print("Created image_age_audit table.")


if __name__ == "__main__":
    migrate()
