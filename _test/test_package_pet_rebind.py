"""已购套餐改适用宠物：同客户改绑、改为不限宠物后核销、越权与审计。"""

import json
import os
import sys
import tempfile
import uuid
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-package-pet-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["UPLOAD_DIR"] = str(Path(TEMP_DIR.name) / "uploads")
os.environ["SESSION_HTTPS_ONLY"] = "0"

from fastapi.testclient import TestClient
from passlib.hash import bcrypt
from sqlalchemy.orm import Session

from app.database import Base, SessionLocal, engine
from app.main import app
from app.models import (
    AdminUser, AuditLog, Customer, CustomerPackage, Invoice, InvoiceItem,
    PackageProduct, PackageRedemption, Payment, Pet,
)
from app.services.package_guard import list_package_notices
from app.time_utils import beijing_today


@asynccontextmanager
async def _test_lifespan(_app):
    yield


app.router.lifespan_context = _test_lifespan
Base.metadata.create_all(bind=engine)
client = TestClient(app)


def _loc(response) -> str:
    return unquote(response.headers.get("location", ""))


def _csrf(http: TestClient, path: str) -> str:
    html = http.get(path).text
    return html.split('name="csrf_token" value="', 1)[1].split('"', 1)[0]


def _login(http: TestClient, username: str) -> None:
    http.get("/admin/logout", follow_redirects=False)
    token = _csrf(http, "/admin/login")
    response = http.post("/admin/login", data={
        "username": username, "password": "test123456", "csrf_token": token,
    }, follow_redirects=False)
    assert response.status_code == 303, response.text


def _seed():
    db = SessionLocal()
    db.add_all([
        AdminUser(
            username="pet_admin", password_hash=bcrypt.hash("test123456"),
            role="superadmin", store="东环店", display_name="套餐超管", is_active=True,
        ),
        AdminUser(
            username="pet_staff", password_hash=bcrypt.hash("test123456"),
            role="staff", store="东环店", display_name="东环前台", is_active=True,
        ),
    ])
    customer = Customer(name="林夏", phone="13800001111")
    other_customer = Customer(name="周宁", phone="13800002222")
    db.add_all([customer, other_customer])
    db.flush()
    doudou = Pet(customer_id=customer.id, name="豆豆", species="dog", store="东环店")
    niangao = Pet(customer_id=customer.id, name="年糕", species="dog", store="东环店")
    stranger = Pet(customer_id=other_customer.id, name="别人家的球球", species="dog", store="东环店")
    product = PackageProduct(
        name="造型卡", category="beauty", total_uses=8, sell_price=640, unit_price=80,
        validity_days=365, store="", is_active=True,
    )
    db.add_all([doudou, niangao, stranger, product])
    db.commit()
    ids = {
        "customer": customer.id,
        "other_customer": other_customer.id,
        "doudou": doudou.id,
        "niangao": niangao.id,
        "stranger": stranger.id,
        "product": product.id,
    }
    db.close()
    return ids


IDS = _seed()
_login(client, "pet_admin")


def _card(db: Session, **kwargs) -> CustomerPackage:
    today = beijing_today().isoformat()
    card = CustomerPackage(
        customer_id=kwargs.pop("customer_id", IDS["customer"]),
        product_id=IDS["product"],
        name=kwargs.pop("name", "造型卡"),
        category="beauty",
        total_uses=kwargs.pop("total_uses", 8),
        used_count=kwargs.pop("used_count", 0),
        sell_price=640,
        unit_price=80,
        purchase_date=today,
        expires_at=kwargs.pop("expires_at", (beijing_today() + timedelta(days=30)).isoformat()),
        status=kwargs.pop("status", "active"),
        store=kwargs.pop("store", "东环店"),
        pet_id=kwargs.pop("pet_id", IDS["doudou"]),
        operator="pet_admin",
    )
    db.add(card)
    db.flush()
    return card


def _history(db: Session, card: CustomerPackage) -> PackageRedemption:
    row = PackageRedemption(
        customer_package_id=card.id,
        customer_id=card.customer_id,
        pet_id=IDS["doudou"],
        used_count=1,
        remaining_after=7,
        status="active",
        note="豆豆上次造型",
        operator="前台",
        store="东环店",
    )
    db.add(row)
    db.flush()
    return row


