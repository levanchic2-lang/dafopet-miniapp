"""对外价目表：增删改查、批量勾选、门店隔离、实时取价、异常过滤与 PDF/PNG 导出。

使用独立 sqlite，不读取生产库。
"""

import io
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-price-list-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["SESSION_SECRET"] = "price-list-test"
os.environ["SESSION_HTTPS_ONLY"] = "0"

from fastapi.testclient import TestClient
from passlib.hash import bcrypt
from sqlalchemy import inspect, text

from app.database import Base, SessionLocal, engine, init_db
from app.main import app
from app.models import AdminUser, BrandSettings, InventoryItem, PackageProduct, PriceList, PriceListEntry
from app.services.price_list import clean_unit


init_db()


def csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match, f"页面缺少 CSRF token: {html[:500]}"
    return match.group(1)


def login(username: str, password: str = "test123456") -> TestClient:
    client = TestClient(app, base_url="https://testserver", follow_redirects=False)
    client.__enter__()
    page = client.get("/admin/login")
    assert page.status_code == 200
    resp = client.post("/admin/login", data={
        "username": username,
        "password": password,
        "csrf_token": csrf(page.text),
    })
    assert resp.status_code == 303, resp.text[:300]
    return client


def pdf_text(data: bytes) -> str:
    import fitz
    with fitz.open(stream=data, filetype="pdf") as doc:
        return "\n".join(page.get_text() for page in doc)


def png_size(data: bytes) -> tuple[int, int]:
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    assert im.format == "PNG"
    return im.size


db = SessionLocal()
pwd = bcrypt.hash("test123456")
db.add_all([
    AdminUser(username="pl_super", password_hash=pwd, role="superadmin", store="东环店", is_active=True),
    AdminUser(username="pl_henggang", password_hash=pwd, role="staff", store="横岗店", is_active=True),
    AdminUser(username="pl_donghuan", password_hash=pwd, role="staff", store="东环店", is_active=True),
])
brand = db.get(BrandSettings, 1)
if not brand:
    brand = BrandSettings(id=1)
    db.add(brand)
brand.display_name = "大风动物医院"
brand.logo_url = "/static/logo.png"

SECRET_COST = 17.77
SECRET_STOCK = 4321
SECRET_SUPPLIER = "内部供应商甲乙丙"

hg_consult = InventoryItem(
    name="横岗普通门诊", category="reception", subcategory="consultation",
    is_service=True, unit="次", sell_price=30, cost_price=SECRET_COST,
    stock_qty=SECRET_STOCK, supplier=SECRET_SUPPLIER, store="横岗店",
    notes="内部备注不要外传",
)
hg_vax = InventoryItem(
    name="横岗狂犬疫苗", category="vaccine", subcategory="rabies",
    is_service=True, unit="针", sell_price=80, cost_price=22,
    stock_qty=12, supplier="疫苗供应商", store="横岗店",
)
hg_override = InventoryItem(
    name="横岗覆盖价项目", category="treatment", subcategory="routine",
    is_service=True, unit="次", sell_price=50, cost_price=9,
    stock_qty=3, supplier="覆盖供应商", store="",
    store_overrides='{"横岗店": {"sell": 66.5, "cost": 11}, "东环店": {"sell": 40, "cost": 8}}',
)
hg_junk_unit = InventoryItem(
    name="横岗乱码单位项目", category="product", subcategory="general",
    is_service=False, unit="2101816576", sell_price=25, cost_price=6,
    stock_qty=8, supplier="商品供应商", store="横岗店",
)
hg_consumable = InventoryItem(
    name="横岗注射器耗材", category="consumable", subcategory="general",
    is_service=False, unit="支", sell_price=2, cost_price=0.4,
    stock_qty=100, supplier="耗材供应商", store="横岗店",
)
hg_controlled = InventoryItem(
    name="横岗管控麻醉药", category="medication", subcategory="controlled",
    is_service=False, is_controlled=True, unit="支", sell_price=120, cost_price=70,
    stock_qty=5, supplier="管控供应商", store="横岗店", manufacturer="某药厂",
)
hg_zero = InventoryItem(
    name="横岗零元项目", category="nursing", subcategory="general",
    is_service=True, unit="次", sell_price=0, cost_price=1,
    stock_qty=0, supplier="零元供应商", store="横岗店",
)
hg_inactive = InventoryItem(
    name="横岗已下架项目", category="grooming", subcategory="washcare",
    is_service=True, unit="次", sell_price=90, cost_price=20,
    stock_qty=0, supplier="下架供应商", store="横岗店", is_active=False,
)
dh_only = InventoryItem(
    name="东环独有项目", category="reception", subcategory="registration",
    is_service=True, unit="次", sell_price=15, cost_price=3,
    stock_qty=1, supplier="东环供应商", store="东环店",
)
pkg = PackageProduct(
    name="横岗洗浴十次卡", category="bath", total_uses=10, sell_price=680,
    validity_days=365, is_active=True, store="横岗店",
)
pkg_zero = PackageProduct(
    name="横岗零元套餐", category="other", total_uses=3, sell_price=0,
    validity_days=30, is_active=True, store="横岗店",
)
db.add_all([
    hg_consult, hg_vax, hg_override, hg_junk_unit, hg_consumable, hg_controlled,
    hg_zero, hg_inactive, dh_only, pkg, pkg_zero,
])
db.commit()
ids = {
    "consult": hg_consult.id,
    "vax": hg_vax.id,
    "override": hg_override.id,
    "junk": hg_junk_unit.id,
    "consumable": hg_consumable.id,
    "controlled": hg_controlled.id,
    "zero": hg_zero.id,
    "inactive": hg_inactive.id,
    "donghuan": dh_only.id,
    "pkg": pkg.id,
    "pkg_zero": pkg_zero.id,
}
db.close()

