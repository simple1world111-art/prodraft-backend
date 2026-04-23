"""
Global Announcement API routes.
Admin-managed announcements shown as popups to users.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import func, and_, or_
from datetime import datetime
from typing import Optional

from . import models, schemas, crud, auth, database

router = APIRouter(
    prefix="/announcements",
    tags=["announcements"],
)


# ─── User Endpoints ───

@router.get("/pending", response_model=schemas.PendingAnnouncementResponse)
def get_pending_announcement(
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Get the next unread active announcement for the current user."""
    popup_delay = crud.get_site_config_int(db, "announcement_popup_delay_seconds", 3)

    enabled = crud.get_site_config_int(db, "announcement_enabled", 1)
    if not enabled:
        return schemas.PendingAnnouncementResponse(announcement=None, popup_delay_seconds=popup_delay)

    now = datetime.utcnow()

    # Subquery: announcement IDs already read by this user
    read_ids = db.query(models.UserAnnouncementRead.announcement_id).filter(
        models.UserAnnouncementRead.user_id == current_user.id
    ).subquery()

    # Determine which audience types this user qualifies for
    is_email_user = current_user.google_id is None
    allowed_audiences = ["all"]
    if is_email_user:
        allowed_audiences.append("email_only")
    else:
        allowed_audiences.append("google_only")

    # Find first unread active announcement
    announcement = db.query(models.GlobalAnnouncement).filter(
        models.GlobalAnnouncement.is_active == True,
        models.GlobalAnnouncement.id.notin_(read_ids),
        models.GlobalAnnouncement.target_audience.in_(allowed_audiences),
        or_(models.GlobalAnnouncement.start_at.is_(None), models.GlobalAnnouncement.start_at <= now),
        or_(models.GlobalAnnouncement.end_at.is_(None), models.GlobalAnnouncement.end_at > now),
    ).order_by(
        models.GlobalAnnouncement.priority.desc(),
        models.GlobalAnnouncement.created_at.desc(),
    ).first()

    if not announcement:
        return schemas.PendingAnnouncementResponse(announcement=None, popup_delay_seconds=popup_delay)

    return schemas.PendingAnnouncementResponse(
        announcement=schemas.AnnouncementOut(
            id=announcement.id,
            title=announcement.title,
            body=announcement.body,
            cta_text=announcement.cta_text,
            cta_link=announcement.cta_link,
            image_url=announcement.image_url,
        ),
        popup_delay_seconds=popup_delay,
    )


