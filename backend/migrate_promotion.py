"""
Migration: Create promotion_events + user_promotion_logs tables,
and insert global toggle switches into site_configs.
Run: python3 -m backend.migrate_promotion
"""
from .database import engine
from sqlalchemy import text

DDL = [
    """
    CREATE TABLE IF NOT EXISTS promotion_events (
        id              SERIAL PRIMARY KEY,
        name            VARCHAR(100) NOT NULL,
        event_type      VARCHAR(20) NOT NULL,
        status          VARCHAR(20) DEFAULT 'SCHEDULED',
        start_at        TIMESTAMP NOT NULL,
        end_at          TIMESTAMP NOT NULL,
        config          TEXT NOT NULL DEFAULT '{}',
        target_audience VARCHAR(20) DEFAULT 'ALL',
        total_participations INTEGER DEFAULT 0,
        total_bonus_credits  INTEGER DEFAULT 0,
        total_revenue_usd    FLOAT DEFAULT 0.0,
        created_at      TIMESTAMP DEFAULT NOW(),
        updated_at      TIMESTAMP DEFAULT NOW()
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_promo_status_time ON promotion_events(status, start_at, end_at);",
    """
    CREATE TABLE IF NOT EXISTS user_promotion_logs (
        id              SERIAL PRIMARY KEY,
        user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        event_id        INTEGER NOT NULL REFERENCES promotion_events(id) ON DELETE CASCADE,
        base_credits    INTEGER NOT NULL,
        bonus_credits   INTEGER NOT NULL DEFAULT 0,
        total_credits   INTEGER NOT NULL,
        paid_usd        FLOAT NOT NULL,
        package_name    VARCHAR(50),
        credit_tx_id    INTEGER,
        paypal_order_id VARCHAR(100),
        created_at      TIMESTAMP DEFAULT NOW()
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_user_promo_log ON user_promotion_logs(user_id, event_id);",
    "CREATE INDEX IF NOT EXISTS idx_promo_event_log ON user_promotion_logs(event_id);",
    """
    INSERT INTO site_configs (key, value, description)
    VALUES ('promotion_double_enabled', 'true', '翻倍活动全局开关')
    ON CONFLICT (key) DO NOTHING;
    """,
    """
    INSERT INTO site_configs (key, value, description)
    VALUES ('promotion_flash_sale_enabled', 'true', '闪购活动全局开关')
    ON CONFLICT (key) DO NOTHING;
    """,
]


def migrate():
    with engine.begin() as conn:
        for stmt in DDL:
            conn.execute(text(stmt))
    print("✅ promotion tables + site_config switches created.")


if __name__ == "__main__":
    migrate()