insp = inspect(engine)
item_cols = {c["name"] for c in insp.get_columns("inventory_items")}
pkg_cols = {c["name"] for c in insp.get_columns("package_products")}
assert "cost_price" in item_cols and "stock_qty" in item_cols and "supplier" in item_cols
assert "sell_price" in pkg_cols
assert "price_lists" in insp.get_table_names()
assert "price_list_entries" in insp.get_table_names()

assert clean_unit("2101816576") == ""
assert clean_unit("次") == "次"
assert clean_unit("ml") == "ml"

super_client = login("pl_super")
hg_client = login("pl_henggang")
dh_client = login("pl_donghuan")

inv = hg_client.get("/admin/inventory")
assert inv.status_code == 200, inv.text[:300]
assert "价目表" in inv.text
assert "/admin/price-lists" in inv.text

# 员工锁本店：横岗员工即使带东环店参数，也只能进横岗店。
page = hg_client.get("/admin/price-lists?store=东环店")
assert page.status_code == 200
assert "横岗店" in page.text
assert "东环店" not in page.text or "门店：" in page.text

# 超管可切店。
page = super_client.get("/admin/price-lists?store=横岗店")
assert page.status_code == 200
assert "横岗店" in page.text

token = csrf(page.text)
created = super_client.post("/admin/price-lists/create", data={
    "csrf_token": token,
    "store": "横岗店",
    "name": "门店公示总价目表",
    "title": "横岗店服务价目表",
})
assert created.status_code == 303, created.text[:300]
list_id = int(created.headers["location"].split("/admin/price-lists/")[1].split("?")[0])

detail = super_client.get(f"/admin/price-lists/{list_id}")
assert detail.status_code == 200
assert "门店公示总价目表" in detail.text
assert "挑选品目" in detail.text

# 重命名与落款。
meta = super_client.post(f"/admin/price-lists/{list_id}/meta", data={
    "csrf_token": csrf(detail.text),
    "name": "常用手术与体检价目表",
    "title": "横岗店公示价目表",
    "subtitle": "明码标价",
    "footer_note": "价格如有变动以院内实际公示为准",
})
assert meta.status_code == 303
detail = super_client.get(f"/admin/price-lists/{list_id}")
assert "常用手术与体检价目表" in detail.text
assert "横岗店公示价目表" in detail.text

# 默认挑选视图排除下架、零元、耗材、管控，也不出现东环独有项目。
pick = super_client.get(f"/admin/price-lists/{list_id}/pick")
assert pick.status_code == 200, pick.text[:400]
assert "横岗普通门诊" in pick.text
assert "横岗狂犬疫苗" in pick.text
assert "横岗覆盖价项目" in pick.text
assert "横岗乱码单位项目" in pick.text
assert "横岗洗浴十次卡" in pick.text
assert "横岗注射器耗材" not in pick.text
assert "横岗管控麻醉药" not in pick.text
assert "横岗零元项目" not in pick.text
assert "横岗已下架项目" not in pick.text
assert "东环独有项目" not in pick.text
assert "2101816576" not in pick.text

# 开关展开后可见默认排除项。
pick_all = super_client.get(f"/admin/price-lists/{list_id}/pick?show_all=1")
assert "横岗注射器耗材" in pick_all.text
assert "横岗管控麻醉药" in pick_all.text
assert "横岗零元项目" in pick_all.text
assert "横岗已下架项目" in pick_all.text

# 关键词与大类筛选。
pick_q = super_client.get(f"/admin/price-lists/{list_id}/pick?q=狂犬")
assert "横岗狂犬疫苗" in pick_q.text
assert "横岗普通门诊" not in pick_q.text
pick_cat = super_client.get(f"/admin/price-lists/{list_id}/pick?category=vaccine")
assert "横岗狂犬疫苗" in pick_cat.text
assert "横岗普通门诊" not in pick_cat.text

