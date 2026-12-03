"""客户累计消费：已付收费单净额。"""

import os
import re
import sys
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DB_PATH = Path(os.environ.get("SPEND_TEST_DB", "/tmp/customer_lifetime_spend.db"))
for suffix in ("", "-wal", "-shm"):
    path = Path(str(DB_PATH) + suffix) if suffix else DB_PATH
    if path.exists():
        path.unlink()
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["ADMIN_PASSWORD"] = "spend-test-password"
os.environ["SESSION_SECRET"] = "spend-test-session"
os.environ["SESSION_HTTPS_ONLY"] = "0"

from fastapi.testclient import TestClient

from app.database import SessionLocal, init_db
from app.main import app

init_db()
from app.models import Customer, Invoice, InvoiceItem, Payment, Wallet, WalletTransaction
from app.services.customer_spend import (
    build_rankings,
    compute_customer_spend,
    refresh_customer_spend,
)


failures = []


def check(name, condition, detail=""):
    if condition:
        print(f"ok  {name}")
    else:
        failures.append(name)
        print(f"FAIL {name} {detail}")


db = SessionLocal()


def make_customer(name, phone, notes="", internal=False):
    customer = Customer(name=name, phone=phone, notes=notes, is_internal=internal, source="manual")
    db.add(customer)
    db.flush()
    return customer


def make_invoice(customer, total, status, store, payments=None, recharge=False, paid_at=None):
    invoice = Invoice(
        customer_id=customer.id,
        total_amount=total,
        subtotal=total,
        payment_status=status,
        store=store,
        invoice_date="2026-06-01",
        paid_at=paid_at,
        notes="",
    )
    db.add(invoice)
    db.flush()
    if recharge:
        db.add(InvoiceItem(
            invoice_id=invoice.id, ref_type="wallet_recharge",
            description="钱包充值", quantity=1, unit_price=total, subtotal=total,
        ))
    for pay in payments or []:
        db.add(Payment(
            invoice_id=invoice.id,
            customer_id=customer.id,
            method=pay.get("method", "cash"),
            amount=pay["amount"],
            status=pay.get("status", "success"),
            store=pay.get("store", store),
            created_at=pay.get("created_at", datetime(2026, 6, 1, 2, 0, 0)),
        ))
    db.flush()
    return invoice


owner = make_customer("累计消费甲", "13900001001", notes="老系统累计消费:¥9999")
unpaid = make_invoice(owner, 80, "unpaid", "东环店")
check("未付款且无收款为 0", compute_customer_spend(db, owner.id)["total"] == 0, "备注里的老数字不能计入")

paid = make_invoice(owner, 100, "paid", "东环店", payments=[{"amount": 100, "method": "wechat"}], paid_at=datetime(2026, 6, 1, 2, 0))
check("已付按成功收款", compute_customer_spend(db, owner.id)["total"] == 100)

partial = make_invoice(owner, 200, "unpaid", "东环店", payments=[{"amount": 50, "method": "alipay"}])
check("部分收款只计已收，状态仍可能是未付", compute_customer_spend(db, owner.id)["total"] == 150)

full_refund = make_invoice(owner, 70, "refunded", "东环店", payments=[{"amount": 70, "status": "cancelled"}])
check("整单退款为 0", compute_customer_spend(db, owner.id)["total"] == 150)

partial_refund = make_invoice(owner, 100, "paid", "横岗店", payments=[
    {"amount": 60, "method": "cash", "store": "横岗店"},
    {"amount": 40, "method": "cash", "status": "cancelled", "store": "横岗店"},
])
view = compute_customer_spend(db, owner.id)
check("部分退款按剩余成功收款", view["total"] == 210, view["total"])
check("两店都有金额才分列", [row["store"] for row in view["split"]] == ["东环店", "横岗店"], view["split"])
check("东环店金额", next(row["amount"] for row in view["split"] if row["store"] == "东环店") == 150)
check("横岗店金额", next(row["amount"] for row in view["split"] if row["store"] == "横岗店") == 60)

voided_paid = make_invoice(owner, 88, "paid", "东环店", payments=[{"amount": 88, "status": "cancelled"}])
check("收款已全部撤销时不回退到收费单总额", compute_customer_spend(db, owner.id)["total"] == 210)

legacy = make_invoice(owner, 12, "paid", "东环店", payments=[], paid_at=datetime(2025, 3, 1, 2, 0))
check("没有收款流水的历史已付单按总额", compute_customer_spend(db, owner.id)["total"] == 222)

recharge = make_invoice(owner, 500, "paid", "东环店", payments=[{"amount": 500, "method": "wechat"}], recharge=True)
check("充值明细不计入", compute_customer_spend(db, owner.id)["total"] == 222)

historical = make_invoice(owner, 300, "paid", "东环店", payments=[{"amount": 300, "method": "cash"}])
wallet = Wallet(customer_id=owner.id, balance=300, lifetime_recharge=300)
db.add(wallet)
db.flush()
db.add(WalletTransaction(
    wallet_id=wallet.id, customer_id=owner.id, type="recharge",
    amount=300, balance_after=300, invoice_id=historical.id, store="东环店",
))
db.flush()
check("历史充值流水挂着的收费单不计入", compute_customer_spend(db, owner.id)["total"] == 222)

cancelled = make_invoice(owner, 40, "cancelled", "东环店", payments=[{"amount": 40}])
check("已取消不计入", compute_customer_spend(db, owner.id)["total"] == 222)

