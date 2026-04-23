"""
Explore Vote Leaderboard API routes.
Manages contest rounds where community votes on explore tasks, with countdown timer and rewards.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import func, desc
from datetime import datetime, timedelta
from typing import Optional
import json

from . import models, crud, auth, database

router = APIRouter(
    prefix="/explore-vote-leaderboard",
    tags=["explore-vote-leaderboard"],
)

DEFAULT_REWARDS = [500, 400, 300, 200, 150, 120, 100, 80, 60, 50]
LEADERBOARD_TOP_N = 10


def _get_active_round(db: Session) -> Optional[models.ExploreVoteRound]:
    """Get the currently active round, or None."""
    return db.query(models.ExploreVoteRound).filter(
        models.ExploreVoteRound.is_active == True
    ).first()


def _get_round_end_time(rnd: models.ExploreVoteRound) -> datetime:
    """Calculate the end time for a round."""
    return rnd.started_at + timedelta(hours=rnd.duration_hours)


def _is_round_expired(rnd: models.ExploreVoteRound) -> bool:
    """Check if a round's countdown has expired."""
    return datetime.utcnow() >= _get_round_end_time(rnd)


def _get_rewards(rnd: models.ExploreVoteRound) -> list:
    """Parse rewards from the round config, or use defaults."""
    if rnd.rewards_json:
        try:
            return json.loads(rnd.rewards_json)
        except (json.JSONDecodeError, TypeError):
            pass
    return DEFAULT_REWARDS


def _query_ranking(db: Session, rnd: models.ExploreVoteRound, limit: int = LEADERBOARD_TOP_N):
    """Query live vote ranking for votes cast during the round's active period."""
    round_start = rnd.started_at
    round_end = rnd.ended_at or _get_round_end_time(rnd)

    results = (
        db.query(
            models.Task,
            func.count(models.TaskVote.id).label("vote_count"),
        )
        .join(models.TaskVote, models.TaskVote.task_id == models.Task.id)
        .filter(
            models.Task.is_public == True,
            models.Task.status == "COMPLETED",
            models.TaskVote.created_at >= round_start,
            models.TaskVote.created_at < round_end,
        )
        .group_by(models.Task.id)
        .order_by(desc("vote_count"))
        .limit(limit)
        .all()
    )
    return results


def _mask_username(email: str = None, mobile: str = None) -> str:
    """Mask username for public display."""
    name = None
    if mobile and not mobile.startswith('G_'):
        name = mobile
    elif email:
        name = email.split('@')[0]
    if not name:
        return "***"
    if len(name) <= 2:
        return name[0] + "***"
    if len(name) <= 4:
        return name[:1] + "***" + name[-1]
    return name[:2] + "***" + name[-1]


# ─── Public Endpoints ───

@router.get("")
def get_explore_vote_leaderboard(
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.get_current_user_optional),
):
    """Get current explore vote leaderboard with countdown.
    Returns ranking, countdown info, and whether the user has voted."""
    rnd = _get_active_round(db)
    if not rnd:
        return {
            "active": False,
            "round_key": None,
            "leaderboard": [],
            "ends_at": None,
            "is_expired": True,
        }

    end_time = _get_round_end_time(rnd)
    expired = datetime.utcnow() >= end_time

    results = _query_ranking(db, rnd)
    rewards = _get_rewards(rnd)

    leaderboard = []
    for idx, (task, vote_count) in enumerate(results):
        # Get task owner info for display
        owner = db.query(models.User).filter(models.User.id == task.user_id).first()
        display_name = _mask_username(
            email=owner.email if owner else None,
            mobile=owner.mobile if owner else None,
        )
        reward = rewards[idx] if idx < len(rewards) else 0

        # Check if current user has voted for this task (in this round's time window)
        has_voted = False
        if current_user:
            has_voted = db.query(models.TaskVote).filter(
                models.TaskVote.user_id == current_user.id,
                models.TaskVote.task_id == task.id,
                models.TaskVote.created_at >= rnd.started_at,
                models.TaskVote.created_at < end_time,
            ).first() is not None

        leaderboard.append({
            "rank": idx + 1,
            "vote_count": vote_count,
            "reward_credits": reward,
            "display_name": display_name,
            "has_voted": has_voted,
            "task": {
                "id": task.id,
                "user_id": task.user_id,
                "type": task.type,
                "status": task.status,
                "is_public": task.is_public,
                "input_image_url": task.input_image_url,
                "output_url": task.output_url,
                "reference_image_url": task.reference_image_url,
                "first_frame_url": task.first_frame_url,
                "prompt": task.prompt,
                "created_at": task.created_at.isoformat() if task.created_at else None,
            },
        })

    return {
        "active": True,
        "round_key": rnd.round_key,
        "ends_at": end_time.isoformat() + "Z",
        "started_at": rnd.started_at.isoformat() + "Z",
        "is_expired": expired,
        "leaderboard": leaderboard,
    }


