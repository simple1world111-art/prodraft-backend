"""
Promotion engine — Double Credits & Flash Sale.
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from datetime import datetime
import json
import os

from . import models, schemas, crud, auth, database, paypal_utils, stripe_utils
from .admin import get_current_admin_user

router = APIRouter(prefix="/promotions", tags=["promotions"])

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


# ─── Internal helpers ──────────────────────────────────────

def _is_type_enabled(db: Session, event_type: str) -> bool:
    """Check whether the global switch for a promotion type is ON."""
    key_map = {
        "DOUBLE": "promotion_double_enabled",
        "FLASH_SALE": "promotion_flash_sale_enabled",
    }
    key = key_map.get(event_type)
    if not key:
        return True
    row = db.query(models.SiteConfig).filter(models.SiteConfig.key == key).first()
    return row.value.lower() == "true" if row else True


def _get_active_events(db: Session, event_type: str = None):
    """Return ACTIVE events within current time window, respecting global switch."""
    now = datetime.utcnow()
    q = db.query(models.PromotionEvent).filter(
        models.PromotionEvent.status == "ACTIVE",
        models.PromotionEvent.start_at <= now,
        models.PromotionEvent.end_at > now,
    )
    if event_type:
        if not _is_type_enabled(db, event_type):
            return []
        q = q.filter(models.PromotionEvent.event_type == event_type)
    return q.all()


def _user_event_count(db: Session, user_id: int, event_id: int, since: datetime = None) -> int:
    """Count how many times a user has participated in an event (since activated_at)."""
    q = db.query(models.UserPromotionLog).filter(
        models.UserPromotionLog.user_id == user_id,
        models.UserPromotionLog.event_id == event_id,
    )
    if since:
        q = q.filter(models.UserPromotionLog.created_at >= since)
    return q.count()


def _user_purchased_packages(db: Session, user_id: int, event_id: int, since: datetime = None) -> set:
    """Return set of package_identifiers that user already purchased for this event (since activated_at)."""
    q = db.query(models.UserPromotionLog.package_identifier).filter(
        models.UserPromotionLog.user_id == user_id,
        models.UserPromotionLog.event_id == event_id,
        models.UserPromotionLog.package_identifier.isnot(None),
    )
    if since:
        q = q.filter(models.UserPromotionLog.created_at >= since)
    return {r[0] for r in q.all()}


def _check_audience(event: models.PromotionEvent, user: models.User, db: Session = None) -> bool:
    """Check whether the user matches the event's target audience."""
    audience = event.target_audience
    if audience == "ALL":
        return True
    if audience == "VIP_ONLY":
        return (user.is_vip or 0) > 0
    if audience == "NEW_USER":
        age = (datetime.utcnow() - user.created_at).total_seconds()
        return age <= 72 * 3600
    if audience == "PURCHASED" and db:
        return db.query(models.CreditTransaction).filter(
            models.CreditTransaction.user_id == user.id,
            models.CreditTransaction.type == "PURCHASE",
        ).first() is not None
    return True


def _extract_capture_tx_id(capture_result: dict, fallback: str) -> str:
    """Extract PayPal capture transaction ID."""
    try:
        pu = capture_result.get("purchase_units", [])
        if pu:
            caps = pu[0].get("payments", {}).get("captures", [])
            if caps:
                return caps[0].get("id", fallback)
    except Exception:
        pass
    return fallback


# ─── Public: Active promotions ────────────────────────────