def _invoice(db: Session, pet_id: int) -> Invoice:
    today = beijing_today().isoformat()
    invoice = Invoice(
        invoice_no="PET" + uuid.uuid4().hex[:8],
        customer_id=IDS["customer"],
        pet_id=pet_id,
        invoice_date=today,
        subtotal=80,
        total_amount=80,
        payment_status="unpaid",
        store="东环店",
    )
    db.add(invoice)
    db.flush()
    db.add(InvoiceItem(
        invoice_id=invoice.id, description="造型", ref_type="manual",
        quantity=1, unit_price=80, subtotal=80,
    ))
    db.flush()
    return invoice


def _post_pet(card_id: int, pet_value: str, *, http: TestClient | None = None, token: str | None = None, return_to: str = ""):
    http = http or client
    if token is None:
        token = _csrf(http, f"/admin/customers/{IDS['customer']}?tab=packages")
    data = {"csrf_token": token, "pet_id": pet_value}
    if return_to:
        data["return_to"] = return_to
    return http.post(
        f"/admin/customer-packages/{card_id}/pet",
        data=data,
        follow_redirects=False,
    )


def _redeem(invoice_id: int, card_id: int, line_id: int, **extra):
    token = _csrf(client, f"/admin/invoices/{invoice_id}")
    data = {
        "csrf_token": token,
        "method": "package",
        "customer_package_id": str(card_id),
        "pkg_cover": f"{line_id}:1",
        "confirm_unmapped": "1",
        "idempotency_key": uuid.uuid4().hex,
    }
    data.update(extra)
    return client.post(
        f"/admin/invoices/{invoice_id}/add-payment",
        data=data,
        follow_redirects=False,
    )


def _audits(db: Session, card_id: int) -> list[dict]:
    rows = db.query(AuditLog).filter(AuditLog.action == "package_pet_rebind").order_by(AuditLog.id.asc()).all()
    found = []
    for row in rows:
        detail = json.loads(row.detail or "{}")
        if detail.get("customer_package_id") == card_id:
            found.append({"actor": row.actor, "detail": detail})
    return found


def test_rebind_to_sibling_pet_and_keep_redemptions():
    db = SessionLocal()
    card = _card(db, name="改绑造型卡", used_count=1)
    history = _history(db, card)
    invoice = _invoice(db, IDS["niangao"])
    line_id = invoice.items[0].id
    db.commit()
    card_id, history_id, invoice_id = card.id, history.id, invoice.id
    db.close()

    blocked = _redeem(invoice_id, card_id, line_id)
    assert "宠物" in _loc(blocked), _loc(blocked)

    changed = _post_pet(
        card_id, str(IDS["niangao"]),
        return_to=f"/admin/customers/{IDS['customer']}?tab=packages",
    )
    assert changed.status_code == 303, changed.text
    assert "年糕" in _loc(changed) and "已经核销的记录没有改动" in _loc(changed), _loc(changed)

    db = SessionLocal()
    saved = db.get(CustomerPackage, card_id)
    assert saved.pet_id == IDS["niangao"]
    assert saved.used_count == 1 and saved.status == "active"
    kept = db.get(PackageRedemption, history_id)
    assert kept.pet_id == IDS["doudou"]
    assert kept.note == "豆豆上次造型" and kept.used_count == 1 and kept.status == "active"
    audit = _audits(db, card_id)
    assert len(audit) == 1
    assert audit[0]["actor"] == "pet_admin"
    assert audit[0]["detail"]["operator"] == "pet_admin"
    assert audit[0]["detail"]["old_pet_id"] == IDS["doudou"]
    assert audit[0]["detail"]["old_pet_name"] == "豆豆"
    assert audit[0]["detail"]["new_pet_id"] == IDS["niangao"]
    assert audit[0]["detail"]["new_pet_name"] == "年糕"
    db.close()

    done = _redeem(invoice_id, card_id, line_id)
    assert done.status_code == 303 and "已加" in _loc(done), _loc(done)
    assert "确认本次" not in _loc(done)

    db = SessionLocal()
    saved = db.get(CustomerPackage, card_id)
    assert saved.pet_id == IDS["niangao"] and saved.used_count == 2
    kept = db.get(PackageRedemption, history_id)
    assert kept.pet_id == IDS["doudou"] and kept.note == "豆豆上次造型"
    new_rows = db.query(PackageRedemption).filter(
        PackageRedemption.customer_package_id == card_id,
        PackageRedemption.id != history_id,
    ).all()
    assert len(new_rows) == 1 and new_rows[0].pet_id == IDS["niangao"]
    assert db.query(Payment).filter(Payment.invoice_id == invoice_id, Payment.method == "package").count() == 1
    db.close()


