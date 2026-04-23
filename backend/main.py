from fastapi import FastAPI, Request, Depends, HTTPException, status, BackgroundTasks
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from datetime import datetime, timedelta
from typing import Optional, List
from pydantic import BaseModel
from dotenv import load_dotenv
import os
import uuid
import secrets
import string
import time
import urllib.request
import json

# Load environment variables from .env file
load_dotenv()

from . import models, schemas, crud, auth, database, admin, chat, credits, incentive, spin, download, daily_task, achievement, promotion, referral_leaderboard, announcement, explore_vote_leaderboard, commission, geo, online_gift
from . import aws_utils, paypal_utils, stripe_utils
from . import age_guard
from .find_open_frame import find_open_frame
from .anti_crawler import AntiCrawlerMiddleware, get_anti_crawler_stats, manually_ban_ip, manually_unban_ip

# ── Stripe subscription price & coupon mappings ──
FRONTEND_URL = os.getenv("FRONTEND_URL", "https://simple2world.com")

def _get_origin(request):
    """Resolve the public origin from reverse-proxy headers.
    Supports multiple domains — returns whichever domain the user accessed."""
    host = (
        request.headers.get("x-forwarded-host", "").split(",")[0].strip().split(":")[0]
        or request.headers.get("host", "").split(":")[0]
    )
    if not host or host.startswith("127.") or host.startswith("10.") or host == "localhost":
        return FRONTEND_URL
    return f"https://{host}"

STRIPE_PRICE_MAP = {
    1: os.getenv("STRIPE_PRICE_SILVER"),       # price_xxx (月付 $14.99)
    2: os.getenv("STRIPE_PRICE_GOLD"),         # price_xxx (月付 $29.99)
    3: os.getenv("STRIPE_PRICE_PLATINUM"),     # price_xxx (月付 $59.99)
}

STRIPE_INTRO_COUPON_MAP = {
    1: os.getenv("STRIPE_COUPON_INTRO_SILVER"),
    2: os.getenv("STRIPE_COUPON_INTRO_GOLD"),
    3: os.getenv("STRIPE_COUPON_INTRO_PLATINUM"),
}

STRIPE_PRICE_TO_VIP = {v: k for k, v in STRIPE_PRICE_MAP.items() if v}

def _stripe_price_to_vip_level(price_id: str):
    return STRIPE_PRICE_TO_VIP.get(price_id)

# Create database tables
models.Base.metadata.create_all(bind=database.engine)


def _mask_email(email: str) -> str:
    """Mask email: ab***@gmail.com"""
    if not email or '@' not in email:
        return email or ''
    local, domain = email.split('@', 1)
    if len(local) <= 1:
        masked = local[0] + '***'
    elif len(local) <= 3:
        masked = local[0] + '***'
    else:
        masked = local[:2] + '***'
    return f"{masked}@{domain}"

def _mask_mobile(mobile: str) -> str:
    """Mask mobile: +123****890"""
    if not mobile:
        return ''
    digits = mobile.lstrip('+')
    if len(digits) <= 4:
        return mobile
    prefix = mobile[:len(mobile) - len(digits)]  # '+' or ''
    return prefix + digits[:3] + '****' + digits[-3:]

def _mask_username(email: str = None, mobile: str = None) -> str:
    """Return masked display name from email or mobile."""
    if mobile and not mobile.startswith('G_'):
        return _mask_mobile(mobile)
    if email:
        return _mask_email(email)
    return 'User'

def _masked_comment_user(user) -> dict:
    """Return a user dict with masked identity for comment display."""
    if not user:
        return None
    return {
        "id": user.id,
        "display_name": _mask_username(user.email, user.mobile),
        "avatar_url": user.avatar_url,
    }


def get_client_ip(request: Request) -> str:
    x_forwarded_for = request.headers.get("X-Forwarded-For")
    if x_forwarded_for:
        return x_forwarded_for.split(",")[0].strip()
    return request.client.host or "unknown"

app = FastAPI()

# Include Routers
app.include_router(admin.router)
app.include_router(chat.router)
app.include_router(credits.router)
app.include_router(incentive.router)
app.include_router(spin.router)
app.include_router(download.router)
app.include_router(daily_task.router)
app.include_router(achievement.router)
app.include_router(promotion.router)
app.include_router(referral_leaderboard.router)
app.include_router(announcement.router)
app.include_router(explore_vote_leaderboard.router)
app.include_router(commission.router)
app.include_router(geo.router)
app.include_router(online_gift.router)

# CORS Configuration
origins = [
    "http://localhost:3000",
    "http://localhost:3001",
    "http://127.0.0.1:3001",
    "http://127.0.0.1:3000",
    "http://18.183.15.107:3000", # Added public IP
    "https://wegpt.com",
    "https://www.wegpt.com",
    "https://simple2world.com",
    "https://www.simple2world.com",
    "https://prodraft.top",
    "https://www.prodraft.top",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Anti-Crawler Middleware (applied after CORS so preflight requests are not blocked)
app.add_middleware(AntiCrawlerMiddleware)

# ─── Scheduled task: expire free credits at UTC midnight ─────────
import logging
from apscheduler.schedulers.background import BackgroundScheduler

logger = logging.getLogger(__name__)

def _scheduled_expire_credits():
    """Run at UTC 00:00 daily — batch-expire overdue free credits for all users."""
    db = database.SessionLocal()
    try:
        count = crud.expire_all_free_credits(db)
        logger.info(f"[scheduler] Expired free credits for {count} users at UTC midnight")
    except Exception as e:
        logger.error(f"[scheduler] expire_credits error: {e}", exc_info=True)
    finally:
        db.close()

def _scheduled_retry_expire_credits():
    """Run at UTC 00:30 — retry batch expiry in case midnight run missed users."""
    db = database.SessionLocal()
    try:
        count = crud.check_and_run_missed_expiry(db)
        if count > 0:
            logger.info(f"[scheduler] Retry caught {count} users that midnight run missed")
    except Exception as e:
        logger.error(f"[scheduler] retry expire_credits error: {e}", exc_info=True)
    finally:
        db.close()

def _scheduled_update_promotions():
    """Run every minute — auto-activate / end promotion events."""
    db = database.SessionLocal()
    try:
        promotion.auto_update_event_statuses(db)
    except Exception as e:
        logger.error(f"[scheduler] update_promotions error: {e}", exc_info=True)
    finally:
        db.close()

def _scheduled_rescue_stuck_v2v():
    """Run every 5 min — find V2V tasks stuck in PENDING whose IMAGE sub-task already completed, and re-dispatch."""
    from datetime import timedelta
    db = database.SessionLocal()
    try:
        cutoff = datetime.utcnow() - timedelta(minutes=5)
        # Find V2V tasks that are PENDING and older than 3 minutes
        stuck_parents = db.query(models.Task).filter(
            models.Task.type == "VIDEO2VIDEO",
            models.Task.status == "PENDING",
            models.Task.created_at < cutoff,
        ).all()

        for parent in stuck_parents:
            # Check if IMAGE sub-task is completed
            img_sub = db.query(models.Task).filter(
                models.Task.parent_task_id == parent.id,
                models.Task.type == "IMAGE",
                models.Task.status == "COMPLETED",
            ).first()
            if not img_sub or not img_sub.output_s3_key:
                continue

            # Re-dispatch
            parent.reference_image_s3_key = img_sub.output_s3_key
            db.commit()

            # Probe actual video duration for short videos
            sqs_duration = parent.duration or 5
            try:
                import tempfile, subprocess as _sp
                tmp = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
                tmp_path = tmp.name
                tmp.close()
                aws_utils.download_s3_to_local(parent.input_s3_key, tmp_path)
                probe_result = _sp.run(
                    ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                     '-of', 'default=noprint_wrappers=1:nokey=1', tmp_path],
                    capture_output=True, text=True, timeout=15
                )
                if probe_result.returncode == 0 and probe_result.stdout.strip():
                    probed = float(probe_result.stdout.strip())
                    if 0 < probed < sqs_duration:
                        sqs_duration = probed
                import os as _os2
                _os2.unlink(tmp_path)
            except Exception:
                pass

            sqs_ok = aws_utils.send_task_to_sqs(
                parent.id, "VIDEO2VIDEO", parent.input_s3_key, parent.user_id,
                is_priority=parent.is_priority,
                duration=sqs_duration,
                reference_image_s3_key=img_sub.output_s3_key,
            )
            if sqs_ok:
                logger.info(f"[scheduler] Rescued stuck V2V task {parent.id} (sub-task {img_sub.id})")
            else:
                logger.warning(f"[scheduler] Failed to rescue V2V task {parent.id}")
    except Exception as e:
        logger.error(f"[scheduler] rescue_stuck_v2v error: {e}", exc_info=True)
    finally:
        db.close()

def _scheduled_auto_grant_referral_leaderboard():
    """Run every Monday at UTC 00:05 — auto snapshot + grant rewards for the previous week's referral leaderboard."""
    from datetime import date
    db = database.SessionLocal()
    try:
        # Previous week = last Monday
        today = datetime.utcnow()
        current_monday = (today - timedelta(days=today.weekday())).date()
        previous_monday = current_monday - timedelta(days=7)

        # Skip if already granted
        existing = db.query(models.ReferralLeaderboardWeekly).filter(
            models.ReferralLeaderboardWeekly.week_start == previous_monday,
            models.ReferralLeaderboardWeekly.reward_granted == True,
        ).first()
        if existing:
            logger.info(f"[scheduler] Referral leaderboard rewards already granted for week {previous_monday}")
            return

        # Check if feature is enabled
        enabled = crud.get_site_config_int(db, "referral_leaderboard_enabled", 1)
        if not enabled:
            return

        from .referral_leaderboard import _query_leaderboard_live, _get_reward_tiers, LEADERBOARD_TOP_N
        rewards = _get_reward_tiers(db)
        rows = _query_leaderboard_live(db, previous_monday)

        if not rows:
            logger.info(f"[scheduler] No referrals for week {previous_monday}, skipping")
            return

        granted_count = 0
        total_credits = 0
        for idx, row in enumerate(rows[:LEADERBOARD_TOP_N]):
            rank = idx + 1
            reward = rewards[idx] if idx < len(rewards) else 0

            record = models.ReferralLeaderboardWeekly(
                week_start=previous_monday,
                user_id=row.id,
                referral_count=row.referral_count,
                rank=rank,
                reward_credits=reward,
                reward_granted=reward > 0,
                granted_at=datetime.utcnow() if reward > 0 else None,
            )
            db.add(record)

            if reward > 0:
                crud.add_credit_transaction(
                    db, row.id, reward, "REFERRAL_LEADERBOARD",
                    description=f"Referral leaderboard reward - Week of {previous_monday} - Rank #{rank}",
                )
                crud.create_notification(
                    db, row.id, "SYSTEM",
                    title=f"🏆 Referral Rank #{rank}! +{reward} credits",
                    body=f"Congratulations! You ranked #{rank} on the weekly referral leaderboard and earned {reward} credits! Check Invite Ranking in the Community page.",
                )
                granted_count += 1
                total_credits += reward

        db.commit()
        logger.info(f"[scheduler] Auto-granted referral leaderboard for week {previous_monday}: {granted_count} users, {total_credits} credits")
    except Exception as e:
        db.rollback()
        logger.error(f"[scheduler] auto_grant_referral_leaderboard error: {e}", exc_info=True)
    finally:
        db.close()

def _scheduled_auto_grant_explore_vote():
    """Run every 10 min — check if active explore vote round has expired, auto end + grant rewards + start new round."""
    db = database.SessionLocal()
    try:
        from .explore_vote_leaderboard import _get_active_round, _get_round_end_time, _query_ranking, _get_rewards, LEADERBOARD_TOP_N, DEFAULT_REWARDS
        from sqlalchemy import desc
        import json as _json

        rnd = _get_active_round(db)
        if not rnd:
            return

        end_time = _get_round_end_time(rnd)
        if datetime.utcnow() < end_time:
            return  # Round still active

        # Round expired — end it
        rnd.is_active = False
        rnd.ended_at = end_time
        db.flush()

        # Grant rewards
        results = _query_ranking(db, rnd, limit=LEADERBOARD_TOP_N)
        rewards = _get_rewards(rnd)

        granted_count = 0
        total_credits = 0
        for idx, (task, vote_count) in enumerate(results):
            reward = rewards[idx] if idx < len(rewards) else 0
            if reward <= 0:
                continue

            existing = db.query(models.ExploreVoteSnapshot).filter(
                models.ExploreVoteSnapshot.round_id == rnd.id,
                models.ExploreVoteSnapshot.task_id == task.id,
            ).first()
            if existing and existing.reward_granted:
                continue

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

            crud.add_credit_transaction(
                db, task.user_id, reward, "VOTE_LEADERBOARD",
                description=f"🏆 Vote contest #{rnd.round_key} — Rank #{idx + 1} reward",
                related_order_id=f"evr_{rnd.round_key}_rank{idx + 1}",
            )
            crud.create_notification(
                db, task.user_id, "SYSTEM",
                title=f"🏆 Congratulations! Rank #{idx + 1} in Vote Contest",
                body=f"Your creation ranked #{idx + 1} in the {rnd.round_key} vote contest! You earned {reward} credits as a reward.",
            )
            granted_count += 1
            total_credits += reward

        # Auto-start next round with same config
        count = db.query(models.ExploreVoteRound).count()
        new_round = models.ExploreVoteRound(
            round_key=f"round_{count + 1}",
            started_at=datetime.utcnow(),
            duration_hours=rnd.duration_hours,
            is_active=True,
            rewards_json=rnd.rewards_json or _json.dumps(DEFAULT_REWARDS),
        )
        db.add(new_round)

        db.commit()
        logger.info(f"[scheduler] Auto-ended explore vote {rnd.round_key}: granted {granted_count} users, {total_credits} credits. Started {new_round.round_key}")
    except Exception as e:
        db.rollback()
        logger.error(f"[scheduler] auto_grant_explore_vote error: {e}", exc_info=True)
    finally:
        db.close()

def _scheduled_release_matured_commissions():
    """Release matured commission records (cooling period expired)."""
    db = database.SessionLocal()
    try:
        count = commission.release_matured_commissions(db)
        if count > 0:
            logger.info(f"[scheduler] Released {count} matured commission(s)")
    except Exception as e:
        db.rollback()
        logger.error(f"[scheduler] release_matured_commissions error: {e}", exc_info=True)
    finally:
        db.close()


def _scheduled_screen_task_outputs():
    """Scan recently-completed tasks and run age screening on their AI outputs.

    Tasks whose output is rejected are flipped to status='REJECTED_AGE',
    have their S3 output deleted, and credits refunded. Already-screened
    tasks are skipped via the image_age_audit table.
    """
    if not age_guard.AGE_GUARD_ENABLED:
        return

    db = database.SessionLocal()
    try:
        cutoff = datetime.utcnow() - timedelta(hours=6)
        # Subquery: task_ids already audited as AI_OUTPUT
        already = db.query(models.ImageAgeAudit.task_id).filter(
            models.ImageAgeAudit.source == "AI_OUTPUT",
            models.ImageAgeAudit.task_id.isnot(None),
        ).subquery()

        candidates = db.query(models.Task).filter(
            models.Task.status == "COMPLETED",
            models.Task.output_s3_key.isnot(None),
            models.Task.created_at >= cutoff,
            ~models.Task.id.in_(db.query(already.c.task_id)),
        ).limit(50).all()

        for t in candidates:
            try:
                v = age_guard.screen_task_output(t, db)
                if not v.allow:
                    aws_utils.delete_s3_object(t.output_s3_key)
                    t.status = "REJECTED_AGE"
                    t.error_reason = "Content blocked by safety system"
                    try:
                        crud.refund_credits_for_task(db, t)
                    except Exception as e:
                        logger.warning(f"[age_guard] refund failed for task {t.id}: {e}")
                    db.commit()
                    logger.info(f"[age_guard] rejected output of task {t.id}")
            except Exception as e:
                db.rollback()
                logger.error(f"[age_guard] task {t.id} screening error: {e}", exc_info=True)
    except Exception as e:
        logger.error(f"[scheduler] screen_task_outputs error: {e}", exc_info=True)
    finally:
        db.close()


_scheduler = BackgroundScheduler()
_scheduler.add_job(_scheduled_expire_credits, "cron", hour=0, minute=0, timezone="UTC")
_scheduler.add_job(_scheduled_retry_expire_credits, "cron", hour=0, minute=30, timezone="UTC")
_scheduler.add_job(_scheduled_update_promotions, "interval", minutes=1)
_scheduler.add_job(_scheduled_rescue_stuck_v2v, "interval", minutes=5)
_scheduler.add_job(_scheduled_auto_grant_referral_leaderboard, "cron", day_of_week="mon", hour=0, minute=5, timezone="UTC")
_scheduler.add_job(_scheduled_auto_grant_explore_vote, "interval", minutes=10)
_scheduler.add_job(_scheduled_release_matured_commissions, "interval", minutes=60)
_scheduler.add_job(_scheduled_screen_task_outputs, "interval", minutes=2)
_scheduler.start()

# ─── Startup catch-up: run missed expiry if server was down at midnight ──────
def _startup_catch_up_expiry():
    db = database.SessionLocal()
    try:
        crud.check_and_run_missed_expiry(db)
    except Exception as e:
        logger.error(f"[startup] catch-up expiry failed: {e}", exc_info=True)
    finally:
        db.close()

_startup_catch_up_expiry()

# Dependency
def get_db():
    db = database.SessionLocal()
    try:
        yield db
    finally:
        db.close()


