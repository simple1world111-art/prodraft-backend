"""
Credits system API routes.
Provides endpoints for querying credits, purchasing credit packs,
and viewing transaction history.
"""

from fastapi import APIRouter, Depends, HTTPException, status, Request
from sqlalchemy.orm import Session
from typing import List, Optional
import os
import uuid

from . import models, schemas, crud, auth, database, paypal_utils, stripe_utils

router = APIRouter(
    prefix="/credits",
    tags=["credits"],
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


# ─── Query ───────────────────────────────────────────────

@router.get("/task-costs")
def get_task_costs(
    db: Session = Depends(database.get_db),
):
    """Return current task credit costs (public, no auth required)."""
    return crud.get_task_costs(db)


@router.get("/me", response_model=schemas.UserCredits)
def get_my_credits(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Return the current user's credit balance and lifetime stats."""
    return crud.get_user_credits(db, current_user.id)


@router.get("/history", response_model=schemas.CreditTransactionList)
def get_credit_history(
    skip: int = 0,
    limit: int = 20,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Paginated credit transaction history."""
    return crud.get_credit_history(db, current_user.id, skip=skip, limit=limit)


# ─── Packages ───────────────────────────────────────────

@router.get("/packages", response_model=List[schemas.CreditPackageOut])
def list_credit_packages(
    current_user: Optional[models.User] = Depends(auth.get_current_user_optional),
    db: Session = Depends(database.get_db),
):
    """Return available credit packs with VIP-adjusted pricing."""
    packages = crud.get_credit_packages(db)
    vip_level = current_user.is_vip if current_user and current_user.is_vip else 0
    discount_pct = int(crud.get_vip_discount_rate(vip_level) * 100)

    # Check if user already used the first-purchase offer
    has_purchased = False
    if current_user:
        has_purchased = crud.has_user_used_first_purchase(db, current_user.id)

    result = []
    for pkg in packages:
        # Skip first-purchase packages for users who already purchased
        if pkg.is_first_purchase and has_purchased:
            continue
        out = schemas.CreditPackageOut.from_orm(pkg)
        out.vip_discount_pct = discount_pct
        out.discounted_price = crud.apply_vip_discount(pkg.price_usd, vip_level)
        if pkg.is_first_purchase:
            out.first_purchase_eligible = not has_purchased if current_user else None
            # First-purchase packages don't get VIP discount – price is already special
            out.discounted_price = pkg.price_usd
            out.vip_discount_pct = 0
        result.append(out)
    return result


# ─── Purchase (PayPal Order flow) ────────────────────────

@router.post("/purchase")
def purchase_credits(
    req: schemas.CreditPurchaseRequest,
    request: Request,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """
    Create a PayPal order for a credit pack.
    Returns an approval URL that the frontend should redirect to / open in a popup.
    """
    pkg = crud.get_credit_package_by_id(db, req.package_id)
    if not pkg or not pkg.is_active:
        raise HTTPException(status_code=404, detail="Credit package not found")

    # First-purchase package: only allow if user hasn't already used this offer
    if pkg.is_first_purchase:
        if crud.has_user_used_first_purchase(db, current_user.id):
            raise HTTPException(status_code=400, detail="First purchase offer already used")

    # Apply VIP discount (not for first-purchase packages)
    vip_level = current_user.is_vip if current_user.is_vip else 0
    final_price = pkg.price_usd if pkg.is_first_purchase else crud.apply_vip_discount(pkg.price_usd, vip_level)

    # Log discount details for debugging
    print(f"Credit purchase: user={current_user.id}, vip_level={vip_level}, "
          f"pkg={pkg.id}({pkg.name}), original=${pkg.price_usd}, final=${final_price}, "
          f"discount_rate={crud.get_vip_discount_rate(vip_level)}, provider={req.provider}", flush=True)

    # ── Stripe / PayPal routing ──
    if req.provider == "stripe":
        customer_id = stripe_utils.get_or_create_customer(current_user)
        db.commit()
        session = stripe_utils.create_checkout_session_payment(
            customer_id=customer_id,
            amount_cents=int(round(final_price * 100)),
            description=f"{pkg.name} - {pkg.credits} Credits",
            metadata={
                "type": "credit",
                "user_id": str(current_user.id),
                "package_id": str(req.package_id),
                "credits": str(pkg.credits),
                "is_first_purchase": str(pkg.is_first_purchase),
                "vip_level": str(vip_level),
                "original_price": str(pkg.price_usd),
                "final_price": str(final_price),
            },
            success_url=f"{_get_origin(request)}/pricing?credits=success&session_id={{CHECKOUT_SESSION_ID}}",
            cancel_url=f"{_get_origin(request)}/pricing?credits=cancel",
            receipt_email=current_user.email,
        )
        return {
            "provider": "stripe",
            "session_id": session["session_id"],
            "checkout_url": session["url"],
            "package": {
                "id": pkg.id,
                "name": pkg.name,
                "credits": pkg.credits,
                "price_usd": final_price,
                "original_price": pkg.price_usd,
                "vip_discount_pct": int(crud.get_vip_discount_rate(vip_level) * 100),
            },
        }

    # ── PayPal flow (unchanged) ──
    # Create a PayPal order with discounted price
    host = request.headers.get("host", "").split(":")[0]
    origin = f"https://{host}" if host else ""
    order = paypal_utils.create_credit_order(
        amount=final_price,
        description=f"{pkg.name} - {pkg.credits} Credits",
        custom_id=f"credit_{current_user.id}_{pkg.id}",
        origin=origin,
    )

    return {
        "order_id": order["id"],
        "approval_url": order["approval_url"],
        "package": {
            "id": pkg.id,
            "name": pkg.name,
            "credits": pkg.credits,
            "price_usd": final_price,
            "original_price": pkg.price_usd,
            "vip_discount_pct": int(crud.get_vip_discount_rate(vip_level) * 100),
        },
    }


@router.post("/purchase/capture")
def capture_credit_purchase(
    data: dict,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """
    After user approves the PayPal order, capture it and grant credits.
    Body: { "order_id": "...", "package_id": 2 }
    """
    order_id = data.get("order_id")
    package_id = data.get("package_id")

    if not order_id or not package_id:
        raise HTTPException(status_code=400, detail="order_id and package_id required")

    pkg = crud.get_credit_package_by_id(db, package_id)
    if not pkg:
        raise HTTPException(status_code=404, detail="Package not found")

    # Capture the PayPal order
    capture_result = paypal_utils.capture_credit_order(order_id)
    capture_status = capture_result.get("status")

    if capture_status != "COMPLETED":
        raise HTTPException(status_code=400, detail=f"Payment not completed: {capture_status}")

    # Extract transaction ID and actual captured amount from capture response
    tx_id = None
    captured_amount = None
    try:
        purchase_units = capture_result.get("purchase_units", [])
        if purchase_units:
            captures = purchase_units[0].get("payments", {}).get("captures", [])
            if captures:
                tx_id = captures[0].get("id")
                amount_obj = captures[0].get("amount", {})
                captured_amount = float(amount_obj.get("value", "0"))
    except Exception:
        tx_id = order_id

    # Fallback: if we couldn't read the captured amount, recalculate
    vip_level = current_user.is_vip if current_user.is_vip else 0
    expected_price = crud.apply_vip_discount(pkg.price_usd, vip_level)
    actual_paid = captured_amount if captured_amount and captured_amount > 0 else expected_price

    # Log if there's a discrepancy between expected and actual amount
    if captured_amount and abs(captured_amount - expected_price) > 0.01:
        print(f"WARNING: Credit purchase amount mismatch for user {current_user.id}: "
              f"captured=${captured_amount}, expected=${expected_price} "
              f"(pkg={pkg.id}, vip_level={vip_level})", flush=True)

    # Check idempotency - don't double-grant
    existing = db.query(models.CreditTransaction).filter(
        models.CreditTransaction.related_order_id == (tx_id or order_id)
    ).first()
    if existing:
        uc = crud.get_or_create_user_credit(db, current_user.id)
        return {"status": "already_processed", "credits": uc.credits}

    # Grant credits
    crud.add_credit_transaction(
        db, current_user.id, pkg.credits, "PURCHASE",
        description=f"Purchased {pkg.name} ({pkg.credits} credits)",
        related_order_id=tx_id or order_id,
    )

    # Record transaction with ACTUAL captured amount from PayPal
    new_tx = models.Transaction(
        user_id=current_user.id,
        amount=actual_paid,
        currency="USD",
        status="COMPLETED",
        provider="PAYPAL",
        external_id=tx_id or order_id,
        product_type="CREDIT",
    )
    db.add(new_tx)

    # Referral purchase rewards temporarily disabled
    # try:
    #     if current_user.referred_by_id:
    #         crud.grant_referral_credits(db, current_user.referred_by_id, actual_paid, level=1)
    #         # Level 2 referral commission temporarily disabled
    #         # referrer_l1 = crud.get_user(db, current_user.referred_by_id)
    #         # if referrer_l1 and referrer_l1.referred_by_id:
    #         #     crud.grant_referral_credits(db, referrer_l1.referred_by_id, actual_paid, level=2)
    # except Exception as e:
    #     print(f"Referral credit error: {e}")

    db.commit()

    # Grant referral first-purchase bonus to inviter (after commit so purchase count = 1)
    try:
        crud.grant_referral_first_purchase_bonus(db, current_user.id)
    except Exception as e:
        print(f"Referral first purchase bonus error: {e}")

    # Commission: grant cash commission to inviter
    try:
        from . import commission as commission_mod
        commission_mod.grant_commission(
            db, current_user.id,
            purchase_amount_usd=actual_paid,
            order_id=tx_id or order_id,
            payment_provider="PAYPAL",
            source_type="PURCHASE",
        )
    except Exception as e:
        print(f"PayPal credit: Commission grant error: {e}", flush=True)

    uc = crud.get_or_create_user_credit(db, current_user.id)
    return {"status": "success", "credits": uc.credits, "granted": pkg.credits}
