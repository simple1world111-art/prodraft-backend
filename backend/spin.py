"""
Spin Wheel system API routes.
Provides free/paid spin wheel, PayPal purchase of spin packs,
and leaderboard functionality.
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from sqlalchemy import func, desc
from datetime import datetime, date, timedelta
import random
import json
import math
import os

from . import models, schemas, crud, auth, database, paypal_utils, stripe_utils

router = APIRouter(
    prefix="/spin",
    tags=["spin"],
)

FRONTEND_URL = os.getenv("FRONTEND_URL", "https://simple2world.com")

def _get_origin(request: Request) -> str:
    """Resolve the public origin from reverse-proxy headers.
    Supports multiple domains — returns whichever domain the user accessed."""
    host = (
        request.headers.get("x-forwarded-host", "").split(",")[0].strip().split(":")[0]
        or request.headers.get("host", "").split(":")[0]
    )
    if not host or host.startswith("127.") or host.startswith("10.") or host == "localhost":
        return FRONTEND_URL
    return f"https://{host}"

# ─── Default Configuration ─────────────────────────────────

DEFAULT_SPIN_CONFIG = {
    "spin_enabled": "true",
    "spin_price_single": "2.00",
    "spin_price_pack_3": "5.40",
    "spin_price_pack_5": "8.50",
    "spin_price_pack_10": "16.00",
    "spin_free_prize_ratio": "0.20",
    "spin_paid_prizes": json.dumps([
        {"amount": 200, "probability": 0.24, "label": "200 Credits"},
        {"amount": 250, "probability": 0.18, "label": "250 Credits"},
        {"amount": 300, "probability": 0.17, "label": "300 Credits"},
        {"amount": 350, "probability": 0.12, "label": "350 Credits"},
        {"amount": 400, "probability": 0.11, "label": "400 Credits"},
        {"amount": 500, "probability": 0.08, "label": "500 Credits"},
        {"amount": 600, "probability": 0.05, "label": "600 Credits"},
        {"amount": 0,   "probability": 0.05, "label": "Extra Spin"},
    ]),
    "spin_free_prizes": json.dumps([
        {"amount": 40,  "probability": 0.24, "label": "40 Credits"},
        {"amount": 50,  "probability": 0.18, "label": "50 Credits"},
        {"amount": 60,  "probability": 0.17, "label": "60 Credits"},
        {"amount": 70,  "probability": 0.12, "label": "70 Credits"},
        {"amount": 80,  "probability": 0.11, "label": "80 Credits"},
        {"amount": 100, "probability": 0.08, "label": "100 Credits"},
        {"amount": 120, "probability": 0.05, "label": "120 Credits"},
        {"amount": 0,   "probability": 0.05, "label": "Extra Spin"},
    ]),
    "spin_leaderboard_min_prize": "100",
    "spin_leaderboard_top_n": "10",
    "spin_free_ev_target": "50",
    "spin_paid_ev_target": "300",
}


# ─── Helper Functions ──────────────────────────────────────

def _get_spin_config(db: Session, key: str) -> str:
    """Get spin config from SiteConfig table, falling back to defaults."""
    val = crud.get_site_config(db, key, "")
    if val:
        return val
    return DEFAULT_SPIN_CONFIG.get(key, "")


def _get_spin_config_float(db: Session, key: str) -> float:
    try:
        return float(_get_spin_config(db, key))
    except (ValueError, TypeError):
        return float(DEFAULT_SPIN_CONFIG.get(key, "0"))


def _get_spin_config_int(db: Session, key: str) -> int:
    try:
        return int(_get_spin_config(db, key))
    except (ValueError, TypeError):
        return int(DEFAULT_SPIN_CONFIG.get(key, "0"))


def _get_prizes(db: Session, is_free: bool) -> list:
    """Get prize list from config."""
    key = "spin_free_prizes" if is_free else "spin_paid_prizes"
    raw = _get_spin_config(db, key)
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        default_key = "spin_free_prizes" if is_free else "spin_paid_prizes"
        return json.loads(DEFAULT_SPIN_CONFIG[default_key])


def _get_or_create_spin_balance(db: Session, user_id: int) -> models.UserSpinBalance:
    """Get or create UserSpinBalance."""
    sb = db.query(models.UserSpinBalance).filter(
        models.UserSpinBalance.user_id == user_id
    ).with_for_update().first()

    if not sb:
        sb = models.UserSpinBalance(user_id=user_id, purchased_spins=0, bonus_free_spins=0)
        db.add(sb)
        db.flush()
        sb = db.query(models.UserSpinBalance).filter(
            models.UserSpinBalance.user_id == user_id
        ).with_for_update().first()

    return sb


def _weighted_random_pick(prizes: list) -> dict:
    """Pick a prize based on weighted probability."""
    probabilities = [p["probability"] for p in prizes]
    return random.choices(prizes, weights=probabilities, k=1)[0]


def _compute_ev_adjusted_weights(prizes: list, target_ev: float) -> list[float]:
    """
    Compute adjusted sampling weights so that the expected value equals *target_ev*.

    Uses exponential tilting: q_i = p_i * exp(-lambda * a_i), then normalise.
    A bisection search finds the lambda that yields the desired EV.
    The "Extra Spin" entry (amount=0) is treated as 0-value for EV purposes.
    Returns a list of adjusted weights (same order as prizes).
    """
    amounts = [float(p["amount"]) for p in prizes]
    base_probs = [p["probability"] for p in prizes]
    total_base = sum(base_probs)
    # Normalise base probs
    base_probs = [p / total_base for p in base_probs]

    # Compute current EV
    current_ev = sum(a * p for a, p in zip(amounts, base_probs))

    # If target is close enough to current, no adjustment needed
    if abs(current_ev - target_ev) < 0.5:
        return [p["probability"] for p in prizes]

    # EV bounds of the prize table (ignoring extra-spin 0-value)
    credit_amounts = [a for a in amounts if a > 0]
    if not credit_amounts:
        return [p["probability"] for p in prizes]

    min_ev = min(credit_amounts) * 0.01  # theoretical min ~ 0
    max_ev = max(credit_amounts) * 0.99  # theoretical max
    target_ev = max(min_ev, min(max_ev, target_ev))  # clamp

    def _ev_for_lambda(lam: float) -> float:
        weights = [bp * math.exp(-lam * a) for bp, a in zip(base_probs, amounts)]
        w_sum = sum(weights)
        return sum(a * w / w_sum for a, w in zip(amounts, weights))

    # Bisection: higher lambda → lower EV (penalises large amounts)
    lo, hi = -0.1, 0.1
    # Expand bounds until they bracket the target
    for _ in range(50):
        if _ev_for_lambda(lo) < target_ev:
            lo *= 2 if lo < 0 else 0.5
            lo -= 0.01
        if _ev_for_lambda(hi) > target_ev:
            hi *= 2 if hi > 0 else 0.5
            hi += 0.01
        ev_lo, ev_hi = _ev_for_lambda(lo), _ev_for_lambda(hi)
        if ev_lo >= target_ev >= ev_hi:
            break

    # Bisection search
    for _ in range(100):
        mid = (lo + hi) / 2
        ev_mid = _ev_for_lambda(mid)
        if abs(ev_mid - target_ev) < 0.01:
            break
        if ev_mid > target_ev:
            lo = mid
        else:
            hi = mid

    lam = (lo + hi) / 2
    weights = [bp * math.exp(-lam * a) for bp, a in zip(base_probs, amounts)]
    return weights


def _ev_adjusted_pick(db: Session, prizes: list, is_free: bool) -> dict:
    """Pick a prize using EV-adjusted weights from admin config."""
    ev_key = "spin_free_ev_target" if is_free else "spin_paid_ev_target"
    target_ev = _get_spin_config_float(db, ev_key)
    if target_ev <= 0:
        return _weighted_random_pick(prizes)
    adjusted_weights = _compute_ev_adjusted_weights(prizes, target_ev)
    return random.choices(prizes, weights=adjusted_weights, k=1)[0]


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


def _get_prices(db: Session) -> dict:
    """Get all spin pack prices."""
    return {
        "single": _get_spin_config_float(db, "spin_price_single"),
        "pack_3": _get_spin_config_float(db, "spin_price_pack_3"),
        "pack_5": _get_spin_config_float(db, "spin_price_pack_5"),
        "pack_10": _get_spin_config_float(db, "spin_price_pack_10"),
    }


PACKAGE_QUANTITIES = {
    "single": 1,
    "pack_3": 3,
    "pack_5": 5,
    "pack_10": 10,
}

# Welcome spin grants
WELCOME_SPINS = 1  # New user registration
SUBSCRIPTION_WELCOME_SPINS = {1: 2, 2: 3, 3: 5}  # VIP level -> spins


def grant_welcome_spins(db: Session, user_id: int, count: int, commit: bool = True):
    """Grant bonus free spins to a user (for registration)."""
    if count <= 0:
        return
    sb = _get_or_create_spin_balance(db, user_id)
    sb.bonus_free_spins += count
    if commit:
        db.commit()
    print(f"Granted {count} bonus free spins to user {user_id}")


def grant_purchased_spins(db: Session, user_id: int, count: int):
    """Grant purchased spins to a user (for subscription welcome)."""
    if count <= 0:
        return
    sb = _get_or_create_spin_balance(db, user_id)
    sb.purchased_spins += count
    db.commit()
    print(f"Granted {count} purchased spins to user {user_id}")


# ─── API Endpoints ─────────────────────────────────────────

@router.get("/status", response_model=schemas.SpinStatusResponse)
def get_spin_status(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Get current user's spin wheel status: free spins, purchased spins, prizes, prices."""
    enabled = _get_spin_config(db, "spin_enabled").lower() == "true"

    sb = _get_or_create_spin_balance(db, current_user.id)
    db.commit()

    paid_prizes = _get_prizes(db, is_free=False)
    free_prizes = _get_prizes(db, is_free=True)
    prices = _get_prices(db)

    return schemas.SpinStatusResponse(
        enabled=enabled,
        free_spins_remaining=sb.bonus_free_spins,
        free_spins_total=sb.bonus_free_spins,
        purchased_spins=sb.purchased_spins,
        paid_prizes=[schemas.SpinPrizeItem(**p) for p in paid_prizes],
        free_prizes=[schemas.SpinPrizeItem(**p) for p in free_prizes],
        prices=prices,
    )


