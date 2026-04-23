from sqlalchemy.orm import Session, joinedload
from sqlalchemy import text, func
from . import models, schemas, auth, paypal_utils, stripe_utils
import uuid
import os
import logging
from datetime import datetime, timedelta
from typing import List

logger = logging.getLogger(__name__)

# Credits system configuration
CREDITS_COST_IMAGE = int(os.getenv("CREDITS_COST_IMAGE", "20"))
CREDITS_COST_VIDEO = int(os.getenv("CREDITS_COST_VIDEO", "50"))
CREDITS_COST_V2V_5S = int(os.getenv("CREDITS_COST_V2V_5S", "200"))
CREDITS_COST_V2V_10S = int(os.getenv("CREDITS_COST_V2V_10S", "300"))
CREDITS_COST_V2V_15S = int(os.getenv("CREDITS_COST_V2V_15S", "500"))
CREDITS_WELCOME_BONUS = int(os.getenv("CREDITS_WELCOME_BONUS", "50"))
CREDITS_REFERRAL_SIGNUP_BONUS = int(os.getenv("CREDITS_REFERRAL_SIGNUP_BONUS", "160"))

PLAN_CREDITS = {
    "Silver": 3000,
    "Gold": 6000,
    "Platinum": 15000,
}

# VIP discount rates for credit purchases (percentage off)
VIP_CREDIT_DISCOUNT = {
    0: 0.0,    # Free – no discount
    1: 0.10,   # Silver – 10% off
    2: 0.15,   # Gold – 15% off
    3: 0.20,   # Platinum – 20% off
}


# ─── Site Config Helpers ────────────────────────────────────

# Default config values (used when DB row doesn't exist)
DEFAULT_SITE_CONFIG = {
    "credits_cost_image": "30",
    "credits_cost_video": "60",
    "credits_cost_v2v_5s": "200",
    "credits_cost_v2v_10s": "300",
    "credits_cost_v2v_15s": "500",
    "credits_welcome_bonus": "50",
    "credits_referral_bonus": "160",
    "credits_referral_invitee_bonus": "100",
    "credits_referral_first_task_bonus": "0",
    "credits_referral_first_purchase_bonus": "200",
    "credits_daily_checkin": "30",
    # Daily Task system
    "daily_task_enabled": "1",
    "daily_task_share_reward": "20",
    "daily_task_share_limit": "3",
    "daily_task_share_threshold": "1",
    "daily_task_interact_reward": "20",
    "daily_task_interact_limit": "1",
    "daily_task_interact_threshold": "20",
    "daily_task_be_interacted_reward": "20",
    "daily_task_be_interacted_limit": "5",
    "daily_task_be_interacted_threshold": "10",
    "showcase_video_url": "",
    "showcase_video_title": "New Feature Coming Soon",
    "showcase_video_subtitle": "Stay tuned for something amazing",
    # Achievement system
    "achievement_enabled": "true",
    "ach_CREATE_1_reward": "50",
    "ach_CREATE_50_reward": "200",
    "ach_CREATE_200_reward": "500",
    "ach_CREATE_ALL_reward": "300",
    "ach_SOCIAL_SHARE_10_reward": "100",
    "ach_SOCIAL_COMMENT_50_reward": "150",
    "ach_SOCIAL_FIRST_REACTION_reward": "30",
    "ach_SOCIAL_REACTION_1000_reward": "500",
    "ach_REACTION_LIKE_200_reward": "200",
    "ach_REACTION_HEART_200_reward": "200",
    "ach_REACTION_LAUGH_200_reward": "200",
    "ach_REACTION_CRY_100_reward": "150",
    "ach_REACTION_LIGHTNING_100_reward": "150",
    "ach_REACTION_ALL_50_reward": "500",
    "ach_SOCIAL_DIVERSE_100_reward": "300",
    "ach_CREATE_VIRAL_reward": "300",
    "ach_CHECKIN_30_reward": "100",
    "ach_CHECKIN_STREAK_7_reward": "150",
    "ach_PURCHASE_500_reward": "100",
    "ach_PURCHASE_2000_reward": "200",
    "ach_PURCHASE_5000_reward": "300",
    "ach_PURCHASE_8000_reward": "500",
    "ach_PURCHASE_12000_reward": "800",
    # Referral achievements
    "ach_REFERRAL_5_reward": "500",
    "ach_REFERRAL_20_reward": "2000",
    "ach_REFERRAL_50_reward": "5000",
    # Follower achievements
    "ach_FOLLOWER_10_reward": "100",
    "ach_FOLLOWER_50_reward": "300",
    "ach_FOLLOWER_100_reward": "500",
    # Feature Vote system
    "feature_vote_enabled": "0",                   # 0=off, 1=on
    "feature_vote_round_key": "round_1",           # current voting round
    "feature_vote_option_a_title": "Feature A",
    "feature_vote_option_a_desc": "Description for Feature A",
    "feature_vote_option_a_icon": "🎬",
    "feature_vote_option_b_title": "Feature B",
    "feature_vote_option_b_desc": "Description for Feature B",
    "feature_vote_option_b_icon": "✨",
    "feature_vote_heading": "Which Feature Should We Build Next?",
    "feature_vote_subheading": "We're building two new i2v features. Vote for the one you want first!",
    # Announcement popup
    "announcement_popup_delay_seconds": "3",            # seconds before popup shows after page load
    # External share system
    "external_share_enabled": "0",                     # 0=off, 1=on (admin-only toggle)
    "daily_task_external_share_reward": "20",
    "daily_task_external_share_limit": "1",
    "daily_task_external_share_threshold": "1",
    # Browse task
    "daily_task_browse_reward": "10",
    "daily_task_browse_limit": "4",
    "daily_task_browse_threshold": "5",
    # Ad bonus download
    "ad_download_bonus_limit": "5",          # max ad-bonus downloads per day for free users
    # Bundle system
    "bundle_enabled": "1",
    "bundle_silver_bonus_credits": "800",
    "bundle_gold_bonus_credits": "1500",
    "bundle_platinum_bonus_credits": "3000",
    "bundle_max_per_user": "1",
}


def get_site_config(db: Session, key: str, default: str = "") -> str:
    """Get a single site config value by key."""
    row = db.query(models.SiteConfig).filter(models.SiteConfig.key == key).first()
    if row:
        return row.value
    return DEFAULT_SITE_CONFIG.get(key, default)


def get_site_config_int(db: Session, key: str, default: int = 0) -> int:
    """Get a site config value as int."""
    val = get_site_config(db, key, str(default))
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def set_site_config(db: Session, key: str, value: str, description: str = None):
    """Set a site config value."""
    row = db.query(models.SiteConfig).filter(models.SiteConfig.key == key).first()
    if row:
        row.value = value
        if description is not None:
            row.description = description
    else:
        row = models.SiteConfig(key=key, value=value, description=description)
        db.add(row)
    db.flush()
    return row


def get_all_site_configs(db: Session) -> dict:
    """Get all site config rows as a dict."""
    rows = db.query(models.SiteConfig).all()
    result = dict(DEFAULT_SITE_CONFIG)  # start with defaults
    for row in rows:
        result[row.key] = row.value
    return result



def get_vip_discount_rate(vip_level: int) -> float:
    """Return fractional discount for a given VIP level (0.0 – 1.0)."""
    return VIP_CREDIT_DISCOUNT.get(vip_level, 0.0)


def apply_vip_discount(price_usd: float, vip_level: int) -> float:
    """Return the discounted price rounded to 2 decimal places."""
    rate = get_vip_discount_rate(vip_level)
    return round(price_usd * (1 - rate), 2)

def get_user(db: Session, user_id: int):
    return db.query(models.User).filter(models.User.id == user_id).first()

def get_user_by_id(db: Session, user_id: int): 
    return get_user(db, user_id)

def get_user_by_mobile(db: Session, mobile: str):
    return db.query(models.User).filter(models.User.mobile == mobile).first()

def get_user_by_referral_code(db: Session, referral_code: str):
    return db.query(models.User).filter(models.User.referral_code == referral_code).first()

def get_user_by_email(db: Session, email: str):
    return db.query(models.User).filter(models.User.email == email).first()

def get_user_by_google_id(db: Session, google_id: str):
    return db.query(models.User).filter(models.User.google_id == google_id).first()

def create_user_email(db: Session, user: schemas.EmailRegister):
    hashed_password = auth.get_password_hash(user.password)
    new_referral_code = str(uuid.uuid4())[:8]
    
    db_user = models.User(
        mobile=user.username if user.username else user.email,
        email=user.email,
        password_hash=hashed_password,
        referral_code=new_referral_code,
        is_email_verified=True
    )
    
    if user.referral_code:
        referrer = get_user_by_referral_code(db, user.referral_code)
        if referrer:
            db_user.referred_by_id = referrer.id
            
    db.add(db_user)
    db.commit()
    db.refresh(db_user)
    return db_user

def create_user_google(db: Session, google_info: dict, referral_code: str = None):
    # google_info contains email, google_id, avatar_url, etc.
    new_referral_code = str(uuid.uuid4())[:8]

    # Use email as mobile/username for display and login
    user_email = google_info.get('email')

    db_user = models.User(
        mobile=user_email,
        email=user_email,
        google_id=google_info.get('sub'),
        avatar_url=google_info.get('picture'),
        referral_code=new_referral_code,
        is_email_verified=True
    )
    
    if referral_code:
        referrer = get_user_by_referral_code(db, referral_code)
        if referrer:
            db_user.referred_by_id = referrer.id
            
    db.add(db_user)
    db.commit()
    db.refresh(db_user)
    return db_user

def create_user(db: Session, user: schemas.UserCreate):
    hashed_password = auth.get_password_hash(user.password)
    new_referral_code = str(uuid.uuid4())[:8]
    
    db_user = models.User(
        mobile=user.mobile, 
        password_hash=hashed_password,
        referral_code=new_referral_code
    )
    
    if user.referral_code:
        referrer = get_user_by_referral_code(db, user.referral_code)
        if referrer:
            db_user.referred_by_id = referrer.id
            
    db.add(db_user)
    db.commit()
    db.refresh(db_user)
    return db_user

def log_user_login(db: Session, user_id: int, ip_address: str, user_agent: str = None):
    # Log the login event
    new_log = models.UserLoginLog(
        user_id=user_id,
        ip_address=ip_address,
        user_agent=user_agent
    )
    db.add(new_log)
    
    # Update user snapshot
    user = get_user(db, user_id)
    if user:
        user.last_login_at = datetime.utcnow()
        user.last_login_ip = ip_address
    
    db.commit()

def increment_usage_count(db: Session, user_id: int):
    user = get_user(db, user_id)
    if user:
        user.usage_count += 1
        db.commit()
        db.refresh(user)
    return user

def create_task(db: Session, task: schemas.TaskCreate, user_id: int, input_s3_key: str):
    db_task = models.Task(
        user_id=user_id,
        type=task.type,
        prompt=task.prompt,
        input_s3_key=input_s3_key,
        duration=task.duration if task.type == "VIDEO2VIDEO" else None,
        status="PENDING"
    )
    db.add(db_task)
    db.commit()
    db.refresh(db_task)
    return db_task

def get_task(db: Session, task_id: int, user_id: int = None):
    task = db.query(models.Task).filter(models.Task.id == task_id).first()
    if task and user_id:
        fav = db.query(models.Favorite).filter(models.Favorite.user_id == user_id, models.Favorite.task_id == task.id).first()
        task.is_favorited = True if fav else False
    return task

def get_tasks_by_user(db: Session, user_id: int, skip: int = 0, limit: int = 100, task_type: str = None):
    query = db.query(models.Task).filter(models.Task.user_id == user_id, models.Task.parent_task_id == None)
    if task_type:
        query = query.filter(models.Task.type == task_type)
    tasks = query.order_by(models.Task.created_at.desc()).offset(skip).limit(limit).all()
    for task in tasks:
        fav = db.query(models.Favorite).filter(models.Favorite.user_id == user_id, models.Favorite.task_id == task.id).first()
        task.is_favorited = True if fav else False
    return tasks


