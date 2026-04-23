"""Idempotent migration to create the daily_online_time table used by the
heartbeat-driven online gift system."""
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from sqlalchemy import inspect, text

from database import engine


def migrate() -> None:
    inspector = inspect(engine)
    dialect = engine.dialect.name
    print(f"Database dialect: {dialect}")

    if "daily_online_time" in inspector.get_table_names():
        print("daily_online_time already exists, skipping.")
        return

    ts_type = "TIMESTAMP" if dialect == "postgresql" else "DATETIME"
    pk = "SERIAL PRIMARY KEY" if dialect == "postgresql" else "INTEGER PRIMARY KEY AUTO_INCREMENT"

    create_sql = f"""
        CREATE TABLE daily_online_time (
            id {pk},
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            day DATE NOT NULL,
            active_seconds INTEGER NOT NULL DEFAULT 0,
            last_heartbeat_at {ts_type} NULL,
            CONSTRAINT uq_daily_online_time_user_day UNIQUE (user_id, day)
        )
    """

    with engine.connect() as conn:
        conn.execute(text(create_sql))
        conn.execute(text("CREATE INDEX ix_daily_online_time_user_id ON daily_online_time (user_id)"))
        conn.execute(text("CREATE INDEX ix_daily_online_time_day ON daily_online_time (day)"))
        conn.commit()

    print("daily_online_time table created.")


if __name__ == "__main__":
    migrate()