@router.post("/{announcement_id}/read")
def mark_announcement_read(
    announcement_id: int,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Mark an announcement as read for current user."""
    # Verify announcement exists
    ann = db.query(models.GlobalAnnouncement).filter(
        models.GlobalAnnouncement.id == announcement_id
    ).first()
    if not ann:
        raise HTTPException(status_code=404, detail="Announcement not found")

    # Idempotent: check if already read
    existing = db.query(models.UserAnnouncementRead).filter(
        models.UserAnnouncementRead.user_id == current_user.id,
        models.UserAnnouncementRead.announcement_id == announcement_id,
    ).first()
    if existing:
        return {"status": "already_read"}

    read_record = models.UserAnnouncementRead(
        user_id=current_user.id,
        announcement_id=announcement_id,
    )
    db.add(read_record)
    db.commit()

    return {"status": "ok"}


# ─── Admin Endpoints ───

@router.get("/admin/list", response_model=schemas.AdminAnnouncementListResponse)
def admin_list_announcements(
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(auth.get_current_user),
):
    """Admin: List all announcements with read stats."""
    if current_admin.role not in ("admin", "moderator"):
        raise HTTPException(status_code=403, detail="Not authorized")

    total_users = db.query(func.count(models.User.id)).scalar() or 0

    announcements = db.query(models.GlobalAnnouncement).order_by(
        models.GlobalAnnouncement.created_at.desc()
    ).all()

    items = []
    for ann in announcements:
        read_count = db.query(func.count(models.UserAnnouncementRead.id)).filter(
            models.UserAnnouncementRead.announcement_id == ann.id
        ).scalar() or 0

        creator_email = None
        if ann.created_by:
            creator = db.query(models.User).filter(models.User.id == ann.created_by).first()
            if creator:
                creator_email = creator.email

        items.append(schemas.AdminAnnouncementOut(
            id=ann.id,
            title=ann.title,
            body=ann.body,
            cta_text=ann.cta_text,
            cta_link=ann.cta_link,
            image_url=ann.image_url,
            is_active=ann.is_active,
            priority=ann.priority,
            target_audience=ann.target_audience,
            start_at=ann.start_at,
            end_at=ann.end_at,
            created_by_email=creator_email,
            created_at=ann.created_at,
            read_count=read_count,
            total_users=total_users,
        ))

    return schemas.AdminAnnouncementListResponse(items=items, total=len(items))


@router.post("/admin/create", response_model=schemas.AdminAnnouncementOut)
def admin_create_announcement(
    req: schemas.AnnouncementCreate,
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(auth.get_current_user),
):
    """Admin: Create a new announcement."""
    if current_admin.role != "admin":
        raise HTTPException(status_code=403, detail="Super Admin privilege required")

    ann = models.GlobalAnnouncement(
        title=req.title,
        body=req.body,
        cta_text=req.cta_text,
        cta_link=req.cta_link,
        image_url=req.image_url,
        is_active=req.is_active,
        priority=req.priority,
        target_audience=req.target_audience,
        start_at=req.start_at,
        end_at=req.end_at,
        created_by=current_admin.id,
    )
    db.add(ann)
    db.commit()
    db.refresh(ann)

    return schemas.AdminAnnouncementOut(
        id=ann.id,
        title=ann.title,
        body=ann.body,
        cta_text=ann.cta_text,
        cta_link=ann.cta_link,
        image_url=ann.image_url,
        is_active=ann.is_active,
        priority=ann.priority,
        target_audience=ann.target_audience,
        start_at=ann.start_at,
        end_at=ann.end_at,
        created_by_email=current_admin.email,
        created_at=ann.created_at,
        read_count=0,
        total_users=0,
    )


@router.put("/admin/{announcement_id}", response_model=schemas.AdminAnnouncementOut)
def admin_update_announcement(
    announcement_id: int,
    req: schemas.AnnouncementUpdate,
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(auth.get_current_user),
):
    """Admin: Update an announcement."""
    if current_admin.role != "admin":
        raise HTTPException(status_code=403, detail="Super Admin privilege required")

    ann = db.query(models.GlobalAnnouncement).filter(
        models.GlobalAnnouncement.id == announcement_id
    ).first()
    if not ann:
        raise HTTPException(status_code=404, detail="Announcement not found")

    update_data = req.dict(exclude_unset=True)
    for key, value in update_data.items():
        setattr(ann, key, value)
    ann.updated_at = datetime.utcnow()

    db.commit()
    db.refresh(ann)

    read_count = db.query(func.count(models.UserAnnouncementRead.id)).filter(
        models.UserAnnouncementRead.announcement_id == ann.id
    ).scalar() or 0
    total_users = db.query(func.count(models.User.id)).scalar() or 0

    creator_email = None
    if ann.created_by:
        creator = db.query(models.User).filter(models.User.id == ann.created_by).first()
        if creator:
            creator_email = creator.email

    return schemas.AdminAnnouncementOut(
        id=ann.id,
        title=ann.title,
        body=ann.body,
        cta_text=ann.cta_text,
        cta_link=ann.cta_link,
        image_url=ann.image_url,
        is_active=ann.is_active,
        priority=ann.priority,
        target_audience=ann.target_audience,
        start_at=ann.start_at,
        end_at=ann.end_at,
        created_by_email=creator_email,
        created_at=ann.created_at,
        read_count=read_count,
        total_users=total_users,
    )


@router.delete("/admin/{announcement_id}")
def admin_delete_announcement(
    announcement_id: int,
    db: Session = Depends(database.get_db),
    current_admin: models.User = Depends(auth.get_current_user),
):
    """Admin: Delete an announcement (cascades to read records)."""
    if current_admin.role != "admin":
        raise HTTPException(status_code=403, detail="Super Admin privilege required")

    ann = db.query(models.GlobalAnnouncement).filter(
        models.GlobalAnnouncement.id == announcement_id
    ).first()
    if not ann:
        raise HTTPException(status_code=404, detail="Announcement not found")

    # Delete read records first
    db.query(models.UserAnnouncementRead).filter(
        models.UserAnnouncementRead.announcement_id == announcement_id
    ).delete()

    db.delete(ann)
    db.commit()

    return {"status": "deleted", "id": announcement_id}