@app.post("/register", response_model=schemas.User)
def register(request: Request, user: schemas.UserCreate, db: Session = Depends(get_db)):
    # [DISABLED] IP-based registration limit — removed to allow unlimited registrations per IP
    reg_ip_key = None
    # try:
    #     ip = get_client_ip(request)
    #     reg_ip_key = f"reg_ip_{ip}"
    #     reg_limit = int(os.getenv("MAX_REGISTRATIONS_PER_IP", "3"))
    #     if not crud.check_fingerprint_limit(db, reg_ip_key, limit=reg_limit):
    #         raise HTTPException(
    #             status_code=status.HTTP_400_BAD_REQUEST, 
    #             detail="Too many accounts registered from this IP address"
    #         )
    # except HTTPException:
    #     raise
    # except Exception as e:
    #     print(f"Registration IP check error: {e}")

    db_user = crud.get_user_by_mobile(db, mobile=user.mobile)
    if db_user:
        raise HTTPException(status_code=400, detail="Mobile already registered")
    
    # Check email uniqueness if provided
    if user.email:
        if crud.get_user_by_email(db, user.email):
            raise HTTPException(status_code=400, detail="Email already registered")
        remaining_days = crud.check_deleted_account_cooldown(db, email=user.email)
        if remaining_days:
            raise HTTPException(
                status_code=400,
                detail=f"This email was recently deleted. Please wait {remaining_days} days before re-registering."
            )
    
    # Check 15-day cooldown for deleted accounts (by mobile)
    if user.mobile:
        remaining_days = crud.check_deleted_account_cooldown(db, mobile=user.mobile)
        if remaining_days:
            raise HTTPException(
                status_code=400,
                detail=f"This account was recently deleted. Please wait {remaining_days} days before re-registering."
            )
    
    new_user = crud.create_user(db=db, user=user)
    
    # Grant welcome credits
    try:
        crud.grant_welcome_credits(db, new_user.id, commit=False)
    except Exception as e:
        print(f"Failed to grant welcome credits: {e}")
    
    # Grant welcome spins for new user
    try:
        spin.grant_welcome_spins(db, new_user.id, spin.WELCOME_SPINS, commit=False)
    except Exception as e:
        print(f"Failed to grant welcome spins: {e}")
    
    # Grant referral signup bonus to the referrer
    try:
        if new_user.referred_by_id:
            crud.grant_referral_signup_credits(db, new_user.referred_by_id, invitee_id=new_user.id, commit=False)
    except Exception as e:
        print(f"Failed to grant referral signup credits: {e}")
    
    # Grant referral invitee bonus
    try:
        if new_user.referred_by_id:
            crud.grant_referral_invitee_bonus(db, new_user.id, new_user.referred_by_id, commit=False)
    except Exception as e:
        print(f"Failed to grant referral invitee bonus: {e}")
    
    # Single commit for all registration bonuses
    db.commit()
    
    # [DISABLED] Registration IP count increment — removed
    # try:
    #     if reg_ip_key:
    #         crud.increment_fingerprint_usage(db, reg_ip_key)
    # except Exception as e:
    #     print(f"Failed to increment reg usage: {e}")
        
    return new_user

# In-memory rate limiter for /send-code (email -> last_send_timestamp)
_send_code_rate: dict[str, float] = {}
SEND_CODE_COOLDOWN_SECONDS = 60

