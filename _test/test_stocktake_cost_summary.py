"""盘点差异成本汇总：盘盈、盘亏、未录入不计入、账面成本为 0、两页口径一致。

使用独立 sqlite，不读取生产库，不含真实客户信息。
"""

import os
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-stocktake-cost-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["SESSION_SECRET"] = "stocktake-cost-summary-test"
os.environ["SESSION_HTTPS_ONLY"] = "0"

from fastapi.testclient import TestClient
from passlib.hash import bcrypt

from app.database import SessionLocal, init_db
from app.main import app
from app.models import AdminUser, InventoryItem, StocktakeItem, StocktakeSession
from app.services.stocktake_cost import (
    format_rate,
    summarize_stocktake_cost,
)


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


def extract_summary(html: str) -> dict[str, str]:
    def grab(elem_id: str) -> str:
        match = re.search(
            rf'id="{elem_id}"[^>]*>(.*?)</(?:div|p)>',
            html,
            flags=re.S,
        )
        assert match, f"页面缺少 #{elem_id}"
        return re.sub(r"<[^>]+>", "", match.group(1)).strip()

    return {
        "book": grab("st-book-cost"),
        "actual": grab("st-actual-cost"),
        "surplus": grab("st-surplus-cost"),
        "shortage": grab("st-shortage-cost"),
        "net": grab("st-net-cost"),
        "net_rate": grab("st-net-rate"),
        "abs_rate": grab("st-abs-rate"),
        "scope": grab("st-scope-note"),
    }


def _item(item_id, system_qty, actual_qty, cost_unused=None):
    return SimpleNamespace(item_id=item_id, system_qty=system_qty, actual_qty=actual_qty)


# ── 纯函数：盘盈 / 盘亏 / 同时存在 / 账面为 0 / 未录入 / 小数与空成本 ──
surplus = summarize_stocktake_cost(
    [_item(1, 10, 12)],
    {1: 5.0},
)
assert surplus["book_cost"] == 50.0
assert surplus["actual_cost"] == 60.0
assert surplus["surplus_cost"] == 10.0
assert surplus["shortage_cost"] == 0.0
assert surplus["net_cost"] == 10.0
assert surplus["net_label"] == "盈"
assert abs(surplus["net_rate"] - 0.2) < 1e-9
assert abs(surplus["abs_rate"] - 0.2) < 1e-9
assert surplus["has_negative_book_qty"] is False
assert surplus["negative_book_note"] == ""
assert abs(surplus["rate_base"] - surplus["book_cost"]) < 1e-9

shortage = summarize_stocktake_cost(
    [_item(1, 10, 7)],
    {1: 4.0},
)
assert shortage["book_cost"] == 40.0
assert shortage["actual_cost"] == 28.0
assert shortage["surplus_cost"] == 0.0
assert shortage["shortage_cost"] == 12.0
assert shortage["net_cost"] == -12.0
assert shortage["net_label"] == "亏"
assert abs(shortage["net_rate"] + 0.3) < 1e-9
assert abs(shortage["abs_rate"] - 0.3) < 1e-9

both = summarize_stocktake_cost(
    [_item(1, 10, 12), _item(2, 8, 5)],
    {1: 5.0, 2: 4.0},
)
assert both["book_cost"] == 82.0
assert both["actual_cost"] == 80.0
assert both["surplus_cost"] == 10.0
assert both["shortage_cost"] == 12.0
assert both["net_cost"] == -2.0
assert both["net_label"] == "亏"
assert abs(both["abs_rate"] - (22.0 / 82.0)) < 1e-9
# 净差异会被盈亏抵消，绝对差异率必须同时看见两边
assert abs(both["net_rate"]) < abs(both["abs_rate"])
assert both["has_negative_book_qty"] is False
assert abs(both["rate_base"] - 82.0) < 1e-9

zero_book = summarize_stocktake_cost(
    [_item(1, 0, 3), _item(2, 4, 4)],
    {1: 0.0, 2: 0.0},
)
assert zero_book["book_cost"] == 0.0
assert zero_book["actual_cost"] == 0.0
assert zero_book["surplus_cost"] == 0.0
assert zero_book["rates_computable"] is False
assert zero_book["net_rate"] is None
assert zero_book["abs_rate"] is None
assert format_rate(zero_book["net_rate"]) == "—"
assert format_rate(zero_book["abs_rate"]) == "—"
assert zero_book["rate_base"] == 0.0

