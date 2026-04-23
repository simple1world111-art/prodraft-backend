"""
Achievement system — lazy-evaluated, lifetime cumulative badges.
All rewards are admin-configurable via SiteConfig keys.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import func, distinct
from datetime import datetime

from . import models, schemas, crud, auth, database

router = APIRouter(prefix="/achievements", tags=["achievements"])

# ─── Achievement Definitions ────────────────────────────────

ACHIEVEMENTS = {
    # ──── Creation ────
    "CREATE_1": {
        "title": "First Creation",
        "description": "Complete your first creation",
        "icon": "🌱",
        "category": "create",
        "threshold": 1,
        "default_reward": 50,
        "config_reward": "ach_CREATE_1_reward",
        "counter": "tasks_completed",
    },
    "CREATE_50": {
        "title": "Creator Pro",
        "description": "Complete 50 creations",
        "icon": "🎨",
        "category": "create",
        "threshold": 50,
        "default_reward": 200,
        "config_reward": "ach_CREATE_50_reward",
        "counter": "tasks_completed",
    },
    "CREATE_200": {
        "title": "Master Creator",
        "description": "Complete 200 creations",
        "icon": "👨‍🎨",
        "category": "create",
        "threshold": 200,
        "default_reward": 500,
        "config_reward": "ach_CREATE_200_reward",
        "counter": "tasks_completed",
    },
    "CREATE_ALL": {
        "title": "All-Rounder",
        "description": "Complete 10+ of each type (Image, Video, V2V)",
        "icon": "🏆",
        "category": "create",
        "threshold": 10,
        "default_reward": 300,
        "config_reward": "ach_CREATE_ALL_reward",
        "counter": "min_type_count",
    },

    # ──── Social ────
    "SOCIAL_SHARE_10": {
        "title": "Sharing is Caring",
        "description": "Share 10 creations to community",
        "icon": "📢",
        "category": "social",
        "threshold": 10,
        "default_reward": 100,
        "config_reward": "ach_SOCIAL_SHARE_10_reward",
        "counter": "tasks_shared",
    },
    "SOCIAL_COMMENT_50": {
        "title": "Commentator",
        "description": "Post 50 comments",
        "icon": "💬",
        "category": "social",
        "threshold": 50,
        "default_reward": 150,
        "config_reward": "ach_SOCIAL_COMMENT_50_reward",
        "counter": "comments_made",
    },
    "SOCIAL_FIRST_REACTION": {
        "title": "First Spark",
        "description": "Receive your first reaction on any creation",
        "icon": "✨",
        "category": "social",
        "threshold": 1,
        "default_reward": 30,
        "config_reward": "ach_SOCIAL_FIRST_REACTION_reward",
        "counter": "reactions_received_all",
    },
    "SOCIAL_REACTION_1000": {
        "title": "Community Icon",
        "description": "Receive 1000 reactions in total",
        "icon": "👑",
        "category": "social",
        "threshold": 1000,
        "default_reward": 500,
        "config_reward": "ach_SOCIAL_REACTION_1000_reward",
        "counter": "reactions_received_all",
    },

    # ──── Reaction ────
    "REACTION_LIKE_200": {
        "title": "People's Choice",
        "description": "Receive 200 👍 likes",
        "icon": "👍",
        "category": "reaction",
        "threshold": 200,
        "default_reward": 200,
        "config_reward": "ach_REACTION_LIKE_200_reward",
        "counter": "reactions_received_like",
    },
    "REACTION_HEART_200": {
        "title": "Heartbreaker",
        "description": "Receive 200 ❤️ hearts",
        "icon": "❤️",
        "category": "reaction",
        "threshold": 200,
        "default_reward": 200,
        "config_reward": "ach_REACTION_HEART_200_reward",
        "counter": "reactions_received_heart",
    },
    "REACTION_LAUGH_200": {
        "title": "Joy Bringer",
        "description": "Receive 200 😂 laughs",
        "icon": "😂",
        "category": "reaction",
        "threshold": 200,
        "default_reward": 200,
        "config_reward": "ach_REACTION_LAUGH_200_reward",
        "counter": "reactions_received_laugh",
    },
    "REACTION_CRY_100": {
        "title": "Tear Jerker",
        "description": "Receive 100 😢 cry reactions",
        "icon": "😢",
        "category": "reaction",
        "threshold": 100,
        "default_reward": 150,
        "config_reward": "ach_REACTION_CRY_100_reward",
        "counter": "reactions_received_cry",
    },
    "REACTION_LIGHTNING_100": {
        "title": "Electrifying",
        "description": "Receive 100 ⚡ lightning reactions",
        "icon": "⚡",
        "category": "reaction",
        "threshold": 100,
        "default_reward": 150,
        "config_reward": "ach_REACTION_LIGHTNING_100_reward",
        "counter": "reactions_received_lightning",
    },
    "REACTION_ALL_50": {
        "title": "Universal Appeal",
        "description": "Receive 50+ of every reaction type",
        "icon": "🌈",
        "category": "reaction",
        "threshold": 50,
        "default_reward": 500,
        "config_reward": "ach_REACTION_ALL_50_reward",
        "counter": "min_reactions_by_type",
    },
    "SOCIAL_DIVERSE_100": {
        "title": "Versatile Artist",
        "description": "Single creation with ≥3 reaction types & ≥100 total reactions",
        "icon": "🎭",
        "category": "reaction",
        "threshold": 1,
        "default_reward": 300,
        "config_reward": "ach_SOCIAL_DIVERSE_100_reward",
        "counter": "max_task_reaction_types",
    },
    "CREATE_VIRAL": {
        "title": "Viral Hit",
        "description": "Single creation with ≥50 reactions",
        "icon": "🔥",
        "category": "reaction",
        "threshold": 50,
        "default_reward": 300,
        "config_reward": "ach_CREATE_VIRAL_reward",
        "counter": "max_task_reactions",
    },

    # ──── Check-in ────
    "CHECKIN_30": {
        "title": "Regular",
        "description": "Check in for 30 days total",
        "icon": "📅",
        "category": "checkin",
        "threshold": 30,
        "default_reward": 100,
        "config_reward": "ach_CHECKIN_30_reward",
        "counter": "total_checkins",
    },
    "CHECKIN_STREAK_7": {
        "title": "Week Warrior",
        "description": "Achieve a 7-day check-in streak",
        "icon": "🔥",
        "category": "checkin",
        "threshold": 7,
        "default_reward": 150,
        "config_reward": "ach_CHECKIN_STREAK_7_reward",
        "counter": "max_streak",
    },

    # ──── Purchase ────
    "PURCHASE_500": {
        "title": "First Buyer",
        "description": "Earn 500 credits via purchase/subscribe/paid spin",
        "icon": "💵",
        "category": "purchase",
        "threshold": 500,
        "default_reward": 100,
        "config_reward": "ach_PURCHASE_500_reward",
        "counter": "credits_paid_total",
    },
    "PURCHASE_2000": {
        "title": "Supporter",
        "description": "Earn 2000 credits via purchase/subscribe/paid spin",
        "icon": "💰",
        "category": "purchase",
        "threshold": 2000,
        "default_reward": 200,
        "config_reward": "ach_PURCHASE_2000_reward",
        "counter": "credits_paid_total",
    },
    "PURCHASE_5000": {
        "title": "VIP Patron",
        "description": "Earn 5000 credits via purchase/subscribe/paid spin",
        "icon": "💎",
        "category": "purchase",
        "threshold": 5000,
        "default_reward": 300,
        "config_reward": "ach_PURCHASE_5000_reward",
        "counter": "credits_paid_total",
    },
    "PURCHASE_8000": {
        "title": "Premium Patron",
        "description": "Earn 8000 credits via purchase/subscribe/paid spin",
        "icon": "👑",
        "category": "purchase",
        "threshold": 8000,
        "default_reward": 500,
        "config_reward": "ach_PURCHASE_8000_reward",
        "counter": "credits_paid_total",
    },
    "PURCHASE_12000": {
        "title": "Diamond Patron",
        "description": "Earn 12000 credits via purchase/subscribe/paid spin",
        "icon": "🏅",
        "category": "purchase",
        "threshold": 12000,
        "default_reward": 800,
        "config_reward": "ach_PURCHASE_12000_reward",
        "counter": "credits_paid_total",
    },

    # ──── Follower ────
    "FOLLOWER_10": {
        "title": "Rising Star",
        "description": "Gain 10 followers",
        "icon": "⭐",
        "category": "social",
        "threshold": 10,
        "default_reward": 100,
        "config_reward": "ach_FOLLOWER_10_reward",
        "counter": "followers_count",
    },
    "FOLLOWER_50": {
        "title": "Influencer",
        "description": "Gain 50 followers",
        "icon": "🌟",
        "category": "social",
        "threshold": 50,
        "default_reward": 300,
        "config_reward": "ach_FOLLOWER_50_reward",
        "counter": "followers_count",
    },
    "FOLLOWER_100": {
        "title": "Community Leader",
        "description": "Gain 100 followers",
        "icon": "👑",
        "category": "social",
        "threshold": 100,
        "default_reward": 500,
        "config_reward": "ach_FOLLOWER_100_reward",
        "counter": "followers_count",
    },

    # ──── Referral ────
    "REFERRAL_5": {
        "title": "Connector",
        "description": "Invite 5 friends to join",
        "icon": "🤝",
        "category": "referral",
        "threshold": 5,
        "default_reward": 500,
        "config_reward": "ach_REFERRAL_5_reward",
        "counter": "referral_count",
    },
    "REFERRAL_20": {
        "title": "Influencer",
        "description": "Invite 20 friends to join",
        "icon": "📣",
        "category": "referral",
        "threshold": 20,
        "default_reward": 2000,
        "config_reward": "ach_REFERRAL_20_reward",
        "counter": "referral_count",
    },
    "REFERRAL_50": {
        "title": "Ambassador",
        "description": "Invite 50 friends to join",
        "icon": "🌟",
        "category": "referral",
        "threshold": 50,
        "default_reward": 5000,
        "config_reward": "ach_REFERRAL_50_reward",
        "counter": "referral_count",
    },
}

# Category display order
CATEGORY_ORDER = ["referral", "create", "social", "reaction", "checkin", "purchase"]


def _get_reward(db: Session, achievement_key: str) -> int:
    ach = ACHIEVEMENTS[achievement_key]
    return crud.get_site_config_int(db, ach["config_reward"], ach["default_reward"])


def _aggregate_counters(db: Session, user_id: int) -> dict:
    """Aggregate all achievement-related counters in batch."""

    # Per-type task counts
    type_counts = db.query(
        models.Task.type,
        func.count(models.Task.id).label("cnt"),
    ).filter(
        models.Task.user_id == user_id,
        models.Task.status == "COMPLETED",
    ).group_by(models.Task.type).all()

    type_map = {r.type: r.cnt for r in type_counts}
    tasks_image = type_map.get("IMAGE", 0)
    tasks_video = type_map.get("VIDEO", 0)
    tasks_v2v = type_map.get("VIDEO2VIDEO", 0)
    tasks_completed = sum(type_map.values())

    # Shared (public) tasks
    tasks_shared = db.query(func.count(models.Task.id)).filter(
        models.Task.user_id == user_id,
        models.Task.status == "COMPLETED",
        models.Task.is_public == True,
    ).scalar() or 0

    # Comments made
    comments_made = db.query(func.count(models.TaskComment.id)).filter(
        models.TaskComment.user_id == user_id
    ).scalar() or 0

    # Reactions received (grouped by type, excluding self-reactions)
    reaction_stats = db.query(
        models.TaskReaction.reaction,
        func.count(models.TaskReaction.id).label("cnt"),
    ).join(
        models.Task, models.TaskReaction.task_id == models.Task.id
    ).filter(
        models.Task.user_id == user_id,
        models.TaskReaction.user_id != user_id,
    ).group_by(models.TaskReaction.reaction).all()

    reaction_counts = {r.reaction: r.cnt for r in reaction_stats}
    reactions_like = reaction_counts.get("like", 0)
    reactions_heart = reaction_counts.get("heart", 0)
    reactions_laugh = reaction_counts.get("laugh", 0)
    reactions_cry = reaction_counts.get("cry", 0)
    reactions_lightning = reaction_counts.get("lightning", 0)
    reactions_all = sum(reaction_counts.values())

    # Per-task stats for Viral Hit + Versatile Artist
    per_task_stats = db.query(
        func.count(models.TaskReaction.id).label("reaction_count"),
        func.count(distinct(models.TaskReaction.reaction)).label("reaction_types"),
    ).join(
        models.Task, models.TaskReaction.task_id == models.Task.id
    ).filter(
        models.Task.user_id == user_id,
        models.TaskReaction.user_id != user_id,
    ).group_by(models.TaskReaction.task_id).all()

    max_task_reactions = max((r.reaction_count for r in per_task_stats), default=0)
    max_task_reaction_types = 0
    for r in per_task_stats:
        if r.reaction_types >= 3 and r.reaction_count >= 100:
            max_task_reaction_types = 1
            break

    # Check-in data
    checkin_status = db.query(models.UserCheckinStatus).filter(
        models.UserCheckinStatus.user_id == user_id
    ).first()

    # Paid credits: PURCHASE + SUBSCRIBE + paid SPIN_WIN
    paid_direct = db.query(
        func.coalesce(func.sum(models.CreditTransaction.amount), 0)
    ).filter(
        models.CreditTransaction.user_id == user_id,
        models.CreditTransaction.type.in_(["PURCHASE", "SUBSCRIBE"]),
        models.CreditTransaction.amount > 0,
    ).scalar() or 0

    paid_spin = db.query(
        func.coalesce(func.sum(models.SpinRecord.prize_amount), 0)
    ).filter(
        models.SpinRecord.user_id == user_id,
        models.SpinRecord.is_free == False,
    ).scalar() or 0

    credits_paid_total = paid_direct + paid_spin

    # Referral count (how many users this user has invited)
    referral_count = db.query(func.count(models.User.id)).filter(
        models.User.referred_by_id == user_id
    ).scalar() or 0

    # Follower count
    followers_count = db.query(func.count(models.UserFollow.id)).filter(
        models.UserFollow.following_id == user_id
    ).scalar() or 0

    return {
        "tasks_completed": tasks_completed,
        "tasks_image": tasks_image,
        "tasks_video": tasks_video,
        "tasks_v2v": tasks_v2v,
        "tasks_shared": tasks_shared,
        "comments_made": comments_made,
        "reactions_received_all": reactions_all,
        "reactions_received_like": reactions_like,
        "reactions_received_heart": reactions_heart,
        "reactions_received_laugh": reactions_laugh,
        "reactions_received_cry": reactions_cry,
        "reactions_received_lightning": reactions_lightning,
        "min_reactions_by_type": min(reactions_like, reactions_heart, reactions_laugh,
                                     reactions_cry, reactions_lightning),
        "max_task_reactions": max_task_reactions,
        "max_task_reaction_types": max_task_reaction_types,
        "min_type_count": min(tasks_image, tasks_video, tasks_v2v),
        "total_checkins": checkin_status.total_checkins if checkin_status else 0,
        "max_streak": checkin_status.current_streak if checkin_status else 0,
        "credits_paid_total": credits_paid_total,
        "referral_count": referral_count,
        "followers_count": followers_count,
    }


def get_achievement_status(db: Session, user_id: int) -> schemas.AchievementStatusResponse:
    """Evaluate all achievements, update progress, detect newly unlocked."""
    enabled = crud.get_site_config(db, "achievement_enabled", "true").lower() == "true"
    if not enabled:
        return schemas.AchievementStatusResponse(achievements=[], total_claimable=0, newly_unlocked=[])

    counters = _aggregate_counters(db, user_id)

    # Load existing records
    existing = {
        r.achievement_key: r
        for r in db.query(models.UserAchievement).filter(
            models.UserAchievement.user_id == user_id
        ).all()
    }

    items = []
    total_claimable = 0
    newly_unlocked = []

    for key, ach in ACHIEVEMENTS.items():
        progress = counters.get(ach["counter"], 0)
        should_unlock = progress >= ach["threshold"]
        reward = _get_reward(db, key)

        record = existing.get(key)
        if record is None:
            record = models.UserAchievement(
                user_id=user_id,
                achievement_key=key,
                progress=progress,
                unlocked=should_unlock,
                claimed=False,
                unlocked_at=datetime.utcnow() if should_unlock else None,
            )
            db.add(record)
            if should_unlock:
                newly_unlocked.append(key)
        else:
            record.progress = progress
            if should_unlock and not record.unlocked:
                record.unlocked = True
                record.unlocked_at = datetime.utcnow()
                newly_unlocked.append(key)

        if record.unlocked and not record.claimed:
            total_claimable += 1

        items.append(schemas.AchievementItem(
            key=key,
            title=ach["title"],
            description=ach["description"],
            icon=ach["icon"],
            category=ach["category"],
            threshold=ach["threshold"],
            reward=reward,
            progress=progress,
            unlocked=bool(record.unlocked),
            claimed=bool(record.claimed),
        ))

    db.commit()

    return schemas.AchievementStatusResponse(
        achievements=items,
        total_claimable=total_claimable,
        newly_unlocked=newly_unlocked,
    )


# ─── Follow Achievement Helper ──────────────────────────────

def check_follower_achievements(db: Session, user_id: int):
    """Called immediately after a user gains a new follower.
    Unlocks FOLLOWER_10 / FOLLOWER_50 / FOLLOWER_100 milestones so
    the user can claim them via the existing /achievements/claim endpoint."""
    follower_count = db.query(func.count(models.UserFollow.id)).filter(
        models.UserFollow.following_id == user_id
    ).scalar() or 0

    changed = False
    for key in ["FOLLOWER_10", "FOLLOWER_50", "FOLLOWER_100"]:
        definition = ACHIEVEMENTS[key]
        if follower_count < definition["threshold"]:
            continue
        record = db.query(models.UserAchievement).filter(
            models.UserAchievement.user_id == user_id,
            models.UserAchievement.achievement_key == key,
        ).first()
        if record and record.unlocked:
            continue
        if record:
            record.progress = follower_count
            record.unlocked = True
            record.unlocked_at = datetime.utcnow()
        else:
            db.add(models.UserAchievement(
                user_id=user_id,
                achievement_key=key,
                progress=follower_count,
                unlocked=True,
                unlocked_at=datetime.utcnow(),
                claimed=False,
            ))
        changed = True

    if changed:
        db.commit()


# ─── API Endpoints ──────────────────────────────────────────

@router.get("/status", response_model=schemas.AchievementStatusResponse)
def achievement_status(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    return get_achievement_status(db, current_user.id)


@router.post("/claim", response_model=schemas.AchievementClaimResponse)
def claim_achievement(
    req: schemas.AchievementClaimRequest,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    if req.achievement_key not in ACHIEVEMENTS:
        raise HTTPException(status_code=400, detail="Unknown achievement")

    record = db.query(models.UserAchievement).filter(
        models.UserAchievement.user_id == current_user.id,
        models.UserAchievement.achievement_key == req.achievement_key,
    ).first()

    if not record or not record.unlocked or record.claimed:
        raise HTTPException(status_code=400, detail="Achievement not claimable")

    # Expire overdue free credits before granting new ones
    crud.expire_free_credits(db, current_user.id)

    reward = _get_reward(db, req.achievement_key)
    crud.add_credit_transaction(
        db, current_user.id, reward, "ACHIEVEMENT",
        description=f"Achievement: {ACHIEVEMENTS[req.achievement_key]['title']}"
    )
    record.claimed = True
    record.claimed_at = datetime.utcnow()
    db.commit()

    uc = crud.get_or_create_user_credit(db, current_user.id)
    return schemas.AchievementClaimResponse(
        status="claimed",
        reward=reward,
        achievement_key=req.achievement_key,
        new_balance=uc.credits,
    )
