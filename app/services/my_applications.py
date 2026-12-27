"""小程序「我的订单」列表、详情照片与本人媒体授权。

列表按提交人 openid 过滤，支持分页、关键词和状态分组。封面与详情照片只取
当前有效、未 superseded 的图片。私有照片通过短期 HMAC 签名 URL 输出，本人
不受 showcase_consent 限制。
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import mimetypes
import re
import time
from pathlib import Path
from typing import Iterable
from urllib.parse import urlencode

from sqlalchemy import or_
from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.models import Application, ApplicationStatus, MediaFile, MediaKind
from app.time_utils import format_beijing, to_beijing

logger = logging.getLogger(__name__)

THUMB_MAX_PX = 320
MEDIA_TOKEN_TTL_SECONDS = 2 * 60 * 60
DEFAULT_PAGE_SIZE = 20
LEGACY_PAGE_SIZE = 50
MAX_PAGE_SIZE = 50

COMPLETED_STATUSES = {
    ApplicationStatus.surgery_completed.value,
    ApplicationStatus.rejected.value,
    ApplicationStatus.cancelled.value,
    ApplicationStatus.quarantined.value,
}

IN_PROGRESS_STATUSES = {
    ApplicationStatus.draft.value,
    ApplicationStatus.pending_ai.value,
    ApplicationStatus.pending_manual.value,
    ApplicationStatus.pre_approved.value,
    ApplicationStatus.approved.value,
    ApplicationStatus.scheduled.value,
    ApplicationStatus.arrived_verified.value,
    ApplicationStatus.no_show.value,
    ApplicationStatus.quarantine_restart_pending.value,
}

_VIDEO_SUFFIXES = {".mp4", ".mov", ".avi", ".webm", ".mkv", ".m4v"}
_IMAGE_KINDS = (
    MediaKind.application_image.value,
    MediaKind.surgery_before.value,
    MediaKind.surgery_after.value,
)
_COVER_KIND_ORDER = (
    MediaKind.application_image.value,
    MediaKind.surgery_before.value,
    MediaKind.surgery_after.value,
)


def mask_phone(value: str) -> str:
    text = (value or "").strip()
    if len(text) < 7:
        return text
    return text[:3] + "****" + text[-4:]


def month_key_for(row: Application) -> str:
    stamp = row.created_at or row.submitted_at or row.updated_at
    local = to_beijing(stamp) if stamp else None
    if not local:
        return ""
    return local.strftime("%Y-%m")


def status_group_of(status: str) -> str:
    code = (status or "").strip()
    if code in COMPLETED_STATUSES:
        return "completed"
    return "in_progress"


def parse_page(value, default: int = 1) -> int:
    try:
        page = int(value)
    except (TypeError, ValueError):
        return default
    return page if page >= 1 else default


def parse_page_size(value, default: int = DEFAULT_PAGE_SIZE) -> int:
    try:
        size = int(value)
    except (TypeError, ValueError):
        return default
    if size < 1:
        return default
    return min(size, MAX_PAGE_SIZE)


def payload_wants_paging(payload: dict | None) -> bool:
    data = payload or {}
    return any(key in data and data.get(key) not in (None, "") for key in ("page", "page_size", "q", "status_group"))


def _is_video_path(path: str) -> bool:
    return Path(path or "").suffix.lower() in _VIDEO_SUFFIXES


def is_current_media(media: MediaFile) -> bool:
    if bool(getattr(media, "restart_pending", False)):
        return False
    if media.is_current is False:
        return False
    if getattr(media, "superseded_at", None) is not None:
        return False
    return True


def is_display_image(media: MediaFile) -> bool:
    if media.kind not in _IMAGE_KINDS:
        return False
    if not is_current_media(media):
        return False
    return not _is_video_path(media.stored_path or "")


def current_images(media_rows: Iterable[MediaFile], kind: str) -> list[MediaFile]:
    rows = [m for m in media_rows if m.kind == kind and is_display_image(m)]
    rows.sort(key=lambda m: (m.id or 0))
    return rows


def pick_cover_media(media_rows: Iterable[MediaFile]) -> MediaFile | None:
    grouped = {kind: current_images(media_rows, kind) for kind in _COVER_KIND_ORDER}
    for kind in _COVER_KIND_ORDER:
        if grouped[kind]:
            return grouped[kind][0]
    return None


def resolve_media_path(stored_path: str) -> Path | None:
    raw = Path(stored_path or "")
    upload_root = Path(settings.upload_dir)
    candidates = [raw]
    if not raw.is_absolute():
        candidates.extend((upload_root / raw, upload_root.parent / raw))
    root = upload_root.resolve()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if not resolved.is_file():
            continue
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        return resolved
    return None


def _thumb_cache_path(media_id: int) -> Path:
    # 缩略图不能放进 /uploads 静态目录，否则可被按编号直接枚举。
    upload_root = Path(settings.upload_dir).resolve()
    cache_dir = upload_root.parent / f"{upload_root.name}_private_thumbs"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir / f"{int(media_id)}.jpg"


def ensure_thumbnail(media: MediaFile, max_px: int = THUMB_MAX_PX) -> Path | None:
    src = resolve_media_path(media.stored_path or "")
    if src is None:
        return None
    dest = _thumb_cache_path(media.id)
    try:
        src_mtime = src.stat().st_mtime
        if dest.is_file() and dest.stat().st_mtime >= src_mtime and dest.stat().st_size > 0:
            return dest
    except OSError:
        pass
    try:
        from PIL import Image, ImageOps

        with Image.open(src) as img:
            img = ImageOps.exif_transpose(img)
            img.thumbnail((max_px, max_px), Image.LANCZOS)
            if img.mode != "RGB":
                img = img.convert("RGB")
            dest.parent.mkdir(parents=True, exist_ok=True)
            img.save(dest, "JPEG", quality=78, optimize=True)
        return dest if dest.is_file() else None
    except Exception as exc:
        logger.warning("[my-apps] thumbnail failed media_id=%s: %s", media.id, exc)
        return None


def _sign_payload(secret: str, media_id: int, openid: str, thumb: bool, exp: int) -> str:
    message = f"{int(media_id)}|{1 if thumb else 0}|{int(exp)}|{openid}".encode("utf-8")
    return hmac.new((secret or "").encode("utf-8"), message, hashlib.sha256).hexdigest()


def build_media_url(
    base_url: str,
    secret: str,
    media_id: int,
    openid: str,
    *,
    thumb: bool,
    ttl_seconds: int = MEDIA_TOKEN_TTL_SECONDS,
    now: int | None = None,
) -> str:
    exp = int(now if now is not None else time.time()) + max(60, int(ttl_seconds))
    sig = _sign_payload(secret, media_id, openid, thumb, exp)
    query = urlencode(
        {
            "thumb": "1" if thumb else "0",
            "exp": str(exp),
            "oid": openid,
            "sig": sig,
        }
    )
    root = (base_url or "").rstrip("/")
    return f"{root}/api/wechat/app-media/{int(media_id)}?{query}"


def verify_media_token(
    secret: str,
    media_id: int,
    openid: str,
    thumb: bool,
    exp: str | int,
    sig: str,
    *,
    now: int | None = None,
) -> bool:
    try:
        expires_at = int(exp)
    except (TypeError, ValueError):
        return False
    supplied = (sig or "").strip().lower()
    owner = (openid or "").strip()
    if not supplied or not owner:
        return False
    expected = _sign_payload(secret, media_id, owner, thumb, expires_at)
    if not hmac.compare_digest(expected, supplied):
        return False
    current = int(now if now is not None else time.time())
    if expires_at < current:
        return False
    return True


def serialize_photo(media: MediaFile, base_url: str, secret: str, openid: str) -> dict:
    return {
        "id": media.id,
        "thumb_url": build_media_url(base_url, secret, media.id, openid, thumb=True),
        "url": build_media_url(base_url, secret, media.id, openid, thumb=False),
    }


def photo_groups(media_rows: Iterable[MediaFile], base_url: str, secret: str, openid: str) -> dict:
    rows = list(media_rows or [])
    return {
        "application_images": [
            serialize_photo(m, base_url, secret, openid)
            for m in current_images(rows, MediaKind.application_image.value)
        ],
        "surgery_before_images": [
            serialize_photo(m, base_url, secret, openid)
            for m in current_images(rows, MediaKind.surgery_before.value)
        ],
        "surgery_after_images": [
            serialize_photo(m, base_url, secret, openid)
            for m in current_images(rows, MediaKind.surgery_after.value)
        ],
    }


def cover_urls(media_rows: Iterable[MediaFile], base_url: str, secret: str, openid: str) -> tuple[str | None, str | None]:
    cover = pick_cover_media(media_rows)
    if cover is None:
        return None, None
    return (
        build_media_url(base_url, secret, cover.id, openid, thumb=True),
        build_media_url(base_url, secret, cover.id, openid, thumb=False),
    )


def _search_clause(keyword: str):
    text = (keyword or "").strip()
    if not text:
        return None
    clauses = []
    id_text = text[1:] if text.startswith("#") else text
    if re.fullmatch(r"\d+", id_text):
        clauses.append(Application.id == int(id_text))
    like = f"%{text}%"
    clauses.extend(
        [
            Application.cat_nickname.ilike(like),
            Application.address.ilike(like),
            Application.location_address.ilike(like),
            Application.health_note.ilike(like),
            Application.post_surgery_plan.ilike(like),
            Application.clinic_store.ilike(like),
        ]
    )
    return or_(*clauses)


def _base_owner_query(db: Session, openid: str):
    return db.query(Application).filter(Application.wechat_openid == openid)


def count_status_groups(db: Session, openid: str, keyword: str = "") -> dict[str, int]:
    query = _base_owner_query(db, openid)
    clause = _search_clause(keyword)
    if clause is not None:
        query = query.filter(clause)
    rows = query.with_entities(Application.status).all()
    counts = {"all": 0, "in_progress": 0, "completed": 0}
    for (status,) in rows:
        counts["all"] += 1
        counts[status_group_of(status)] += 1
    return counts


def list_owner_applications(
    db: Session,
    openid: str,
    *,
    page: int,
    page_size: int,
    keyword: str = "",
    status_group: str = "all",
) -> tuple[list[Application], int]:
    query = _base_owner_query(db, openid)
    clause = _search_clause(keyword)
    if clause is not None:
        query = query.filter(clause)
    group = (status_group or "all").strip() or "all"
    if group == "completed":
        query = query.filter(Application.status.in_(sorted(COMPLETED_STATUSES)))
    elif group == "in_progress":
        query = query.filter(Application.status.in_(sorted(IN_PROGRESS_STATUSES)))
    total = query.count()
    rows = (
        query.options(selectinload(Application.media))
        .order_by(Application.created_at.desc(), Application.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return rows, total


def serialize_list_item(
    row: Application,
    *,
    base_url: str,
    secret: str,
    openid: str,
    public_flags: dict,
) -> dict:
    notes = (row.reject_reason or "").strip()
    if len(notes) > 80:
        notes = notes[:80] + "…"
    health = (row.health_note or "").strip()
    if len(health) > 60:
        health = health[:60] + "…"
    thumb_url, cover_url = cover_urls(row.media or [], base_url, secret, openid)
    return {
        "id": row.id,
        "status": row.status,
        "clinic_store": row.clinic_store,
        "appointment_at": row.appointment_at,
        "phone_masked": mask_phone(row.phone),
        "note": notes,
        "cat_nickname": row.cat_nickname or "",
        "cat_gender": row.cat_gender or "",
        "age_estimate": row.age_estimate or "",
        "health_note_brief": health,
        "created_at": format_beijing(row.created_at) if row.created_at else "",
        "updated_at": format_beijing(row.updated_at) if row.updated_at else "",
        "month_key": month_key_for(row),
        "cover_thumb_url": thumb_url,
        "cover_url": cover_url,
        **public_flags,
    }


def serialize_detail_extras(
    row: Application,
    *,
    base_url: str,
    secret: str,
    openid: str,
) -> dict:
    extras = photo_groups(row.media or [], base_url, secret, openid)
    thumb_url, cover_url = cover_urls(row.media or [], base_url, secret, openid)
    extras.update(
        {
            "month_key": month_key_for(row),
            "location_address": row.location_address or "",
            "post_surgery_plan": row.post_surgery_plan or "",
            "cover_thumb_url": thumb_url,
            "cover_url": cover_url,
        }
    )
    return extras


def media_content_type(path: Path) -> str:
    ctype, _ = mimetypes.guess_type(str(path))
    ext = path.suffix.lower()
    if ext in {".mp4", ".m4v", ".mov"}:
        return "video/mp4"
    if ext == ".webm":
        return "video/webm"
    if ext == ".avi":
        return "video/x-msvideo"
    if ext in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if ext == ".png":
        return "image/png"
    if ext == ".webp":
        return "image/webp"
    return ctype or "application/octet-stream"
