"""领养发布、协议模板、签署建档。"""

from __future__ import annotations

import base64
import re
from datetime import datetime
from pathlib import Path

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models import AdoptionAgreementTemplate, AdoptionPet, Customer, Pet

ADOPTION_DIR = Path("data/adoption")
ADOPTION_STATUS_ZH = {
    "available": "待领养",
    "adopted": "已领养",
    "paused": "暂不公开",
}
HEALTH_FLAG_ZH = {
    "yes": "是",
    "no": "否",
    "unknown": "未知",
}
STERILIZED_ZH = {"yes": "已绝育", "no": "未绝育", "unknown": "未知"}
VACCINATED_ZH = {"yes": "已疫苗", "no": "未疫苗", "unknown": "未知"}
DEWORMED_ZH = {"yes": "已驱虫", "no": "未驱虫", "unknown": "未知"}

DRAFT_MARK = "草稿，待院长确认"
DRAFT_TEMPLATE_TITLE = "领养协议"
DRAFT_TEMPLATE_BODY = (
    "【草稿，待院长确认】\n\n"
    "本页为系统预置占位文本，不是医院已确认的正式领养协议。\n"
    "请院长在后台替换为正式正文，并点击「确认可用于正式签署」后，客户才能签署。\n\n"
    "在正式文本确认前，小程序不能完成领养签署。"
)

ADOPTION_IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic"}
ADOPTION_VIDEO_EXT = {".mp4", ".mov", ".webm"}
ADOPTION_DOC_EXT = {".pdf", ".jpg", ".jpeg", ".png", ".webp"}
ADOPTION_MAX_IMG = 10 * 1024 * 1024
ADOPTION_MAX_VIDEO = 50 * 1024 * 1024
MAX_IMAGES = 6


class AdoptionError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def normalize_health_flag(value: str) -> str:
    raw = (value or "").strip().lower()
    if raw in {"yes", "y", "1", "true", "已绝育", "已疫苗", "已驱虫", "是"}:
        return "yes"
    if raw in {"no", "n", "0", "false", "未绝育", "未疫苗", "未驱虫", "否"}:
        return "no"
    return "unknown"


def normalize_phone(phone: str) -> str:
    return re.sub(r"\D", "", phone or "")[:20]


def is_cn_mobile(phone: str) -> bool:
    digits = normalize_phone(phone)
    return bool(re.fullmatch(r"1\d{10}", digits))


PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def html_to_text(raw: str) -> str:
    text = raw or ""
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    return text.replace("&nbsp;", " ").replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").strip()


def template_is_ready(tpl: AdoptionAgreementTemplate | None) -> bool:
    if not tpl:
        return False
    body = (tpl.body_text or "").strip()
    if not body:
        return False
    if (tpl.status or "") != "confirmed":
        return False
    if DRAFT_MARK in body:
        return False
    return True


def ensure_template(db: Session) -> AdoptionAgreementTemplate:
    tpl = db.query(AdoptionAgreementTemplate).order_by(AdoptionAgreementTemplate.id.asc()).first()
    if tpl:
        return tpl
    tpl = AdoptionAgreementTemplate(
        title=DRAFT_TEMPLATE_TITLE,
        body_text=DRAFT_TEMPLATE_BODY,
        status="draft",
    )
    db.add(tpl)
    db.commit()
    db.refresh(tpl)
    return tpl


def save_template(db: Session, *, title: str, body_text: str, updated_by: str) -> AdoptionAgreementTemplate:
    tpl = ensure_template(db)
    new_title = (title or "").strip()[:120] or DRAFT_TEMPLATE_TITLE
    new_body = (body_text or "").strip()
    changed = (tpl.title or "") != new_title or (tpl.body_text or "") != new_body
    tpl.title = new_title
    tpl.body_text = new_body
    tpl.updated_by = (updated_by or "")[:80]
    tpl.updated_at = datetime.utcnow()
    if changed:
        tpl.status = "draft"
        tpl.confirmed_at = None
        tpl.confirmed_by = ""
    db.commit()
    db.refresh(tpl)
    return tpl


def confirm_template(db: Session, *, confirmed_by: str) -> AdoptionAgreementTemplate:
    tpl = ensure_template(db)
    body = (tpl.body_text or "").strip()
    if not body:
        raise AdoptionError("协议正文为空，不能确认用于正式签署")
    if DRAFT_MARK in body:
        raise AdoptionError("正文仍含「草稿，待院长确认」，请先替换为院长确认后的正式文本")
    tpl.status = "confirmed"
    tpl.confirmed_at = datetime.utcnow()
    tpl.confirmed_by = (confirmed_by or "")[:80]
    tpl.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(tpl)
    return tpl


def image_indexes(pet: AdoptionPet) -> list[int]:
    return [n for n in range(1, MAX_IMAGES + 1) if pet.image_path(n)]