def get_tasks_by_user_sorted(db: Session, user_id: int, skip: int = 0, limit: int = 100, task_type: str = None, sort: str = "latest"):
    """Get user's own tasks with sorting options."""
    base_query = db.query(models.Task).filter(
        models.Task.user_id == user_id,
        models.Task.parent_task_id == None
    )
    if task_type and task_type in ("IMAGE", "VIDEO", "VIDEO2VIDEO"):
        base_query = base_query.filter(models.Task.type == task_type)

    if sort == "trending":
        reaction_sub = db.query(
            models.TaskReaction.task_id,
            func.count(models.TaskReaction.id).label("reaction_count")
        ).group_by(models.TaskReaction.task_id).subquery()
        comment_sub = db.query(
            models.TaskComment.task_id,
            func.count(models.TaskComment.id).label("comment_count")
        ).group_by(models.TaskComment.task_id).subquery()
        tasks = base_query.outerjoin(
            reaction_sub, models.Task.id == reaction_sub.c.task_id
        ).outerjoin(
            comment_sub, models.Task.id == comment_sub.c.task_id
        ).order_by(
            (func.coalesce(reaction_sub.c.reaction_count, 0) * 2 + func.coalesce(comment_sub.c.comment_count, 0)).desc(),
            models.Task.created_at.desc()
        ).offset(skip).limit(limit).all()
    elif sort == "most_discussed":
        comment_sub = db.query(
            models.TaskComment.task_id,
            func.count(models.TaskComment.id).label("comment_count")
        ).group_by(models.TaskComment.task_id).subquery()
        tasks = base_query.outerjoin(
            comment_sub, models.Task.id == comment_sub.c.task_id
        ).order_by(
            func.coalesce(comment_sub.c.comment_count, 0).desc(),
            models.Task.created_at.desc()
        ).offset(skip).limit(limit).all()
    elif sort == "most_liked":
        reaction_sub = db.query(
            models.TaskReaction.task_id,
            func.count(models.TaskReaction.id).label("reaction_count")
        ).group_by(models.TaskReaction.task_id).subquery()
        tasks = base_query.outerjoin(
            reaction_sub, models.Task.id == reaction_sub.c.task_id
        ).order_by(
            func.coalesce(reaction_sub.c.reaction_count, 0).desc(),
            models.Task.created_at.desc()
        ).offset(skip).limit(limit).all()
    else:  # latest
        tasks = base_query.order_by(
            models.Task.created_at.desc()
        ).offset(skip).limit(limit).all()

    seen_ids = set()
    unique_tasks = []
    for task in tasks:
        if task.id not in seen_ids:
            seen_ids.add(task.id)
            unique_tasks.append(task)

    for task in unique_tasks:
        fav = db.query(models.Favorite).filter(models.Favorite.user_id == user_id, models.Favorite.task_id == task.id).first()
        task.is_favorited = True if fav else False

    return unique_tasks


def get_active_task_by_user(db: Session, user_id: int):
    return db.query(models.Task).filter(
        models.Task.user_id == user_id,
        models.Task.status.in_(["PENDING", "PROCESSING"])
    ).first()


def get_active_task_by_user_and_type(db: Session, user_id: int, task_type: str):
    """Check if user has an active (PENDING/PROCESSING) task of the given type."""
    return db.query(models.Task).filter(
        models.Task.user_id == user_id,
        models.Task.type == task_type,
        models.Task.status.in_(["PENDING", "PROCESSING"])
    ).first()

def process_payment(db: Session, user_id: int, amount: float, product_type: str):
    user = get_user(db, user_id)
    if not user:
        return None
    
    recharge_tx = models.Transaction(
        user_id=user_id,
        amount=amount,
        currency="USD",
        status="COMPLETED",
        provider="MOCK_PAYMENT", 
        product_type=product_type,
        external_id=f"MOCK_{str(uuid.uuid4())}"
    )
    db.add(recharge_tx)
    
    user.balance += amount 
    if amount >= 49.0:
        user.is_vip = 3
    elif amount >= 19.0:
        user.is_vip = 2
    else:
        user.is_vip = 1
    
    # Referral purchase rewards temporarily disabled
    # if user.referred_by_id:
    #     referrer_l1 = get_user(db, user.referred_by_id)
    #     if referrer_l1:
    #         comm_l1 = amount * 0.10
    #         referrer_l1.balance += comm_l1
    #         referrer_l1.commission_total += comm_l1
    #         
    #         # Level 2 referral commission temporarily disabled
    #         # if referrer_l1.referred_by_id:
    #         #     referrer_l2 = get_user(db, referrer_l1.referred_by_id)
    #         #     if referrer_l2:
    #         #         comm_l2 = amount * 0.05
    #         #         referrer_l2.balance += comm_l2
    #         #         referrer_l2.commission_total += comm_l2
    
    db.commit()
    db.refresh(user)
    return user

def toggle_favorite(db: Session, user_id: int, task_id: int):
    fav = db.query(models.Favorite).filter(models.Favorite.user_id == user_id, models.Favorite.task_id == task_id).first()
    if fav:
        db.delete(fav)
        db.commit()
        return False
    else:
        new_fav = models.Favorite(user_id=user_id, task_id=task_id)
        db.add(new_fav)
        db.commit()
        return True

def toggle_share(db: Session, user_id: int, task_id: int):
    task = get_task(db, task_id)
    if task and task.user_id == user_id:
        task.is_public = not task.is_public
        # Reset audit status to NORMAL if user re-shares, or keep BANNED?
        # Usually if user shares again, we might want to re-audit or keep it strictly banned.
        # Simple logic: If banned, user cannot simple unshare and reshare to unban.
        # But here we simply toggle visibility.
        db.commit()
        db.refresh(task)
        return task.is_public
    return None

def delete_task(db: Session, task_id: int, user_id: int):
    task = db.query(models.Task).filter(models.Task.id == task_id, models.Task.user_id == user_id).first()
    if not task:
        return False
    try:
        # Collect all task IDs to delete (parent + children)
        child_ids = [c.id for c in db.query(models.Task.id).filter(models.Task.parent_task_id == task_id).all()]
        all_task_ids = child_ids + [task_id]
        # Delete all FK-dependent records for all affected tasks
        db.query(models.UserDownloadRecord).filter(models.UserDownloadRecord.task_id.in_(all_task_ids)).delete(synchronize_session=False)
        db.query(models.Favorite).filter(models.Favorite.task_id.in_(all_task_ids)).delete(synchronize_session=False)
        db.query(models.TaskReaction).filter(models.TaskReaction.task_id.in_(all_task_ids)).delete(synchronize_session=False)
        db.query(models.TaskComment).filter(models.TaskComment.task_id.in_(all_task_ids)).delete(synchronize_session=False)
        # Delete child tasks (V2V sub-tasks)
        if child_ids:
            db.query(models.Task).filter(models.Task.parent_task_id == task_id).delete(synchronize_session=False)
        # Delete the task itself
        db.delete(task)
        # Decrement usage_count so displayed task count stays accurate
        user = get_user(db, user_id)
        if user and user.usage_count > 0:
            user.usage_count -= 1
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise

def delete_user_account(db: Session, user_id: int):
    """Delete a user and all associated data, record email/mobile for cooldown.
    Returns (True, None) on success, (False, error_msg) on failure."""
    user = get_user(db, user_id)
    if not user:
        return False, "User not found"

    # Cancel active PayPal subscription before deleting account
    paypal_cancel_ok = True
    if user.paypal_subscription_id:
        try:
            paypal_utils.cancel_subscription(
                user.paypal_subscription_id,
                reason="User deleted account"
            )
            print(f"PayPal subscription {user.paypal_subscription_id} cancelled for user {user_id}", flush=True)
        except Exception as e:
            paypal_cancel_ok = False
            logger.warning(f"Failed to cancel PayPal subscription {user.paypal_subscription_id} for user {user_id}: {e}")

    # Cancel active Stripe subscription before deleting account
    stripe_cancel_ok = True
    if user.stripe_subscription_id:
        try:
            stripe_utils.cancel_subscription(user.stripe_subscription_id)
            print(f"Stripe subscription {user.stripe_subscription_id} cancelled for user {user_id}", flush=True)
        except Exception as e:
            stripe_cancel_ok = False
            logger.warning(f"Failed to cancel Stripe subscription {user.stripe_subscription_id} for user {user_id}: {e}")

    # Even if cancellation failed, clear subscription fields so webhooks can't match this user
    if not paypal_cancel_ok or not stripe_cancel_ok:
        logger.warning(f"Subscription cancellation had failures for user {user_id}, clearing sub IDs to prevent ghost grants")
    user.paypal_subscription_id = None
    user.stripe_subscription_id = None
    user.is_vip = 0
    user.subscription_plan_id = None
    db.flush()

    try:
        # Record email/mobile in deleted_accounts for 15-day cooldown
        if user.email or user.mobile:
            deleted_record = models.DeletedAccount(
                email=user.email,
                mobile=user.mobile if user.mobile and not user.mobile.startswith("G_") else None,
            )
            db.add(deleted_record)

        # --- Collect task IDs for cascading cleanup ---
        user_task_ids = [t.id for t in db.query(models.Task.id).filter(models.Task.user_id == user_id).all()]

        # Delete task-related data first (references tasks.id)
        if user_task_ids:
            db.query(models.UserDownloadRecord).filter(models.UserDownloadRecord.task_id.in_(user_task_ids)).delete(synchronize_session=False)
            db.query(models.TaskReaction).filter(models.TaskReaction.task_id.in_(user_task_ids)).delete(synchronize_session=False)
            db.query(models.TaskComment).filter(models.TaskComment.task_id.in_(user_task_ids)).delete(synchronize_session=False)
            db.query(models.ExternalShare).filter(models.ExternalShare.task_id.in_(user_task_ids)).delete(synchronize_session=False)

        # Delete user-level records that reference tasks or users
        db.query(models.UserDownloadRecord).filter(models.UserDownloadRecord.user_id == user_id).delete()
        db.query(models.TaskReaction).filter(models.TaskReaction.user_id == user_id).delete()
        db.query(models.TaskComment).filter(models.TaskComment.user_id == user_id).delete()
        db.query(models.ExternalShare).filter(models.ExternalShare.user_id == user_id).delete()
        db.query(models.Favorite).filter(models.Favorite.user_id == user_id).delete()

        # Delete tasks (children first to avoid FK on parent_task_id)
        db.query(models.Task).filter(models.Task.user_id == user_id, models.Task.parent_task_id != None).delete(synchronize_session=False)
        db.query(models.Task).filter(models.Task.user_id == user_id).delete()

        # Preserve transactions for revenue stats (email users only) — nullify user_id instead of deleting
        if user.email:
            db.query(models.Transaction).filter(models.Transaction.user_id == user_id).update({"user_id": None})
            db.query(models.CreditTransaction).filter(models.CreditTransaction.user_id == user_id).update({"user_id": None})
        else:
            db.query(models.Transaction).filter(models.Transaction.user_id == user_id).delete()
            db.query(models.CreditTransaction).filter(models.CreditTransaction.user_id == user_id).delete()

        # Delete notifications (both as recipient and actor)
        db.query(models.Notification).filter(models.Notification.user_id == user_id).delete()
        db.query(models.Notification).filter(models.Notification.actor_id == user_id).update({"actor_id": None})

        # Delete follow relationships (both directions)
        db.query(models.UserFollow).filter(models.UserFollow.follower_id == user_id).delete()
        db.query(models.UserFollow).filter(models.UserFollow.following_id == user_id).delete()

        # Delete login logs
        db.query(models.UserLoginLog).filter(models.UserLoginLog.user_id == user_id).delete()
        # Delete chat messages
        db.query(models.ChatMessage).filter(models.ChatMessage.user_id == user_id).delete()
        # Delete user events
        db.query(models.UserEvent).filter(models.UserEvent.user_id == user_id).delete()
        # Delete user credit account
        db.query(models.UserCredit).filter(models.UserCredit.user_id == user_id).delete()

        # Delete incentive data
        db.query(models.UserCheckin).filter(models.UserCheckin.user_id == user_id).delete()
        db.query(models.UserCheckinStatus).filter(models.UserCheckinStatus.user_id == user_id).delete()
        db.query(models.UserMilestone).filter(models.UserMilestone.user_id == user_id).delete()
        db.query(models.StreakBonusClaim).filter(models.StreakBonusClaim.user_id == user_id).delete()

        # Delete feature votes
        db.query(models.FeatureVote).filter(models.FeatureVote.user_id == user_id).delete()

        # Delete spin data
        db.query(models.SpinRecord).filter(models.SpinRecord.user_id == user_id).delete()
        db.query(models.SpinPurchase).filter(models.SpinPurchase.user_id == user_id).delete()
        db.query(models.UserSpinBalance).filter(models.UserSpinBalance.user_id == user_id).delete()

        # Delete daily tasks & achievements
        db.query(models.DailyTaskProgress).filter(models.DailyTaskProgress.user_id == user_id).delete()
        db.query(models.UserAchievement).filter(models.UserAchievement.user_id == user_id).delete()

        # Delete intro subscription records
        db.query(models.UserIntroSubscription).filter(models.UserIntroSubscription.user_id == user_id).delete()

        # Clear referral references
        db.query(models.User).filter(models.User.referred_by_id == user_id).update({"referred_by_id": None})

        # Delete user
        db.delete(user)
        db.commit()
        return True, None
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to delete user {user_id}: {e}")
        return False, "Failed to delete account, please try again"


