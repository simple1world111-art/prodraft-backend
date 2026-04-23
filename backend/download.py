from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse, RedirectResponse
from sqlalchemy.orm import Session
from sqlalchemy import func
from datetime import datetime
import requests as http_requests
import subprocess
import tempfile
import os
import logging
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont

from .database import get_db
from .auth import get_current_user
from .models import User, UserDownloadRecord, UserAdDownloadBonus, Task
from .schemas import DownloadRequestSchema, DownloadStatusResponse
from .crud import get_site_config

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/download", tags=["download"])

# --- Download cost & limits ---
# Free users: 3 daily credits. Image costs 1, Video costs 3.
FREE_DAILY_DOWNLOAD_CREDITS = 3
IMAGE_DOWNLOAD_COST = 1
VIDEO_DOWNLOAD_COST = 3

# VIP daily video limits (images unlimited for all VIP tiers)
VIP_VIDEO_LIMITS = {
    1: 10,   # Silver
    2: 30,   # Gold
    3: -1,   # Platinum (unlimited)
}

DEFAULT_WATERMARK_DOMAIN = "prodraft.top"

def _resolve_domain(request) -> str:
    """Extract the real public domain from proxy headers, ignoring internal IPs."""
    # Prefer X-Forwarded-Host (set by Nginx), then Host header
    raw = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host", "")
    )
    domain = raw.split(":")[0].strip()
    # Reject internal / loopback addresses
    if not domain or domain in ("127.0.0.1", "localhost", "0.0.0.0") or domain.startswith("10.") or domain.startswith("192.168."):
        return DEFAULT_WATERMARK_DOMAIN
    return domain


def _is_vip(user: User) -> bool:
    """Check if user has an active VIP subscription."""
    return bool(
        user.is_vip and user.is_vip > 0
        and user.subscription_end_date
        and user.subscription_end_date >= datetime.utcnow()
    )


def _get_download_counts(db: Session, user_id: int, today):
    """Get image and video download counts for a user today."""
    image_count = db.query(func.count(UserDownloadRecord.id)).join(Task).filter(
        UserDownloadRecord.user_id == user_id,
        UserDownloadRecord.download_date == today,
        Task.type == 'IMAGE'
    ).scalar() or 0

    video_count = db.query(func.count(UserDownloadRecord.id)).join(Task).filter(
        UserDownloadRecord.user_id == user_id,
        UserDownloadRecord.download_date == today,
        Task.type.in_(['VIDEO', 'VIDEO2VIDEO'])
    ).scalar() or 0

    return image_count, video_count


def _get_ad_bonus_count(db: Session, user_id: int, today) -> int:
    """Get the number of ad-bonus download credits earned today."""
    return db.query(func.count(UserAdDownloadBonus.id)).filter(
        UserAdDownloadBonus.user_id == user_id,
        UserAdDownloadBonus.bonus_date == today,
    ).scalar() or 0


def _get_ad_bonus_limit(db: Session) -> int:
    """Max ad-bonus downloads per day (from SiteConfig)."""
    return int(get_site_config(db, "ad_download_bonus_limit", "5"))


@router.get("/status", response_model=DownloadStatusResponse)
def get_download_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    today = datetime.utcnow().date()
    vip_level = current_user.is_vip if _is_vip(current_user) else 0

    image_count, video_count = _get_download_counts(db, current_user.id, today)

    if vip_level > 0:
        video_limit = VIP_VIDEO_LIMITS.get(vip_level, -1)
        return {
            "is_vip": True,
            "vip_level": vip_level,
            "daily_limit": -1,
            "used_today": image_count + video_count,
            "remaining": -1,
            "image_cost": 0,
            "video_cost": 1,
            "image_remaining": -1,
            "video_remaining": -1 if video_limit == -1 else max(0, video_limit - video_count),
            "image_used_today": image_count,
            "video_used_today": video_count,
            "ad_bonus_used": 0,
            "ad_bonus_limit": 0,
            "ad_bonus_remaining": 0,
        }

    # Free user
    ad_bonus_count = _get_ad_bonus_count(db, current_user.id, today)
    effective_limit = FREE_DAILY_DOWNLOAD_CREDITS + ad_bonus_count
    used_credits = image_count * IMAGE_DOWNLOAD_COST + video_count * VIDEO_DOWNLOAD_COST
    remaining_credits = max(0, effective_limit - used_credits)

    return {
        "is_vip": False,
        "vip_level": 0,
        "daily_limit": effective_limit,
        "used_today": used_credits,
        "remaining": remaining_credits,
        "image_cost": IMAGE_DOWNLOAD_COST,
        "video_cost": VIDEO_DOWNLOAD_COST,
        "image_remaining": remaining_credits // IMAGE_DOWNLOAD_COST if remaining_credits >= IMAGE_DOWNLOAD_COST else 0,
        "video_remaining": remaining_credits // VIDEO_DOWNLOAD_COST if remaining_credits >= VIDEO_DOWNLOAD_COST else 0,
        "image_used_today": image_count,
        "video_used_today": video_count,
        "ad_bonus_used": ad_bonus_count,
        "ad_bonus_limit": -1,
        "ad_bonus_remaining": -1,
    }