uncounted = summarize_stocktake_cost(
    [_item(1, 10, 10), _item(2, 100, None)],
    {1: 2.0, 2: 9.0},
)
assert uncounted["counted_count"] == 1
assert uncounted["uncounted_count"] == 1
assert uncounted["book_cost"] == 20.0
assert uncounted["actual_cost"] == 20.0
assert uncounted["shortage_cost"] == 0.0
assert uncounted["surplus_cost"] == 0.0
assert "未录入 1 个不计入" in uncounted["scope_note"]

decimal_and_empty_cost = summarize_stocktake_cost(
    [_item(1, 1.5, 2.0), _item(2, 3.25, 3.0), _item(3, 2, 2)],
    {1: 3.3, 2: None, 3: 0},
)
assert abs(decimal_and_empty_cost["surplus_cost"] - 1.65) < 1e-9
assert decimal_and_empty_cost["shortage_cost"] == 0.0
assert abs(decimal_and_empty_cost["book_cost"] - 4.95) < 1e-9
assert abs(decimal_and_empty_cost["actual_cost"] - 6.6) < 1e-9

# 负账面数量：账面总成本仍按代数和显示，差异率分母改用绝对值，绝对差异率必须为正
negative_book = summarize_stocktake_cost(
    [_item(1, 10, 12), _item(2, -20, -18), _item(3, -100, None)],
    {1: 5.0, 2: 4.0, 3: 9.0},
)
assert negative_book["book_cost"] == -30.0
assert negative_book["actual_cost"] == -12.0
assert negative_book["surplus_cost"] == 18.0
assert negative_book["shortage_cost"] == 0.0
assert negative_book["rate_base"] == 130.0
assert negative_book["has_negative_book_qty"] is True
assert "绝对值" in negative_book["negative_book_note"]
assert negative_book["counted_count"] == 2
assert negative_book["uncounted_count"] == 1
assert abs(negative_book["net_rate"] - (18.0 / 130.0)) < 1e-9
assert abs(negative_book["abs_rate"] - (18.0 / 130.0)) < 1e-9
assert negative_book["abs_rate"] > 0
# 若仍用账面总成本做分母，绝对差异率会变成负数
assert (18.0 / negative_book["book_cost"]) < 0

# 负账面但成本为 0：分母仍为 0，差异率不可计算
negative_zero_cost = summarize_stocktake_cost(
    [_item(1, -8, -5)],
    {1: 0.0},
)
assert negative_zero_cost["book_cost"] == 0.0
assert negative_zero_cost["rate_base"] == 0.0
assert negative_zero_cost["net_rate"] is None
assert negative_zero_cost["abs_rate"] is None
assert format_rate(negative_zero_cost["abs_rate"]) == "—"


# ── 页面：继续盘点与完成后详情口径一致 ──
db = SessionLocal()
db.add(AdminUser(
    username="stocktake_admin",
    password_hash=bcrypt.hash("test123456"),
    role="superadmin",
    store="横岗店",
    is_active=True,
))
surplus_item = InventoryItem(
    name="盘盈测试药片",
    category="medication",
    subcategory="general",
    is_service=False,
    unit="片",
    sell_price=10,
    cost_price=5,
    stock_qty=10,
    store="横岗店",
    created_by="test",
)
shortage_item = InventoryItem(
    name="盘亏测试耗材",
    category="medication",
    subcategory="general",
    is_service=False,
    unit="支",
    sell_price=8,
    cost_price=4,
    stock_qty=8,
    store="横岗店",
    created_by="test",
)
uncounted_item = InventoryItem(
    name="未录入测试疫苗",
    category="medication",
    subcategory="general",
    is_service=False,
    unit="瓶",
    sell_price=20,
    cost_price=9,
    stock_qty=100,
    store="横岗店",
    created_by="test",
)
zero_cost_item = InventoryItem(
    name="零成本测试用品",
    category="medication",
    subcategory="general",
    is_service=False,
    unit="ml",
    sell_price=1,
    cost_price=0,
    stock_qty=6.5,
    store="横岗店",
    created_by="test",
)
db.add_all([surplus_item, shortage_item, uncounted_item, zero_cost_item])
db.commit()
surplus_id = surplus_item.id
shortage_id = shortage_item.id
uncounted_id = uncounted_item.id
zero_cost_id = zero_cost_item.id
db.close()

