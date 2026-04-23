"""
Daily Task system API routes.
Provides daily task progress tracking and reward claiming.
Tasks: share (community sharing), interact (community interaction), be_interacted (engagement received).
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from datetime import datetime, date

from . import models, schemas, crud, auth, database

router = APIRouter(prefix="/daily-tasks", tags=["daily-tasks"])

# ── Task type definitions ──
TASK_TYPES = {
    "share": {
        "title": "Share to Community",
        "description": "Share your creations to the community",
        "icon": "share",
        "config_reward": "daily_task_share_reward",
        "config_limit": "daily_task_share_limit",
        "config_threshold": "daily_task_share_threshold",
    },
    "interact": {
        "title": "Explore & Interact",
        "description": "Like, react or comment on others' works",
        "icon": "interact",
        "config_reward": "daily_task_interact_reward",
        "config_limit": "daily_task_interact_limit",
        "config_threshold": "daily_task_interact_threshold",
    },
    "be_interacted": {
        "title": "Get Engagement",
        "description": "Receive reactions & comments on your works",
        "icon": "engagement",
        "config_reward": "daily_task_be_interacted_reward",
        "config_limit": "daily_task_be_interacted_limit",
        "config_threshold": "daily_task_be_interacted_threshold",
    },
    "external_share": {
        "title": "Share Externally",
        "description": "Share your creation to social media",
        "icon": "external_share",
        "config_reward": "daily_task_external_share_reward",
        "config_limit": "daily_task_external_share_limit",
        "config_threshold": "daily_task_external_share_threshold",
    },
    "browse": {
        "title": "Browse Community",
        "description": "Browse and view creations in the community",
        "icon": "browse",
        "config_reward": "daily_task_browse_reward",
        "config_limit": "daily_task_browse_limit",
        "config_threshold": "daily_task_browse_threshold",
    },
    "watch_ad": {
        "title": "Extra Credits",
        "description": "Watch a short video to earn bonus credits",
        "icon": "watch_ad",
        "config_reward": None,  # progressive rewards handled separately
        "config_limit": "daily_task_watch_ad_limit",
        "config_threshold": "daily_task_watch_ad_threshold",
    },
    "click_ad": {
        "title": "Discover Apps",
        "description": "Tap the sponsored link to discover hot apps",
        "icon": "click_ad",
        "config_reward": "daily_task_click_ad_reward",
        "config_limit": "daily_task_click_ad_limit",
        "config_threshold": "daily_task_click_ad_threshold",
    },
}

# Progressive reward tiers for watch_ad task (claim 1→5)
WATCH_AD_REWARDS = [30, 45, 60, 80, 100]


def _get_task_config(db: Session, task_type: str) -> dict:
    """Load config for a task type from SiteConfig."""
    info = TASK_TYPES[task_type]
    if task_type == "watch_ad":
        return {
            "reward": WATCH_AD_REWARDS[0],  # base reward; actual reward is progressive
            "daily_limit": crud.get_site_config_int(db, info["config_limit"], 5),
            "threshold": crud.get_site_config_int(db, info["config_threshold"], 1),
        }
    if task_type == "click_ad":
        return {
            "reward": crud.get_site_config_int(db, info["config_reward"], 30),
            "daily_limit": crud.get_site_config_int(db, info["config_limit"], 5),
            "threshold": crud.get_site_config_int(db, info["config_threshold"], 1),
        }
    return {
        "reward": crud.get_site_config_int(db, info["config_reward"], 20),
        "daily_limit": crud.get_site_config_int(db, info["config_limit"], 1),
        "threshold": crud.get_site_config_int(db, info["config_threshold"], 1),
    }


def _get_or_create_progress(db: Session, user_id: int, task_type: str, today: date = None) -> models.DailyTaskProgress:
    """Get or create today's progress row for a user+task_type."""
    if today is None:
        today = datetime.utcnow().date()
    progress = db.query(models.DailyTaskProgress).filter(
        models.DailyTaskProgress.user_id == user_id,
        models.DailyTaskProgress.task_date == today,
        models.DailyTaskProgress.task_type == task_type,
    ).first()
    if not progress:
        try:
            progress = models.DailyTaskProgress(
                user_id=user_id,
                task_date=today,
                task_type=task_type,
                progress_count=0,
                claimed_count=0,
            )
            db.add(progress)
            db.flush()
        except IntegrityError:
            db.rollback()
            progress = db.query(models.DailyTaskProgress).filter(
                models.DailyTaskProgress.user_id == user_id,
                models.DailyTaskProgress.task_date == today,
                models.DailyTaskProgress.task_type == task_type,
            ).first()
    return progress