def check_deleted_account_cooldown(db: Session, email: str = None, mobile: str = None):
    """Check if an email or mobile was deleted within the last 15 days.
    Returns the remaining days if in cooldown, otherwise None."""
    cooldown_days = 15
    cutoff = datetime.utcnow() - timedelta(days=cooldown_days)
    
    record = None
    if email:
        record = db.query(models.DeletedAccount).filter(
            models.DeletedAccount.email == email,
            models.DeletedAccount.deleted_at >= cutoff
        ).order_by(models.DeletedAccount.deleted_at.desc()).first()
    
    if not record and mobile:
        record = db.query(models.DeletedAccount).filter(
            models.DeletedAccount.mobile == mobile,
            models.DeletedAccount.deleted_at >= cutoff
        ).order_by(models.DeletedAccount.deleted_at.desc()).first()
    
    if record:
        remaining = cooldown_days - (datetime.utcnow() - record.deleted_at).days
        return max(remaining, 1)  # At least 1 day remaining
    return None

def get_favorites(db: Session, user_id: int, skip: int = 0, limit: int = 100, task_type: str = None):
    query = db.query(models.Favorite).filter(models.Favorite.user_id == user_id)
    if task_type:
        query = query.join(models.Task, models.Favorite.task_id == models.Task.id).filter(models.Task.type == task_type)
    favorites = query.order_by(models.Favorite.created_at.desc()).offset(skip).limit(limit).all()
    tasks = []
    for fav in favorites:
        task = fav.task
        task.is_favorited = True
        tasks.append(task)
    return tasks


def get_favorites_sorted(db: Session, user_id: int, skip: int = 0, limit: int = 100, task_type: str = None, sort: str = "latest"):
    """Get user's favorite tasks with sorting options."""
    base_query = db.query(models.Task).join(
        models.Favorite, models.Favorite.task_id == models.Task.id
    ).filter(models.Favorite.user_id == user_id)

    if task_type and task_type in ("IMAGE", "VIDEO", "VIDEO2VIDEO"):
        base_query = base_query.filter(models.Task.type == task_type)

    if sort == "trending":
        reaction_sub = db.query(
            models.TaskReaction.task_id,
            func.count(models.TaskReaction.id).label("reaction_count")
        ).group_by(models.TaskReaction.task_id).subquery()
        comment_sub = db.query(
            models.TaskComment.task_id,
            func.count(models.TaskComment.id).label("comment_count")
        ).group_by(models.TaskComment.task_id).subquery()
        tasks = base_query.outerjoin(
            reaction_sub, models.Task.id == reaction_sub.c.task_id
        ).outerjoin(
            comment_sub, models.Task.id == comment_sub.c.task_id
        ).order_by(
            (func.coalesce(reaction_sub.c.reaction_count, 0) * 2 + func.coalesce(comment_sub.c.comment_count, 0)).desc(),
            models.Task.created_at.desc()
        ).offset(skip).limit(limit).all()
    elif sort == "most_discussed":
        comment_sub = db.query(
            models.TaskComment.task_id,
            func.count(models.TaskComment.id).label("comment_count")
        ).group_by(models.TaskComment.task_id).subquery()
        tasks = base_query.outerjoin(
            comment_sub, models.Task.id == comment_sub.c.task_id
        ).order_by(
            func.coalesce(comment_sub.c.comment_count, 0).desc(),
            models.Task.created_at.desc()
        ).offset(skip).limit(limit).all()
    elif sort == "most_liked":
        reaction_sub = db.query(
            models.TaskReaction.task_id,
            func.count(models.TaskReaction.id).label("reaction_count")
        ).group_by(models.TaskReaction.task_id).subquery()
        tasks = base_query.outerjoin(
            reaction_sub, models.Task.id == reaction_sub.c.task_id
        ).order_by(
            func.coalesce(reaction_sub.c.reaction_count, 0).desc(),
            models.Task.created_at.desc()
        ).offset(skip).limit(limit).all()
    else:  # latest
        tasks = base_query.order_by(
            models.Favorite.created_at.desc()
        ).offset(skip).limit(limit).all()

    seen_ids = set()
    unique_tasks = []
    for task in tasks:
        if task.id not in seen_ids:
            seen_ids.add(task.id)
            task.is_favorited = True
            unique_tasks.append(task)

    return unique_tasks

def get_community_tasks(db: Session, user_id: int, skip: int = 0, limit: int = 100):
    tasks = db.query(models.Task).options(joinedload(models.Task.owner)).filter(
        models.Task.is_public == True,
        models.Task.audit_status == "NORMAL"
    ).order_by(models.Task.created_at.desc()).offset(skip).limit(limit).all()
    
    for task in tasks:
        fav = db.query(models.Favorite).filter(models.Favorite.user_id == user_id, models.Favorite.task_id == task.id).first()
        task.is_favorited = True if fav else False
    return tasks

# --- Subscription Logic ---

def get_vip_level_from_plan(plan_id: str) -> int:
    """Map a PayPal plan ID to a VIP level (0=Free, 1=Silver, 2=Gold, 3=Platinum).
    Returns 0 for unrecognized plans to avoid accidentally granting VIP access.
    """
    # Hardcoded plan IDs — primary source of truth (env vars may not be loaded)
    PLAN_MAPPING = {
        # === Live regular plans ===
        'P-7G4974746C833314HNFUMG6I': 1,   # Silver $14.99/mo
        'P-53C35284VR599534PNFUMHQI': 2,   # Gold $29.99/mo
        'P-50V22624WV006761SNFUMH6I': 3,   # Platinum $59.99/mo
        # === Live intro (first-month discount) plans ===
        'P-0H304971YV4638822NHB732I': 1,   # Silver Intro
        'P-8T0341526Y846102SNHFAABA': 2,   # Gold Intro (fixed: MONTH trial)
        'P-61809377W79204919NHFAABA': 3,   # Platinum Intro (fixed: MONTH trial)
        # === Old broken intro plans (1-DAY trial, deactivated 2026-03-30) ===
        'P-76235229X0725800VNHB74HY': 2,   # Old Gold Intro (1-DAY trial bug)
        'P-0P722655VH890391UNHB74UI': 3,   # Old Platinum Intro (1-DAY trial bug)
        # === Special plans ===
        'P-9TJ08425002563445NFYDKLQ': 1,   # DayPass $0.99
        'P-4S787754CA686461LNF6CNMY': 3,   # Forever/Lifetime $99
        # === Old sandbox / test plans ===
        'P-8H060908180742629NFPSPGA': 1,   # Sandbox Silver
        'P-0GK01867602047920NFPSPGI': 2,   # Sandbox Gold
        'P-4X241456D8036660FNFPSPGQ': 3,   # Sandbox Platinum
        'P-2B896089754651313NFPT2FI': 3,   # Old sandbox Platinum
        'P-47G818211R081420UNFPTZXI': 2,   # Old intro Gold
        'P-26D44821VM636753PNFORLCA': 2,   # Old test Gold
        'P-TEST_SILVER_PLAN_ID': 1,
        'P-TEST-GOLD': 2,
        'P-TEST_PLATINUM_PLAN_ID': 3,
        # === Manual / admin shorthand ===
        'vip1': 1,
        'vip2': 2,
        'vip3': 3,
    }

    level = PLAN_MAPPING.get(plan_id)
    if level is not None:
        return level

    # Fallback: check env vars in case new plan IDs were added to .env
    ENV_PLAN_MAPPING = {
        os.getenv('NEXT_PUBLIC_PAYPAL_PLAN_ID_SILVER'): 1,
        os.getenv('NEXT_PUBLIC_PAYPAL_PLAN_ID_GOLD'): 2,
        os.getenv('NEXT_PUBLIC_PAYPAL_PLAN_ID_PLATINUM'): 3,
        os.getenv('PAYPAL_PLAN_ID_SILVER_INTRO'): 1,
        os.getenv('PAYPAL_PLAN_ID_GOLD_INTRO'): 2,
        os.getenv('PAYPAL_PLAN_ID_PLATINUM_INTRO'): 3,
    }
    level = ENV_PLAN_MAPPING.get(plan_id)
    if level is not None:
        return level

    print(f"WARNING: Unknown plan_id '{plan_id}' — defaulting to VIP level 0 (Free)")
    return 0

def update_user_subscription(db: Session, user_id: int, subscription_id: str, plan_id: str, status: str, expiry_date: datetime = None):
    user = get_user(db, user_id)
    if user:
        if user.paypal_subscription_id and user.paypal_subscription_id != subscription_id:
            print(f"Cancelling old subscription {user.paypal_subscription_id} for user {user.id}")
            paypal_utils.cancel_subscription(user.paypal_subscription_id)

        user.paypal_subscription_id = subscription_id
        user.subscription_plan_id = plan_id
        
        vip_level = get_vip_level_from_plan(plan_id)
        
        if vip_level == 0 and plan_id not in (None, '', 'unknown_wh'):
            print(f"WARNING: plan_id '{plan_id}' resolved to VIP 0 for user {user_id}. Check PLAN_MAPPING!", flush=True)
        
        if status == 'ACTIVE':
            # Payment confirmed — always set VIP level from plan
            user.is_vip = vip_level
            print(f"ACTIVE: Set VIP {vip_level} for user {user_id} (plan={plan_id})", flush=True)
            if expiry_date:
                user.subscription_end_date = expiry_date
            else:
                user.subscription_end_date = datetime.utcnow() + timedelta(days=30)
        elif status == 'APPROVED':
            # User approved but PayPal hasn't charged yet.
            # Do NOT grant VIP until payment is actually completed.
            # VIP and credits will be granted later via PAYMENT.SALE.COMPLETED webhook.
            print(f"APPROVED: Subscription saved for user {user_id} but VIP NOT granted (awaiting payment)", flush=True)
            
        db.commit()
        db.refresh(user)
    return user

def get_user_by_subscription_id(db: Session, subscription_id: str):
    return db.query(models.User).filter(models.User.paypal_subscription_id == subscription_id).first()

def renew_user_subscription_via_webhook(db: Session, subscription_id: str, plan_id: str = None, new_end_date = None, transaction_id: str = None, amount: float = 0.0, currency: str = 'USD'):
    user = get_user_by_subscription_id(db, subscription_id)
    if user:
        if transaction_id:
            existing_tx = db.query(models.Transaction).filter(models.Transaction.external_id == transaction_id).first()
            if not existing_tx:
                print(f"Webhook: Recording transaction {transaction_id} for sub {subscription_id}", flush=True)
                new_tx = models.Transaction(
                    user_id=user.id,
                    amount=amount,
                    currency=currency,
                    status="COMPLETED",
                    provider="PAYPAL",
                    external_id=transaction_id,
                    product_type="SUBSCRIPTION"
                )
                db.add(new_tx)

        if plan_id:
             user.subscription_plan_id = plan_id
             user.is_vip = get_vip_level_from_plan(plan_id)
        elif user.subscription_plan_id:
             user.is_vip = get_vip_level_from_plan(user.subscription_plan_id)
        else:
             # Try to resolve plan from PayPal API instead of hardcoding
             try:
                 sub_details = paypal_utils.verify_subscription(subscription_id)
                 resolved_plan_id = sub_details.get("plan_id")
                 if resolved_plan_id:
                     user.subscription_plan_id = resolved_plan_id
                     user.is_vip = get_vip_level_from_plan(resolved_plan_id)
                     print(f"Webhook: Resolved plan_id={resolved_plan_id} from PayPal for sub {subscription_id}", flush=True)
                 else:
                     print(f"WARNING: Cannot determine VIP level for sub {subscription_id}, keeping current is_vip={user.is_vip}", flush=True)
             except Exception as e:
                 print(f"WARNING: Failed to resolve plan from PayPal for sub {subscription_id}: {e}. Keeping current is_vip={user.is_vip}", flush=True)
        
        if new_end_date:
            user.subscription_end_date = new_end_date
        else:
            # Check plan specific duration
            active_plan = plan_id or user.subscription_plan_id
            
            try:
                print(f"Webhook: Syncing expire date for {subscription_id}", flush=True)
                sub_details = paypal_utils.verify_subscription(subscription_id)
                billing_info = sub_details.get("billing_info", {})
                next_billing_str = billing_info.get("next_billing_time")
                
                if next_billing_str:
                    dt_str = next_billing_str.rstrip('Z')
                    next_billing = datetime.fromisoformat(dt_str)
                    user.subscription_end_date = next_billing
                    print(f"Webhook: Synced expiry for {subscription_id} to {next_billing}", flush=True)
                else:
                    raise Exception("No next_billing_time in PayPal response")

            except Exception as e:
                print(f"Webhook: Failed to sync with PayPal ({e}), falling back to default duration", flush=True)
                current_expiry = user.subscription_end_date or datetime.utcnow()
                if current_expiry < datetime.utcnow():
                     current_expiry = datetime.utcnow()
                     
                # Fallback for Monthly Plans
                remaining = (user.subscription_end_date - datetime.utcnow()) if user.subscription_end_date else timedelta(0)
                if remaining > timedelta(days=20):
                     print(f"Webhook: Monthly Plan already active (expires in {remaining}), skipping extension.", flush=True)
                else:
                     user.subscription_end_date = current_expiry + timedelta(days=30)
                     print(f"Webhook: Extended Monthly Plan by 30 days.", flush=True)
            
        # NOTE: caller is responsible for db.commit()
    return user

