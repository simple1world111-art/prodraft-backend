import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from sqlalchemy import text, inspect
from database import engine

def migrate():
    inspector = inspect(engine)
    columns = [c['name'] for c in inspector.get_columns('users')]
    
    with engine.connect() as conn:
        dialect = engine.dialect.name
        print(f"Database dialect: {dialect}")

        if 'email' not in columns:
            print("Adding email column...")
            conn.execute(text("ALTER TABLE users ADD COLUMN email VARCHAR(255)"))
            conn.execute(text("CREATE UNIQUE INDEX ix_users_email ON users (email)"))
        
        if 'google_id' not in columns:
            print("Adding google_id column...")
            conn.execute(text("ALTER TABLE users ADD COLUMN google_id VARCHAR(255)"))
            conn.execute(text("CREATE UNIQUE INDEX ix_users_google_id ON users (google_id)"))
            
        if 'is_email_verified' not in columns:
            print("Adding is_email_verified column...")
            conn.execute(text("ALTER TABLE users ADD COLUMN is_email_verified BOOLEAN DEFAULT false"))

        # Check email_verifications
        existing_tables = inspector.get_table_names()
        if 'email_verifications' not in existing_tables:
            print("Creating email_verifications table...")
            # Detect dialect regarding Timestamp
            ts_type = "TIMESTAMP" if dialect == 'postgresql' else "DATETIME"
            conn.execute(text(f"CREATE TABLE email_verifications (email VARCHAR(255) PRIMARY KEY, code VARCHAR(10), created_at {ts_type})"))
            
        # Attempt to make mobile nullable
        try:
            if dialect == 'mysql':
                conn.execute(text("ALTER TABLE users MODIFY mobile VARCHAR(20) NULL"))
            elif dialect == 'postgresql':
                conn.execute(text("ALTER TABLE users ALTER COLUMN mobile DROP NOT NULL"))
        except Exception as e:
            print(f"Warning: Could not alter mobile column: {e}")

        conn.commit()
    print("Migration complete.")

if __name__ == "__main__":
    migrate()
