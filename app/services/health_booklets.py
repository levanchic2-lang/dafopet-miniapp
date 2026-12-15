"""电脑端电子疫苗本 / 电子驱虫本。

按当前宠物汇总有效记录，供前台打开白底 A4 预览并下载 PDF。
不改客户小程序电子免疫证的取数和版式。

疫苗本只读 vaccinations，并排除 vaccine_type=deworming 与 status=voided。
驱虫本只读 deworming_records，排除 status=voided。批号仍从 notes 的「批号：」拆出，
与后台 _split_dew_notes() 同一规则。
下次到期提醒只看每一类里最近一次有效记录的下次日期，不用更早那次的日期。
"""

from __future__ import annotations

import re
from datetime import date, datetime
from html import escape
from typing import Any

from sqlalchemy import or_
from sqlalchemy.orm import Session, selectinload

from app.models import DewormingRecord, Pet, Vaccination
from app.services.exam_report_names import sanitize_pet_filename
from app.time_utils import beijing_now, beijing_today


_VACCINE_TYPE_ZH = {
    "rabies": "狂犬疫苗",
    "combo": "联苗",
    "combo_3": "猫三联疫苗",
    "combo_6": "犬六联疫苗",
    "canine_8": "犬八联疫苗",
    "other": "其他疫苗",
}
_VACCINE_REMINDER_ORDER = ["rabies", "combo", "combo_3", "combo_6", "canine_8", "other"]

_DEWORM_TYPE_ZH = {
    "external": "体外",
    "internal": "体内",
    "combo": "同驱",
}
_DEWORM_REMINDER_ZH = {
    "external": "体外驱虫",
    "internal": "体内驱虫",
    "combo": "同驱",
}
_DEWORM_REMINDER_ORDER = ["internal", "external", "combo"]

_SPECIES_ZH = {"cat": "猫", "dog": "犬", "other": "其他"}
_GENDER_ZH = {"male": "公", "female": "母", "unknown": "未知", "公": "公", "母": "母"}
_STORE_LABEL = {
    "东环店": "大风动物医院（东环店）",
    "横岗店": "大风动物医院（横岗店）",
    "大风动物医院（东环店）": "大风动物医院（东环店）",
    "大风动物医院（横岗店）": "大风动物医院（横岗店）",
}

_VACCINE_COLUMNS = ["序", "接种日期", "疫苗类型和品牌", "针次", "批号", "厂家", "接种医生", "下次日期"]
_VACCINE_WIDTHS = ["5%", "12%", "20%", "9%", "13%", "15%", "12%", "14%"]
_DEWORM_COLUMNS = ["序", "驱虫日期", "类型", "药品", "剂量", "批号", "医生", "下次日期"]
_DEWORM_WIDTHS = ["5%", "12%", "8%", "20%", "12%", "15%", "12%", "16%"]

_BATCH_IN_NOTES = re.compile(r"批号[:：]\s*([^\n]+)")
_DATE_PREFIX = re.compile(r"^\d{4}[-/]\d{1,2}")


def booklet_pdf_filename(title: str, pet_name: str, today: date | None = None) -> str:
    """电子疫苗本_宠物名_YYYYMMDD.pdf。宠物名去掉文件名非法字符。"""
    day = today or beijing_today()
    safe = sanitize_pet_filename(pet_name) or "未命名"
    return f"{title}_{safe}_{day.strftime('%Y%m%d')}.pdf"


def split_deworm_batch(notes: str | None) -> str:
    """与 app.main._split_dew_notes 相同：从 notes 抽出「批号：xxx」。"""
    if not notes:
        return ""
    matched = _BATCH_IN_NOTES.search(notes)
    if not matched:
        return ""
    return matched.group(1).strip()


def clinic_label(store: str | None) -> str:
    raw = (store or "").strip()
    if not raw:
        return "大风动物医院"
    return _STORE_LABEL.get(raw, raw)