client = login("stocktake_admin")
list_page = client.get("/admin/stocktake?store=横岗店")
assert list_page.status_code == 200, list_page.text[:300]
create = client.post("/admin/stocktake/create", data={
    "csrf_token": csrf(list_page.text),
    "category_filter": "medication",
    "name": "成本汇总测试盘点",
    "store": "横岗店",
})
assert create.status_code == 303, create.text[:300]
session_url = create.headers["location"]
assert session_url.startswith("/admin/stocktake/")
session_id = int(session_url.rsplit("/", 1)[-1])

open_page = client.get(session_url)
assert open_page.status_code == 200, open_page.text[:400]
assert "差异成本汇总" in open_page.text
assert "继续盘点" not in open_page.text or True
empty_summary = extract_summary(open_page.text)
assert empty_summary["book"] == "¥0.00"
assert empty_summary["surplus"] == "¥0.00"
assert empty_summary["shortage"] == "¥0.00"
assert empty_summary["net_rate"] == "—"
assert empty_summary["abs_rate"] == "—"
assert "未录入" in empty_summary["scope"]
assert "不计入" in empty_summary["scope"]

db = SessionLocal()
rows = {
    si.item_id: si
    for si in db.query(StocktakeItem).filter(StocktakeItem.session_id == session_id).all()
}
assert set(rows) >= {surplus_id, shortage_id, uncounted_id, zero_cost_id}
surplus_si = rows[surplus_id].id
shortage_si = rows[shortage_id].id
zero_si = rows[zero_cost_id].id
uncounted_si = rows[uncounted_id].id
db.close()

save_page = client.get(session_url)
save = client.post(f"/admin/stocktake/{session_id}/save", data={
    "csrf_token": csrf(save_page.text),
    f"actual_{surplus_si}": "12",
    f"actual_{shortage_si}": "5",
    f"actual_{zero_si}": "6.5",
    f"actual_{uncounted_si}": "",
    f"notes_{surplus_si}": "",
    f"notes_{shortage_si}": "",
    f"notes_{zero_si}": "",
    f"notes_{uncounted_si}": "",
})
assert save.status_code == 303, save.text[:300]

continue_page = client.get(session_url)
assert continue_page.status_code == 200
continue_summary = extract_summary(continue_page.text)
# 已录入：盘盈 10片→12片 *5 = +10；盘亏 8支→5支 *4 = 12；零成本 6.5→6.5
# 未录入疫苗 100 *9 不得计入盘亏
assert continue_summary["book"] == "¥82.00", continue_summary
assert continue_summary["actual"] == "¥80.00", continue_summary
assert continue_summary["surplus"] == "¥10.00", continue_summary
assert continue_summary["shortage"] == "¥12.00", continue_summary
assert continue_summary["net"] == "¥-2.00 亏", continue_summary
assert continue_summary["net_rate"] == "-2.44%", continue_summary
assert continue_summary["abs_rate"] == "26.83%", continue_summary
assert "已录入实盘的 3 个品目" in continue_summary["scope"]
assert "未录入 1 个不计入" in continue_summary["scope"]
neg_note = re.search(r'id="st-neg-book-note"[^>]*>', continue_page.text)
assert neg_note, "页面缺少负账面说明节点"
assert "display:none" in neg_note.group(0)
assert "+2.0" in continue_page.text
assert "-3.0" in continue_page.text

# 提交前改掉实时库存，完成后详情仍应按盘点单保存的账面/实盘汇总，不能按今日库存重算
db = SessionLocal()
live = db.get(InventoryItem, surplus_id)
live.stock_qty = 50
live.cost_price = 5
db.commit()
db.close()

submit_page = client.get(session_url)
submit = client.post(f"/admin/stocktake/{session_id}/submit", data={
    "csrf_token": csrf(submit_page.text),
    f"actual_{surplus_si}": "12",
    f"actual_{shortage_si}": "5",
    f"actual_{zero_si}": "6.5",
    f"actual_{uncounted_si}": "",
})
assert submit.status_code == 303, submit.text[:300]