@router.post("/request")
def request_download(
    req: DownloadRequestSchema,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    vip_level = current_user.is_vip if _is_vip(current_user) else 0
    today = datetime.utcnow().date()

    # Determine task type
    task = db.query(Task).filter(Task.id == req.task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    is_video = task.type in ('VIDEO', 'VIDEO2VIDEO')

    image_count, video_count = _get_download_counts(db, current_user.id, today)

    if vip_level > 0:
        # VIP: check video limit for Silver/Gold
        if is_video:
            video_limit = VIP_VIDEO_LIMITS.get(vip_level, -1)
            if video_limit != -1 and video_count >= video_limit:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "DOWNLOAD_LIMIT_REACHED",
                        "message": f"You've reached your daily video download limit ({video_limit}). Upgrade your plan for more!",
                        "video_used_today": video_count,
                        "video_limit": video_limit,
                    }
                )
    else:
        # Free user: check credit-based limit (including ad bonus)
        ad_bonus_count = _get_ad_bonus_count(db, current_user.id, today)
        effective_limit = FREE_DAILY_DOWNLOAD_CREDITS + ad_bonus_count
        cost = VIDEO_DOWNLOAD_COST if is_video else IMAGE_DOWNLOAD_COST
        used_credits = image_count * IMAGE_DOWNLOAD_COST + video_count * VIDEO_DOWNLOAD_COST
        if used_credits + cost > effective_limit:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "DOWNLOAD_LIMIT_REACHED",
                    "message": f"Not enough free downloads remaining today. Images cost {IMAGE_DOWNLOAD_COST}, videos cost {VIDEO_DOWNLOAD_COST}. Subscribe to VIP for more!",
                    "used_today": used_credits,
                    "daily_limit": effective_limit,
                }
            )

    record = UserDownloadRecord(
        user_id=current_user.id,
        task_id=req.task_id,
        download_date=today
    )
    db.add(record)
    db.commit()

    # Recalculate remaining
    new_image_count = image_count + (0 if is_video else 1)
    new_video_count = video_count + (1 if is_video else 0)

    if vip_level > 0:
        video_limit = VIP_VIDEO_LIMITS.get(vip_level, -1)
        remaining = -1 if video_limit == -1 else max(0, video_limit - new_video_count)
    else:
        ad_bonus_count = _get_ad_bonus_count(db, current_user.id, today)
        effective_limit = FREE_DAILY_DOWNLOAD_CREDITS + ad_bonus_count
        used_credits = new_image_count * IMAGE_DOWNLOAD_COST + new_video_count * VIDEO_DOWNLOAD_COST
        remaining = max(0, effective_limit - used_credits)

    return {
        "allowed": True,
        "remaining": remaining,
    }