@router.post("/free", response_model=schemas.SpinResultResponse)
def spin_free(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Execute a free spin. Uses free prize table."""
    enabled = _get_spin_config(db, "spin_enabled").lower() == "true"
    if not enabled:
        raise HTTPException(status_code=400, detail="Spin wheel is currently disabled")

    sb = _get_or_create_spin_balance(db, current_user.id)

    if sb.bonus_free_spins <= 0:
        raise HTTPException(status_code=400, detail="No free spins remaining")

    prizes = _get_prizes(db, is_free=True)
    prize = _ev_adjusted_pick(db, prizes, is_free=True)

    prize_amount = prize["amount"]
    prize_type = "extra_spin" if prize_amount == 0 else "credits"

    # Record the spin
    record = models.SpinRecord(
        user_id=current_user.id,
        prize_amount=prize_amount,
        prize_type=prize_type,
        is_free=True,
    )
    db.add(record)

    # Consume free spin
    sb.bonus_free_spins -= 1

    # Grant credits if won credits
    if prize_type == "credits" and prize_amount > 0:
        crud.add_credit_transaction(
            db, current_user.id, prize_amount, "SPIN_FREE",
            description=f"Free spin prize: {prize_amount} credits",
        )

    # If "extra spin", refund
    if prize_type == "extra_spin":
        sb.bonus_free_spins += 1

    db.commit()

    # Get updated balance
    uc = crud.get_or_create_user_credit(db, current_user.id)

    return schemas.SpinResultResponse(
        prize_amount=prize_amount,
        prize_type=prize_type,
        is_free=True,
        new_balance=uc.credits,
        free_spins_remaining=sb.bonus_free_spins,
        purchased_spins=sb.purchased_spins,
    )


@router.post("/paid", response_model=schemas.SpinResultResponse)
def spin_paid(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Execute a paid spin. Consumes one purchased spin. Uses paid prize table."""
    enabled = _get_spin_config(db, "spin_enabled").lower() == "true"
    if not enabled:
        raise HTTPException(status_code=400, detail="Spin wheel is currently disabled")

    sb = _get_or_create_spin_balance(db, current_user.id)

    if sb.purchased_spins <= 0:
        raise HTTPException(status_code=400, detail="No purchased spins remaining. Please buy a spin pack.")

    prizes = _get_prizes(db, is_free=False)
    prize = _ev_adjusted_pick(db, prizes, is_free=False)

    prize_amount = prize["amount"]
    prize_type = "extra_spin" if prize_amount == 0 else "credits"

    # Record the spin
    record = models.SpinRecord(
        user_id=current_user.id,
        prize_amount=prize_amount,
        prize_type=prize_type,
        is_free=False,
    )
    db.add(record)

    # Consume purchased spin
    sb.purchased_spins -= 1

    # Grant credits if won credits
    if prize_type == "credits" and prize_amount > 0:
        crud.add_credit_transaction(
            db, current_user.id, prize_amount, "SPIN_PAID",
            description=f"Paid spin prize: {prize_amount} credits",
        )

    # If "extra spin", refund the consumed spin
    if prize_type == "extra_spin":
        sb.purchased_spins += 1

    db.commit()

    # Get updated balance
    uc = crud.get_or_create_user_credit(db, current_user.id)

    return schemas.SpinResultResponse(
        prize_amount=prize_amount,
        prize_type=prize_type,
        is_free=False,
        new_balance=uc.credits,
        free_spins_remaining=sb.bonus_free_spins,
        purchased_spins=sb.purchased_spins,
    )


@router.post("/purchase", response_model=schemas.SpinPurchaseResponse)
def purchase_spins(
    req: schemas.SpinPurchaseRequest,
    request: Request,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Create a PayPal order to purchase spin packs."""
    enabled = _get_spin_config(db, "spin_enabled").lower() == "true"
    if not enabled:
        raise HTTPException(status_code=400, detail="Spin wheel is currently disabled")

    quantity = PACKAGE_QUANTITIES.get(req.package_type)
    if not quantity:
        raise HTTPException(status_code=400, detail="Invalid package type. Use: single, pack_3, pack_5, pack_10")

    price_key = f"spin_price_{req.package_type}"
    amount = _get_spin_config_float(db, price_key)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Invalid package price configuration")

    description = f"Spin Wheel - {quantity}x Spins"

    # ── Stripe / PayPal routing ──
    if req.provider == "stripe":
        customer_id = stripe_utils.get_or_create_customer(current_user)
        db.commit()
        session = stripe_utils.create_checkout_session_payment(
            customer_id=customer_id,
            amount_cents=int(round(amount * 100)),
            description=description,
            metadata={
                "type": "spin",
                "user_id": str(current_user.id),
                "package_type": req.package_type,
                "quantity": str(quantity),
            },
            success_url=f"{_get_origin(request)}/create?spin=success&session_id={{CHECKOUT_SESSION_ID}}",
            cancel_url=f"{_get_origin(request)}/create?spin=cancel",
            receipt_email=current_user.email,
        )
        return schemas.SpinPurchaseResponse(
            provider="stripe",
            session_id=session["session_id"],
            checkout_url=session["url"],
            package_type=req.package_type,
            quantity=quantity,
            amount_usd=amount,
        )

    # ── PayPal flow (unchanged) ──
    description_paypal = f"Spin Wheel - {quantity}x Spins"
    custom_id = f"spin_{current_user.id}_{req.package_type}_{int(datetime.utcnow().timestamp())}"

    order = paypal_utils.create_credit_order(
        amount=amount,
        description=description_paypal,
        custom_id=custom_id,
        origin=_get_origin(request),
    )

    return schemas.SpinPurchaseResponse(
        order_id=order["id"],
        approval_url=order["approval_url"],
        package_type=req.package_type,
        quantity=quantity,
        amount_usd=amount,
    )


@router.post("/purchase/capture", response_model=schemas.SpinCaptureResponse)
def capture_spin_purchase(
    req: schemas.SpinCaptureRequest,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Capture a PayPal order after user approval, grant spin balance."""
    quantity = PACKAGE_QUANTITIES.get(req.package_type)
    if not quantity:
        raise HTTPException(status_code=400, detail="Invalid package type")

    # Capture via PayPal
    capture_result = paypal_utils.capture_credit_order(req.order_id)
    capture_status = capture_result.get("status")

    if capture_status != "COMPLETED":
        raise HTTPException(status_code=400, detail=f"Payment not completed: {capture_status}")

    # Extract capture transaction ID for idempotency
    capture_id = None
    try:
        purchase_units = capture_result.get("purchase_units", [])
        if purchase_units:
            captures = purchase_units[0].get("payments", {}).get("captures", [])
            if captures:
                capture_id = captures[0].get("id")
    except Exception:
        capture_id = req.order_id

    # Idempotency check
    existing = db.query(models.SpinPurchase).filter(
        models.SpinPurchase.paypal_capture_id == (capture_id or req.order_id)
    ).first()
    if existing:
        sb = _get_or_create_spin_balance(db, current_user.id)
        db.commit()
        return schemas.SpinCaptureResponse(
            status="already_processed",
            purchased_spins=sb.purchased_spins,
            quantity_added=0,
        )

    price_key = f"spin_price_{req.package_type}"
    amount = _get_spin_config_float(db, price_key)

    # Record purchase
    purchase_record = models.SpinPurchase(
        user_id=current_user.id,
        package_type=req.package_type,
        quantity=quantity,
        amount_usd=amount,
        paypal_order_id=req.order_id,
        paypal_capture_id=capture_id or req.order_id,
    )
    db.add(purchase_record)

    # Record in transactions table
    tx = models.Transaction(
        user_id=current_user.id,
        amount=amount,
        currency="USD",
        status="COMPLETED",
        provider="PAYPAL",
        external_id=capture_id or req.order_id,
        product_type="SPIN",
    )
    db.add(tx)

    # Grant spin balance
    sb = _get_or_create_spin_balance(db, current_user.id)
    sb.purchased_spins += quantity

    db.commit()

    return schemas.SpinCaptureResponse(
        status="success",
        purchased_spins=sb.purchased_spins,
        quantity_added=quantity,
    )


@router.get("/leaderboard", response_model=schemas.SpinLeaderboardResponse)
def get_leaderboard(
    db: Session = Depends(database.get_db),
):
    """Get spin leaderboard: today's big wins, weekly stars, all-time highs."""
    min_prize = _get_spin_config_int(db, "spin_leaderboard_min_prize")
    top_n = _get_spin_config_int(db, "spin_leaderboard_top_n")
    if top_n <= 0:
        top_n = 10

    now = datetime.utcnow()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today_start - timedelta(days=today_start.weekday())

    # Today's big wins (≥ min_prize credits, sorted by amount desc)
    today_wins = db.query(models.SpinRecord, models.User).join(
        models.User, models.SpinRecord.user_id == models.User.id
    ).filter(
        models.SpinRecord.created_at >= today_start,
        models.SpinRecord.prize_amount >= min_prize,
        models.SpinRecord.prize_type == "credits",
    ).order_by(desc(models.SpinRecord.prize_amount), desc(models.SpinRecord.created_at)).limit(top_n).all()

    today_big_wins = []
    for record, user in today_wins:
        display_name = _get_display_name(user)
        today_big_wins.append(schemas.SpinLeaderboardEntry(
            username=_mask_username(display_name),
            avatar_url=user.avatar_url,
            prize_amount=record.prize_amount,
            created_at=record.created_at,
        ))

    # Weekly stars (top cumulative winners this week)
    weekly_q = db.query(
        models.SpinRecord.user_id,
        func.sum(models.SpinRecord.prize_amount).label("total_won"),
    ).filter(
        models.SpinRecord.created_at >= week_start,
        models.SpinRecord.prize_type == "credits",
    ).group_by(models.SpinRecord.user_id).order_by(
        desc("total_won")
    ).limit(top_n).all()

    weekly_stars = []
    for user_id, total_won in weekly_q:
        user = db.query(models.User).filter(models.User.id == user_id).first()
        if user:
            display_name = _get_display_name(user)
            weekly_stars.append(schemas.SpinLeaderboardEntry(
                username=_mask_username(display_name),
                avatar_url=user.avatar_url,
                prize_amount=int(total_won),
            ))

    # Latest spin records (most recent 10, any prize)
    alltime_q = db.query(models.SpinRecord, models.User).join(
        models.User, models.SpinRecord.user_id == models.User.id
    ).filter(
        models.SpinRecord.prize_amount > 0,
    ).order_by(desc(models.SpinRecord.created_at)).limit(top_n).all()

    alltime_highs = []
    for record, user in alltime_q:
        display_name = _get_display_name(user)
        alltime_highs.append(schemas.SpinLeaderboardEntry(
            username=_mask_username(display_name),
            avatar_url=user.avatar_url,
            prize_amount=record.prize_amount,
            created_at=record.created_at,
        ))

    return schemas.SpinLeaderboardResponse(
        today_big_wins=today_big_wins,
        weekly_stars=weekly_stars,
        alltime_highs=alltime_highs,
    )


# ─── Admin API ─────────────────────────────────────────────

@router.get("/admin/config")
def get_spin_admin_config(
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Get all spin wheel configuration (admin only)."""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    result = {}
    for key in DEFAULT_SPIN_CONFIG:
        result[key] = _get_spin_config(db, key)
    return result


@router.put("/admin/config")
def update_spin_admin_config(
    configs: dict,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Batch update spin wheel configuration (admin only)."""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    allowed_keys = set(DEFAULT_SPIN_CONFIG.keys())
    for key, value in configs.items():
        if key not in allowed_keys:
            continue
        crud.set_site_config(db, key, str(value), description=f"Spin config: {key}")

    db.commit()
    return {"status": "ok", "updated": len(configs)}
