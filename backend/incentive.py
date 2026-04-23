"""
Incentive system API routes.
Provides daily check-in, streak bonuses, and spending milestone rewards.
All rewards require manual claiming by the user.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from datetime import datetime, timedelta, date
import calendar

import json as _json

from . import models, schemas, crud, auth, database
from . import daily_task as _daily_task
from . import achievement as _achievement

# ─── Lazy import to avoid circular dependency ──────────────
def _get_spin_helpers():
    from . import spin as spin_module
    return spin_module._get_or_create_spin_balance

router = APIRouter(
    prefix="/incentive",
    tags=["incentive"],
)

# ─── Default Configuration Constants ──────────────────────

INCENTIVE_DAILY_CHECKIN = 30

DEFAULT_STREAK_BONUSES = [
    {"key": "STREAK_1",  "days": 1,  "bonus": 10},
    {"key": "STREAK_3",  "days": 3,  "bonus": 20},
    {"key": "STREAK_5",  "days": 5,  "bonus": 50},
    {"key": "STREAK_7",  "days": 7,  "bonus": 70},
    {"key": "STREAK_10", "days": 10, "bonus": 100},
    {"key": "STREAK_14", "days": 14, "bonus": 150},
    {"key": "STREAK_20", "days": 20, "bonus": 250},
]

DEFAULT_SPENDING_MILESTONES = [
    {"key": "SPEND_360",  "threshold": 360,  "reward": 20},
    {"key": "SPEND_800",  "threshold": 800,  "reward": 50},
    {"key": "SPEND_1800", "threshold": 1800, "reward": 100},
    {"key": "SPEND_2800", "threshold": 2800, "reward": 180},
    {"key": "SPEND_3800", "threshold": 3800, "reward": 300},
    {"key": "SPEND_5800", "threshold": 5800, "reward": 450},
    {"key": "SPEND_8000", "threshold": 8000, "reward": 650},
]


def get_streak_bonuses(db) -> list:
    """Read streak bonuses from SiteConfig, fallback to defaults."""
    raw = crud.get_site_config(db, "incentive_streak_bonuses", "")
    if raw:
        try:
            return _json.loads(raw)
        except (ValueError, TypeError):
            pass
    return DEFAULT_STREAK_BONUSES


def get_spending_milestones(db) -> list:
    """Read spending milestones from SiteConfig, fallback to defaults."""
    raw = crud.get_site_config(db, "incentive_spending_milestones", "")
    if raw:
        try:
            return _json.loads(raw)
        except (ValueError, TypeError):
            pass
    return DEFAULT_SPENDING_MILESTONES

# Old keys that were replaced — users who claimed the old key should be
# treated as having claimed the corresponding new key.
_OLD_KEY_TO_NEW = {
    # ── V1~V6 legacy keys ──
    "SPEND_150":  "SPEND_360",
    "SPEND_300":  "SPEND_360",
    "SPEND_400":  "SPEND_360",
    "SPEND_500":  "SPEND_800",
    "SPEND_600":  "SPEND_800",
    "SPEND_720":  "SPEND_800",
    "SPEND_1000": "SPEND_1800",
    "SPEND_1200": "SPEND_1800",
    "SPEND_1440": "SPEND_1800",
    "SPEND_1600": "SPEND_2800",
    "SPEND_1920": "SPEND_2800",
    "SPEND_2304": "SPEND_2800",
    "SPEND_2400": "SPEND_3800",
    "SPEND_2500": "SPEND_3800",
    "SPEND_2880": "SPEND_3800",
    "SPEND_3456": "SPEND_3800",
    "SPEND_3600": "SPEND_5800",
    "SPEND_4320": "SPEND_5800",
    "SPEND_5000": "SPEND_8000",
    "SPEND_5184": "SPEND_8000",
    "SPEND_6000": "SPEND_8000",
    "SPEND_7000": "SPEND_8000",
    "SPEND_7200": "SPEND_8000",
}
_NEW_KEY_TO_OLD = {v: k for k, v in _OLD_KEY_TO_NEW.items()}


# ─── Helper Functions ──────────────────────────────────────

def _get_or_create_checkin_status(db: Session, user_id: int) -> models.UserCheckinStatus:
    """Get or lazily create a UserCheckinStatus row."""
    cs = db.query(models.UserCheckinStatus).filter(
        models.UserCheckinStatus.user_id == user_id
    ).first()
    if not cs:
        cs = models.UserCheckinStatus(user_id=user_id, current_streak=0, total_checkins=0)
        db.add(cs)
        db.flush()
    return cs


def _get_month_reset_date(today: date) -> str:
    """Return the first day of the next month as YYYY-MM-DD string."""
    if today.month == 12:
        return f"{today.year + 1}-01-01"
    else:
        return f"{today.year}-{today.month + 1:02d}-01"


def _count_month_checkins(db: Session, user_id: int, today: date) -> int:
    """Count total check-in days for the current month."""
    month_start = date(today.year, today.month, 1)
    num_days = calendar.monthrange(today.year, today.month)[1]
    month_end = date(today.year, today.month, num_days)
    return db.query(models.UserCheckin).filter(
        models.UserCheckin.user_id == user_id,
        models.UserCheckin.checkin_date >= month_start,
        models.UserCheckin.checkin_date <= month_end,
    ).count()


def _get_claimable_streak_bonuses(
    db: Session, user_id: int, current_streak: int, current_month: str,
    streak_bonuses: list | None = None,
) -> list:
    """Return list of streak bonus items with unlocked/claimed status."""
    # Get all claimed bonuses for this month
    claimed = db.query(models.StreakBonusClaim).filter(
        models.StreakBonusClaim.user_id == user_id,
        models.StreakBonusClaim.month == current_month
    ).all()
    claimed_keys = {c.streak_key for c in claimed}

    if streak_bonuses is None:
        streak_bonuses = get_streak_bonuses(db)

    result = []
    for sb in streak_bonuses:
        unlocked = current_streak >= sb["days"]
        claimed_flag = sb["key"] in claimed_keys
        result.append({
            "key": sb["key"],
            "days": sb["days"],
            "bonus": sb["bonus"],
            "unlocked": unlocked,
            "claimed": claimed_flag,
        })
    return result


def _get_next_streak_bonus(current_streak: int, streak_bonuses: list) -> dict | None:
    """Return the next streak bonus target, or None if all achieved."""
    for sb in streak_bonuses:
        if current_streak < sb["days"]:
            return {
                "target_day": sb["days"],
                "remaining_days": sb["days"] - current_streak,
                "bonus_credits": sb["bonus"],
            }
    return None


def _build_calendar(db: Session, user_id: int, today: date) -> list:
    """Build a calendar for the current month showing check-in status."""
    year, month = today.year, today.month
    num_days = calendar.monthrange(year, month)[1]

    # Fetch all check-ins for this month
    month_start = date(year, month, 1)
    month_end = date(year, month, num_days)
    checkins = db.query(models.UserCheckin).filter(
        models.UserCheckin.user_id == user_id,
        models.UserCheckin.checkin_date >= month_start,
        models.UserCheckin.checkin_date <= month_end,
    ).all()
    checkin_map = {c.checkin_date: c for c in checkins}

    cal = []
    for day in range(1, num_days + 1):
        d = date(year, month, day)
        ci = checkin_map.get(d)
        cal.append({
            "date": d.isoformat(),
            "checked": ci is not None,
            "streak_day": ci.streak_day if ci else None,
        })
    return cal


# ─── Endpoints ─────────────────────────────────────────────

@router.post("/checkin", response_model=schemas.CheckinResponse)
def daily_checkin(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """
    Daily check-in. Grants +20 credits immediately.
    Streak bonuses are NOT auto-granted — user must claim them separately.
    """
    today = datetime.utcnow().date()
    current_month = today.strftime("%Y-%m")

    # Expire overdue free credits before granting new ones
    crud.expire_free_credits(db, current_user.id)

    # Lock the status row to prevent concurrent check-ins
    cs = db.query(models.UserCheckinStatus).filter(
        models.UserCheckinStatus.user_id == current_user.id
    ).with_for_update().first()
    if not cs:
        cs = models.UserCheckinStatus(
            user_id=current_user.id, current_streak=0, total_checkins=0
        )
        db.add(cs)
        db.flush()
        cs = db.query(models.UserCheckinStatus).filter(
            models.UserCheckinStatus.user_id == current_user.id
        ).with_for_update().first()

    # Monthly reset
    if cs.streak_month != current_month:
        cs.current_streak = 0
        cs.streak_month = current_month

    # Already checked in today?
    if cs.last_checkin_date == today:
        raise HTTPException(status_code=400, detail="Already checked in today")

    # Cumulative check-in: increment monthly count (no longer requires consecutive)
    cs.current_streak += 1

    # Grant daily check-in credits
    crud.add_credit_transaction(
        db, current_user.id, INCENTIVE_DAILY_CHECKIN, "CHECKIN",
        description=f"Daily check-in Day {cs.current_streak}"
    )

    # Update status
    cs.last_checkin_date = today
    cs.total_checkins += 1

    # Write check-in record
    checkin_record = models.UserCheckin(
        user_id=current_user.id,
        checkin_date=today,
        streak_day=cs.current_streak,
        credits_daily=INCENTIVE_DAILY_CHECKIN,
    )
    db.add(checkin_record)

    # ─── 5-day cumulative spin reward ───
    # Every 5th cumulative check-in day grants free spins based on VIP level
    # Free/Non-sub: +1, Silver: +2, Gold: +3, Platinum: +5
    spin_bonus_granted = False
    if cs.current_streak > 0 and cs.current_streak % 5 == 0:
        _get_or_create_spin_balance = _get_spin_helpers()
        sb = _get_or_create_spin_balance(db, current_user.id)
        vip_level = current_user.is_vip or 0
        spin_reward = {0: 1, 1: 2, 2: 3, 3: 5}.get(vip_level, 1)
        sb.bonus_free_spins += spin_reward
        spin_bonus_granted = True

    db.commit()

    # Determine if any streak bonus is now available
    streak_bonus_available = None
    _sb_list = get_streak_bonuses(db)
    for sb in _sb_list:
        if cs.current_streak == sb["days"]:
            # Check if not already claimed this month
            already = db.query(models.StreakBonusClaim).filter(
                models.StreakBonusClaim.user_id == current_user.id,
                models.StreakBonusClaim.streak_key == sb["key"],
                models.StreakBonusClaim.month == current_month,
            ).first()
            if not already:
                streak_bonus_available = {
                    "key": sb["key"],
                    "bonus": sb["bonus"],
                    "message": f"Check-in {sb['days']} days this month! Click to claim +{sb['bonus']} credits",
                }
            break

    return schemas.CheckinResponse(
        status="success",
        checkin_date=today.isoformat(),
        streak_day=cs.current_streak,
        credits_daily=INCENTIVE_DAILY_CHECKIN,
        streak_bonus_available=streak_bonus_available,
        month_reset_date=_get_month_reset_date(today),
        spin_bonus_granted=spin_bonus_granted,
    )


@router.post("/streak/claim", response_model=schemas.StreakClaimResponse)
def claim_streak_bonus(
    req: schemas.StreakClaimRequest,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Manually claim a cumulative check-in bonus."""
    streak_map = {sb["key"]: sb for sb in get_streak_bonuses(db)}
    bonus_info = streak_map.get(req.streak_key)
    if not bonus_info:
        raise HTTPException(status_code=400, detail="Invalid streak key")

    today = datetime.utcnow().date()
    current_month = today.strftime("%Y-%m")

    # Count cumulative check-ins this month
    month_count = _count_month_checkins(db, current_user.id, today)

    # Verify cumulative days reached
    if month_count < bonus_info["days"]:
        raise HTTPException(
            status_code=400,
            detail=f"Check-in days not enough. Need {bonus_info['days']}, have {month_count}"
        )

    # Check if already claimed this month
    already = db.query(models.StreakBonusClaim).filter(
        models.StreakBonusClaim.user_id == current_user.id,
        models.StreakBonusClaim.streak_key == req.streak_key,
        models.StreakBonusClaim.month == current_month,
    ).first()
    if already:
        raise HTTPException(status_code=400, detail="Already claimed this month")

    # Expire overdue free credits before granting new ones
    crud.expire_free_credits(db, current_user.id)

    # Grant credits
    crud.add_credit_transaction(
        db, current_user.id, bonus_info["bonus"], "STREAK",
        description=f"Check-in bonus: {bonus_info['days']} days this month! +{bonus_info['bonus']}"
    )

    # Record claim
    claim = models.StreakBonusClaim(
        user_id=current_user.id,
        streak_key=req.streak_key,
        month=current_month,
        reward=bonus_info["bonus"],
    )
    db.add(claim)
    db.commit()

    return schemas.StreakClaimResponse(
        status="success",
        streak_key=req.streak_key,
        credits_granted=bonus_info["bonus"],
        message=f"Claimed! +{bonus_info['bonus']} credits",
    )