def increment_progress(db: Session, user_id: int, task_type: str):
    """Increment daily task progress by 1. Called from business logic endpoints."""
    enabled = crud.get_site_config_int(db, "daily_task_enabled", 1)
    if not enabled:
        return
    today = datetime.utcnow().date()
    progress = _get_or_create_progress(db, user_id, task_type, today)
    progress.progress_count += 1


def get_daily_task_status(db: Session, user_id: int) -> schemas.DailyTaskStatusResponse:
    """Build full daily task status for a user."""
    enabled = bool(crud.get_site_config_int(db, "daily_task_enabled", 1))
    today = datetime.utcnow().date()
    tasks = []
    total_claimable = 0

    # Check if external share feature is enabled
    external_share_on = bool(crud.get_site_config_int(db, "external_share_enabled", 0))

    # Ad-related tasks to hide
    hidden_ad_tasks = {"watch_ad", "click_ad", "browse"}

    for task_type, info in TASK_TYPES.items():
        if task_type in hidden_ad_tasks:
            continue
        # Skip external_share task if feature is disabled
        if task_type == "external_share" and not external_share_on:
            continue
        config = _get_task_config(db, task_type)
        progress = _get_or_create_progress(db, user_id, task_type, today)

        next_claim_at = config["threshold"] * (progress.claimed_count + 1)
        can_claim = (
            enabled
            and progress.claimed_count < config["daily_limit"]
            and progress.progress_count >= next_claim_at
        )
        # watch_ad, browse, click_ad don't count toward total_claimable (no red dot / bounce)
        if can_claim and task_type not in ("watch_ad", "browse", "click_ad"):
            total_claimable += 1

        # For watch_ad, show the progressive reward for the NEXT claim
        reward = config["reward"]
        if task_type == "watch_ad" and progress.claimed_count < len(WATCH_AD_REWARDS):
            reward = WATCH_AD_REWARDS[progress.claimed_count]

        tasks.append(schemas.DailyTaskItem(
            type=task_type,
            title=info["title"],
            description=info["description"],
            icon=info["icon"],
            reward=reward,
            threshold=config["threshold"],
            daily_limit=config["daily_limit"],
            progress=progress.progress_count,
            claimed=progress.claimed_count,
            can_claim=can_claim,
            next_claim_at=next_claim_at,
        ))

    # Don't commit here — caller handles commit
    return schemas.DailyTaskStatusResponse(
        enabled=enabled,
        date=today.isoformat(),
        tasks=tasks,
        total_claimable=total_claimable,
        ad_claim_wait_seconds=crud.get_site_config_int(db, "ad_claim_wait_seconds", 5),
    )


# ── API Endpoints ──