# 按大类批量勾选疫苗。
bulk = super_client.post(f"/admin/price-lists/{list_id}/bulk", data={
    "csrf_token": csrf(pick_cat.text),
    "action": "add",
    "bulk_category": "vaccine",
})
assert bulk.status_code == 303

# 当前筛选结果批量勾选接待类。
pick_rec = super_client.get(f"/admin/price-lists/{list_id}/pick?category=reception")
bulk2 = super_client.post(f"/admin/price-lists/{list_id}/bulk", data={
    "csrf_token": csrf(pick_rec.text),
    "action": "add",
    "scope": "items",
    "category": "reception",
})
assert bulk2.status_code == 303

# 本页勾选覆盖价、乱码单位，以及套餐。
pick = super_client.get(f"/admin/price-lists/{list_id}/pick")
save_pick = super_client.post(f"/admin/price-lists/{list_id}/pick", data={
    "csrf_token": csrf(pick.text),
    "visible_item_id": [str(ids["override"]), str(ids["junk"]), str(ids["consult"]), str(ids["vax"])],
    "item_id": [str(ids["override"]), str(ids["junk"]), str(ids["consult"]), str(ids["vax"])],
    "visible_package_id": [str(ids["pkg"]), str(ids["pkg_zero"])],
    "package_id": [str(ids["pkg"])],
})
assert save_pick.status_code == 303, save_pick.text[:300]

session = SessionLocal()
entries = session.query(PriceListEntry).filter(PriceListEntry.price_list_id == list_id).all()
kinds = {(e.source_kind, e.source_id) for e in entries}
assert ("item", ids["vax"]) in kinds
assert ("item", ids["consult"]) in kinds
assert ("item", ids["override"]) in kinds
assert ("item", ids["junk"]) in kinds
assert ("package", ids["pkg"]) in kinds
assert ("item", ids["consumable"]) not in kinds
assert ("item", ids["donghuan"]) not in kinds
session.close()

# 自定义对外名称、分组、排序。
detail = super_client.get(f"/admin/price-lists/{list_id}")
session = SessionLocal()
rows = session.query(PriceListEntry).filter(PriceListEntry.price_list_id == list_id).order_by(PriceListEntry.id).all()
form = {
    "csrf_token": csrf(detail.text),
    "entry_id": [str(e.id) for e in rows],
    "display_name": [],
    "group_name": [],
    "sort_order": [],
    "note": [],
    "group_names": ["疫苗", "接待", "处置", "商品", "套餐"],
    "group_orders": ["1", "2", "3", "4", "5"],
}
for e in rows:
    if e.source_id == ids["consult"] and e.source_kind == "item":
        form["display_name"].append("门诊诊查")
        form["group_name"].append("接待")
        form["sort_order"].append("10")
        form["note"].append("含基础问诊")
    elif e.source_kind == "package":
        form["display_name"].append("")
        form["group_name"].append("套餐")
        form["sort_order"].append("10")
        form["note"].append("")
    else:
        form["display_name"].append("")
        form["group_name"].append(e.group_name)
        form["sort_order"].append(str(e.sort_order or 10))
        form["note"].append("")
session.close()
saved = super_client.post(f"/admin/price-lists/{list_id}/entries/save", data=form)
assert saved.status_code == 303
detail = super_client.get(f"/admin/price-lists/{list_id}")
assert "门诊诊查" in detail.text

# 预览页与页图。
preview = super_client.get(f"/admin/price-lists/{list_id}/preview")
assert preview.status_code == 200, preview.text[:500]
assert "下载打印版" in preview.text
assert "下载高清图片" in preview.text
assert "/page/1.png" in preview.text
page_png = super_client.get(f"/admin/price-lists/{list_id}/page/1.png")
assert page_png.status_code == 200
assert page_png.headers["content-type"].startswith("image/png")
w, h = png_size(page_png.content)
assert w >= 1000 and h >= 1400

pdf = super_client.get(f"/admin/price-lists/{list_id}/export.pdf")
assert pdf.status_code == 200
assert pdf.content[:4] == b"%PDF"
text_out = pdf_text(pdf.content)
assert "横岗店公示价目表" in text_out
assert "门诊诊查" in text_out
assert "横岗狂犬疫苗" in text_out
assert "横岗洗浴十次卡" in text_out
assert "66.5" in text_out or "66.50" in text_out
assert "价格如有变动以院内实际公示为准" in text_out
assert "大风动物医院" in text_out
assert "2101816576" not in text_out
assert SECRET_SUPPLIER not in text_out
assert "内部备注不要外传" not in text_out
assert str(SECRET_STOCK) not in text_out
assert "17.77" not in text_out
assert "成本" not in text_out
assert "进价" not in text_out
assert "库存" not in text_out
assert "供应商" not in text_out

