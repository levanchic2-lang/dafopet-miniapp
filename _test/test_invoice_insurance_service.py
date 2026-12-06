"""收费单「保险服务」标记回跳回归。

标记写入成功后拼 msg= 时曾引用未定义的 _q，commit 已完成却返回 500。
覆盖：未付标记/取消/再标记、结账台回跳、部分收款、已结清拒绝、非法 next_url。
"""

import os
import re
import sys
import tempfile
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlparse


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-invoice-insurance-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["UPLOAD_DIR"] = str(Path(TEMP_DIR.name) / "uploads")
os.environ["ADMIN_PASSWORD"] = "insurance-toggle-test"
os.environ["SESSION_SECRET"] = "insurance-toggle-test-secret"
os.environ["SESSION_HTTPS_ONLY"] = "0"

from fastapi.testclient import TestClient

from app.database import Base, SessionLocal, engine
from app.main import app
from app.models import AuditLog, Customer, Invoice, Pet


Base.metadata.create_all(bind=engine)
client = TestClient(app, base_url="http://testserver", follow_redirects=False)

MARK_MSG = "已标记为保险增值服务，账单已移入保险待结算"
UNMARK_MSG = "已取消保险标记，账单已回到普通待收款"
BLOCK_MSG = "只有未结清账单可以调整保险标记"


def _seed():
    db = SessionLocal()
    customer = Customer(name="保险标记客户", phone="13900008821")
    db.add(customer)
    db.flush()
    pet = Pet(customer_id=customer.id, name="保险标记猫", species="cat", store="东环店")
    db.add(pet)
    db.commit()
    ids = {"customer": customer.id, "pet": pet.id}
    db.close()
    return ids


IDS = _seed()


def _login():
    page = client.get("/admin/login")
    assert page.status_code == 200, page.text[:400]
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert token, page.text[:400]
    login = client.post("/admin/login", data={
        "username": "admin",
        "password": "insurance-toggle-test",
        "csrf_token": token.group(1),
    }, follow_redirects=False)
    assert login.status_code == 303, login.text[:400]


_login()


def _make_invoice(status="unpaid", insurance=False) -> int:
    db = SessionLocal()
    inv = Invoice(
        invoice_no="INS" + uuid.uuid4().hex[:10],
        customer_id=IDS["customer"],
        pet_id=IDS["pet"],
        invoice_date="2026-12-06",
        subtotal=80,
        total_amount=80,
        payment_status=status,
        store="东环店",
        is_insurance_service=insurance,
        created_by="test",
    )
    db.add(inv)
    db.commit()
    inv_id = inv.id
    db.close()
    return inv_id


def _flag(inv_id: int) -> bool:
    db = SessionLocal()
    try:
        return bool(db.get(Invoice, inv_id).is_insurance_service)
    finally:
        db.close()


def _status(inv_id: int) -> str:
    db = SessionLocal()
    try:
        return db.get(Invoice, inv_id).payment_status
    finally:
        db.close()


def _csrf(path: str) -> str:
    page = client.get(path)
    assert page.status_code == 200, page.text[:800]
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert token, page.text[:800]
    return token.group(1)


def _toggle(inv_id: int, enabled: str, next_url: str = "", csrf_path: str = ""):
    token = _csrf(csrf_path or f"/admin/invoices/{inv_id}")
    data = {"csrf_token": token, "enabled": enabled}
    if next_url:
        data["next_url"] = next_url
    return client.post(
        f"/admin/invoices/{inv_id}/insurance-service",
        data=data,
        follow_redirects=False,
    )


def _redirect(resp):
    assert resp.status_code == 303, (resp.status_code, resp.text[:800])
    loc = resp.headers["location"]
    parsed = urlparse(loc)
    assert parsed.scheme == "" and parsed.netloc == "", loc
    query = parse_qs(parsed.query)
    assert query.get("msg") and len(query["msg"]) == 1, loc
    page = client.get(loc)
    assert page.status_code == 200, page.text[:800]
    assert "Internal Server Error" not in page.text
    assert query["msg"][0] in page.text
    return loc, parsed, query, page.text