def cancel_user_subscription_via_webhook(db: Session, subscription_id: str):
    user = get_user_by_subscription_id(db, subscription_id)
    if user:
         print(f"Webhook: Subscription {subscription_id} cancelled for user {user.id}. VIP kept until expiry.", flush=True)
         # Do NOT remove VIP immediately — let it expire at subscription_end_date.
         # The scheduled job / next login check will demote when subscription_end_date passes.
         # Clear the subscription link so no further renewals are processed.
         user.paypal_subscription_id = None
         db.commit()
    return user

def process_refund_via_webhook(db: Session, subscription_id: str, amount: float, currency: str, transaction_id: str, sale_id: str = None):
    user = get_user_by_subscription_id(db, subscription_id)
    if not user and sale_id:
        original_tx = db.query(models.Transaction).filter(models.Transaction.external_id == sale_id).first()
        if original_tx:
            user = get_user(db, original_tx.user_id)
            
    if user:
        print(f"Processing refund for user {user.id}")
        user.is_vip = 0
        
        existing = db.query(models.Transaction).filter(models.Transaction.external_id == transaction_id).first()
        if not existing:
            refund_tx = models.Transaction(
                user_id=user.id,
                amount=-abs(amount),
                currency=currency,
                status="REFUNDED",
                provider="PAYPAL",
                external_id=transaction_id,
                product_type="SUBSCRIPTION_REFUND"
            )
            db.add(refund_tx)
        
        # Deduct credits on refund
        try:
            refund_credits_via_webhook(db, user, amount, transaction_id)
        except Exception as e:
            print(f"Error deducting credits on refund: {e}")
            
        db.commit()
        db.refresh(user)
    else:
        print(f"Could not find user for refund: sub_id={subscription_id}, sale_id={sale_id}")
    return user

def check_fingerprint_limit(db: Session, fingerprint_id: str, limit: int = 10):
    usage = db.query(models.DeviceFingerprint).filter(models.DeviceFingerprint.fingerprint_id == fingerprint_id).first()
    if usage and usage.count >= limit:
         return False
    return True

def increment_fingerprint_usage(db: Session, fingerprint_id: str):
    usage = db.query(models.DeviceFingerprint).filter(models.DeviceFingerprint.fingerprint_id == fingerprint_id).first()
    if not usage:
        usage = models.DeviceFingerprint(fingerprint_id=fingerprint_id, count=0)
        db.add(usage)
    
    usage.count += 1
    db.commit()
    db.refresh(usage)
    return usage


def get_daily_registrations(db: Session, year: int, month: int):
    import calendar
    from collections import defaultdict
    from sqlalchemy import func
    
    start_date = datetime(year, month, 1)
    if month == 12:
        end_date = datetime(year + 1, 1, 1)
    else:
        end_date = datetime(year, month + 1, 1)

    # Email-only user IDs subquery
    email_user_ids = db.query(models.User.id).filter(models.User.email.isnot(None)).subquery()

    # 1. Registrations (email users only)
    users = db.query(models.User).filter(
        models.User.created_at >= start_date,
        models.User.created_at < end_date,
        models.User.email.isnot(None)
    ).all()

    stats_registrations = defaultdict(int)
    for u in users:
        if u.created_at:
            day_key = u.created_at.strftime("%Y-%m-%d")
            stats_registrations[day_key] += 1

    # 2. Paid Users & Revenue (email users only)
    transactions = db.query(models.Transaction).filter(
        models.Transaction.created_at >= start_date,
        models.Transaction.created_at < end_date,
        models.Transaction.status == 'COMPLETED',
        models.Transaction.user_id.in_(email_user_ids)
    ).all()
    
    stats_paid_users = defaultdict(set)
    stats_revenue = defaultdict(float)
    
    for tx in transactions:
        if tx.created_at:
            day_key = tx.created_at.strftime("%Y-%m-%d")
            stats_paid_users[day_key].add(tx.user_id)
            stats_revenue[day_key] += tx.amount

    num_days = calendar.monthrange(year, month)[1]
    results = []
    for day in range(1, num_days + 1):
        date_str = f"{year}-{month:02d}-{day:02d}"
        results.append({
            "date": date_str, 
            "count": stats_registrations.get(date_str, 0),
            "paid_user_count": len(stats_paid_users.get(date_str, set())),
            "total_revenue": round(stats_revenue.get(date_str, 0.0), 2)
        })
    return results


# --- User Event Tracking ---

def create_user_event(db: Session, event_name: str, user_id: int = None, event_params: str = None, session_id: str = None, ip_address: str = None, user_agent: str = None):
    db_event = models.UserEvent(
        user_id=user_id,
        event_name=event_name,
        event_params=event_params,
        session_id=session_id,
        ip_address=ip_address,
        user_agent=user_agent
    )
    db.add(db_event)
    db.commit()
    db.refresh(db_event)
    return db_event


# ============================================================
# Credits System CRUD
# ============================================================

def get_or_create_user_credit(db: Session, user_id: int) -> models.UserCredit:
    """Get or lazily create a UserCredit row for a user."""
    uc = db.query(models.UserCredit).filter(models.UserCredit.user_id == user_id).first()
    if not uc:
        uc = models.UserCredit(user_id=user_id, credits=0)
        db.add(uc)
        db.commit()
        db.refresh(uc)
    return uc


def get_user_credits(db: Session, user_id: int) -> dict:
    """Return credit summary for a user, including free/paid breakdown and expiration info."""
    # First, expire any overdue free credits
    expire_free_credits(db, user_id)

    uc = get_or_create_user_credit(db, user_id)

    # Find the earliest expiration date among remaining unexpired free credit transactions
    nearest_expiry = None
    nearest_expiry_amount = 0
    if uc.free_credits > 0:
        # Find the nearest expiry date (UTC midnight boundary)
        nearest_expiry_dt = db.query(func.min(models.CreditTransaction.expires_at)).filter(
            models.CreditTransaction.user_id == user_id,
            models.CreditTransaction.is_free == True,
            models.CreditTransaction.amount > 0,
            models.CreditTransaction.expires_at != None,
            models.CreditTransaction.expires_at > datetime.utcnow(),
        ).scalar()
        if nearest_expiry_dt:
            nearest_expiry = nearest_expiry_dt.isoformat() + "Z"
            # Sum ALL credits expiring on the same day (UTC midnight boundary)
            day_start = nearest_expiry_dt.replace(hour=0, minute=0, second=0, microsecond=0)
            day_end = day_start + timedelta(days=1)
            nearest_expiry_amount = db.query(
                func.coalesce(func.sum(models.CreditTransaction.amount), 0)
            ).filter(
                models.CreditTransaction.user_id == user_id,
                models.CreditTransaction.is_free == True,
                models.CreditTransaction.amount > 0,
                models.CreditTransaction.expires_at >= day_start,
                models.CreditTransaction.expires_at < day_end,
            ).scalar()
            # Cap at actual free_credits remaining
            nearest_expiry_amount = min(int(nearest_expiry_amount), max(uc.free_credits, 0))

    return {
        "credits": uc.credits,
        "free_credits": max(uc.free_credits, 0),
        "paid_credits": max(uc.paid_credits, 0),
        "credits_total_purchased": uc.credits_total_purchased,
        "credits_total_earned": uc.credits_total_earned,
        "credits_total_spent": uc.credits_total_spent,
        "nearest_expiry": nearest_expiry,
        "nearest_expiry_amount": nearest_expiry_amount,
    }


def expire_free_credits(db: Session, user_id: int):
    """Expire free credits that have passed their expiration date.

    Uses a simple, correct formula:
      expire_amount = max(free_credits - valid_free_income, 0)

    If the user's tracked free_credits exceeds the sum of still-valid free
    income, the excess must have come from since-expired income and should
    be removed.  This avoids the old bug where spending transactions (always
    marked is_free=True regardless of actual bucket) inflated the "free spent"
    total and caused valid free credits to be incorrectly expired.
    """

    uc = db.query(models.UserCredit).filter(models.UserCredit.user_id == user_id).with_for_update().first()
    if not uc or uc.free_credits <= 0:
        return

    # Capture a single timestamp to avoid inconsistency if this runs near midnight
    now = datetime.utcnow()

    # Quick check: does any expired free income exist at all?
    has_expired = db.query(func.coalesce(func.sum(models.CreditTransaction.amount), 0)).filter(
        models.CreditTransaction.user_id == user_id,
        models.CreditTransaction.is_free == True,
        models.CreditTransaction.amount > 0,
        models.CreditTransaction.expires_at != None,
        models.CreditTransaction.expires_at <= now,
    ).scalar()

    if has_expired <= 0:
        return

    # Sum still-valid free income (not yet expired)
    valid_free_income = db.query(func.coalesce(func.sum(models.CreditTransaction.amount), 0)).filter(
        models.CreditTransaction.user_id == user_id,
        models.CreditTransaction.is_free == True,
        models.CreditTransaction.amount > 0,
        (models.CreditTransaction.expires_at == None) | (models.CreditTransaction.expires_at > now),
    ).scalar()

    # Expire amount = free balance beyond what valid income can support.
    # If free_credits > valid_free_income, the excess came from expired
    # income that wasn't spent — that's what should be expired.
    expire_amount = max(uc.free_credits - int(valid_free_income), 0)

    if expire_amount <= 0:
        return

    uc.free_credits -= expire_amount
    uc.credits -= expire_amount

    tx = models.CreditTransaction(
        user_id=user_id,
        amount=-expire_amount,
        balance_after=uc.credits,
        type="EXPIRED",
        is_free=True,
        description=f"Free credits expired ({expire_amount} credits)",
    )
    db.add(tx)
    db.commit()


def expire_all_free_credits(db: Session) -> int:
    """Batch-expire overdue free credits for ALL users.

    Uses a pre-filtered query to only process users whose free_credits
    actually exceeds their valid (unexpired) free income — skipping users
    that have expired income records but no actual balance to reclaim.

    Returns the number of users whose credits were actually expired.
    """
    now = datetime.utcnow()

    # Pre-calculate which users truly need expiry using a single SQL query:
    # Only select users where free_credits > sum of still-valid free income.
    candidates = db.execute(text("""
        WITH valid_free AS (
            SELECT user_id, COALESCE(SUM(amount), 0) AS valid_income
            FROM credit_transactions
            WHERE is_free = true AND amount > 0
              AND (expires_at IS NULL OR expires_at > :now)
            GROUP BY user_id
        )
        SELECT uc.user_id
        FROM user_credits uc
        LEFT JOIN valid_free vf ON vf.user_id = uc.user_id
        WHERE uc.free_credits > 0
          AND uc.free_credits > COALESCE(vf.valid_income, 0)
    """), {"now": now}).fetchall()

    expired_count = 0
    total_credits_expired = 0
    for (uid,) in candidates:
        try:
            uc_before = db.query(models.UserCredit).filter(
                models.UserCredit.user_id == uid
            ).first()
            before_free = uc_before.free_credits if uc_before else 0

            expire_free_credits(db, uid)

            uc_after = db.query(models.UserCredit).filter(
                models.UserCredit.user_id == uid
            ).first()
            after_free = uc_after.free_credits if uc_after else 0
            diff = before_free - after_free
            if diff > 0:
                expired_count += 1
                total_credits_expired += diff
        except Exception as e:
            db.rollback()
            logger.error(f"[expire_all] Error expiring credits for user {uid}: {e}")

    logger.info(
        f"[expire_all] Batch expiry complete: {expired_count} users, "
        f"{total_credits_expired} credits expired "
        f"(scanned {len(candidates)} candidates)"
    )
    return expired_count