def public_pet_payload(pet: AdoptionPet, *, include_private: bool = False) -> dict:
    images = image_indexes(pet)
    data = {
        "id": pet.id,
        "name": pet.name,
        "species": pet.species,
        "breed": pet.breed,
        "age_estimate": pet.age_estimate,
        "gender": pet.gender,
        "personality": pet.personality,
        "health_note": pet.health_note,
        "requirements": pet.requirements,
        "sterilized": pet.sterilized or "unknown",
        "vaccinated": pet.vaccinated or "unknown",
        "dewormed": pet.dewormed or "unknown",
        "sterilized_zh": STERILIZED_ZH.get(pet.sterilized or "unknown", "未知"),
        "vaccinated_zh": VACCINATED_ZH.get(pet.vaccinated or "unknown", "未知"),
        "dewormed_zh": DEWORMED_ZH.get(pet.dewormed or "unknown", "未知"),
        "has_image1": bool(pet.image1_path),
        "has_image2": bool(pet.image2_path),
        "has_video": bool(pet.video_path),
        "image_indexes": images,
        "image_count": len(images),
        "status": pet.status,
        "status_zh": ADOPTION_STATUS_ZH.get(pet.status, pet.status),
        "can_sign": pet.status == "available",
    }
    if include_private:
        data.update({
            "adopter_name": pet.adopter_name or "",
            "adopter_phone": pet.adopter_phone or "",
            "adopter_address": pet.adopter_address or "",
            "customer_id": pet.customer_id,
            "medical_pet_id": pet.medical_pet_id,
        })
    return data


def save_upload(upload, prefix: str, *, allowed: set[str], max_size: int) -> str:
    ADOPTION_DIR.mkdir(parents=True, exist_ok=True)
    ext = Path(getattr(upload, "filename", "") or "").suffix.lower()
    if ext not in allowed:
        raise AdoptionError(f"不支持的文件类型 {ext}")
    content = upload.file.read()
    if len(content) > max_size:
        raise AdoptionError(f"文件超过 {max_size // (1024 * 1024)}MB 上限", 413)
    fname = f"{prefix}_{int(datetime.utcnow().timestamp() * 1000)}{ext}"
    dest = ADOPTION_DIR / fname
    dest.write_bytes(content)
    return str(dest)


def decode_signature_png(data_url: str) -> bytes:
    raw = (data_url or "").strip()
    if not raw:
        raise AdoptionError("请手写签名")
    if "," in raw and raw.lower().startswith("data:"):
        raw = raw.split(",", 1)[1]
    try:
        blob = base64.b64decode(raw, validate=False)
    except Exception as exc:
        raise AdoptionError("签名数据无效") from exc
    if len(blob) < 80:
        raise AdoptionError("请手写签名")
    if len(blob) > 2 * 1024 * 1024:
        raise AdoptionError("签名图片过大")
    if not blob.startswith(PNG_MAGIC):
        raise AdoptionError("签名必须是 PNG 图片")
    return blob


def save_signature_png(data_url: str, pet_id: int) -> str:
    blob = decode_signature_png(data_url)
    ADOPTION_DIR.mkdir(parents=True, exist_ok=True)
    dest = ADOPTION_DIR / f"sign_{pet_id}_{int(datetime.utcnow().timestamp() * 1000)}.png"
    dest.write_bytes(blob)
    return str(dest)


def find_customer_by_phone(db: Session, phone: str) -> Customer | None:
    digits = normalize_phone(phone)
    raw = (phone or "").strip()
    if not digits and not raw:
        return None
    candidates = (
        db.query(Customer)
        .filter(Customer.phone.in_([p for p in {raw, digits} if p]))
        .order_by(Customer.id.asc())
        .all()
    )
    if candidates:
        return candidates[0]
    extras = db.query(Customer).filter(Customer.phones_extra.like(f"%{digits or raw}%")).order_by(Customer.id.asc()).all()
    for cust in extras:
        tokens = [normalize_phone(x) for x in (cust.phones_extra or "").split(",") if x.strip()]
        if digits and digits in tokens:
            return cust
        if raw and raw in [x.strip() for x in (cust.phones_extra or "").split(",") if x.strip()]:
            return cust
    return None


def _apply_customer_fields(cust: Customer, *, name: str, phone: str, address: str, id_number: str) -> None:
    if not (cust.name or "").strip():
        cust.name = name[:120]
    if address and not (cust.address or "").strip():
        cust.address = address[:500]
    if id_number and not (cust.id_number or "").strip():
        cust.id_number = id_number[:40]
    if phone and not (cust.phone or "").strip():
        cust.phone = phone[:40]
    cust.updated_at = datetime.utcnow()


def _reuse_or_create_medical_pet(db: Session, customer: Customer, adoption: AdoptionPet) -> Pet:
    if adoption.medical_pet_id:
        existing = db.get(Pet, adoption.medical_pet_id)
        if existing:
            if existing.customer_id != customer.id:
                existing.customer_id = customer.id
            return existing
    return _create_medical_pet(db, customer, adoption)