@router.get("/active", response_model=schemas.ActivePromotionsResponse)
def get_active_promotions(
    current_user: models.User = Depends(auth.get_current_user_optional),
    db: Session = Depends(database.get_db),
):
    """Return currently active double / flash-sale events with countdown & user state."""
    now = datetime.utcnow()
    result = schemas.ActivePromotionsResponse()

    double_events = _get_active_events(db, "DOUBLE")
    flash_events = _get_active_events(db, "FLASH_SALE")
    events = double_events + flash_events

    for ev in events:
        remaining = max(int((ev.end_at - now).total_seconds()), 0)
        cfg = ev.config_dict
        max_per_user = cfg.get("max_per_user", 99)
        used = _user_event_count(db, current_user.id, ev.id, since=ev.activated_at) if current_user else 0

        purchased_pkgs = list(_user_purchased_packages(db, current_user.id, ev.id, since=ev.activated_at)) if current_user else []

        ev_out = schemas.PromotionEventOut(
            id=ev.id,
            name=ev.name,
            event_type=ev.event_type,
            status=ev.status,
            start_at=ev.start_at,
            end_at=ev.end_at,
            config=cfg,
            target_audience=ev.target_audience,
            remaining_seconds=remaining,
            user_used_count=used,
            user_remaining_chances=max(max_per_user - used, 0),
            total_participations=ev.total_participations,
            user_purchased_packages=purchased_pkgs,
        )

        if ev.event_type == "DOUBLE":
            result.double_event = ev_out
        elif ev.event_type == "FLASH_SALE":
            result.flash_event = ev_out
            for fp in cfg.get("flash_packages", []):
                discount = round((1 - fp["flash_price"] / fp["original_price"]) * 100)
                result.flash_packages.append(schemas.FlashPackageOut(
                    name=fp["name"],
                    credits=fp["credits"],
                    original_price=fp["original_price"],
                    flash_price=fp["flash_price"],
                    discount_pct=discount,
                ))

    return result


# ─── Double: Purchase ─────────────────────────────────────