def check_and_run_missed_expiry(db: Session) -> int:
    """Catch-up mechanism: run if today's midnight expiry was missed.

    Checks whether any EXPIRED transaction exists for today (UTC).
    If not, runs the batch expiry. This is called on application startup
    to handle cases where the server was down at midnight.

    Returns the number of users expired, or -1 if expiry already ran today.
    """
    today_has_run = db.execute(text("""
        SELECT EXISTS(
            SELECT 1 FROM credit_transactions
            WHERE type = 'EXPIRED'
              AND created_at::date = CURRENT_DATE
        )
    """)).scalar()

    # Also check: are there any users that actually need expiry right now?
    needs_expiry = db.execute(text("""
        WITH valid_free AS (
            SELECT user_id, COALESCE(SUM(amount), 0) AS valid_income
            FROM credit_transactions
            WHERE is_free = true AND amount > 0
              AND (expires_at IS NULL OR expires_at > NOW())
            GROUP BY user_id
        )
        SELECT EXISTS(
            SELECT 1 FROM user_credits uc
            LEFT JOIN valid_free vf ON vf.user_id = uc.user_id
            WHERE uc.free_credits > 0
              AND uc.free_credits > COALESCE(vf.valid_income, 0)
        )
    """)).scalar()

    if not needs_expiry:
        logger.info("[startup_expiry] No users need credit expiry — skipping")
        return -1

    if today_has_run:
        logger.info("[startup_expiry] Midnight expiry already ran, but found pending users — running catch-up")
    else:
        logger.info("[startup_expiry] Midnight expiry missed today — running catch-up")

    return expire_all_free_credits(db)


def get_credit_history(db: Session, user_id: int, skip: int = 0, limit: int = 20):
    """Return paginated credit transactions for a user."""
    total = db.query(models.CreditTransaction).filter(models.CreditTransaction.user_id == user_id).count()
    items = db.query(models.CreditTransaction).filter(
        models.CreditTransaction.user_id == user_id
    ).order_by(models.CreditTransaction.created_at.desc()).offset(skip).limit(limit).all()
    return {"items": items, "total": total}


def add_credit_transaction(db: Session, user_id: int, amount: int, tx_type: str, description: str = None, related_task_id: int = None, related_order_id: str = None) -> models.CreditTransaction:
    """Core function: atomically adjust credits and record a transaction.
    Uses SELECT ... FOR UPDATE to prevent concurrent over-spend.
    Tracks free vs paid credits separately. Free credits expire after 7 days."""

    # Paid types — credits from these never expire
    PAID_TYPES = {"PURCHASE", "SUBSCRIBE", "SPIN_PAID", "ADMIN", "BUNDLE_BONUS"}

    uc = db.query(models.UserCredit).filter(models.UserCredit.user_id == user_id).with_for_update().first()
    if not uc:
        uc = models.UserCredit(user_id=user_id, credits=0, free_credits=0, paid_credits=0)
        db.add(uc)
        db.flush()
        # Re-lock the row
        uc = db.query(models.UserCredit).filter(models.UserCredit.user_id == user_id).with_for_update().first()

    is_free = tx_type not in PAID_TYPES

    uc.credits += amount
    if amount > 0:
        if tx_type in ("PURCHASE", "SUBSCRIBE", "BUNDLE_BONUS"):
            uc.credits_total_purchased += amount
            uc.paid_credits += amount
        elif tx_type in PAID_TYPES:
            # SPIN_PAID, ADMIN — paid credits but counted as earned, not purchased
            uc.credits_total_earned += amount
            uc.paid_credits += amount
        else:
            uc.credits_total_earned += amount
            uc.free_credits += amount
    elif amount < 0:
        uc.credits_total_spent += abs(amount)
        # Deduct from free credits first, then paid
        deduct = abs(amount)
        free_deduct = min(deduct, max(uc.free_credits, 0))
        paid_deduct = deduct - free_deduct
        uc.free_credits -= free_deduct
        uc.paid_credits -= paid_deduct

    # Set expiration for free credit income transactions
    # Expire at UTC midnight — all credits earned on the same day expire together
    expires_at = None
    if is_free and amount > 0:
        today_utc = datetime.utcnow().date()
        expires_at = datetime(today_utc.year, today_utc.month, today_utc.day) + timedelta(days=7)  # UTC midnight, 7 days from today

    tx = models.CreditTransaction(
        user_id=user_id,
        amount=amount,
        balance_after=uc.credits,
        type=tx_type,
        description=description,
        related_task_id=related_task_id,
        related_order_id=related_order_id,
        is_free=is_free,
        expires_at=expires_at,
        free_amount=free_deduct if amount < 0 else 0,
        paid_amount=paid_deduct if amount < 0 else 0,
    )
    db.add(tx)
    # Caller is responsible for db.commit()
    return tx


def get_task_costs(db: Session) -> dict:
    """Return current task credit costs and reward configs from site_configs (or defaults).
    Includes all keys starting with 'credits_cost_' and 'credits_' reward keys."""
    result = {}
    # Start with defaults
    for key, val in DEFAULT_SITE_CONFIG.items():
        if key.startswith("credits_cost_") or key in (
            "credits_welcome_bonus", "credits_referral_bonus",
            "credits_referral_invitee_bonus", "credits_referral_first_task_bonus",
            "credits_referral_first_purchase_bonus",
            "credits_daily_checkin",
        ):
            try:
                result[key] = get_site_config_int(db, key, int(val))
            except (ValueError, TypeError):
                result[key] = 0
    # Also pick up any new credits_cost_* keys added in DB but not in defaults
    db_rows = db.query(models.SiteConfig).filter(
        models.SiteConfig.key.like("credits_cost_%")
    ).all()
    for row in db_rows:
        if row.key not in result:
            try:
                result[row.key] = int(row.value)
            except (ValueError, TypeError):
                result[row.key] = 0
    return result


def get_v2v_cost(db: Session, duration: int) -> int:
    """Return credit cost for a VIDEO2VIDEO task based on duration."""
    cost_map = {
        5: get_site_config_int(db, "credits_cost_v2v_5s", CREDITS_COST_V2V_5S),
        10: get_site_config_int(db, "credits_cost_v2v_10s", CREDITS_COST_V2V_10S),
        15: get_site_config_int(db, "credits_cost_v2v_15s", CREDITS_COST_V2V_15S),
    }
    return cost_map.get(duration, get_site_config_int(db, "credits_cost_v2v_5s", CREDITS_COST_V2V_5S))


def deduct_credits_for_task(db: Session, user: models.User, task_type: str, task_id: int = None, duration: int = None) -> bool:
    """Check and deduct credits for a task. Returns True if successful, raises HTTPException if insufficient."""
    # Expire overdue free credits before checking balance
    expire_free_credits(db, user.id)

    if task_type == "VIDEO2VIDEO":
        cost = get_v2v_cost(db, duration)
    elif task_type == "IMAGE":
        cost = get_site_config_int(db, "credits_cost_image", CREDITS_COST_IMAGE)
    else:
        cost = get_site_config_int(db, "credits_cost_video", CREDITS_COST_VIDEO)
    uc = get_or_create_user_credit(db, user.id)
    
    if uc.credits < cost:
        return False
    
    tx_type_map = {"IMAGE": "TASK_IMG", "VIDEO": "TASK_VID", "VIDEO2VIDEO": "TASK_V2V"}
    tx_type = tx_type_map.get(task_type, "TASK_VID")
    desc = f"Task #{task_id}" if task_id else f"{task_type} generation"
    add_credit_transaction(db, user.id, -cost, tx_type, description=desc, related_task_id=task_id)
    return True


def refund_credits_for_task(db: Session, task: models.Task):
    """Refund credits when a task fails, returning to original free/paid buckets."""
    if task.type == "VIDEO2VIDEO":
        cost = get_v2v_cost(db, task.duration or 5)
    elif task.type == "IMAGE":
        cost = get_site_config_int(db, "credits_cost_image", CREDITS_COST_IMAGE)
    else:
        cost = get_site_config_int(db, "credits_cost_video", CREDITS_COST_VIDEO)

    # Find the original spending transaction to determine free/paid split
    orig_tx = db.query(models.CreditTransaction).filter(
        models.CreditTransaction.related_task_id == task.id,
        models.CreditTransaction.amount < 0,
        models.CreditTransaction.type.in_(["TASK_IMG", "TASK_VID", "TASK_V2V"]),
    ).first()

    free_refund = 0
    paid_refund = 0
    if orig_tx and (orig_tx.free_amount or orig_tx.paid_amount):
        # Use recorded split from the original transaction
        free_refund = orig_tx.free_amount or 0
        paid_refund = orig_tx.paid_amount or 0
    else:
        # Fallback for old transactions without split data: treat as all free
        free_refund = cost
        paid_refund = 0

    uc = db.query(models.UserCredit).filter(models.UserCredit.user_id == task.user_id).with_for_update().first()
    if uc:
        uc.credits += cost
        uc.free_credits += free_refund
        uc.paid_credits += paid_refund

    tx = models.CreditTransaction(
        user_id=task.user_id,
        amount=cost,
        balance_after=uc.credits if uc else cost,
        type="REFUND",
        is_free=True,
        description=f"Task #{task.id} failed - credits refunded (free:{free_refund} paid:{paid_refund})",
        related_task_id=task.id,
        free_amount=free_refund,
        paid_amount=paid_refund,
    )
    db.add(tx)
    db.commit()


def grant_welcome_credits(db: Session, user_id: int, commit: bool = True):
    """Grant new-user welcome bonus."""
    bonus = get_site_config_int(db, "credits_welcome_bonus", CREDITS_WELCOME_BONUS)
    if bonus > 0:
        add_credit_transaction(
            db, user_id, bonus, "WELCOME",
            description=f"Welcome bonus: {bonus} credits"
        )
        if commit:
            db.commit()


def grant_subscription_credits(db: Session, user: models.User, plan_name: str, idempotency_key: str = None):
    """Grant monthly credits for a subscription renewal.
    Uses idempotency_key (stored in related_order_id) to prevent double-granting.
    If no key is provided, one is auto-generated from subscription_id + current month.
    """
    # Guard: skip banned or deleted users
    if not user or not user.id:
        print(f"grant_subscription_credits: skipped — user is None or has no id", flush=True)
        return False
    if getattr(user, 'is_banned', False):
        print(f"grant_subscription_credits: skipped — user {user.id} is banned", flush=True)
        return False

    credits = PLAN_CREDITS.get(plan_name, 0)
    if credits <= 0:
        return False

    # Build idempotency key if not provided
    if not idempotency_key:
        sub_id = user.paypal_subscription_id or "unknown"
        period = datetime.utcnow().strftime("%Y-%m")
        idempotency_key = f"sub_{sub_id}_{period}"

    # Check for existing grant with the same key (match by user_id OR NULL user_id)
    existing = db.query(models.CreditTransaction).filter(
        models.CreditTransaction.type == "SUBSCRIBE",
        models.CreditTransaction.related_order_id == idempotency_key
    ).first()

    if existing:
        print(f"Subscription credits already granted for key={idempotency_key}, skipping", flush=True)
        return False

    add_credit_transaction(
        db, user.id, credits, "SUBSCRIBE",
        description=f"{plan_name} plan credits",
        related_order_id=idempotency_key
    )
    print(f"Granted {credits} credits for {plan_name} (key={idempotency_key})", flush=True)
    # commit handled by caller
    return True


def grant_referral_signup_credits(db: Session, referrer_id: int, invitee_id: int = None, commit: bool = True):
    """Grant credits to the referrer when a new user signs up via their referral link."""
    bonus = get_site_config_int(db, "credits_referral_bonus", CREDITS_REFERRAL_SIGNUP_BONUS)
    if bonus > 0:
        add_credit_transaction(
            db, referrer_id, bonus, "REFERRAL",
            description=f"Referral signup bonus: {bonus} credits"
        )
        # Notify the inviter
        invitee_name = ""
        if invitee_id:
            invitee = db.query(models.User).filter(models.User.id == invitee_id).first()
            if invitee:
                invitee_name = invitee.email.split("@")[0] if invitee.email else f"User #{invitee.id}"
        create_notification(
            db, referrer_id, "SYSTEM",
            title=f"🎉 New referral! +{bonus} credits",
            body=f"Your friend {invitee_name} just signed up through your referral link! You earned {bonus} credits." if invitee_name else f"A new user signed up through your referral link! You earned {bonus} credits.",
            actor_id=invitee_id,
            commit=commit,
        )


def grant_referral_invitee_bonus(db: Session, invitee_id: int, referrer_id: int, commit: bool = True):
    """Grant bonus credits to the invitee (the person who was referred) on signup."""
    bonus = get_site_config_int(db, "credits_referral_invitee_bonus", 100)
    if bonus > 0:
        add_credit_transaction(
            db, invitee_id, bonus, "REFERRAL",
            description=f"Referral welcome bonus: {bonus} credits"
        )
        # Notify invitee
        referrer = db.query(models.User).filter(models.User.id == referrer_id).first()
        referrer_name = referrer.email.split("@")[0] if referrer and referrer.email else "A friend"
        create_notification(
            db, invitee_id, "SYSTEM",
            title=f"🎁 Welcome bonus! You received {bonus} credits",
            body=f"You joined through {referrer_name}'s referral link and received {bonus} bonus credits!",
            commit=False,
        )
        if commit:
            db.commit()


