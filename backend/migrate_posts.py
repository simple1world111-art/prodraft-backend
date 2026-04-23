"""
Migration: Create posts, post_reactions, post_comments tables for UGC posting.
"""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.database import engine
from sqlalchemy import text

def migrate():
    with engine.connect() as conn:
        # Check if table already exists
        result = conn.execute(text(
            "SELECT EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name = 'posts')"
        ))
        if result.scalar():
            print("Table 'posts' already exists, skipping.")
            return

        # --- posts ---
        conn.execute(text("""
            CREATE TABLE posts (
                id SERIAL PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                text_content TEXT,
                media_type VARCHAR(10),
                media_urls JSONB DEFAULT '[]',
                media_s3_keys JSONB DEFAULT '[]',
                thumbnail_url VARCHAR(500),
                status VARCHAR(20) DEFAULT 'PUBLISHED',
                audit_status VARCHAR(20) DEFAULT 'NORMAL',
                like_count INTEGER DEFAULT 0,
                comment_count INTEGER DEFAULT 0,
                share_count INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT NOW(),
                updated_at TIMESTAMP DEFAULT NOW()
            )
        """))
        conn.execute(text("CREATE INDEX idx_posts_id ON posts (id)"))
        conn.execute(text("CREATE INDEX idx_posts_user ON posts (user_id, status, created_at DESC)"))
        conn.execute(text("CREATE INDEX idx_posts_feed ON posts (status, audit_status, created_at DESC)"))
        conn.execute(text("CREATE INDEX idx_posts_likes ON posts (status, audit_status, like_count DESC)"))
        print("Created 'posts' table.")

        # --- post_reactions ---
        conn.execute(text("""
            CREATE TABLE post_reactions (
                id SERIAL PRIMARY KEY,
                post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                reaction VARCHAR(20) NOT NULL,
                created_at TIMESTAMP DEFAULT NOW(),
                CONSTRAINT uq_post_user_reaction UNIQUE (post_id, user_id, reaction)
            )
        """))
        conn.execute(text("CREATE INDEX idx_post_reactions_id ON post_reactions (id)"))
        conn.execute(text("CREATE INDEX idx_post_reactions_post ON post_reactions (post_id)"))
        conn.execute(text("CREATE INDEX idx_post_reactions_user ON post_reactions (user_id)"))
        print("Created 'post_reactions' table.")

        # --- post_comments ---
        conn.execute(text("""
            CREATE TABLE post_comments (
                id SERIAL PRIMARY KEY,
                post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                parent_id INTEGER REFERENCES post_comments(id) ON DELETE CASCADE,
                content TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """))
        conn.execute(text("CREATE INDEX idx_post_comments_id ON post_comments (id)"))
        conn.execute(text("CREATE INDEX idx_post_comments_post ON post_comments (post_id)"))
        conn.execute(text("CREATE INDEX idx_post_comments_user ON post_comments (user_id)"))
        conn.execute(text("CREATE INDEX idx_post_comments_parent ON post_comments (parent_id)"))
        print("Created 'post_comments' table.")

        conn.commit()
        print("All post tables created successfully.")

if __name__ == "__main__":
    migrate()