def _create_medical_pet(db: Session, customer: Customer, adoption: AdoptionPet) -> Pet:
    species = adoption.species if adoption.species in {"cat", "dog", "other", "exotic"} else "other"
    if species == "exotic":
        species = "other"
    pet = Pet(
        customer_id=customer.id,
        name=(adoption.name or "未命名")[:120],
        species=species if species in {"cat", "dog", "other"} else "other",
        breed=(adoption.breed or "")[:80],
        gender=adoption.gender if adoption.gender in {"male", "female", "unknown"} else "unknown",
        birthday_estimate=(adoption.age_estimate or "")[:40],
        is_neutered=(adoption.sterilized == "yes"),
        is_stray=True,
        notes=f"来自领养档案 #{adoption.id}",
        store="",
    )
    db.add(pet)
    db.flush()
    return pet


def _claim_for_adoption(db: Session, pet_id: int, allowed_statuses: tuple[str, ...]) -> AdoptionPet:
    now = datetime.utcnow()
    result = db.execute(
        update(AdoptionPet)
        .where(AdoptionPet.id == pet_id, AdoptionPet.status.in_(allowed_statuses))
        .values(status="adopted", adopted_at=now, updated_at=now)
    )
    if result.rowcount != 1:
        db.rollback()
        pet = db.get(AdoptionPet, pet_id)
        if not pet:
            raise AdoptionError("动物不存在", 404)
        if pet.status == "adopted":
            raise AdoptionError("该动物已被领养", 409)
        raise AdoptionError("该动物暂不可签署领养", 409)
    pet = db.get(AdoptionPet, pet_id)
    if not pet:
        raise AdoptionError("动物不存在", 404)
    return pet


def complete_adoption(
    db: Session,
    pet_id: int,
    *,
    adopter_name: str,
    adopter_phone: str,
    adopter_address: str = "",
    adopter_id_number: str = "",
    channel: str,
    signature_path: str = "",
    agreement_path: str = "",
    signed_agreement_text: str = "",
) -> AdoptionPet:
    name = (adopter_name or "").strip()
    phone_raw = (adopter_phone or "").strip()
    phone = normalize_phone(phone_raw) or phone_raw
    address = (adopter_address or "").strip()[:500]
    id_number = (adopter_id_number or "").strip()[:40]
    if not name:
        raise AdoptionError("请填写领养人姓名")
    if not is_cn_mobile(phone):
        raise AdoptionError("请填写 11 位中国大陆手机号")
    if channel == "online" and not signature_path:
        raise AdoptionError("请手写签名")
    if channel == "paper" and not agreement_path:
        raise AdoptionError("补录已领养必须上传已签署的协议")

    allowed = ("available",) if channel == "online" else ("available", "paused")
    try:
        pet = _claim_for_adoption(db, pet_id, allowed)
        customer = find_customer_by_phone(db, phone)
        if customer:
            _apply_customer_fields(customer, name=name, phone=phone, address=address, id_number=id_number)
        else:
            customer = Customer(
                name=name[:120],
                phone=phone[:40],
                address=address,
                id_number=id_number,
                source="adoption",
            )
            db.add(customer)
            db.flush()
        medical_pet = _reuse_or_create_medical_pet(db, customer, pet)
        pet.adopter_name = name[:120]
        pet.adopter_phone = phone[:40]
        pet.adopter_address = address
        pet.adopter_id_number = id_number
        pet.adoption_channel = channel
        pet.signature_path = signature_path or pet.signature_path
        pet.signed_agreement_text = signed_agreement_text or pet.signed_agreement_text
        if agreement_path:
            pet.adoption_agreement_path = agreement_path
        pet.customer_id = customer.id
        pet.medical_pet_id = medical_pet.id
        pet.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(pet)
        return pet
    except Exception:
        db.rollback()
        raise


def undo_adoption(db: Session, pet_id: int) -> AdoptionPet:
    pet = db.get(AdoptionPet, pet_id)
    if not pet:
        raise AdoptionError("动物不存在", 404)
    if pet.status != "adopted":
        raise AdoptionError("只有已领养的动物可以撤销")
    pet.status = "paused"
    pet.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(pet)
    return pet


def ordered_pets(db: Session) -> list[AdoptionPet]:
    return db.query(AdoptionPet).order_by(AdoptionPet.sort_order.asc(), AdoptionPet.id.desc()).all()


def next_sort_order(db: Session) -> int:
    pets = ordered_pets(db)
    if not pets:
        return 0
    return max(p.sort_order or 0 for p in pets) + 1


def normalize_sort_orders(db: Session) -> list[AdoptionPet]:
    pets = ordered_pets(db)
    for idx, pet in enumerate(pets):
        pet.sort_order = idx
    db.commit()
    return ordered_pets(db)


def move_pet(db: Session, pet_id: int, direction: str) -> None:
    pets = normalize_sort_orders(db)
    index = next((i for i, p in enumerate(pets) if p.id == pet_id), -1)
    if index < 0:
        raise AdoptionError("动物不存在", 404)
    swap_with = index - 1 if direction == "up" else index + 1
    if swap_with < 0 or swap_with >= len(pets):
        return
    pets[index].sort_order, pets[swap_with].sort_order = pets[swap_with].sort_order, pets[index].sort_order
    db.commit()
