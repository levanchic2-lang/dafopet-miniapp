"""处方住院：列表、统计口径，以及开方前的已有住院单提示。"""

import os
import re
import sys
import tempfile
import uuid
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-rx-hosp-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["SESSION_SECRET"] = "rx-hosp-test"
os.environ["SESSION_HTTPS_ONLY"] = "0"
os.environ["ADMIN_PASSWORD"] = "rx-hosp-admin"
os.environ["REPORTS_READONLY_TOKEN"] = "rx-hosp-token"

from fastapi.testclient import TestClient

from app.database import SessionLocal, init_db
from app.main import _pwd_ctx, app
from app.models import (
    AdminUser,
    Customer,
    Hospitalization,
    InventoryItem,
    Invoice,
    InvoiceItem,
    Pet,
    Prescription,
    PrescriptionItem,
    Visit,
)
from app.services.business_summary import build_business_summary
from app.services.prescription_hospitalization import is_hospitalization_item_name

DAY = "2031-04-02"


def bj_utc(hour=10):
    return datetime(2031, 4, 2, hour, 0) - timedelta(hours=8)


def token():
    return uuid.uuid4().hex


def test_name_is_exact():
    assert is_hospitalization_item_name("住院")
    assert is_hospitalization_item_name(" 住院 ")
    assert is_hospitalization_item_name("\u3000住院")
    assert not is_hospitalization_item_name("猫住院")
    assert not is_hospitalization_item_name("犬住院＜5kg")
    assert not is_hospitalization_item_name("住院部罐头")
    assert not is_hospitalization_item_name("护理等级")
    assert not is_hospitalization_item_name("住院护理")