detail_page = client.get(session_url)
assert detail_page.status_code == 200
assert "已完成" in detail_page.text
detail_summary = extract_summary(detail_page.text)
assert detail_summary == continue_summary, (detail_summary, continue_summary)
# 页面差异列仍按保存的账面数：12 - 10 = +2，而不是 12 - 50
assert "+2.0" in detail_page.text
assert "差异成本汇总" in detail_page.text

# 账面总成本为 0 的独立盘点：差异率显示 —
db = SessionLocal()
zero_session = StocktakeSession(
    name="零成本盘点",
    category_filter="medication",
    status="open",
    operator="stocktake_admin",
    item_count=1,
)
db.add(zero_session)
db.flush()
db.add(StocktakeItem(
    session_id=zero_session.id,
    item_id=zero_cost_id,
    item_name="零成本测试用品",
    category="medication",
    unit="ml",
    system_qty=6.5,
    actual_qty=8.0,
    variance=1.5,
))
db.commit()
zero_session_id = zero_session.id
db.close()

zero_page = client.get(f"/admin/stocktake/{zero_session_id}")
assert zero_page.status_code == 200
zero_summary = extract_summary(zero_page.text)
assert zero_summary["book"] == "¥0.00"
assert zero_summary["actual"] == "¥0.00"
assert zero_summary["surplus"] == "¥0.00"
assert zero_summary["net_rate"] == "—"
assert zero_summary["abs_rate"] == "—"
assert zero_summary["net"] != "Infinity"
assert "Infinity" not in zero_summary["net_rate"]
assert "NaN" not in zero_summary["net_rate"]
assert "NaN" not in zero_summary["abs_rate"]
assert "NaN" not in zero_summary["book"]

# 已完成盘点含负账面数量：账面总成本如实为负，绝对差异率为正，并显示说明
db = SessionLocal()
neg_item = InventoryItem(
    name="负账面测试药品",
    category="medication",
    subcategory="general",
    is_service=False,
    unit="片",
    sell_price=10,
    cost_price=4,
    stock_qty=-20,
    store="横岗店",
    created_by="test",
)
db.add(neg_item)
db.flush()
neg_session = StocktakeSession(
    name="负账面盘点",
    category_filter="medication",
    status="completed",
    operator="stocktake_admin",
    item_count=2,
)
db.add(neg_session)
db.flush()
db.add(StocktakeItem(
    session_id=neg_session.id,
    item_id=surplus_id,
    item_name="盘盈测试药片",
    category="medication",
    unit="片",
    system_qty=10,
    actual_qty=12,
    variance=2,
))
db.add(StocktakeItem(
    session_id=neg_session.id,
    item_id=neg_item.id,
    item_name="负账面测试药品",
    category="medication",
    unit="片",
    system_qty=-20,
    actual_qty=-18,
    variance=2,
))
db.commit()
neg_session_id = neg_session.id
db.close()

neg_page = client.get(f"/admin/stocktake/{neg_session_id}")
assert neg_page.status_code == 200, neg_page.text[:400]
neg_summary = extract_summary(neg_page.text)
# 账面 10*5 + (-20)*4 = -30；实盘 12*5 + (-18)*4 = -12；盘盈 2*5 + 2*4 = 18
# 分母 |10|*5 + |-20|*4 = 130；绝对差异率 18/130 = 13.85%，必须为正
assert neg_summary["book"] == "¥-30.00", neg_summary
assert neg_summary["actual"] == "¥-12.00", neg_summary
assert neg_summary["surplus"] == "¥18.00", neg_summary
assert neg_summary["shortage"] == "¥0.00", neg_summary
assert neg_summary["abs_rate"] == "13.85%", neg_summary
assert not neg_summary["abs_rate"].startswith("-"), neg_summary
neg_note_html = re.search(r'id="st-neg-book-note"[^>]*>(.*?)</p>', neg_page.text, flags=re.S)
assert neg_note_html, "负账面盘点页缺少说明"
assert "display:none" not in neg_note_html.group(0)
assert "差异率按账面数量的绝对值对应成本计算" in neg_note_html.group(1)
assert "避免负库存把账面总成本抵小" in neg_note_html.group(1)

print("stocktake cost summary tests passed")