@router.post("/ad-bonus")
def claim_ad_download_bonus(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Watch an ad to earn +1 download credit (free users only)."""
    vip_level = current_user.is_vip if _is_vip(current_user) else 0
    if vip_level > 0:
        raise HTTPException(status_code=400, detail="VIP users don't need ad bonus downloads")

    today = datetime.utcnow().date()
    ad_bonus_count = _get_ad_bonus_count(db, current_user.id, today)
    ad_bonus_limit = _get_ad_bonus_limit(db)

    if ad_bonus_count >= ad_bonus_limit:
        raise HTTPException(status_code=400, detail="Daily ad bonus limit reached")

    bonus = UserAdDownloadBonus(
        user_id=current_user.id,
        bonus_date=today,
    )
    db.add(bonus)
    db.commit()

    new_bonus_count = ad_bonus_count + 1
    return {
        "success": True,
        "ad_bonus_used": new_bonus_count,
        "ad_bonus_limit": ad_bonus_limit,
        "ad_bonus_remaining": max(0, ad_bonus_limit - new_bonus_count),
        "new_daily_limit": FREE_DAILY_DOWNLOAD_CREDITS + new_bonus_count,
    }


@router.get("/file")
def download_file(
    task_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    VIP  → 302 redirect to CDN original file
    Free → real-time watermarked file (Pillow for images, FFmpeg for videos)
    """
    task = db.query(Task).filter(Task.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.user_id != current_user.id and not task.is_public:
        raise HTTPException(status_code=403, detail="Access denied")
    if not task.output_url:
        raise HTTPException(status_code=404, detail="No output available")

    vip_level = current_user.is_vip if _is_vip(current_user) else 0
    is_video = task.type in ('VIDEO', 'VIDEO2VIDEO')
    today = datetime.utcnow().date()

    # VIP → proxy original file (no watermark)
    if vip_level > 0:
        # Check video limit for Silver/Gold
        if is_video:
            video_limit = VIP_VIDEO_LIMITS.get(vip_level, -1)
            if video_limit != -1:
                _, video_count = _get_download_counts(db, current_user.id, today)
                if video_count >= video_limit:
                    raise HTTPException(
                        status_code=403,
                        detail={
                            "code": "DOWNLOAD_LIMIT_REACHED",
                            "message": f"You've reached your daily video download limit ({video_limit}). Upgrade your plan for more!",
                            "video_used_today": video_count,
                            "video_limit": video_limit,
                        }
                    )
        # Record download for analytics
        record = UserDownloadRecord(
            user_id=current_user.id,
            task_id=task_id,
            download_date=today
        )
        db.add(record)
        db.commit()
        return _download_original(task.output_url, task_id, domain=_resolve_domain(request))

    # Free user → check credit-based daily limit (including ad bonus)
    cost = VIDEO_DOWNLOAD_COST if is_video else IMAGE_DOWNLOAD_COST
    image_count, video_count = _get_download_counts(db, current_user.id, today)
    ad_bonus_count = _get_ad_bonus_count(db, current_user.id, today)
    effective_limit = FREE_DAILY_DOWNLOAD_CREDITS + ad_bonus_count
    used_credits = image_count * IMAGE_DOWNLOAD_COST + video_count * VIDEO_DOWNLOAD_COST

    if used_credits + cost > effective_limit:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "DOWNLOAD_LIMIT_REACHED",
                "message": "Not enough free downloads remaining. Subscribe to VIP for unlimited watermark-free downloads!",
                "used_today": used_credits,
                "daily_limit": effective_limit,
            }
        )

    # Record download
    record = UserDownloadRecord(
        user_id=current_user.id,
        task_id=task_id,
        download_date=today
    )
    db.add(record)
    db.commit()

    new_used = used_credits + cost
    remaining = max(0, effective_limit - new_used)

    # Determine media type and process
    output_url = task.output_url
    domain = _resolve_domain(request)

    if is_video:
        response = _download_watermarked_video(output_url, task_id, domain)
    else:
        response = _download_watermarked_image(output_url, task_id, domain)

    response.headers["X-Download-Remaining"] = str(remaining)
    response.headers["Access-Control-Expose-Headers"] = "X-Download-Remaining"
    return response


def _download_original(url: str, task_id: int, domain: str = ""):
    """Proxy the original file from CDN without any watermark (for VIP users)."""
    is_video = any(url.lower().endswith(ext) for ext in ['.mp4', '.webm', '.mov'])

    resp = http_requests.get(url, timeout=60, stream=True)
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail="Failed to fetch file from storage")

    # Determine content-type from file extension (CloudFront often returns binary/octet-stream)
    url_lower = url.lower()
    if url_lower.endswith('.mp4'):
        content_type, ext = 'video/mp4', '.mp4'
    elif url_lower.endswith('.webm'):
        content_type, ext = 'video/webm', '.webm'
    elif url_lower.endswith('.mov'):
        content_type, ext = 'video/quicktime', '.mov'
    elif url_lower.endswith('.png'):
        content_type, ext = 'image/png', '.png'
    elif url_lower.endswith('.webp'):
        content_type, ext = 'image/webp', '.webp'
    else:
        content_type, ext = 'image/jpeg', '.jpg'

    def iterfile():
        for chunk in resp.iter_content(chunk_size=65536):
            yield chunk

    prefix = domain.replace('.', '-') if domain else 'download'

    return StreamingResponse(
        iterfile(),
        media_type=content_type,
        headers={
            "Content-Disposition": f'attachment; filename="{prefix}-{task_id}{ext}"'
        }
    )


def _download_watermarked_image(url: str, task_id: int, domain: str = ""):
    """Fetch original image from CDN, add tiled watermark via Pillow, return as PNG."""
    resp = http_requests.get(url, timeout=30)
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail="Failed to fetch image from storage")

    watermark_text = f"Created by {domain}" if domain else f"Created by {DEFAULT_WATERMARK_DOMAIN}"
    img = Image.open(BytesIO(resp.content)).convert("RGBA")
    watermarked = _add_image_watermark(img, watermark_text)

    output_buf = BytesIO()
    watermarked.save(output_buf, format="PNG", quality=95)
    output_buf.seek(0)

    prefix = domain.replace('.', '-') if domain else 'download'
    return StreamingResponse(
        output_buf,
        media_type="image/png",
        headers={
            "Content-Disposition": f'attachment; filename="{prefix}-{task_id}.png"'
        }
    )


