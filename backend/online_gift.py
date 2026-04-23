"""
Online Gift system API routes.
Rewards users for time actively spent on the site (tab visible, logged in).
Progress is tracked via client heartbeats that accumulate server-side active
seconds; claim eligibility requires accumulated active seconds to reach the
threshold for the next tier. Wall-clock time alone never advances the timer.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from datetime import datetime

from . import models, crud, auth, database

router = APIRouter(prefix="/online-gift", tags=["online-gift"])

# ── Defaults (can be overridden via SiteConfig) ──
DEFAULT_REWARD = 15              # credits per claim
DEFAULT_DAILY_MAX_CLAIMS = 3
# Tiered intervals: seconds of active time required between consecutive claims.
# tiered_intervals[i] is the active-time gap that must elapse SINCE the i-th
# claim (or since first login, for i=0) before the (i+1)-th claim is allowed.
# `active_seconds` is reset on every successful claim so the threshold is
# always interpreted as time *since* the last claim.
DEFAULT_TIERED_INTERVALS = [300, 600, 900]

# Max seconds a single heartbeat can advance the counter. Clients ping every
# ~20s; allow some slack for jitter/network delay while blocking forged values.
MAX_HEARTBEAT_DELTA = 30


class HeartbeatIn(BaseModel):
    seconds: int = Field(default=0, ge=0, le=3600)


def _get_config(db: Session):
    reward = int(crud.get_site_config(db, "online_gift_reward", str(DEFAULT_REWARD)))
    daily_max = int(crud.get_site_config(db, "online_gift_daily_max_claims", str(DEFAULT_DAILY_MAX_CLAIMS)))
    intervals_str = crud.get_site_config(
        db, "online_gift_tiered_intervals", ",".join(str(s) for s in DEFAULT_TIERED_INTERVALS)
    )
    try:
        tiered_intervals = [int(s.strip()) for s in intervals_str.split(",") if s.strip()]
    except (ValueError, AttributeError):
        tiered_intervals = list(DEFAULT_TIERED_INTERVALS)
    if not tiered_intervals:
        tiered_intervals = list(DEFAULT_TIERED_INTERVALS)
    return reward, daily_max, tiered_intervals


def _threshold_for_next(tiered_intervals: list, claims_done: int) -> int:
    """Active seconds (since the last claim, or since timer start for the
    first claim) required to claim the (claims_done + 1)-th gift."""
    idx = min(claims_done, len(tiered_intervals) - 1)
    return tiered_intervals[idx]


def _get_or_create_time_row(db: Session, user_id: int, today) -> models.DailyOnlineTime:
    row = (
        db.query(models.DailyOnlineTime)
        .filter(models.DailyOnlineTime.user_id == user_id, models.DailyOnlineTime.day == today)
        .first()
    )
    if row is None:
        row = models.DailyOnlineTime(user_id=user_id, day=today, active_seconds=0)
        db.add(row)
        db.flush()
    return row


def _count_today_claims(db: Session, user_id: int, today) -> int:
    start = datetime(today.year, today.month, today.day)
    return (
        db.query(models.OnlineGiftClaim)
        .filter(
            models.OnlineGiftClaim.user_id == user_id,
            models.OnlineGiftClaim.claimed_at >= start,
            models.OnlineGiftClaim.credits_granted > 0,
        )
        .count()
    )


def _build_status(db: Session, user_id: int):
    reward, daily_max, tiered_intervals = _get_config(db)
    today = datetime.utcnow().date()

    today_claims = _count_today_claims(db, user_id, today)
    row = (
        db.query(models.DailyOnlineTime)
        .filter(models.DailyOnlineTime.user_id == user_id, models.DailyOnlineTime.day == today)
        .first()
    )
    active = row.active_seconds if row else 0

    next_threshold = _threshold_for_next(tiered_intervals, today_claims)
    seconds_remaining = max(0, next_threshold - active)
    can_claim = seconds_remaining == 0 and today_claims < daily_max

    # Surface the current tier's interval (time between this and the previous claim)
    idx = min(today_claims, len(tiered_intervals) - 1)
    interval = tiered_intervals[idx]

    return {
        "can_claim": can_claim,
        "seconds_remaining": seconds_remaining,
        "reward": reward,
        "interval_seconds": interval,
        "today_claims": today_claims,
        "today_earned": today_claims * reward,
        "daily_max_claims": daily_max,
        "tiered_intervals": tiered_intervals,
        "active_seconds": active,
        "next_threshold_seconds": next_threshold,
    }


@router.get("/status")
def get_online_gift_status(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    return _build_status(db, current_user.id)


@router.post("/heartbeat")
def online_gift_heartbeat(
    payload: HeartbeatIn,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Advance the user's active-seconds counter. Client reports elapsed seconds
    since its last heartbeat; server caps by MAX_HEARTBEAT_DELTA and by the
    wall-clock gap to last_heartbeat_at to prevent forgery."""
    today = datetime.utcnow().date()
    now = datetime.utcnow()

    row = _get_or_create_time_row(db, current_user.id, today)

    delta = min(max(0, payload.seconds), MAX_HEARTBEAT_DELTA)
    if row.last_heartbeat_at is not None:
        wall_gap = int((now - row.last_heartbeat_at).total_seconds())
        if wall_gap < 0:
            wall_gap = 0
        delta = min(delta, wall_gap)

    row.active_seconds = (row.active_seconds or 0) + delta
    row.last_heartbeat_at = now
    db.commit()

    return _build_status(db, current_user.id)


@router.post("/claim")
def claim_online_gift(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Claim an online gift. Requires accumulated active seconds to have
    reached the threshold for the next tier."""
    reward, daily_max, tiered_intervals = _get_config(db)
    today = datetime.utcnow().date()

    today_claims = _count_today_claims(db, current_user.id, today)
    if today_claims >= daily_max:
        raise HTTPException(status_code=400, detail=f"Daily limit reached ({daily_max} claims per day).")

    row = (
        db.query(models.DailyOnlineTime)
        .filter(models.DailyOnlineTime.user_id == current_user.id, models.DailyOnlineTime.day == today)
        .first()
    )
    active = row.active_seconds if row else 0
    next_threshold = _threshold_for_next(tiered_intervals, today_claims)

    if active < next_threshold:
        remaining = next_threshold - active
        raise HTTPException(status_code=400, detail=f"Please wait {remaining} more seconds.")

    crud.expire_free_credits(db, current_user.id)
    crud.add_credit_transaction(db, current_user.id, reward, "ONLINE_GIFT", f"Online gift +{reward}")

    claim = models.OnlineGiftClaim(user_id=current_user.id, credits_granted=reward)
    db.add(claim)

    # Reset active-seconds counter so the next tier's interval is measured
    # from this moment forward (not cumulatively across claims). This also
    # self-heals legacy users whose row may not exist yet.
    if row is None:
        row = _get_or_create_time_row(db, current_user.id, today)
    row.active_seconds = 0
    db.commit()

    return _build_status(db, current_user.id) | {"status": "claimed"}


@router.post("/start-timer")
def start_online_gift_timer(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Legacy endpoint retained for client compatibility. No-op: timer state
    now derives from accumulated active seconds, not a seed record."""
    return _build_status(db, current_user.id) | {"status": "ok"}