png = super_client.get(f"/admin/price-lists/{list_id}/export.png")
assert png.status_code == 200
assert png.headers["content-type"].startswith("image/png")
png_size(png.content)

# 超管会话门店是东环店，价目表属横岗店，必须取横岗覆盖价 66.5，不能取东环 40 或默认 50。
override_chunk = text_out.split("横岗覆盖价项目", 1)[1][:80]
assert "66.5" in override_chunk or "66.50" in override_chunk
assert "40" not in override_chunk

# 改价后预览/导出立即生效。
session = SessionLocal()
item = session.get(InventoryItem, ids["vax"])
item.sell_price = 96
session.commit()
session.close()
pdf2 = super_client.get(f"/admin/price-lists/{list_id}/export.pdf")
text2 = pdf_text(pdf2.content)
assert "96" in text2
vax_chunk = text2.split("横岗狂犬疫苗", 1)[1][:40]
assert "96" in vax_chunk
assert "80" not in vax_chunk

# 下架与零元：配置页标黄，对外跳过。
pick_all = super_client.get(f"/admin/price-lists/{list_id}/pick?show_all=1")
super_client.post(f"/admin/price-lists/{list_id}/pick", data={
    "csrf_token": csrf(pick_all.text),
    "visible_item_id": [str(ids["zero"]), str(ids["inactive"])],
    "item_id": [str(ids["zero"]), str(ids["inactive"])],
    "show_all": "1",
})
detail = super_client.get(f"/admin/price-lists/{list_id}")
assert "已下架" in detail.text
assert "售价为 0 或未填" in detail.text
assert "issue" in detail.text
preview = super_client.get(f"/admin/price-lists/{list_id}/preview")
assert "自动跳过" in preview.text
pdf3 = super_client.get(f"/admin/price-lists/{list_id}/export.pdf")
text3 = pdf_text(pdf3.content)
assert "横岗零元项目" not in text3
assert "横岗已下架项目" not in text3
assert "门诊诊查" in text3

# 员工不能看另一家店的价目表。
denied = dh_client.get(f"/admin/price-lists/{list_id}")
assert denied.status_code == 403
denied_preview = dh_client.get(f"/admin/price-lists/{list_id}/preview")
assert denied_preview.status_code == 403
denied_pdf = dh_client.get(f"/admin/price-lists/{list_id}/export.pdf")
assert denied_pdf.status_code == 403

# 横岗员工可以预览本店价目表。
ok = hg_client.get(f"/admin/price-lists/{list_id}/preview")
assert ok.status_code == 200

# 多页：再塞足够多的已选项，导出长图和分页压缩包。
session = SessionLocal()
extra_ids = []
for i in range(36):
    row = InventoryItem(
        name=f"横岗批量公示项目{i:02d}", category="treatment", subcategory="routine",
        is_service=True, unit="次", sell_price=10 + i, cost_price=1,
        stock_qty=1, supplier="批量供应商", store="横岗店",
    )
    session.add(row)
    session.flush()
    extra_ids.append(row.id)
session.commit()
session.close()
pick = super_client.get(f"/admin/price-lists/{list_id}/pick?category=treatment")
super_client.post(f"/admin/price-lists/{list_id}/bulk", data={
    "csrf_token": csrf(pick.text),
    "action": "add",
    "scope": "items",
    "category": "treatment",
})
preview = super_client.get(f"/admin/price-lists/{list_id}/preview")
assert preview.status_code == 200
assert "下载分页图片" in preview.text
zip_resp = super_client.get(f"/admin/price-lists/{list_id}/export.zip")
assert zip_resp.status_code == 200
with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
    names = zf.namelist()
    assert len(names) >= 2
    assert all(n.endswith(".png") for n in names)
long_png = super_client.get(f"/admin/price-lists/{list_id}/export.png")
assert long_png.status_code == 200
lw, lh = png_size(long_png.content)
assert lh > 1600
assert lw >= 900

# 删除价目表，不影响库存。
detail = super_client.get(f"/admin/price-lists/{list_id}")
deleted = super_client.post(f"/admin/price-lists/{list_id}/delete", data={
    "csrf_token": csrf(detail.text),
})
assert deleted.status_code == 303
gone = super_client.get(f"/admin/price-lists/{list_id}")
assert gone.status_code == 404
session = SessionLocal()
assert session.get(InventoryItem, ids["consult"]) is not None
assert session.get(PriceList, list_id) is None
session.close()

# 迁移语句可重复执行。
with engine.begin() as conn:
    conn.execute(text("SELECT COUNT(*) FROM price_lists"))
    conn.execute(text("SELECT COUNT(*) FROM price_list_entries"))

print("price list tests passed")
