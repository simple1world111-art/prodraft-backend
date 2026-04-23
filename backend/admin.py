from fastapi import APIRouter, Depends, HTTPException, Header, Query
from sqlalchemy.orm import Session
from sqlalchemy import func, distinct, desc, case, cast, or_, Date as SADate
from datetime import datetime, timedelta, date, timezone
from typing import List, Optional
import os

from . import models, schemas, database, auth, crud
import json as _json

def _utc_now() -> datetime:
    """Return current UTC time as naive datetime."""
    return datetime.utcnow()


def _utc_today_start() -> datetime:
    """Return start of today in UTC (midnight UTC) as naive datetime."""
    now = datetime.utcnow()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _parse_since(since: Optional[str]) -> Optional[datetime]:
    """Parse a 'since' date string (treated as UTC) and return naive UTC datetime for DB queries."""
    if not since:
        return None
    try:
        return datetime.strptime(since, "%Y-%m-%d")
    except ValueError:
        return None


def _utc_date(col):
    """Extract UTC date from a datetime column for grouping."""
    return cast(col, SADate)


def _email_user_or_deleted(user_id_col, email_subq):
    """Filter: user_id belongs to an email user OR is NULL (deleted email user).
    Revenue/credit stats should only include email users, but once recorded,
    they persist even after account deletion (user_id set to NULL)."""
    return or_(user_id_col.in_(email_subq), user_id_col.is_(None))


router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    responses={404: {"description": "Not found"}},
)

# --- Role Based Access Control ---

async def get_current_admin_user(current_user: models.User = Depends(auth.get_current_user)):
    if current_user.role not in ["admin", "moderator"]:
        raise HTTPException(status_code=403, detail="Not authorized. Admin or Moderator role required.")
    return current_user

async def verify_admin_role(user: models.User = Depends(get_current_admin_user)):
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Super Admin privilege required.")
    return user

async def verify_moderator_role(user: models.User = Depends(get_current_admin_user)):
    if user.role not in ["admin", "moderator"]:
        raise HTTPException(status_code=403, detail="Moderator privilege required.")
    return user

# --- Dashboard Stats (Admin Only) ---

@router.get("/stats")
def get_dashboard_stats(db: Session = Depends(database.get_db), current_admin: models.User = Depends(verify_admin_role)):
    now = _utc_now()
    today_start = _utc_today_start()
    yesterday_start = today_start - timedelta(days=1)
    month_start = datetime(now.year, now.month, 1)
    
    # Email-only user base query
    def user_q():
        return db.query(models.User).filter(models.User.email.isnot(None))
    email_subq = db.query(models.User.id).filter(models.User.email.isnot(None)).subquery()

    # 1. User Stats (email users only)
    total_users = user_q().count()
    new_users_today = user_q().filter(models.User.created_at >= today_start).count()
    new_users_month = user_q().filter(models.User.created_at >= month_start).count()
    
    # 2. Activity (multi-signal DAU / MAU)
    dau_login = set(uid for (uid,) in db.query(distinct(models.UserLoginLog.user_id)).filter(
        models.UserLoginLog.login_time >= today_start, models.UserLoginLog.user_id.in_(email_subq)).all())
    dau_task = set(uid for (uid,) in db.query(distinct(models.Task.user_id)).filter(
        models.Task.created_at >= today_start, models.Task.user_id.in_(email_subq)).all())
    dau_active = set(uid for (uid,) in db.query(models.User.id).filter(
        models.User.last_login_at >= today_start, models.User.email.isnot(None)).all())
    dau = len(dau_login | dau_task | dau_active)

    mau_login = set(uid for (uid,) in db.query(distinct(models.UserLoginLog.user_id)).filter(
        models.UserLoginLog.login_time >= month_start, models.UserLoginLog.user_id.in_(email_subq)).all())
    mau_task = set(uid for (uid,) in db.query(distinct(models.Task.user_id)).filter(
        models.Task.created_at >= month_start, models.Task.user_id.in_(email_subq)).all())
    mau = len(mau_login | mau_task)

    # Retention (Next Day) — multi-signal
    users_registered_yesterday = user_q().filter(
        models.User.created_at >= yesterday_start,
        models.User.created_at < today_start
    ).with_entities(models.User.id).all()
    user_ids_yesterday = [u.id for u in users_registered_yesterday]
    
    retention_rate = 0.0
    if user_ids_yesterday:
        today_active = dau_login | dau_task | dau_active
        retained = today_active & set(user_ids_yesterday)
        retention_rate = (len(retained) / len(user_ids_yesterday)) * 100
    
    # 3. Revenue (email users only, includes deleted email users whose user_id is NULL)
    _rev_filter = _email_user_or_deleted(models.Transaction.user_id, email_subq)
    total_revenue = db.query(func.sum(models.Transaction.amount)).filter(
        models.Transaction.status == 'COMPLETED',
        _rev_filter,
    ).scalar() or 0.0
    revenue_today = db.query(func.sum(models.Transaction.amount)).filter(
        models.Transaction.status == 'COMPLETED',
        models.Transaction.created_at >= today_start,
        _rev_filter,
    ).scalar() or 0.0

    # Revenue by provider
    _revenue_by_provider_rows = db.query(
        models.Transaction.provider,
        func.sum(models.Transaction.amount),
    ).filter(
        models.Transaction.status == 'COMPLETED',
        _rev_filter,
    ).group_by(models.Transaction.provider).all()
    revenue_by_provider = {(row[0] or "PAYPAL"): round(row[1] or 0, 2) for row in _revenue_by_provider_rows}

    # New Paid Users (First purchase today — only active users)
    paid_users_today_query = db.query(distinct(models.Transaction.user_id)).filter(
        models.Transaction.status == 'COMPLETED',
        models.Transaction.created_at >= today_start,
        models.Transaction.user_id.in_(email_subq),
    )
    paid_users_before_query = db.query(distinct(models.Transaction.user_id)).filter(
        models.Transaction.status == 'COMPLETED',
        models.Transaction.created_at < today_start,
        models.Transaction.user_id.in_(email_subq),
    )
    new_paid_users = paid_users_today_query.except_(paid_users_before_query).count()
    
    # 4. Tasks (email users only)
    total_tasks = db.query(models.Task).filter(models.Task.user_id.in_(email_subq)).count()
    tasks_today = db.query(models.Task).filter(
        models.Task.created_at >= today_start,
        models.Task.user_id.in_(email_subq)
    ).count()

    return {
        "users": {
            "total": total_users,
            "new_today": new_users_today,
            "new_month": new_users_month,
            "dau": dau,
            "mau": mau,
            "retention_rate_next_day": round(retention_rate, 2),
            "new_paid_users": new_paid_users
        },
        "revenue": {
            "total": round(total_revenue, 2),
            "today": round(revenue_today, 2),
            "by_provider": revenue_by_provider
        },
        "usage": {
            "total_generations": total_tasks,
            "generations_today": tasks_today
        }
    }

# --- User Management (Admin Only) ---

@router.get("/users")
def list_users(
    skip: int = 0, 
    limit: int = 50, 
    search: Optional[str] = None, 
    db: Session = Depends(database.get_db), 
    current_admin: models.User = Depends(verify_admin_role)
):
    query = db.query(models.User).filter(models.User.email.isnot(None))
    if search:
        if search.isdigit():
            query = query.filter(models.User.id == int(search))
        else:
            # Search by mobile OR email
            query = query.filter(
                or_(
                    models.User.mobile.contains(search),
                    models.User.email.contains(search)
                )
            )
    total = query.count()
    users = query.order_by(models.User.created_at.desc()).offset(skip).limit(limit).all()

    # Get actual task counts for these users in one query
    user_ids = [u.id for u in users]
    task_counts = {}
    credit_balances = {}
    if user_ids:
        rows = db.query(
            models.Task.user_id, func.count(models.Task.id)
        ).filter(models.Task.user_id.in_(user_ids)).group_by(models.Task.user_id).all()
        task_counts = {uid: cnt for uid, cnt in rows}

        # Get credit balances for these users
        credit_rows = db.query(
            models.UserCredit.user_id, models.UserCredit.credits
        ).filter(models.UserCredit.user_id.in_(user_ids)).all()
        credit_balances = {uid: credits for uid, credits in credit_rows}

    # Resolve IP addresses to countries via GeoIP
    ip_country_map = {}
    ips_to_resolve = set()
    for u in users:
        if u.last_login_ip:
            ips_to_resolve.add(u.last_login_ip)
    if ips_to_resolve:
        try:
            import geoip2.database
            mmdb_path = os.path.join(os.path.dirname(__file__), "GeoLite2-Country.mmdb")
            if not os.path.exists(mmdb_path):
                mmdb_path = "GeoLite2-Country.mmdb"
            if os.path.exists(mmdb_path):
                with geoip2.database.Reader(mmdb_path) as reader:
                    for ip in ips_to_resolve:
                        try:
                            resp = reader.country(ip)
                            ip_country_map[ip] = {
                                "country_code": resp.country.iso_code or "Unknown",
                                "country_name": resp.country.name or "Unknown",
                            }
                        except Exception:
                            ip_country_map[ip] = {"country_code": "Unknown", "country_name": "Unknown"}
        except ImportError:
            pass

    # Build response with task_count, credits, and country injected
    items = []
    for u in users:
        user_data = schemas.User.model_validate(u).model_dump(mode="json")
        user_data["task_count"] = task_counts.get(u.id, 0)
        user_data["credits"] = credit_balances.get(u.id, 0)
        country_info = ip_country_map.get(u.last_login_ip)
        user_data["country_code"] = country_info["country_code"] if country_info else None
        user_data["country_name"] = country_info["country_name"] if country_info else None
        items.append(user_data)

    return {"total": total, "items": items}

@router.put("/users/{user_id}/ban")
def ban_user(
    user_id: int, 
    reason: str = Query(..., description="Reason for ban"),
    db: Session = Depends(database.get_db), 
    current_admin: models.User = Depends(verify_admin_role)
):
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user:
         raise HTTPException(status_code=404, detail="User not found")
    
    # Prevent self-ban or banning other admins
    if user.id == current_admin.id:
        raise HTTPException(status_code=400, detail="Cannot ban yourself")
    if user.role == "admin":
        raise HTTPException(status_code=403, detail="Cannot ban another admin")

    user.is_banned = True
    user.ban_reason = reason
    db.commit()
    return {"status": "success", "message": f"User {user_id} banned"}

@router.put("/users/{user_id}/unban")
def unban_user(
    user_id: int, 
    db: Session = Depends(database.get_db), 
    current_admin: models.User = Depends(verify_admin_role)
):
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user:
         raise HTTPException(status_code=404, detail="User not found")
    
    user.is_banned = False
    user.ban_reason = None
    db.commit()
    return {"status": "success", "message": f"User {user_id} unbanned"}

# --- Content Moderation (Moderator & Admin) ---

@router.get("/tasks")
def list_tasks_for_moderation(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: Optional[str] = None,
    db: Session = Depends(database.get_db),
    current_mod: models.User = Depends(verify_moderator_role)
):
    """List all public tasks from all users (including those without email) with pagination."""
    query = db.query(models.Task).filter(models.Task.is_public == True)
    if status:
        query = query.filter(models.Task.audit_status == status)
    total = query.count()
    tasks = query.order_by(models.Task.created_at.desc()).offset((page - 1) * page_size).limit(page_size).all()

    result = []
    for t in tasks:
        owner = db.query(models.User).filter(models.User.id == t.user_id).first()
        result.append({
            "id": t.id,
            "user_id": t.user_id,
            "user_name": (owner.email or owner.mobile or owner.google_id or f"User#{t.user_id}") if owner else f"User#{t.user_id}",
            "type": t.type,
            "status": t.status,
            "prompt": t.prompt if t.prompt else None,
            "is_public": t.is_public,
            "audit_status": t.audit_status,
            "input_image_url": t.input_image_url,
            "output_url": t.output_url,
            "created_at": t.created_at.isoformat() if t.created_at else None,
        })
    return {"total": total, "items": result, "page": page, "page_size": page_size}

