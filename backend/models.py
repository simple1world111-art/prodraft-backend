from sqlalchemy import Boolean, Column, ForeignKey, Integer, String, DateTime, Float, Date, UniqueConstraint, Text, Numeric, JSON
from sqlalchemy.orm import relationship, backref
from datetime import datetime
from .database import Base
from .aws_utils import get_file_url
import os

S3_BUCKET_NAME = os.getenv("S3_BUCKET_NAME", "wegpt-assets")

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    mobile = Column(String(20), unique=True, index=True, nullable=True)
    email = Column(String(255), unique=True, index=True, nullable=True)
    google_id = Column(String(255), unique=True, index=True, nullable=True)
    is_email_verified = Column(Boolean, default=False)
    password_hash = Column(String(100))
    avatar_url = Column(String(255), nullable=True)
    referral_code = Column(String(20), unique=True, index=True)
    referred_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    balance = Column(Float, default=0.0)
    commission_total = Column(Float, default=0.0)
    
    # VIP Level: 0=Free, 1=Silver, 2=Gold, 3=Platinum
    is_vip = Column(Integer, default=0)
    
    # PayPal Subscription Fields
    paypal_subscription_id = Column(String(100), nullable=True, index=True)
    subscription_end_date = Column(DateTime, nullable=True)
    subscription_plan_id = Column(String(50), nullable=True)

    # Stripe Fields
    stripe_customer_id = Column(String(100), nullable=True, unique=True, index=True)
    stripe_subscription_id = Column(String(100), nullable=True, index=True)
    
    usage_count = Column(Integer, default=0)
    
    # Admin fields
    role = Column(String(20), default="user", index=True)
    is_banned = Column(Boolean, default=False, index=True)
    ban_reason = Column(String(255), nullable=True)
    admin_notes = Column(String(1000), nullable=True) # Manual notes by admin
    
    # Snapshot of last login state (Redundant for fast query)
    last_login_ip = Column(String(45), nullable=True)
    last_login_at = Column(DateTime, nullable=True)
    
    created_at = Column(DateTime, default=datetime.utcnow)

    # Privacy settings
    show_favorites_publicly = Column(Boolean, default=False)

    @property
    def needs_setup(self) -> bool:
        """Always False — username defaults to email, password is optional."""
        return False

    @property
    def has_password(self) -> bool:
        return self.password_hash is not None and self.password_hash != ""

    # Relationships
    tasks = relationship("Task", back_populates="owner")
    # Self-referential relationship for referrals
    referrals = relationship("User", 
        backref=backref("referrer", remote_side=[id])
    )
    transactions = relationship("Transaction", back_populates="user")
    favorites = relationship("Favorite", back_populates="user")

class EmailVerification(Base):
    __tablename__ = "email_verifications"

    email = Column(String(255), primary_key=True, index=True)
    code = Column(String(10), nullable=False)
    purpose = Column(String(20), default="register")  # "register" or "reset"
    created_at = Column(DateTime, default=datetime.utcnow)

class UserLoginLog(Base):
    __tablename__ = "user_login_logs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)
    ip_address = Column(String(45))
    login_time = Column(DateTime, default=datetime.utcnow)
    user_agent = Column(String(255), nullable=True)

