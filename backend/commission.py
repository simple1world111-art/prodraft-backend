"""
Commission system — cash referral rebate.

Core logic:
  - grant_commission(): called after successful payment to award commission
  - revoke_commission(): called on refund to revoke commission
  - release_matured_commissions(): scheduled job to release cooled-down commissions
  - API endpoints for wallet, history, withdrawal, invitees
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import func, case
from decimal import Decimal, ROUND_DOWN
from datetime import datetime, timedelta
from pydantic import BaseModel, EmailStr
import math

from . import models, crud, auth
from .database import get_db
from . import paypal_utils

router = APIRouter(prefix="/commission", tags=["Commission"])


# ═══════════════════════════════════════════════════════════════
# Helper
# ═══════════════════════════════════════════════════════════════

def _mask_email(email: str) -> str:
    if not email or '@' not in email:
        return email or ''
    local, domain = email.split('@', 1)
    if len(local) <= 3:
        masked = local[0] + '***'
    else:
        masked = local[:2] + '***'
    return f"{masked}@{domain}"


def _mask_username(email=None, mobile=None) -> str:
    if mobile and not mobile.startswith('G_'):
        digits = mobile.lstrip('+')
        if len(digits) <= 4:
            return mobile
        prefix = mobile[:len(mobile) - len(digits)]
        return prefix + digits[:3] + '****' + digits[-3:]
    if email:
        return _mask_email(email)
    return 'User'


def get_or_create_wallet(db: Session, user_id: int) -> models.CommissionWallet:
    wallet = db.query(models.CommissionWallet).filter_by(user_id=user_id).first()
    if not wallet:
        wallet = models.CommissionWallet(user_id=user_id)
        db.add(wallet)
        db.flush()
    return wallet


# ═══════════════════════════════════════════════════════════════
# Core logic
# ═══════════════════════════════════════════════════════════════

def grant_commission(
    db: Session,
    invitee_id: int,
    purchase_amount_usd: float,
    order_id: str,
    payment_provider: str,       # "PAYPAL" / "STRIPE"
    source_type: str = "PURCHASE"  # "PURCHASE" / "SUBSCRIBE"
):
    """
    Award cash commission to the inviter when an invitee completes a payment.
    Commission enters PENDING status with a cooling period before becoming available.
    """
    # 1. Find inviter
    invitee = db.query(models.User).get(invitee_id)
    if not invitee or not invitee.referred_by_id:
        return None

    # Self-invite protection
    if invitee.referred_by_id == invitee_id:
        return None

    # 2. Idempotency check
    existing = db.query(models.CommissionRecord).filter_by(order_id=order_id).first()
    if existing:
        return existing

    # 3. Read config
    enabled = crud.get_site_config(db, "commission_enabled", default="true")
    if enabled != "true":
        return None

    # Commission only applies to purchases on or after 2026-04-08 00:00 UTC
    if datetime.utcnow() < datetime(2026, 4, 8, 0, 0, 0):
        return None

    if source_type == "SUBSCRIBE":
        include_sub = crud.get_site_config(db, "commission_include_subscription", default="true")
        if include_sub != "true":
            return None

    tax_rate = Decimal(str(crud.get_site_config(db, "commission_tax_rate", default="0.10")))
    rate = Decimal(str(crud.get_site_config(db, "commission_rate", default="0.40")))
    cooling_days = int(crud.get_site_config(db, "commission_cooling_days", default="10"))

    # 4. Calculate: deduct tax first, then compute commission
    purchase = Decimal(str(purchase_amount_usd))
    tax_amount = (purchase * tax_rate).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    net_amount = purchase - tax_amount
    commission_usd = (net_amount * rate).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    if commission_usd <= 0:
        return None

    # 5. Per-order cap
    max_per_order = Decimal(crud.get_site_config(db, "commission_max_per_order_usd", default="0"))
    if max_per_order > 0:
        commission_usd = min(commission_usd, max_per_order)

    # 6. Create record with PENDING status + cooling period
    available_at = datetime.utcnow() + timedelta(days=cooling_days)

    record = models.CommissionRecord(
        inviter_id=invitee.referred_by_id,
        invitee_id=invitee_id,
        order_id=order_id,
        payment_provider=payment_provider,
        purchase_amount_usd=purchase,
        tax_rate=tax_rate,
        tax_amount_usd=tax_amount,
        net_amount_usd=net_amount,
        commission_rate=rate,
        commission_usd=commission_usd,
        status="PENDING",
        available_at=available_at,
        source_type=source_type,
    )
    db.add(record)

    # 7. Update wallet — add to pending (not balance)
    wallet = get_or_create_wallet(db, invitee.referred_by_id)
    wallet.pending_usd = (wallet.pending_usd or Decimal("0")) + commission_usd
    wallet.total_earned_usd = (wallet.total_earned_usd or Decimal("0")) + commission_usd
    wallet.updated_at = datetime.utcnow()

    db.flush()
    print(f"[commission] Granted ${commission_usd} to user {invitee.referred_by_id} "
          f"(invitee={invitee_id}, order={order_id}, available_at={available_at})", flush=True)
    return record


def revoke_commission(db: Session, order_id: str):
    """Revoke commission on refund — handles both PENDING and AVAILABLE states."""
    record = db.query(models.CommissionRecord).filter_by(order_id=order_id).filter(
        models.CommissionRecord.status.in_(["PENDING", "AVAILABLE"])
    ).first()
    if not record:
        return None

    wallet = get_or_create_wallet(db, record.inviter_id)

    if record.status == "PENDING":
        wallet.pending_usd = (wallet.pending_usd or Decimal("0")) - record.commission_usd
    else:
        wallet.balance_usd = (wallet.balance_usd or Decimal("0")) - record.commission_usd

    wallet.total_revoked_usd = (wallet.total_revoked_usd or Decimal("0")) + record.commission_usd
    wallet.updated_at = datetime.utcnow()

    record.status = "REVOKED"
    record.updated_at = datetime.utcnow()

    db.flush()
    print(f"[commission] Revoked ${record.commission_usd} from user {record.inviter_id} "
          f"(order={order_id})", flush=True)
    return record


def release_matured_commissions(db: Session) -> int:
    """
    Scheduled job: move matured commissions from pending to available balance.
    Returns count of released records.
    """
    now = datetime.utcnow()
    # Lock records to prevent double-release with on-demand _release_user_matured
    matured = db.query(models.CommissionRecord).filter(
        models.CommissionRecord.status == "PENDING",
        models.CommissionRecord.available_at <= now,
    ).with_for_update(skip_locked=True).all()

    count = 0
    for record in matured:
        if record.status != "PENDING":  # double-check after lock
            continue
        wallet = get_or_create_wallet(db, record.inviter_id)
        wallet.pending_usd = (wallet.pending_usd or Decimal("0")) - record.commission_usd
        wallet.balance_usd = (wallet.balance_usd or Decimal("0")) + record.commission_usd
        wallet.updated_at = now

        record.status = "AVAILABLE"
        record.updated_at = now
        count += 1

    if count > 0:
        db.commit()
        print(f"[commission] Released {count} matured commission(s)", flush=True)
    return count


# ═══════════════════════════════════════════════════════════════
# Request/Response schemas
# ═══════════════════════════════════════════════════════════════

class WithdrawRequest(BaseModel):
    amount_usd: float
    paypal_email: str


class PaypalEmailRequest(BaseModel):
    paypal_email: str


# ═══════════════════════════════════════════════════════════════
# API endpoints
# ═══════════════════════════════════════════════════════════════

@router.get("/wallet")
def get_wallet(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Return commission wallet info + stats."""
    # Release any matured commissions for this user on-demand
    _release_user_matured(db, current_user.id)

    wallet = get_or_create_wallet(db, current_user.id)
    db.commit()

    # Count invitees
    total_invitees = db.query(func.count(models.User.id)).filter(
        models.User.referred_by_id == current_user.id
    ).scalar() or 0

    # Active invitees = those who have at least one commission record
    active_invitees = db.query(func.count(func.distinct(models.CommissionRecord.invitee_id))).filter(
        models.CommissionRecord.inviter_id == current_user.id,
    ).scalar() or 0

    tax_rate = float(crud.get_site_config(db, "commission_tax_rate", default="0.10"))
    commission_rate = float(crud.get_site_config(db, "commission_rate", default="0.40"))
    min_withdrawal = crud.get_site_config(db, "commission_min_withdrawal_usd", default="10.00")
    cooling_days = int(crud.get_site_config(db, "commission_cooling_days", default="10"))

    return {
        "balance_usd": str(wallet.balance_usd or Decimal("0")),
        "pending_usd": str(wallet.pending_usd or Decimal("0")),
        "total_earned_usd": str(wallet.total_earned_usd or Decimal("0")),
        "total_withdrawn_usd": str(wallet.total_withdrawn_usd or Decimal("0")),
        "total_revoked_usd": str(wallet.total_revoked_usd or Decimal("0")),
        "paypal_email": wallet.paypal_email,
        "commission_rate": commission_rate,
        "tax_rate": tax_rate,
        "cooling_days": cooling_days,
        "min_withdrawal_usd": min_withdrawal,
        "total_invitees": total_invitees,
        "active_invitees": active_invitees,
    }


