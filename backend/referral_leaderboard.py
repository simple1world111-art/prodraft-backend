"""
Referral Leaderboard API routes.
Weekly leaderboard tracking referral counts with tiered rewards.
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import func, desc, text
from datetime import datetime, timedelta, date
from typing import Optional
import json

from . import models, schemas, crud, auth, database

router = APIRouter(
    prefix="/referral-leaderboard",
    tags=["referral-leaderboard"],
)

DEFAULT_REWARDS = [500, 450, 400, 350, 300, 250, 200, 175, 150, 100]
LEADERBOARD_TOP_N = 15


def _get_display_name(user) -> str:
    """Get user display name: prefer username (mobile), then email prefix."""
    if user.mobile and not user.mobile.startswith('G_'):
        return user.mobile
    if user.email:
        return user.email.split('@')[0]
    return "User"


def _mask_username(name: str) -> str:
    """Mask username for leaderboard display: keep first 2 and last char."""
    if not name:
        return "***"
    if len(name) <= 2:
        return name[0] + "***"
    if len(name) <= 4:
        return name[:1] + "***" + name[-1]
    return name[:2] + "***" + name[-1]


def _get_week_start(dt: datetime = None) -> date:
    """Get Monday of the given week (or current week)."""
    if dt is None:
        dt = datetime.utcnow()
    monday = dt - timedelta(days=dt.weekday())
    return monday.date() if isinstance(monday, datetime) else monday


def _get_reward_tiers(db: Session) -> list:
    """Get reward tiers from SiteConfig."""
    config_val = crud.get_site_config(db, "referral_leaderboard_rewards", "")
    if config_val:
        try:
            return json.loads(config_val)
        except (json.JSONDecodeError, TypeError):
            pass
    return DEFAULT_REWARDS


def _query_leaderboard_live(db: Session, week_start: date, top_n: int = LEADERBOARD_TOP_N):
    """Query real-time referral leaderboard for a given week."""
    week_end = week_start + timedelta(days=7)
    ws = datetime(week_start.year, week_start.month, week_start.day)
    we = datetime(week_end.year, week_end.month, week_end.day)

    results = db.query(
        models.User.id,
        models.User.mobile,
        models.User.email,
        models.User.avatar_url,
        func.count(models.User.id).label("referral_count"),
    ).join(
        models.User, models.User.referred_by_id == models.User.id,
        isouter=False,
    )
    # The above join is wrong—we need a self-join. Use aliased approach.
    # Let me use raw SQL for clarity.
    rows = db.execute(text("""
        SELECT 
            u.id, u.mobile, u.email, u.avatar_url,
            COUNT(r.id) as referral_count,
            MIN(r.created_at) as first_referral_at
        FROM users u
        JOIN users r ON r.referred_by_id = u.id
            AND r.created_at >= :ws
            AND r.created_at < :we
            AND r.is_banned = false
        GROUP BY u.id, u.mobile, u.email, u.avatar_url
        ORDER BY referral_count DESC, first_referral_at ASC
        LIMIT :top_n
    """), {"ws": ws, "we": we, "top_n": top_n}).fetchall()

    return rows


def _build_public_leaderboard(
    db: Session,
    week_start: date,
    current_user_id: int = None,
) -> schemas.ReferralLeaderboardResponse:
    """Build public leaderboard response (masked names) for a given week."""
    rewards = _get_reward_tiers(db)
    rows = _query_leaderboard_live(db, week_start)
    week_end = week_start + timedelta(days=7)

    entries = []
    my_rank = None
    my_count = 0
    for idx, row in enumerate(rows):
        rank = idx + 1
        display_name = _get_display_name(row)
        reward = rewards[idx] if idx < len(rewards) else 0
        entries.append(schemas.ReferralLeaderboardEntry(
            rank=rank,
            display_name=_mask_username(display_name),
            avatar_url=row.avatar_url,
            referral_count=row.referral_count,
            reward_credits=reward,
        ))
        if current_user_id and row.id == current_user_id:
            my_rank = rank
            my_count = row.referral_count

    # Check snapshot for rewards_granted
    snapshot = db.query(models.ReferralLeaderboardWeekly).filter(
        models.ReferralLeaderboardWeekly.week_start == week_start,
        models.ReferralLeaderboardWeekly.reward_granted == True,
    ).first()

    return schemas.ReferralLeaderboardResponse(
        week_start=str(week_start),
        week_end=str(week_end),
        leaderboard=entries,
        my_rank=my_rank,
        my_referral_count=my_count,
        rewards_granted=snapshot is not None,
    )


# ─── Public Endpoints ───

@router.get("", response_model=schemas.ReferralLeaderboardFullResponse)
def get_referral_leaderboard(
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.get_current_user_optional),
):
    """Get current week and previous week referral leaderboard."""
    enabled = crud.get_site_config_int(db, "referral_leaderboard_enabled", 1)
    if not enabled:
        raise HTTPException(status_code=404, detail="Referral leaderboard is disabled")

    user_id = current_user.id if current_user else None
    current_week = _get_week_start()
    previous_week = current_week - timedelta(days=7)

    return schemas.ReferralLeaderboardFullResponse(
        current_week=_build_public_leaderboard(db, current_week, user_id),
        previous_week=_build_public_leaderboard(db, previous_week, user_id),
    )


@router.get("/rewards", response_model=dict)
def get_reward_tiers(
    db: Session = Depends(database.get_db),
):
    """Get the current reward tier configuration."""
    rewards = _get_reward_tiers(db)
    return {"rewards": rewards, "top_n": LEADERBOARD_TOP_N}


# ─── Admin Endpoints ───

@router.get("/admin", response_model=schemas.AdminReferralLeaderboardResponse)
def admin_get_leaderboard(
    week_start: Optional[str] = Query(None, description="Week start date YYYY-MM-DD"),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(auth.get_current_user),
):
    """Admin: Get full leaderboard with unmasked user info."""
    if current_admin.role not in ("admin", "moderator"):
        raise HTTPException(status_code=403, detail="Not authorized")

    if week_start:
        try:
            ws = date.fromisoformat(week_start)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date format, use YYYY-MM-DD")
    else:
        ws = _get_week_start()

    rewards = _get_reward_tiers(db)
    rows = _query_leaderboard_live(db, ws)
    week_end = ws + timedelta(days=7)

    # Check if snapshot exists with grant status
    snapshots = {
        s.user_id: s for s in
        db.query(models.ReferralLeaderboardWeekly).filter(
            models.ReferralLeaderboardWeekly.week_start == ws
        ).all()
    }

    entries = []
    total_referrals = 0
    for idx, row in enumerate(rows):
        rank = idx + 1
        display_name = _get_display_name(row)
        reward = rewards[idx] if idx < len(rewards) else 0
        snap = snapshots.get(row.id)
        entries.append(schemas.AdminReferralEntry(
            rank=rank,
            user_id=row.id,
            email=row.email,
            mobile=row.mobile,
            display_name=display_name,
            referral_count=row.referral_count,
            reward_credits=reward,
            reward_granted=snap.reward_granted if snap else False,
        ))
        total_referrals += row.referral_count

    return schemas.AdminReferralLeaderboardResponse(
        week_start=str(ws),
        week_end=str(week_end),
        leaderboard=entries,
        total_referrals=total_referrals,
    )


@router.post("/admin/snapshot")
def admin_snapshot_week(
    req: schemas.GrantRewardsRequest,
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(auth.get_current_user),
):
    """Admin: Create snapshot for a given week (idempotent)."""
    if current_admin.role != "admin":
        raise HTTPException(status_code=403, detail="Super Admin privilege required")

    try:
        ws = date.fromisoformat(req.week_start)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format")

    # Check existing
    existing = db.query(models.ReferralLeaderboardWeekly).filter(
        models.ReferralLeaderboardWeekly.week_start == ws
    ).first()
    if existing:
        return {"status": "already_exists", "message": "Snapshot already exists for this week"}

    rewards = _get_reward_tiers(db)
    rows = _query_leaderboard_live(db, ws)

    count = 0
    for idx, row in enumerate(rows[:LEADERBOARD_TOP_N]):
        rank = idx + 1
        reward = rewards[idx] if idx < len(rewards) else 0
        record = models.ReferralLeaderboardWeekly(
            week_start=ws,
            user_id=row.id,
            referral_count=row.referral_count,
            rank=rank,
            reward_credits=reward,
        )
        db.add(record)
        count += 1

    db.commit()
    return {"status": "created", "entries": count}


@router.post("/admin/grant-rewards", response_model=schemas.GrantRewardsResponse)
def admin_grant_rewards(
    req: schemas.GrantRewardsRequest,
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(auth.get_current_user),
):
    """Admin: Grant reward credits to leaderboard winners."""
    if current_admin.role != "admin":
        raise HTTPException(status_code=403, detail="Super Admin privilege required")

    try:
        ws = date.fromisoformat(req.week_start)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format")

    # Ensure snapshot exists, auto-create if not
    snapshots = db.query(models.ReferralLeaderboardWeekly).filter(
        models.ReferralLeaderboardWeekly.week_start == ws,
        models.ReferralLeaderboardWeekly.reward_credits > 0,
        models.ReferralLeaderboardWeekly.reward_granted == False,
    ).order_by(models.ReferralLeaderboardWeekly.rank).all()

    if not snapshots:
        # Try auto-snapshot first
        existing = db.query(models.ReferralLeaderboardWeekly).filter(
            models.ReferralLeaderboardWeekly.week_start == ws
        ).first()
        if existing:
            raise HTTPException(status_code=400, detail="All rewards already granted for this week")
        # Auto create snapshot
        rewards = _get_reward_tiers(db)
        rows = _query_leaderboard_live(db, ws)
        for idx, row in enumerate(rows[:LEADERBOARD_TOP_N]):
            rank = idx + 1
            reward = rewards[idx] if idx < len(rewards) else 0
            record = models.ReferralLeaderboardWeekly(
                week_start=ws,
                user_id=row.id,
                referral_count=row.referral_count,
                rank=rank,
                reward_credits=reward,
            )
            db.add(record)
        db.commit()
        # Re-query
        snapshots = db.query(models.ReferralLeaderboardWeekly).filter(
            models.ReferralLeaderboardWeekly.week_start == ws,
            models.ReferralLeaderboardWeekly.reward_credits > 0,
            models.ReferralLeaderboardWeekly.reward_granted == False,
        ).order_by(models.ReferralLeaderboardWeekly.rank).all()

    granted_count = 0
    total_credits = 0
    for snap in snapshots:
        crud.add_credit_transaction(
            db, snap.user_id, snap.reward_credits, "REFERRAL_LEADERBOARD",
            description=f"Referral leaderboard reward - Week of {ws} - Rank #{snap.rank}",
        )
        snap.reward_granted = True
        snap.granted_at = datetime.utcnow()
        granted_count += 1
        total_credits += snap.reward_credits

        # Notify winner
        crud.create_notification(
            db, snap.user_id, "SYSTEM",
            title=f"🏆 Referral Rank #{snap.rank}! +{snap.reward_credits} credits",
            body=f"Congratulations! You ranked #{snap.rank} on the weekly referral leaderboard and earned {snap.reward_credits} credits! Check Invite Ranking in the Community page.",
        )

    db.commit()

    return schemas.GrantRewardsResponse(
        week_start=str(ws),
        granted_count=granted_count,
        total_credits_granted=total_credits,
    )