class Task(Base):
    __tablename__ = "tasks"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    type = Column(String(20)) # IMAGE, VIDEO
    status = Column(String(20), default="PENDING") # PENDING, PROCESSING, COMPLETED, FAILED
    progress = Column(Integer, default=0)
    prompt = Column(String(2000), nullable=True)
    input_s3_key = Column(String(255), nullable=True)
    output_s3_key = Column(String(255), nullable=True)
    
    is_public = Column(Boolean, default=False)
    # Audit Status: NORMAL (Default), BANNED (Hidden by admin)
    audit_status = Column(String(20), default="NORMAL", index=True)
    
    duration = Column(Integer, nullable=True)  # V2V clip duration in seconds (5, 10, 15)
    is_priority = Column(Boolean, default=False, index=True)
    parent_task_id = Column(Integer, ForeignKey("tasks.id"), nullable=True, index=True)
    reference_image_s3_key = Column(String(255), nullable=True)
    first_frame_s3_key = Column(String(255), nullable=True)
    error_reason = Column(String(500), nullable=True)  # Reason if task FAILED
    created_at = Column(DateTime, default=datetime.utcnow)

    owner = relationship("User", back_populates="tasks")
    favorited_by = relationship("Favorite", back_populates="task", passive_deletes=True)

    @property
    def input_image_url(self):
        if self.input_s3_key:
            if self.input_s3_key.startswith("http"):
                return self.input_s3_key
            return get_file_url(self.input_s3_key)
        return None

    @property
    def output_url(self):
        if self.output_s3_key:
            if self.output_s3_key.startswith("http"):
                return self.output_s3_key
            return get_file_url(self.output_s3_key)
        return None

    @property
    def reference_image_url(self):
        if self.reference_image_s3_key:
            if self.reference_image_s3_key.startswith("http"):
                return self.reference_image_s3_key
            return get_file_url(self.reference_image_s3_key)
        return None

    @property
    def first_frame_url(self):
        if self.first_frame_s3_key:
            if self.first_frame_s3_key.startswith("http"):
                return self.first_frame_s3_key
            return get_file_url(self.first_frame_s3_key)
        return None

class ImageAgeAudit(Base):
    """Audit log for AI age-screening verdicts.

    Stores ONLY metadata about the screening decision — never the image bytes.
    Used for compliance reporting, abuse-pattern detection, and pHash-based
    deduplication.
    """
    __tablename__ = "image_age_audit"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    task_id = Column(Integer, ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True, index=True)
    source = Column(String(16), nullable=False)          # 'UPLOAD' | 'AI_OUTPUT'
    s3_key_hash = Column(String(64), nullable=True)      # sha256(s3_key)
    phash = Column(String(16), nullable=True, index=True)
    verdict = Column(String(16), nullable=False, index=True)  # 'ALLOW' | 'REJECT'
    reason = Column(String(32), nullable=True)
    age_low = Column(Integer, nullable=True)
    age_high = Column(Integer, nullable=True)
    score = Column(Float, nullable=True)
    face_count = Column(Integer, nullable=True)
    model = Column(String(64), nullable=False)
    latency_ms = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class Transaction(Base):
    __tablename__ = "transactions"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    
    amount = Column(Float, nullable=False)
    currency = Column(String(10), default="USD")
    status = Column(String(20), default="PENDING", index=True) # COMPLETED, REFUNDED, FAILED
    
    provider = Column(String(20), nullable=False) # PAYPAL, STRIPE, CREDIT_CARD
    external_id = Column(String(100), unique=True, index=True, nullable=True) # PayPal Transaction ID
    
    product_type = Column(String(50), nullable=True) # SUBSCRIPTION, CREDIT
    
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = relationship("User", back_populates="transactions")

class Favorite(Base):
    __tablename__ = "favorites"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    task_id = Column(Integer, ForeignKey("tasks.id"))
    created_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User", back_populates="favorites")
    task = relationship("Task", back_populates="favorited_by")

class DeviceFingerprint(Base):
    __tablename__ = "device_fingerprints"

    fingerprint_id = Column(String(64), primary_key=True, index=True)
    count = Column(Integer, default=0)
    last_used = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class ChatMessage(Base):
    __tablename__ = "chat_messages"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    content = Column(String(1000), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    is_hidden = Column(Boolean, default=False, index=True)

    # Use string reference for relationship to avoid circular imports or issues
    user = relationship("User", backref="messages")


class UserEvent(Base):
    __tablename__ = "user_events"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    event_name = Column(String(50), nullable=False, index=True)
    event_params = Column(String(1000), nullable=True)  # JSON string
    session_id = Column(String(100), nullable=True)
    ip_address = Column(String(45), nullable=True)
    user_agent = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class DeletedAccount(Base):
    __tablename__ = "deleted_accounts"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), index=True, nullable=True)
    mobile = Column(String(20), index=True, nullable=True)
    deleted_at = Column(DateTime, default=datetime.utcnow, index=True)