@router.get("/checkin/status", response_model=schemas.CheckinStatusResponse)
def get_checkin_status(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Return current check-in status, cumulative count, and monthly calendar."""
    today = datetime.utcnow().date()
    current_month = today.strftime("%Y-%m")

    cs = _get_or_create_checkin_status(db, current_user.id)

    # Use cumulative count from actual check-in records this month
    month_count = _count_month_checkins(db, current_user.id, today)

    checked_in_today = cs.last_checkin_date == today

    _sb_config = get_streak_bonuses(db)
    streak_bonuses = _get_claimable_streak_bonuses(db, current_user.id, month_count, current_month, _sb_config)
    next_bonus = _get_next_streak_bonus(month_count, _sb_config)
    cal = _build_calendar(db, current_user.id, today)

    return schemas.CheckinStatusResponse(
        checked_in_today=checked_in_today,
        current_streak=month_count,
        total_checkins=cs.total_checkins,
        last_checkin_date=cs.last_checkin_date.isoformat() if cs.last_checkin_date else None,
        month_reset_date=_get_month_reset_date(today),
        streak_bonuses=[schemas.StreakBonusItem(**sb) for sb in streak_bonuses],
        next_streak_bonus=schemas.NextStreakBonus(**next_bonus) if next_bonus else None,
        calendar=[schemas.CalendarDay(**d) for d in cal],
    )


@router.get("/milestones", response_model=schemas.MilestonesResponse)
def get_milestones(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Return spending milestone status."""
    uc = crud.get_or_create_user_credit(db, current_user.id)
    total_spent = uc.credits_total_spent

    sorted_config = sorted(get_spending_milestones(db), key=lambda x: x["threshold"])

    # Count how many milestones this user has claimed (regardless of key).
    raw_claimed_count = db.query(models.UserMilestone).filter(
        models.UserMilestone.user_id == current_user.id
    ).count()

    # Cap by how many milestones user has actually earned (threshold <= total_spent).
    # This prevents newly added high-threshold milestones from being auto-claimed.
    earned_count = sum(1 for ms in sorted_config if total_spent >= ms["threshold"])
    effective_claimed = min(raw_claimed_count, earned_count)

    # Get claimed records ordered by claimed_at for claimed_at display
    claimed_records = (
        db.query(models.UserMilestone)
        .filter(models.UserMilestone.user_id == current_user.id)
        .order_by(models.UserMilestone.claimed_at.asc())
        .all()
    )

    milestones = []
    claimable_count = 0
    next_ms = None

    for idx, ms in enumerate(sorted_config):
        unlocked = total_spent >= ms["threshold"]
        claimed_flag = idx < effective_claimed
        claimed_at_str = None
        if claimed_flag and idx < len(claimed_records):
            claimed_at_str = claimed_records[idx].claimed_at.isoformat()

        if unlocked and not claimed_flag:
            claimable_count += 1

        milestones.append(schemas.MilestoneItem(
            key=ms["key"],
            threshold=ms["threshold"],
            reward=ms["reward"],
            unlocked=unlocked,
            claimed=claimed_flag,
            claimed_at=claimed_at_str,
        ))

        # Find next milestone
        if not unlocked and next_ms is None:
            remaining = ms["threshold"] - total_spent
            progress = round((total_spent / ms["threshold"]) * 100, 1) if ms["threshold"] > 0 else 0
            next_ms = schemas.NextMilestone(
                key=ms["key"],
                threshold=ms["threshold"],
                reward=ms["reward"],
                remaining=remaining,
                progress_pct=progress,
            )

    return schemas.MilestonesResponse(
        total_spent=total_spent,
        milestones=milestones,
        next_milestone=next_ms,
        claimable_count=claimable_count,
    )


@router.post("/milestones/claim", response_model=schemas.MilestoneClaimResponse)
def claim_milestone(
    req: schemas.MilestoneClaimRequest,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Manually claim a spending milestone reward."""
    sorted_config = sorted(get_spending_milestones(db), key=lambda x: x["threshold"])
    ms_map = {ms["key"]: ms for ms in sorted_config}
    ms = ms_map.get(req.milestone_key)
    if not ms:
        raise HTTPException(status_code=400, detail="Invalid milestone key")

    uc = crud.get_or_create_user_credit(db, current_user.id)

    if uc.credits_total_spent < ms["threshold"]:
        raise HTTPException(
            status_code=400,
            detail=f"Spending not enough. Need {ms['threshold']}, have {uc.credits_total_spent}"
        )

    # Position-based duplicate check with earned-count cap
    target_idx = next((i for i, m in enumerate(sorted_config) if m["key"] == req.milestone_key), None)
    raw_claimed_count = db.query(models.UserMilestone).filter(
        models.UserMilestone.user_id == current_user.id
    ).count()
    earned_count = sum(1 for m in sorted_config if uc.credits_total_spent >= m["threshold"])
    effective_claimed = min(raw_claimed_count, earned_count)

    if target_idx is not None and target_idx < effective_claimed:
        raise HTTPException(status_code=400, detail="Already claimed this milestone")

    # Expire overdue free credits before granting new ones
    crud.expire_free_credits(db, current_user.id)

    # Grant credits
    crud.add_credit_transaction(
        db, current_user.id, ms["reward"], "MILESTONE",
        description=f"Milestone: spent {ms['threshold']} credits! +{ms['reward']} bonus"
    )

    # Record claim
    milestone_record = models.UserMilestone(
        user_id=current_user.id,
        milestone_key=req.milestone_key,
        threshold=ms["threshold"],
        reward=ms["reward"],
    )
    db.add(milestone_record)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(status_code=400, detail="Already claimed this milestone")

    return schemas.MilestoneClaimResponse(
        status="success",
        milestone_key=req.milestone_key,
        credits_granted=ms["reward"],
        message=f"Milestone reached! +{ms['reward']} credits",
    )


@router.get("/popup", response_model=schemas.IncentivePopupResponse)
def get_popup_data(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """
    Aggregated endpoint for the floating reward button popup.
    Combines check-in status + milestone status in a single request.
    """
    today = datetime.utcnow().date()
    current_month = today.strftime("%Y-%m")

    # ── Check-in status ──
    cs = _get_or_create_checkin_status(db, current_user.id)

    # Use cumulative count from actual check-in records this month
    month_count = _count_month_checkins(db, current_user.id, today)

    checked_in_today = cs.last_checkin_date == today
    _sb_config = get_streak_bonuses(db)
    streak_bonuses = _get_claimable_streak_bonuses(db, current_user.id, month_count, current_month, _sb_config)
    next_bonus = _get_next_streak_bonus(month_count, _sb_config)
    cal = _build_calendar(db, current_user.id, today)

    checkin_data = schemas.CheckinStatusResponse(
        checked_in_today=checked_in_today,
        current_streak=month_count,
        total_checkins=cs.total_checkins,
        last_checkin_date=cs.last_checkin_date.isoformat() if cs.last_checkin_date else None,
        month_reset_date=_get_month_reset_date(today),
        streak_bonuses=[schemas.StreakBonusItem(**sb) for sb in streak_bonuses],
        next_streak_bonus=schemas.NextStreakBonus(**next_bonus) if next_bonus else None,
        calendar=[schemas.CalendarDay(**d) for d in cal],
    )

    # ── Milestones ──
    uc = crud.get_or_create_user_credit(db, current_user.id)
    total_spent = uc.credits_total_spent

    sorted_config = sorted(get_spending_milestones(db), key=lambda x: x["threshold"])

    raw_claimed_count = db.query(models.UserMilestone).filter(
        models.UserMilestone.user_id == current_user.id
    ).count()
    earned_count = sum(1 for ms in sorted_config if total_spent >= ms["threshold"])
    effective_claimed = min(raw_claimed_count, earned_count)

    claimed_records = (
        db.query(models.UserMilestone)
        .filter(models.UserMilestone.user_id == current_user.id)
        .order_by(models.UserMilestone.claimed_at.asc())
        .all()
    )

    milestones = []
    claimable_ms_count = 0
    next_ms = None

    for idx, ms in enumerate(sorted_config):
        unlocked = total_spent >= ms["threshold"]
        claimed_flag = idx < effective_claimed
        claimed_at_str = None
        if claimed_flag and idx < len(claimed_records):
            claimed_at_str = claimed_records[idx].claimed_at.isoformat()

        if unlocked and not claimed_flag:
            claimable_ms_count += 1

        milestones.append(schemas.MilestoneItem(
            key=ms["key"],
            threshold=ms["threshold"],
            reward=ms["reward"],
            unlocked=unlocked,
            claimed=claimed_flag,
            claimed_at=claimed_at_str,
        ))

        if not unlocked and next_ms is None:
            remaining = ms["threshold"] - total_spent
            progress = round((total_spent / ms["threshold"]) * 100, 1) if ms["threshold"] > 0 else 0
            next_ms = schemas.NextMilestone(
                key=ms["key"],
                threshold=ms["threshold"],
                reward=ms["reward"],
                remaining=remaining,
                progress_pct=progress,
            )

    milestones_data = schemas.MilestonesResponse(
        total_spent=total_spent,
        milestones=milestones,
        next_milestone=next_ms,
        claimable_count=claimable_ms_count,
    )

    # ── Daily Tasks ──
    daily_tasks_data = _daily_task.get_daily_task_status(db, current_user.id)
    daily_tasks_claimable = daily_tasks_data.total_claimable

    # ── Achievements ──
    achievement_data = _achievement.get_achievement_status(db, current_user.id)
    achievement_claimable = achievement_data.total_claimable

    # ── Aggregate claimable count ──
    claimable_streak = sum(1 for sb in streak_bonuses if sb["unlocked"] and not sb["claimed"])
    total_claimable = claimable_streak + claimable_ms_count + daily_tasks_claimable + achievement_claimable
    if not checked_in_today:
        total_claimable += 1  # Count unchecked-in day as pending action

    return schemas.IncentivePopupResponse(
        checkin=checkin_data,
        milestones=milestones_data,
        daily_tasks=daily_tasks_data,
        achievements=achievement_data,
        total_claimable=total_claimable,
        has_unclaimed=total_claimable > 0,
    )