def grant_referral_first_task_bonus(db: Session, user_id: int):
    """Grant bonus to invitee on first generation, and notify the inviter."""
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user or not user.referred_by_id:
        return
    # Dedup: check if this bonus was already granted (prevents exploit via delete+recreate)
    already_granted = db.query(models.CreditTransaction).filter(
        models.CreditTransaction.user_id == user_id,
        models.CreditTransaction.type == "REFERRAL",
        models.CreditTransaction.description.like("First generation bonus%"),
    ).first()
    if already_granted:
        return
    # Grant to invitee
    invitee_bonus = get_site_config_int(db, "credits_referral_first_task_bonus", 50)
    if invitee_bonus > 0:
        add_credit_transaction(
            db, user_id, invitee_bonus, "REFERRAL",
            description=f"First generation bonus: {invitee_bonus} credits"
        )
        create_notification(
            db, user_id, "SYSTEM",
            title=f"🎉 First creation bonus! +{invitee_bonus} credits",
            body=f"Congratulations on your first creation! You earned {invitee_bonus} bonus credits.",
        )
    db.commit()


def grant_referral_first_purchase_bonus(db: Session, buyer_id: int):
    """Grant bonus to the inviter when an invitee makes their first purchase."""
    buyer = db.query(models.User).filter(models.User.id == buyer_id).first()
    if not buyer or not buyer.referred_by_id:
        return
    # Check if this is their first PURCHASE transaction (excluding this one just committed)
    purchase_count = db.query(models.CreditTransaction).filter(
        models.CreditTransaction.user_id == buyer_id,
        models.CreditTransaction.type == "PURCHASE",
        models.CreditTransaction.amount > 0,
    ).count()
    if purchase_count != 1:
        return  # Not first purchase
    bonus = get_site_config_int(db, "credits_referral_first_purchase_bonus", 200)
    if bonus > 0:
        add_credit_transaction(
            db, buyer.referred_by_id, bonus, "REFERRAL",
            description=f"Referral first purchase bonus: {bonus} credits"
        )
        buyer_name = buyer.email.split("@")[0] if buyer.email else f"User #{buyer.id}"
        create_notification(
            db, buyer.referred_by_id, "SYSTEM",
            title=f"💰 Referral reward! +{bonus} credits",
            body=f"Your referral {buyer_name} made their first purchase! You earned {bonus} bonus credits.",
            actor_id=buyer_id,
        )
        db.commit()


def grant_referral_credits(db: Session, referrer_id: int, amount_usd: float, level: int = 1):
    """Grant referral credits based on payment amount. Level 1 = 10%, Level 2 = 5%."""
    rate = 0.10 if level == 1 else 0.05
    credits_per_usd = int(os.getenv("CREDITS_PER_USD", "100"))
    credit_amount = int(amount_usd * rate * credits_per_usd)
    if credit_amount > 0:
        add_credit_transaction(
            db, referrer_id, credit_amount, "REFERRAL",
            description=f"L{level} referral reward ({int(rate*100)}% of ${amount_usd:.2f})"
        )


def get_referral_stats(db: Session, user_id: int) -> dict:
    """Get referral statistics for a user (as inviter)."""
    # Total referrals
    total_referrals = db.query(func.count(models.User.id)).filter(
        models.User.referred_by_id == user_id
    ).scalar() or 0
    # Total credits earned from referrals
    total_credits = db.query(
        func.coalesce(func.sum(models.CreditTransaction.amount), 0)
    ).filter(
        models.CreditTransaction.user_id == user_id,
        models.CreditTransaction.type == "REFERRAL",
        models.CreditTransaction.amount > 0,
    ).scalar() or 0
    # Recent referrals (last 10)
    recent = db.query(models.User).filter(
        models.User.referred_by_id == user_id
    ).order_by(models.User.id.desc()).limit(10).all()
    recent_list = []
    for u in recent:
        name = u.email.split("@")[0] if u.email else f"User #{u.id}"
        recent_list.append({
            "name": name,
            "avatar_url": u.avatar_url,
            "joined_at": u.created_at.isoformat() if u.created_at else None,
        })
    return {
        "total_referrals": total_referrals,
        "total_credits_earned": total_credits,
        "recent_referrals": recent_list,
    }


def get_credit_packages(db: Session):
    """Return active credit packages sorted by sort_order."""
    return db.query(models.CreditPackage).filter(
        models.CreditPackage.is_active == True
    ).order_by(models.CreditPackage.sort_order).all()


def has_user_used_first_purchase(db: Session, user_id: int) -> bool:
    """Check if a user has already redeemed the first-purchase special offer."""
    fp_pkg = db.query(models.CreditPackage).filter(
        models.CreditPackage.is_first_purchase == True
    ).first()
    if not fp_pkg:
        return False
    return db.query(models.CreditTransaction).filter(
        models.CreditTransaction.user_id == user_id,
        models.CreditTransaction.type == "PURCHASE",
        models.CreditTransaction.description.like(f"Purchased {fp_pkg.name}%"),
    ).first() is not None


def get_credit_package_by_id(db: Session, package_id: int):
    return db.query(models.CreditPackage).filter(models.CreditPackage.id == package_id).first()


def get_plan_name_from_plan_id(plan_id: str) -> str:
    """Map PayPal plan ID to plan name for credits grant."""
    mapping = {
        os.getenv('NEXT_PUBLIC_PAYPAL_PLAN_ID_SILVER'): 'Silver',
        os.getenv('NEXT_PUBLIC_PAYPAL_PLAN_ID_GOLD'): 'Gold',
        os.getenv('NEXT_PUBLIC_PAYPAL_PLAN_ID_PLATINUM'): 'Platinum',
        # Intro plans map to the same plan names
        os.getenv('PAYPAL_PLAN_ID_SILVER_INTRO'): 'Silver',
        os.getenv('PAYPAL_PLAN_ID_GOLD_INTRO'): 'Gold',
        os.getenv('PAYPAL_PLAN_ID_PLATINUM_INTRO'): 'Platinum',
    }
    return mapping.get(plan_id, None)


# --- Intro Subscription Helpers ---

INTRO_PLAN_MAPPING = {
    1: os.getenv('PAYPAL_PLAN_ID_SILVER_INTRO'),
    2: os.getenv('PAYPAL_PLAN_ID_GOLD_INTRO'),
    3: os.getenv('PAYPAL_PLAN_ID_PLATINUM_INTRO'),
}
REGULAR_PLAN_MAPPING = {
    1: os.getenv('NEXT_PUBLIC_PAYPAL_PLAN_ID_SILVER'),
    2: os.getenv('NEXT_PUBLIC_PAYPAL_PLAN_ID_GOLD'),
    3: os.getenv('NEXT_PUBLIC_PAYPAL_PLAN_ID_PLATINUM'),
}
INTRO_PRICES = {1: 9.99, 2: 15.99, 3: 29.99}
REGULAR_PRICES = {1: 14.99, 2: 29.99, 3: 59.99}

# Reverse lookup: intro plan_id -> vip_level
INTRO_PLAN_ID_TO_LEVEL = {
    os.getenv('PAYPAL_PLAN_ID_SILVER_INTRO'): 1,
    os.getenv('PAYPAL_PLAN_ID_GOLD_INTRO'): 2,
    os.getenv('PAYPAL_PLAN_ID_PLATINUM_INTRO'): 3,
}


def get_used_intro_levels(db: Session, user_id: int) -> set:
    """Return set of VIP levels for which the user has used the intro discount."""
    rows = db.query(models.UserIntroSubscription.vip_level).filter(
        models.UserIntroSubscription.user_id == user_id
    ).all()
    return {r.vip_level for r in rows}


def record_intro_usage(db: Session, user_id: int, vip_level: int, subscription_id: str = None):
    """Record that a user used the intro discount for a given VIP level."""
    existing = db.query(models.UserIntroSubscription).filter(
        models.UserIntroSubscription.user_id == user_id,
        models.UserIntroSubscription.vip_level == vip_level
    ).first()
    if not existing:
        db.add(models.UserIntroSubscription(
            user_id=user_id,
            vip_level=vip_level,
            subscription_id=subscription_id
        ))
        db.flush()


def refund_credits_via_webhook(db: Session, user: models.User, amount_usd: float, transaction_id: str = None):
    """Deduct credits on refund — balance may go negative."""
    credits_per_usd = int(os.getenv("CREDITS_PER_USD", "100"))
    credit_amount = int(amount_usd * credits_per_usd)
    if credit_amount > 0:
        add_credit_transaction(
            db, user.id, -credit_amount, "REFUND",
            description=f"Payment refund: -{credit_amount} credits",
            related_order_id=transaction_id
        )


# ============================================================
# Reactions CRUD
# ============================================================

REACTION_TYPES = ['like', 'heart', 'laugh', 'cry', 'lightning']


def toggle_reaction(db: Session, task_id: int, user_id: int, reaction: str) -> dict:
    """Toggle a reaction on a task. Returns updated counts and user reactions."""
    existing = db.query(models.TaskReaction).filter(
        models.TaskReaction.task_id == task_id,
        models.TaskReaction.user_id == user_id,
        models.TaskReaction.reaction == reaction
    ).first()

    if existing:
        db.delete(existing)
    else:
        db.add(models.TaskReaction(task_id=task_id, user_id=user_id, reaction=reaction))

    db.commit()
    return get_reaction_summary(db, task_id, user_id)


def get_reaction_summary(db: Session, task_id: int, user_id: int = None) -> dict:
    """Get aggregated reaction counts and current user's reactions for a task."""
    counts_query = db.query(
        models.TaskReaction.reaction,
        func.count(models.TaskReaction.id)
    ).filter(
        models.TaskReaction.task_id == task_id
    ).group_by(models.TaskReaction.reaction).all()

    counts = {r: 0 for r in REACTION_TYPES}
    for reaction, count in counts_query:
        counts[reaction] = count

    user_reactions = []
    if user_id:
        user_reactions = [r.reaction for r in db.query(models.TaskReaction).filter(
            models.TaskReaction.task_id == task_id,
            models.TaskReaction.user_id == user_id
        ).all()]

    return {"counts": counts, "user_reactions": user_reactions}


def get_batch_reaction_summaries(db: Session, task_ids: List[int], user_id: int = None) -> dict:
    """Batch fetch reaction summaries for multiple tasks."""
    if not task_ids:
        return {}

    counts_query = db.query(
        models.TaskReaction.task_id,
        models.TaskReaction.reaction,
        func.count(models.TaskReaction.id)
    ).filter(
        models.TaskReaction.task_id.in_(task_ids)
    ).group_by(models.TaskReaction.task_id, models.TaskReaction.reaction).all()

    result = {}
    for task_id in task_ids:
        result[task_id] = {
            "counts": {r: 0 for r in REACTION_TYPES},
            "user_reactions": []
        }

    for task_id, reaction, count in counts_query:
        if task_id in result:
            result[task_id]["counts"][reaction] = count

    if user_id:
        user_query = db.query(models.TaskReaction).filter(
            models.TaskReaction.task_id.in_(task_ids),
            models.TaskReaction.user_id == user_id
        ).all()
        for r in user_query:
            if r.task_id in result:
                result[r.task_id]["user_reactions"].append(r.reaction)

    return result


# ============================================================
# Comments CRUD
# ============================================================

def create_comment(db: Session, task_id: int, user_id: int, content: str, parent_id: int = None) -> models.TaskComment:
    """Create a new comment or reply."""
    if parent_id:
        parent = db.query(models.TaskComment).filter(
            models.TaskComment.id == parent_id,
            models.TaskComment.task_id == task_id
        ).first()
        if not parent:
            raise ValueError("Parent comment not found")
        # Flatten to max 2 levels
        if parent.parent_id:
            parent_id = parent.parent_id

    comment = models.TaskComment(
        task_id=task_id,
        user_id=user_id,
        content=content,
        parent_id=parent_id
    )
    db.add(comment)
    db.commit()
    db.refresh(comment)
    return comment


def get_comments(db: Session, task_id: int, skip: int = 0, limit: int = 10) -> dict:
    """Get paginated root comments with nested replies for a task."""
    total = db.query(models.TaskComment).filter(
        models.TaskComment.task_id == task_id,
        models.TaskComment.parent_id == None
    ).count()

    root_comments = db.query(models.TaskComment).options(
        joinedload(models.TaskComment.user),
        joinedload(models.TaskComment.replies).joinedload(models.TaskComment.user)
    ).filter(
        models.TaskComment.task_id == task_id,
        models.TaskComment.parent_id == None
    ).order_by(models.TaskComment.created_at.desc()).offset(skip).limit(limit).all()

    return {
        "items": root_comments,
        "total": total,
        "has_more": skip + limit < total
    }


def get_comment_count(db: Session, task_id: int) -> int:
    """Get total comment count for a task."""
    return db.query(models.TaskComment).filter(
        models.TaskComment.task_id == task_id
    ).count()