@app.post("/send-code")
def send_verification_code(request: schemas.VerificationCode, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    email_lower = request.email.lower().strip()
    
    # 0. Backend rate limiting — 60s cooldown per email
    now = time.time()
    last_sent = _send_code_rate.get(email_lower, 0)
    if now - last_sent < SEND_CODE_COOLDOWN_SECONDS:
        remaining = int(SEND_CODE_COOLDOWN_SECONDS - (now - last_sent))
        raise HTTPException(
            status_code=429,
            detail=f"Please wait {remaining} seconds before requesting another code"
        )
    
    # 1. Check if email is already registered
    if crud.get_user_by_email(db, request.email):
        raise HTTPException(status_code=400, detail="Email already registered")
    
    # 2. Check 15-day cooldown for deleted accounts
    remaining_days = crud.check_deleted_account_cooldown(db, email=request.email)
    if remaining_days:
        raise HTTPException(
            status_code=400,
            detail=f"This email was recently deleted. Please wait {remaining_days} days before re-registering."
        )
    
    # 3. Verify MX records — reject emails whose domain cannot receive mail
    if not aws_utils.verify_email_domain(request.email):
        raise HTTPException(
            status_code=400,
            detail="This email domain does not appear to accept emails. Please check for typos."
        )
    
    # 4. Generate code
    code = ''.join(secrets.choice(string.digits) for _ in range(6))
    
    # 5. Send Email FIRST (before saving to DB)
    subject = f"Your Just Undress It Verification Code: {code}"
    body = (
        f"Welcome to Just Undress It\n\n"
        f"Your verification code is:\n\n"
        f"    {code}\n\n"
        f"This code expires in 10 minutes. Please do not share it with anyone.\n\n"
        f"---\n\n"
        f"Once you join, you'll unlock:\n"
        f"  AI Image Generation - Create stunning artwork in seconds\n"
        f"  AI Video Generation - Bring your ideas to life\n"
        f"  Video-to-Video - Transform existing videos with AI magic\n"
        f"  Daily Rewards & Spin Wheel - Earn free credits every day\n"
        f"  Community Gallery - Share and explore amazing creations\n\n"
        f"---\n\n"
        f"If you didn't request this code, please ignore this email.\n\n"
        f"(c) 2026 Just Undress It. All rights reserved."
    )
    html = (
        f'<div style="font-family:Arial,Helvetica,sans-serif;max-width:520px;margin:0 auto;padding:32px 24px;color:#1a1a1a">'
        f'<h1 style="font-size:22px;font-weight:700;margin:0 0 4px">'
        f'<span style="color:#8b5cf6">&#127912;</span> Just Undress It</h1>'
        f'<p style="color:#666;font-size:14px;margin:0 0 28px">Your gateway to AI-powered creativity</p>'
        f'<p style="font-size:15px;margin:0 0 12px">Hi there,</p>'
        f'<p style="font-size:15px;margin:0 0 20px">Your verification code is:</p>'
        f'<div style="background:linear-gradient(135deg,#8b5cf6 0%,#d946ef 100%);border-radius:12px;padding:20px;text-align:center;margin:0 0 20px">'
        f'<span style="font-size:36px;font-weight:800;letter-spacing:8px;color:#fff">{code}</span></div>'
        f'<p style="font-size:13px;color:#888;margin:0 0 28px;text-align:center">'
        f'&#9200; Expires in 10 minutes &bull; Do not share this code with anyone</p>'
        f'<hr style="border:none;border-top:1px solid #e5e5e5;margin:0 0 24px"/>'
        f'<p style="font-size:14px;font-weight:600;margin:0 0 14px;color:#333">Once you join, you&rsquo;ll unlock:</p>'
        f'<table style="font-size:13px;color:#444;line-height:1.8;margin:0 0 24px" cellpadding="0" cellspacing="0">'
        f'<tr><td style="padding-right:10px">&#128444;&#65039;</td><td><b>AI Image Generation</b> &mdash; Create stunning artwork in seconds</td></tr>'
        f'<tr><td style="padding-right:10px">&#127916;</td><td><b>AI Video Generation</b> &mdash; Bring your ideas to life</td></tr>'
        f'<tr><td style="padding-right:10px">&#128260;</td><td><b>Video-to-Video</b> &mdash; Transform existing videos with AI magic</td></tr>'
        f'<tr><td style="padding-right:10px">&#127905;</td><td><b>Daily Rewards &amp; Spin Wheel</b> &mdash; Earn free credits every day</td></tr>'
        f'<tr><td style="padding-right:10px">&#127760;</td><td><b>Community Gallery</b> &mdash; Share and explore amazing creations</td></tr>'
        f'</table>'
        f'<hr style="border:none;border-top:1px solid #e5e5e5;margin:0 0 20px"/>'
        f'<p style="font-size:12px;color:#999;margin:0 0 4px">If you didn&rsquo;t request this code, please ignore this email.</p>'
        f'<p style="font-size:12px;color:#bbb;margin:0">&copy; 2026 Just Undress It. All rights reserved.</p>'
        f'</div>'
    )
    # 5b. Save code to DB first (so background email can reference it)
    existing = db.query(models.EmailVerification).filter(models.EmailVerification.email == request.email).first()
    if existing:
        existing.code = code
        existing.purpose = "register"
        existing.created_at = datetime.utcnow()
    else:
        new_ver = models.EmailVerification(email=request.email, code=code, purpose="register")
        db.add(new_ver)
    db.commit()
    
    # 6. Update rate limiter
    _send_code_rate[email_lower] = time.time()
    
    # 7. Send email in background (non-blocking)
    def _bg_send_email(to_email, subj, body_text, html_text):
        if not aws_utils.send_email(to_email, subj, body_text, html=html_text):
            logger.error(f"Background email send failed for {to_email}")
    
    background_tasks.add_task(_bg_send_email, request.email, subject, body, html)
    
    return {"message": "Code sent"}

@app.post("/register/email", response_model=schemas.Token)
def register_email(user: schemas.EmailRegister, db: Session = Depends(get_db)):
    # 0. Honeypot check — bots fill the hidden field, humans don't
    if user.website:
        return {"access_token": "ok", "token_type": "bearer"}

    # 1. Verify code
    ver = db.query(models.EmailVerification).filter(models.EmailVerification.email == user.email).first()
    if not ver or ver.code != user.code or ver.purpose != "register":
         raise HTTPException(status_code=400, detail="Invalid verification code")

    # Check expiry (10 mins)
    if (datetime.utcnow() - ver.created_at).total_seconds() > 600:
         raise HTTPException(status_code=400, detail="Verification code expired")

    # 2. Check if user exists
    if crud.get_user_by_email(db, user.email):
        raise HTTPException(status_code=400, detail="Email already registered")

    # 2.1 Check 15-day cooldown for deleted accounts
    remaining_days = crud.check_deleted_account_cooldown(db, email=user.email)
    if remaining_days:
        raise HTTPException(
            status_code=400,
            detail=f"This email was recently deleted. Please wait {remaining_days} days before re-registering."
        )

    # 2.5 Check username uniqueness
    if user.username:
        if crud.get_user_by_mobile(db, user.username):
            raise HTTPException(status_code=400, detail="Username already taken")

    # 3. Create user
    new_user = crud.create_user_email(db, user)

    # Grant welcome credits
    try:
        crud.grant_welcome_credits(db, new_user.id, commit=False)
    except Exception as e:
        print(f"Failed to grant welcome credits: {e}")

    # Grant welcome spins for new user
    try:
        spin.grant_welcome_spins(db, new_user.id, spin.WELCOME_SPINS, commit=False)
    except Exception as e:
        print(f"Failed to grant welcome spins: {e}")

    # Grant referral signup bonus to the referrer
    try:
        if new_user.referred_by_id:
            crud.grant_referral_signup_credits(db, new_user.referred_by_id, invitee_id=new_user.id, commit=False)
    except Exception as e:
        print(f"Failed to grant referral signup credits: {e}")

    # Grant referral invitee bonus
    try:
        if new_user.referred_by_id:
            crud.grant_referral_invitee_bonus(db, new_user.id, new_user.referred_by_id, commit=False)
    except Exception as e:
        print(f"Failed to grant referral invitee bonus: {e}")

    # 4. Cleanup code + single commit for all bonuses
    db.delete(ver)
    db.commit()

    # 5. Generate JWT for auto-login
    access_token_expires = timedelta(minutes=auth.ACCESS_TOKEN_EXPIRE_MINUTES)
    sub = new_user.mobile if new_user.mobile else new_user.email
    access_token = auth.create_access_token(
        data={"sub": sub}, expires_delta=access_token_expires
    )
    return {"access_token": access_token, "token_type": "bearer"}

# ── Forgot / Reset Password ──────────────────────────────────────

_forgot_pw_rate: dict[str, float] = {}

@app.post("/forgot-password")
def forgot_password(request_body: schemas.ForgotPasswordRequest, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    email_lower = request_body.email.lower().strip()

    # Rate limit: 60s per email
    now = time.time()
    last_sent = _forgot_pw_rate.get(email_lower, 0)
    if now - last_sent < SEND_CODE_COOLDOWN_SECONDS:
        remaining = int(SEND_CODE_COOLDOWN_SECONDS - (now - last_sent))
        raise HTTPException(status_code=429, detail=f"Please wait {remaining} seconds before requesting another code")

    # Check email IS registered
    user = crud.get_user_by_email(db, request_body.email)
    if not user:
        raise HTTPException(status_code=400, detail="Email not registered")

    # Check user has a password (not Google-only without password)
    if not user.password_hash:
        raise HTTPException(status_code=400, detail="This account uses Google Sign-In. Please login with Google.")

    # Generate code
    code = ''.join(secrets.choice(string.digits) for _ in range(6))

    # Save to DB with purpose="reset"
    existing = db.query(models.EmailVerification).filter(models.EmailVerification.email == request_body.email).first()
    if existing:
        existing.code = code
        existing.purpose = "reset"
        existing.created_at = datetime.utcnow()
    else:
        new_ver = models.EmailVerification(email=request_body.email, code=code, purpose="reset")
        db.add(new_ver)
    db.commit()

    _forgot_pw_rate[email_lower] = time.time()

    # Send email
    subject = f"Just Undress It Password Reset Code: {code}"
    body = (
        f"Password Reset Request\n\n"
        f"Your password reset code is:\n\n"
        f"    {code}\n\n"
        f"This code expires in 10 minutes. If you didn't request this, please ignore this email.\n\n"
        f"(c) 2026 Just Undress It. All rights reserved."
    )
    html = (
        f'<div style="font-family:Arial,Helvetica,sans-serif;max-width:520px;margin:0 auto;padding:32px 24px;color:#1a1a1a">'
        f'<h1 style="font-size:22px;font-weight:700;margin:0 0 4px">'
        f'<span style="color:#8b5cf6">&#128274;</span> Just Undress It &mdash; Password Reset</h1>'
        f'<p style="color:#666;font-size:14px;margin:0 0 28px">Reset your account password</p>'
        f'<p style="font-size:15px;margin:0 0 20px">Your password reset code is:</p>'
        f'<div style="background:linear-gradient(135deg,#8b5cf6 0%,#d946ef 100%);border-radius:12px;padding:20px;text-align:center;margin:0 0 20px">'
        f'<span style="font-size:36px;font-weight:800;letter-spacing:8px;color:#fff">{code}</span></div>'
        f'<p style="font-size:13px;color:#888;margin:0 0 28px;text-align:center">'
        f'&#9200; Expires in 10 minutes &bull; Do not share this code</p>'
        f'<hr style="border:none;border-top:1px solid #e5e5e5;margin:0 0 20px"/>'
        f'<p style="font-size:12px;color:#999;margin:0 0 4px">If you didn&rsquo;t request this, please ignore this email.</p>'
        f'<p style="font-size:12px;color:#bbb;margin:0">&copy; 2026 Just Undress It. All rights reserved.</p>'
        f'</div>'
    )

    def _bg_send(to_email, subj, body_text, html_text):
        if not aws_utils.send_email(to_email, subj, body_text, html=html_text):
            logger.error(f"Password reset email send failed for {to_email}")

    background_tasks.add_task(_bg_send, request_body.email, subject, body, html)

    return {"message": "Code sent"}


@app.post("/reset-password")
def reset_password(request_body: schemas.ResetPasswordRequest, db: Session = Depends(get_db)):
    # Verify code with purpose="reset"
    ver = db.query(models.EmailVerification).filter(models.EmailVerification.email == request_body.email).first()
    if not ver or ver.code != request_body.code or ver.purpose != "reset":
        raise HTTPException(status_code=400, detail="Invalid verification code")

    if (datetime.utcnow() - ver.created_at).total_seconds() > 600:
        raise HTTPException(status_code=400, detail="Verification code expired")

    if len(request_body.new_password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters")

    user = crud.get_user_by_email(db, request_body.email)
    if not user:
        raise HTTPException(status_code=400, detail="User not found")

    user.password_hash = auth.get_password_hash(request_body.new_password)
    db.delete(ver)
    db.commit()

    return {"message": "Password reset successfully"}

@app.post("/auth/google", response_model=schemas.Token)
def google_auth(request: Request, login_data: schemas.GoogleLogin, db: Session = Depends(get_db)):
    token = login_data.credential
    data = None

    # Try 1: Verify as id_token (from GSI renderButton credential flow)
    try:
        google_url = f"https://oauth2.googleapis.com/tokeninfo?id_token={token}"
        with urllib.request.urlopen(google_url, timeout=5) as response:
            if response.status == 200:
                data = json.loads(response.read().decode())
    except Exception:
        pass

    # Try 2: Verify as access_token (from OAuth2 token client flow)
    if not data:
        try:
            userinfo_url = "https://www.googleapis.com/oauth2/v3/userinfo"
            req = urllib.request.Request(userinfo_url, headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req, timeout=5) as response:
                if response.status == 200:
                    data = json.loads(response.read().decode())
        except Exception:
            pass

    if not data:
        raise HTTPException(status_code=401, detail="Invalid Google Token")
    
    email = data.get('email')
    google_id = data.get('sub')
    
    if not email:
         raise HTTPException(status_code=400, detail="Google account has no email")

    user = crud.get_user_by_google_id(db, google_id)
    if not user:
        # Link if email exists
        user = crud.get_user_by_email(db, email)
        if user:
            user.google_id = google_id
            if not user.is_email_verified:
                user.is_email_verified = True
            db.commit()
        else:
            # Check 15-day cooldown for deleted accounts before creating
            remaining_days = crud.check_deleted_account_cooldown(db, email=email)
            if remaining_days:
                raise HTTPException(
                    status_code=400,
                    detail=f"This email was recently deleted. Please wait {remaining_days} days before re-registering."
                )
            # Create new user
            user = crud.create_user_google(db, data, login_data.referral_code)
            # Grant welcome credits for new Google user
            try:
                crud.grant_welcome_credits(db, user.id, commit=False)
            except Exception as e:
                print(f"Failed to grant welcome credits: {e}")
            # Grant welcome spins for new Google user
            try:
                spin.grant_welcome_spins(db, user.id, spin.WELCOME_SPINS, commit=False)
            except Exception as e:
                print(f"Failed to grant welcome spins: {e}")
            # Grant referral signup bonus to the referrer
            try:
                if user.referred_by_id:
                    crud.grant_referral_signup_credits(db, user.referred_by_id, invitee_id=user.id, commit=False)
            except Exception as e:
                print(f"Failed to grant referral signup credits: {e}")
            
            # Grant referral invitee bonus
            try:
                if user.referred_by_id:
                    crud.grant_referral_invitee_bonus(db, user.id, user.referred_by_id, commit=False)
            except Exception as e:
                print(f"Failed to grant referral invitee bonus: {e}")
            
            # Single commit for all registration bonuses
            db.commit()
    
    # Log Login (same as password login)
    try:
        ip = get_client_ip(request)
        ua = request.headers.get("User-Agent")
        crud.log_user_login(db, user_id=user.id, ip_address=ip, user_agent=ua)
    except Exception as e:
        print(f"Google login log error: {e}")

    access_token_expires = timedelta(minutes=auth.ACCESS_TOKEN_EXPIRE_MINUTES)
    sub = user.mobile if user.mobile else user.email
    access_token = auth.create_access_token(
        data={"sub": sub}, expires_delta=access_token_expires
    )
    return {"access_token": access_token, "token_type": "bearer"}

# In-memory rate limiter for /token login (ip -> list of failed attempt timestamps)
_login_attempts: dict[str, list] = {}
LOGIN_MAX_ATTEMPTS = 5       # max failed attempts per window
LOGIN_WINDOW_SECONDS = 300   # 5-minute window

@app.post("/token", response_model=schemas.Token)
def login_for_access_token(request: Request, form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    # Rate limit login by IP
    ip = get_client_ip(request)
    now = time.time()
    attempts = _login_attempts.get(ip, [])
    attempts = [t for t in attempts if now - t < LOGIN_WINDOW_SECONDS]
    _login_attempts[ip] = attempts
    if len(attempts) >= LOGIN_MAX_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts. Please try again in a few minutes."
        )

    # Note: OAuth2PasswordRequestForm expects 'username', so we map mobile to username
    # Try mobile first
    user = crud.get_user_by_mobile(db, mobile=form_data.username)
    
    # If not found, try email
    if not user:
        user = crud.get_user_by_email(db, email=form_data.username)
        
    if not user:
        _login_attempts[ip] = attempts + [now]
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account does not exist. Please register first.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Google-only users don't have a password
    if not user.password_hash:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This account uses Google Sign-In. Please login with Google.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not auth.verify_password(form_data.password, user.password_hash):
        _login_attempts[ip] = attempts + [now]
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    # Check ban before login
    if user.is_banned:
         raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Account banned: {user.ban_reason}"
        )

    # Log Login
    try:
        ip = get_client_ip(request)
        ua = request.headers.get("User-Agent")
        crud.log_user_login(db, user_id=user.id, ip_address=ip, user_agent=ua)
    except Exception as e:
        print(f"Login log error: {e}")
    
    access_token_expires = timedelta(minutes=auth.ACCESS_TOKEN_EXPIRE_MINUTES)
    sub = user.mobile if user.mobile else user.email
    access_token = auth.create_access_token(
        data={"sub": sub}, expires_delta=access_token_expires
    )
    return {"access_token": access_token, "token_type": "bearer"}

@app.get("/users/me", response_model=schemas.User)
async def read_users_me(current_user: models.User = Depends(auth.get_current_user)):
    return current_user

@app.post("/users/me/setup")
def setup_profile(body: schemas.SetupProfile, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    """Set username and password for Google-registered users."""
    username = body.username.strip()
    password = body.password

    if not username or len(username) < 2:
        raise HTTPException(status_code=400, detail="Username must be at least 2 characters.")
    if len(username) > 20:
        raise HTTPException(status_code=400, detail="Username must be at most 20 characters.")
    if not password or len(password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters.")

    # Check uniqueness
    existing = crud.get_user_by_mobile(db, username)
    if existing and existing.id != current_user.id:
        raise HTTPException(status_code=400, detail="Username already taken.")

    # Re-fetch user in THIS session to ensure changes are persisted
    user = db.query(models.User).filter(models.User.id == current_user.id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    user.mobile = username
    user.password_hash = auth.get_password_hash(password)
    db.commit()

    # Re-generate token with updated mobile as sub
    access_token_expires = timedelta(minutes=auth.ACCESS_TOKEN_EXPIRE_MINUTES)
    new_token = auth.create_access_token(
        data={"sub": username}, expires_delta=access_token_expires
    )

    return {"status": "ok", "access_token": new_token, "token_type": "bearer"}

@app.put("/users/me/password")
def change_password(body: schemas.ChangePassword, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    """Change or set password for authenticated users."""
    if len(body.new_password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters.")

    user = db.query(models.User).filter(models.User.id == current_user.id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    # If user already has a password, verify current password
    if user.password_hash:
        if not body.current_password:
            raise HTTPException(status_code=400, detail="Current password is required.")
        if not auth.verify_password(body.current_password, user.password_hash):
            raise HTTPException(status_code=400, detail="Current password is incorrect.")

    user.password_hash = auth.get_password_hash(body.new_password)
    db.commit()
    return {"status": "ok"}

@app.put("/users/me/username")
def update_username(body: schemas.UpdateUsername, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    """Update display username for authenticated users."""
    username = body.username.strip()

    if not username or len(username) < 2:
        raise HTTPException(status_code=400, detail="Username must be at least 2 characters.")
    if len(username) > 20:
        raise HTTPException(status_code=400, detail="Username must be at most 20 characters.")
    if not __import__('re').match(r'^[a-zA-Z0-9_\-]+$', username):
        raise HTTPException(status_code=400, detail="Username can only contain letters, numbers, _ and -")

    existing = crud.get_user_by_mobile(db, username)
    if existing and existing.id != current_user.id:
        raise HTTPException(status_code=400, detail="Username already taken.")

    user = db.query(models.User).filter(models.User.id == current_user.id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    user.mobile = username
    db.commit()

    access_token_expires = timedelta(minutes=auth.ACCESS_TOKEN_EXPIRE_MINUTES)
    new_token = auth.create_access_token(
        data={"sub": username}, expires_delta=access_token_expires
    )
    return {"status": "ok", "access_token": new_token, "token_type": "bearer"}

@app.get("/users/me/credits", response_model=schemas.UserCredits)
async def read_my_credits(current_user: models.User = Depends(auth.get_current_user), db: Session = Depends(get_db)):
    """Shortcut endpoint for getting credit balance."""
    return crud.get_user_credits(db, current_user.id)

@app.get("/users/me/referral-stats")
def get_my_referral_stats(current_user: models.User = Depends(auth.get_current_user), db: Session = Depends(get_db)):
    """Get referral statistics for the current user."""
    return crud.get_referral_stats(db, current_user.id)

@app.get("/users/me/follow-counts")
def get_my_follow_counts(current_user: models.User = Depends(auth.get_current_user), db: Session = Depends(get_db)):
    """Get follower/following counts for the current user."""
    return crud.get_follow_counts(db, current_user.id)

@app.put("/users/me/avatar")
def update_avatar(body: dict, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    """Update the avatar URL for the current user."""
    avatar_url = body.get("avatar_url")
    if not avatar_url or not isinstance(avatar_url, str):
        raise HTTPException(status_code=400, detail="avatar_url is required.")
    # Only allow URLs from our own CDN/S3 domain
    allowed_prefixes = [
        aws_utils.get_file_url(""),  # CloudFront / S3 base URL
        "https://lh3.googleusercontent.com/",  # Google profile photos
    ]
    if not any(avatar_url.startswith(prefix) for prefix in allowed_prefixes):
        raise HTTPException(status_code=400, detail="Invalid avatar URL.")
    user = db.query(models.User).filter(models.User.id == current_user.id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    user.avatar_url = avatar_url
    db.commit()
    return {"status": "ok", "avatar_url": avatar_url}


@app.get("/users/{user_id}/public-profile", response_model=schemas.PublicProfileResponse)
def get_user_public_profile(
    user_id: int,
    tab: str = "creations",
    page: int = 0,
    limit: int = 30,
    sort: str = "latest",
    task_type: str = None,
    db: Session = Depends(get_db),
    current_user: Optional[models.User] = Depends(auth.get_current_user_optional),
):
    """Public user profile — no authentication required."""
    limit = min(limit, 40)
    skip = page * limit

    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user or user.is_banned:
        raise HTTPException(status_code=404, detail="User not found")

    public_task_count = crud.count_user_public_tasks(db, user_id)
    show_favorites = bool(user.show_favorites_publicly)

    follow_counts = crud.get_follow_counts(db, user_id)
    is_following = crud.check_is_following(db, current_user.id, user_id) if current_user else False

    profile = schemas.PublicUserProfile(
        id=user.id,
        display_name=_mask_username(user.email, user.mobile),
        avatar_url=user.avatar_url,
        is_vip=user.is_vip,
        created_at=user.created_at,
        public_task_count=public_task_count,
        show_favorites=show_favorites,
        followers_count=follow_counts["followers_count"],
        following_count=follow_counts["following_count"],
        is_following=is_following,
    )

    tasks = []
    total = 0

    if tab == "favorites" and show_favorites:
        tasks = crud.get_user_public_favorites(db, user_id, skip=skip, limit=limit, sort=sort, task_type=task_type)
        total = crud.count_user_public_favorites(db, user_id)
    else:
        tasks = crud.get_user_public_tasks(db, user_id, skip=skip, limit=limit, sort=sort, task_type=task_type)
        total = public_task_count

    # Attach reaction counts and comment counts (public, no user-specific data)
    task_ids = [t.id for t in tasks]
    if task_ids:
        reaction_data = crud.get_batch_reaction_summaries(db, task_ids, user_id=None)
        comment_counts = crud.get_batch_comment_counts(db, task_ids)

        from sqlalchemy import func as _fn
        vote_counts_rows = (
            db.query(models.TaskVote.task_id, _fn.count(models.TaskVote.id))
            .filter(models.TaskVote.task_id.in_(task_ids))
            .group_by(models.TaskVote.task_id)
            .all()
        )
        vote_counts_map = {tid: cnt for tid, cnt in vote_counts_rows}

        for task in tasks:
            rd = reaction_data.get(task.id, {})
            task.reaction_counts = rd.get("counts", {r: 0 for r in crud.REACTION_TYPES})
            task.user_reactions = []
            task.comment_count = comment_counts.get(task.id, 0)
            task.explore_vote_count = vote_counts_map.get(task.id, 0)
            task.has_explore_voted = False
            if task.owner:
                task.owner.display_name = _mask_username(task.owner.email, task.owner.mobile)

    return schemas.PublicProfileResponse(user=profile, tasks=tasks, total=total)


# ============================================================
# Follow / Follower System
# ============================================================

@app.post("/users/{user_id}/follow", response_model=schemas.FollowToggleResponse)
def toggle_follow_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Toggle follow / unfollow. Requires authentication."""
    if user_id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot follow yourself")

    target = db.query(models.User).filter(
        models.User.id == user_id,
        models.User.is_banned == False,
    ).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found")

    try:
        is_following = crud.toggle_follow(db, current_user.id, user_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if is_following:
        actor_name = _mask_username(current_user.email, current_user.mobile)
        crud.create_notification(
            db, user_id, "FOLLOW",
            title=f"{actor_name} started following you",
            body=None,
            actor_id=current_user.id,
        )
        try:
            achievement.check_follower_achievements(db, user_id)
        except Exception:
            pass

    counts = crud.get_follow_counts(db, user_id)
    return schemas.FollowToggleResponse(
        is_following=is_following,
        followers_count=counts["followers_count"],
        following_count=counts["following_count"],
    )


@app.get("/users/{user_id}/followers", response_model=schemas.FollowListResponse)
def get_user_followers(
    user_id: int,
    page: int = 0,
    limit: int = 20,
    db: Session = Depends(get_db),
    current_user: Optional[models.User] = Depends(auth.get_current_user_optional),
):
    """Get paginated followers list for a user."""
    limit = min(limit, 50)
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user or user.is_banned:
        raise HTTPException(status_code=404, detail="User not found")

    viewer_id = current_user.id if current_user else None
    result = crud.get_followers(db, user_id, skip=page * limit, limit=limit, viewer_id=viewer_id)

    follower_ids = [item["id"] for item in result["items"]]
    if follower_ids:
        users_map = {
            u.id: u for u in db.query(models.User)
            .filter(models.User.id.in_(follower_ids)).all()
        }
        for item in result["items"]:
            u = users_map.get(item["id"])
            if u:
                item["display_name"] = _mask_username(u.email, u.mobile)

    return schemas.FollowListResponse(**result)


@app.get("/users/{user_id}/following", response_model=schemas.FollowListResponse)
def get_user_following(
    user_id: int,
    page: int = 0,
    limit: int = 20,
    db: Session = Depends(get_db),
    current_user: Optional[models.User] = Depends(auth.get_current_user_optional),
):
    """Get paginated following list for a user."""
    limit = min(limit, 50)
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user or user.is_banned:
        raise HTTPException(status_code=404, detail="User not found")

    viewer_id = current_user.id if current_user else None
    result = crud.get_following_list(db, user_id, skip=page * limit, limit=limit, viewer_id=viewer_id)

    following_ids = [item["id"] for item in result["items"]]
    if following_ids:
        users_map = {
            u.id: u for u in db.query(models.User)
            .filter(models.User.id.in_(following_ids)).all()
        }
        for item in result["items"]:
            u = users_map.get(item["id"])
            if u:
                item["display_name"] = _mask_username(u.email, u.mobile)

    return schemas.FollowListResponse(**result)


@app.patch("/users/me/privacy-settings")
def update_privacy_settings(
    settings: schemas.PrivacySettingsUpdate,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Update current user's privacy settings."""
    current_user.show_favorites_publicly = settings.show_favorites_publicly
    db.commit()
    return {"show_favorites_publicly": current_user.show_favorites_publicly}


@app.get("/")
def read_root():
    return {"Hello": "Just Undress It"}

class PresignRequest(BaseModel):
    filename: str
    content_type: str

@app.post("/upload/presign")
def get_presigned_url(request: PresignRequest, current_user: models.User = Depends(auth.get_current_user)):
    # Generate a unique filename to prevent collisions
    # Use user id for path (mobile can be None for Google users)
    user_folder = current_user.email or current_user.mobile or str(current_user.id)
    unique_filename = f"uploads/{user_folder}/{uuid.uuid4()}_{request.filename}"
    
    # Use create_presigned_post for form-based uploads
    # Pass content_type to ensure consistency
    max_size = 2 * 1024 * 1024 * 1024 if request.content_type.startswith("video/") else 10 * 1024 * 1024
    response = aws_utils.create_presigned_post(unique_filename, content_type=request.content_type, max_size=max_size)
    
    if not response:
        raise HTTPException(status_code=500, detail="Could not generate presigned URL")
        
    return {
        "url": response['url'],
        "fields": response['fields'],
        "file_url": aws_utils.get_file_url(unique_filename)
    }

@app.post("/tasks", response_model=schemas.Task)
def create_task(task: schemas.TaskCreate, request: Request, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    # Extract key from URL if possible, or just use the URL as key if that's how we want to store it
    # But crud.create_task expects input_s3_key.
    # If frontend sends full URL: https://bucket.s3.amazonaws.com/uploads/1/uuid_file.jpg
    # We should extract uploads/1/uuid_file.jpg
    
    input_key = task.input_image_url
    if "amazonaws.com/" in input_key:
        input_key = input_key.split("amazonaws.com/")[-1]
    elif aws_utils.CLOUDFRONT_DOMAIN and aws_utils.CLOUDFRONT_DOMAIN in input_key:
        input_key = input_key.split(aws_utils.CLOUDFRONT_DOMAIN + "/")[-1]
    
    # URL-decode the key in case of percent-encoded characters
    import urllib.parse
    input_key = urllib.parse.unquote(input_key)
    
    # Ensure type is uppercase (must be before concurrency check)
    task.type = task.type.upper()
    
    # ── Server-side image validation (IMAGE / VIDEO types only, not V2V which uses video) ──
    if task.type in ("IMAGE", "VIDEO"):
        user_folder = current_user.email or current_user.mobile or str(current_user.id)
        try:
            validated_key, img_error = aws_utils.validate_and_convert_image(input_key, user_folder)
            if img_error:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=img_error
                )
            # If image was converted (e.g. HEIC→JPEG), use the new key
            if validated_key != input_key:
                input_key = validated_key
        except HTTPException:
            raise
        except Exception as e:
            # Non-blocking: log but don't fail task creation if validation itself errors
            print(f"Image validation warning for key {input_key}: {e}")

        # ── AI Age Screening (mandatory; rejects images depicting minors) ──
        try:
            verdict = age_guard.screen_s3(
                input_key,
                source="UPLOAD",
                user_id=current_user.id,
                task_id=None,
                db=db,
            )
        except Exception as e:
            print(f"age_guard error for key {input_key}: {e}")
            verdict = None

        if verdict is not None and not verdict.allow:
            # Rejected → delete S3 object so the image is not retained
            aws_utils.delete_s3_object(input_key)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This image cannot be processed. Please upload a different image.",
            )

    # ── AI Age Screening for VIDEO2VIDEO inputs (sample keyframes from the video) ──
    if task.type == "VIDEO2VIDEO":
        try:
            v_verdict = age_guard.screen_video_s3(
                input_key,
                source="UPLOAD",
                user_id=current_user.id,
                task_id=None,
                db=db,
            )
        except Exception as e:
            print(f"age_guard video error for key {input_key}: {e}")
            v_verdict = None

        if v_verdict is not None and not v_verdict.allow:
            aws_utils.delete_s3_object(input_key)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This video cannot be processed. Please upload a different video.",
            )
    
    # Check for active tasks — per-type concurrency limit
    active_task = crud.get_active_task_by_user_and_type(db, current_user.id, task.type)
    if active_task:
        type_label = {"IMAGE": "Image", "VIDEO": "Video", "VIDEO2VIDEO": "Video-to-Video"}.get(task.type, task.type)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"You already have a {type_label} task in progress. Please wait for it to complete."
        )

        # Device Fingerprint Check
    fingerprint = request.headers.get("X-Device-Fingerprint")
    client_ip = get_client_ip(request)

    # Combine fingerprint + IP to reduce false positives
    fingerprint_key = f"{fingerprint}_{client_ip}" if fingerprint else None
    
    # [DISABLED] IP-based task limit and device fingerprint+IP limit — removed
    # if current_user.is_vip == 0:
    #     task_ip_key = f"task_ip_{client_ip}"
    #     task_limit = int(os.getenv("MAX_TASKS_PER_IP_FREE", "50"))
    #     if not crud.check_fingerprint_limit(db, task_ip_key, limit=task_limit):
    #          raise HTTPException(
    #             status_code=status.HTTP_403_FORBIDDEN, 
    #             detail="Free trial limit reached for this network address. Please upgrade to VIP."
    #         )

    # if current_user.is_vip == 0 and fingerprint_key:
    #     if not crud.check_fingerprint_limit(db, fingerprint_key, limit=10):
    #         raise HTTPException(
    #             status_code=status.HTTP_403_FORBIDDEN, 
    #             detail="Free trial limit reached on this device network. Please upgrade to VIP."
    #         )

    # ── VIDEO2VIDEO: duration validation ──
    if task.type == "VIDEO2VIDEO":
        if task.duration not in (5, 10, 15):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid duration. Must be 5, 10, or 15 seconds."
            )
        # 10s and 15s durations require VIP subscription
        if task.duration in (10, 15) and current_user.is_vip <= 0:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"{task.duration}s duration is available to VIP users only. Please upgrade your plan."
            )

    # ── Credits deduction (required for ALL users including VIP) ──
    if task.type == "VIDEO2VIDEO":
        cost = crud.get_v2v_cost(db, task.duration)
    elif task.type == "IMAGE":
        cost = crud.get_site_config_int(db, "credits_cost_image", crud.CREDITS_COST_IMAGE)
    else:
        cost = crud.get_site_config_int(db, "credits_cost_video", crud.CREDITS_COST_VIDEO)
    uc = crud.get_or_create_user_credit(db, current_user.id)
    
    if uc.credits < cost:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "error": "Insufficient credits",
                "required": cost,
                "current": uc.credits,
                "shortfall": cost - uc.credits
            }
        )
    
    # Create task in DB
    db_task = crud.create_task(db=db, task=task, user_id=current_user.id, input_s3_key=input_key)
    
    # Deduct credits
    crud.deduct_credits_for_task(db, current_user, task.type, db_task.id, duration=task.duration)
    
    # Increment usage count
    crud.increment_usage_count(db, current_user.id)
    
    # [DISABLED] IP-based task count increment — removed
    # if current_user.is_vip == 0:
    #     try:
    #          task_ip_key = f"task_ip_{get_client_ip(request)}"
    #          crud.increment_fingerprint_usage(db, task_ip_key)
    #     except:
    #          pass

    # if fingerprint_key:
    #     crud.increment_fingerprint_usage(db, fingerprint_key)
    
    # Determine priority (VIP3 or new user < 10 tasks)
    is_priority = False
    if current_user.is_vip == 3:
        is_priority = True
    elif current_user.usage_count < int(os.getenv("NEXT_PUBLIC_FREE_GENERATION_LIMIT", "3")):
        is_priority = True

    # Send to SQS
    # Save priority to DB
    db_task.is_priority = is_priority
    db.commit()

    # Send to SQS — V2V always extracts best frame from video, then creates IMAGE sub-task
    if task.type == "VIDEO2VIDEO":
        import tempfile
        import os as _os
        import subprocess as _sp

        # Download video from S3 to a temporary file
        tmp_video = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
        tmp_video_path = tmp_video.name
        tmp_video.close()

        tmp_frame_path = None
        # Actual video duration (may differ from requested duration)
        actual_video_duration = task.duration
        frame_s3_key = None

        def _cleanup_tmp():
            if _os.path.exists(tmp_video_path):
                _os.unlink(tmp_video_path)
            if tmp_frame_path and _os.path.exists(tmp_frame_path):
                _os.unlink(tmp_frame_path)

        try:
            aws_utils.download_s3_to_local(input_key, tmp_video_path)

            # Probe actual video duration with ffprobe
            try:
                probe_result = _sp.run(
                    ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                     '-of', 'default=noprint_wrappers=1:nokey=1', tmp_video_path],
                    capture_output=True, text=True, timeout=15
                )
                if probe_result.returncode == 0 and probe_result.stdout.strip():
                    probed = float(probe_result.stdout.strip())
                    if probed > 0:
                        actual_video_duration = probed
                        print(f"V2V task {db_task.id}: probed video duration={probed:.2f}s, requested={task.duration}s")
            except Exception as probe_err:
                print(f"V2V task {db_task.id}: ffprobe failed, using requested duration: {probe_err}")

            # Use find_open_frame to select the best frame
            best_frame_image = find_open_frame(tmp_video_path)

            # Save the best frame to a temporary JPEG file
            tmp_frame = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
            tmp_frame_path = tmp_frame.name
            tmp_frame.close()
            best_frame_image.save(tmp_frame_path, format="JPEG", quality=92)

            # Upload the best frame to S3
            frame_s3_key = f"uploads/{current_user.id}/best_frame_{uuid.uuid4().hex}.jpg"
            aws_utils.upload_local_to_s3(tmp_frame_path, frame_s3_key, content_type="image/jpeg")
        except ValueError as ve:
            # Person not detected — refund credits, delete task, return error to frontend
            print(f"V2V task {db_task.id} person detection failed: {ve}")
            _cleanup_tmp()
            try:
                crud.refund_credits_for_task(db, db_task)
            except Exception as refund_err:
                print(f"V2V task {db_task.id} refund error: {refund_err}")
            db.delete(db_task)
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No person detected in the video. Please upload a video with a clearly visible person."
            )
        except Exception as e:
            print(f"Error in V2V frame extraction for task {db_task.id}: {e}")
            _cleanup_tmp()
            try:
                crud.refund_credits_for_task(db, db_task)
            except Exception as refund_err:
                print(f"V2V task {db_task.id} refund error: {refund_err}")
            db.delete(db_task)
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to process video. Please try again with a different video."
            )
        finally:
            _cleanup_tmp()

        first_frame_key = frame_s3_key

        # Save first frame key to V2V task for thumbnail display
        db_task.reference_image_s3_key = first_frame_key
        db_task.first_frame_s3_key = first_frame_key
        db.commit()

        # Create hidden IMAGE sub-task (no credits charge, not shown to user)
        img_task = models.Task(
            user_id=current_user.id,
            type="IMAGE",
            input_s3_key=first_frame_key,
            parent_task_id=db_task.id,
            status="PENDING",
            is_public=False,
        )
        db.add(img_task)
        db.commit()
        db.refresh(img_task)

        # Dispatch IMAGE sub-task to SQS
        aws_utils.send_task_to_sqs(
            img_task.id, "IMAGE", first_frame_key, current_user.id,
            is_priority=is_priority
        )
        print(f"V2V best-frame IMAGE sub-task {img_task.id} created for V2V task {db_task.id}")
        # V2V task NOT dispatched yet — waits for IMAGE sub-task to complete
    else:
        # IMAGE / VIDEO / V2V without first_frame — dispatch directly
        aws_utils.send_task_to_sqs(db_task.id, task.type, input_key, current_user.id, is_priority=is_priority, duration=task.duration, start_time=task.start_time)
    
    # Calculate queue position
    try:
        if is_priority:
            # VIP/Fast Queue: Count only people ahead in fast queue
            queue_count = db.query(models.Task).filter(
                models.Task.status == "PENDING", 
                models.Task.is_priority == True,
                models.Task.created_at < db_task.created_at
            ).count()
        else:
            # Regular/Slow Queue: Count ALL PENDING Fast Queue + PENDING Slow Queue ahead
            fast_pending = db.query(models.Task).filter(
                models.Task.status == "PENDING",
                models.Task.is_priority == True
            ).count()
            
            slow_pending_ahead = db.query(models.Task).filter(
                models.Task.status == "PENDING",
                models.Task.is_priority == False,
                models.Task.created_at < db_task.created_at
            ).count()
            
            queue_count = fast_pending + slow_pending_ahead

        setattr(db_task, "queue_position", queue_count)
    except Exception as e:
        print(f"Queue cal error: {e}")
        setattr(db_task, "queue_position", 0)
    
    return db_task

@app.api_route("/tasks/{task_id}/v2v-dispatch", methods=["GET", "POST"], include_in_schema=False)
def dispatch_v2v_after_frame(task_id: int, db: Session = Depends(get_db)):
    """Called by IMAGE consumer after completing a first-frame sub-task. Triggers V2V dispatch."""
    img_task = db.query(models.Task).filter(models.Task.id == task_id).first()
    if not img_task or not img_task.parent_task_id:
        raise HTTPException(status_code=404, detail="Sub-task not found")
    if img_task.status != "COMPLETED" or not img_task.output_s3_key:
        raise HTTPException(status_code=400, detail="Sub-task not yet completed")

    parent = db.query(models.Task).filter(models.Task.id == img_task.parent_task_id).first()
    if not parent or parent.type != "VIDEO2VIDEO":
        raise HTTPException(status_code=400, detail="Invalid parent task")
    if parent.status != "PENDING":
        return {"status": "already_dispatched"}

    # Save styled first-frame to parent V2V task
    parent.reference_image_s3_key = img_task.output_s3_key
    db.commit()

    # Probe actual video duration to handle videos shorter than requested duration
    sqs_duration = parent.duration or 5
    try:
        import tempfile, subprocess as _sp
        tmp = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
        tmp_path = tmp.name
        tmp.close()
        aws_utils.download_s3_to_local(parent.input_s3_key, tmp_path)
        probe_result = _sp.run(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=noprint_wrappers=1:nokey=1', tmp_path],
            capture_output=True, text=True, timeout=15
        )
        if probe_result.returncode == 0 and probe_result.stdout.strip():
            probed = float(probe_result.stdout.strip())
            if 0 < probed < sqs_duration:
                sqs_duration = probed
                print(f"V2V dispatch {parent.id}: actual duration={probed:.2f}s < requested={parent.duration}s, using actual")
        import os as _os
        _os.unlink(tmp_path)
    except Exception as e:
        print(f"V2V dispatch {parent.id}: duration probe failed, using DB duration: {e}")

    # Dispatch V2V task to SQS with reference image
    sqs_result = aws_utils.send_task_to_sqs(
        parent.id, "VIDEO2VIDEO", parent.input_s3_key, parent.user_id,
        is_priority=parent.is_priority,
        duration=sqs_duration,
        reference_image_s3_key=img_task.output_s3_key,
    )
    if not sqs_result:
        raise HTTPException(status_code=502, detail="Failed to send V2V task to SQS queue")
    print(f"V2V task {parent.id} dispatched with reference image from sub-task {img_task.id}")
    return {"status": "dispatched", "v2v_task_id": parent.id}

@app.get("/tasks", response_model=List[schemas.Task])
def read_tasks(skip: int = 0, limit: int = 100, task_type: str = None, sort: str = "latest", db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    # Auto-refund any failed tasks that haven't been refunded yet
    try:
        refunded = crud.auto_refund_failed_tasks(db, current_user.id)
        if refunded:
            print(f"Auto-refunded {len(refunded)} failed tasks for user {current_user.id}: {refunded}")
    except Exception as e:
        print(f"Auto-refund error for user {current_user.id}: {e}")
    tasks = crud.get_tasks_by_user_sorted(db, user_id=current_user.id, skip=skip, limit=limit, task_type=task_type, sort=sort)

    # Attach reaction counts and comment counts
    task_ids = [t.id for t in tasks if t.status == "COMPLETED"]
    if task_ids:
        reaction_data = crud.get_batch_reaction_summaries(db, task_ids, current_user.id)
        comment_counts = crud.get_batch_comment_counts(db, task_ids)
        for task in tasks:
            rd = reaction_data.get(task.id, {})
            task.reaction_counts = rd.get("counts", {r: 0 for r in crud.REACTION_TYPES})
            task.user_reactions = rd.get("user_reactions", [])
            task.comment_count = comment_counts.get(task.id, 0)

    return tasks

@app.get("/tasks/favorites", response_model=List[schemas.Task])
def read_favorites(skip: int = 0, limit: int = 100, task_type: str = None, sort: str = "latest", db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    tasks = crud.get_favorites_sorted(db, user_id=current_user.id, skip=skip, limit=limit, task_type=task_type, sort=sort)
    return tasks

@app.get("/tasks/community/public", response_model=List[schemas.Task])
def read_community_tasks_public(skip: int = 0, limit: int = 40, sort: str = "latest", task_type: str = None, db: Session = Depends(get_db)):
    """Public community preview — no authentication required. Returns tasks without personalized data."""
    limit = min(limit, 40)  # Cap limit for public endpoint
    tasks = crud.get_community_tasks_sorted(db, user_id=None, skip=skip, limit=limit, sort=sort, task_type=task_type)
    
    # Attach reaction counts and comment counts (public, no user-specific data)
    task_ids = [t.id for t in tasks]
    if task_ids:
        reaction_data = crud.get_batch_reaction_summaries(db, task_ids, user_id=None)
        comment_counts = crud.get_batch_comment_counts(db, task_ids)

        # Attach explore vote counts (no user-specific vote status)
        from sqlalchemy import func as _fn
        vote_counts_rows = (
            db.query(models.TaskVote.task_id, _fn.count(models.TaskVote.id))
            .filter(models.TaskVote.task_id.in_(task_ids))
            .group_by(models.TaskVote.task_id)
            .all()
        )
        vote_counts_map = {tid: cnt for tid, cnt in vote_counts_rows}

        for task in tasks:
            rd = reaction_data.get(task.id, {})
            task.reaction_counts = rd.get("counts", {r: 0 for r in crud.REACTION_TYPES})
            task.user_reactions = []
            task.comment_count = comment_counts.get(task.id, 0)
            task.explore_vote_count = vote_counts_map.get(task.id, 0)
            task.has_explore_voted = False
            # Attach masked owner display_name for TaskOwner schema
            if task.owner:
                task.owner.display_name = _mask_username(task.owner.email, task.owner.mobile)

    return tasks

@app.get("/tasks/community/sitemap")
def get_community_sitemap_tasks(after_id: int = 0, limit: int = 2000, db: Session = Depends(get_db)):
    """Lightweight endpoint for sitemap generation. Returns all public task IDs with timestamps."""
    limit = min(limit, 5000)
    tasks = (
        db.query(models.Task.id, models.Task.created_at)
        .filter(
            models.Task.is_public == True,
            models.Task.audit_status == "NORMAL",
            models.Task.status == "COMPLETED",
            models.Task.id > after_id,
        )
        .order_by(models.Task.id.asc())
        .limit(limit)
        .all()
    )
    return [{"id": t.id, "created_at": t.created_at.isoformat() if t.created_at else None} for t in tasks]

@app.get("/tasks/community", response_model=List[schemas.Task])
def read_community_tasks(skip: int = 0, limit: int = 100, sort: str = "latest", task_type: str = None, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    tasks = crud.get_community_tasks_sorted(db, user_id=current_user.id, skip=skip, limit=limit, sort=sort, task_type=task_type)
    
    # Attach reaction counts and comment counts
    task_ids = [t.id for t in tasks]
    if task_ids:
        reaction_data = crud.get_batch_reaction_summaries(db, task_ids, current_user.id)
        comment_counts = crud.get_batch_comment_counts(db, task_ids)

        # Attach explore vote data
        from sqlalchemy import func as _fn
        vote_counts_rows = (
            db.query(models.TaskVote.task_id, _fn.count(models.TaskVote.id))
            .filter(models.TaskVote.task_id.in_(task_ids))
            .group_by(models.TaskVote.task_id)
            .all()
        )
        vote_counts_map = {tid: cnt for tid, cnt in vote_counts_rows}
        user_voted_rows = (
            db.query(models.TaskVote.task_id)
            .filter(models.TaskVote.task_id.in_(task_ids), models.TaskVote.user_id == current_user.id)
            .all()
        )
        user_voted_set = {row[0] for row in user_voted_rows}

        for task in tasks:
            rd = reaction_data.get(task.id, {})
            task.reaction_counts = rd.get("counts", {r: 0 for r in crud.REACTION_TYPES})
            task.user_reactions = rd.get("user_reactions", [])
            task.comment_count = comment_counts.get(task.id, 0)
            task.explore_vote_count = vote_counts_map.get(task.id, 0)
            task.has_explore_voted = task.id in user_voted_set
            # Attach masked owner display_name for TaskOwner schema
            if task.owner:
                task.owner.display_name = _mask_username(task.owner.email, task.owner.mobile)

    return tasks

@app.get("/tasks/{task_id}", response_model=schemas.Task)
def read_task(task_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    task = crud.get_task(db, task_id=task_id, user_id=current_user.id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    # Allow viewing: own tasks OR public tasks
    if task.user_id != current_user.id and not task.is_public:
        raise HTTPException(status_code=403, detail="Not authorized to view this task")
    
    # Attach reaction counts and comment count for detail view
    reaction_data = crud.get_batch_reaction_summaries(db, [task.id], current_user.id)
    rd = reaction_data.get(task.id, {})
    task.reaction_counts = rd.get("counts", {r: 0 for r in crud.REACTION_TYPES})
    task.user_reactions = rd.get("user_reactions", [])
    comment_counts = crud.get_batch_comment_counts(db, [task.id])
    task.comment_count = comment_counts.get(task.id, 0)
    
    return task

@app.post("/tasks/{task_id}/favorite")
def toggle_favorite(task_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    is_favorited = crud.toggle_favorite(db, user_id=current_user.id, task_id=task_id)
    return {"is_favorited": is_favorited}

@app.post("/tasks/{task_id}/share")
def toggle_share(task_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    is_public = crud.toggle_share(db, user_id=current_user.id, task_id=task_id)
    if is_public is None:
        raise HTTPException(status_code=404, detail="Task not found or not authorized")
    # Daily task: share progress
    if is_public:
        daily_task.increment_progress(db, current_user.id, "share")
        db.commit()
    return {"is_public": is_public}

# ── External Share Endpoints ──

class ExternalShareRequest(BaseModel):
    platform: str  # twitter, facebook, whatsapp, telegram, reddit, copy_link, native_share

VALID_SHARE_PLATFORMS = {"twitter", "facebook", "whatsapp", "telegram", "reddit", "copy_link", "native_share"}

@app.post("/tasks/{task_id}/external-share")
def record_external_share(
    task_id: int,
    req: ExternalShareRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Record an external share and increment daily task progress."""
    # Validate feature is enabled
    if not crud.get_site_config_int(db, "external_share_enabled", 0):
        raise HTTPException(status_code=403, detail="External sharing is currently disabled")

    if req.platform not in VALID_SHARE_PLATFORMS:
        raise HTTPException(status_code=400, detail="Invalid platform")

    # Validate task exists, is completed, is public, and belongs to user
    task = db.query(models.Task).filter(
        models.Task.id == task_id,
        models.Task.status == "COMPLETED",
    ).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    # Dedup: same user + same task + same platform only counts once per day
    today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    already_shared = db.query(models.ExternalShare).filter(
        models.ExternalShare.user_id == current_user.id,
        models.ExternalShare.task_id == task_id,
        models.ExternalShare.platform == req.platform,
        models.ExternalShare.created_at >= today_start,
    ).first()

    # Always record the share attempt for analytics
    share = models.ExternalShare(
        user_id=current_user.id,
        task_id=task_id,
        platform=req.platform,
    )
    db.add(share)

    # Check if daily task external_share has already been fully claimed today
    today_date = datetime.utcnow().date()
    daily_limit = crud.get_site_config_int(db, "daily_task_external_share_limit", 1)
    progress = db.query(models.DailyTaskProgress).filter(
        models.DailyTaskProgress.user_id == current_user.id,
        models.DailyTaskProgress.task_date == today_date,
        models.DailyTaskProgress.task_type == "external_share",
    ).first()
    daily_limit_reached = progress and progress.claimed_count >= daily_limit

    # Only increment daily task progress if new combo AND daily limit not yet fully claimed
    progress_updated = False
    if not already_shared and not daily_limit_reached:
        daily_task.increment_progress(db, current_user.id, "external_share")
        progress_updated = True

    db.commit()

    return {
        "status": "ok",
        "progress_updated": progress_updated,
        "duplicate": bool(already_shared),
        "daily_limit_reached": daily_limit_reached,
    }


@app.get("/share/{task_id}")
def get_shared_task(
    task_id: int,
    db: Session = Depends(get_db),
):
    """Public endpoint: get task data for share landing page (no auth required)."""
    task = db.query(models.Task).filter(
        models.Task.id == task_id,
        models.Task.audit_status == "NORMAL",
        models.Task.status == "COMPLETED",
    ).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found or not available")

    # Get owner info (limited)
    owner = db.query(models.User).filter(models.User.id == task.user_id).first()
    owner_name = None
    if owner:
        if owner.email:
            parts = owner.email.split("@")
            owner_name = parts[0][:3] + "***"
        elif owner.mobile:
            owner_name = owner.mobile[:3] + "***"

    return {
        "id": task.id,
        "type": task.type.upper() if task.type else task.type,
        "prompt": task.prompt,
        "input_image_url": task.input_image_url,
        "output_url": task.output_url,
        "reference_image_url": task.reference_image_url,
        "first_frame_url": task.first_frame_url,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "owner_name": owner_name,
    }

@app.delete("/tasks/{task_id}")
def delete_task(task_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    success = crud.delete_task(db, task_id=task_id, user_id=current_user.id)
    if not success:
        raise HTTPException(status_code=404, detail="Task not found or not authorized")
    return {"message": "Task deleted"}


# ============================================================
# User Posts (UGC) Endpoints
# ============================================================

@app.post("/posts", response_model=schemas.PostOut)
def create_post(
    data: schemas.PostCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Create a new user post (text, images, or video)."""
    # Validate: must have text or media
    has_text = data.text_content and data.text_content.strip()
    has_media = bool(data.media_urls)
    if not has_text and not has_media:
        raise HTTPException(status_code=400, detail="Post must contain text or media")

    # Validate media
    if data.media_type == "IMAGE" and len(data.media_urls) > 4:
        raise HTTPException(status_code=400, detail="Maximum 4 images per post")
    if data.media_type == "VIDEO" and len(data.media_urls) > 1:
        raise HTTPException(status_code=400, detail="Maximum 1 video per post")
    if data.media_urls and not data.media_type:
        raise HTTPException(status_code=400, detail="media_type required when media_urls provided")

    thumbnail = None
    if data.thumbnail_url:
        thumbnail = data.thumbnail_url
    elif data.media_type == 'IMAGE' and data.media_urls:
        thumbnail = data.media_urls[0]

    post = crud.create_post(
        db,
        user_id=current_user.id,
        text_content=data.text_content.strip() if data.text_content else None,
        media_type=data.media_type,
        media_urls=data.media_urls,
        media_s3_keys=data.media_s3_keys,
        thumbnail_url=thumbnail,
    )

    # Build response without cross-session ORM assignment
    # (current_user is from auth session, post is from endpoint session)
    return schemas.PostOut(
        id=post.id,
        user_id=post.user_id,
        text_content=post.text_content,
        media_type=post.media_type,
        media_urls=post.media_urls or [],
        thumbnail_url=post.thumbnail_url,
        status=post.status,
        like_count=post.like_count or 0,
        comment_count=post.comment_count or 0,
        share_count=post.share_count or 0,
        created_at=post.created_at,
        owner=schemas.PostOwner(
            id=current_user.id,
            display_name=_mask_username(current_user.email, current_user.mobile),
            avatar_url=getattr(current_user, 'avatar_url', None),
            is_vip=current_user.is_vip or 0,
        ),
        reaction_counts={r: 0 for r in crud.POST_REACTION_TYPES},
        user_reactions=[],
    )


def _attach_post_feed_data(posts, db, user_id=None):
    """Attach reaction/comment data to a list of posts (shared by auth & public endpoints)."""
    post_ids = [p.id for p in posts]
    if not post_ids:
        return

    reaction_data = crud.get_batch_post_reaction_summaries(db, post_ids, user_id)
    comment_counts = crud.get_batch_post_comment_counts(db, post_ids)

    # Batch-check follow status for all post owners (only when authenticated)
    owner_ids = list({p.user_id for p in posts if p.user_id and p.user_id != user_id})
    follow_map = crud.batch_check_following(db, user_id, owner_ids) if user_id and owner_ids else {}

    for post in posts:
        rd = reaction_data.get(post.id, {})
        post.reaction_counts = rd.get("counts", {r: 0 for r in crud.POST_REACTION_TYPES})
        post.user_reactions = rd.get("user_reactions", [])
        post.comment_count = comment_counts.get(post.id, 0)
        if post.owner:
            post.owner.display_name = _mask_username(post.owner.email, post.owner.mobile)
            if user_id and post.owner.id != user_id:
                post.owner.is_following = follow_map.get(post.owner.id, False)


@app.get("/posts/feed/public", response_model=List[schemas.PostOut])
def read_posts_feed_public(
    skip: int = 0, limit: int = 30, sort: str = "latest", media_filter: str = None,
    db: Session = Depends(get_db),
):
    """Public posts feed — no authentication required."""
    limit = min(limit, 40)
    posts = crud.get_posts_feed(db, user_id=None, skip=skip, limit=limit, sort=sort, media_filter=media_filter)
    _attach_post_feed_data(posts, db, user_id=None)
    return posts


@app.get("/posts/feed", response_model=List[schemas.PostOut])
def read_posts_feed(
    skip: int = 0, limit: int = 30, sort: str = "latest", media_filter: str = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Authenticated posts feed with personalized reaction data."""
    limit = min(limit, 100)
    posts = crud.get_posts_feed(db, user_id=current_user.id, skip=skip, limit=limit, sort=sort, media_filter=media_filter)
    _attach_post_feed_data(posts, db, user_id=current_user.id)
    return posts


@app.get("/posts/{post_id}", response_model=schemas.PostOut)
def read_post(
    post_id: int,
    db: Session = Depends(get_db),
    current_user: Optional[models.User] = Depends(auth.get_current_user_optional),
):
    """Get a single post detail."""
    from sqlalchemy.orm import joinedload
    post = db.query(models.Post).options(
        joinedload(models.Post.owner)
    ).filter(models.Post.id == post_id).first()

    if not post or post.status == "DELETED":
        raise HTTPException(status_code=404, detail="Post not found")
    if post.audit_status == "BANNED":
        raise HTTPException(status_code=404, detail="Post not found")

    user_id = current_user.id if current_user else None
    _attach_post_feed_data([post], db, user_id=user_id)
    return post


@app.delete("/posts/{post_id}")
def delete_post_endpoint(
    post_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Delete own post (soft delete)."""
    success = crud.delete_post(db, post_id=post_id, user_id=current_user.id)
    if not success:
        raise HTTPException(status_code=404, detail="Post not found or not authorized")
    return {"message": "Post deleted"}


@app.post("/posts/{post_id}/reactions")
def toggle_post_reaction(
    post_id: int,
    body: schemas.ToggleReactionRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Toggle a reaction on a post."""
    # Verify post exists
    post = db.query(models.Post).filter(models.Post.id == post_id, models.Post.status == "PUBLISHED").first()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")

    action, counts, user_reactions = crud.toggle_post_reaction(db, post_id, current_user.id, body.reaction.value)
    return {"action": action, "reaction": body.reaction.value, "counts": counts, "user_reactions": user_reactions}


@app.get("/posts/{post_id}/comments", response_model=schemas.PostCommentListResponse)
def get_post_comments(
    post_id: int, skip: int = 0, limit: int = 10,
    db: Session = Depends(get_db),
    current_user: Optional[models.User] = Depends(auth.get_current_user_optional),
):
    """Get paginated comments for a post."""
    post = db.query(models.Post).filter(models.Post.id == post_id, models.Post.status == "PUBLISHED").first()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")

    comments, total, has_more = crud.get_post_comments(db, post_id, skip, limit)

    # Build response with masked usernames and is_op flag
    def _comment_to_dict(c, post_owner_id):
        user_data = None
        if c.user:
            user_data = {
                "id": c.user.id,
                "mobile": None,
                "email": _mask_username(c.user.email, c.user.mobile),
                "avatar_url": c.user.avatar_url,
            }
        return {
            "id": c.id,
            "post_id": c.post_id,
            "user_id": c.user_id,
            "parent_id": c.parent_id,
            "content": c.content,
            "created_at": c.created_at,
            "user": user_data,
            "is_op": c.user_id == post_owner_id,
            "replies": [_comment_to_dict(r, post_owner_id) for r in (c.replies or [])],
        }

    items = [_comment_to_dict(c, post.user_id) for c in comments]
    return {"items": items, "total": total, "has_more": has_more}


@app.post("/posts/{post_id}/comments", response_model=schemas.PostCommentOut)
def create_post_comment(
    post_id: int,
    body: schemas.CommentCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Create a comment on a post."""
    post = db.query(models.Post).filter(models.Post.id == post_id, models.Post.status == "PUBLISHED").first()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")

    # Validate parent_id if provided
    if body.parent_id:
        parent = db.query(models.PostComment).filter(
            models.PostComment.id == body.parent_id,
            models.PostComment.post_id == post_id,
        ).first()
        if not parent:
            raise HTTPException(status_code=400, detail="Parent comment not found")
        if parent.parent_id is not None:
            raise HTTPException(status_code=400, detail="Cannot reply to a reply (max 2 levels)")

    comment = crud.create_post_comment(db, post_id, current_user.id, body.content, body.parent_id)

    return {
        "id": comment.id,
        "post_id": comment.post_id,
        "user_id": comment.user_id,
        "parent_id": comment.parent_id,
        "content": comment.content,
        "created_at": comment.created_at,
        "user": {
            "id": current_user.id,
            "mobile": None,
            "email": _mask_username(current_user.email, current_user.mobile),
            "avatar_url": current_user.avatar_url,
        },
        "is_op": comment.user_id == post.user_id,
        "replies": [],
    }


@app.delete("/post-comments/{comment_id}")
def delete_post_comment_endpoint(
    comment_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Delete own comment on a post."""
    success = crud.delete_post_comment(db, comment_id, current_user.id)
    if not success:
        raise HTTPException(status_code=404, detail="Comment not found or not authorized")
    return {"message": "Comment deleted"}


@app.delete("/users/me")
def delete_account(db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    success, error = crud.delete_user_account(db, user_id=current_user.id)
    if not success:
        status = 404 if error == "User not found" else 500
        raise HTTPException(status_code=status, detail=error)
    return {"message": "Account deleted"}

@app.post("/pay/mock")
def mock_payment(payment: schemas.PaymentRequest, db: Session = Depends(get_db)):
    user = crud.process_payment(db, payment.user_id, payment.amount, payment.product_type)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return {"status": "success", "new_balance": user.balance, "is_vip": user.is_vip}

# --- Intro (first-month discount) subscription endpoints ---

@app.get("/pay/intro-eligibility")
def get_intro_eligibility(
    current_user: Optional[models.User] = Depends(auth.get_current_user_optional),
    db: Session = Depends(database.get_db),
):
    """Return per-tier first-month intro discount eligibility for the current user."""
    used_set: set = set()
    if current_user:
        used_set = crud.get_used_intro_levels(db, current_user.id)

    result = {}
    level_keys = {1: "silver", 2: "gold", 3: "platinum"}
    for level, key in level_keys.items():
        result[key] = {
            "eligible": level not in used_set,
            "intro_price": crud.INTRO_PRICES[level],
            "regular_price": crud.REGULAR_PRICES[level],
        }
    return result


@app.get("/pay/subscription-plan-id")
def get_subscription_plan_id(
    level: int,
    skip_intro: bool = False,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Return the correct PayPal Plan ID (intro or regular) for the given VIP level."""
    if level not in (1, 2, 3):
        raise HTTPException(status_code=400, detail="Invalid VIP level")

    # ── 防止重复订阅同一等级 ──
    if (current_user.is_vip == level
            and current_user.subscription_end_date
            and current_user.subscription_end_date > datetime.utcnow()):
        raise HTTPException(
            status_code=400,
            detail="You already have an active subscription at this tier.",
        )

    used_set = crud.get_used_intro_levels(db, current_user.id)

    if not skip_intro and level not in used_set and crud.INTRO_PLAN_MAPPING.get(level):
        return {"plan_id": crud.INTRO_PLAN_MAPPING[level], "is_intro": True, "price": crud.INTRO_PRICES[level]}
    else:
        return {"plan_id": crud.REGULAR_PLAN_MAPPING[level], "is_intro": False, "price": crud.REGULAR_PRICES[level]}

# --- End intro subscription endpoints ---

@app.post("/pay/confirm-subscription")
def confirm_subscription(
    sub_data: schemas.SubscriptionConfirm,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user)
):
    # 1. Verify subscription with PayPal
    sub_details = paypal_utils.verify_subscription(sub_data.subscription_id)
    sub_status = sub_details.get("status")
    
    # 2. Only ACTIVE means first payment completed; APPROVED means not yet paid
    if sub_status not in ["ACTIVE", "APPROVED"]:
        raise HTTPException(status_code=400, detail=f"Subscription status is {sub_status}")
        
    # 3. Extract plan info
    plan_id = sub_details.get("plan_id", "unknown")
    
    # Extract Next Billing Time
    next_billing = None
    billing_info = sub_details.get("billing_info", {})
    next_billing_time_str = billing_info.get("next_billing_time")
    if next_billing_time_str:
        try:
            dt_str = next_billing_time_str.rstrip('Z')
            next_billing = datetime.fromisoformat(dt_str)
        except Exception as e:
            print(f"Error parsing next_billing_time: {e}")

    # 4. Verify actual payment completion via transaction history
    #    billing_info.last_payment can report an amount even when the transaction is PENDING,
    #    so we MUST check the transaction list for a COMPLETED entry.
    payment_verified = False
    if sub_status == "ACTIVE":
        txns = paypal_utils.get_subscription_transactions(sub_data.subscription_id)
        completed_txns = [t for t in txns if t["status"] == "COMPLETED"]
        if completed_txns:
            payment_verified = True
            last_tx = completed_txns[0]
            print(f"Payment verified via transaction history: ${last_tx['amount_value']} (tx: {last_tx['id']})")
        else:
            # ACTIVE but no COMPLETED transaction — payment is still pending
            print(f"WARNING: Subscription {sub_data.subscription_id} is ACTIVE but has NO completed transactions. "
                  f"Transactions: {txns}. Treating as payment pending.", flush=True)

    # Determine the effective status to store: only ACTIVE if payment is truly completed
    effective_status = sub_status if (sub_status != "ACTIVE" or payment_verified) else "APPROVED"

    # 5. Update user subscription status
    crud.update_user_subscription(
        db, 
        user_id=current_user.id, 
        subscription_id=sub_data.subscription_id,
        plan_id=plan_id,
        status=effective_status,
        expiry_date=next_billing
    )
    
    # 5.5 Record intro discount usage if this is an intro plan
    intro_vip_level = crud.INTRO_PLAN_ID_TO_LEVEL.get(plan_id)
    if intro_vip_level:
        # Server-side validation: reject if user already used intro for this tier
        used_set = crud.get_used_intro_levels(db, current_user.id)
        if intro_vip_level in used_set:
            raise HTTPException(status_code=400, detail="Intro discount already used for this tier")
        crud.record_intro_usage(db, current_user.id, intro_vip_level, sub_data.subscription_id)
        db.commit()

    # 6. Only grant VIP + credits when payment is truly completed
    credits_granted = False
    plan_name = crud.get_plan_name_from_plan_id(plan_id)
    bundle_bonus_granted = 0
    
    if payment_verified and plan_name:
        # Use subscription_id as idempotency base — same key used by webhook
        idem_key = f"sub_{sub_data.subscription_id}_{datetime.utcnow().strftime('%Y-%m')}"
        granted = crud.grant_subscription_credits(db, current_user, plan_name, idempotency_key=idem_key)
        if granted:
            # Grant subscription welcome spins (first time only)
            try:
                vip_level = crud.get_vip_level_from_plan(plan_id)
                welcome_spins = spin.SUBSCRIPTION_WELCOME_SPINS.get(vip_level, 0)
                if welcome_spins > 0:
                    spin.grant_welcome_spins(db, current_user.id, welcome_spins)
            except Exception as e:
                print(f"Failed to grant subscription welcome spins: {e}")

            # Grant bundle bonus credits if requested
            if sub_data.bundle:
                vip_level_for_bundle = crud.get_vip_level_from_plan(plan_id)
                if vip_level_for_bundle:
                    bundle_bonus_granted = _grant_bundle_bonus(
                        db, current_user, vip_level_for_bundle, "PAYPAL", sub_data.subscription_id
                    )

            db.commit()
            credits_granted = True
    elif not payment_verified and sub_status in ["ACTIVE", "APPROVED"]:
        print(f"Payment not yet verified for subscription {sub_data.subscription_id}, VIP + credits deferred to webhook")
    
    # Return payment_pending flag so the frontend can inform the user
    return {
        "status": "success", 
        "subscription_status": sub_status,
        "credits_granted": credits_granted,
        "payment_pending": not payment_verified,
        "bundle_bonus": bundle_bonus_granted,
    }

# ── Stripe subscription ──────────────────────────────────────────────

@app.post("/pay/create-stripe-subscription")
def create_stripe_subscription(
    body: schemas.StripeSubscriptionRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user)
):
    """创建 Stripe 订阅 Checkout Session（含首月折扣检查）"""
    if body.vip_level not in (1, 2, 3):
        raise HTTPException(status_code=400, detail="Invalid VIP level")

    # ── 防止重复订阅同一等级 ──
    if (current_user.is_vip == body.vip_level
            and current_user.subscription_end_date
            and current_user.subscription_end_date > datetime.utcnow()):
        raise HTTPException(
            status_code=400,
            detail="You already have an active subscription at this tier. "
                   "Please upgrade to a higher tier or wait until your current subscription expires.",
        )

    price_id = STRIPE_PRICE_MAP.get(body.vip_level)
    if not price_id:
        raise HTTPException(status_code=500, detail="Stripe price not configured for this level")

    customer_id = stripe_utils.get_or_create_customer(current_user)

    # 首月折扣检查（与 PayPal 的 /pay/subscription-plan-id 逻辑一致）
    coupon_id = None
    used_set = crud.get_used_intro_levels(db, current_user.id)
    if body.vip_level not in used_set and STRIPE_INTRO_COUPON_MAP.get(body.vip_level):
        coupon_id = STRIPE_INTRO_COUPON_MAP[body.vip_level]

    # Build metadata
    meta = {
        "user_id": str(current_user.id),
        "vip_level": str(body.vip_level),
        "is_intro": "true" if coupon_id else "false",
    }
    if body.bundle:
        bonus = _get_bundle_bonus(db, body.vip_level)
        meta["bundle"] = "true"
        meta["bonus_credits"] = str(bonus)

    session = stripe_utils.create_checkout_session_subscription(
        customer_id=customer_id,
        price_id=price_id,
        metadata=meta,
        success_url=f"{_get_origin(request)}/pricing?subscription=success&session_id={{CHECKOUT_SESSION_ID}}",
        cancel_url=f"{_get_origin(request)}/pricing?subscription=cancel",
        coupon_id=coupon_id,
        receipt_email=current_user.email,
    )

    return {
        "session_id": session["session_id"],
        "checkout_url": session["url"],
        "is_intro": coupon_id is not None,
    }

# ── Bundle system helpers ────────────────────────────────────────────

BUNDLE_BONUS_MAP = {1: "bundle_silver_bonus_credits", 2: "bundle_gold_bonus_credits", 3: "bundle_platinum_bonus_credits"}
BUNDLE_NAMES = {1: "Starter Bundle", 2: "Creator Bundle", 3: "Pro Bundle"}
CREDIT_PACK_VALUES = {1: 8.00, 2: 15.00, 3: 30.00}  # 100 credits = $1

def _get_bundle_bonus(db: Session, vip_level: int) -> int:
    """Return bonus credits for a bundle at the given VIP level."""
    key = BUNDLE_BONUS_MAP.get(vip_level)
    if not key:
        return 0
    return int(crud.get_site_config(db, key, "0"))

def _user_bundle_count(db: Session, user_id: int, level: int) -> int:
    """Count how many times a user has purchased bundles at a specific level."""
    return db.query(models.UserBundlePurchase).filter(
        models.UserBundlePurchase.user_id == user_id,
        models.UserBundlePurchase.bundle_level == level,
    ).count()

def _grant_bundle_bonus(db: Session, user: models.User, vip_level: int, provider: str, external_id: str):
    """Grant bundle bonus credits and record the purchase. Returns bonus amount or 0 if ineligible."""
    bundle_enabled = crud.get_site_config(db, "bundle_enabled", "0")
    if bundle_enabled != "1":
        return 0
    max_per_user = int(crud.get_site_config(db, "bundle_max_per_user", "1"))
    count = _user_bundle_count(db, user.id, vip_level)
    if count >= max_per_user:
        return 0
    bonus = _get_bundle_bonus(db, vip_level)
    if bonus <= 0:
        return 0
    # Grant credits
    bundle_name = BUNDLE_NAMES.get(vip_level, "Bundle")
    plan_name = {1: "Silver", 2: "Gold", 3: "Platinum"}.get(vip_level, "Unknown")
    crud.add_credit_transaction(
        db, user.id, bonus, "BUNDLE_BONUS",
        f"Bundle bonus: {plan_name} subscription + {bonus} credits"
    )
    # Record purchase
    record = models.UserBundlePurchase(
        user_id=user.id,
        bundle_level=vip_level,
        bonus_credits=bonus,
        provider=provider,
        external_id=external_id,
    )
    db.add(record)
    return bonus


@app.get("/bundles/available")
def get_available_bundles(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user)
):
    """Return available bundle deals for the current user."""
    bundle_enabled = crud.get_site_config(db, "bundle_enabled", "0") == "1"
    max_per_user = int(crud.get_site_config(db, "bundle_max_per_user", "1"))
    vip_active = current_user.is_vip and current_user.subscription_end_date and current_user.subscription_end_date > datetime.utcnow()
    effective_vip = current_user.is_vip if vip_active else 0

    bundles = []
    for level in (1, 2, 3):
        bonus = _get_bundle_bonus(db, level)
        price = {1: 14.99, 2: 29.99, 3: 59.99}[level]
        bonus_value = CREDIT_PACK_VALUES.get(level, 0)
        count = _user_bundle_count(db, current_user.id, level)
        available = bundle_enabled and count < max_per_user
        reason = None
        if not bundle_enabled:
            reason = "Bundles are currently disabled"
        elif count >= max_per_user:
            reason = "Bundle limit reached for this tier"
        bundles.append({
            "level": level,
            "name": BUNDLE_NAMES.get(level, "Bundle"),
            "subscription_name": {1: "Silver", 2: "Gold", 3: "Platinum"}[level],
            "subscription_price": price,
            "bonus_credits": bonus,
            "bonus_value": bonus_value,
            "total_value": round(price + bonus_value, 2),
            "bundle_price": price,
            "savings_pct": round(bonus_value / (price + bonus_value) * 100) if bonus_value else 0,
            "available": available,
            "reason": reason,
            "purchased_count": count,
        })

    return {"bundles": bundles}


@app.post("/pay/webhook")
async def paypal_webhook(request: Request, db: Session = Depends(get_db)):
    # 1. Get headers and raw body
    headers = request.headers
    try:
        raw_body_bytes = await request.body()
        body = await request.json()
    except:
        raise HTTPException(status_code=400, detail="Invalid JSON")
        
    # 2. Verify Signature (Security)
    WEBHOOK_ID = os.getenv("PAYPAL_WEBHOOK_ID")
    if WEBHOOK_ID:
        is_valid = paypal_utils.verify_webhook_signature(headers, body, WEBHOOK_ID)
        if not is_valid:
             print("PayPal Webhook signature verification FAILED — rejecting", flush=True)
             raise HTTPException(status_code=401, detail="Invalid webhook signature")
    
    event_type = body.get("event_type")
    resource = body.get("resource", {})
    sub_id = resource.get("billing_agreement_id") or resource.get("id")
    
    print(f"Received PayPal Webhook: {event_type} for Sub ID: {sub_id}", flush=True)

    if event_type == "BILLING.SUBSCRIPTION.ACTIVATED":
         pass
         
    elif event_type == "PAYMENT.SALE.COMPLETED":
         # resource -> billing_agreement_id is the subscription_id
         custom_id = resource.get("custom") or resource.get("custom_id")
         
         # Extract transaction details
         amount_obj = resource.get("amount", {})
         amount_value = float(amount_obj.get("total", "0.00"))
         currency_code = amount_obj.get("currency", "USD")
         transaction_id = resource.get("id") # The Payment ID

         if sub_id:
             try:
                 user = crud.renew_user_subscription_via_webhook(
                     db, 
                     sub_id, 
                     transaction_id=transaction_id, 
                     amount=amount_value, 
                     currency=currency_code
                 )
                 
                 # Grant subscription credits (with idempotency — same key format as confirm endpoint)
                 if user and not user.is_banned:
                     plan_name = crud.get_plan_name_from_plan_id(user.subscription_plan_id)
                     if plan_name:
                         # Use subscription_id + month as key to match confirm_subscription idempotency
                         idem_key = f"sub_{sub_id}_{datetime.utcnow().strftime('%Y-%m')}"
                         granted = crud.grant_subscription_credits(db, user, plan_name, idempotency_key=idem_key)
                         if granted:
                             # Grant subscription welcome spins (first time only)
                             try:
                                 vip_level = user.is_vip or 0
                                 welcome_spins = spin.SUBSCRIPTION_WELCOME_SPINS.get(vip_level, 0)
                                 if welcome_spins > 0:
                                     spin.grant_welcome_spins(db, user.id, welcome_spins)
                             except Exception as e:
                                 print(f"Webhook: Failed to grant subscription welcome spins: {e}", flush=True)
                     else:
                         print(f"Webhook: Could not resolve plan_name for plan_id={user.subscription_plan_id}", flush=True)

                 # Single atomic commit: Transaction recording + credit grant together
                 db.commit()
                 if user:
                     # Commission: grant cash commission to inviter for PayPal subscription
                     try:
                         commission.grant_commission(
                             db, user.id,
                             purchase_amount_usd=amount_value,
                             order_id=transaction_id,
                             payment_provider="PAYPAL",
                             source_type="SUBSCRIBE",
                         )
                     except Exception as e:
                         print(f"PayPal sub: Commission grant error: {e}", flush=True)
                     print(f"Webhook: Successfully processed renewal for user {user.id} (sub={sub_id})", flush=True)
             except Exception as e:
                 db.rollback()
                 print(f"Webhook: Error processing PAYMENT.SALE.COMPLETED for sub {sub_id}: {e}", flush=True)
             
             if not user and custom_id:
                 try:
                     user_id = int(custom_id)
                     user = crud.get_user(db, user_id)
                     if user:
                         print(f"Linking user {user_id} to sub {sub_id} via Webhook Fallback")
                         # Resolve actual plan_id from PayPal instead of using hardcoded placeholder
                         fallback_plan_id = "unknown_wh"
                         try:
                             sub_details = paypal_utils.verify_subscription(sub_id)
                             resolved = sub_details.get("plan_id")
                             if resolved:
                                 fallback_plan_id = resolved
                                 print(f"Webhook Fallback: Resolved plan_id={resolved} from PayPal", flush=True)
                         except Exception:
                             pass
                         crud.update_user_subscription(db, user.id, sub_id, plan_id=fallback_plan_id, status="ACTIVE")
                         
                         # Also record the transaction and sync expiry
                         crud.renew_user_subscription_via_webhook(
                             db, 
                             sub_id, 
                             transaction_id=transaction_id, 
                             amount=amount_value, 
                             currency=currency_code
                         )
                         db.commit()
                 except Exception as e:
                     db.rollback()
                     print(f"Failed to process custom_id fallback: {e}", flush=True)
             
    elif event_type in ["BILLING.SUBSCRIPTION.CANCELLED", "BILLING.SUBSCRIPTION.EXPIRED"]:
         if event_type == "BILLING.SUBSCRIPTION.EXPIRED":
             user = crud.get_user_by_subscription_id(db, sub_id)
             if user:
                 print(f"Subscription {sub_id} expired. Removing VIP.")
                 user.is_vip = 0
                 db.commit()
         else:
             crud.cancel_user_subscription_via_webhook(db, sub_id)
         
    elif event_type == "BILLING.SUBSCRIPTION.SUSPENDED":
         user = crud.get_user_by_subscription_id(db, sub_id)
         if user:
             print(f"Subscription {sub_id} suspended. Removing VIP.")
             user.is_vip = 0
             db.commit()

    elif event_type == "BILLING.SUBSCRIPTION.RE-ACTIVATED":
         user = crud.get_user_by_subscription_id(db, sub_id)
         if user:
             print(f"Subscription {sub_id} re-activated. Restoring VIP.")
             # Resolve VIP level from stored plan_id, or query PayPal if missing
             if user.subscription_plan_id:
                 user.is_vip = crud.get_vip_level_from_plan(user.subscription_plan_id)
             else:
                 try:
                     sub_details = paypal_utils.verify_subscription(sub_id)
                     resolved_plan = sub_details.get("plan_id")
                     if resolved_plan:
                         user.subscription_plan_id = resolved_plan
                         user.is_vip = crud.get_vip_level_from_plan(resolved_plan)
                         print(f"RE-ACTIVATED: Resolved plan_id={resolved_plan} from PayPal", flush=True)
                     else:
                         print(f"WARNING: Cannot determine VIP level for re-activated sub {sub_id}, keeping is_vip={user.is_vip}", flush=True)
                 except Exception as e:
                     print(f"WARNING: Failed to resolve plan for re-activated sub {sub_id}: {e}", flush=True)
             db.commit()

    elif event_type == "PAYMENT.SALE.DENIED":
         # Payment ultimately denied after all retries — suspend VIP
         user = crud.get_user_by_subscription_id(db, sub_id)
         if user:
             print(f"PAYMENT.SALE.DENIED: Suspending VIP for user {user.id} (sub={sub_id})", flush=True)
             user.is_vip = 0
             db.commit()
             # Notify the user
             crud.create_notification(
                 db, user.id, "payment",
                 "Payment Failed — Subscription Suspended",
                 body="Your recurring payment was denied. Please update your PayPal payment method or contact support to restore your VIP membership.",
             )
         else:
             print(f"PAYMENT.SALE.DENIED: No user found for sub {sub_id}", flush=True)

    elif event_type == "BILLING.SUBSCRIPTION.PAYMENT.FAILED":
         # Payment attempt failed — PayPal will retry. Notify user proactively.
         user = crud.get_user_by_subscription_id(db, sub_id)
         if user:
             print(f"BILLING.SUBSCRIPTION.PAYMENT.FAILED: Payment failed for user {user.id} (sub={sub_id}). PayPal will retry.", flush=True)
             crud.create_notification(
                 db, user.id, "payment",
                 "Payment Processing Issue",
                 body="We were unable to process your subscription payment. PayPal will retry automatically. Please ensure your payment method is up to date.",
             )
         else:
             print(f"BILLING.SUBSCRIPTION.PAYMENT.FAILED: No user found for sub {sub_id}", flush=True)

    elif event_type == "PAYMENT.SALE.REFUNDED":
         # Extract refund details
         amount_obj = resource.get("amount", {})
         amount_value = float(amount_obj.get("total", "0.00"))
         currency_code = amount_obj.get("currency", "USD")
         transaction_id = resource.get("id") # Refund Tx ID
         sale_id = resource.get("sale_id") # Original Sale ID
         
         # Note: sub_id might be the Refund ID here if billing_agreement_id is disabled in resource
         crud.process_refund_via_webhook(
             db, 
             sub_id, 
             amount=amount_value, 
             currency=currency_code, 
             transaction_id=transaction_id,
             sale_id=sale_id
         )

         # Commission: revoke commission for the refunded sale
         try:
             if sale_id:
                 commission.revoke_commission(db, sale_id)
         except Exception as e:
             print(f"PayPal refund: Commission revoke error: {e}", flush=True)

    else:
         print(f"PayPal Webhook: Unhandled event_type={event_type}", flush=True)

    return {"status": "received"}


# ── Stripe Webhook ────────────────────────────────────────────────────

@app.post("/pay/stripe-webhook")
async def stripe_webhook(request: Request, db: Session = Depends(get_db)):
    """处理所有 Stripe Webhook 事件"""
    payload = await request.body()
    sig_header = request.headers.get("stripe-signature")

    event = stripe_utils.verify_webhook(payload, sig_header)
    event_type = event["type"]
    data = event["data"]["object"]
    metadata = data.get("metadata", {})

    print(f"Stripe Webhook: {event_type}", flush=True)

    try:
        # ── 一次性支付 / 首次订阅完成 ──
        if event_type == "checkout.session.completed":
            if data["mode"] == "payment":
                pay_type = metadata.get("type")
                if pay_type == "credit":
                    _handle_stripe_credit_purchase(db, data, metadata)
                elif pay_type == "spin":
                    _handle_stripe_spin_purchase(db, data, metadata)
                elif pay_type == "double":
                    _handle_stripe_double_purchase(db, data, metadata)
                elif pay_type == "flash":
                    _handle_stripe_flash_purchase(db, data, metadata)

            elif data["mode"] == "subscription":
                _handle_stripe_subscription_created(db, data, metadata)

        # ── 订阅续费成功（每月自动扣款）──
        elif event_type == "invoice.paid":
            _handle_stripe_subscription_renewal(db, data)

        # ── 订阅取消（用户取消或到期）──
        elif event_type == "customer.subscription.deleted":
            _handle_stripe_subscription_cancelled(db, data)

        # ── 订阅更新（暂停、恢复、升降级等）──
        elif event_type == "customer.subscription.updated":
            _handle_stripe_subscription_updated(db, data)

        # ── 续费失败（扣款失败）──
        elif event_type == "invoice.payment_failed":
            _handle_stripe_payment_failed(db, data)

        # ── 退款 ──
        elif event_type == "charge.refunded":
            _handle_stripe_refund(db, data)

        db.commit()
    except Exception as e:
        db.rollback()
        print(f"Stripe Webhook Error: {e}", flush=True)
        raise

    return {"status": "ok"}


# ── Stripe Webhook Handlers ──────────────────────────────────────────

def _handle_stripe_credit_purchase(db, session_data, metadata):
    """checkout.session.completed (mode=payment, type=credit) — 发放积分"""
    payment_intent_id = session_data["payment_intent"]
    user_id = int(metadata["user_id"])
    package_id = int(metadata["package_id"])
    credits_amount = int(metadata["credits"])

    # 幂等检查
    existing = db.query(models.CreditTransaction).filter(
        models.CreditTransaction.related_order_id == payment_intent_id
    ).first()
    if existing:
        return

    # 查询包名（使描述格式与 PayPal 一致，确保 has_user_used_first_purchase 检测正常）
    pkg = crud.get_credit_package_by_id(db, package_id)
    pkg_name = pkg.name if pkg else "Credit Pack"

    # 发放积分（描述格式与 PayPal capture 保持一致）
    crud.add_credit_transaction(
        db, user_id, credits_amount, "PURCHASE",
        description=f"Purchased {pkg_name} ({credits_amount} credits)",
        related_order_id=payment_intent_id,
    )

    # 使用 Stripe 实际收款金额（权威数据）
    actual_paid = session_data.get("amount_total", 0) / 100

    # 验证折扣是否正确应用
    expected_price = metadata.get("final_price")
    if expected_price:
        expected_price = float(expected_price)
        if abs(actual_paid - expected_price) > 0.01:
            print(f"WARNING: Stripe credit purchase amount mismatch for user {user_id}: "
                  f"stripe_amount=${actual_paid}, expected=${expected_price} "
                  f"(vip_level={metadata.get('vip_level')}, original=${metadata.get('original_price')})",
                  flush=True)

    tx = models.Transaction(
        user_id=user_id,
        amount=actual_paid,
        currency="USD",
        status="COMPLETED",
        provider="STRIPE",
        external_id=payment_intent_id,
        product_type="CREDIT",
    )
    db.add(tx)

    # 首购推荐奖励（与 PayPal capture 一致）
    try:
        crud.grant_referral_first_purchase_bonus(db, user_id)
    except Exception as e:
        print(f"Stripe: Referral first purchase bonus error: {e}", flush=True)

    # Commission: grant cash commission to inviter
    try:
        commission.grant_commission(
            db, user_id,
            purchase_amount_usd=actual_paid,
            order_id=payment_intent_id,
            payment_provider="STRIPE",
            source_type="PURCHASE",
        )
    except Exception as e:
        print(f"Stripe: Commission grant error: {e}", flush=True)


def _handle_stripe_spin_purchase(db, session_data, metadata):
    """checkout.session.completed (mode=payment, type=spin) — 发放转盘次数"""
    payment_intent_id = session_data["payment_intent"]
    user_id = int(metadata["user_id"])
    package_type = metadata["package_type"]
    quantity = int(metadata["quantity"])

    # 幂等检查
    existing = db.query(models.SpinPurchase).filter(
        models.SpinPurchase.stripe_payment_intent_id == payment_intent_id
    ).first()
    if existing:
        return

    amount = session_data.get("amount_total", 0) / 100

    purchase_record = models.SpinPurchase(
        user_id=user_id,
        package_type=package_type,
        quantity=quantity,
        amount_usd=amount,
        provider="STRIPE",
        stripe_session_id=session_data["id"],
        stripe_payment_intent_id=payment_intent_id,
    )
    db.add(purchase_record)

    tx = models.Transaction(
        user_id=user_id, amount=amount, currency="USD",
        status="COMPLETED", provider="STRIPE",
        external_id=payment_intent_id, product_type="SPIN",
    )
    db.add(tx)

    # 发放转盘次数
    sb = spin._get_or_create_spin_balance(db, user_id)
    sb.purchased_spins += quantity


def _handle_stripe_double_purchase(db, session_data, metadata):
    """checkout.session.completed (mode=payment, type=double) — 发放 base + bonus 积分"""
    payment_intent_id = session_data["payment_intent"]
    user_id = int(metadata["user_id"])
    event_id = int(metadata["event_id"])
    package_id = int(metadata["package_id"])
    base_credits = int(metadata["base_credits"])
    bonus_credits = int(metadata["bonus_credits"])
    multiplier = float(metadata["multiplier"])
    price_usd = float(metadata["price_usd"])

    # 幂等检查
    existing = db.query(models.CreditTransaction).filter(
        models.CreditTransaction.related_order_id == payment_intent_id
    ).first()
    if existing:
        return

    event = db.query(models.PromotionEvent).filter(models.PromotionEvent.id == event_id).first()
    pkg = crud.get_credit_package_by_id(db, package_id)

    # 发放 base 积分
    base_tx = crud.add_credit_transaction(
        db, user_id, base_credits, "PURCHASE",
        description=f"[{event.name}] {pkg.name} base (Stripe)",
        related_order_id=payment_intent_id,
    )
    # 发放 bonus 积分
    if bonus_credits > 0:
        crud.add_credit_transaction(
            db, user_id, bonus_credits, "PURCHASE",
            description=f"[{event.name}] x{multiplier} bonus +{bonus_credits} (Stripe)",
            related_order_id=f"{payment_intent_id}_bonus",
        )

    # 促销日志
    log = models.UserPromotionLog(
        user_id=user_id, event_id=event_id,
        base_credits=base_credits, bonus_credits=bonus_credits,
        total_credits=base_credits + bonus_credits, paid_usd=price_usd,
        package_name=pkg.name, package_identifier=f"pkg_{pkg.id}",
        credit_tx_id=base_tx.id,
        provider="STRIPE", stripe_payment_intent_id=payment_intent_id,
    )
    db.add(log)

    # 更新事件统计
    event.total_participations += 1
    event.total_bonus_credits += bonus_credits
    event.total_revenue_usd += price_usd

    tx = models.Transaction(
        user_id=user_id, amount=price_usd, currency="USD",
        status="COMPLETED", provider="STRIPE",
        external_id=payment_intent_id, product_type="CREDIT",
    )
    db.add(tx)


def _handle_stripe_flash_purchase(db, session_data, metadata):
    """checkout.session.completed (mode=payment, type=flash) — 发放闪购积分"""
    payment_intent_id = session_data["payment_intent"]
    user_id = int(metadata["user_id"])
    event_id = int(metadata["event_id"])
    flash_index = int(metadata["flash_index"])
    credits_amount = int(metadata["credits"])
    flash_price = float(metadata["flash_price"])
    package_name = metadata["package_name"]

    # 幂等检查
    existing = db.query(models.CreditTransaction).filter(
        models.CreditTransaction.related_order_id == payment_intent_id
    ).first()
    if existing:
        return

    event = db.query(models.PromotionEvent).filter(models.PromotionEvent.id == event_id).first()

    credit_tx = crud.add_credit_transaction(
        db, user_id, credits_amount, "PURCHASE",
        description=f"[{event.name}] {package_name} flash sale (Stripe)",
        related_order_id=payment_intent_id,
    )

    log = models.UserPromotionLog(
        user_id=user_id, event_id=event_id,
        base_credits=credits_amount, bonus_credits=0, total_credits=credits_amount,
        paid_usd=flash_price, package_name=package_name,
        package_identifier=f"flash_{flash_index}",
        credit_tx_id=credit_tx.id,
        provider="STRIPE", stripe_payment_intent_id=payment_intent_id,
    )
    db.add(log)

    event.total_participations += 1
    event.total_revenue_usd += flash_price

    tx = models.Transaction(
        user_id=user_id, amount=flash_price, currency="USD",
        status="COMPLETED", provider="STRIPE",
        external_id=payment_intent_id, product_type="CREDIT",
    )
    db.add(tx)


def _handle_stripe_subscription_created(db, session_data, metadata):
    """checkout.session.completed (mode=subscription) — 激活 VIP + 发放首月积分"""
    user_id = int(metadata["user_id"])
    is_intro = metadata.get("is_intro") == "true"
    stripe_sub_id = session_data["subscription"]

    user = crud.get_user(db, user_id)
    if not user:
        return

    # 如果有旧的 PayPal 订阅，先取消
    if user.paypal_subscription_id:
        try:
            paypal_utils.cancel_subscription(
                user.paypal_subscription_id,
                reason="User switched to Stripe"
            )
        except Exception as e:
            print(f"Failed to cancel PayPal sub: {e}", flush=True)
        user.paypal_subscription_id = None
        user.subscription_plan_id = None

    # 如果有旧的 Stripe 订阅（升降级），取消旧的
    if user.stripe_subscription_id and user.stripe_subscription_id != stripe_sub_id:
        try:
            stripe_utils.cancel_subscription(user.stripe_subscription_id)
        except Exception as e:
            print(f"Failed to cancel old Stripe sub: {e}", flush=True)

    # 获取 Stripe 订阅详情（到期时间）
    stripe_sub = stripe_utils.get_subscription(stripe_sub_id)
    # New Stripe API: current_period_end is under items.data[0], fallback to top-level
    period_end = stripe_sub.get("current_period_end")
    if not period_end:
        items_data = stripe_sub.get("items", {}).get("data", [])
        if items_data:
            period_end = items_data[0].get("current_period_end")
    next_billing = datetime.utcfromtimestamp(period_end) if period_end else (datetime.utcnow() + timedelta(days=30))

    # 从 Stripe price_id 获取 VIP 等级（服务端权威数据，不信任客户端 metadata）
    price_id = stripe_sub.get("items", {}).get("data", [{}])[0].get("price", {}).get("id")
    vip_level = _stripe_price_to_vip_level(price_id) if price_id else None
    if not vip_level:
        # Fallback to metadata only if price mapping fails, with warning
        vip_level = int(metadata.get("vip_level", 0))
        print(f"WARNING: Could not resolve VIP from Stripe price {price_id}, falling back to metadata vip_level={vip_level}", flush=True)

    # 更新用户状态
    user.stripe_subscription_id = stripe_sub_id
    user.is_vip = vip_level
    user.subscription_end_date = next_billing
    user.subscription_plan_id = price_id

    # 记录首月折扣使用
    if is_intro:
        used_set = crud.get_used_intro_levels(db, user_id)
        if vip_level not in used_set:
            crud.record_intro_usage(db, user_id, vip_level, f"stripe_{stripe_sub_id}")

    # 发放订阅积分
    plan_name = {1: "Silver", 2: "Gold", 3: "Platinum"}.get(vip_level)
    idem_key = f"stripe_sub_{stripe_sub_id}_{datetime.utcnow().strftime('%Y-%m')}"
    crud.grant_subscription_credits(db, user, plan_name, idempotency_key=idem_key)

    # 发放订阅欢迎转盘次数
    welcome_spins = spin.SUBSCRIPTION_WELCOME_SPINS.get(vip_level, 0)
    if welcome_spins > 0:
        spin.grant_welcome_spins(db, user_id, welcome_spins)

    # 发放 Bundle bonus credits（一次性）
    if metadata.get("bundle") == "true":
        _grant_bundle_bonus(db, user, vip_level, "STRIPE", stripe_sub_id)

    # 记录 Transaction
    amount = session_data.get("amount_total", 0) / 100
    tx = models.Transaction(
        user_id=user_id, amount=amount, currency="USD",
        status="COMPLETED", provider="STRIPE",
        external_id=stripe_sub_id, product_type="SUBSCRIPTION",
    )
    db.add(tx)

    # Commission: grant cash commission to inviter for subscription
    try:
        commission.grant_commission(
            db, user_id,
            purchase_amount_usd=amount,
            order_id=stripe_sub_id,
            payment_provider="STRIPE",
            source_type="SUBSCRIBE",
        )
    except Exception as e:
        print(f"Stripe: Commission grant error (subscription): {e}", flush=True)


def _handle_stripe_subscription_renewal(db, invoice_data):
    """invoice.paid — 每月自动扣款成功后发放续费积分"""
    # 跳过首次 invoice（已在 checkout.session.completed 处理）
    if invoice_data.get("billing_reason") == "subscription_create":
        return

    stripe_sub_id = invoice_data.get("subscription")
    if not stripe_sub_id:
        return

    user = db.query(models.User).filter(
        models.User.stripe_subscription_id == stripe_sub_id
    ).first()
    if not user:
        return

    # 从 invoice line items 获取 price_id 并验证 VIP 等级
    line_items = invoice_data.get("lines", {}).get("data", [])
    if line_items:
        price_id = line_items[0].get("price", {}).get("id")
        if price_id:
            vip_from_price = _stripe_price_to_vip_level(price_id)
            if vip_from_price and vip_from_price != user.is_vip:
                print(f"Stripe renewal: Correcting VIP {user.is_vip} -> {vip_from_price} for user {user.id}", flush=True)
                user.is_vip = vip_from_price

    # 更新到期时间
    period_end = line_items[0].get("period", {}).get("end") if line_items else None
    if period_end:
        user.subscription_end_date = datetime.utcfromtimestamp(period_end)

    # 发放续费积分
    plan_name = {1: "Silver", 2: "Gold", 3: "Platinum"}.get(user.is_vip)
    if plan_name:
        idem_key = f"stripe_sub_{stripe_sub_id}_{datetime.utcnow().strftime('%Y-%m')}"
        crud.grant_subscription_credits(db, user, plan_name, idempotency_key=idem_key)

    # 续费转盘次数
    welcome_spins = spin.SUBSCRIPTION_WELCOME_SPINS.get(user.is_vip, 0)
    if welcome_spins > 0:
        spin.grant_welcome_spins(db, user.id, welcome_spins)

    # 记录续费 Transaction
    amount = invoice_data.get("amount_paid", 0) / 100
    tx = models.Transaction(
        user_id=user.id, amount=amount, currency="USD",
        status="COMPLETED", provider="STRIPE",
        external_id=invoice_data.get("id"),
        product_type="SUBSCRIPTION",
    )
    db.add(tx)

    # Commission: grant cash commission to inviter for subscription renewal
    try:
        commission.grant_commission(
            db, user.id,
            purchase_amount_usd=amount,
            order_id=invoice_data.get("id"),
            payment_provider="STRIPE",
            source_type="SUBSCRIBE",
        )
    except Exception as e:
        print(f"Stripe renewal: Commission grant error: {e}", flush=True)

    print(f"Stripe renewal: user {user.id}, sub {stripe_sub_id}, ${amount}", flush=True)


def _handle_stripe_subscription_cancelled(db, subscription_data):
    """customer.subscription.deleted — 订阅被删除（取消生效或到期）"""
    stripe_sub_id = subscription_data["id"]
    user = db.query(models.User).filter(
        models.User.stripe_subscription_id == stripe_sub_id
    ).first()
    if user:
        print(f"Stripe sub {stripe_sub_id} cancelled/deleted. Removing VIP for user {user.id}", flush=True)
        user.is_vip = 0
        user.stripe_subscription_id = None
        user.subscription_plan_id = None


def _handle_stripe_subscription_updated(db, subscription_data):
    """customer.subscription.updated — 订阅状态更新（暂停/恢复等）"""
    stripe_sub_id = subscription_data["id"]
    sub_status = subscription_data.get("status")

    user = db.query(models.User).filter(
        models.User.stripe_subscription_id == stripe_sub_id
    ).first()
    if not user:
        return

    if sub_status in ("past_due", "unpaid", "paused"):
        print(f"Stripe sub {stripe_sub_id} status={sub_status}. Suspending VIP for user {user.id}", flush=True)
        user.is_vip = 0
    elif sub_status == "active":
        items = subscription_data.get("items", {}).get("data", [])
        if items:
            price_id = items[0].get("price", {}).get("id")
            vip_level = _stripe_price_to_vip_level(price_id)
            if vip_level:
                user.is_vip = vip_level
                print(f"Stripe sub {stripe_sub_id} reactivated. VIP={vip_level} for user {user.id}", flush=True)


def _handle_stripe_payment_failed(db, invoice_data):
    """invoice.payment_failed — 续费扣款失败"""
    stripe_sub_id = invoice_data.get("subscription")
    if not stripe_sub_id:
        return
    user = db.query(models.User).filter(
        models.User.stripe_subscription_id == stripe_sub_id
    ).first()
    if user:
        print(f"Stripe payment failed for sub {stripe_sub_id}, user {user.id}. Awaiting retry.", flush=True)
        # Notify user about payment failure (same as PayPal BILLING.SUBSCRIPTION.PAYMENT.FAILED)
        try:
            crud.create_notification(
                db, user.id, "payment",
                "Payment Processing Issue",
                body="We were unable to process your subscription payment. Stripe will retry automatically. "
                     "Please ensure your payment method is up to date.",
            )
        except Exception as e:
            print(f"Failed to create payment failure notification: {e}", flush=True)
        # If this is a final failure (attempt_count >= 3), suspend VIP
        attempt_count = invoice_data.get("attempt_count", 0)
        if attempt_count >= 3:
            user.is_vip = 0
            print(f"Stripe payment failed {attempt_count} times for user {user.id}. Suspending VIP.", flush=True)
            try:
                crud.create_notification(
                    db, user.id, "payment",
                    "Subscription Suspended — Payment Failed",
                    body="Your subscription payment has failed after multiple attempts. "
                         "Your VIP benefits have been suspended. Please update your payment method.",
                )
            except Exception as e:
                print(f"Failed to create suspension notification: {e}", flush=True)


def _handle_stripe_refund(db, charge_data):
    """charge.refunded — 退款处理（对齐 PayPal process_refund_via_webhook）"""
    payment_intent_id = charge_data.get("payment_intent")
    charge_id = charge_data.get("id")  # charge ID, used as refund external_id
    amount_refunded = charge_data.get("amount_refunded", 0) / 100

    if not payment_intent_id:
        print(f"Stripe refund: no payment_intent in charge data", flush=True)
        return

    # 查找原始交易 — 先按 payment_intent，再按 charge_id
    tx = db.query(models.Transaction).filter(
        models.Transaction.external_id == payment_intent_id,
        models.Transaction.provider == "STRIPE",
    ).first()
    if not tx:
        # 订阅的 external_id 是 stripe_sub_id 或 invoice_id，尝试按 charge metadata 匹配
        tx = db.query(models.Transaction).filter(
            models.Transaction.external_id == charge_id,
            models.Transaction.provider == "STRIPE",
        ).first()

    if tx:
        tx.status = "REFUNDED"

    # 查找用户
    user = None
    if tx and tx.user_id:
        user = crud.get_user(db, tx.user_id)
    if not user:
        # 按 stripe_customer_id 查找
        customer_id = charge_data.get("customer")
        if customer_id:
            user = db.query(models.User).filter(
                models.User.stripe_customer_id == customer_id
            ).first()

    if user:
        # 记录退款 Transaction（负金额）— 幂等检查
        refund_ext_id = f"refund_{charge_id}"
        existing_refund = db.query(models.Transaction).filter(
            models.Transaction.external_id == refund_ext_id,
        ).first()
        if not existing_refund:
            refund_tx = models.Transaction(
                user_id=user.id,
                amount=-abs(amount_refunded),
                currency="USD",
                status="REFUNDED",
                provider="STRIPE",
                external_id=refund_ext_id,
                product_type="REFUND",
            )
            db.add(refund_tx)

        # 扣除对应积分
        try:
            crud.refund_credits_via_webhook(db, user, amount_refunded, refund_ext_id)
        except Exception as e:
            print(f"Stripe refund: Error deducting credits for user {user.id}: {e}", flush=True)

        # 如果是订阅退款，移除 VIP
        if tx and tx.product_type == "SUBSCRIPTION":
            user.is_vip = 0
            print(f"Stripe refund: Removed VIP for user {user.id} (subscription refund)", flush=True)

        # Commission: revoke commission for the refunded payment
        try:
            if tx and tx.external_id:
                commission.revoke_commission(db, tx.external_id)
        except Exception as e:
            print(f"Stripe refund: Commission revoke error: {e}", flush=True)

        print(f"Stripe refund: ${amount_refunded} for user {user.id}, pi={payment_intent_id}", flush=True)
    else:
        print(f"Stripe refund: ${amount_refunded} for pi={payment_intent_id} — user not found", flush=True)


# --- User Event Tracking API ---

@app.post("/track")
def track_event(
    event: schemas.UserEventCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user_optional)
):
    """Track user behavior events"""
    try:
        ip = get_client_ip(request)
        ua = request.headers.get("User-Agent")
        user_id = current_user.id if current_user else None
        
        crud.create_user_event(
            db=db,
            event_name=event.event_name,
            user_id=user_id,
            event_params=event.event_params,
            session_id=event.session_id,
            ip_address=ip,
            user_agent=ua
        )
        return {"status": "ok"}
    except Exception as e:
        print(f"Track event error: {e}")
        return {"status": "error"}


# --- Reactions & Comments API ---

@app.post("/tasks/{task_id}/reactions")
def toggle_task_reaction(
    task_id: int,
    request: schemas.ToggleReactionRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user)
):
    """Toggle an emoji reaction on a task."""
    task = db.query(models.Task).filter(models.Task.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if not task.is_public and task.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Task not accessible")
    result = crud.toggle_reaction(db, task_id, current_user.id, request.reaction.value)
    # Daily task: interact / be_interacted progress
    if task.user_id != current_user.id:
        daily_task.increment_progress(db, current_user.id, "interact")
        daily_task.increment_progress(db, task.user_id, "be_interacted")
        db.commit()

        # Send / update aggregated reaction notification to task owner
        try:
            # Only notify if the user just ADDED a reaction (not removed)
            has_reaction = any(
                r == request.reaction.value for r in result.get("user_reactions", [])
            )
            if has_reaction:
                crud.upsert_reaction_notification(
                    db, task.user_id, task_id, current_user.id, request.reaction.value
                )
        except Exception:
            pass  # Don't fail reaction toggle if notification fails
    return result


@app.get("/tasks/{task_id}/reactions")
def get_task_reactions(
    task_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user_optional)
):
    """Get reaction counts and current user's reactions for a task."""
    user_id = current_user.id if current_user else None
    return crud.get_reaction_summary(db, task_id, user_id)


@app.post("/tasks/reactions/batch")
def get_batch_reactions(
    task_ids: List[int],
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user_optional)
):
    """Batch get reaction data for multiple tasks."""
    user_id = current_user.id if current_user else None
    return crud.get_batch_reaction_summaries(db, task_ids, user_id)


@app.post("/tasks/{task_id}/comments")
def create_task_comment(
    task_id: int,
    request: schemas.CommentCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user)
):
    """Create a comment or reply on a task."""
    task = db.query(models.Task).filter(models.Task.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if not task.is_public and task.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Task not accessible")
    try:
        comment = crud.create_comment(db, task_id, current_user.id, request.content, request.parent_id)
        # Load user for response
        comment_user = crud.get_user(db, comment.user_id)

        # ── Send notification to task owner / parent comment author ──
        try:
            commenter_name = _mask_username(current_user.email, current_user.mobile)
            if request.parent_id:
                # Reply to a comment → notify the parent comment author
                parent_comment = db.query(models.TaskComment).filter(models.TaskComment.id == request.parent_id).first()
                if parent_comment and parent_comment.user_id != current_user.id:
                    snippet = request.content[:80] + ("..." if len(request.content) > 80 else "")
                    crud.create_notification(
                        db,
                        user_id=parent_comment.user_id,
                        ntype="REPLY",
                        title=f"{commenter_name} replied to your comment",
                        body=snippet,
                        related_task_id=task_id,
                        related_comment_id=comment.id,
                        actor_id=current_user.id,
                    )
            # Always notify task owner if commenter is not the owner
            if task.user_id != current_user.id:
                snippet = request.content[:80] + ("..." if len(request.content) > 80 else "")
                crud.create_notification(
                    db,
                    user_id=task.user_id,
                    ntype="COMMENT",
                    title=f"{commenter_name} commented on your task",
                    body=snippet,
                    related_task_id=task_id,
                    related_comment_id=comment.id,
                    actor_id=current_user.id,
                )
        except Exception:
            pass  # Don't fail comment creation if notification fails

        # Daily task: interact / be_interacted progress
        if task.user_id != current_user.id:
            daily_task.increment_progress(db, current_user.id, "interact")
            daily_task.increment_progress(db, task.user_id, "be_interacted")
            db.commit()

        return {
            "id": comment.id,
            "task_id": comment.task_id,
            "user_id": comment.user_id,
            "parent_id": comment.parent_id,
            "content": comment.content,
            "created_at": comment.created_at.isoformat() + "Z" if comment.created_at else None,
            "user": _masked_comment_user(comment_user),
            "replies": [],
            "is_op": comment.user_id == task.user_id
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/tasks/{task_id}/comments")
def get_task_comments(
    task_id: int,
    skip: int = 0,
    limit: int = 10,
    db: Session = Depends(get_db)
):
    """Get paginated comments for a task."""
    task = db.query(models.Task).filter(models.Task.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    data = crud.get_comments(db, task_id, skip, limit)
    # Serialize comments
    items = []
    for c in data["items"]:
        comment_dict = {
            "id": c.id,
            "task_id": c.task_id,
            "user_id": c.user_id,
            "parent_id": c.parent_id,
            "content": c.content,
            "created_at": c.created_at.isoformat() + "Z" if c.created_at else None,
            "user": _masked_comment_user(c.user),
            "is_op": c.user_id == task.user_id,
            "replies": []
        }
        # Add replies
        if c.replies:
            for r in sorted(c.replies, key=lambda x: x.created_at):
                comment_dict["replies"].append({
                    "id": r.id,
                    "task_id": r.task_id,
                    "user_id": r.user_id,
                    "parent_id": r.parent_id,
                    "content": r.content,
                    "created_at": r.created_at.isoformat() + "Z" if r.created_at else None,
                    "user": _masked_comment_user(r.user),
                    "is_op": r.user_id == task.user_id,
                    "replies": []
                })
        items.append(comment_dict)

    return {
        "items": items,
        "total": data["total"],
        "has_more": data["has_more"]
    }


@app.delete("/comments/{comment_id}")
def delete_task_comment(
    comment_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user)
):
    """Delete own comment."""
    success = crud.delete_comment(db, comment_id, current_user.id)
    if not success:
        raise HTTPException(status_code=404, detail="Comment not found or not authorized")
    return {"detail": "Comment deleted"}


# ============================================================
# Notification Endpoints
# ============================================================

@app.get("/notifications")
def get_notifications(
    skip: int = 0,
    limit: int = 20,
    unread_only: bool = False,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user)
):
    """Get paginated notifications for the current user."""
    data = crud.get_notifications(db, current_user.id, skip, limit, unread_only)
    items = []
    for n in data["items"]:
        actor_data = None
        if n.actor:
            actor_data = {
                "id": n.actor.id,
                "display_name": _mask_username(n.actor.email, n.actor.mobile if hasattr(n.actor, 'mobile') else None),
                "avatar_url": n.actor.avatar_url,
            }
        items.append({
            "id": n.id,
            "type": n.type,
            "title": n.title,
            "body": n.body,
            "related_task_id": n.related_task_id,
            "related_comment_id": n.related_comment_id,
            "is_read": n.is_read,
            "created_at": n.created_at.isoformat() + "Z" if n.created_at else None,
            "actor": actor_data,
        })
    return {"items": items, "total": data["total"], "unread_count": data["unread_count"]}


@app.get("/notifications/unread-count")
def get_unread_notification_count(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user)
):
    """Get the count of unread notifications."""
    count = crud.get_unread_notification_count(db, current_user.id)
    return {"unread_count": count}


@app.post("/notifications/read")
def mark_notifications_read(
    request: schemas.MarkReadRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user)
):
    """Mark notifications as read. If no IDs given, mark all as read."""
    crud.mark_notifications_read(db, current_user.id, request.notification_ids)
    return {"detail": "Notifications marked as read"}


@app.get("/showcase")
def get_showcase_config(db: Session = Depends(get_db)):
    """Public endpoint: get showcase video configuration."""
    return {
        "video_url": crud.get_site_config(db, "showcase_video_url", ""),
        "title": crud.get_site_config(db, "showcase_video_title", "New Feature Coming Soon"),
        "subtitle": crud.get_site_config(db, "showcase_video_subtitle", "Stay tuned for something amazing"),
    }


# ─── Feature Vote (user-facing) ─────────────────────────────────

@app.get("/feature-vote/status")
def get_feature_vote_status(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Return whether voting is enabled, config, and whether current user already voted."""
    enabled = crud.get_site_config(db, "feature_vote_enabled", "0") == "1"
    if not enabled:
        return {"enabled": False}

    # ── Expiry check ──
    from datetime import timedelta
    duration_days = int(crud.get_site_config(db, "feature_vote_duration_days", "3"))
    started_at_str = crud.get_site_config(db, "feature_vote_started_at", "")
    expires_at = None
    if started_at_str:
        started_at = datetime.fromisoformat(started_at_str)
        expires_at = started_at + timedelta(days=duration_days)
        if datetime.utcnow() > expires_at:
            return {"enabled": False, "expired": True}

    round_key = crud.get_site_config(db, "feature_vote_round_key", "round_1")
    existing = (
        db.query(models.FeatureVote)
        .filter_by(user_id=current_user.id, round_key=round_key)
        .first()
    )

    # Vote counts for results display
    from sqlalchemy import func as _fn
    rows = (
        db.query(models.FeatureVote.choice, _fn.count(models.FeatureVote.id))
        .filter(models.FeatureVote.round_key == round_key)
        .group_by(models.FeatureVote.choice)
        .all()
    )
    counts = {"A": 0, "B": 0}
    for choice, cnt in rows:
        counts[choice] = cnt
    total = counts["A"] + counts["B"]

    return {
        "enabled": True,
        "has_voted": existing is not None,
        "my_choice": existing.choice if existing else None,
        "round_key": round_key,
        "heading": crud.get_site_config(db, "feature_vote_heading", ""),
        "subheading": crud.get_site_config(db, "feature_vote_subheading", ""),
        "option_a": {
            "title": crud.get_site_config(db, "feature_vote_option_a_title", "Feature A"),
            "desc": crud.get_site_config(db, "feature_vote_option_a_desc", ""),
            "icon": crud.get_site_config(db, "feature_vote_option_a_icon", "🎬"),
        },
        "option_b": {
            "title": crud.get_site_config(db, "feature_vote_option_b_title", "Feature B"),
            "desc": crud.get_site_config(db, "feature_vote_option_b_desc", ""),
            "icon": crud.get_site_config(db, "feature_vote_option_b_icon", "✨"),
        },
        "total_votes": total,
        "count_a": counts["A"],
        "count_b": counts["B"],
        "expires_at": expires_at.isoformat() if expires_at else None,
    }


class _VoteRequest(BaseModel):
    choice: str  # "A" or "B"

@app.post("/feature-vote/submit")
def submit_feature_vote(
    body: _VoteRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Submit user's vote. Each user can only vote once per round."""
    if body.choice not in ("A", "B"):
        raise HTTPException(status_code=400, detail="Invalid choice. Must be A or B.")

    enabled = crud.get_site_config(db, "feature_vote_enabled", "0") == "1"
    if not enabled:
        raise HTTPException(status_code=400, detail="Voting is not currently active.")

    # ── Expiry check ──
    from datetime import timedelta
    duration_days = int(crud.get_site_config(db, "feature_vote_duration_days", "3"))
    started_at_str = crud.get_site_config(db, "feature_vote_started_at", "")
    if started_at_str:
        started_at = datetime.fromisoformat(started_at_str)
        if datetime.utcnow() > started_at + timedelta(days=duration_days):
            raise HTTPException(status_code=400, detail="This voting round has expired.")

    round_key = crud.get_site_config(db, "feature_vote_round_key", "round_1")
    existing = (
        db.query(models.FeatureVote)
        .filter_by(user_id=current_user.id, round_key=round_key)
        .first()
    )
    if existing:
        raise HTTPException(status_code=400, detail="You have already voted in this round.")

    vote = models.FeatureVote(
        user_id=current_user.id,
        round_key=round_key,
        choice=body.choice,
    )
    db.add(vote)
    db.commit()

    # Return updated counts
    from sqlalchemy import func as _fn
    rows = (
        db.query(models.FeatureVote.choice, _fn.count(models.FeatureVote.id))
        .filter(models.FeatureVote.round_key == round_key)
        .group_by(models.FeatureVote.choice)
        .all()
    )
    counts = {"A": 0, "B": 0}
    for choice, cnt in rows:
        counts[choice] = cnt
    total = counts["A"] + counts["B"]

    return {
        "status": "success",
        "my_choice": body.choice,
        "total_votes": total,
        "count_a": counts["A"],
        "count_b": counts["B"],
    }


# ============================================================
# Explore Task Voting
# ============================================================

@app.post("/tasks/{task_id}/explore-vote")
def toggle_explore_vote(task_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    """Toggle vote for a task in the explore page. Returns new vote state and count."""
    # Verify task exists and is public
    task = db.query(models.Task).filter(models.Task.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if not task.is_public:
        raise HTTPException(status_code=403, detail="Cannot vote on private tasks")

    existing = db.query(models.TaskVote).filter(
        models.TaskVote.user_id == current_user.id,
        models.TaskVote.task_id == task_id,
    ).first()

    if existing:
        db.delete(existing)
        db.commit()
        has_voted = False
    else:
        vote = models.TaskVote(user_id=current_user.id, task_id=task_id)
        db.add(vote)
        db.commit()
        has_voted = True

    vote_count = db.query(models.TaskVote).filter(models.TaskVote.task_id == task_id).count()
    return {"has_voted": has_voted, "vote_count": vote_count}


@app.get("/tasks/explore-vote/ranking")
def get_explore_vote_ranking(db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user_optional)):
    """Get top 10 most-voted tasks. Public endpoint."""

    from sqlalchemy import func as _fn

    results = (
        db.query(models.Task, _fn.count(models.TaskVote.id).label("vote_count"))
        .join(models.TaskVote, models.TaskVote.task_id == models.Task.id)
        .filter(models.Task.is_public == True, models.Task.status == "COMPLETED")
        .group_by(models.Task.id)
        .order_by(_fn.count(models.TaskVote.id).desc())
        .limit(10)
        .all()
    )

    ranking = []
    for rank, (task, vote_count) in enumerate(results, 1):
        ranking.append({
            "rank": rank,
            "vote_count": vote_count,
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

    return ranking