def _download_watermarked_video(url: str, task_id: int, domain: str = ""):
    """Fetch original video from CDN, overlay a tiled watermark PNG via FFmpeg, return as MP4."""
    tmp_input = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
    tmp_output = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
    tmp_overlay = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    tmp_input.close()
    tmp_output.close()
    tmp_overlay.close()

    try:
        resp = http_requests.get(url, timeout=60, stream=True)
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Failed to fetch video from storage")

        with open(tmp_input.name, 'wb') as f:
            for chunk in resp.iter_content(chunk_size=8192):
                f.write(chunk)

        # Get video dimensions via ffprobe
        probe_cmd = [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height",
            "-of", "csv=p=0",
            tmp_input.name
        ]
        probe_result = subprocess.run(probe_cmd, capture_output=True, timeout=15)
        if probe_result.returncode != 0:
            raise HTTPException(status_code=500, detail="Failed to probe video dimensions")

        dims = probe_result.stdout.decode().strip().split(',')
        vid_w, vid_h = int(dims[0]), int(dims[1])

        # Create watermark overlay PNG using the same Pillow function as images
        watermark_text = f"Created by {domain}" if domain else f"Created by {DEFAULT_WATERMARK_DOMAIN}"
        overlay_img = Image.new("RGBA", (vid_w, vid_h), (0, 0, 0, 0))
        overlay_img = _add_image_watermark(overlay_img, watermark_text)
        overlay_img.save(tmp_overlay.name, format="PNG")

        # Overlay watermark onto video
        ffmpeg_cmd = [
            "ffmpeg", "-y",
            "-i", tmp_input.name,
            "-i", tmp_overlay.name,
            "-filter_complex", "[0:v][1:v]overlay=0:0",
            "-codec:a", "copy",
            "-preset", "ultrafast",
            "-crf", "23",
            tmp_output.name
        ]

        result = subprocess.run(
            ffmpeg_cmd,
            capture_output=True,
            timeout=120
        )

        if result.returncode != 0:
            logger.error("FFmpeg watermark failed: %s", result.stderr.decode()[-500:])
            raise HTTPException(status_code=500, detail="Video watermark processing failed")

        def iterfile():
            try:
                with open(tmp_output.name, "rb") as f:
                    while chunk := f.read(65536):
                        yield chunk
            finally:
                for path in [tmp_input.name, tmp_output.name, tmp_overlay.name]:
                    if os.path.exists(path):
                        os.unlink(path)

        file_size = os.path.getsize(tmp_output.name)

        return StreamingResponse(
            iterfile(),
            media_type="video/mp4",
            headers={
                "Content-Disposition": f'attachment; filename="{domain.replace(".", "-") if domain else "download"}-{task_id}.mp4"',
                "Content-Length": str(file_size)
            }
        )

    except HTTPException:
        raise
    except Exception as e:
        for path in [tmp_input.name, tmp_output.name, tmp_overlay.name]:
            if os.path.exists(path):
                os.unlink(path)
        logger.exception("Video watermark error for task %d", task_id)
        raise HTTPException(status_code=500, detail="Video watermark processing failed")


def _add_image_watermark(img: Image.Image, watermark_text: str = "") -> Image.Image:
    """Add tiled diagonal watermark text across the entire image.
    Uses dual-color (dark shadow + white text) for visibility on any background."""
    text = watermark_text or f"Created by {DEFAULT_WATERMARK_DOMAIN}"
    txt_layer = Image.new("RGBA", img.size, (0, 0, 0, 0))

    font_size = max(24, int(img.height * 0.04))
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", font_size)
    except Exception:
        font = ImageFont.load_default()

    draw = ImageDraw.Draw(txt_layer)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]

    # Padding around text for rotation
    pad = 20
    single_w, single_h = tw + pad * 2, th + pad * 2
    spacing_x = tw + 120
    spacing_y = th + 160

    for y in range(-img.height, img.height * 2, spacing_y):
        for x in range(-img.width, img.width * 2, spacing_x):
            single = Image.new("RGBA", (single_w, single_h), (0, 0, 0, 0))
            d = ImageDraw.Draw(single)
            # Dark shadow for visibility on light backgrounds
            for dx, dy in [(-2, -2), (-2, 2), (2, -2), (2, 2), (0, -2), (0, 2), (-2, 0), (2, 0)]:
                d.text((pad + dx, pad + dy), text, font=font, fill=(0, 0, 0, 85))
            # White text for visibility on dark backgrounds
            d.text((pad, pad), text, font=font, fill=(255, 255, 255, 110))
            rotated = single.rotate(30, expand=True, resample=Image.BICUBIC)
            txt_layer.paste(rotated, (x, y), rotated)

    return Image.alpha_composite(img, txt_layer)