def get_batch_comment_counts(db: Session, task_ids: List[int]) -> dict:
    """Batch fetch comment counts for multiple tasks."""
    if not task_ids:
        return {}
    counts = db.query(
        models.TaskComment.task_id,
        func.count(models.TaskComment.id)
    ).filter(
        models.TaskComment.task_id.in_(task_ids)
    ).group_by(models.TaskComment.task_id).all()

    result = {tid: 0 for tid in task_ids}
    for task_id, count in counts:
        result[task_id] = count
    return result


def delete_comment(db: Session, comment_id: int, user_id: int) -> bool:
    """Delete a comment (only by owner)."""
    comment = db.query(models.TaskComment).filter(
        models.TaskComment.id == comment_id,
        models.TaskComment.user_id == user_id
    ).first()
    if not comment:
        return False
    db.delete(comment)
    db.commit()
    return True


# ============================================================
# Enhanced Community Tasks (with sorting)
# ============================================================

def get_community_tasks_sorted(db: Session, user_id: int = None, skip: int = 0, limit: int = 100, sort: str = "latest", task_type: str = None) -> list:
    """Get community tasks with different sorting options."""
    from sqlalchemy.orm import aliased
    from sqlalchemy import case, literal_column

    base_query = db.query(models.Task).options(
        joinedload(models.Task.owner)
    ).filter(
        models.Task.is_public == True,
        models.Task.audit_status == "NORMAL",
        models.Task.status == "COMPLETED"
    )

    if task_type and task_type in ("IMAGE", "VIDEO", "VIDEO2VIDEO"):
        base_query = base_query.filter(models.Task.type == task_type)

    if sort == "trending":
        # Subquery: reaction count per task  
        reaction_sub = db.query(
            models.TaskReaction.task_id,
            func.count(models.TaskReaction.id).label("reaction_count")
        ).group_by(models.TaskReaction.task_id).subquery()

        comment_sub = db.query(
            models.TaskComment.task_id,
            func.count(models.TaskComment.id).label("comment_count")
        ).group_by(models.TaskComment.task_id).subquery()

        tasks = base_query.outerjoin(
            reaction_sub, models.Task.id == reaction_sub.c.task_id
        ).outerjoin(
            comment_sub, models.Task.id == comment_sub.c.task_id
        ).order_by(
            (func.coalesce(reaction_sub.c.reaction_count, 0) * 2 + func.coalesce(comment_sub.c.comment_count, 0)).desc(),
            models.Task.created_at.desc()
        ).offset(skip).limit(limit).all()

    elif sort == "most_discussed":
        comment_sub = db.query(
            models.TaskComment.task_id,
            func.count(models.TaskComment.id).label("comment_count")
        ).group_by(models.TaskComment.task_id).subquery()

        tasks = base_query.outerjoin(
            comment_sub, models.Task.id == comment_sub.c.task_id
        ).order_by(
            func.coalesce(comment_sub.c.comment_count, 0).desc(),
            models.Task.created_at.desc()
        ).offset(skip).limit(limit).all()

    elif sort == "most_liked":
        reaction_sub = db.query(
            models.TaskReaction.task_id,
            func.count(models.TaskReaction.id).label("reaction_count")
        ).group_by(models.TaskReaction.task_id).subquery()

        tasks = base_query.outerjoin(
            reaction_sub, models.Task.id == reaction_sub.c.task_id
        ).order_by(
            func.coalesce(reaction_sub.c.reaction_count, 0).desc(),
            models.Task.created_at.desc()
        ).offset(skip).limit(limit).all()

    else:  # latest (default)
        tasks = base_query.order_by(
            models.Task.created_at.desc()
        ).offset(skip).limit(limit).all()

    # Deduplicate (joinedload can cause duplicates)
    seen_ids = set()
    unique_tasks = []
    for task in tasks:
        if task.id not in seen_ids:
            seen_ids.add(task.id)
            unique_tasks.append(task)

    # Attach favorite status
    if user_id:
        for task in unique_tasks:
            fav = db.query(models.Favorite).filter(
                models.Favorite.user_id == user_id,
                models.Favorite.task_id == task.id
            ).first()
            task.is_favorited = True if fav else False

    return unique_tasks


def get_user_public_tasks(db: Session, user_id: int, skip: int = 0, limit: int = 30, sort: str = "latest", task_type: str = None):
    """Get a user's public completed tasks for their profile page."""
    base_query = db.query(models.Task).options(
        joinedload(models.Task.owner)
    ).filter(
        models.Task.user_id == user_id,
        models.Task.is_public == True,
        models.Task.audit_status == "NORMAL",
        models.Task.status == "COMPLETED"
    )

    if task_type and task_type in ("IMAGE", "VIDEO", "VIDEO2VIDEO"):
        base_query = base_query.filter(models.Task.type == task_type)

    if sort == "most_liked":
        reaction_sub = db.query(
            models.TaskReaction.task_id,
            func.count(models.TaskReaction.id).label("reaction_count")
        ).group_by(models.TaskReaction.task_id).subquery()
        tasks = base_query.outerjoin(
            reaction_sub, models.Task.id == reaction_sub.c.task_id
        ).order_by(
            func.coalesce(reaction_sub.c.reaction_count, 0).desc(),
            models.Task.created_at.desc()
        ).offset(skip).limit(limit).all()
    else:  # latest (default)
        tasks = base_query.order_by(
            models.Task.created_at.desc()
        ).offset(skip).limit(limit).all()

    # Deduplicate
    seen_ids = set()
    unique_tasks = []
    for task in tasks:
        if task.id not in seen_ids:
            seen_ids.add(task.id)
            unique_tasks.append(task)

    return unique_tasks


def count_user_public_tasks(db: Session, user_id: int) -> int:
    """Count a user's public completed tasks."""
    return db.query(func.count(models.Task.id)).filter(
        models.Task.user_id == user_id,
        models.Task.is_public == True,
        models.Task.audit_status == "NORMAL",
        models.Task.status == "COMPLETED"
    ).scalar() or 0


def get_user_public_favorites(db: Session, user_id: int, skip: int = 0, limit: int = 30, sort: str = "latest", task_type: str = None):
    """Get a user's favorited tasks (for public profile, only if user opted in)."""
    base_query = db.query(models.Task).join(
        models.Favorite, models.Favorite.task_id == models.Task.id
    ).options(
        joinedload(models.Task.owner)
    ).filter(
        models.Favorite.user_id == user_id,
        models.Task.status == "COMPLETED"
    )

    if task_type and task_type in ("IMAGE", "VIDEO", "VIDEO2VIDEO"):
        base_query = base_query.filter(models.Task.type == task_type)

    if sort == "most_liked":
        reaction_sub = db.query(
            models.TaskReaction.task_id,
            func.count(models.TaskReaction.id).label("reaction_count")
        ).group_by(models.TaskReaction.task_id).subquery()
        tasks = base_query.outerjoin(
            reaction_sub, models.Task.id == reaction_sub.c.task_id
        ).order_by(
            func.coalesce(reaction_sub.c.reaction_count, 0).desc(),
            models.Task.created_at.desc()
        ).offset(skip).limit(limit).all()
    else:
        tasks = base_query.order_by(
            models.Favorite.created_at.desc()
        ).offset(skip).limit(limit).all()

    seen_ids = set()
    unique_tasks = []
    for task in tasks:
        if task.id not in seen_ids:
            seen_ids.add(task.id)
            task.is_favorited = True
            unique_tasks.append(task)

    return unique_tasks


def count_user_public_favorites(db: Session, user_id: int) -> int:
    """Count a user's favorited tasks."""
    return db.query(func.count(models.Favorite.id)).filter(
        models.Favorite.user_id == user_id
    ).scalar() or 0


# ─── Auto-Refund for Failed Tasks ──────────────────────────

def auto_refund_failed_tasks(db: Session, user_id: int):
    """Check for FAILED tasks that haven't been refunded yet and refund them.
    Returns list of refunded task IDs."""
    failed_tasks = db.query(models.Task).filter(
        models.Task.user_id == user_id,
        models.Task.status == "FAILED"
    ).all()

    if not failed_tasks:
        return []

    # Get task IDs that already have a REFUND
    failed_ids = [t.id for t in failed_tasks]
    already_refunded = set(
        tid for (tid,) in db.query(models.CreditTransaction.related_task_id).filter(
            models.CreditTransaction.related_task_id.in_(failed_ids),
            models.CreditTransaction.type == "REFUND"
        ).all()
    )

    refunded = []
    for task in failed_tasks:
        if task.id not in already_refunded:
            try:
                refund_credits_for_task(db, task)
                refunded.append(task.id)
            except Exception as e:
                print(f"Failed to refund task {task.id}: {e}")

    return refunded


# ─── Notifications ──────────────────────────────────────────

def create_notification(db: Session, user_id: int, ntype: str, title: str, body: str = None,
                       related_task_id: int = None, related_comment_id: int = None, actor_id: int = None,
                       commit: bool = True):
    """Create a notification for a user."""
    notif = models.Notification(
        user_id=user_id,
        type=ntype,
        title=title,
        body=body,
        related_task_id=related_task_id,
        related_comment_id=related_comment_id,
        actor_id=actor_id,
    )
    db.add(notif)
    if commit:
        db.commit()
    return notif


def get_notifications(db: Session, user_id: int, skip: int = 0, limit: int = 20, unread_only: bool = False):
    """Get paginated notifications for a user."""
    q = db.query(models.Notification).filter(models.Notification.user_id == user_id)
    if unread_only:
        q = q.filter(models.Notification.is_read == False)
    total = q.count()
    items = q.order_by(models.Notification.created_at.desc()).offset(skip).limit(limit).all()
    unread = db.query(models.Notification).filter(
        models.Notification.user_id == user_id,
        models.Notification.is_read == False
    ).count()
    return {"items": items, "total": total, "unread_count": unread}


def get_unread_notification_count(db: Session, user_id: int) -> int:
    """Get count of unread notifications."""
    return db.query(models.Notification).filter(
        models.Notification.user_id == user_id,
        models.Notification.is_read == False
    ).count()


def mark_notifications_read(db: Session, user_id: int, notification_ids: list = None):
    """Mark notifications as read. If no IDs given, mark all as read."""
    q = db.query(models.Notification).filter(models.Notification.user_id == user_id)
    if notification_ids:
        q = q.filter(models.Notification.id.in_(notification_ids))
    q.update({"is_read": True}, synchronize_session=False)
    db.commit()


REACTION_EMOJI_MAP = {
    "like": "\U0001F44D",
    "heart": "\u2764\uFE0F",
    "laugh": "\U0001F602",
    "cry": "\U0001F622",
    "lightning": "\u26A1",
}


def upsert_reaction_notification(
    db: Session, task_owner_id: int, task_id: int, actor_id: int, reaction: str
):
    """Create or update an aggregated reaction notification for a task.

    Multiple reactions on the same task are merged into a single unread
    notification so the owner isn't spammed.  Once read, a new notification
    is created for subsequent reactions.
    """
    # Find an existing unread REACTION notification for this task
    existing = (
        db.query(models.Notification)
        .filter(
            models.Notification.user_id == task_owner_id,
            models.Notification.type == "REACTION",
            models.Notification.related_task_id == task_id,
            models.Notification.is_read == False,
        )
        .first()
    )

    # Count distinct reactors on this task (excluding owner)
    reactor_count = (
        db.query(func.count(models.TaskReaction.user_id.distinct()))
        .filter(
            models.TaskReaction.task_id == task_id,
            models.TaskReaction.user_id != task_owner_id,
        )
        .scalar()
    ) or 0

    # Build emoji summary from current reaction counts
    emoji_counts = (
        db.query(models.TaskReaction.reaction, func.count(models.TaskReaction.id))
        .filter(models.TaskReaction.task_id == task_id)
        .group_by(models.TaskReaction.reaction)
        .all()
    )
    emoji_parts = []
    for rtype, cnt in sorted(emoji_counts, key=lambda x: -x[1]):
        emoji = REACTION_EMOJI_MAP.get(rtype, rtype)
        emoji_parts.append(f"{emoji} {cnt}")
    body = "  ".join(emoji_parts) if emoji_parts else None

    if reactor_count == 1:
        # Single reactor — try to get their name
        actor = db.query(models.User).filter(models.User.id == actor_id).first()
        actor_name = (actor.email if actor else None) or "Someone"
        title = f"{actor_name} reacted to your task"
    else:
        title = f"{reactor_count} people reacted to your task"

    if existing:
        # Update in-place: bump to top and refresh content
        existing.title = title
        existing.body = body
        existing.actor_id = actor_id
        existing.created_at = datetime.utcnow()
        db.commit()
        return existing
    else:
        return create_notification(
            db,
            user_id=task_owner_id,
            ntype="REACTION",
            title=title,
            body=body,
            related_task_id=task_id,
            actor_id=actor_id,
        )