@router.put("/tasks/{task_id}/audit")
def audit_task(
    task_id: int, 
    action: str = Query(..., pattern="^(ban|restore|make_private)$"),
    db: Session = Depends(database.get_db), 
    current_mod: models.User = Depends(verify_moderator_role)
):
    task = db.query(models.Task).filter(models.Task.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    
    if action == "ban":
        task.audit_status = "BANNED"
    elif action == "restore":
        task.audit_status = "NORMAL"
    elif action == "make_private":
        task.is_public = False
        
    db.commit()
    return {"status": "success", "new_status": task.audit_status, "is_public": task.is_public}


@router.get("/stats/daily-registrations", response_model=List[schemas.DailyStats])
def get_daily_registrations_stats(
    year: int,
    month: int,
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    return crud.get_daily_registrations(db, year, month)


# --- Country Stats ---

@router.get("/stats/country-distribution", response_model=List[schemas.CountryStat])
def get_country_distribution(
    since: Optional[str] = Query(None, description="ISO date cutoff, e.g. 2026-02-16"),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    since_dt = _parse_since(since)

    try:
        import geoip2.database
        from collections import Counter
        
        # Look for GeoLite2-Country.mmdb in current dir or backend dir
        mmdb_path = "GeoLite2-Country.mmdb"
        if not os.path.exists(mmdb_path):
             mmdb_path = os.path.join("backend", "GeoLite2-Country.mmdb")
        
        if not os.path.exists(mmdb_path):
             return []

        # Build user_id -> best IP mapping
        # 1) Users with last_login_ip on User model
        user_q = db.query(models.User.id, models.User.last_login_ip).filter(
            models.User.email.isnot(None)
        )
        if since_dt:
            user_q = user_q.filter(models.User.created_at >= since_dt)
        all_users = user_q.all()

        user_ip_map = {}
        users_missing_ip = []
        for uid, lip in all_users:
            if lip:
                user_ip_map[uid] = lip
            else:
                users_missing_ip.append(uid)

        # 2) For users without last_login_ip, get latest real IP from login logs
        if users_missing_ip:
            from sqlalchemy import func as sa_func
            # Subquery: max login_time per user (exclude "session" placeholder IPs)
            latest_sq = db.query(
                models.UserLoginLog.user_id,
                sa_func.max(models.UserLoginLog.login_time).label("max_t")
            ).filter(
                models.UserLoginLog.user_id.in_(users_missing_ip),
                models.UserLoginLog.ip_address.isnot(None),
                models.UserLoginLog.ip_address != '',
                models.UserLoginLog.ip_address != 'session'
            ).group_by(models.UserLoginLog.user_id).subquery()

            rows = db.query(
                models.UserLoginLog.user_id, models.UserLoginLog.ip_address
            ).join(
                latest_sq,
                (models.UserLoginLog.user_id == latest_sq.c.user_id) &
                (models.UserLoginLog.login_time == latest_sq.c.max_t)
            ).all()
            for uid, ip in rows:
                if uid not in user_ip_map:
                    user_ip_map[uid] = ip

        country_counter = Counter()
        
        with geoip2.database.Reader(mmdb_path) as reader:
            for uid, ip in user_ip_map.items():
                try:
                    response = reader.country(ip)
                    c_code = response.country.iso_code or "Unknown"
                    c_name = response.country.name or "Unknown"
                    country_counter[(c_code, c_name)] += 1
                except Exception:
                    country_counter[("Unknown", "Unknown")] += 1

        # Count users with no IP data at all as "Unknown"
        users_no_ip_count = len(all_users) - len(user_ip_map)
        if users_no_ip_count > 0:
            country_counter[("Unknown", "Unknown")] += users_no_ip_count
        
        result = []
        for (code, name), count in country_counter.most_common():
            result.append(schemas.CountryStat(country_code=code, country_name=name, user_count=count))
            
        return result
    except ImportError:
        print("geoip2 not installed")
        return []
    except Exception as e:
        print(f"Error processing country stats: {e}")
        return []


@router.get("/stats/payment-by-country", response_model=List[schemas.PaymentCountryStat])
def get_payment_by_country(
    since: Optional[str] = Query(None, description="ISO date cutoff, e.g. 2026-02-16"),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Return completed payment amounts grouped by user country (via GeoIP)."""
    since_dt = _parse_since(since)
    try:
        import geoip2.database
        from collections import defaultdict

        mmdb_path = "GeoLite2-Country.mmdb"
        if not os.path.exists(mmdb_path):
            mmdb_path = os.path.join("backend", "GeoLite2-Country.mmdb")
        if not os.path.exists(mmdb_path):
            return []

        # Get completed transactions with user ids
        tx_q = db.query(
            models.Transaction.user_id,
            models.Transaction.amount
        ).filter(models.Transaction.status == "COMPLETED")
        if since_dt:
            tx_q = tx_q.filter(models.Transaction.created_at >= since_dt)
        transactions = tx_q.all()

        if not transactions:
            return []

        # Aggregate amount per user
        user_amounts: dict[int, float] = defaultdict(float)
        user_tx_count: dict[int, int] = defaultdict(int)
        for uid, amt in transactions:
            if uid is not None:
                user_amounts[uid] += float(amt)
                user_tx_count[uid] += 1

        user_ids = list(user_amounts.keys())
        if not user_ids:
            return []

        # Build user_id -> IP mapping
        user_rows = db.query(models.User.id, models.User.last_login_ip).filter(
            models.User.id.in_(user_ids)
        ).all()

        user_ip_map = {}
        users_missing_ip = []
        for uid, lip in user_rows:
            if lip:
                user_ip_map[uid] = lip
            else:
                users_missing_ip.append(uid)

        if users_missing_ip:
            from sqlalchemy import func as sa_func
            latest_sq = db.query(
                models.UserLoginLog.user_id,
                sa_func.max(models.UserLoginLog.login_time).label("max_t")
            ).filter(
                models.UserLoginLog.user_id.in_(users_missing_ip),
                models.UserLoginLog.ip_address.isnot(None),
                models.UserLoginLog.ip_address != '',
                models.UserLoginLog.ip_address != 'session'
            ).group_by(models.UserLoginLog.user_id).subquery()

            rows = db.query(
                models.UserLoginLog.user_id, models.UserLoginLog.ip_address
            ).join(
                latest_sq,
                (models.UserLoginLog.user_id == latest_sq.c.user_id) &
                (models.UserLoginLog.login_time == latest_sq.c.max_t)
            ).all()
            for uid, ip in rows:
                if uid not in user_ip_map:
                    user_ip_map[uid] = ip

        # GeoIP resolve and aggregate
        country_amount: dict[tuple, float] = defaultdict(float)
        country_tx_count: dict[tuple, int] = defaultdict(int)

        with geoip2.database.Reader(mmdb_path) as reader:
            for uid in user_amounts:
                ip = user_ip_map.get(uid)
                if not ip:
                    key = ("Unknown", "Unknown")
                else:
                    try:
                        response = reader.country(ip)
                        key = (response.country.iso_code or "Unknown", response.country.name or "Unknown")
                    except Exception:
                        key = ("Unknown", "Unknown")
                country_amount[key] += user_amounts[uid]
                country_tx_count[key] += user_tx_count[uid]

        result = sorted(
            [
                schemas.PaymentCountryStat(
                    country_code=code,
                    country_name=name,
                    total_amount=round(amt, 2),
                    transaction_count=country_tx_count[(code, name)]
                )
                for (code, name), amt in country_amount.items()
            ],
            key=lambda x: x.total_amount,
            reverse=True
        )
        return result
    except ImportError:
        print("geoip2 not installed")
        return []
    except Exception as e:
        print(f"Error processing payment country stats: {e}")
        return []

# --- Chat Moderation ---

@router.get("/chat/messages", response_model=List[schemas.ChatMessage])
def list_chat_messages(
    skip: int = 0, 
    limit: int = 50, 
    db: Session = Depends(database.get_db), 
    current_admin: models.User = Depends(verify_moderator_role)
):
    query = db.query(models.ChatMessage).order_by(models.ChatMessage.created_at.desc())
    messages = query.offset(skip).limit(limit).all()
    
    results = []
    for m in messages:
        sender = m.user
        results.append({
            "id": m.id,
            "content": m.content,
            "user_id": m.user_id,
            "created_at": m.created_at,
            "user_mobile": sender.mobile if sender else "Unknown",
            "user_vip": sender.is_vip if sender else 0,
            "is_hidden": m.is_hidden
        })
    return results

@router.put("/chat/messages/{message_id}/hide")
def hide_chat_message(
    message_id: int, 
    db: Session = Depends(database.get_db), 
    current_admin: models.User = Depends(verify_moderator_role)
):
    msg = db.query(models.ChatMessage).filter(models.ChatMessage.id == message_id).first()
    if not msg:
        raise HTTPException(status_code=404, detail="Message not found")
        
    msg.is_hidden = True
    db.commit()
    return {"status": "success", "message": "Message hidden"}

@router.put("/chat/messages/{message_id}/unhide")
def unhide_chat_message(
    message_id: int, 
    db: Session = Depends(database.get_db), 
    current_admin: models.User = Depends(verify_moderator_role)
):
    msg = db.query(models.ChatMessage).filter(models.ChatMessage.id == message_id).first()
    if not msg:
        raise HTTPException(status_code=404, detail="Message not found")
        
    msg.is_hidden = False
    db.commit()
    return {"status": "success", "message": "Message restored"}

@router.get("/users/{user_id}/tasks", response_model=List[schemas.Task])
def get_user_tasks(
    user_id: int,
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    tasks = db.query(models.Task).filter(models.Task.user_id == user_id).order_by(models.Task.created_at.desc()).offset(skip).limit(limit).all()
    return tasks

@router.get("/user-tasks-search", response_model=List[schemas.Task])
def search_user_tasks(
    keyword: str = Query(..., min_length=1),
    limit: int = 100,
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    # Try by ID first
    user = None
    if keyword.isdigit():
        user = db.query(models.User).filter(models.User.id == int(keyword)).first()
    
    # Try Exact Mobile
    if not user:
        user = db.query(models.User).filter(models.User.mobile == keyword).first()

    # Try Partial Mobile
    if not user:
        user = db.query(models.User).filter(models.User.mobile.contains(keyword)).first()
        
    if not user:
        return []

    tasks = db.query(models.Task).filter(models.Task.user_id == user.id).order_by(models.Task.created_at.desc()).limit(limit).all()
    return tasks


# =====================================================
# Enhanced Analytics Endpoints for Admin Dashboard
# =====================================================

@router.get("/analytics/online-users")
def get_online_users(
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Return list of currently online users (active within last 30 minutes)."""
    threshold = datetime.utcnow() - timedelta(minutes=30)
    users = db.query(models.User).filter(
        models.User.last_login_at >= threshold,
        models.User.email.isnot(None)
    ).order_by(models.User.last_login_at.desc()).all()

    items = []
    for u in users:
        items.append({
            "id": u.id,
            "email": u.email,
            "mobile": u.mobile,
            "avatar_url": u.avatar_url,
            "is_vip": u.is_vip,
            "last_login_at": u.last_login_at.isoformat() + "Z" if u.last_login_at else None,
            "last_login_ip": u.last_login_ip,
            "created_at": u.created_at.isoformat() + "Z" if u.created_at else None,
        })
    return {"items": items, "count": len(items)}


@router.get("/analytics/retention")
def get_retention_analysis(
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """
    Simple daily cohort retention for the last 14 days.

    Convention (Chinese-standard):
      Day 1 = 注册当天 = always 100%
      Day 2 = 次日留存 (came back 1 day after registration)
      Day 3 = 三日留存 (came back 2 days after registration)
      ...
      Day 7 = 七日留存 (came back 6 days after registration)

    Each row has the SAME denominator = cohort_size (number of new users that day).
    "Active" = logged in (UserLoginLog) OR created a task (Task).

    Returns: { cohorts: [...], averages: { day2, day3, day7 } }
    """
    from collections import defaultdict

    now = _utc_now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_date = today.date() if hasattr(today, 'date') else date(today.year, today.month, today.day)

    window_start = today - timedelta(days=13)
    window_end = today + timedelta(days=1)

    # All new users in the 14-day window
    cohort_users = (
        db.query(models.User.id, _utc_date(models.User.created_at).label("reg_date"))
        .filter(
            models.User.email.isnot(None),
            models.User.created_at >= window_start,
            models.User.created_at < window_end,
        )
        .all()
    )

    cohort_map = defaultdict(list)
    all_ids = []
    for uid, reg_date in cohort_users:
        cohort_map[reg_date].append(uid)
        all_ids.append(uid)

    # Pre-fetch activity dates
    active_dates = defaultdict(set)
    if all_ids:
        chunk_size = 500
        for i in range(0, len(all_ids), chunk_size):
            chunk = all_ids[i:i+chunk_size]
            login_rows = (
                db.query(models.UserLoginLog.user_id, _utc_date(models.UserLoginLog.login_time).label("d"))
                .filter(
                    models.UserLoginLog.user_id.in_(chunk),
                    models.UserLoginLog.login_time >= window_start,
                    models.UserLoginLog.login_time < window_end + timedelta(days=7),
                ).distinct().all()
            )
            task_rows = (
                db.query(models.Task.user_id, _utc_date(models.Task.created_at).label("d"))
                .filter(
                    models.Task.user_id.in_(chunk),
                    models.Task.created_at >= window_start,
                    models.Task.created_at < window_end + timedelta(days=7),
                ).distinct().all()
            )
            for uid, d in login_rows:
                active_dates[uid].add(d)
            for uid, d in task_rows:
                active_dates[uid].add(d)

    cohorts = []
    for offset in range(14):
        cohort_date = today_date - timedelta(days=offset)
        user_ids = cohort_map.get(cohort_date, [])
        cohort_size = len(user_ids)
        # offset = days since this cohort. Day 1=reg day(always 100%), Day 2 needs offset>=1, etc.
        days_elapsed = offset  # 0=today, 1=yesterday, etc.

        retention = []
        # Day 1 = registration day = always 100%
        retention.append({"day": 1, "count": cohort_size, "rate": 100.0 if cohort_size > 0 else 0.0})
        # Day 2-7: actual retention
        for d in range(2, 8):
            days_after_reg = d - 1  # Day 2 = 1 day after registration
            if days_after_reg > days_elapsed:
                retention.append({"day": d, "count": None, "rate": None})
            else:
                target = cohort_date + timedelta(days=days_after_reg)
                retained = sum(1 for uid in user_ids if target in active_dates.get(uid, set()))
                rate = round((retained / cohort_size) * 100, 2) if cohort_size > 0 else 0.0
                retention.append({"day": d, "count": retained, "rate": rate})

        cohorts.append({
            "date": str(cohort_date),
            "cohort_size": cohort_size,
            "retention": retention,
        })

    # Compute averages: weighted average across all cohorts that have data for that day
    # Exclude cohorts whose target activity day is today (still changing);
    # only include fully-elapsed days (activity date < today).
    averages = {}
    for d in [2, 3, 7]:
        total_cohort = 0
        total_retained = 0
        for c in cohorts:
            cohort_date_val = date.fromisoformat(c["date"])
            target_activity_date = cohort_date_val + timedelta(days=d - 1)
            if target_activity_date >= today_date:
                continue
            r = next((r for r in c["retention"] if r["day"] == d), None)
            if r and r["rate"] is not None and c["cohort_size"] > 0:
                total_cohort += c["cohort_size"]
                total_retained += r["count"]
        rate = round((total_retained / total_cohort) * 100, 2) if total_cohort > 0 else 0.0
        averages[f"day{d}"] = rate

    return {
        "cohorts": cohorts,
        "averages": averages,
    }


@router.get("/analytics/overview")
def get_analytics_overview(
    since: Optional[str] = Query(None, description="ISO date cutoff, e.g. 2026-02-16. Only count data from this date onwards."),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Comprehensive overview with trend comparison vs yesterday. Supports 'since' date filter."""
    now = _utc_now()
    today_start = _utc_today_start()
    yesterday_start = today_start - timedelta(days=1)
    week_ago = today_start - timedelta(days=7)
    month_start = datetime(now.year, now.month, 1)

    since_dt = _parse_since(since)

    # Helper: base user query (email users only — since does NOT filter registration date)
    def user_q():
        return db.query(models.User).filter(models.User.email.isnot(None))

    # Helper: qualifying user IDs (all email users, regardless of registration date)
    def qualifying_user_ids():
        return db.query(models.User.id).filter(models.User.email.isnot(None)).subquery()

    qual_subq = qualifying_user_ids()

    # --- Users (email users only) ---
    total_users = user_q().count()
    new_today = user_q().filter(models.User.created_at >= today_start).count()
    new_yesterday = user_q().filter(
        models.User.created_at >= yesterday_start,
        models.User.created_at < today_start
    ).count()
    new_this_week = user_q().filter(models.User.created_at >= week_ago).count()
    new_this_month = user_q().filter(models.User.created_at >= month_start).count()

    # --- DAU / MAU (multi-signal: login logs + task creation + last_login_at) ---
    # Login-based DAU today
    login_q = db.query(distinct(models.UserLoginLog.user_id))
    if qual_subq is not None:
        login_q = login_q.filter(models.UserLoginLog.user_id.in_(qual_subq))
    dau_login_today = set(
        uid for (uid,) in login_q.filter(models.UserLoginLog.login_time >= today_start).all()
    )
    # Task-based DAU today (users who created tasks)
    task_dau_q = db.query(distinct(models.Task.user_id)).filter(models.Task.created_at >= today_start)
    if qual_subq is not None:
        task_dau_q = task_dau_q.filter(models.Task.user_id.in_(qual_subq))
    dau_task_today = set(uid for (uid,) in task_dau_q.all())
    # Active via auth middleware (last_login_at updated today)
    active_dau_q = db.query(models.User.id).filter(
        models.User.last_login_at >= today_start,
        models.User.email.isnot(None)
    )
    dau_active_today = set(uid for (uid,) in active_dau_q.all())
    dau = len(dau_login_today | dau_task_today | dau_active_today)

    # DAU yesterday (multi-signal)
    dau_login_yest_q = db.query(distinct(models.UserLoginLog.user_id)).filter(
        models.UserLoginLog.login_time >= yesterday_start,
        models.UserLoginLog.login_time < today_start
    )
    if qual_subq is not None:
        dau_login_yest_q = dau_login_yest_q.filter(models.UserLoginLog.user_id.in_(qual_subq))
    dau_login_yest = set(uid for (uid,) in dau_login_yest_q.all())
    task_dau_yest_q = db.query(distinct(models.Task.user_id)).filter(
        models.Task.created_at >= yesterday_start,
        models.Task.created_at < today_start
    )
    if qual_subq is not None:
        task_dau_yest_q = task_dau_yest_q.filter(models.Task.user_id.in_(qual_subq))
    dau_task_yest = set(uid for (uid,) in task_dau_yest_q.all())
    dau_yesterday = len(dau_login_yest | dau_task_yest)

    # MAU (multi-signal)
    mau_login_q = db.query(distinct(models.UserLoginLog.user_id)).filter(
        models.UserLoginLog.login_time >= month_start
    )
    if qual_subq is not None:
        mau_login_q = mau_login_q.filter(models.UserLoginLog.user_id.in_(qual_subq))
    mau_login = set(uid for (uid,) in mau_login_q.all())
    mau_task_q = db.query(distinct(models.Task.user_id)).filter(
        models.Task.created_at >= month_start
    )
    if qual_subq is not None:
        mau_task_q = mau_task_q.filter(models.Task.user_id.in_(qual_subq))
    mau_task = set(uid for (uid,) in mau_task_q.all())
    mau = len(mau_login | mau_task)

    # --- Revenue (email users only, includes deleted email users whose user_id is NULL) ---
    _rev_f = _email_user_or_deleted(models.Transaction.user_id, qual_subq)
    rev_base = db.query(func.sum(models.Transaction.amount)).filter(
        models.Transaction.status == 'COMPLETED', _rev_f
    )
    if since_dt:
        rev_base = rev_base.filter(models.Transaction.created_at >= since_dt)
    total_revenue = rev_base.scalar() or 0.0

    rev_today_q = db.query(func.sum(models.Transaction.amount)).filter(
        models.Transaction.status == 'COMPLETED',
        models.Transaction.created_at >= today_start,
        _rev_f,
    )
    revenue_today = rev_today_q.scalar() or 0.0

    rev_yesterday_q = db.query(func.sum(models.Transaction.amount)).filter(
        models.Transaction.status == 'COMPLETED',
        models.Transaction.created_at >= yesterday_start,
        models.Transaction.created_at < today_start,
        _rev_f,
    )
    revenue_yesterday = rev_yesterday_q.scalar() or 0.0

    rev_month_q = db.query(func.sum(models.Transaction.amount)).filter(
        models.Transaction.status == 'COMPLETED',
        models.Transaction.created_at >= month_start,
        _rev_f,
    )
    revenue_month = rev_month_q.scalar() or 0.0

    # --- Revenue by Provider (PAYPAL / STRIPE) ---
    _rbp_base_q = db.query(
        models.Transaction.provider,
        func.sum(models.Transaction.amount),
    ).filter(models.Transaction.status == 'COMPLETED', _rev_f)
    if since_dt:
        _rbp_base_q = _rbp_base_q.filter(models.Transaction.created_at >= since_dt)
    _rbp_rows = _rbp_base_q.group_by(models.Transaction.provider).all()
    revenue_by_provider = {(r[0] or "PAYPAL"): round(r[1] or 0, 2) for r in _rbp_rows}

    _rbp_today_rows = db.query(
        models.Transaction.provider,
        func.sum(models.Transaction.amount),
    ).filter(
        models.Transaction.status == 'COMPLETED',
        models.Transaction.created_at >= today_start,
        _rev_f,
    ).group_by(models.Transaction.provider).all()
    revenue_by_provider_today = {(r[0] or "PAYPAL"): round(r[1] or 0, 2) for r in _rbp_today_rows}

    _rbp_month_rows = db.query(
        models.Transaction.provider,
        func.sum(models.Transaction.amount),
    ).filter(
        models.Transaction.status == 'COMPLETED',
        models.Transaction.created_at >= month_start,
        _rev_f,
    ).group_by(models.Transaction.provider).all()
    revenue_by_provider_month = {(r[0] or "PAYPAL"): round(r[1] or 0, 2) for r in _rbp_month_rows}

    # --- Revenue by Product Type (CREDIT / SUBSCRIPTION / SPIN) ---
    _rpt_base_q = db.query(
        models.Transaction.product_type,
        func.sum(models.Transaction.amount),
    ).filter(models.Transaction.status == 'COMPLETED', _rev_f)
    if since_dt:
        _rpt_base_q = _rpt_base_q.filter(models.Transaction.created_at >= since_dt)
    _rpt_rows = _rpt_base_q.group_by(models.Transaction.product_type).all()
    revenue_by_product = {(r[0] or "OTHER"): round(r[1] or 0, 2) for r in _rpt_rows}

    _rpt_today_rows = db.query(
        models.Transaction.product_type,
        func.sum(models.Transaction.amount),
    ).filter(
        models.Transaction.status == 'COMPLETED',
        models.Transaction.created_at >= today_start,
        _rev_f,
    ).group_by(models.Transaction.product_type).all()
    revenue_by_product_today = {(r[0] or "OTHER"): round(r[1] or 0, 2) for r in _rpt_today_rows}

    # --- Refund Stats ---
    refund_total_q = db.query(func.sum(func.abs(models.Transaction.amount))).filter(
        models.Transaction.status == 'REFUNDED',
        _rev_f,
    )
    if since_dt:
        refund_total_q = refund_total_q.filter(models.Transaction.created_at >= since_dt)
    total_refunded = refund_total_q.scalar() or 0.0
    refund_count_q = db.query(func.count(models.Transaction.id)).filter(
        models.Transaction.status == 'REFUNDED',
        _rev_f,
    )
    if since_dt:
        refund_count_q = refund_count_q.filter(models.Transaction.created_at >= since_dt)
    refund_count = refund_count_q.scalar() or 0

    # --- Commission Stats ---
    comm_base = db.query(func.sum(models.CommissionRecord.commission_usd)).filter(
        models.CommissionRecord.status.in_(['PENDING', 'AVAILABLE'])
    )
    if since_dt:
        comm_base = comm_base.filter(models.CommissionRecord.created_at >= since_dt)
    total_commission_granted = float(comm_base.scalar() or 0)

    commission_pending = float(db.query(func.sum(models.CommissionRecord.commission_usd)).filter(
        models.CommissionRecord.status == 'PENDING'
    ).scalar() or 0)

    commission_available = float(db.query(func.sum(models.CommissionRecord.commission_usd)).filter(
        models.CommissionRecord.status == 'AVAILABLE'
    ).scalar() or 0)

    commission_revoked_total = float(db.query(func.sum(models.CommissionRecord.commission_usd)).filter(
        models.CommissionRecord.status == 'REVOKED'
    ).scalar() or 0)

    total_withdrawn = float(db.query(func.sum(models.CommissionWithdrawal.amount_usd)).filter(
        models.CommissionWithdrawal.status == 'COMPLETED'
    ).scalar() or 0)

    withdrawal_pending = float(db.query(func.sum(models.CommissionWithdrawal.amount_usd)).filter(
        models.CommissionWithdrawal.status.in_(['PENDING', 'PROCESSING'])
    ).scalar() or 0)

    commission_today = float(db.query(func.sum(models.CommissionRecord.commission_usd)).filter(
        models.CommissionRecord.status.in_(['PENDING', 'AVAILABLE']),
        models.CommissionRecord.created_at >= today_start,
    ).scalar() or 0)

    commission_month = float(db.query(func.sum(models.CommissionRecord.commission_usd)).filter(
        models.CommissionRecord.status.in_(['PENDING', 'AVAILABLE']),
        models.CommissionRecord.created_at >= month_start,
    ).scalar() or 0)

    commission_wallets_count = db.query(func.count(models.CommissionWallet.id)).filter(
        models.CommissionWallet.paypal_email.isnot(None),
        models.CommissionWallet.paypal_email != '',
    ).scalar() or 0

    net_revenue = round(total_revenue - total_refunded - total_commission_granted, 2)

    # --- Spin Revenue (product_type='SPIN') ---
    spin_rev_base = db.query(func.sum(models.Transaction.amount)).filter(
        models.Transaction.status == 'COMPLETED',
        models.Transaction.product_type == 'SPIN',
        _rev_f,
    )
    if since_dt:
        spin_rev_base = spin_rev_base.filter(models.Transaction.created_at >= since_dt)
    spin_revenue_total = spin_rev_base.scalar() or 0.0

    spin_revenue_today = db.query(func.sum(models.Transaction.amount)).filter(
        models.Transaction.status == 'COMPLETED',
        models.Transaction.product_type == 'SPIN',
        models.Transaction.created_at >= today_start,
        _rev_f,
    ).scalar() or 0.0

    spin_revenue_month = db.query(func.sum(models.Transaction.amount)).filter(
        models.Transaction.status == 'COMPLETED',
        models.Transaction.product_type == 'SPIN',
        models.Transaction.created_at >= month_start,
        _rev_f,
    ).scalar() or 0.0

    spin_purchases_count = db.query(func.count(models.SpinPurchase.id)).scalar() or 0
    spin_purchases_today = db.query(func.count(models.SpinPurchase.id)).filter(
        models.SpinPurchase.created_at >= today_start,
    ).scalar() or 0

    # --- Tasks (only from qualifying users) ---
    task_base = db.query(models.Task)
    task_base = task_base.filter(models.Task.user_id.in_(qual_subq))
    if since_dt:
        task_base = task_base.filter(models.Task.created_at >= since_dt)
    total_tasks = task_base.count()
    tasks_today = task_base.filter(models.Task.created_at >= today_start).count()
    tasks_yesterday_q = db.query(models.Task).filter(
        models.Task.created_at >= yesterday_start,
        models.Task.created_at < today_start
    )
    if qual_subq is not None:
        tasks_yesterday_q = tasks_yesterday_q.filter(models.Task.user_id.in_(qual_subq))
    tasks_yesterday = tasks_yesterday_q.count()

    # --- VIP Distribution (email users only) ---
    vip_q = db.query(models.User.is_vip, func.count(models.User.id)).filter(models.User.email.isnot(None))
    vip_counts = vip_q.group_by(models.User.is_vip).all()
    vip_distribution = {str(level): count for level, count in vip_counts}

    # --- Task Type Distribution (respects since_dt) ---
    tt_q = db.query(models.Task.type, func.count(models.Task.id))
    tt_q = tt_q.filter(models.Task.user_id.in_(qual_subq))
    if since_dt:
        tt_q = tt_q.filter(models.Task.created_at >= since_dt)
    task_type_counts = tt_q.group_by(models.Task.type).all()
    task_type_distribution = {t: c for t, c in task_type_counts}

    # --- Task Status Distribution (respects since_dt) ---
    ts_q = db.query(models.Task.status, func.count(models.Task.id))
    ts_q = ts_q.filter(models.Task.user_id.in_(qual_subq))
    if since_dt:
        ts_q = ts_q.filter(models.Task.created_at >= since_dt)
    task_status_counts = ts_q.group_by(models.Task.status).all()
    task_status_distribution = {s: c for s, c in task_status_counts}

    # --- Spin Credits Won ---
    _spin_cr_f = _email_user_or_deleted(models.CreditTransaction.user_id, qual_subq)
    spin_credits_won_base = db.query(func.sum(models.CreditTransaction.amount)).filter(
        _spin_cr_f,
        models.CreditTransaction.type.in_(['SPIN_WIN', 'SPIN_FREE', 'SPIN_PAID']),
    )
    if since_dt:
        spin_credits_won_base = spin_credits_won_base.filter(models.CreditTransaction.created_at >= since_dt)
    total_spin_credits_won = spin_credits_won_base.scalar() or 0

    spin_credits_won_today = db.query(func.sum(models.CreditTransaction.amount)).filter(
        _spin_cr_f,
        models.CreditTransaction.type.in_(['SPIN_WIN', 'SPIN_FREE', 'SPIN_PAID']),
        models.CreditTransaction.created_at >= today_start,
    ).scalar() or 0

    total_spins_count = db.query(func.count(models.SpinRecord.id)).scalar() or 0
    spins_today_count = db.query(func.count(models.SpinRecord.id)).filter(
        models.SpinRecord.created_at >= today_start,
    ).scalar() or 0

    # --- Credit Stats (time-filtered when since_dt is set) ---
    # In-circulation is always current snapshot (only existing users)
    total_credits_in_circulation = db.query(func.sum(models.UserCredit.credits)).filter(
        models.UserCredit.user_id.in_(qual_subq)
    ).scalar() or 0

    # Credit stats: email users only, includes deleted email users (user_id IS NULL)
    _cr_f = _email_user_or_deleted(models.CreditTransaction.user_id, qual_subq)

    if since_dt:
        # When since_dt is set, calculate from CreditTransaction for accuracy
        # Spent = sum of abs(amount) for spending types (TASK_IMG, TASK_VID, TASK_V2V, EXPIRED)
        total_credits_spent = db.query(func.sum(func.abs(models.CreditTransaction.amount))).filter(
            _cr_f,
            models.CreditTransaction.created_at >= since_dt,
            models.CreditTransaction.type.in_(["TASK_IMG", "TASK_VID", "TASK_V2V", "EXPIRED"])
        ).scalar() or 0
        # Purchased = sum of amount for PURCHASE type
        total_credits_purchased = db.query(func.sum(models.CreditTransaction.amount)).filter(
            _cr_f,
            models.CreditTransaction.created_at >= since_dt,
            models.CreditTransaction.type == "PURCHASE"
        ).scalar() or 0
        # Earned = sum of positive amounts for non-PURCHASE, non-spending types
        total_credits_earned = db.query(func.sum(models.CreditTransaction.amount)).filter(
            _cr_f,
            models.CreditTransaction.created_at >= since_dt,
            models.CreditTransaction.type.in_(["SUBSCRIBE", "REFERRAL", "WELCOME", "REFUND", "CHECKIN", "MILESTONE", "STREAK", "DAILY_TASK", "ACHIEVEMENT"]),
            models.CreditTransaction.amount > 0
        ).scalar() or 0
        # ADMIN adjustments: positive = earned, negative = spent
        admin_positive = db.query(func.sum(models.CreditTransaction.amount)).filter(
            _cr_f,
            models.CreditTransaction.created_at >= since_dt,
            models.CreditTransaction.type == "ADMIN",
            models.CreditTransaction.amount > 0
        ).scalar() or 0
        admin_negative = db.query(func.sum(func.abs(models.CreditTransaction.amount))).filter(
            _cr_f,
            models.CreditTransaction.created_at >= since_dt,
            models.CreditTransaction.type == "ADMIN",
            models.CreditTransaction.amount < 0
        ).scalar() or 0
        total_credits_earned += admin_positive
        total_credits_spent += admin_negative
    else:
        # No time filter: use CreditTransaction for accurate lifetime totals
        total_credits_spent = db.query(func.sum(func.abs(models.CreditTransaction.amount))).filter(
            _cr_f,
            models.CreditTransaction.type.in_(["TASK_IMG", "TASK_VID", "TASK_V2V", "EXPIRED"])
        ).scalar() or 0
        total_credits_purchased = db.query(func.sum(models.CreditTransaction.amount)).filter(
            _cr_f,
            models.CreditTransaction.type == "PURCHASE"
        ).scalar() or 0
        total_credits_earned = db.query(func.sum(models.CreditTransaction.amount)).filter(
            _cr_f,
            models.CreditTransaction.type.in_(["SUBSCRIBE", "REFERRAL", "WELCOME", "REFUND", "ADMIN", "CHECKIN", "MILESTONE", "STREAK", "DAILY_TASK", "ACHIEVEMENT"]),
            models.CreditTransaction.amount > 0
        ).scalar() or 0

    # --- Retention (次日留存 = Day 2 = came back 1 day after registration) ---
    # Simple: users registered yesterday who were active today
    ret_q = user_q().filter(
        models.User.created_at >= yesterday_start,
        models.User.created_at < today_start
    )
    users_yesterday_ids = [u.id for u in ret_q.with_entities(models.User.id).all()]
    retention_day2 = 0.0
    if users_yesterday_ids:
        retained_by_login = set(
            uid for (uid,) in db.query(distinct(models.UserLoginLog.user_id)).filter(
                models.UserLoginLog.user_id.in_(users_yesterday_ids),
                models.UserLoginLog.login_time >= today_start
            ).all()
        )
        retained_by_task = set(
            uid for (uid,) in db.query(distinct(models.Task.user_id)).filter(
                models.Task.user_id.in_(users_yesterday_ids),
                models.Task.created_at >= today_start
            ).all()
        )
        retained_by_active = set(
            uid for (uid,) in db.query(models.User.id).filter(
                models.User.id.in_(users_yesterday_ids),
                models.User.last_login_at >= today_start
            ).all()
        )
        all_retained = retained_by_login | retained_by_task | retained_by_active
        retention_day2 = round((len(all_retained) / len(users_yesterday_ids)) * 100, 2)

    # --- Online (active in last 30 min, based on last_login_at updated every 5min in auth middleware) ---
    # last_login_at is stored in UTC, so use UTC threshold
    online_threshold_utc = datetime.utcnow() - timedelta(minutes=30)
    online_q = db.query(func.count(models.User.id)).filter(
        models.User.last_login_at >= online_threshold_utc,
        models.User.email.isnot(None)
    )
    online_count = online_q.scalar() or 0

    return {
        "users": {
            "total": total_users,
            "new_today": new_today,
            "new_yesterday": new_yesterday,
            "new_this_week": new_this_week,
            "new_this_month": new_this_month,
            "dau": dau,
            "dau_yesterday": dau_yesterday,
            "mau": mau,
            "retention_day2": retention_day2,
            "online_now": online_count,
            "vip_distribution": vip_distribution,
        },
        "revenue": {
            "total": round(total_revenue, 2),
            "today": round(revenue_today, 2),
            "yesterday": round(revenue_yesterday, 2),
            "month": round(revenue_month, 2),
            "net_revenue": net_revenue,
            "by_provider": revenue_by_provider,
            "by_provider_today": revenue_by_provider_today,
            "by_provider_month": revenue_by_provider_month,
            "by_product": revenue_by_product,
            "by_product_today": revenue_by_product_today,
            "total_refunded": round(total_refunded, 2),
            "refund_count": refund_count,
        },
        "commission": {
            "total_granted": round(total_commission_granted, 2),
            "pending": round(commission_pending, 2),
            "available": round(commission_available, 2),
            "revoked": round(commission_revoked_total, 2),
            "total_withdrawn": round(total_withdrawn, 2),
            "withdrawal_pending": round(withdrawal_pending, 2),
            "today": round(commission_today, 2),
            "month": round(commission_month, 2),
            "wallets_count": commission_wallets_count,
        },
        "spin": {
            "revenue_total": round(spin_revenue_total, 2),
            "revenue_today": round(spin_revenue_today, 2),
            "revenue_month": round(spin_revenue_month, 2),
            "purchases_count": spin_purchases_count,
            "purchases_today": spin_purchases_today,
            "credits_won_total": total_spin_credits_won,
            "credits_won_today": spin_credits_won_today,
            "spins_total": total_spins_count,
            "spins_today": spins_today_count,
        },
        "tasks": {
            "total": total_tasks,
            "today": tasks_today,
            "yesterday": tasks_yesterday,
            "type_distribution": task_type_distribution,
            "status_distribution": task_status_distribution,
        },
        "credits": {
            "in_circulation": total_credits_in_circulation,
            "total_spent": total_credits_spent,
            "total_purchased": total_credits_purchased,
            "total_earned": total_credits_earned,
            "total_spin_won": total_spin_credits_won,
        },
    }


@router.get("/analytics/trends")
def get_analytics_trends(
    days: int = Query(30, ge=7, le=90),
    since: Optional[str] = Query(None, description="ISO date cutoff, e.g. 2026-02-16"),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Daily trends for the past N days: registrations, tasks, revenue, DAU."""
    now = _utc_now()
    start_date = _utc_today_start() - timedelta(days=days - 1)

    since_dt = _parse_since(since)
    # If since is after start_date, use since as start_date
    if since_dt and since_dt > start_date:
        start_date = since_dt

    # Email users only (no since filter on user registration date)
    qual_subq = db.query(models.User.id).filter(models.User.email.isnot(None)).subquery()

    # UTC date columns for daily grouping
    date_col_user = _utc_date(models.User.created_at)
    date_col_task = _utc_date(models.Task.created_at)
    date_col_tx = _utc_date(models.Transaction.created_at)
    date_col_login = _utc_date(models.UserLoginLog.login_time)

    # Registrations per day (email users only)
    reg_q = db.query(date_col_user.label("d"), func.count(models.User.id)).filter(
        models.User.created_at >= start_date,
        models.User.email.isnot(None)
    )
    reg_rows = reg_q.group_by("d").all()
    reg_map = {str(d): c for d, c in reg_rows}

    # Tasks per day
    task_q = db.query(date_col_task.label("d"), func.count(models.Task.id)).filter(
        models.Task.created_at >= start_date
    )
    task_q = task_q.filter(models.Task.user_id.in_(qual_subq))
    task_rows = task_q.group_by("d").all()
    task_map = {str(d): c for d, c in task_rows}

    # Revenue per day (email users only, includes deleted email users)
    _rev_trend_f = _email_user_or_deleted(models.Transaction.user_id, qual_subq)
    rev_q = db.query(date_col_tx.label("d"), func.sum(models.Transaction.amount)).filter(
        models.Transaction.created_at >= start_date,
        models.Transaction.status == 'COMPLETED',
        _rev_trend_f,
    )
    rev_rows = rev_q.group_by("d").all()
    rev_map = {str(d): round(float(a or 0), 2) for d, a in rev_rows}

    # Spin revenue per day
    spin_rev_q = db.query(date_col_tx.label("d"), func.sum(models.Transaction.amount)).filter(
        models.Transaction.created_at >= start_date,
        models.Transaction.status == 'COMPLETED',
        models.Transaction.product_type == 'SPIN',
        _rev_trend_f,
    )
    spin_rev_rows = spin_rev_q.group_by("d").all()
    spin_rev_map = {str(d): round(float(a or 0), 2) for d, a in spin_rev_rows}

    # Revenue per day per provider (Stripe / PayPal)
    rev_provider_q = db.query(
        date_col_tx.label("d"),
        models.Transaction.provider,
        func.sum(models.Transaction.amount),
    ).filter(
        models.Transaction.created_at >= start_date,
        models.Transaction.status == 'COMPLETED',
        _rev_trend_f,
    ).group_by("d", models.Transaction.provider)
    stripe_rev_map = {}
    paypal_rev_map = {}
    for d, provider, amount in rev_provider_q.all():
        ds = str(d)
        val = round(float(amount or 0), 2)
        if provider == "STRIPE":
            stripe_rev_map[ds] = stripe_rev_map.get(ds, 0) + val
        else:
            paypal_rev_map[ds] = paypal_rev_map.get(ds, 0) + val

    # Revenue per day per product type
    rev_product_q = db.query(
        date_col_tx.label("d"),
        models.Transaction.product_type,
        func.sum(models.Transaction.amount),
    ).filter(
        models.Transaction.created_at >= start_date,
        models.Transaction.status == 'COMPLETED',
        _rev_trend_f,
    ).group_by("d", models.Transaction.product_type)
    sub_rev_map = {}
    credit_rev_map = {}
    for d, ptype, amount in rev_product_q.all():
        ds = str(d)
        val = round(float(amount or 0), 2)
        if ptype == "SUBSCRIPTION":
            sub_rev_map[ds] = sub_rev_map.get(ds, 0) + val
        elif ptype == "CREDIT":
            credit_rev_map[ds] = credit_rev_map.get(ds, 0) + val

    # Commission per day
    date_col_comm = _utc_date(models.CommissionRecord.created_at)
    comm_trend_q = db.query(
        date_col_comm.label("d"),
        func.sum(models.CommissionRecord.commission_usd),
    ).filter(
        models.CommissionRecord.created_at >= start_date,
        models.CommissionRecord.status.in_(['PENDING', 'AVAILABLE']),
    ).group_by("d")
    comm_map = {str(d): round(float(a or 0), 2) for d, a in comm_trend_q.all()}

    # DAU per day (multi-signal: login logs + task creators)
    dau_detail_q = db.query(
        date_col_login.label("d"), models.UserLoginLog.user_id
    ).filter(
        models.UserLoginLog.login_time >= start_date
    )
    dau_detail_q = dau_detail_q.filter(models.UserLoginLog.user_id.in_(qual_subq))
    dau_uid_map: dict = {}
    for d, uid in dau_detail_q.all():
        ds = str(d)
        if ds not in dau_uid_map:
            dau_uid_map[ds] = set()
        dau_uid_map[ds].add(uid)
    # Task creators per day
    task_dau_detail_q = db.query(
        date_col_task.label("d"), models.Task.user_id
    ).filter(
        models.Task.created_at >= start_date
    )
    task_dau_detail_q = task_dau_detail_q.filter(models.Task.user_id.in_(qual_subq))
    for d, uid in task_dau_detail_q.all():
        ds = str(d)
        if ds not in dau_uid_map:
            dau_uid_map[ds] = set()
        dau_uid_map[ds].add(uid)
    dau_map = {ds: len(uids) for ds, uids in dau_uid_map.items()}

    # Assemble into array (UTC dates)
    result = []
    today_utc_date = datetime.utcnow().date()
    for i in range(days):
        d = start_date + timedelta(days=i)
        ds = str(d.date())
        # Don't include future dates
        if d.date() > today_utc_date:
            break
        result.append({
            "date": ds,
            "registrations": reg_map.get(ds, 0),
            "tasks": task_map.get(ds, 0),
            "revenue": rev_map.get(ds, 0.0),
            "commission": comm_map.get(ds, 0.0),
            "net_revenue": round(rev_map.get(ds, 0.0) - comm_map.get(ds, 0.0), 2),
            "spin_revenue": spin_rev_map.get(ds, 0.0),
            "stripe_revenue": stripe_rev_map.get(ds, 0.0),
            "paypal_revenue": paypal_rev_map.get(ds, 0.0),
            "subscription_revenue": sub_rev_map.get(ds, 0.0),
            "credit_revenue": credit_rev_map.get(ds, 0.0),
            "dau": dau_map.get(ds, 0),
        })

    return result


@router.get("/analytics/top-users")
def get_top_users(
    by: str = Query("tasks", pattern="^(tasks|credits_spent|revenue)$"),
    limit: int = Query(10, ge=5, le=50),
    since: Optional[str] = Query(None, description="ISO date cutoff"),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Top users ranked by task count, credits spent, or revenue."""
    since_dt = _parse_since(since)

    if by == "tasks":
        q = db.query(
            models.User.id,
            models.User.mobile,
            models.User.email,
            models.User.is_vip,
            models.User.created_at,
            func.count(models.Task.id).label("value")
        ).join(models.Task, models.Task.user_id == models.User.id
        ).filter(models.User.email.isnot(None))
        if since_dt:
            q = q.filter(models.Task.created_at >= since_dt)
        rows = q.group_by(models.User.id).order_by(desc("value")).limit(limit).all()
    elif by == "credits_spent":
        # Use CreditTransaction for time-filtered accuracy
        ct_q = db.query(
            models.User.id,
            models.User.mobile,
            models.User.email,
            models.User.is_vip,
            models.User.created_at,
            func.sum(func.abs(models.CreditTransaction.amount)).label("value")
        ).join(models.CreditTransaction, models.CreditTransaction.user_id == models.User.id
        ).filter(
            models.User.email.isnot(None),
            models.CreditTransaction.type.in_(["TASK_IMG", "TASK_VID", "TASK_V2V", "EXPIRED"])
        )
        if since_dt:
            ct_q = ct_q.filter(models.CreditTransaction.created_at >= since_dt)
        rows = ct_q.group_by(models.User.id).order_by(desc("value")).limit(limit).all()
    else:  # revenue
        q = db.query(
            models.User.id,
            models.User.mobile,
            models.User.email,
            models.User.is_vip,
            models.User.created_at,
            func.sum(models.Transaction.amount).label("value")
        ).join(models.Transaction, models.Transaction.user_id == models.User.id
        ).filter(models.Transaction.status == 'COMPLETED', models.User.email.isnot(None))
        if since_dt:
            q = q.filter(models.Transaction.created_at >= since_dt)
        rows = q.group_by(models.User.id).order_by(desc("value")).limit(limit).all()

    result = []
    for r in rows:
        result.append({
            "id": r.id,
            "mobile": r.mobile,
            "email": r.email,
            "is_vip": r.is_vip,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "value": r.value if r.value else 0,
        })
    return result


@router.get("/analytics/recent-transactions")
def get_recent_transactions(
    page: int = Query(1, ge=1, description="Page number (1-based)"),
    page_size: int = Query(20, ge=5, le=100, description="Items per page"),
    since: Optional[str] = Query(None, description="ISO date cutoff"),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Recent completed transactions (email users only, includes deleted email users). Paginated."""
    since_dt = _parse_since(since)

    email_subq = db.query(models.User.id).filter(models.User.email.isnot(None)).subquery()
    _tx_f = _email_user_or_deleted(models.Transaction.user_id, email_subq)
    tx_q = db.query(models.Transaction).filter(models.Transaction.status == 'COMPLETED', _tx_f)
    if since_dt:
        tx_q = tx_q.filter(models.Transaction.created_at >= since_dt)

    total = tx_q.count()
    txs = tx_q.order_by(models.Transaction.created_at.desc()).offset((page - 1) * page_size).limit(page_size).all()

    items = []
    # Batch-fetch commission records for these transactions by matching order_id = external_id
    tx_external_ids = [tx.external_id for tx in txs if tx.external_id]
    commission_map = {}
    if tx_external_ids:
        comm_records = db.query(
            models.CommissionRecord.order_id,
            models.CommissionRecord.commission_usd,
            models.CommissionRecord.status,
        ).filter(models.CommissionRecord.order_id.in_(tx_external_ids)).all()
        for cr in comm_records:
            commission_map[cr.order_id] = {
                "commission_usd": float(cr.commission_usd),
                "status": cr.status,
            }

    for tx in txs:
        user = None
        if tx.user_id:
            user = db.query(models.User).filter(models.User.id == tx.user_id).first()
        comm_info = commission_map.get(tx.external_id)
        items.append({
            "id": tx.id,
            "user_id": tx.user_id,
            "user_name": (user.mobile or user.email) if user else "(Deleted User)",
            "amount": tx.amount,
            "currency": tx.currency,
            "provider": tx.provider,
            "product_type": tx.product_type,
            "has_commission": comm_info is not None,
            "commission_usd": comm_info["commission_usd"] if comm_info else None,
            "commission_status": comm_info["status"] if comm_info else None,
            "created_at": tx.created_at.isoformat() if tx.created_at else None,
        })
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/analytics/commission")
def get_commission_analytics(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=5, le=100),
    tab: str = Query("records", pattern="^(records|withdrawals|earners)$"),
    since: Optional[str] = Query(None, description="ISO date cutoff"),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role),
):
    """Commission analytics: records, withdrawals, top earners."""
    since_dt = _parse_since(since)

    if tab == "records":
        q = db.query(models.CommissionRecord).order_by(models.CommissionRecord.created_at.desc())
        if since_dt:
            q = q.filter(models.CommissionRecord.created_at >= since_dt)
        total = q.count()
        records = q.offset((page - 1) * page_size).limit(page_size).all()
        items = []
        for r in records:
            inviter = db.query(models.User).filter(models.User.id == r.inviter_id).first()
            invitee = db.query(models.User).filter(models.User.id == r.invitee_id).first()
            items.append({
                "id": r.id,
                "inviter_id": r.inviter_id,
                "inviter_name": (inviter.mobile or inviter.email) if inviter else "(Deleted)",
                "invitee_id": r.invitee_id,
                "invitee_name": (invitee.mobile or invitee.email) if invitee else "(Deleted)",
                "purchase_amount_usd": float(r.purchase_amount_usd),
                "commission_usd": float(r.commission_usd),
                "tax_amount_usd": float(r.tax_amount_usd),
                "net_amount_usd": float(r.net_amount_usd),
                "status": r.status,
                "source_type": r.source_type,
                "payment_provider": r.payment_provider,
                "available_at": r.available_at.isoformat() + "Z" if r.available_at else None,
                "created_at": r.created_at.isoformat() + "Z" if r.created_at else None,
            })
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    elif tab == "withdrawals":
        q = db.query(models.CommissionWithdrawal).order_by(models.CommissionWithdrawal.requested_at.desc())
        if since_dt:
            q = q.filter(models.CommissionWithdrawal.requested_at >= since_dt)
        total = q.count()
        withdrawals = q.offset((page - 1) * page_size).limit(page_size).all()
        items = []
        for w in withdrawals:
            user = db.query(models.User).filter(models.User.id == w.user_id).first()
            items.append({
                "id": w.id,
                "user_id": w.user_id,
                "user_name": (user.mobile or user.email) if user else "(Deleted)",
                "amount_usd": float(w.amount_usd),
                "paypal_email": w.paypal_email,
                "status": w.status,
                "failure_reason": w.failure_reason,
                "payout_batch_id": w.payout_batch_id,
                "requested_at": w.requested_at.isoformat() + "Z" if w.requested_at else None,
                "completed_at": w.completed_at.isoformat() + "Z" if w.completed_at else None,
            })
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    else:  # earners
        earner_q = db.query(
            models.CommissionWallet.user_id,
            models.CommissionWallet.balance_usd,
            models.CommissionWallet.pending_usd,
            models.CommissionWallet.total_earned_usd,
            models.CommissionWallet.total_withdrawn_usd,
            models.CommissionWallet.total_revoked_usd,
            models.CommissionWallet.paypal_email,
        ).filter(
            models.CommissionWallet.total_earned_usd > 0
        ).order_by(models.CommissionWallet.total_earned_usd.desc())
        total = earner_q.count()
        earners = earner_q.offset((page - 1) * page_size).limit(page_size).all()
        items = []
        for e in earners:
            user = db.query(models.User).filter(models.User.id == e.user_id).first()
            invitee_count = db.query(func.count(models.User.id)).filter(
                models.User.referred_by_id == e.user_id
            ).scalar() or 0
            items.append({
                "user_id": e.user_id,
                "user_name": (user.mobile or user.email) if user else "(Deleted)",
                "balance_usd": float(e.balance_usd or 0),
                "pending_usd": float(e.pending_usd or 0),
                "total_earned_usd": float(e.total_earned_usd or 0),
                "total_withdrawn_usd": float(e.total_withdrawn_usd or 0),
                "total_revoked_usd": float(e.total_revoked_usd or 0),
                "paypal_email": e.paypal_email,
                "invitee_count": invitee_count,
            })
        return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/analytics/commission")
def get_commission_analytics(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=5, le=100),
    tab: str = Query("records", pattern="^(records|withdrawals|earners)$"),
    since: Optional[str] = Query(None, description="ISO date cutoff"),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role),
):
    """Commission analytics: records, withdrawals, top earners."""
    since_dt = _parse_since(since)

    if tab == "records":
        q = db.query(models.CommissionRecord).order_by(models.CommissionRecord.created_at.desc())
        if since_dt:
            q = q.filter(models.CommissionRecord.created_at >= since_dt)
        total = q.count()
        records = q.offset((page - 1) * page_size).limit(page_size).all()
        items = []
        for r in records:
            inviter = db.query(models.User).filter(models.User.id == r.inviter_id).first()
            invitee = db.query(models.User).filter(models.User.id == r.invitee_id).first()
            items.append({
                "id": r.id,
                "inviter_id": r.inviter_id,
                "inviter_name": (inviter.mobile or inviter.email) if inviter else "(Deleted)",
                "invitee_id": r.invitee_id,
                "invitee_name": (invitee.mobile or invitee.email) if invitee else "(Deleted)",
                "purchase_amount_usd": float(r.purchase_amount_usd),
                "commission_usd": float(r.commission_usd),
                "tax_amount_usd": float(r.tax_amount_usd),
                "net_amount_usd": float(r.net_amount_usd),
                "status": r.status,
                "source_type": r.source_type,
                "payment_provider": r.payment_provider,
                "available_at": r.available_at.isoformat() + "Z" if r.available_at else None,
                "created_at": r.created_at.isoformat() + "Z" if r.created_at else None,
            })
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    elif tab == "withdrawals":
        q = db.query(models.CommissionWithdrawal).order_by(models.CommissionWithdrawal.requested_at.desc())
        if since_dt:
            q = q.filter(models.CommissionWithdrawal.requested_at >= since_dt)
        total = q.count()
        withdrawals = q.offset((page - 1) * page_size).limit(page_size).all()
        items = []
        for w in withdrawals:
            user = db.query(models.User).filter(models.User.id == w.user_id).first()
            items.append({
                "id": w.id,
                "user_id": w.user_id,
                "user_name": (user.mobile or user.email) if user else "(Deleted)",
                "amount_usd": float(w.amount_usd),
                "paypal_email": w.paypal_email,
                "status": w.status,
                "failure_reason": w.failure_reason,
                "payout_batch_id": w.payout_batch_id,
                "requested_at": w.requested_at.isoformat() + "Z" if w.requested_at else None,
                "completed_at": w.completed_at.isoformat() + "Z" if w.completed_at else None,
            })
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    else:  # earners
        earner_q = db.query(
            models.CommissionWallet.user_id,
            models.CommissionWallet.balance_usd,
            models.CommissionWallet.pending_usd,
            models.CommissionWallet.total_earned_usd,
            models.CommissionWallet.total_withdrawn_usd,
            models.CommissionWallet.total_revoked_usd,
            models.CommissionWallet.paypal_email,
        ).filter(
            models.CommissionWallet.total_earned_usd > 0
        ).order_by(models.CommissionWallet.total_earned_usd.desc())
        total = earner_q.count()
        earners = earner_q.offset((page - 1) * page_size).limit(page_size).all()
        items = []
        for e in earners:
            user = db.query(models.User).filter(models.User.id == e.user_id).first()
            invitee_count = db.query(func.count(models.User.id)).filter(
                models.User.referred_by_id == e.user_id
            ).scalar() or 0
            items.append({
                "user_id": e.user_id,
                "user_name": (user.mobile or user.email) if user else "(Deleted)",
                "balance_usd": float(e.balance_usd or 0),
                "pending_usd": float(e.pending_usd or 0),
                "total_earned_usd": float(e.total_earned_usd or 0),
                "total_withdrawn_usd": float(e.total_withdrawn_usd or 0),
                "total_revoked_usd": float(e.total_revoked_usd or 0),
                "paypal_email": e.paypal_email,
                "invitee_count": invitee_count,
            })
        return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/analytics/recent-tasks")
def get_recent_tasks(
    limit: int = Query(20, ge=5, le=100),
    status: Optional[str] = None,
    task_type: Optional[str] = Query(None, alias="type", description="Filter by task type (IMAGE, VIDEO, VIDEO2VIDEO)"),
    is_public: Optional[bool] = Query(None, description="Filter by public status"),
    search: Optional[str] = Query(None, description="Search by user email"),
    since: Optional[str] = Query(None, description="ISO date cutoff"),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Recent tasks with owner info, media URLs, and optional search."""
    since_dt = _parse_since(since)

    qual_subq_task = db.query(models.User.id).filter(models.User.email.isnot(None)).subquery()
    query = db.query(models.Task).order_by(models.Task.created_at.desc()).filter(
        models.Task.user_id.in_(qual_subq_task)
    )
    if search:
        matched_uids = db.query(models.User.id).filter(
            models.User.email.isnot(None),
            or_(
                models.User.email.ilike(f"%{search}%"),
                models.User.mobile.ilike(f"%{search}%"),
            )
        ).subquery()
        query = query.filter(models.Task.user_id.in_(matched_uids))
    if since_dt:
        query = query.filter(models.Task.created_at >= since_dt)
    if status:
        query = query.filter(models.Task.status == status)
    if task_type:
        query = query.filter(models.Task.type == task_type)
    if is_public is not None:
        query = query.filter(models.Task.is_public == is_public)
    tasks = query.limit(limit).all()

    result = []
    for t in tasks:
        owner = db.query(models.User).filter(models.User.id == t.user_id).first()
        result.append({
            "id": t.id,
            "user_id": t.user_id,
            "user_name": owner.mobile or owner.email if owner else "Unknown",
            "type": t.type,
            "status": t.status,
            "progress": t.progress,
            "prompt": t.prompt if t.prompt else None,
            "is_public": t.is_public,
            "audit_status": t.audit_status,
            "input_image_url": t.input_image_url,
            "output_url": t.output_url,
            "created_at": t.created_at.isoformat() if t.created_at else None,
        })
    return result


# =====================================================
# VIP Users Management (Admin Only)
# =====================================================

@router.get("/vip-users")
def list_vip_users(
    skip: int = 0,
    limit: int = 50,
    level: Optional[int] = Query(None, ge=0, le=3, description="Filter by VIP level"),
    search: Optional[str] = None,
    sort_by: str = Query("subscription_end_date", pattern="^(subscription_end_date|created_at|is_vip)$"),
    sort_order: str = Query("asc", pattern="^(asc|desc)$"),
    expired: Optional[bool] = Query(None, description="True=expired only, False=active only, None=all"),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """List and filter VIP users with subscription details."""
    now = _utc_now()

    query = db.query(models.User).filter(
        models.User.email.isnot(None),
        models.User.is_vip > 0,
    )

    if level is not None:
        if level == 0:
            # Show all VIP users when level=0
            pass
        else:
            query = query.filter(models.User.is_vip == level)

    if search:
        if search.isdigit():
            query = query.filter(models.User.id == int(search))
        else:
            query = query.filter(
                or_(
                    models.User.mobile.contains(search),
                    models.User.email.contains(search)
                )
            )

    if expired is True:
        query = query.filter(
            models.User.subscription_end_date.isnot(None),
            models.User.subscription_end_date < now,
        )
    elif expired is False:
        query = query.filter(
            or_(
                models.User.subscription_end_date.is_(None),
                models.User.subscription_end_date >= now,
            )
        )

    total = query.count()

    # Sorting
    sort_col = {
        "subscription_end_date": models.User.subscription_end_date,
        "created_at": models.User.created_at,
        "is_vip": models.User.is_vip,
    }[sort_by]
    if sort_order == "desc":
        query = query.order_by(desc(sort_col))
    else:
        query = query.order_by(sort_col)

    users = query.offset(skip).limit(limit).all()

    user_ids = [u.id for u in users]
    task_counts = {}
    credit_balances = {}
    revenue_totals = {}
    if user_ids:
        rows = db.query(
            models.Task.user_id, func.count(models.Task.id)
        ).filter(models.Task.user_id.in_(user_ids)).group_by(models.Task.user_id).all()
        task_counts = {uid: cnt for uid, cnt in rows}

        credit_rows = db.query(
            models.UserCredit.user_id, models.UserCredit.credits
        ).filter(models.UserCredit.user_id.in_(user_ids)).all()
        credit_balances = {uid: credits for uid, credits in credit_rows}

        rev_rows = db.query(
            models.Transaction.user_id, func.sum(models.Transaction.amount)
        ).filter(
            models.Transaction.user_id.in_(user_ids),
            models.Transaction.status == "COMPLETED",
        ).group_by(models.Transaction.user_id).all()
        revenue_totals = {uid: float(total) for uid, total in rev_rows}

    items = []
    for u in users:
        is_expired = False
        days_remaining = None
        if u.subscription_end_date:
            if u.subscription_end_date < now:
                is_expired = True
                days_remaining = 0
            else:
                days_remaining = (u.subscription_end_date - now).days

        items.append({
            "id": u.id,
            "mobile": u.mobile,
            "email": u.email,
            "is_vip": u.is_vip,
            "role": u.role,
            "is_banned": u.is_banned,
            "subscription_end_date": u.subscription_end_date.isoformat() + "Z" if u.subscription_end_date else None,
            "subscription_plan_id": u.subscription_plan_id,
            "stripe_subscription_id": u.stripe_subscription_id,
            "paypal_subscription_id": u.paypal_subscription_id,
            "is_expired": is_expired,
            "days_remaining": days_remaining,
            "credits": credit_balances.get(u.id, 0),
            "task_count": task_counts.get(u.id, 0),
            "total_revenue": revenue_totals.get(u.id, 0),
            "last_login_at": u.last_login_at.isoformat() + "Z" if u.last_login_at else None,
            "created_at": u.created_at.isoformat() + "Z" if u.created_at else None,
            "google_id": u.google_id,
        })

    # Summary stats
    all_vip_q = db.query(models.User).filter(
        models.User.email.isnot(None),
        models.User.is_vip > 0,
    )
    total_vip = all_vip_q.count()
    vip_by_level = dict(
        db.query(models.User.is_vip, func.count(models.User.id))
        .filter(models.User.email.isnot(None), models.User.is_vip > 0)
        .group_by(models.User.is_vip).all()
    )
    expiring_soon = all_vip_q.filter(
        models.User.subscription_end_date.isnot(None),
        models.User.subscription_end_date >= now,
        models.User.subscription_end_date < now + timedelta(days=7),
    ).count()
    already_expired = all_vip_q.filter(
        models.User.subscription_end_date.isnot(None),
        models.User.subscription_end_date < now,
    ).count()

    return {
        "total": total,
        "items": items,
        "summary": {
            "total_vip": total_vip,
            "silver": vip_by_level.get(1, 0),
            "gold": vip_by_level.get(2, 0),
            "platinum": vip_by_level.get(3, 0),
            "expiring_soon": expiring_soon,
            "already_expired": already_expired,
        },
    }


@router.put("/users/{user_id}/vip")
def set_user_vip(
    user_id: int,
    level: int = Query(..., ge=0, le=3),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Manually set a user's VIP level."""
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    user.is_vip = level
    # Sync subscription_plan_id so frontend pricing page shows correct active plan
    VIP_TO_ADMIN_PLAN = {0: None, 1: "vip1", 2: "vip2", 3: "vip3"}
    user.subscription_plan_id = VIP_TO_ADMIN_PLAN.get(level)
    db.commit()
    return {"status": "success", "user_id": user_id, "new_vip_level": level}


@router.put("/users/{user_id}/role")
def set_user_role(
    user_id: int,
    role: str = Query(..., pattern="^(user|moderator|admin)$"),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Change user role."""
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id == current_admin.id:
        raise HTTPException(status_code=400, detail="Cannot change your own role")
    user.role = role
    db.commit()
    return {"status": "success", "user_id": user_id, "new_role": role}


@router.post("/users/{user_id}/credits")
def admin_adjust_credits(
    user_id: int,
    amount: int = Query(..., description="Positive to add, negative to deduct"),
    description: str = Query("Admin adjustment"),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Admin manually adjust a user's credits."""
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    # Pre-check balance for deductions
    credit_account = db.query(models.UserCredit).filter(models.UserCredit.user_id == user_id).first()
    if not credit_account:
        credit_account = models.UserCredit(user_id=user_id, credits=0)
        db.add(credit_account)
        db.flush()
    if amount < 0 and credit_account.credits + amount < 0:
        raise HTTPException(status_code=400, detail="Insufficient credits for deduction")

    # Use core function (atomic, with row lock, tracks free/paid properly)
    tx = crud.add_credit_transaction(
        db, user_id, amount, "ADMIN",
        description=f"[Admin:{current_admin.id}] {description}",
    )
    db.commit()

    return {"status": "success", "user_id": user_id, "new_balance": tx.balance_after}


@router.get("/users/{user_id}/credit-history", response_model=schemas.CreditTransactionList)
def admin_get_user_credit_history(
    user_id: int,
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role),
):
    """Get paginated credit transaction history for a specific user."""
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return crud.get_credit_history(db, user_id, skip=skip, limit=limit)


@router.get("/analytics/credit-flow")
def get_credit_flow(
    days: int = Query(30, ge=7, le=90),
    since: Optional[str] = Query(None, description="ISO date cutoff"),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Daily credit inflow/outflow breakdown."""
    now = _utc_now()
    start_date = _utc_today_start() - timedelta(days=days - 1)

    since_dt = _parse_since(since)
    if since_dt and since_dt > start_date:
        start_date = since_dt

    qual_subq = db.query(models.User.id).filter(models.User.email.isnot(None)).subquery()

    # UTC date for daily grouping
    date_col = _utc_date(models.CreditTransaction.created_at)

    # Credit flow: email users only, includes deleted email users (user_id IS NULL)
    _cf_f = _email_user_or_deleted(models.CreditTransaction.user_id, qual_subq)
    cf_q = db.query(
        date_col.label("d"),
        models.CreditTransaction.type,
        func.sum(models.CreditTransaction.amount).label("total")
    ).filter(
        models.CreditTransaction.created_at >= start_date,
        _cf_f,
    )
    rows = cf_q.group_by("d", models.CreditTransaction.type).all()

    day_map = {}
    for d, t, total in rows:
        ds = str(d)
        if ds not in day_map:
            day_map[ds] = {"date": ds, "earned": 0, "spent": 0, "purchased": 0, "spin_won": 0, "subscribed": 0}
        val = int(total or 0)
        if t == "SUBSCRIBE":
            day_map[ds]["subscribed"] += val
        elif t in ("REFERRAL", "WELCOME", "REFUND", "CHECKIN", "MILESTONE", "STREAK", "DAILY_TASK", "ACHIEVEMENT"):
            day_map[ds]["earned"] += val
        elif t in ("SPIN_WIN", "SPIN_FREE", "SPIN_PAID"):
            day_map[ds]["spin_won"] += val
        elif t == "ADMIN":
            # ADMIN: positive = earned, negative = spent
            if val >= 0:
                day_map[ds]["earned"] += val
            else:
                day_map[ds]["spent"] += abs(val)
        elif t in ("TASK_IMG", "TASK_VID", "TASK_V2V", "EXPIRED"):
            day_map[ds]["spent"] += abs(val)
        elif t == "PURCHASE":
            day_map[ds]["purchased"] += val

    # Assemble into array (UTC dates)
    result = []
    today_utc_date = datetime.utcnow().date()
    for i in range(days):
        d = start_date + timedelta(days=i)
        ds = str(d.date())
        if d.date() > today_utc_date:
            break
        result.append(day_map.get(ds, {"date": ds, "earned": 0, "spent": 0, "purchased": 0, "spin_won": 0, "subscribed": 0}))

    return result


# =====================================================
# Site Configuration Management (Admin Only)
# =====================================================

@router.get("/config")
def get_site_configs(
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Get all site configuration values."""
    return crud.get_all_site_configs(db)


@router.put("/config")
def update_site_configs(
    configs: dict,
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Update multiple site config values at once. Body: { "key": "value", ... }"""
    for key, value in configs.items():
        crud.set_site_config(db, key, str(value))
    db.commit()
    return {"status": "success", "updated": list(configs.keys())}


@router.put("/config/{key}")
def update_single_config(
    key: str,
    value: str = Query(...),
    description: str = Query(None),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Update a single site config value."""
    crud.set_site_config(db, key, value, description)
    db.commit()
    return {"status": "success", "key": key, "value": value}


@router.put("/users/{user_id}/vip-full")
def set_user_vip_full(
    user_id: int,
    level: int = Query(..., ge=0, le=3),
    expiry_days: int = Query(30, ge=1, le=3650, description="VIP duration in days"),
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Set a user's VIP level with expiration date."""
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    user.is_vip = level
    # Sync subscription_plan_id so frontend pricing page shows correct active plan
    VIP_TO_ADMIN_PLAN = {0: None, 1: "vip1", 2: "vip2", 3: "vip3"}
    user.subscription_plan_id = VIP_TO_ADMIN_PLAN.get(level)
    if level > 0:
        user.subscription_end_date = datetime.utcnow() + timedelta(days=expiry_days)
    else:
        user.subscription_end_date = None
    db.commit()
    return {
        "status": "success",
        "user_id": user_id,
        "new_vip_level": level,
        "subscription_end_date": user.subscription_end_date.isoformat() if user.subscription_end_date else None,
    }


@router.get("/task-costs")
def get_task_costs(
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Get current task credit costs (dynamic config)."""
    return {
        "credits_cost_image": crud.get_site_config_int(db, "credits_cost_image", crud.CREDITS_COST_IMAGE),
        "credits_cost_video": crud.get_site_config_int(db, "credits_cost_video", crud.CREDITS_COST_VIDEO),
        "credits_cost_v2v_5s": crud.get_site_config_int(db, "credits_cost_v2v_5s", crud.CREDITS_COST_V2V_5S),
        "credits_cost_v2v_10s": crud.get_site_config_int(db, "credits_cost_v2v_10s", crud.CREDITS_COST_V2V_10S),
        "credits_cost_v2v_15s": crud.get_site_config_int(db, "credits_cost_v2v_15s", crud.CREDITS_COST_V2V_15S),
        "credits_welcome_bonus": crud.get_site_config_int(db, "credits_welcome_bonus", crud.CREDITS_WELCOME_BONUS),
        "credits_referral_bonus": crud.get_site_config_int(db, "credits_referral_bonus", crud.CREDITS_REFERRAL_SIGNUP_BONUS),
        "credits_daily_checkin": crud.get_site_config_int(db, "credits_daily_checkin", 40),
    }


# =====================================================
# Incentive Configuration Management (Admin Only)
# =====================================================

@router.get("/incentive-config")
def get_incentive_config(
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """Get current streak bonuses and spending milestones configuration."""
    from . import incentive
    return {
        "streak_bonuses": incentive.get_streak_bonuses(db),
        "spending_milestones": incentive.get_spending_milestones(db),
    }


@router.put("/incentive-config")
def update_incentive_config(
    payload: dict,
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role)
):
    """
    Update streak bonuses and/or spending milestones.
    Body: { "streak_bonuses": [...], "spending_milestones": [...] }
    """
    from . import incentive

    updated = []

    if "streak_bonuses" in payload:
        items = payload["streak_bonuses"]
        # Validate structure
        for item in items:
            if not all(k in item for k in ("key", "days", "bonus")):
                raise HTTPException(status_code=400, detail="Each streak bonus must have key, days, bonus")
            item["days"] = int(item["days"])
            item["bonus"] = int(item["bonus"])
        crud.set_site_config(db, "incentive_streak_bonuses", _json.dumps(items),
                             description="Streak bonus configuration (JSON)")
        updated.append("streak_bonuses")

    if "spending_milestones" in payload:
        items = payload["spending_milestones"]
        for item in items:
            if not all(k in item for k in ("key", "threshold", "reward")):
                raise HTTPException(status_code=400, detail="Each milestone must have key, threshold, reward")
            item["threshold"] = int(item["threshold"])
            item["reward"] = int(item["reward"])

        # Validate no duplicate thresholds
        thresholds = [item["threshold"] for item in items]
        if len(thresholds) != len(set(thresholds)):
            raise HTTPException(status_code=400, detail="Duplicate threshold values are not allowed")

        # Normalize keys based on threshold to avoid key conflicts
        for item in items:
            item["key"] = f"SPEND_{item['threshold']}"

        new_sorted = sorted(items, key=lambda x: x["threshold"])
        old_sorted = sorted(incentive.get_spending_milestones(db), key=lambda x: x["threshold"])

        # Rebuild UserMilestone records for all affected users.
        # For each user, keep N claimed records (where N = their current count),
        # but re-key them to match the new config positions.
        if [m["key"] for m in old_sorted] != [m["key"] for m in new_sorted]:
            # Get all users who have milestone claims
            user_ids = [uid for (uid,) in db.query(models.UserMilestone.user_id).distinct().all()]
            for uid in user_ids:
                records = (
                    db.query(models.UserMilestone)
                    .filter(models.UserMilestone.user_id == uid)
                    .order_by(models.UserMilestone.claimed_at.asc())
                    .all()
                )
                claim_count = len(records)
                # Delete all existing records for this user
                db.query(models.UserMilestone).filter(
                    models.UserMilestone.user_id == uid
                ).delete()
                db.flush()
                # Re-create records aligned to new config (keep same count)
                for i in range(min(claim_count, len(new_sorted))):
                    new_ms = new_sorted[i]
                    old_record = records[i] if i < len(records) else None
                    db.add(models.UserMilestone(
                        user_id=uid,
                        milestone_key=new_ms["key"],
                        threshold=new_ms["threshold"],
                        reward=new_ms["reward"],
                        claimed_at=old_record.claimed_at if old_record else records[-1].claimed_at,
                    ))
                db.flush()

        crud.set_site_config(db, "incentive_spending_milestones", _json.dumps(items),
                             description="Spending milestones configuration (JSON)")
        updated.append("spending_milestones")

    db.commit()
    return {"status": "success", "updated": updated}


# ─── Anti-Crawler Management ─────────────────────────────────────

from .anti_crawler import get_anti_crawler_stats, manually_ban_ip, manually_unban_ip
from pydantic import BaseModel as _BM

class _BanRequest(_BM):
    ip: str
    duration: int = 3600  # seconds

@router.get("/anti-crawler/stats")
def anti_crawler_stats(current_admin: models.User = Depends(verify_admin_role)):
    """Get current anti-crawler statistics: active tracking count, banned IPs, etc."""
    return get_anti_crawler_stats()

@router.post("/anti-crawler/ban")
def ban_ip(body: _BanRequest, current_admin: models.User = Depends(verify_admin_role)):
    """Manually ban an IP address."""
    manually_ban_ip(body.ip, body.duration)
    return {"status": "ok", "message": f"IP {body.ip} banned for {body.duration}s"}

@router.post("/anti-crawler/unban")
def unban_ip(body: _BanRequest, current_admin: models.User = Depends(verify_admin_role)):
    """Manually unban an IP address."""
    manually_unban_ip(body.ip)
    return {"status": "ok", "message": f"IP {body.ip} unbanned"}


# ─── Feature Vote Management ────────────────────────────────────

@router.get("/feature-vote/config")
def get_feature_vote_config(
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role),
):
    """Get all feature-vote related config keys."""
    all_cfg = crud.get_all_site_configs(db)
    prefix = "feature_vote_"
    return {k: v for k, v in all_cfg.items() if k.startswith(prefix)}


@router.put("/feature-vote/config")
def update_feature_vote_config(
    payload: dict,
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role),
):
    """Update feature-vote config keys."""
    from datetime import datetime as _dt

    prefix = "feature_vote_"
    old_enabled = crud.get_site_config(db, "feature_vote_enabled", "0")
    old_round = crud.get_site_config(db, "feature_vote_round_key", "round_1")

    updated = []
    for key, value in payload.items():
        if not key.startswith(prefix):
            continue
        crud.set_site_config(db, key, str(value))
        updated.append(key)

    new_enabled = payload.get("feature_vote_enabled", old_enabled)
    new_round = payload.get("feature_vote_round_key", old_round)

    # Auto-set started_at when enabling voting or starting a new round
    if (str(new_enabled) == "1" and old_enabled != "1") or (new_round != old_round):
        crud.set_site_config(db, "feature_vote_started_at", _dt.utcnow().isoformat())
        updated.append("feature_vote_started_at")

    db.commit()
    return {"status": "success", "updated": updated}


@router.get("/feature-vote/results")
def get_feature_vote_results(
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(verify_admin_role),
):
    """Get vote counts and recent voters for the current round."""
    round_key = crud.get_site_config(db, "feature_vote_round_key", "round_1")

    rows = (
        db.query(models.FeatureVote.choice, func.count(models.FeatureVote.id))
        .filter(models.FeatureVote.round_key == round_key)
        .group_by(models.FeatureVote.choice)
        .all()
    )
    counts = {"A": 0, "B": 0}
    for choice, cnt in rows:
        counts[choice] = cnt
    total = counts["A"] + counts["B"]

    # Recent 20 votes
    recent = (
        db.query(models.FeatureVote, models.User)
        .join(models.User, models.FeatureVote.user_id == models.User.id)
        .filter(models.FeatureVote.round_key == round_key)
        .order_by(models.FeatureVote.created_at.desc())
        .limit(20)
        .all()
    )
    recent_list = [
        {
            "user_id": v.user_id,
            "username": u.mobile or u.email or str(u.id),
            "choice": v.choice,
            "created_at": v.created_at.isoformat() if v.created_at else None,
        }
        for v, u in recent
    ]

    return {
        "round_key": round_key,
        "total": total,
        "count_a": counts["A"],
        "count_b": counts["B"],
        "percent_a": round(counts["A"] / total * 100, 1) if total else 0,
        "percent_b": round(counts["B"] / total * 100, 1) if total else 0,
        "recent_votes": recent_list,
    }