# ============================================================
# Credits System Tables (New - does not modify existing tables)
# ============================================================

class UserCredit(Base):
    """Separate table for user credits to avoid modifying the users table."""
    __tablename__ = "user_credits"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), unique=True, index=True)
    
    credits = Column(Integer, default=0)                    # Current balance (free + paid)
    free_credits = Column(Integer, default=0)               # Current free credits (expirable)
    paid_credits = Column(Integer, default=0)               # Current paid credits (never expire)
    credits_total_purchased = Column(Integer, default=0)    # Lifetime purchased
    credits_total_earned = Column(Integer, default=0)       # Lifetime earned (subscribe, referral, welcome)
    credits_total_spent = Column(Integer, default=0)        # Lifetime spent
    
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = relationship("User", backref="credit_account")


class CreditTransaction(Base):
    """Full audit trail for every credit change."""
    __tablename__ = "credit_transactions"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    
    amount = Column(Integer, nullable=False)             # Positive = income, Negative = expense
    balance_after = Column(Integer, nullable=False)      # Snapshot after this tx
    
    type = Column(String(20), nullable=False, index=True)
    # Types: PURCHASE, SUBSCRIBE, TASK_IMG, TASK_VID, REFERRAL, WELCOME, REFUND, ADMIN
    
    is_free = Column(Boolean, default=True)              # True=free credits, False=paid/subscribe
    expires_at = Column(DateTime, nullable=True)         # When free credits expire (NULL = never)
    free_amount = Column(Integer, default=0)             # How much was deducted from free (for spending txns)
    paid_amount = Column(Integer, default=0)             # How much was deducted from paid (for spending txns)
    
    description = Column(String(255), nullable=True)
    related_task_id = Column(Integer, nullable=True)
    related_order_id = Column(String(100), nullable=True)
    
    created_at = Column(DateTime, default=datetime.utcnow, index=True)

    user = relationship("User", backref="credit_transactions")


class CreditPackage(Base):
    """Purchasable credit packs (buy-credits mode)."""
    __tablename__ = "credit_packages"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(50), nullable=False)            # "Starter", "Basic", etc.
    credits = Column(Integer, nullable=False)            # How many credits
    price_usd = Column(Float, nullable=False)            # USD price
    discount_label = Column(String(50), nullable=True)   # "12.5% OFF"
    is_active = Column(Boolean, default=True)
    sort_order = Column(Integer, default=0)
    is_first_purchase = Column(Boolean, default=False)   # First-purchase-only package


# ============================================================
# Incentive System Tables (New - does not modify existing tables)
# ============================================================

class UserCheckin(Base):
    """Record each daily check-in action."""
    __tablename__ = "user_checkins"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)

    checkin_date = Column(Date, nullable=False)          # UTC date, unique per user+date
    streak_day = Column(Integer, default=1)              # Current consecutive check-in day count
    credits_daily = Column(Integer, default=20)          # Daily check-in credits granted

    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint('user_id', 'checkin_date', name='uq_user_checkin_date'),
    )

    user = relationship("User", backref="checkins")


class UserCheckinStatus(Base):
    """Cache current check-in streak state per user (avoids scanning history each time)."""
    __tablename__ = "user_checkin_status"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), unique=True, index=True)

    current_streak = Column(Integer, default=0)          # Current consecutive days
    last_checkin_date = Column(Date, nullable=True)      # Last check-in date
    total_checkins = Column(Integer, default=0)          # Lifetime check-in count
    streak_month = Column(String(7), nullable=True)      # Current cycle month "2026-02"

    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = relationship("User", backref="checkin_status")


class UserMilestone(Base):
    """Record claimed spending milestones per user."""
    __tablename__ = "user_milestones"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)

    milestone_key = Column(String(30), nullable=False)   # "SPEND_50", "SPEND_150", ...
    threshold = Column(Integer, nullable=False)           # Spending threshold
    reward = Column(Integer, nullable=False)              # Credits granted

    claimed_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint('user_id', 'milestone_key', name='uq_user_milestone'),
    )

    user = relationship("User", backref="milestones")


