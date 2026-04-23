"""Create feature_votes table."""
import sys, os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from sqlalchemy import text, inspect
from database import engine

def migrate():
    inspector = inspect(engine)
    tables = inspector.get_table_names()

    with engine.connect() as conn:
        if 'feature_votes' not in tables:
            print("Creating feature_votes table...")
            conn.execute(text("""
                CREATE TABLE feature_votes (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    round_key VARCHAR(50) NOT NULL,
                    choice VARCHAR(10) NOT NULL,
                    created_at TIMESTAMP DEFAULT NOW(),
                    CONSTRAINT uq_feature_vote_user_round UNIQUE (user_id, round_key)
                )
            """))
            conn.execute(text("CREATE INDEX ix_feature_votes_user_id ON feature_votes (user_id)"))
            conn.execute(text("CREATE INDEX ix_feature_votes_round_key ON feature_votes (round_key)"))
            conn.commit()
            print("Done.")
        else:
            print("feature_votes table already exists.")

if __name__ == "__main__":
    migrate()