mixed = make_invoice(owner, 90, "paid", "东环店", payments=[
    {"amount": 20, "method": "cash"},
    {"amount": 15, "method": "wallet"},
    {"amount": 25, "method": "package"},
    {"amount": 10, "method": "deposit"},
    {"amount": 20, "method": "coupon"},
])
check("钱包套餐押金券与现金都按已入账净额", compute_customer_spend(db, owner.id)["total"] == 312)

single = make_customer("累计消费乙", "13900001002")
make_invoice(single, 30, "paid", "横岗店", payments=[
    {"amount": 30, "method": "cash", "store": "横岗店", "created_at": datetime(2026, 7, 1, 2, 0)}
])
single_view = compute_customer_spend(db, single.id)
check("只有一家店时不分列", single_view["total"] == 30 and single_view["split"] == [])

zero = make_customer("累计消费丙", "13900001003")
zero_view = compute_customer_spend(db, zero.id)
check("零消费仍返回 0", zero_view["total"] == 0.0)

refresh_customer_spend(db, owner.id)
db.commit()
stored = db.get(Customer, owner.id)
check("写入维护字段", stored.lifetime_spend == 312, stored.lifetime_spend)

full_refund.payment_status = "refunded"
partial_refund.payment_status = "refunded"
for pay in db.query(Payment).filter(Payment.invoice_id == partial_refund.id).all():
    pay.status = "cancelled"
refresh_customer_spend(db, owner.id)
db.commit()
db.expire_all()
after = db.get(Customer, owner.id)
check("退款后维护字段立刻更新", after.lifetime_spend == 252, after.lifetime_spend)
check("退款后实时计算一致", compute_customer_spend(db, owner.id)["total"] == 252)

internal = make_customer("内购", "13900001004", internal=True)
make_invoice(internal, 400, "paid", "东环店", payments=[{"amount": 400}], paid_at=datetime(2026, 4, 1, 2, 0))
refresh_customer_spend(db, internal.id)
make_invoice(single, 8, "paid", "横岗店", payments=[
    {"amount": 8, "method": "cash", "store": "横岗店", "created_at": datetime(2025, 6, 1, 2, 0)}
], paid_at=datetime(2025, 6, 1, 2, 0))
refresh_customer_spend(db, single.id)
db.commit()

report = build_rankings(db)
lifetime_ids = [row["customer_id"] for row in report["lifetime"]]
ytd_ids = [row["customer_id"] for row in report["ytd"]]
check("内购不进累计榜", internal.id not in lifetime_ids)
check("内购不进今年榜", internal.id not in ytd_ids)
single_ytd = next(row for row in report["ytd"] if row["customer_id"] == single.id)
check("去年收款不进今年榜", single_ytd["amount"] == 30, single_ytd["amount"])
owner_ytd = next(row for row in report["ytd"] if row["customer_id"] == owner.id)
check("今年榜按今年成功收款", owner_ytd["amount"] == 240, owner_ytd["amount"])
store_report = build_rankings(db, "东环店")
check("分店榜只看该店", all(row["customer_id"] != single.id for row in store_report["lifetime"]))
check("分店榜金额是该店部分", next(row["amount"] for row in store_report["lifetime"] if row["customer_id"] == owner.id) == 252)

owner_id = owner.id
refund_invoice_id = paid.id
db.close()

client = TestClient(app, base_url="https://testserver", follow_redirects=False)
login_page = client.get("/admin/login")
csrf = re.search(r'name="csrf_token" value="([^"]+)"', login_page.text).group(1)
login = client.post("/admin/login", data={"username": "admin", "password": "spend-test-password", "csrf_token": csrf})
check("后台登录", login.status_code == 303, login.status_code)

page = client.get(f"/admin/customers/{owner_id}")
check("档案页打开", page.status_code == 200, page.text[:300])
check("档案页显示累计消费", "累计消费" in page.text and "¥252.00" in page.text)
check("钱包扣款不再叫累计消费", "钱包累计扣款" in page.text)

context = client.get(f"/api/admin/customer-context?customer_id={owner_id}")
body = context.json()
check("侧栏接口用同一净额", body.get("summary", {}).get("lifetime_spend") == 252, body.get("summary"))
check("侧栏不再返回旧的 lifetime_paid", "lifetime_paid" not in body.get("summary", {}))

listing = client.get("/admin/customers?sort=spend")
check("客户列表可按累计消费排序", listing.status_code == 200 and "累计消费" in listing.text)

mobile = client.get(f"/m/customer/{owner_id}")
check("手机档案显示累计消费", mobile.status_code == 200 and "累计消费" in mobile.text and "¥" in mobile.text and "252.00" in mobile.text)

report_page = client.get("/admin/reports/customer-spend")
check("累计消费报表", report_page.status_code == 200 and "年至今" in report_page.text and "累计消费甲" in report_page.text)

mobile_report = client.get("/m/reports/customer-spend")
check("手机累计消费报表", mobile_report.status_code == 200 and "累计消费甲" in mobile_report.text)

csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
refund = client.post(f"/admin/invoices/{refund_invoice_id}/refund", data={"csrf_token": csrf})
check("整单退款成功", refund.status_code == 303, refund.headers.get("location"))
again = client.get(f"/api/admin/customer-context?customer_id={owner_id}")
check("退款后侧栏立刻变为净额", again.json().get("summary", {}).get("lifetime_spend") == 152, again.json().get("summary"))

db = SessionLocal()
check("退款后列表字段同步", db.get(Customer, owner_id).lifetime_spend == 152)
db.close()

if failures:
    print(f"\n{len(failures)} failed")
    sys.exit(1)
print("\n全部通过")