class StreakBonusClaim(Base):
    """Record claimed streak bonuses (once per month cycle per streak tier)."""
    __tablename__ = "streak_bonus_claims"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)

    streak_key = Column(String(20), nullable=False)      # "STREAK_5", "STREAK_15", ...
    month = Column(String(7), nullable=False)             # "2026-02" (month cycle identifier)
    reward = Column(Integer, nullable=False)              # Credits granted

    claimed_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint('user_id', 'streak_key', 'month', name='uq_streak_claim_month'),
    )

    user = relationship("User", backref="streak_claims")


# ============================================================
# Reactions & Comments Tables (New - does not modify existing tables)
# ============================================================

class TaskReaction(Base):
    """Emoji reactions on tasks (like, heart, laugh, cry, lightning)."""
    __tablename__ = "task_reactions"

    id = Column(Integer, primary_key=True, index=True)
    task_id = Column(Integer, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    reaction = Column(String(20), nullable=False)  # like, heart, laugh, cry, lightning
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint('task_id', 'user_id', 'reaction', name='uq_task_user_reaction'),
    )

    task = relationship("Task", backref=backref("reactions", passive_deletes=True))
    user = relationship("User", backref="task_reactions")


class TaskComment(Base):
    """Comments on tasks with nested replies (max 2 levels)."""
    __tablename__ = "task_comments"

    id = Column(Integer, primary_key=True, index=True)
    task_id = Column(Integer, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    parent_id = Column(Integer, ForeignKey("task_comments.id", ondelete="CASCADE"), nullable=True, index=True)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    task = relationship("Task", backref=backref("comments", passive_deletes=True))
    user = relationship("User", backref="task_comments")
    parent = relationship("TaskComment", remote_side=[id], backref="replies")


# ============================================================
# Notification System
# ============================================================

class Notification(Base):
    """User notifications (comments on your tasks, etc.)."""
    __tablename__ = "notifications"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    type = Column(String(30), nullable=False)  # COMMENT, REPLY, SYSTEM
    title = Column(String(200), nullable=False)
    body = Column(String(500), nullable=True)
    # Related resources
    related_task_id = Column(Integer, nullable=True)
    related_comment_id = Column(Integer, nullable=True)
    actor_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Read status
    is_read = Column(Boolean, default=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User", foreign_keys=[user_id], backref="notifications")
    actor = relationship("User", foreign_keys=[actor_id])


# ============================================================
# User Follow System
# ============================================================

class UserFollow(Base):
    """User-to-user follow relationships."""
    __tablename__ = "user_follows"
    __table_args__ = (
        UniqueConstraint('follower_id', 'following_id', name='uq_user_follow'),
    )

    id = Column(Integer, primary_key=True, index=True)
    follower_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    following_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    follower = relationship("User", foreign_keys=[follower_id], backref="following_rel")
    following_user = relationship("User", foreign_keys=[following_id], backref="followers_rel")


# ============================================================
# Site Configuration Table (Admin-managed key-value config)
# ============================================================

class SiteConfig(Base):
    """Key-value store for dynamic site configuration managed by admin."""
    __tablename__ = "site_configs"

    key = Column(String(50), primary_key=True, index=True)
    value = Column(String(500), nullable=False)
    description = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ============================================================
# Feature Vote System
# ============================================================

class FeatureVote(Base):
    """Records a user's vote for an upcoming feature."""
    __tablename__ = "feature_votes"
    __table_args__ = (
        UniqueConstraint("user_id", "round_key", name="uq_feature_vote_user_round"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    round_key = Column(String(50), nullable=False, index=True)  # e.g. "round_1"
    choice = Column(String(10), nullable=False)                 # "A" or "B"
    created_at = Column(DateTime, default=datetime.utcnow)


# ============================================================
# Spin Wheel System Tables
# ============================================================

class UserSpinBalance(Base):
    """Track user's spin balance: free spins used today + purchased spins."""
    __tablename__ = "user_spin_balance"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), unique=True, index=True)

    free_spins_today = Column(Integer, default=0)
    free_spins_date = Column(Date, nullable=True)
    purchased_spins = Column(Integer, default=0)
    bonus_free_spins = Column(Integer, default=0)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = relationship("User", backref="spin_balance")


class SpinPurchase(Base):
    """Record each spin pack purchase via PayPal."""
    __tablename__ = "spin_purchases"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)
    package_type = Column(String(10), nullable=False)   # single, pack_3, pack_5, pack_10
    quantity = Column(Integer, nullable=False)
    amount_usd = Column(Float, nullable=False)
    paypal_order_id = Column(String(255), nullable=True)
    paypal_capture_id = Column(String(255), nullable=True, unique=True, index=True)

    # Stripe / generic fields
    provider = Column(String(20), default="PAYPAL")
    stripe_session_id = Column(String(255), nullable=True, unique=True, index=True)
    stripe_payment_intent_id = Column(String(255), nullable=True, unique=True, index=True)

    created_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User", backref="spin_purchases")


class SpinRecord(Base):
    """Detailed record of every spin (free or paid)."""
    __tablename__ = "spin_records"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)
    prize_amount = Column(Integer, nullable=False)       # Credits won (0 for extra_spin)
    prize_type = Column(String(20), nullable=False)      # credits or extra_spin
    is_free = Column(Boolean, default=False)

    created_at = Column(DateTime, default=datetime.utcnow, index=True)

    user = relationship("User", backref="spin_records")