# ─── Admin Endpoints ───

@router.get("/admin/rounds")
def admin_list_rounds(
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(auth.get_current_user),
):
    """Admin: List all explore vote rounds."""
    if current_admin.role != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    rounds = db.query(models.ExploreVoteRound).order_by(
        desc(models.ExploreVoteRound.id)
    ).limit(20).all()

    result = []
    for rnd in rounds:
        end_time = _get_round_end_time(rnd)
        expired = datetime.utcnow() >= end_time
        result.append({
            "id": rnd.id,
            "round_key": rnd.round_key,
            "started_at": rnd.started_at.isoformat() + "Z",
            "duration_hours": rnd.duration_hours,
            "ends_at": end_time.isoformat() + "Z",
            "is_active": rnd.is_active,
            "is_expired": expired,
            "ended_at": rnd.ended_at.isoformat() + "Z" if rnd.ended_at else None,
            "rewards_json": rnd.rewards_json,
        })
    return result


@router.post("/admin/start-round")
def admin_start_round(
    body: dict,
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(auth.get_current_user),
):
    """Admin: Start a new explore vote contest round.
    Body: { duration_hours?: int (default 168=7days), rewards?: int[] }
    """
    if current_admin.role != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    # Deactivate any currently active round
    active = _get_active_round(db)
    if active:
        active.is_active = False
        if not active.ended_at:
            active.ended_at = datetime.utcnow()
        db.flush()

    duration = body.get("duration_hours", 168)  # default 7 days
    rewards = body.get("rewards")

    # Auto-generate round_key
    count = db.query(models.ExploreVoteRound).count()
    round_key = f"round_{count + 1}"

    new_round = models.ExploreVoteRound(
        round_key=round_key,
        started_at=datetime.utcnow(),
        duration_hours=duration,
        is_active=True,
        rewards_json=json.dumps(rewards) if rewards else json.dumps(DEFAULT_REWARDS),
    )
    db.add(new_round)
    db.commit()
    db.refresh(new_round)

    end_time = _get_round_end_time(new_round)
    return {
        "status": "started",
        "round_key": new_round.round_key,
        "round_id": new_round.id,
        "started_at": new_round.started_at.isoformat() + "Z",
        "ends_at": end_time.isoformat() + "Z",
        "duration_hours": new_round.duration_hours,
    }


@router.post("/admin/end-round")
def admin_end_round(
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(auth.get_current_user),
):
    """Admin: End the current active round immediately."""
    if current_admin.role != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    rnd = _get_active_round(db)
    if not rnd:
        raise HTTPException(status_code=404, detail="No active round")

    rnd.is_active = False
    rnd.ended_at = datetime.utcnow()
    db.commit()

    return {"status": "ended", "round_key": rnd.round_key}


