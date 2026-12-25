"""对外公示价目表：取价、过滤、渲染 A4 PDF 与 PNG。

价目表只存勾选关系与展示配置。每次预览/导出都按价目表所属门店实时取有效售价，
不按登录会话门店取价。

对外输出只经过 public_groups() 生成的字典（名称 / 单位 / 价格 / 说明），
成本价、库存、供应商、品目备注不会进入 HTML，也就不会进入 PDF 和图片。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import threading
import zipfile
from collections import OrderedDict
from html import escape
from pathlib import Path

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models import InventoryItem, PackageProduct, PriceList, PriceListEntry
from app.services.pricing import effective_sell_price

ROOT = Path(__file__).resolve().parent.parent.parent

STORES = ("横岗店", "东环店")
STORE_FULL = {"东环店": "大风动物医院（东环店）", "横岗店": "大风动物医院（横岗店）"}

PACKAGE_GROUP = "套餐"
PACKAGE_CATEGORY_ZH = {"beauty": "美容", "bath": "洗浴", "medical": "医疗", "other": "其他"}

DEFAULT_FOOTER = "以上价格为本院对外明码标价，价格如有变动以院内实际公示为准。"

# 导入数据里常见的乱码单位：纯数字长串（如 2101816576）。
_JUNK_UNIT = re.compile(r"^\s*\d{5,}\s*$")

PNG_DPI = 150
LONG_IMAGE_MAX_HEIGHT = 16000
LONG_IMAGE_MIN_WIDTH = 900


def clean_unit(unit) -> str:
    text = str(unit or "").strip()
    if not text or _JUNK_UNIT.match(text):
        return ""
    return text


def format_price(value: float) -> str:
    value = round(float(value or 0), 2)
    if value == int(value):
        return f"{int(value):,}"
    return f"{value:,.2f}"


def group_order(pl: PriceList) -> list[str]:
    try:
        data = json.loads(pl.group_order_json or "[]")
    except (TypeError, ValueError):
        return []
    return [str(x) for x in data if str(x).strip()] if isinstance(data, list) else []


def item_issue(item: InventoryItem | None, store: str) -> str:
    """已选品目当前是否不能对外展示；空串 = 正常。"""
    if item is None:
        return "品目已删除"
    if (item.store or "") not in ("", store):
        return "不属于本店"
    if not item.is_active:
        return "已下架"
    if effective_sell_price(item, store) <= 0:
        return "售价为 0 或未填"
    return ""


def package_issue(pkg: PackageProduct | None, store: str) -> str:
    if pkg is None:
        return "套餐已删除"
    if (pkg.store or "") not in ("", store):
        return "不属于本店"
    if not pkg.is_active or pkg.archived_at is not None:
        return "已下架"
    if float(pkg.sell_price or 0) <= 0:
        return "售价为 0 或未填"
    return ""


def package_unit(pkg: PackageProduct) -> str:
    uses = int(pkg.total_uses or 0)
    return f"{uses} 次" if uses > 0 else "套"


def package_default_note(pkg: PackageProduct) -> str:
    days = int(pkg.validity_days or 0)
    return f"有效期 {days} 天" if days > 0 else "长期有效"


def default_group_for_item(item: InventoryItem, category_labels: dict[str, str]) -> str:
    return category_labels.get(item.category or "", "") or "其他"


def store_items_query(db: Session, store: str):
    return db.query(InventoryItem).filter(or_(InventoryItem.store == store, InventoryItem.store == ""))


def store_packages(db: Session, store: str) -> list[PackageProduct]:
    return (
        db.query(PackageProduct)
        .filter(
            PackageProduct.is_active.is_(True),
            PackageProduct.archived_at.is_(None),
            or_(PackageProduct.store == store, PackageProduct.store == ""),
        )
        .order_by(PackageProduct.category, PackageProduct.id)
        .all()
    )


def selectable_filter(query, *, show_all: bool):
    """默认挑选视图：排除下架、0 元、耗材、管控药品。show_all 时全部列出。"""
    if show_all:
        return query
    return query.filter(
        InventoryItem.is_active.is_(True),
        InventoryItem.category != "consumable",
        or_(InventoryItem.is_controlled.is_(False), InventoryItem.is_controlled.is_(None)),
    )


def selectable_price_ok(item: InventoryItem, store: str, show_all: bool) -> bool:
    return show_all or effective_sell_price(item, store) > 0


def next_sort_order(pl: PriceList) -> int:
    return max([e.sort_order or 0 for e in pl.entries] or [0]) + 10


def add_entry(db: Session, pl: PriceList, kind: str, source, category_labels: dict[str, str]) -> bool:
    """把品目/套餐加入价目表；已在表里返回 False。"""
    for e in pl.entries:
        if e.source_kind == kind and e.source_id == source.id:
            return False
    group = PACKAGE_GROUP if kind == "package" else default_group_for_item(source, category_labels)
    entry = PriceListEntry(
        source_kind=kind,
        source_id=source.id,
        group_name=group,
        sort_order=next_sort_order(pl),
    )
    pl.entries.append(entry)
    order = group_order(pl)
    if group not in order:
        order.append(group)
        pl.group_order_json = json.dumps(order, ensure_ascii=False)
    db.flush()
    return True


def remove_entry(pl: PriceList, kind: str, source_id: int) -> bool:
    for e in list(pl.entries):
        if e.source_kind == kind and e.source_id == source_id:
            pl.entries.remove(e)
            return True
    return False


def build_rows(db: Session, pl: PriceList, category_labels: dict[str, str]) -> list[dict]:
    """配置页用的完整行（含异常提示）。只含对外字段 + 异常原因，不含成本/库存/供应商。"""
    store = pl.store
    item_ids = [e.source_id for e in pl.entries if e.source_kind == "item"]
    pkg_ids = [e.source_id for e in pl.entries if e.source_kind == "package"]
    items = {i.id: i for i in db.query(InventoryItem).filter(InventoryItem.id.in_(item_ids)).all()} if item_ids else {}
    pkgs = {p.id: p for p in db.query(PackageProduct).filter(PackageProduct.id.in_(pkg_ids)).all()} if pkg_ids else {}
    rows = []
    for e in pl.entries:
        if e.source_kind == "package":
            src = pkgs.get(e.source_id)
            issue = package_issue(src, store)
            source_name = src.name if src else ""
            unit = package_unit(src) if src else ""
            price = float(src.sell_price or 0) if src else 0.0
            default_note = package_default_note(src) if src else ""
            kind_label = "套餐" + (f" · {PACKAGE_CATEGORY_ZH.get(src.category, '其他')}" if src else "")
        else:
            src = items.get(e.source_id)
            issue = item_issue(src, store)
            source_name = src.name if src else ""
            unit = clean_unit(src.unit) if src else ""
            price = effective_sell_price(src, store) if src else 0.0
            default_note = ""
            kind_label = category_labels.get(src.category, "") if src else ""
        rows.append({
            "entry": e,
            "kind": e.source_kind,
            "kind_label": kind_label,
            "source_name": source_name,
            "name": (e.display_name or "").strip() or source_name or "（已删除）",
            "group": (e.group_name or "").strip() or (PACKAGE_GROUP if e.source_kind == "package" else "其他"),
            "unit": unit,
            "price": price,
            "price_text": format_price(price),
            "note": (e.note or "").strip() or default_note,
            "issue": issue,
        })
    return rows


def ordered_group_names(pl: PriceList, rows: list[dict]) -> list[str]:
    order = group_order(pl)
    present = []
    for r in rows:
        if r["group"] not in present:
            present.append(r["group"])
    ranked = [g for g in order if g in present]
    return ranked + [g for g in present if g not in ranked]


def public_groups(pl: PriceList, rows: list[dict]) -> list[dict]:
    """对外分组：跳过异常项，只保留名称/单位/价格/说明四个字段。"""
    ok_rows = [r for r in rows if not r["issue"]]
    groups = []
    for name in ordered_group_names(pl, ok_rows):
        members = sorted(
            (r for r in ok_rows if r["group"] == name),
            key=lambda r: (r["entry"].sort_order or 0, r["entry"].id or 0),
        )
        groups.append({
            "name": name,
            "rows": [
                {"name": r["name"], "unit": r["unit"], "price": r["price_text"], "note": r["note"]}
                for r in members
            ],
        })
    return groups


def store_contact(store: str, brand) -> dict:
    from app.public_info import STORES as PUBLIC_STORES
    full = STORE_FULL.get(store, store)
    address = ""
    phones = []
    for s in PUBLIC_STORES:
        if s["name"] == full:
            address = s.get("address", "")
            phones = [p for p in (s.get("landline", ""), s.get("mobile", "")) if p]
    if not address:
        address = getattr(brand, "address", "") or ""
    if not phones and getattr(brand, "phone", ""):
        phones = [brand.phone]
    return {"store_full": full, "address": address, "phone": " / ".join(phones)}


def _logo_data_uri(logo_url: str) -> str:
    url = (logo_url or "").strip()
    if not url.startswith("/static/"):
        return ""
    path = (ROOT / url.lstrip("/")).resolve()
    static_root = (ROOT / "static").resolve()
    if static_root not in path.parents or not path.is_file():
        return ""
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".svg": "image/svg+xml", ".webp": "image/webp"}.get(path.suffix.lower())
    if not mime:
        return ""
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


_CSS = """
@page {
  size: A4; margin: 16mm 15mm 18mm 15mm;
  @bottom-center {
    content: "第 " counter(page) " 页 / 共 " counter(pages) " 页";
    font-family: "Noto Serif CJK SC", "Noto Sans CJK SC", "Source Han Serif SC", "WenQuanYi Micro Hei", "WenQuanYi Zen Hei", "Droid Sans Fallback", serif;
    font-size: 8pt; color: #8a8a8a;
  }
}
* { box-sizing: border-box; }
body {
  font-family: "Noto Serif CJK SC", "Noto Sans CJK SC", "Source Han Serif SC", "WenQuanYi Micro Hei", "WenQuanYi Zen Hei", "Droid Sans Fallback", serif;
  color: #1a1a1a; font-size: 10.5pt; line-height: 1.55; margin: 0;
}
.head { display: table; width: 100%; padding-bottom: 8pt; }
.head .logo { display: table-cell; width: 54pt; vertical-align: middle; }
.head .logo img { width: 46pt; height: 46pt; object-fit: contain; }
.head .brand { display: table-cell; vertical-align: middle; }
.head .brand .hn { font-size: 17pt; font-weight: 700; letter-spacing: 3pt; }
.head .brand .sn { font-size: 9.5pt; color: #4a4a4a; letter-spacing: 1.5pt; }
.head .date { display: table-cell; vertical-align: bottom; text-align: right; font-size: 8.5pt; color: #4a4a4a; white-space: nowrap; }
.rule { border-top: 0.8pt solid #1a1a1a; border-bottom: 0.8pt solid #1a1a1a; height: 3pt; margin: 2pt 0 14pt; }
h1 { text-align: center; font-size: 20pt; letter-spacing: 6pt; margin: 4pt 0 4pt; font-weight: 700; }
.subtitle { text-align: center; font-size: 10pt; color: #4a4a4a; letter-spacing: 1.5pt; margin-bottom: 4pt; }
.contact { text-align: center; font-size: 8.5pt; color: #4a4a4a; margin-bottom: 14pt; }
h2 {
  font-size: 12pt; letter-spacing: 3pt; margin: 14pt 0 4pt; padding-bottom: 3pt;
  border-bottom: 0.8pt solid #1a1a1a; break-after: avoid; page-break-after: avoid;
}
.grp { break-before: auto; }
table { width: 100%; border-collapse: collapse; }
thead { display: table-header-group; }
thead th {
  font-size: 8.5pt; font-weight: 400; color: #4a4a4a; letter-spacing: 1.5pt;
  text-align: left; padding: 4pt 6pt; border-bottom: 0.5pt solid #8a8a8a;
}
tbody tr { break-inside: avoid; page-break-inside: avoid; }
tbody td { padding: 5pt 6pt; border-bottom: 0.4pt solid #d8d4cc; vertical-align: top; }
td.name { font-size: 10.5pt; }
td.unit { width: 16%; color: #4a4a4a; font-size: 9.5pt; }
td.price, th.price { width: 18%; text-align: right; font-variant-numeric: tabular-nums lining-nums; }
td.price { font-weight: 700; font-size: 11pt; }
td.note { width: 26%; color: #4a4a4a; font-size: 8.5pt; }
.footer { margin-top: 18pt; padding-top: 6pt; border-top: 0.5pt solid #8a8a8a; font-size: 8.5pt; color: #4a4a4a; line-height: 1.7; white-space: pre-wrap; }
.empty { text-align: center; color: #8a8a8a; padding: 40pt 0; font-size: 11pt; }
"""


def build_html(pl: PriceList, groups: list[dict], brand, today_text: str) -> str:
    contact = store_contact(pl.store, brand)
    hospital = (getattr(brand, "display_name", "") or "大风动物医院").strip()
    logo = _logo_data_uri(getattr(brand, "logo_url", "") or "")
    title = (pl.title or "").strip() or pl.name or "价目表"
    has_note = any(r["note"] for g in groups for r in g["rows"])
    parts = [
        "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>",
        f"<title>{escape(title)}</title><style>{_CSS}</style></head><body>",
        "<div class='head'>",
        f"<div class='logo'><img src='{logo}' alt=''></div>" if logo else "",
        f"<div class='brand'><div class='hn'>{escape(hospital)}</div>"
        f"<div class='sn'>{escape(contact['store_full'])}</div></div>",
        f"<div class='date'>更新日期 {escape(today_text)}</div>",
        "</div><div class='rule'></div>",
        f"<h1>{escape(title)}</h1>",
    ]
    if (pl.subtitle or "").strip():
        parts.append(f"<div class='subtitle'>{escape(pl.subtitle.strip())}</div>")
    contact_bits = []
    if contact["address"]:
        contact_bits.append("地址：" + escape(contact["address"]))
    if contact["phone"]:
        contact_bits.append("电话：" + escape(contact["phone"]))
    if contact_bits:
        parts.append("<div class='contact'>" + "　　".join(contact_bits) + "</div>")
    if not groups:
        parts.append("<div class='empty'>暂无可公示的项目</div>")
    for g in groups:
        parts.append(f"<div class='grp'><h2>{escape(g['name'])}</h2><table><thead><tr>")
        parts.append("<th>项目名称</th><th>单位</th><th class='price'>价格（元）</th>")
        if has_note:
            parts.append("<th>说明</th>")
        parts.append("</tr></thead><tbody>")
        for r in g["rows"]:
            parts.append(
                f"<tr><td class='name'>{escape(r['name'])}</td>"
                f"<td class='unit'>{escape(r['unit'])}</td>"
                f"<td class='price'>{escape(r['price'])}</td>"
            )
            if has_note:
                parts.append(f"<td class='note'>{escape(r['note'])}</td>")
            parts.append("</tr>")
        parts.append("</tbody></table></div>")
    footer = (pl.footer_note or "").strip() or DEFAULT_FOOTER
    parts.append(f"<div class='footer'>{escape(footer)}</div>")
    parts.append("</body></html>")
    return "".join(parts)


def html_to_pdf(html: str) -> bytes:
    from weasyprint import HTML
    return HTML(string=html, base_url=str(ROOT)).write_pdf()


def pdf_to_pngs(pdf_bytes: bytes, dpi: int = PNG_DPI) -> list[bytes]:
    import fitz  # PyMuPDF
    out = []
    zoom = dpi / 72.0
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        for page in doc:
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            out.append(pix.tobytes("png"))
    return out


def _last_content_row(im, *, ignore_bottom: int) -> int:
    gray = im.convert("L")
    width, height = gray.size
    pixels = gray.load()
    last = 0
    limit = max(0, height - ignore_bottom)
    for y in range(limit):
        ink = 0
        for x in range(0, width, 2):
            if pixels[x, y] < 250:
                ink += 1
                if ink > 8:
                    last = y
                    break
    return last


def _trim_page_bottom(im, *, keep_footer: bool):
    """裁掉页底空白。非末页去掉页脚，末页保留页脚。"""
    width, height = im.size
    footer_zone = 90
    content_bottom = _last_content_row(im, ignore_bottom=footer_zone)
    if keep_footer:
        cut = height
    else:
        cut = min(height, content_bottom + 36)
    if cut >= height - 2 or cut < int(height * 0.3):
        return im
    return im.crop((0, 0, width, cut))


def stitch_long_image(pngs: list[bytes]) -> bytes:
    """多页竖向拼接成一张长图。过高时整体等比缩小，但宽度不低于 900px，避免微信压糊。"""
    from PIL import Image
    raw = [Image.open(io.BytesIO(b)).convert("RGB") for b in pngs]
    images = [
        _trim_page_bottom(im, keep_footer=(i == len(raw) - 1))
        for i, im in enumerate(raw)
    ]
    width = max(im.width for im in images)
    height = sum(im.height for im in images)
    canvas = Image.new("RGB", (width, height), "white")
    y = 0
    for im in images:
        canvas.paste(im, (0, y))
        y += im.height
    if height > LONG_IMAGE_MAX_HEIGHT:
        scale = max(LONG_IMAGE_MAX_HEIGHT / height, LONG_IMAGE_MIN_WIDTH / width)
        if scale < 1:
            canvas = canvas.resize((int(width * scale), int(height * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    canvas.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def zip_pngs(pngs: list[bytes], stem: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for i, data in enumerate(pngs, 1):
            zf.writestr(f"{stem}_第{i}页.png", data)
    return buf.getvalue()


_CACHE: "OrderedDict[str, dict]" = OrderedDict()
_CACHE_LOCK = threading.Lock()
_CACHE_SIZE = 8


def render_bundle(html: str) -> dict:
    """同一份 HTML 只渲染一次 PDF/PNG（预览页同时加载多张页图时复用）。"""
    key = hashlib.sha256(html.encode("utf-8")).hexdigest()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit:
            _CACHE.move_to_end(key)
            return hit
    pdf = html_to_pdf(html)
    bundle = {"key": key[:16], "pdf": pdf, "pngs": pdf_to_pngs(pdf)}
    with _CACHE_LOCK:
        _CACHE[key] = bundle
        while len(_CACHE) > _CACHE_SIZE:
            _CACHE.popitem(last=False)
    return bundle


def file_stem(pl: PriceList, today_text: str) -> str:
    base = (pl.title or pl.name or "价目表").strip()
    base = re.sub(r'[\\/:*?"<>|\s]+', "_", base)[:60] or "价目表"
    return f"{pl.store}_{base}_{today_text}"