def test_clear_pet_then_redeem_on_the_other_pet():
    db = SessionLocal()
    card = _card(db, name="不限造型卡", used_count=1)
    history = _history(db, card)
    invoice = _invoice(db, IDS["niangao"])
    line_id = invoice.items[0].id
    db.commit()
    card_id, history_id, invoice_id = card.id, history.id, invoice.id
    before = list_package_notices(db, IDS["customer"], IDS["niangao"], "东环店")
    blocked_notice = next(row for row in before if row["id"] == card_id)
    assert blocked_notice["usable_here"] is False
    assert "别的宠物" in blocked_notice["reason"]
    db.close()

    cleared = _post_pet(card_id, "", return_to=f"/admin/packages/{IDS['product']}/sales")
    assert cleared.status_code == 303, _loc(cleared)
    assert "不限宠物" in _loc(cleared), _loc(cleared)
    assert "/admin/packages/" in _loc(cleared)

    db = SessionLocal()
    saved = db.get(CustomerPackage, card_id)
    assert saved.pet_id is None and saved.used_count == 1
    kept = db.get(PackageRedemption, history_id)
    assert kept.pet_id == IDS["doudou"] and kept.note == "豆豆上次造型" and kept.status == "active"
    notices = list_package_notices(db, IDS["customer"], IDS["niangao"], "东环店")
    notice = next(row for row in notices if row["id"] == card_id)
    assert notice["pet_label"] == "不限宠物"
    assert notice["needs_pet_confirm"] is True and notice["usable_here"] is True
    assert "购卡时" not in notice["reason"]
    assert "不限宠物" in notice["reason"]
    audit = _audits(db, card_id)
    assert audit[-1]["detail"]["old_pet_id"] == IDS["doudou"]
    assert audit[-1]["detail"]["new_pet_id"] is None
    assert audit[-1]["detail"]["new_pet_name"] == "不限宠物"
    db.close()

    page = client.get(f"/admin/invoices/{invoice_id}").text
    assert "不限宠物" in page
    assert "购卡时" not in page
    assert "不限宠物的卡需要勾选" in page
    assert f'value="{card_id}"' in page

    need_confirm = _redeem(invoice_id, card_id, line_id)
    assert "确认本次" in _loc(need_confirm), _loc(need_confirm)
    db = SessionLocal()
    assert db.get(CustomerPackage, card_id).used_count == 1
    assert db.get(PackageRedemption, history_id).pet_id == IDS["doudou"]
    db.close()

    done = _redeem(invoice_id, card_id, line_id, confirm_unassigned_pet="1")
    assert done.status_code == 303 and "已加" in _loc(done), _loc(done)
    db = SessionLocal()
    saved = db.get(CustomerPackage, card_id)
    assert saved.pet_id is None and saved.used_count == 2 and saved.status == "active"
    kept = db.get(PackageRedemption, history_id)
    assert kept.pet_id == IDS["doudou"] and kept.note == "豆豆上次造型" and kept.used_count == 1
    fresh = db.query(PackageRedemption).filter(
        PackageRedemption.customer_package_id == card_id,
        PackageRedemption.id != history_id,
    ).one()
    assert fresh.pet_id == IDS["niangao"] and fresh.pet_confirmed is True
    assert "不限宠物" in (fresh.confirm_note or "")
    db.close()