def mask_phone(phone: str | None) -> str:
    raw = (phone or "").strip()
    if len(raw) >= 7:
        return f"{raw[:3]}****{raw[-4:]}"
    return raw


def build_vaccine_booklet(db: Session, pet: Pet, today: date | None = None) -> dict[str, Any]:
    today = today or beijing_today()
    rows = _vaccine_rows(db, pet.id)
    return _document(
        kind="vaccine",
        title="电子疫苗本",
        section_title="免疫接种记录",
        store_caption="接种门店",
        columns=_VACCINE_COLUMNS,
        col_widths=_VACCINE_WIDTHS,
        pet=pet,
        rows=rows,
        reminders=_reminders(rows, _VACCINE_REMINDER_ORDER, _vaccine_reminder_label, today),
        today=today,
    )


def build_deworming_booklet(db: Session, pet: Pet, today: date | None = None) -> dict[str, Any]:
    today = today or beijing_today()
    rows = _deworming_rows(db, pet.id)
    return _document(
        kind="deworming",
        title="电子驱虫本",
        section_title="驱虫记录",
        store_caption="驱虫门店",
        columns=_DEWORM_COLUMNS,
        col_widths=_DEWORM_WIDTHS,
        pet=pet,
        rows=rows,
        reminders=_reminders(rows, _DEWORM_REMINDER_ORDER, _deworm_reminder_label, today),
        today=today,
    )


def render_booklet_html(data: dict[str, Any], *, for_pdf: bool = False) -> str:
    rows = data.get("rows") or []
    footer = f"大风动物医院{data.get('title') or ''}"
    css = _CSS.replace("__FOOTER__", footer)
    info_html = _info_table(data.get("info_pairs") or [])
    if rows:
        records_html = _records_table(data.get("columns") or [], data.get("col_widths") or [], rows)
        count = f"（共 {len(rows)} 次）"
    else:
        records_html = '<div class="empty">暂无有效记录</div>'
        count = ""
    reminders_html = _reminders_html(data.get("reminders") or []) if rows else ""
    store_label = data.get("store_label") or "大风动物医院"
    store_line = ""
    if store_label != "大风动物医院":
        store_line = f'<div class="store">{_text(store_label)}</div>'
    toolbar = ""
    if not for_pdf:
        download = data.get("download_url") or ""
        download_html = f'<a href="{_text(download)}">下载 PDF</a>' if download else ""
        toolbar = (
            '<div class="toolbar">'
            f'<strong>{_text(data.get("title"))}</strong>'
            f'<span class="toolbar-pet">{_text(data.get("pet_name"), "未命名")}</span>'
            '<span class="spacer"></span>'
            '<button type="button" onclick="window.print()">打印</button>'
            f"{download_html}"
            "</div>"
        )
    body_class = "pdf" if for_pdf else "screen"
    pet_name = _text(data.get("pet_name"), "未命名")
    title = _text(data.get("title"))
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · {pet_name} · 大风动物医院</title>
<style>{css}</style>
</head>
<body class="{body_class}" data-kind="{_text(data.get('kind'), 'vaccine')}">
{toolbar}
<div class="stage"><article class="sheet">
  <header class="header">
    <div class="hospital">大风动物医院</div>
    {store_line}
    <h1>{title}</h1>
    <div class="pet-name">{pet_name}</div>
    <div class="meta"><span>仅本宠物有效记录</span><span>生成时间：{_text(data.get('issued_at'))}</span></div>
  </header>
  <div class="section-title">宠物与主人信息</div>
  <table class="info">{info_html}</table>
  <div class="section-title">{_text(data.get('section_title'))}{count}</div>
  {records_html}
  {reminders_html}
  <div class="notice">{_text(data.get('notice'))}</div>
  <div class="sign"><span>{_text(data.get('store_caption'))}：{_text(store_label)}</span><span>电子生成，无需手写签章</span></div>