# ============================================================
# User Follow System
# ============================================================

def toggle_follow(db: Session, follower_id: int, following_id: int) -> bool:
    """Toggle follow status. Returns True if now following, False if unfollowed.
    Raises ValueError if trying to self-follow."""
    if follower_id == following_id:
        raise ValueError("Cannot follow yourself")
    existing = db.query(models.UserFollow).filter(
        models.UserFollow.follower_id == follower_id,
        models.UserFollow.following_id == following_id,
    ).first()
    if existing:
        db.delete(existing)
        db.commit()
        return False
    else:
        follow = models.UserFollow(follower_id=follower_id, following_id=following_id)
        db.add(follow)
        db.commit()
        return True

def get_follow_counts(db: Session, user_id: int) -> dict:
    """Return followers_count and following_count for a user."""
    followers_count = db.query(func.count(models.UserFollow.id)).filter(
        models.UserFollow.following_id == user_id
    ).scalar() or 0
    following_count = db.query(func.count(models.UserFollow.id)).filter(
        models.UserFollow.follower_id == user_id
    ).scalar() or 0
    return {"followers_count": followers_count, "following_count": following_count}

def check_is_following(db: Session, follower_id: int, following_id: int) -> bool:
    """Check if follower_id is following following_id."""
    return db.query(models.UserFollow).filter(
        models.UserFollow.follower_id == follower_id,
        models.UserFollow.following_id == following_id,
    ).first() is not None

def batch_check_following(db: Session, follower_id: int, user_ids: list) -> dict:
    """Batch check if follower_id follows each user in user_ids.
    Returns {user_id: bool}."""
    if not user_ids or not follower_id:
        return {uid: False for uid in (user_ids or [])}
    rows = db.query(models.UserFollow.following_id).filter(
        models.UserFollow.follower_id == follower_id,
        models.UserFollow.following_id.in_(user_ids),
    ).all()
    following_set = {r[0] for r in rows}
    return {uid: uid in following_set for uid in user_ids}

def get_followers(db: Session, user_id: int, skip: int = 0, limit: int = 20, viewer_id: int = None) -> dict:
    """Get paginated followers list for a user. Includes is_following status for viewer."""
    total = db.query(func.count(models.UserFollow.id)).filter(
        models.UserFollow.following_id == user_id
    ).scalar() or 0

    follows = db.query(models.UserFollow).filter(
        models.UserFollow.following_id == user_id
    ).order_by(models.UserFollow.created_at.desc()).offset(skip).limit(limit).all()

    follower_ids = [f.follower_id for f in follows]
    if not follower_ids:
        return {"items": [], "total": total, "has_more": skip + limit < total}

    users = {u.id: u for u in db.query(models.User).filter(models.User.id.in_(follower_ids)).all()}
    viewer_following = batch_check_following(db, viewer_id, follower_ids) if viewer_id else {}

    items = []
    for f in follows:
        user = users.get(f.follower_id)
        if not user:
            continue
        items.append({
            "id": user.id,
            "display_name": "User",  # will be masked in API layer
            "avatar_url": user.avatar_url,
            "is_vip": user.is_vip,
            "is_following": viewer_following.get(user.id, False),
        })

    return {"items": items, "total": total, "has_more": skip + limit < total}

def get_following_list(db: Session, user_id: int, skip: int = 0, limit: int = 20, viewer_id: int = None) -> dict:
    """Get paginated following list for a user. Includes is_following status for viewer."""
    total = db.query(func.count(models.UserFollow.id)).filter(
        models.UserFollow.follower_id == user_id
    ).scalar() or 0

    follows = db.query(models.UserFollow).filter(
        models.UserFollow.follower_id == user_id
    ).order_by(models.UserFollow.created_at.desc()).offset(skip).limit(limit).all()

    following_ids = [f.following_id for f in follows]
    if not following_ids:
        return {"items": [], "total": total, "has_more": skip + limit < total}

    users = {u.id: u for u in db.query(models.User).filter(models.User.id.in_(following_ids)).all()}
    viewer_following = batch_check_following(db, viewer_id, following_ids) if viewer_id else {}

    items = []
    for f in follows:
        user = users.get(f.following_id)
        if not user:
            continue
        items.append({
            "id": user.id,
            "display_name": "User",  # will be masked in API layer
            "avatar_url": user.avatar_url,
            "is_vip": user.is_vip,
            "is_following": viewer_following.get(user.id, False),
        })

    return {"items": items, "total": total, "has_more": skip + limit < total}


# ============================================================
# Post (UGC) CRUD
# ============================================================

POST_REACTION_TYPES = ["like", "heart", "laugh", "cry", "lightning"]


def create_post(db: Session, user_id: int, text_content: str = None, media_type: str = None,
                media_urls: list = None, media_s3_keys: list = None, thumbnail_url: str = None):
    """Create a user post. Must have text_content or media."""
    post = models.Post(
        user_id=user_id,
        text_content=text_content,
        media_type=media_type,
        media_urls=media_urls or [],
        media_s3_keys=media_s3_keys or [],
        thumbnail_url=thumbnail_url,
    )
    db.add(post)
    db.commit()
    db.refresh(post)
    return post


def get_posts_feed(db: Session, user_id: int = None, skip: int = 0, limit: int = 30,
                   sort: str = "latest", media_filter: str = None):
    """Get posts feed with sorting. Similar to get_community_tasks_sorted."""
    base_query = db.query(models.Post).options(
        joinedload(models.Post.owner)
    ).filter(
        models.Post.status == "PUBLISHED",
        models.Post.audit_status == "NORMAL",
    )

    # Media type filter
    if media_filter == "IMAGE":
        base_query = base_query.filter(models.Post.media_type == "IMAGE")
    elif media_filter == "VIDEO":
        base_query = base_query.filter(models.Post.media_type == "VIDEO")
    elif media_filter == "TEXT":
        base_query = base_query.filter(models.Post.media_type == None)

    if sort == "trending":
        reaction_sub = db.query(
            models.PostReaction.post_id,
            func.count(models.PostReaction.id).label("reaction_count")
        ).group_by(models.PostReaction.post_id).subquery()

        comment_sub = db.query(
            models.PostComment.post_id,
            func.count(models.PostComment.id).label("comment_count")
        ).group_by(models.PostComment.post_id).subquery()

        posts = base_query.outerjoin(
            reaction_sub, models.Post.id == reaction_sub.c.post_id
        ).outerjoin(
            comment_sub, models.Post.id == comment_sub.c.post_id
        ).order_by(
            (func.coalesce(reaction_sub.c.reaction_count, 0) * 2 + func.coalesce(comment_sub.c.comment_count, 0)).desc(),
            models.Post.created_at.desc()
        ).offset(skip).limit(limit).all()

    elif sort == "most_discussed":
        comment_sub = db.query(
            models.PostComment.post_id,
            func.count(models.PostComment.id).label("comment_count")
        ).group_by(models.PostComment.post_id).subquery()

        posts = base_query.outerjoin(
            comment_sub, models.Post.id == comment_sub.c.post_id
        ).order_by(
            func.coalesce(comment_sub.c.comment_count, 0).desc(),
            models.Post.created_at.desc()
        ).offset(skip).limit(limit).all()

    elif sort == "most_liked":
        reaction_sub = db.query(
            models.PostReaction.post_id,
            func.count(models.PostReaction.id).label("reaction_count")
        ).group_by(models.PostReaction.post_id).subquery()

        posts = base_query.outerjoin(
            reaction_sub, models.Post.id == reaction_sub.c.post_id
        ).order_by(
            func.coalesce(reaction_sub.c.reaction_count, 0).desc(),
            models.Post.created_at.desc()
        ).offset(skip).limit(limit).all()

    else:
        # latest (default)
        posts = base_query.order_by(
            models.Post.created_at.desc()
        ).offset(skip).limit(limit).all()

    return posts


def delete_post(db: Session, post_id: int, user_id: int) -> bool:
    """Soft delete a post (set status=DELETED). Returns True if deleted."""
    post = db.query(models.Post).filter(models.Post.id == post_id, models.Post.user_id == user_id).first()
    if not post:
        return False
    post.status = "DELETED"
    db.commit()
    return True


def get_batch_post_reaction_summaries(db: Session, post_ids: List[int], user_id: int = None) -> dict:
    """Batch fetch reaction summaries for multiple posts."""
    if not post_ids:
        return {}

    counts_query = db.query(
        models.PostReaction.post_id,
        models.PostReaction.reaction,
        func.count(models.PostReaction.id)
    ).filter(
        models.PostReaction.post_id.in_(post_ids)
    ).group_by(models.PostReaction.post_id, models.PostReaction.reaction).all()

    result = {}
    for post_id in post_ids:
        result[post_id] = {
            "counts": {r: 0 for r in POST_REACTION_TYPES},
            "user_reactions": []
        }

    for post_id, reaction, count in counts_query:
        if post_id in result:
            result[post_id]["counts"][reaction] = count

    if user_id:
        user_query = db.query(models.PostReaction).filter(
            models.PostReaction.post_id.in_(post_ids),
            models.PostReaction.user_id == user_id
        ).all()
        for r in user_query:
            if r.post_id in result:
                result[r.post_id]["user_reactions"].append(r.reaction)

    return result


def get_batch_post_comment_counts(db: Session, post_ids: List[int]) -> dict:
    """Batch fetch comment counts for multiple posts."""
    if not post_ids:
        return {}
    rows = db.query(
        models.PostComment.post_id,
        func.count(models.PostComment.id)
    ).filter(
        models.PostComment.post_id.in_(post_ids)
    ).group_by(models.PostComment.post_id).all()
    return {post_id: count for post_id, count in rows}


def toggle_post_reaction(db: Session, post_id: int, user_id: int, reaction: str):
    """Toggle a reaction on a post. Returns (action, counts, user_reactions)."""
    existing = db.query(models.PostReaction).filter(
        models.PostReaction.post_id == post_id,
        models.PostReaction.user_id == user_id,
        models.PostReaction.reaction == reaction,
    ).first()

    if existing:
        db.delete(existing)
        action = "removed"
    else:
        db.add(models.PostReaction(post_id=post_id, user_id=user_id, reaction=reaction))
        action = "added"

    db.commit()

    # Fetch updated counts
    summaries = get_batch_post_reaction_summaries(db, [post_id], user_id)
    data = summaries.get(post_id, {"counts": {r: 0 for r in POST_REACTION_TYPES}, "user_reactions": []})

    # Update denormalized like_count
    total_reactions = sum(data["counts"].values())
    db.query(models.Post).filter(models.Post.id == post_id).update({"like_count": total_reactions})
    db.commit()

    return action, data["counts"], data["user_reactions"]


def get_post_comments(db: Session, post_id: int, skip: int = 0, limit: int = 10):
    """Get paginated comments for a post (top-level only, with replies nested)."""
    total = db.query(func.count(models.PostComment.id)).filter(
        models.PostComment.post_id == post_id,
        models.PostComment.parent_id == None,
    ).scalar() or 0

    top_comments = db.query(models.PostComment).options(
        joinedload(models.PostComment.user),
        joinedload(models.PostComment.replies).joinedload(models.PostComment.user),
    ).filter(
        models.PostComment.post_id == post_id,
        models.PostComment.parent_id == None,
    ).order_by(models.PostComment.created_at.desc()).offset(skip).limit(limit).all()

    return top_comments, total, (skip + limit < total)


def create_post_comment(db: Session, post_id: int, user_id: int, content: str, parent_id: int = None):
    """Create a comment on a post."""
    comment = models.PostComment(
        post_id=post_id,
        user_id=user_id,
        parent_id=parent_id,
        content=content,
    )
    db.add(comment)

    # Update denormalized comment_count
    db.query(models.Post).filter(models.Post.id == post_id).update(
        {"comment_count": models.Post.comment_count + 1}
    )
    db.commit()
    db.refresh(comment)
    return comment


def delete_post_comment(db: Session, comment_id: int, user_id: int) -> bool:
    """Delete a comment on a post. Returns True if deleted."""
    comment = db.query(models.PostComment).filter(
        models.PostComment.id == comment_id,
        models.PostComment.user_id == user_id,
    ).first()
    if not comment:
        return False

    post_id = comment.post_id
    # Count this comment + its replies
    reply_count = db.query(func.count(models.PostComment.id)).filter(
        models.PostComment.parent_id == comment_id
    ).scalar() or 0
    delete_count = 1 + reply_count

    db.delete(comment)
    db.query(models.Post).filter(models.Post.id == post_id).update(
        {"comment_count": func.greatest(models.Post.comment_count - delete_count, 0)}
    )
    db.commit()
    return True