@router.get("/admin/ranking")
def admin_get_ranking(
    round_id: Optional[int] = None,
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(auth.get_current_user),
):
    """Admin: Get full ranking for a round (with unmasked user info). Defaults to active round."""
    if current_admin.role != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    if round_id:
        rnd = db.query(models.ExploreVoteRound).filter(models.ExploreVoteRound.id == round_id).first()
    else:
        rnd = _get_active_round(db)

    if not rnd:
        raise HTTPException(status_code=404, detail="Round not found")

    results = _query_ranking(db, rnd, limit=LEADERBOARD_TOP_N)
    rewards = _get_rewards(rnd)

    # Check snapshot status
    snapshots = {
        s.task_id: s for s in
        db.query(models.ExploreVoteSnapshot).filter(
            models.ExploreVoteSnapshot.round_id == rnd.id
        ).all()
    }

    ranking = []
    for idx, (task, vote_count) in enumerate(results):
        owner = db.query(models.User).filter(models.User.id == task.user_id).first()
        reward = rewards[idx] if idx < len(rewards) else 0
        snap = snapshots.get(task.id)
        ranking.append({
            "rank": idx + 1,
            "vote_count": vote_count,
            "reward_credits": reward,
            "reward_granted": snap.reward_granted if snap else False,
            "task_id": task.id,
            "user_id": task.user_id,
            "email": owner.email if owner else None,
            "mobile": owner.mobile if owner else None,
            "type": task.type,
            "prompt": task.prompt,
            "output_url": task.output_url,
            "input_image_url": task.input_image_url,
        })

    end_time = _get_round_end_time(rnd)
    return {
        "round_id": rnd.id,
        "round_key": rnd.round_key,
        "started_at": rnd.started_at.isoformat() + "Z",
        "ends_at": end_time.isoformat() + "Z",
        "is_active": rnd.is_active,
        "is_expired": datetime.utcnow() >= end_time,
        "ranking": ranking,
    }


@router.post("/admin/grant-rewards")
def admin_grant_rewards(
    body: dict,
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(auth.get_current_user),
):
    """Admin: Grant reward credits to top-ranked task owners for a round.
    Body: { round_id?: int }  — defaults to the latest active/finished round.
    """
    if current_admin.role != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    round_id = body.get("round_id")
    if round_id:
        rnd = db.query(models.ExploreVoteRound).filter(models.ExploreVoteRound.id == round_id).first()
    else:
        # Use the most recent round (active or last ended)
        rnd = db.query(models.ExploreVoteRound).order_by(desc(models.ExploreVoteRound.id)).first()

    if not rnd:
        raise HTTPException(status_code=404, detail="No round found")

    results = _query_ranking(db, rnd, limit=LEADERBOARD_TOP_N)
    rewards = _get_rewards(rnd)

    granted_count = 0
    total_credits = 0

    for idx, (task, vote_count) in enumerate(results):
        reward = rewards[idx] if idx < len(rewards) else 0
        if reward <= 0:
            continue

        # Check if already snapshotted and granted
        existing = db.query(models.ExploreVoteSnapshot).filter(
            models.ExploreVoteSnapshot.round_id == rnd.id,
            models.ExploreVoteSnapshot.task_id == task.id,
        ).first()

        if existing and existing.reward_granted:
            continue  # already granted

        # Create or update snapshot
        if not existing:
            snap = models.ExploreVoteSnapshot(
                round_id=rnd.id,
                rank=idx + 1,
                task_id=task.id,
                user_id=task.user_id,
                vote_count=vote_count,
                reward_credits=reward,
                reward_granted=True,
                granted_at=datetime.utcnow(),
            )
            db.add(snap)
        else:
            existing.reward_granted = True
            existing.granted_at = datetime.utcnow()
            existing.vote_count = vote_count
            existing.reward_credits = reward

        # Grant credits to the task owner
        crud.add_credit_transaction(
            db, task.user_id, reward, "VOTE_LEADERBOARD",
            description=f"🏆 Vote contest #{rnd.round_key} — Rank #{idx + 1} reward",
            related_order_id=f"evr_{rnd.round_key}_rank{idx + 1}",
        )

        # Notify the user
        crud.create_notification(
            db, task.user_id, "SYSTEM",
            title=f"🏆 Congratulations! Rank #{idx + 1} in Vote Contest",
            body=f"Your creation ranked #{idx + 1} in the {rnd.round_key} vote contest! You earned {reward} credits as a reward.",
        )

        granted_count += 1
        total_credits += reward

    db.commit()
    return {
        "round_key": rnd.round_key,
        "granted_count": granted_count,
        "total_credits_granted": total_credits,
    }