def test_reject_other_customer_and_inactive_cards():
    db = SessionLocal()
    active = _card(db, name="仍绑定豆豆")
    refunded = _card(db, name="已退款卡", status="refunded")
    cancelled = _card(db, name="已撤销卡", status="cancelled")
    exhausted = _card(db, name="已用完卡", status="exhausted", used_count=8)
    expired = _card(db, name="已过期卡", status="expired")
    db.commit()
    ids = {
        "active": active.id,
        "refunded": refunded.id,
        "cancelled": cancelled.id,
        "exhausted": exhausted.id,
        "expired": expired.id,
    }
    db.close()

    stranger = _post_pet(ids["active"], str(IDS["stranger"]))
    assert stranger.status_code == 303
    assert "只能改到这位客户名下的宠物" in _loc(stranger), _loc(stranger)
    garbage = _post_pet(ids["active"], "abc")
    assert "只能改到这位客户名下的宠物" in _loc(garbage), _loc(garbage)
    missing = _post_pet(ids["active"], "999999")
    assert "只能改到这位客户名下的宠物" in _loc(missing), _loc(missing)

    db = SessionLocal()
    assert db.get(CustomerPackage, ids["active"]).pet_id == IDS["doudou"]
    assert _audits(db, ids["active"]) == []
    db.close()

    for key in ("refunded", "cancelled", "exhausted", "expired"):
        response = _post_pet(ids[key], str(IDS["niangao"]))
        assert response.status_code == 303, key
        assert "只有使用中的套餐可以修改适用宠物" in _loc(response), (key, _loc(response))
    db = SessionLocal()
    for key, status in (
        ("refunded", "refunded"),
        ("cancelled", "cancelled"),
        ("exhausted", "exhausted"),
        ("expired", "expired"),
    ):
        saved = db.get(CustomerPackage, ids[key])
        assert saved.status == status and saved.pet_id == IDS["doudou"]
        assert _audits(db, ids[key]) == []
    db.close()


def test_csrf_and_staff_are_rejected():
    db = SessionLocal()
    card = _card(db, name="权限卡")
    db.commit()
    card_id = card.id
    db.close()

    missing = client.post(
        f"/admin/customer-packages/{card_id}/pet",
        data={"pet_id": str(IDS["niangao"])},
        follow_redirects=False,
    )
    assert missing.status_code == 403
    wrong = client.post(
        f"/admin/customer-packages/{card_id}/pet",
        data={"csrf_token": "not-the-token", "pet_id": str(IDS["niangao"])},
        follow_redirects=False,
    )
    assert wrong.status_code == 403

    anon = TestClient(app)
    anon_response = anon.post(
        f"/admin/customer-packages/{card_id}/pet",
        data={"csrf_token": "x", "pet_id": str(IDS["niangao"])},
        follow_redirects=False,
    )
    assert anon_response.status_code in (302, 303, 307)
    assert _loc(anon_response).startswith("/admin/login")

    staff = TestClient(app)
    _login(staff, "pet_staff")
    staff_page = staff.get(f"/admin/customers/{IDS['customer']}?tab=packages")
    assert staff_page.status_code == 200
    assert f"/admin/customer-packages/{card_id}/pet" not in staff_page.text
    assert "修改适用宠物" not in staff_page.text
    staff_token = _csrf(staff, f"/admin/customers/{IDS['customer']}?tab=packages")
    denied = staff.post(
        f"/admin/customer-packages/{card_id}/pet",
        data={"csrf_token": staff_token, "pet_id": str(IDS["niangao"])},
        follow_redirects=False,
    )
    assert denied.status_code == 403

    db = SessionLocal()
    assert db.get(CustomerPackage, card_id).pet_id == IDS["doudou"]
    assert _audits(db, card_id) == []
    db.close()


def test_desktop_forms_offer_same_customer_pets_only():
    db = SessionLocal()
    active = _card(db, name="档案里的造型卡")
    refunded = _card(db, name="档案里的退款卡", status="refunded")
    db.commit()
    active_id, refunded_id = active.id, refunded.id
    db.close()

    page = client.get(f"/admin/customers/{IDS['customer']}?tab=packages")
    assert page.status_code == 200, page.text[:400]
    assert "修改适用宠物" in page.text
    assert f"/admin/customer-packages/{active_id}/pet" in page.text
    assert f"/admin/customer-packages/{refunded_id}/pet" not in page.text
    assert "不限宠物" in page.text
    assert "豆豆" in page.text and "年糕" in page.text
    assert "别人家的球球" not in page.text
    assert "购卡时未指定" not in page.text

    sales = client.get(f"/admin/packages/{IDS['product']}/sales")
    assert sales.status_code == 200, sales.text[:400]
    assert f"/admin/customer-packages/{active_id}/pet" in sales.text
    assert f"/admin/customer-packages/{refunded_id}/pet" not in sales.text
    assert "年糕" in sales.text and "不限宠物" in sales.text
    assert "别人家的球球" not in sales.text


if __name__ == "__main__":
    test_rebind_to_sibling_pet_and_keep_redemptions()
    test_clear_pet_then_redeem_on_the_other_pet()
    test_reject_other_customer_and_inactive_cards()
    test_csrf_and_staff_are_rejected()
    test_desktop_forms_offer_same_customer_pets_only()
    print("package pet rebind tests passed")