# ============================================================
# Daily Task System Tables
# ============================================================

class DailyTaskProgress(Base):
    """Track user's daily task progress and claim count per task type."""
    __tablename__ = "daily_task_progress"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    task_date = Column(Date, nullable=False)
    task_type = Column(String(30), nullable=False)  # share, interact, be_interacted

    progress_count = Column(Integer, default=0)
    claimed_count = Column(Integer, default=0)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint('user_id', 'task_date', 'task_type', name='uq_daily_task_progress'),
    )

    user = relationship("User", backref="daily_task_progress")


class UserAchievement(Base):
    """Track user achievement progress and claim status."""
    __tablename__ = "user_achievements"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    achievement_key = Column(String(50), nullable=False)
    progress = Column(Integer, default=0)
    unlocked = Column(Boolean, default=False)
    claimed = Column(Boolean, default=False)
    unlocked_at = Column(DateTime, nullable=True)
    claimed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint('user_id', 'achievement_key', name='uq_user_achievement'),
    )

    user = relationship("User", backref="achievements")


class OnlineGiftClaim(Base):
    """Track online gift claims. One row per claim."""
    __tablename__ = "online_gift_claims"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    credits_granted = Column(Integer, nullable=False)
    claimed_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User", backref="online_gift_claims")


class DailyOnlineTime(Base):
    """Accumulated active online seconds per user per day (heartbeat-driven)."""
    __tablename__ = "daily_online_time"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    day = Column(Date, nullable=False, index=True)
    active_seconds = Column(Integer, nullable=False, default=0)
    last_heartbeat_at = Column(DateTime, nullable=True)

    __table_args__ = (UniqueConstraint("user_id", "day", name="uq_daily_online_time_user_day"),)

    user = relationship("User", backref="daily_online_time")


class UserIntroSubscription(Base):
    """Track per-user per-tier first-month intro discount usage."""
    __tablename__ = "user_intro_subscription"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    vip_level = Column(Integer, nullable=False)  # 1=Silver, 2=Gold, 3=Platinum
    used_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    subscription_id = Column(String(100), nullable=True)

    __table_args__ = (
        UniqueConstraint("user_id", "vip_level", name="uq_user_intro_vip"),
    )

    user = relationship("User", backref="intro_subscriptions")


# ============================================================
# External Share Tracking
# ============================================================