</article></div>
</body>
</html>"""


def render_booklet_pdf(html: str) -> bytes:
    try:
        from weasyprint import HTML
    except ImportError as exc:
        raise RuntimeError("服务器未安装 PDF 组件 weasyprint") from exc
    return HTML(string=html).write_pdf()


def _document(
    *,
    kind: str,
    title: str,
    section_title: str,
    store_caption: str,
    columns: list[str],
    col_widths: list[str],
    pet: Pet,
    rows: list[dict[str, Any]],
    reminders: list[dict[str, str]],
    today: date,
) -> dict[str, Any]:
    customer = pet.customer
    pet_name = (pet.name or "").strip() or "未命名"
    certs: list[str] = []
    for row in rows:
        cert = (row.get("cert_no") or "").strip()
        if cert and cert not in certs:
            certs.append(cert)
    pairs = [
        ("主人", _or_dash((customer.name if customer else "") or "")),
        ("电话", _or_dash(mask_phone(customer.phone if customer else ""))),
        ("宠物", pet_name),
        ("病历号", _or_dash(pet.medical_record_no)),
        ("种类", _species(pet.species)),
        ("性别", _gender(pet.gender)),
        ("品种", _or_dash(pet.breed)),
        _birthday_pair(pet.birthday_estimate, today),
        ("毛色", _or_dash(pet.color_pattern)),
    ]
    chip = (pet.microchip_id or "").strip()
    if chip:
        pairs.append(("芯片号", chip))
    if certs:
        pairs.append(("狂犬免疫证号", "、".join(certs)))
    issued = beijing_now().strftime("%Y-%m-%d %H:%M")
    return {
        "kind": kind,
        "title": title,
        "section_title": section_title,
        "store_caption": store_caption,
        "store_label": clinic_label(pet.store),
        "pet_name": pet_name,
        "issued_at": issued,
        "download_url": "",
        "info_pairs": pairs,
        "columns": columns,
        "col_widths": col_widths,
        "rows": rows,
        "reminders": reminders,
        "empty": not rows,
        "notice": "本页依据医院系统有效记录生成。已作废记录不显示。如信息有误，请联系门店核对。",
    }


def _vaccine_rows(db: Session, pet_id: int) -> list[dict[str, Any]]:
    vaccinations = (
        db.query(Vaccination)
        .options(
            selectinload(Vaccination.rabies_record),
            selectinload(Vaccination.inventory_item),
        )
        .filter(
            Vaccination.pet_id == pet_id,
            or_(Vaccination.status.is_(None), Vaccination.status != "voided"),
        )
        .all()
    )
    kept = [row for row in vaccinations if _is_vaccine_row(row)]
    kept.sort(key=lambda row: ((row.vaccinated_date or "").strip(), row.id or 0))
    built: list[dict[str, Any]] = []
    for row in kept:
        rabies = row.rabies_record
        item = row.inventory_item
        type_key = (row.vaccine_type or "").strip().lower() or "other"
        type_label = _VACCINE_TYPE_ZH.get(type_key, "其他疫苗")
        brand = (row.vaccine_name or "").strip()
        if not brand or brand == type_label:
            primary, secondary = type_label, ""
        else:
            primary, secondary = brand, type_label
        manufacturer = ""
        if rabies is not None:
            manufacturer = (rabies.vaccine_manufacturer or "").strip()
        if not manufacturer and item is not None:
            manufacturer = (item.manufacturer or "").strip()
        batch = (row.batch_no or "").strip()
        if not batch and rabies is not None:
            batch = (rabies.vaccine_batch_no or "").strip()
        vet = (row.vet_name or "").strip()
        if not vet and rabies is not None:
            vet = (rabies.staff_name or "").strip()
        cert_no = (rabies.cert_no or "").strip() if rabies is not None else ""
        next_due = (row.next_due_date or "").strip()
        built.append({
            "type_key": type_key,
            "next_due_date": next_due,
            "cert_no": cert_no,
            "cells": [
                {"text": _or_dash(row.vaccinated_date)},
                {"text": primary, "secondary": secondary},
                {"text": _or_dash(_dose_label(row.dose_number))},
                {"text": _or_dash(batch)},
                {"text": _or_dash(manufacturer)},
                {"text": _or_dash(vet)},
                {"text": _or_dash(next_due)},
            ],
        })
    return built


def _is_vaccine_row(row: Vaccination) -> bool:
    if (row.status or "").strip().lower() == "voided":
        return False
    return (row.vaccine_type or "").strip().lower() != "deworming"


def _deworming_rows(db: Session, pet_id: int) -> list[dict[str, Any]]:
    records = (
        db.query(DewormingRecord)
        .filter(
            DewormingRecord.pet_id == pet_id,
            or_(DewormingRecord.status.is_(None), DewormingRecord.status != "voided"),
        )
        .all()
    )
    kept = [row for row in records if (row.status or "").strip().lower() != "voided"]
    kept.sort(key=lambda row: ((row.deworm_date or "").strip(), row.id or 0))
    built: list[dict[str, Any]] = []
    for row in kept:
        type_key = (row.deworm_type or "").strip().lower()
        if type_key == "both":
            type_key = "combo"
        type_key = type_key or "unknown"
        built.append({
            "type_key": type_key,
            "next_due_date": (row.next_due_date or "").strip(),
            "cert_no": "",
            "cells": [
                {"text": _or_dash(row.deworm_date)},
                {"text": _DEWORM_TYPE_ZH.get(type_key, "—")},
                {"text": _or_dash(row.product_name)},
                {"text": _or_dash(row.dose)},
                {"text": _or_dash(split_deworm_batch(row.notes))},
                {"text": _or_dash(row.vet_name)},
                {"text": _or_dash(row.next_due_date)},
            ],
        })
    return built


def _reminders(rows: list[dict[str, Any]], order: list[str], label_of, today: date) -> list[dict[str, str]]:
    latest: dict[str, dict[str, Any]] = {}
    for row in rows:
        latest[str(row.get("type_key") or "")] = row
    ranked = sorted(latest.items(), key=lambda item: (_order_index(order, item[0]), item[0]))
    reminders: list[dict[str, str]] = []
    for key, row in ranked:
        raw = (row.get("next_due_date") or "").strip()
        parsed = _parse_date(raw)
        if not raw:
            text = "—"
        elif parsed is not None and parsed < today:
            text = f"{raw}（已到期）"
        else:
            text = raw
        reminders.append({"label": label_of(key), "text": text})
    return reminders


def _vaccine_reminder_label(key: str) -> str:
    return _VACCINE_TYPE_ZH.get(key, "其他疫苗")


def _deworm_reminder_label(key: str) -> str:
    return _DEWORM_REMINDER_ZH.get(key, "—")


def _order_index(order: list[str], key: str) -> int:
    try:
        return order.index(key)
    except ValueError:
        return len(order) + 1


def _dose_label(value: int | None) -> str:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return ""
    if number == 99:
        return "加强针"
    if number > 0:
        return f"第{number}针"
    return ""


def _species(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return "—"
    if raw in _SPECIES_ZH:
        return _SPECIES_ZH[raw]
    if raw.isascii():
        return "其他"
    return raw


def _gender(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return "—"
    return _GENDER_ZH.get(raw, "未知" if raw.isascii() else raw)


def _birthday_pair(raw: str | None, today: date) -> tuple[str, str]:
    text = (raw or "").strip()
    if not text:
        return "出生日期", "—"
    if _DATE_PREFIX.match(text):
        age = _age_text(text, today)
        if age:
            return "出生日期", f"{text.replace('/', '-')[:10]}（{age}）"
    return "年龄", text


def _age_text(birthday: str, today: date) -> str:
    try:
        parts = birthday.replace("/", "-").split("-")
        year, month = int(parts[0]), int(parts[1])
        day = int(parts[2]) if len(parts) > 2 and parts[2].strip() else 1
        total_months = (today.year - year) * 12 + (today.month - month) - (1 if today.day < day else 0)
        total_months = max(0, total_months)
        years, months = divmod(total_months, 12)
        if years >= 1:
            return f"{years} 岁 {months} 个月" if months else f"{years} 岁"
        if total_months >= 1:
            return f"{total_months} 个月"
        born = date(year, month, min(max(day, 1), 28))
        return f"{max(0, (today - born).days)} 天"
    except (TypeError, ValueError, IndexError):
        return ""


def _parse_date(value: str) -> date | None:
    text = (value or "").strip()[:10].replace("/", "-")
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _or_dash(value: Any) -> str:
    text = str(value or "").strip()
    return text if text else "—"


def _text(value: Any, fallback: str = "—") -> str:
    raw = str(value or "").strip()
    return escape(raw if raw else fallback)


def _info_table(pairs: list[tuple[str, str]]) -> str:
    html: list[str] = []
    index = 0
    while index < len(pairs):
        label, value = pairs[index]
        if index + 1 < len(pairs):
            right_label, right_value = pairs[index + 1]
            html.append(
                "<tr>"
                f'<td class="label">{_text(label, "")}</td><td>{_text(value)}</td>'
                f'<td class="label">{_text(right_label, "")}</td><td>{_text(right_value)}</td>'
                "</tr>"
            )
            index += 2
        else:
            html.append(
                "<tr>"
                f'<td class="label">{_text(label, "")}</td><td colspan="3">{_text(value)}</td>'
                "</tr>"
            )
            index += 1
    return "".join(html)


def _records_table(columns: list[str], widths: list[str], rows: list[dict[str, Any]]) -> str:
    colgroup = "".join(f'<col style="width:{escape(width, quote=True)}">' for width in widths)
    head = "".join(f"<th>{_text(name, '')}</th>" for name in columns)
    body: list[str] = []
    for index, row in enumerate(rows, start=1):
        cells = [f"<td>{index}</td>"]
        for cell in row.get("cells") or []:
            secondary = str(cell.get("secondary") or "").strip()
            extra = f'<div class="secondary">{_text(secondary, "")}</div>' if secondary else ""
            cells.append(f"<td>{_text(cell.get('text'))}{extra}</td>")
        body.append(f"<tr>{''.join(cells)}</tr>")
    return (
        '<table class="records">'
        f"<colgroup>{colgroup}</colgroup>"
        f"<thead><tr>{head}</tr></thead>"
        f"<tbody>{''.join(body)}</tbody>"
        "</table>"
    )


def _reminders_html(reminders: list[dict[str, str]]) -> str:
    if not reminders:
        return ""
    lines = []
    for item in reminders:
        lines.append(
            "<tr>"
            f'<td class="reminder-label">{_text(item.get("label"), "")}</td>'
            f'<td class="due">{_text(item.get("text"))}</td>'
            "</tr>"
        )
    return (
        '<div class="reminders" id="due-reminders">'
        '<div class="section-title">下次到期提醒</div>'
        f'<table class="reminder-table"><tbody>{"".join(lines)}</tbody></table>'
        "</div>"
    )


_CSS = """
@page { size: A4 portrait; margin: 16mm 14mm 18mm;
  @bottom-center { content: "__FOOTER__ · 第 " counter(page) " 页"; font-size: 8pt; color: #111;
    font-family: "WenQuanYi Micro Hei", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif; } }