@router.get("/history")
def get_commission_history(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Paginated commission record history."""
    query = db.query(models.CommissionRecord).filter(
        models.CommissionRecord.inviter_id == current_user.id
    ).order_by(models.CommissionRecord.created_at.desc())

    total = query.count()
    records = query.offset((page - 1) * size).limit(size).all()

    now = datetime.utcnow()
    items = []
    for r in records:
        invitee = db.query(models.User).get(r.invitee_id)
        display_name = _mask_username(invitee.email, invitee.mobile) if invitee else "User"
        avatar_url = invitee.avatar_url if invitee else None

        # Compute remaining days
        if r.status == "PENDING" and r.available_at > now:
            remaining_seconds = (r.available_at - now).total_seconds()
            remaining_days = math.ceil(remaining_seconds / 86400)
        else:
            remaining_days = 0

        items.append({
            "id": r.id,
            "invitee_name": display_name,
            "invitee_avatar": avatar_url,
            "purchase_amount_usd": str(r.purchase_amount_usd),
            "tax_rate": float(r.tax_rate),
            "tax_amount_usd": str(r.tax_amount_usd),
            "net_amount_usd": str(r.net_amount_usd),
            "commission_rate": float(r.commission_rate),
            "commission_usd": str(r.commission_usd),
            "source_type": r.source_type,
            "payment_provider": r.payment_provider,
            "status": r.status,
            "available_at": r.available_at.isoformat() + "Z" if r.available_at else None,
            "remaining_days": remaining_days,
            "created_at": r.created_at.isoformat() + "Z" if r.created_at else None,
        })

    return {"items": items, "total": total, "page": page, "size": size}


@router.get("/invitees")
def get_invitees(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """List all invitees with their commission contributions."""
    invitees = db.query(models.User).filter(
        models.User.referred_by_id == current_user.id
    ).order_by(models.User.created_at.desc()).all()

    result = []
    for inv in invitees:
        # Aggregate commissions from this invitee
        stats = db.query(
            func.sum(models.CommissionRecord.purchase_amount_usd).label("total_spent"),
            func.sum(models.CommissionRecord.commission_usd).label("total_commission"),
            func.max(models.CommissionRecord.created_at).label("last_purchase"),
        ).filter(
            models.CommissionRecord.inviter_id == current_user.id,
            models.CommissionRecord.invitee_id == inv.id,
            models.CommissionRecord.status.in_(["PENDING", "AVAILABLE"]),
        ).first()

        result.append({
            "display_name": _mask_username(inv.email, inv.mobile),
            "avatar_url": inv.avatar_url,
            "joined_at": inv.created_at.isoformat() + "Z" if inv.created_at else None,
            "total_spent_usd": str(stats.total_spent or Decimal("0")),
            "total_commission_usd": str(stats.total_commission or Decimal("0")),
            "last_purchase_at": stats.last_purchase.isoformat() + "Z" if stats.last_purchase else None,
        })

    return {"invitees": result}


@router.post("/withdraw")
def withdraw(
    data: WithdrawRequest,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Request a commission withdrawal via PayPal."""
    amount = Decimal(str(data.amount_usd)).quantize(Decimal("0.01"))
    min_amount = Decimal(crud.get_site_config(db, "commission_min_withdrawal_usd", default="10.00"))

    # Release any matured commissions first
    _release_user_matured(db, current_user.id)

    # Lock the wallet row to prevent concurrent withdrawals (SELECT ... FOR UPDATE)
    wallet = db.query(models.CommissionWallet).filter_by(
        user_id=current_user.id
    ).with_for_update().first()
    if not wallet:
        wallet = get_or_create_wallet(db, current_user.id)
        db.flush()
        # Re-lock after creation
        wallet = db.query(models.CommissionWallet).filter_by(
            user_id=current_user.id
        ).with_for_update().first()

    if amount < min_amount:
        raise HTTPException(400, f"Minimum withdrawal is ${min_amount}")
    if amount > (wallet.balance_usd or Decimal("0")):
        raise HTTPException(400, "Insufficient commission balance")
    if (wallet.balance_usd or Decimal("0")) <= 0:
        raise HTTPException(400, "No commission balance to withdraw")

    # Check pending withdrawal — also block if any FAILED within last 10 minutes (cooldown)
    from sqlalchemy import or_, and_
    cooldown_cutoff = datetime.utcnow() - timedelta(minutes=10)
    blocking_withdrawal = db.query(models.CommissionWithdrawal).filter(
        models.CommissionWithdrawal.user_id == current_user.id,
        or_(
            models.CommissionWithdrawal.status.in_(["PENDING", "PROCESSING"]),
            and_(
                models.CommissionWithdrawal.status == "FAILED",
                models.CommissionWithdrawal.requested_at >= cooldown_cutoff,
            ),
        ),
    ).with_for_update().first()
    if blocking_withdrawal:
        if blocking_withdrawal.status == "FAILED":
            raise HTTPException(400, "Please wait a few minutes before retrying after a failed withdrawal")
        raise HTTPException(400, "You already have a pending withdrawal")

    # Freeze balance (wallet row is locked, safe from concurrent reads)
    wallet.balance_usd -= amount
    wallet.total_withdrawn_usd = (wallet.total_withdrawn_usd or Decimal("0")) + amount
    wallet.paypal_email = data.paypal_email
    wallet.updated_at = datetime.utcnow()

    withdrawal = models.CommissionWithdrawal(
        user_id=current_user.id,
        amount_usd=amount,
        paypal_email=data.paypal_email,
        status="PENDING",
    )
    db.add(withdrawal)
    db.commit()

    # Attempt PayPal payout
    try:
        _process_payout(db, withdrawal)
    except Exception as e:
        print(f"[commission] Payout processing deferred: {e}", flush=True)

    return {
        "withdrawal_id": withdrawal.id,
        "status": withdrawal.status,
        "amount_usd": str(withdrawal.amount_usd),
    }


@router.get("/withdrawals")
def get_withdrawals(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """List withdrawal history."""
    items = db.query(models.CommissionWithdrawal).filter(
        models.CommissionWithdrawal.user_id == current_user.id
    ).order_by(models.CommissionWithdrawal.requested_at.desc()).all()

    return {
        "items": [
            {
                "id": w.id,
                "amount_usd": str(w.amount_usd),
                "paypal_email": w.paypal_email,
                "status": w.status,
                "failure_reason": w.failure_reason,
                "requested_at": w.requested_at.isoformat() + "Z" if w.requested_at else None,
                "completed_at": w.completed_at.isoformat() + "Z" if w.completed_at else None,
            }
            for w in items
        ]
    }


@router.put("/paypal-email")
def update_paypal_email(
    data: PaypalEmailRequest,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Update the PayPal email for withdrawals."""
    wallet = get_or_create_wallet(db, current_user.id)
    wallet.paypal_email = data.paypal_email
    wallet.updated_at = datetime.utcnow()
    db.commit()
    return {"paypal_email": wallet.paypal_email}


# ═══════════════════════════════════════════════════════════════
# Internal helpers
# ═══════════════════════════════════════════════════════════════

def _release_user_matured(db: Session, user_id: int):
    """Release matured commissions for a specific user (on-demand)."""
    now = datetime.utcnow()
    # Lock matured records to prevent double-release with scheduled job
    matured = db.query(models.CommissionRecord).filter(
        models.CommissionRecord.inviter_id == user_id,
        models.CommissionRecord.status == "PENDING",
        models.CommissionRecord.available_at <= now,
    ).with_for_update().all()

    if not matured:
        return

    wallet = get_or_create_wallet(db, user_id)
    for record in matured:
        if record.status != "PENDING":  # double-check after lock
            continue
        wallet.pending_usd = (wallet.pending_usd or Decimal("0")) - record.commission_usd
        wallet.balance_usd = (wallet.balance_usd or Decimal("0")) + record.commission_usd
        record.status = "AVAILABLE"
        record.updated_at = now
    wallet.updated_at = now
    db.flush()


def _process_payout(db: Session, withdrawal: models.CommissionWithdrawal):
    """Execute PayPal Payout for a withdrawal."""
    withdrawal.status = "PROCESSING"
    withdrawal.processed_at = datetime.utcnow()
    db.commit()

    try:
        result = paypal_utils.send_payout(
            receiver_email=withdrawal.paypal_email,
            amount_usd=float(withdrawal.amount_usd),
            note=f"Commission payout (ID: {withdrawal.id})",
            sender_item_id=f"COMM_PAYOUT_{withdrawal.id}",
        )
        withdrawal.payout_batch_id = result.get("batch_header", {}).get("payout_batch_id")
        withdrawal.status = "COMPLETED"
        withdrawal.completed_at = datetime.utcnow()
    except Exception as e:
        withdrawal.status = "FAILED"
        withdrawal.failure_reason = str(e)[:500]
        # Lock wallet row before modifying balance to prevent concurrent corruption
        wallet = db.query(models.CommissionWallet).filter_by(
            user_id=withdrawal.user_id
        ).with_for_update().first()
        if wallet:
            wallet.balance_usd = (wallet.balance_usd or Decimal("0")) + withdrawal.amount_usd
            wallet.total_withdrawn_usd = (wallet.total_withdrawn_usd or Decimal("0")) - withdrawal.amount_usd
            wallet.updated_at = datetime.utcnow()
        print(f"[commission] Payout failed for withdrawal {withdrawal.id}: {e}", flush=True)

    db.commit()