@router.post("/double/purchase")
def purchase_with_double(
    req: schemas.PromotionPurchaseRequest,
    request: Request,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Create a PayPal order for a regular credit pack under the double event."""
    if not _is_type_enabled(db, "DOUBLE"):
        raise HTTPException(403, "Double promotion is currently disabled")

    doubles = _get_active_events(db, "DOUBLE")
    if not doubles:
        raise HTTPException(400, "No active double event")
    event = doubles[0]
    cfg = event.config_dict

    if not _check_audience(event, current_user, db):
        raise HTTPException(403, "You are not eligible for this event")

    # Total purchase limit per user
    max_per_user = cfg.get("max_per_user", 0)
    if max_per_user > 0:
        used = _user_event_count(db, current_user.id, event.id, since=event.activated_at)
        if used >= max_per_user:
            raise HTTPException(400, f"Purchase limit reached ({max_per_user} per user)")

    pkg = crud.get_credit_package_by_id(db, req.package_id)
    if not pkg or not pkg.is_active:
        raise HTTPException(404, "Package not found")

    # Per-package once-only limit
    pkg_ident = f"pkg_{pkg.id}"
    purchased = _user_purchased_packages(db, current_user.id, event.id, since=event.activated_at)
    if pkg_ident in purchased:
        raise HTTPException(400, "You have already purchased this package in this event")

    exclude_first = cfg.get("exclude_first_purchase", True)
    if pkg.is_first_purchase and exclude_first:
        raise HTTPException(400, "First-purchase package not eligible for double event")

    final_price = pkg.price_usd
    multiplier = cfg.get("multiplier", 2.0)
    bonus_credits = int(pkg.credits * (multiplier - 1))

    # ── Stripe / PayPal routing ──
    if req.provider == "stripe":
        customer_id = stripe_utils.get_or_create_customer(current_user)
        db.commit()
        session = stripe_utils.create_checkout_session_payment(
            customer_id=customer_id,
            amount_cents=int(round(final_price * 100)),
            description=f"[{event.name}] {pkg.name} - {pkg.credits}+{bonus_credits} Credits",
            metadata={
                "type": "double",
                "user_id": str(current_user.id),
                "event_id": str(event.id),
                "package_id": str(req.package_id),
                "base_credits": str(pkg.credits),
                "bonus_credits": str(bonus_credits),
                "multiplier": str(multiplier),
                "price_usd": str(final_price),
            },
            success_url=f"{_get_origin(request)}/pricing?promo=success&session_id={{CHECKOUT_SESSION_ID}}",
            cancel_url=f"{_get_origin(request)}/pricing?promo=cancel",
            receipt_email=current_user.email,
        )
        return {
            "provider": "stripe",
            "session_id": session["session_id"],
            "checkout_url": session["url"],
            "event_id": event.id,
            "event_name": event.name,
            "multiplier": multiplier,
            "package": {
                "id": pkg.id,
                "name": pkg.name,
                "base_credits": pkg.credits,
                "bonus_credits": bonus_credits,
                "total_credits": pkg.credits + bonus_credits,
                "price_usd": final_price,
                "original_price": pkg.price_usd,
            },
        }

    # ── PayPal flow (unchanged) ──
    order = paypal_utils.create_credit_order(
        amount=final_price,
        description=f"[{event.name}] {pkg.name} - {pkg.credits}+{bonus_credits} Credits",
        custom_id=f"promo_{event.id}_{current_user.id}_{pkg.id}",
        origin=_get_origin(request),
    )

    return {
        "order_id": order["id"],
        "approval_url": order["approval_url"],
        "event_id": event.id,
        "event_name": event.name,
        "multiplier": multiplier,
        "package": {
            "id": pkg.id,
            "name": pkg.name,
            "base_credits": pkg.credits,
            "bonus_credits": bonus_credits,
            "total_credits": pkg.credits + bonus_credits,
            "price_usd": final_price,
            "original_price": pkg.price_usd,
        },
    }


# ─── Double: Capture ──────────────────────────────────────

@router.post("/double/capture")
def capture_double_purchase(
    data: dict,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Capture the PayPal order and grant base + bonus credits (both as PURCHASE, non-expiring)."""
    order_id = data.get("order_id")
    package_id = data.get("package_id")
    event_id = data.get("event_id")

    if not all([order_id, package_id, event_id]):
        raise HTTPException(400, "order_id, package_id, event_id required")

    pkg = crud.get_credit_package_by_id(db, package_id)
    if not pkg:
        raise HTTPException(404, "Package not found")

    event = db.query(models.PromotionEvent).filter(models.PromotionEvent.id == event_id).first()
    if not event:
        raise HTTPException(404, "Event not found")

    # PayPal capture
    capture_result = paypal_utils.capture_credit_order(order_id)
    if capture_result.get("status") != "COMPLETED":
        raise HTTPException(400, f"Payment not completed: {capture_result.get('status')}")

    tx_id = _extract_capture_tx_id(capture_result, order_id)

    # Idempotency check
    existing = db.query(models.CreditTransaction).filter(
        models.CreditTransaction.related_order_id == tx_id
    ).first()
    if existing:
        uc = crud.get_or_create_user_credit(db, current_user.id)
        return {"status": "already_processed", "credits": uc.credits}

    cfg = event.config_dict
    multiplier = cfg.get("multiplier", 2.0)
    bonus_credits = int(pkg.credits * (multiplier - 1))

    # Grant base credits (PURCHASE)
    base_tx = crud.add_credit_transaction(
        db, current_user.id, pkg.credits, "PURCHASE",
        description=f"[{event.name}] {pkg.name} base",
        related_order_id=tx_id,
    )

    # Grant bonus credits (PURCHASE — paid-derived, non-expiring)
    if bonus_credits > 0:
        crud.add_credit_transaction(
            db, current_user.id, bonus_credits, "PURCHASE",
            description=f"[{event.name}] x{multiplier} bonus +{bonus_credits}",
            related_order_id=f"{tx_id}_bonus",
        )

    # Promotion log
    actual_paid = pkg.price_usd
    log = models.UserPromotionLog(
        user_id=current_user.id,
        event_id=event.id,
        base_credits=pkg.credits,
        bonus_credits=bonus_credits,
        total_credits=pkg.credits + bonus_credits,
        paid_usd=actual_paid,
        package_name=pkg.name,
        package_identifier=f"pkg_{pkg.id}",
        credit_tx_id=base_tx.id,
        paypal_order_id=tx_id,
    )
    db.add(log)

    # Update event stats
    event.total_participations += 1
    event.total_bonus_credits += bonus_credits
    event.total_revenue_usd += actual_paid

    # Record in transactions table
    new_tx = models.Transaction(
        user_id=current_user.id,
        amount=actual_paid,
        currency="USD",
        status="COMPLETED",
        provider="PAYPAL",
        external_id=tx_id,
        product_type="CREDIT",
    )
    db.add(new_tx)
    db.commit()

    uc = crud.get_or_create_user_credit(db, current_user.id)
    return {
        "status": "success",
        "credits": uc.credits,
        "base_credits": pkg.credits,
        "bonus_credits": bonus_credits,
        "total_granted": pkg.credits + bonus_credits,
        "event_name": event.name,
        "multiplier": multiplier,
    }


# ─── Flash Sale: Purchase ─────────────────────────────────

@router.post("/flash/purchase")
def purchase_flash_sale(
    req: schemas.PromotionPurchaseRequest,
    request: Request,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Create a PayPal order for a flash-sale exclusive package."""
    if not _is_type_enabled(db, "FLASH_SALE"):
        raise HTTPException(403, "Flash sale is currently disabled")

    flashes = _get_active_events(db, "FLASH_SALE")
    if not flashes:
        raise HTTPException(400, "No active flash sale")
    event = flashes[0]
    cfg = event.config_dict

    if not _check_audience(event, current_user, db):
        raise HTTPException(403, "Not eligible")

    # Total purchase limit per user
    max_per_user = cfg.get("max_per_user", 0)
    if max_per_user > 0:
        used = _user_event_count(db, current_user.id, event.id, since=event.activated_at)
        if used >= max_per_user:
            raise HTTPException(400, f"Purchase limit reached ({max_per_user} per user)")

    flash_packages = cfg.get("flash_packages", [])
    idx = req.flash_package_index
    if idx is None or idx < 0 or idx >= len(flash_packages):
        raise HTTPException(400, "Invalid flash package index")

    # Per-package once-only limit
    pkg_ident = f"flash_{idx}"
    purchased = _user_purchased_packages(db, current_user.id, event.id, since=event.activated_at)
    if pkg_ident in purchased:
        raise HTTPException(400, "You have already purchased this flash package")

    fp = flash_packages[idx]
    flash_price = fp["flash_price"]
    credits_amount = fp["credits"]
    name = fp["name"]

    # ── Stripe / PayPal routing ──
    if req.provider == "stripe":
        customer_id = stripe_utils.get_or_create_customer(current_user)
        db.commit()
        session = stripe_utils.create_checkout_session_payment(
            customer_id=customer_id,
            amount_cents=int(round(flash_price * 100)),
            description=f"[{event.name}] {name} - {credits_amount} Credits",
            metadata={
                "type": "flash",
                "user_id": str(current_user.id),
                "event_id": str(event.id),
                "flash_index": str(idx),
                "credits": str(credits_amount),
                "flash_price": str(flash_price),
                "package_name": name,
            },
            success_url=f"{_get_origin(request)}/pricing?promo=success&session_id={{CHECKOUT_SESSION_ID}}",
            cancel_url=f"{_get_origin(request)}/pricing?promo=cancel",
            receipt_email=current_user.email,
        )
        return {
            "provider": "stripe",
            "session_id": session["session_id"],
            "checkout_url": session["url"],
            "event_id": event.id,
            "event_name": event.name,
            "flash_package": {
                "index": idx,
                "name": name,
                "credits": credits_amount,
                "flash_price": flash_price,
                "original_price": fp["original_price"],
                "discount_pct": round((1 - flash_price / fp["original_price"]) * 100),
            },
        }

    # ── PayPal flow (unchanged) ──
    order = paypal_utils.create_credit_order(
        amount=flash_price,
        description=f"[{event.name}] {name} - {credits_amount} Credits",
        custom_id=f"flash_{event.id}_{current_user.id}_{idx}",
        origin=_get_origin(request),
    )

    return {
        "order_id": order["id"],
        "approval_url": order["approval_url"],
        "event_id": event.id,
        "event_name": event.name,
        "flash_package": {
            "index": idx,
            "name": name,
            "credits": credits_amount,
            "flash_price": flash_price,
            "original_price": fp["original_price"],
            "discount_pct": round((1 - flash_price / fp["original_price"]) * 100),
        },
    }


# ─── Flash Sale: Capture ──────────────────────────────────

@router.post("/flash/capture")
def capture_flash_purchase(
    data: dict,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Capture flash-sale payment and grant credits (PURCHASE type, non-expiring)."""
    order_id = data.get("order_id")
    event_id = data.get("event_id")
    flash_index = data.get("flash_package_index")

    if not all([order_id, event_id]) or flash_index is None:
        raise HTTPException(400, "order_id, event_id, flash_package_index required")

    event = db.query(models.PromotionEvent).filter(models.PromotionEvent.id == event_id).first()
    if not event:
        raise HTTPException(404, "Event not found")

    cfg = event.config_dict
    flash_packages = cfg.get("flash_packages", [])
    if flash_index < 0 or flash_index >= len(flash_packages):
        raise HTTPException(400, "Invalid flash package index")

    fp = flash_packages[flash_index]

    # PayPal capture
    capture_result = paypal_utils.capture_credit_order(order_id)
    if capture_result.get("status") != "COMPLETED":
        raise HTTPException(400, f"Payment not completed: {capture_result.get('status')}")

    tx_id = _extract_capture_tx_id(capture_result, order_id)

    # Idempotency
    existing = db.query(models.CreditTransaction).filter(
        models.CreditTransaction.related_order_id == tx_id
    ).first()
    if existing:
        uc = crud.get_or_create_user_credit(db, current_user.id)
        return {"status": "already_processed", "credits": uc.credits}

    # Grant credits
    credit_tx = crud.add_credit_transaction(
        db, current_user.id, fp["credits"], "PURCHASE",
        description=f"[{event.name}] {fp['name']} flash sale",
        related_order_id=tx_id,
    )

    # Promotion log
    log = models.UserPromotionLog(
        user_id=current_user.id,
        event_id=event.id,
        base_credits=fp["credits"],
        bonus_credits=0,
        total_credits=fp["credits"],
        paid_usd=fp["flash_price"],
        package_name=fp["name"],
        package_identifier=f"flash_{flash_index}",
        credit_tx_id=credit_tx.id,
        paypal_order_id=tx_id,
    )
    db.add(log)

    event.total_participations += 1
    event.total_revenue_usd += fp["flash_price"]

    new_tx = models.Transaction(
        user_id=current_user.id,
        amount=fp["flash_price"],
        currency="USD",
        status="COMPLETED",
        provider="PAYPAL",
        external_id=tx_id,
        product_type="CREDIT",
    )
    db.add(new_tx)
    db.commit()

    uc = crud.get_or_create_user_credit(db, current_user.id)
    return {
        "status": "success",
        "credits": uc.credits,
        "granted": fp["credits"],
        "flash_price": fp["flash_price"],
        "event_name": event.name,
    }


# ─── Admin: Global switches ──────────────────────────────

@router.get("/admin/switches")
def admin_get_switches(
    current_user: models.User = Depends(get_current_admin_user),
    db: Session = Depends(database.get_db),
):
    """Admin: query the global on/off state for double / flash-sale."""
    return {
        "double_enabled": _is_type_enabled(db, "DOUBLE"),
        "flash_sale_enabled": _is_type_enabled(db, "FLASH_SALE"),
    }


@router.put("/admin/switches")
def admin_update_switches(
    data: dict,
    current_user: models.User = Depends(get_current_admin_user),
    db: Session = Depends(database.get_db),
):
    """Admin: toggle double / flash-sale switches independently.
    Body: {"double_enabled": true/false, "flash_sale_enabled": true/false}
    """
    key_map = {
        "double_enabled": "promotion_double_enabled",
        "flash_sale_enabled": "promotion_flash_sale_enabled",
    }
    updated = {}
    for field, config_key in key_map.items():
        if field in data:
            val = str(data[field]).lower()
            row = db.query(models.SiteConfig).filter(
                models.SiteConfig.key == config_key
            ).first()
            if row:
                row.value = val
            else:
                db.add(models.SiteConfig(key=config_key, value=val))
            updated[field] = val == "true"

            # When switch is turned OFF, cancel all ACTIVE events of that type
            if val != "true":
                type_map = {
                    "double_enabled": "DOUBLE",
                    "flash_sale_enabled": "FLASH_SALE",
                }
                event_type = type_map.get(field)
                if event_type:
                    cancelled = db.query(models.PromotionEvent).filter(
                        models.PromotionEvent.event_type == event_type,
                        models.PromotionEvent.status == "ACTIVE",
                    ).update({"status": "CANCELLED"})
                    if cancelled:
                        updated[f"{field}_cancelled_events"] = cancelled

    db.commit()
    return updated


# ─── Admin: Event CRUD ────────────────────────────────────

@router.post("/admin/create")
def admin_create_event(
    req: schemas.PromotionEventCreate,
    current_user: models.User = Depends(get_current_admin_user),
    db: Session = Depends(database.get_db),
):
    """Admin: create a promotion event."""
    if req.event_type not in ("DOUBLE", "FLASH_SALE"):
        raise HTTPException(400, "event_type must be DOUBLE or FLASH_SALE")
    if req.end_at <= req.start_at:
        raise HTTPException(400, "end_at must be after start_at")

    event = models.PromotionEvent(
        name=req.name,
        event_type=req.event_type,
        start_at=req.start_at,
        end_at=req.end_at,
        config=json.dumps(req.config),
        target_audience=req.target_audience,
        status="SCHEDULED",
        activated_at=None,
    )
    db.add(event)
    db.commit()
    db.refresh(event)
    return {"id": event.id, "status": event.status}


@router.get("/admin/list")
def admin_list_events(
    current_user: models.User = Depends(get_current_admin_user),
    db: Session = Depends(database.get_db),
):
    """Admin: list all promotion events."""
    events = db.query(models.PromotionEvent).order_by(
        models.PromotionEvent.start_at.desc()
    ).all()
    result = []
    for ev in events:
        result.append({
            "id": ev.id,
            "name": ev.name,
            "event_type": ev.event_type,
            "status": ev.status,
            "start_at": ev.start_at.isoformat(),
            "end_at": ev.end_at.isoformat(),
            "config": ev.config_dict,
            "target_audience": ev.target_audience,
            "activated_at": ev.activated_at.isoformat() if ev.activated_at else None,
            "total_participations": ev.total_participations,
            "total_bonus_credits": ev.total_bonus_credits,
            "total_revenue_usd": ev.total_revenue_usd,
        })
    return result


@router.put("/admin/{event_id}/status")
def admin_update_event_status(
    event_id: int,
    data: dict,
    current_user: models.User = Depends(get_current_admin_user),
    db: Session = Depends(database.get_db),
):
    """Admin: manually change event status (ACTIVE / CANCELLED / ENDED)."""
    new_status = data.get("status")
    if new_status not in ("SCHEDULED", "ACTIVE", "ENDED", "CANCELLED"):
        raise HTTPException(400, "Invalid status")

    event = db.query(models.PromotionEvent).filter(models.PromotionEvent.id == event_id).first()
    if not event:
        raise HTTPException(404, "Event not found")

    event.status = new_status
    if new_status == "ACTIVE":
        event.activated_at = datetime.utcnow()
    db.commit()
    return {"id": event.id, "status": event.status}


@router.put("/admin/{event_id}/update")
def admin_update_event(
    event_id: int,
    data: dict,
    current_user: models.User = Depends(get_current_admin_user),
    db: Session = Depends(database.get_db),
):
    """Admin: update event name, dates, config, audience."""
    event = db.query(models.PromotionEvent).filter(models.PromotionEvent.id == event_id).first()
    if not event:
        raise HTTPException(404, "Event not found")

    if "name" in data:
        event.name = str(data["name"]).strip()
    if "target_audience" in data:
        if data["target_audience"] not in ("ALL", "VIP_ONLY", "NEW_USER", "PURCHASED"):
            raise HTTPException(400, "Invalid target_audience")
        event.target_audience = data["target_audience"]
    if "start_at" in data:
        event.start_at = datetime.fromisoformat(data["start_at"])
    if "end_at" in data:
        event.end_at = datetime.fromisoformat(data["end_at"])
    if "config" in data:
        if not isinstance(data["config"], dict):
            raise HTTPException(400, "config must be a JSON object")
        event.config = json.dumps(data["config"])

    if event.end_at <= event.start_at:
        raise HTTPException(400, "end_at must be after start_at")

    # Auto-recalculate status when dates change (e.g. revive an ENDED event)
    if "start_at" in data or "end_at" in data:
        now = datetime.utcnow()
        if event.start_at <= now < event.end_at:
            # Current time is within the new window → activate
            if event.status in ("SCHEDULED", "ENDED"):
                event.status = "ACTIVE"
                event.activated_at = now
        elif now < event.start_at:
            # Event is in the future → schedule
            if event.status in ("ACTIVE", "ENDED"):
                event.status = "SCHEDULED"
                event.activated_at = None

    db.commit()
    db.refresh(event)
    return {
        "id": event.id,
        "name": event.name,
        "event_type": event.event_type,
        "status": event.status,
        "start_at": event.start_at.isoformat(),
        "end_at": event.end_at.isoformat(),
        "config": event.config_dict,
        "target_audience": event.target_audience,
    }


@router.get("/admin/{event_id}/stats")
def admin_event_stats(
    event_id: int,
    current_user: models.User = Depends(get_current_admin_user),
    db: Session = Depends(database.get_db),
):
    """Admin: view detailed stats for a single event."""
    event = db.query(models.PromotionEvent).filter(models.PromotionEvent.id == event_id).first()
    if not event:
        raise HTTPException(404, "Event not found")

    logs = db.query(models.UserPromotionLog).filter(
        models.UserPromotionLog.event_id == event_id
    ).all()

    unique_users = len(set(l.user_id for l in logs))

    return {
        "event_id": event.id,
        "event_name": event.name,
        "event_type": event.event_type,
        "status": event.status,
        "total_purchases": len(logs),
        "unique_users": unique_users,
        "total_revenue_usd": round(sum(l.paid_usd for l in logs), 2),
        "total_base_credits": sum(l.base_credits for l in logs),
        "total_bonus_credits": sum(l.bonus_credits for l in logs),
        "avg_paid_per_user": round(sum(l.paid_usd for l in logs) / unique_users, 2) if unique_users else 0,
    }


# ─── Scheduler helper ─────────────────────────────────────

def auto_update_event_statuses(db: Session):
    """Called periodically: SCHEDULED→ACTIVE when start_at reached, ACTIVE→ENDED when end_at passed,
    ENDED→ACTIVE when dates have been updated to a current window."""
    now = datetime.utcnow()

    # SCHEDULED → ACTIVE (only if global switch is ON for that type)
    scheduled = db.query(models.PromotionEvent).filter(
        models.PromotionEvent.status == "SCHEDULED",
        models.PromotionEvent.start_at <= now,
    ).all()
    for ev in scheduled:
        if _is_type_enabled(db, ev.event_type):
            ev.status = "ACTIVE"
            ev.activated_at = now
        # If switch is off, leave it as SCHEDULED — will activate once switch is turned on

    # ACTIVE → ENDED (always end expired events regardless of switch)
    db.query(models.PromotionEvent).filter(
        models.PromotionEvent.status == "ACTIVE",
        models.PromotionEvent.end_at <= now,
    ).update({"status": "ENDED"})

    db.commit()