class ExternalShare(Base):
    """Track user shares of tasks to external platforms."""
    __tablename__ = "external_shares"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    task_id = Column(Integer, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    platform = Column(String(30), nullable=False)  # twitter, facebook, whatsapp, telegram, reddit, copy_link
    created_at = Column(DateTime, default=datetime.utcnow, index=True)

    user = relationship("User", backref="external_shares")
    task = relationship("Task", backref="external_shares")


class UserDownloadRecord(Base):
    """Track each download for daily limit enforcement."""
    __tablename__ = "user_download_records"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    task_id = Column(Integer, ForeignKey("tasks.id"), nullable=False)
    download_date = Column(Date, nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User", backref="download_records")
    task = relationship("Task")


class UserAdDownloadBonus(Base):
    """Track ad-watched bonus download credits per day."""
    __tablename__ = "user_ad_download_bonuses"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    bonus_date = Column(Date, nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User", backref="ad_download_bonuses")


# ============================================================
# Promotion System
# ============================================================

import json as _json

class PromotionEvent(Base):
    """Promotion events: DOUBLE (翻倍) / FLASH_SALE (闪购)."""
    __tablename__ = "promotion_events"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    event_type = Column(String(20), nullable=False)       # DOUBLE | FLASH_SALE
    status = Column(String(20), default="SCHEDULED")      # SCHEDULED | ACTIVE | ENDED | CANCELLED
    start_at = Column(DateTime, nullable=False)
    end_at = Column(DateTime, nullable=False)
    config = Column(Text, nullable=False, default="{}")
    target_audience = Column(String(20), default="ALL")   # ALL | VIP_ONLY | NEW_USER | PURCHASED
    total_participations = Column(Integer, default=0)
    total_bonus_credits = Column(Integer, default=0)
    total_revenue_usd = Column(Float, default=0.0)
    activated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    @property
    def config_dict(self) -> dict:
        try:
            return _json.loads(self.config)
        except (ValueError, TypeError):
            return {}


class UserPromotionLog(Base):
    """Record each promotion purchase."""
    __tablename__ = "user_promotion_logs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    event_id = Column(Integer, ForeignKey("promotion_events.id", ondelete="CASCADE"), nullable=False, index=True)
    base_credits = Column(Integer, nullable=False)
    bonus_credits = Column(Integer, default=0)
    total_credits = Column(Integer, nullable=False)
    paid_usd = Column(Float, nullable=False)
    package_name = Column(String(50), nullable=True)
    credit_tx_id = Column(Integer, nullable=True)
    paypal_order_id = Column(String(100), nullable=True)
    package_identifier = Column(String(100), nullable=True)

    # Stripe / generic fields
    provider = Column(String(20), default="PAYPAL")
    stripe_payment_intent_id = Column(String(255), nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User", backref="promotion_logs")
    event = relationship("PromotionEvent", backref="logs")


# ============================================================
# Explore Task Voting
# ============================================================

class TaskVote(Base):
    """Records a user's vote for a task in the explore/community page."""
    __tablename__ = "task_votes"
    __table_args__ = (
        UniqueConstraint("user_id", "task_id", name="uq_task_vote_user_task"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    task_id = Column(Integer, ForeignKey("tasks.id"), nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class ExploreVoteRound(Base):
    """Tracks explore vote contest rounds managed by admin."""
    __tablename__ = "explore_vote_rounds"

    id = Column(Integer, primary_key=True, index=True)
    round_key = Column(String(50), unique=True, nullable=False, index=True)   # "round_1", "round_2", …
    started_at = Column(DateTime, nullable=False)
    duration_hours = Column(Integer, nullable=False, default=168)             # default 7 days = 168h
    ended_at = Column(DateTime, nullable=True)                                # NULL = not ended yet
    is_active = Column(Boolean, default=True, index=True)                     # only 1 active at a time
    rewards_json = Column(Text, nullable=True)                                # JSON array of reward credits per rank
    created_at = Column(DateTime, default=datetime.utcnow)


class ExploreVoteSnapshot(Base):
    """Snapshot of explore vote leaderboard winners per round for reward distribution."""
    __tablename__ = "explore_vote_snapshots"
    __table_args__ = (
        UniqueConstraint("round_id", "task_id", name="uq_evs_round_task"),
        UniqueConstraint("round_id", "rank", name="uq_evs_round_rank"),
    )

    id = Column(Integer, primary_key=True, index=True)
    round_id = Column(Integer, ForeignKey("explore_vote_rounds.id"), nullable=False, index=True)
    rank = Column(Integer, nullable=False)
    task_id = Column(Integer, ForeignKey("tasks.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    vote_count = Column(Integer, nullable=False, default=0)
    reward_credits = Column(Integer, nullable=False, default=0)
    reward_granted = Column(Boolean, nullable=False, default=False)
    granted_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    round = relationship("ExploreVoteRound")
    task = relationship("Task")
    user = relationship("User")


# ============================================================
# Referral Leaderboard (Weekly)
# ============================================================

class ReferralLeaderboardWeekly(Base):
    """Weekly snapshot of referral leaderboard for reward distribution."""
    __tablename__ = "referral_leaderboard_weekly"
    __table_args__ = (
        UniqueConstraint("week_start", "user_id", name="uq_rlw_week_user"),
        UniqueConstraint("week_start", "rank", name="uq_rlw_week_rank"),
    )

    id = Column(Integer, primary_key=True, index=True)
    week_start = Column(Date, nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    referral_count = Column(Integer, nullable=False, default=0)
    rank = Column(Integer, nullable=False)
    reward_credits = Column(Integer, nullable=False, default=0)
    reward_granted = Column(Boolean, nullable=False, default=False)
    granted_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User")


# ============================================================
# Global Announcements
# ============================================================

class GlobalAnnouncement(Base):
    """Admin-published global announcements shown as popup to users."""
    __tablename__ = "global_announcements"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(200), nullable=False)
    body = Column(Text, nullable=False)
    cta_text = Column(String(100), nullable=True)
    cta_link = Column(String(500), nullable=True)
    image_url = Column(String(500), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    priority = Column(Integer, nullable=False, default=0)
    target_audience = Column(String(20), nullable=False, default="all")  # all | email_only | google_only
    start_at = Column(DateTime, nullable=True)
    end_at = Column(DateTime, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    creator = relationship("User")


class UserAnnouncementRead(Base):
    """Track which announcements a user has already seen."""
    __tablename__ = "user_announcement_reads"
    __table_args__ = (
        UniqueConstraint("user_id", "announcement_id", name="uq_uar_user_announcement"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    announcement_id = Column(Integer, ForeignKey("global_announcements.id", ondelete="CASCADE"), nullable=False, index=True)
    read_at = Column(DateTime, default=datetime.utcnow)


# ============================================================
# Bundle Purchase Tracking
# ============================================================

class UserBundlePurchase(Base):
    """Track bundle purchases — bonus credits granted alongside subscription."""
    __tablename__ = "user_bundle_purchases"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    bundle_level = Column(Integer, nullable=False)       # 1=Silver, 2=Gold, 3=Platinum
    bonus_credits = Column(Integer, nullable=False)
    provider = Column(String(20), nullable=True)         # PAYPAL / STRIPE
    external_id = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User", backref="bundle_purchases")


# ============================================================
# Commission System (Cash Referral Rebate)
# ============================================================

class CommissionWallet(Base):
    """Cash commission wallet for each user — tracks available and pending balance."""
    __tablename__ = "commission_wallet"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, unique=True, index=True)
    balance_usd = Column(Numeric(10, 2), nullable=False, default=0)
    pending_usd = Column(Numeric(10, 2), nullable=False, default=0)
    total_earned_usd = Column(Numeric(10, 2), nullable=False, default=0)
    total_withdrawn_usd = Column(Numeric(10, 2), nullable=False, default=0)
    total_revoked_usd = Column(Numeric(10, 2), nullable=False, default=0)
    paypal_email = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = relationship("User", backref="commission_wallet")


class CommissionRecord(Base):
    """Individual commission record for each qualifying purchase by an invitee."""
    __tablename__ = "commission_record"

    id = Column(Integer, primary_key=True, index=True)
    inviter_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    invitee_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    order_id = Column(String(100), nullable=False, unique=True)
    payment_provider = Column(String(20), nullable=False)
    purchase_amount_usd = Column(Numeric(10, 2), nullable=False)
    tax_rate = Column(Numeric(5, 4), nullable=False, default=0.10)
    tax_amount_usd = Column(Numeric(10, 2), nullable=False)
    net_amount_usd = Column(Numeric(10, 2), nullable=False)
    commission_rate = Column(Numeric(5, 4), nullable=False, default=0.40)
    commission_usd = Column(Numeric(10, 2), nullable=False)
    status = Column(String(20), nullable=False, default="PENDING")  # PENDING / AVAILABLE / REVOKED
    available_at = Column(DateTime, nullable=False)
    source_type = Column(String(20), nullable=False, default="PURCHASE")  # PURCHASE / SUBSCRIBE
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    inviter = relationship("User", foreign_keys=[inviter_id])
    invitee = relationship("User", foreign_keys=[invitee_id])


# ============================================================
# User Posts (UGC — independent from AI-generated Tasks)
# ============================================================

class Post(Base):
    """User-created posts (text, images, video) — independent from AI Task pipeline."""
    __tablename__ = "posts"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    text_content = Column(Text, nullable=True)
    media_type = Column(String(10), nullable=True)       # NULL=text-only, 'IMAGE', 'VIDEO'
    media_urls = Column(JSON, default=[])                 # CDN URLs (1-4 images or 1 video)
    media_s3_keys = Column(JSON, default=[])              # S3 keys for management/deletion
    thumbnail_url = Column(String(500), nullable=True)
    status = Column(String(20), default="PUBLISHED", index=True)    # PUBLISHED / HIDDEN / DELETED
    audit_status = Column(String(20), default="NORMAL", index=True) # NORMAL / BANNED
    like_count = Column(Integer, default=0)
    comment_count = Column(Integer, default=0)
    share_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    owner = relationship("User", backref="posts")


class PostReaction(Base):
    """Emoji reactions on posts (same structure as TaskReaction)."""
    __tablename__ = "post_reactions"
    __table_args__ = (
        UniqueConstraint('post_id', 'user_id', 'reaction', name='uq_post_user_reaction'),
    )

    id = Column(Integer, primary_key=True, index=True)
    post_id = Column(Integer, ForeignKey("posts.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    reaction = Column(String(20), nullable=False)  # like, heart, laugh, cry, lightning
    created_at = Column(DateTime, default=datetime.utcnow)

    post = relationship("Post", backref=backref("reactions", passive_deletes=True))
    user = relationship("User", backref="post_reactions")


class PostComment(Base):
    """Comments on posts with nested replies (max 2 levels)."""
    __tablename__ = "post_comments"

    id = Column(Integer, primary_key=True, index=True)
    post_id = Column(Integer, ForeignKey("posts.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    parent_id = Column(Integer, ForeignKey("post_comments.id", ondelete="CASCADE"), nullable=True, index=True)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    post = relationship("Post", backref=backref("comments", passive_deletes=True))
    user = relationship("User", backref="post_comments")
    parent = relationship("PostComment", remote_side=[id], backref="replies")


class CommissionWithdrawal(Base):
    """Withdrawal request — PayPal payout to user."""
    __tablename__ = "commission_withdrawal"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    amount_usd = Column(Numeric(10, 2), nullable=False)
    paypal_email = Column(String(255), nullable=False)
    payout_batch_id = Column(String(100), nullable=True)
    payout_item_id = Column(String(100), nullable=True)
    status = Column(String(20), nullable=False, default="PENDING")  # PENDING / PROCESSING / COMPLETED / FAILED
    failure_reason = Column(Text, nullable=True)
    requested_at = Column(DateTime, default=datetime.utcnow)
    processed_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)

    user = relationship("User")