def test_mark_unmark_and_remark_unpaid_invoice():
    inv_id = _make_invoice()
    loc, parsed, query, text = _redirect(_toggle(inv_id, "1"))
    assert parsed.path == f"/admin/invoices/{inv_id}"
    assert query["msg"] == [MARK_MSG]
    assert _flag(inv_id) is True
    assert _status(inv_id) == "unpaid"
    assert "取消保险标记" in text
    assert "已单独列入" in text

    loc, parsed, query, text = _redirect(_toggle(inv_id, "0"))
    assert parsed.path == f"/admin/invoices/{inv_id}"
    assert query["msg"] == [UNMARK_MSG]
    assert _flag(inv_id) is False
    assert "标记为保险服务" in text
    assert "已单独列入" not in text

    _redirect(_toggle(inv_id, "1"))
    assert _flag(inv_id) is True

    db = SessionLocal()
    details = [
        row.detail for row in db.query(AuditLog).filter(
            AuditLog.action == "invoice_insurance_service_toggle",
        ).all()
    ]
    db.close()
    assert any(f'"invoice_id": {inv_id}' in detail and '"enabled": true' in detail for detail in details)
    assert any(f'"invoice_id": {inv_id}' in detail and '"enabled": false' in detail for detail in details)


def test_cashier_checkout_mark_and_unmark():
    inv_id = _make_invoice()
    next_url = f"/admin/cashier/checkout?invoice_id={inv_id}&scope=pet"
    loc, parsed, query, text = _redirect(_toggle(inv_id, "1", next_url=next_url, csrf_path=next_url))
    assert parsed.path == "/admin/cashier/checkout"
    assert query["invoice_id"] == [str(inv_id)]
    assert query["scope"] == ["pet"]
    assert "embed" not in query
    assert query["msg"] == [MARK_MSG]
    assert _flag(inv_id) is True
    assert "已标记保险" in text

    embed_url = next_url + "&embed=1"
    loc, parsed, query, text = _redirect(_toggle(inv_id, "0", next_url=embed_url, csrf_path=embed_url))
    assert parsed.path == "/admin/cashier/checkout"
    assert query["invoice_id"] == [str(inv_id)]
    assert query["scope"] == ["pet"]
    assert query["embed"] == ["1"]
    assert query["msg"] == [UNMARK_MSG]
    assert _flag(inv_id) is False
    assert "补标保险服务" in text


def test_partial_invoice_can_be_toggled():
    inv_id = _make_invoice(status="partial")
    _, parsed, query, _ = _redirect(_toggle(inv_id, "1"))
    assert parsed.path == f"/admin/invoices/{inv_id}"
    assert query["msg"] == [MARK_MSG]
    assert _flag(inv_id) is True
    assert _status(inv_id) == "partial"

    _, _, query, _ = _redirect(_toggle(inv_id, "0"))
    assert query["msg"] == [UNMARK_MSG]
    assert _flag(inv_id) is False
    assert _status(inv_id) == "partial"


def test_settled_invoices_stay_unchanged():
    cases = [
        ("paid", False, "1"),
        ("paid", True, "0"),
        ("cancelled", False, "1"),
        ("refunded", True, "0"),
    ]
    for status, insured, enabled in cases:
        inv_id = _make_invoice(status=status, insurance=insured)
        _, parsed, query, text = _redirect(_toggle(inv_id, enabled))
        assert parsed.path == f"/admin/invoices/{inv_id}"
        assert query["msg"] == [BLOCK_MSG], (status, query)
        assert _flag(inv_id) is insured
        assert _status(inv_id) == status
        assert f"/admin/invoices/{inv_id}/insurance-service" not in text

    inv_id = _make_invoice(status="paid", insurance=True)
    next_url = f"/admin/cashier/checkout?invoice_id={inv_id}&scope=all"
    _, parsed, query, text = _redirect(_toggle(inv_id, "0", next_url=next_url, csrf_path=next_url))
    assert parsed.path == "/admin/cashier/checkout"
    assert query["invoice_id"] == [str(inv_id)]
    assert query["scope"] == ["all"]
    assert query["msg"] == [BLOCK_MSG]
    assert _flag(inv_id) is True
    assert BLOCK_MSG in text


def test_unsafe_next_url_returns_to_invoice():
    inv_id = _make_invoice()
    for unsafe in ("https://evil.example/steal", "//evil.example/steal", "/\\evil"):
        _, parsed, query, _ = _redirect(_toggle(inv_id, "1", next_url=unsafe))
        assert parsed.path == f"/admin/invoices/{inv_id}"
        assert "evil" not in parsed.geturl()
        assert query["msg"] == [MARK_MSG]
        assert _flag(inv_id) is True
        _redirect(_toggle(inv_id, "0"))
        assert _flag(inv_id) is False


if __name__ == "__main__":
    test_mark_unmark_and_remark_unpaid_invoice()
    test_cashier_checkout_mark_and_unmark()
    test_partial_invoice_can_be_toggled()
    test_settled_invoices_stay_unchanged()
    test_unsafe_next_url_returns_to_invoice()
    print("PASS: 保险服务标记回跳")