* { box-sizing: border-box; }
body { margin: 0; color: #171717; font-family: "WenQuanYi Micro Hei", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif;
  font-style: normal; font-size: 10pt; line-height: 1.55; }
body.screen { background: #ece8e1; }
body.pdf { background: #fff; }
.toolbar { position: sticky; top: 0; z-index: 2; display: flex; gap: 12px; align-items: center;
  padding: 12px 20px; background: #1a1a1a; color: #fdfcf8; font-size: 13px; }
.toolbar strong { font-weight: 700; letter-spacing: 2px; }
.toolbar-pet { letter-spacing: 1px; }
.toolbar .spacer { flex: 1; }
.toolbar button, .toolbar a { appearance: none; background: transparent; color: #fdfcf8;
  border: 0.5px solid rgba(255,255,255,.6); border-radius: 0; padding: 6px 14px; font: inherit;
  letter-spacing: 1px; text-decoration: none; cursor: pointer; }
.toolbar button:hover, .toolbar a:hover { background: #fdfcf8; color: #1a1a1a; }
.stage { padding: 0; }
body.screen .sheet { width: 210mm; min-height: 297mm; margin: 24px auto 48px; background: #fff;
  padding: 16mm 14mm 18mm; border: 0.5px solid #d8d4cc; }
body.pdf .sheet { width: auto; margin: 0; padding: 0; border: 0; background: #fff; }
.header { border-top: 3px solid #171717; border-bottom: 1px solid #171717; padding: 14px 0 12px; text-align: center; }
.hospital { font-size: 10pt; letter-spacing: 6px; }
.store { margin-top: 4px; font-size: 10pt; letter-spacing: 1px; }
h1 { margin: 10px 0 0; font-size: 24pt; letter-spacing: 6px; font-weight: 700; }
.pet-name { margin-top: 6px; font-size: 16pt; letter-spacing: 4px; font-weight: 700; }
.meta { display: flex; justify-content: space-between; margin-top: 10px; font-size: 8.5pt; }
.section-title { margin: 18px 0 8px; padding-bottom: 5px; border-bottom: 1px solid #333;
  font-size: 12pt; font-weight: 700; letter-spacing: 3px; }
.info, .records, .reminder-table { width: 100%; border-collapse: collapse; }
.info td { border-bottom: 1px solid #ddd; padding: 7px 8px; vertical-align: top; }
.info .label { width: 14%; font-size: 8.5pt; }
.records { table-layout: fixed; font-size: 8.5pt; }
.records thead { display: table-header-group; }
.records tr, .records th, .records td { break-inside: avoid; page-break-inside: avoid; }
.records th { background: #f1f1ef; border-top: 1px solid #333; border-bottom: 1px solid #333;
  padding: 7px 4px; text-align: left; font-weight: 700; }
.records td { border-bottom: 1px solid #ddd; padding: 8px 4px; vertical-align: top; word-break: break-word; }
.records th:first-child, .records td:first-child { text-align: center; }
.secondary { font-size: 7.5pt; margin-top: 2px; }
.empty { margin-top: 4px; padding: 28px 12px; border-top: 1px solid #333; border-bottom: 1px solid #ddd;
  text-align: center; letter-spacing: 3px; font-size: 12pt; }
.reminder-table { table-layout: fixed; font-size: 10pt; }
.reminder-label { width: 28%; padding: 6px 8px; border-bottom: 1px solid #ddd; font-weight: 700; }
.due { padding: 6px 8px; border-bottom: 1px solid #ddd; }
.notice { margin-top: 16px; padding: 10px 12px; border-left: 3px solid #333; background: #faf7f1; font-size: 8.5pt; }
.sign { margin-top: 22px; display: flex; justify-content: space-between; font-size: 10pt; }
@media print {
  body { background: #fff !important; }
  .toolbar { display: none !important; }
  body.screen .sheet { width: auto; min-height: 0; margin: 0; padding: 0; border: 0; }
}
body, body * { color: #111 !important; text-shadow: none !important; }
.toolbar, .toolbar * { color: #fdfcf8 !important; }
.toolbar button:hover, .toolbar a:hover, .toolbar button:hover *, .toolbar a:hover * { color: #1a1a1a !important; }
"""
