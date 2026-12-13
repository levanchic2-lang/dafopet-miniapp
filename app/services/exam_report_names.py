"""检查报告下载文件名。

只在下载时决定名字：不改磁盘上的文件，也不改 exam_reports.original_name。
宠物名优先取检查单所属就诊（exam_orders.visit_id → visits.pet_id → pets.name）。
就诊不存在、没有宠物或宠物名为空时，再看血常规 / 显微镜 / B超 / X光生成表自己的 pet_id。
两边都没有可用名字时，保持原文件名。
"""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import quote

from sqlalchemy.orm import Session

from app.models import (
    CbcReport,
    ExamOrder,
    ExamReport,
    MicroscopyReport,
    Pet,
    UltrasoundReport,
    Visit,
    XrayReport,
)

# Windows / 通用文件名非法字符，以及 C0 控制字符和 DEL。
_ILLEGAL_FILENAME = re.compile(r'[\x00-\x1f\x7f\\/:*?"<>|]')

_GENERATED_REPORT_MODELS = (CbcReport, MicroscopyReport, UltrasoundReport, XrayReport)


def sanitize_pet_filename(name: str | None) -> str:
    """去掉宠物名里不能放进文件名的字符。清完为空则调用方保持原文件名。"""
    text = unicodedata.normalize("NFC", name or "")
    text = _ILLEGAL_FILENAME.sub("", text)
    return text.strip().strip(".")


def exam_report_download_name(original_name: str | None, pet_name: str | None) -> str:
    """原文件名已含这只宠物的名字时原样返回，否则在前面加上清理后的宠物名。"""
    original = original_name or ""
    raw = unicodedata.normalize("NFC", (pet_name or "").strip())
    safe = sanitize_pet_filename(raw)
    if not safe or not original:
        return original
    folded = unicodedata.normalize("NFC", original)
    if (raw and raw in folded) or safe in folded:
        return original
    return f"{safe}_{original}"


def content_disposition(disposition: str, filename: str) -> str:
    """中文文件名只用 filename* 百分号编码，避免响应头按 latin-1 写出时乱码。"""
    kind = "inline" if disposition == "inline" else "attachment"
    encoded = quote(filename or "report", safe="")
    return f"{kind}; filename*=UTF-8''{encoded}"


def _usable_pet_name(pet: Pet | None) -> str:
    if pet and (pet.name or "").strip():
        return pet.name
    return ""


def _generated_report_pet_name(db: Session, exam_report_id: int) -> str:
    for model in _GENERATED_REPORT_MODELS:
        row = (
            db.query(model)
            .filter(model.exam_report_id == exam_report_id, model.pet_id.isnot(None))
            .order_by(model.id.desc())
            .first()
        )
        if row is None:
            continue
        name = _usable_pet_name(db.get(Pet, row.pet_id))
        if name:
            return name
    return ""


def resolve_exam_order_pet_name(db: Session, order: ExamOrder | None) -> str:
    if order is None:
        return ""
    visit = db.get(Visit, order.visit_id) if order.visit_id else None
    if visit is not None and visit.pet_id:
        name = _usable_pet_name(db.get(Pet, visit.pet_id))
        if name:
            return name
    for report in order.reports or []:
        name = _generated_report_pet_name(db, report.id)
        if name:
            return name
    return ""


def resolve_exam_report_pet_name(db: Session, report: ExamReport | None) -> str:
    if report is None:
        return ""
    order = db.get(ExamOrder, report.exam_order_id) if report.exam_order_id else None
    name = resolve_exam_order_pet_name(db, order)
    if name:
        return name
    if not report.id:
        return ""
    return _generated_report_pet_name(db, report.id)


def exam_report_download_filename(db: Session, report: ExamReport, fallback: str = "") -> str:
    base = (report.original_name or "").strip() or (fallback or "").strip()
    return exam_report_download_name(base, resolve_exam_report_pet_name(db, report))