def csrf_from(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match, html[:400]
    return match.group(1)


def login(client, username, password):
    page = client.get("/admin/login")
    client.post("/admin/login", data={
        "username": username,
        "password": password,
        "csrf_token": csrf_from(page.text),
    }, follow_redirects=False)


def add_visit(db, customer, pet, store):
    visit = Visit(
        customer_id=customer.id, pet_id=pet.id, visit_date=DAY,
        store=store, status="open", vet_name="演示医生",
    )
    db.add(visit)
    db.flush()
    return visit


def add_rx(db, visit, customer, pet, lines, status="issued", prescribed_date=DAY):
    presc = Prescription(
        visit_id=visit.id if visit else None,
        customer_id=customer.id, pet_id=pet.id,
        prescribed_date=prescribed_date, vet_name="演示医生",
        status=status, total_amount=sum(qty * price for _, qty, price, _item in lines),
        created_by="demo",
    )
    db.add(presc)
    db.flush()
    for name, qty, price, item in lines:
        db.add(PrescriptionItem(
            prescription_id=presc.id,
            item_id=item.id if item else None,
            drug_name=name,
            quantity_num=qty,
            unit_price=price,
            subtotal=round(qty * price, 2),
            item_unit="天",
        ))
    db.flush()
    return presc


def add_hosp(db, visit, customer, pet, status, store):
    row = Hospitalization(
        pet_id=pet.id, customer_id=customer.id,
        visit_id=visit.id if visit else None,
        store=store, status=status, admitted_at=bj_utc(),
        billing_days=4, daily_rate_override=80, rate_label="猫住院",
        staff_token=token(), owner_token=token(), created_by="demo",
    )
    db.add(row)
    db.flush()
    return row


def seed(db):
    stay_item = InventoryItem(
        name="住院", category="nursing", order_type="prescription",
        is_service=True, unit="天", sell_price=80, store="横岗店",
    )
    east_item = InventoryItem(
        name="住院", category="nursing", order_type="prescription",
        is_service=True, unit="天", sell_price=70, store="东环店",
    )
    can = InventoryItem(
        name="住院部罐头", category="product", order_type="product",
        unit="罐", sell_price=15, store="横岗店",
    )
    old_cat = InventoryItem(
        name="猫住院", category="nursing", order_type="manual",
        is_service=True, unit="天", sell_price=60, store="横岗店",
    )
    db.add_all([stay_item, east_item, can, old_cat])
    db.flush()

    owner_a = Customer(name="演示主人甲", phone="13800001111")
    owner_b = Customer(name="演示主人乙", phone="13800002222")
    owner_c = Customer(name="演示主人丙", phone="13800003333")
    db.add_all([owner_a, owner_b, owner_c])
    db.flush()
    cat = Pet(customer_id=owner_a.id, name="演示猫圆圆", species="cat", store="横岗店")
    dog = Pet(customer_id=owner_b.id, name="演示犬球球", species="dog", store="横岗店")
    east = Pet(customer_id=owner_c.id, name="演示猫东东", species="cat", store="东环店")
    db.add_all([cat, dog, east])
    db.flush()

    visit_plain = add_visit(db, owner_a, cat, "横岗店")
    visit_both = add_visit(db, owner_b, dog, "横岗店")
    visit_cancel = add_visit(db, owner_a, cat, "横岗店")
    visit_multi = add_visit(db, owner_a, cat, "横岗店")
    visit_twice_a = add_visit(db, owner_a, cat, "横岗店")
    visit_twice_b = add_visit(db, owner_a, cat, "横岗店")
    visit_east = add_visit(db, owner_c, east, "东环店")
    visit_noise = add_visit(db, owner_a, cat, "横岗店")

    plain = add_rx(db, visit_plain, owner_a, cat, [("住院", 11, 80, stay_item)])
    both = add_rx(db, visit_both, owner_b, dog, [("住院", 5, 80, stay_item)])
    add_hosp(db, visit_both, owner_b, dog, "admitted", "横岗店")
    cancelled = add_hosp(db, visit_cancel, owner_a, cat, "cancelled", "横岗店")
    add_rx(db, visit_cancel, owner_a, cat, [("住院", 2, 80, stay_item)])
    add_rx(db, visit_multi, owner_a, cat, [
        ("住院", 3, 80, stay_item),
        ("住院", 2, 70, stay_item),
    ])
    add_rx(db, visit_twice_a, owner_a, cat, [("住院", 1, 80, stay_item)])
    add_rx(db, visit_twice_b, owner_a, cat, [("住院", 4, 80, stay_item)])
    add_rx(db, visit_east, owner_c, east, [("住院", 6, 70, east_item)])
    add_rx(db, visit_noise, owner_a, cat, [
        ("猫住院", 8, 60, old_cat),
        ("住院部罐头", 2, 15, can),
        ("护理等级", 1, 40, None),
    ], status="issued")
    add_rx(db, visit_plain, owner_a, cat, [("住院", 9, 80, stay_item)], status="draft")
    add_rx(db, visit_plain, owner_a, cat, [("住院", 7, 80, stay_item)], status="voided")

    invoice = Invoice(
        customer_id=owner_a.id, pet_id=cat.id, store="横岗店",
        invoice_date=DAY, subtotal=880, total_amount=880,
        payment_status="paid", payment_method="cash", paid_at=bj_utc(),
    )
    db.add(invoice)
    db.flush()
    db.add(InvoiceItem(
        invoice_id=invoice.id, ref_type="prescription", ref_id=plain.id,
        description="住院", quantity=11, unit_price=80, subtotal=880,
    ))
    db.add(AdminUser(
        username="east_staff",
        password_hash=_pwd_ctx.hash("east-pass-123"),
        role="staff",
        store="东环店",
    ))
    db.commit()
    return {
        "plain_id": plain.id,
        "both_id": both.id,
        "cancelled_id": cancelled.id,
        "cat_id": cat.id,
        "dog_id": dog.id,
        "visit_plain": visit_plain.id,
        "visit_both": visit_both.id,
        "visit_cancel": visit_cancel.id,
        "owner_a": owner_a.id,
        "stay_item": stay_item.id,
    }


def operations_on(payload, day=DAY):
    for bucket in payload["buckets"]:
        if bucket["period_start"] == day:
            return bucket["operations"], bucket["revenue"]
    raise AssertionError(day)


def test_statistics_and_board_and_warning():
    init_db()
    with SessionLocal() as db:
        ids = seed(db)

    with SessionLocal() as db:
        everyone = build_business_summary(
            db, date_from=DAY, date_to=DAY, store="全部", grain="day",
        )
    ops, revenue = operations_on(everyone)
    # 11 + 2（取消的正式单不算占用）+ 3+2 + 1 + 4 + 东环 6。同一病例已有在院单的 5 天不计入。
    assert ops["prescription_hospitalization_count"] == 6
    assert ops["prescription_hospitalization_days"] == 29
    assert ops["hospitalization_admit_count"] == 1
    categories = {row["ref_type"]: row["amount"] for row in revenue["by_category"]}
    assert categories.get("prescription") == 880
    assert "hospitalization" not in categories
    text = str(everyone)
    assert "13800001111" not in text
    assert "演示猫圆圆" not in text

    with SessionLocal() as db:
        heng = build_business_summary(
            db, date_from=DAY, date_to=DAY, store="横岗店", grain="day",
        )
    heng_ops, _heng_revenue = operations_on(heng)
    assert heng_ops["prescription_hospitalization_count"] == 5
    assert heng_ops["prescription_hospitalization_days"] == 23

    with SessionLocal() as edit_db:
        row = edit_db.query(PrescriptionItem).filter(
            PrescriptionItem.prescription_id == ids["plain_id"],
            PrescriptionItem.drug_name == "住院",
        ).one()
        row.quantity_num = 12
        row.subtotal = 960
        edit_db.commit()
    with SessionLocal() as db:
        changed = build_business_summary(
            db, date_from=DAY, date_to=DAY, store="全部", grain="day",
        )
    changed_ops, _changed_revenue = operations_on(changed)
    assert changed_ops["prescription_hospitalization_days"] == 30
    assert changed_ops["prescription_hospitalization_count"] == 6

    client = TestClient(app, base_url="https://testserver")
    login(client, "admin", "rx-hosp-admin")
    admitted = client.get("/admin/inpatient?status=admitted")
    assert admitted.status_code == 200
    assert "住院中" in admitted.text
    assert "处方住院" in admitted.text
    board = client.get("/admin/inpatient?status=rx")
    assert board.status_code == 200
    assert "处方住院" in board.text
    assert "开方日期" in board.text
    assert "演示猫圆圆" in board.text
    assert "12 天" in board.text
    assert "已有住院单" in board.text
    assert "猫住院" not in board.text
    assert "住院部罐头" not in board.text
    assert "护理等级" not in board.text
    assert "入院日期" not in board.text
    empty = client.get("/admin/inpatient?status=rx&q=没有这只演示动物")
    assert "暂无处方住院" in empty.text

    login(client, "east_staff", "east-pass-123")
    east_board = client.get("/admin/inpatient?status=rx")
    assert east_board.status_code == 200
    assert "演示猫东东" in east_board.text
    assert "演示猫圆圆" not in east_board.text
    assert "13800001111" not in east_board.text

    login(client, "admin", "rx-hosp-admin")
    warned = client.get(
        "/api/prescription-hospitalization-check",
        params={"pet_id": ids["dog_id"], "visit_id": ids["visit_both"]},
    )
    body = warned.json()
    assert body["has_existing"] is True
    assert "已有住院单" in body["message"]
    assert "仍可保存" in body["message"]
    assert "演示" not in body["message"]

    admitted_elsewhere = client.get(
        "/api/prescription-hospitalization-check",
        params={"pet_id": ids["dog_id"], "visit_id": ids["visit_plain"]},
    )
    assert admitted_elsewhere.json()["has_existing"] is True

    cancelled_only = client.get(
        "/api/prescription-hospitalization-check",
        params={"pet_id": ids["cat_id"], "visit_id": ids["visit_cancel"]},
    )
    assert cancelled_only.json()["has_existing"] is False

    mobile = client.get(f"/m/visit/{ids['visit_both']}/prescribe")
    assert mobile.status_code == 200
    assert 'id="rx-hosp-warn"' in mobile.text
    unified = client.get(f"/admin/visits/{ids['visit_both']}/unified-order")
    assert unified.status_code == 200
    assert "prescription-hospitalization-check" in unified.text
    page = client.get(f"/admin/prescriptions/create?visit_id={ids['visit_both']}&pet_id={ids['dog_id']}")
    assert page.status_code == 200
    assert 'id="rx-hosp-warn"' in page.text
    before = None
    with SessionLocal() as db:
        before = db.query(Hospitalization).count()
    saved = client.post("/admin/prescriptions/create", data={
        "csrf_token": csrf_from(page.text),
        "visit_id": ids["visit_both"],
        "customer_id": ids["owner_a"],
        "pet_id": ids["dog_id"],
        "prescribed_date": DAY,
        "vet_name": "演示医生",
        "status": "issued",
        "drug_name_0": "住院",
        "item_id_0": str(ids["stay_item"]),
        "quantity_num_0": "2",
        "unit_price_0": "80",
    }, follow_redirects=False)
    assert saved.status_code == 303
    with SessionLocal() as db:
        assert db.query(Hospitalization).count() == before
        created = db.query(Prescription).filter(
            Prescription.visit_id == ids["visit_both"],
            Prescription.id != ids["both_id"],
        ).all()
        assert created
        assert any(
            item.drug_name == "住院" and item.quantity_num == 2
            for presc in created for item in presc.items
        )
        locked_id = created[0].id
        created[0].status = "dispensed"
        db.commit()
    locked_page = client.get(f"/admin/prescriptions/{locked_id}")
    assert locked_page.status_code == 200
    assert 'data-rx-hosp="1"' in locked_page.text
    assert "confirmCopyRxHosp" in locked_page.text