@router.get("/status", response_model=schemas.DailyTaskStatusResponse)
def get_status(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Get today's daily task progress and claimable status."""
    result = get_daily_task_status(db, current_user.id)
    db.commit()  # flush any newly created progress rows
    return result


@router.post("/claim", response_model=schemas.DailyTaskClaimResponse)
def claim_task(
    request: schemas.DailyTaskClaimRequest,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Claim reward for a completed daily task."""
    task_type = request.task_type
    if task_type not in TASK_TYPES:
        raise HTTPException(status_code=400, detail="Invalid task type")

    enabled = crud.get_site_config_int(db, "daily_task_enabled", 1)
    if not enabled:
        raise HTTPException(status_code=400, detail="Daily tasks are currently disabled")

    config = _get_task_config(db, task_type)
    today = datetime.utcnow().date()
    progress = _get_or_create_progress(db, current_user.id, task_type, today)

    # Check daily limit
    if progress.claimed_count >= config["daily_limit"]:
        raise HTTPException(status_code=400, detail="Daily limit reached for this task")

    # Check progress threshold
    required_progress = config["threshold"] * (progress.claimed_count + 1)
    if progress.progress_count < required_progress:
        remaining = required_progress - progress.progress_count
        raise HTTPException(status_code=400, detail=f"Need {remaining} more to claim")

    # Expire overdue free credits before granting new ones
    crud.expire_free_credits(db, current_user.id)

    # Grant credits via core function (atomic, tracks free/paid, sets expiry)
    reward = config["reward"]
    tx = crud.add_credit_transaction(
        db, current_user.id, reward, "DAILY_TASK",
        description=f"Daily task: {TASK_TYPES[task_type]['title']} ({progress.claimed_count + 1}/{config['daily_limit']})",
    )
    uc = crud.get_or_create_user_credit(db, current_user.id)

    # Update claimed count
    progress.claimed_count += 1

    db.commit()

    return schemas.DailyTaskClaimResponse(
        status="success",
        reward=reward,
        task_type=task_type,
        claimed_count=progress.claimed_count,
        new_balance=uc.credits,
    )


@router.post("/browse-progress")
def record_browse_progress(
    request: schemas.BrowseProgressRequest,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Record browse progress (cards viewed). Accepts a count of cards viewed (max 20 per call)."""
    enabled = crud.get_site_config_int(db, "daily_task_enabled", 1)
    if not enabled:
        raise HTTPException(status_code=400, detail="Daily tasks are currently disabled")

    count = min(request.count, 20)  # Cap at 20 per request to prevent abuse
    if count <= 0:
        raise HTTPException(status_code=400, detail="Invalid count")

    today = datetime.utcnow().date()
    progress = _get_or_create_progress(db, current_user.id, "browse", today)

    # Cap total daily progress to prevent runaway increments
    config = _get_task_config(db, "browse")
    max_progress = config["threshold"] * config["daily_limit"]
    if progress.progress_count >= max_progress:
        db.commit()
        return {"status": "ok", "progress": progress.progress_count}

    progress.progress_count = min(progress.progress_count + count, max_progress)
    db.commit()
    return {"status": "ok", "progress": progress.progress_count}


@router.post("/claim-watch-ad", response_model=schemas.DailyTaskClaimResponse)
def claim_watch_ad(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Claim reward for watching a video ad (Extra Credits task).
    Auto-increments progress and grants progressive reward."""
    enabled = crud.get_site_config_int(db, "daily_task_enabled", 1)
    if not enabled:
        raise HTTPException(status_code=400, detail="Daily tasks are currently disabled")

    config = _get_task_config(db, "watch_ad")
    today = datetime.utcnow().date()
    progress = _get_or_create_progress(db, current_user.id, "watch_ad", today)

    # Check daily limit
    if progress.claimed_count >= config["daily_limit"]:
        raise HTTPException(status_code=400, detail="Daily limit reached")

    # Auto-increment progress (watching the ad IS the progress)
    progress.progress_count += 1

    # Determine progressive reward
    claim_index = progress.claimed_count  # 0-based
    if claim_index < len(WATCH_AD_REWARDS):
        reward = WATCH_AD_REWARDS[claim_index]
    else:
        reward = WATCH_AD_REWARDS[-1]  # fallback to max

    # Expire overdue free credits before granting new ones
    crud.expire_free_credits(db, current_user.id)

    # Grant credits
    crud.add_credit_transaction(
        db, current_user.id, reward, "DAILY_TASK",
        description=f"Extra Credits: Watch Ad ({progress.claimed_count + 1}/{config['daily_limit']})",
    )
    uc = crud.get_or_create_user_credit(db, current_user.id)

    # Update claimed count
    progress.claimed_count += 1
    progress.updated_at = datetime.utcnow()

    db.commit()

    return schemas.DailyTaskClaimResponse(
        status="success",
        reward=reward,
        task_type="watch_ad",
        claimed_count=progress.claimed_count,
        new_balance=uc.credits,
    )


@router.post("/claim-click-ad", response_model=schemas.DailyTaskClaimResponse)
def claim_click_ad(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Claim reward for clicking the sponsored smartlink (Discover Apps task).
    Auto-increments progress and grants reward."""
    enabled = crud.get_site_config_int(db, "daily_task_enabled", 1)
    if not enabled:
        raise HTTPException(status_code=400, detail="Daily tasks are currently disabled")

    config = _get_task_config(db, "click_ad")
    today = datetime.utcnow().date()
    progress = _get_or_create_progress(db, current_user.id, "click_ad", today)

    # Check daily limit
    if progress.claimed_count >= config["daily_limit"]:
        raise HTTPException(status_code=400, detail="Daily limit reached")

    # Auto-increment progress (clicking the link IS the progress)
    progress.progress_count += 1

    reward = config["reward"]

    # Expire overdue free credits before granting new ones
    crud.expire_free_credits(db, current_user.id)

    # Grant credits
    crud.add_credit_transaction(
        db, current_user.id, reward, "DAILY_TASK",
        description=f"Daily task: Discover Apps ({progress.claimed_count + 1}/{config['daily_limit']})",
    )
    uc = crud.get_or_create_user_credit(db, current_user.id)

    # Update claimed count
    progress.claimed_count += 1
    progress.updated_at = datetime.utcnow()

    db.commit()

    return schemas.DailyTaskClaimResponse(
        status="success",
        reward=reward,
        task_type="click_ad",
        claimed_count=progress.claimed_count,
        new_balance=uc.credits,
    )
