"""病历页、材料包页、待办和客户页把挂号单标成「挂号单」。"""

import json
import os
import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DB_PATH = Path(os.environ.get(
    "INSURANCE_REG_DISPLAY_TEST_DB",
    str(ROOT / "_test" / "insurance_registration_display.db"),
))
if DB_PATH.exists():
    DB_PATH.unlink()
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["ADMIN_PASSWORD"] = "insurance-reg-display"
os.environ["SESSION_SECRET"] = "insurance-reg-display-secret"

from fastapi.testclient import TestClient

from app.database import Base, SessionLocal, engine
from app.main import app
from app.models import Customer, InsuranceMaterialShare, InsuranceMaterialSnapshot, Invoice, Pet, Visit, WalkInRegistration


Base.metadata.create_all(bind=engine)
db = SessionLocal()
customer = Customer(name="挂号材料客户", phone="13900005555")
plain_customer = Customer(name="普通材料客户", phone="13900006666")
db.add_all([customer, plain_customer])
db.flush()
pet = Pet(customer_id=customer.id, name="挂号猫", species="cat", store="横岗店")
plain_pet = Pet(customer_id=plain_customer.id, name="普通猫", species="cat", store="横岗店")
db.add_all([pet, plain_pet])
db.flush()
visit = Visit(
    customer_id=customer.id,
    pet_id=pet.id,
    visit_date="2026-10-05",
    store="横岗店",
    status="closed",
    insurance_claim_needed=True,
)
plain_visit = Visit(
    customer_id=plain_customer.id,
    pet_id=plain_pet.id,
    visit_date="2026-10-06",
    store="横岗店",
    status="closed",
    insurance_claim_needed=True,
)
old_customer = Customer(name="旧包客户", phone="13900007777")
db.add(old_customer)
db.flush()
old_pet = Pet(customer_id=old_customer.id, name="旧包猫", species="cat", store="横岗店")
db.add(old_pet)
db.flush()
old_visit = Visit(
    customer_id=old_customer.id,
    pet_id=old_pet.id,
    visit_date="2026-10-07",
    store="横岗店",
    status="closed",
    insurance_claim_needed=True,
)
db.add_all([visit, plain_visit, old_visit])
db.flush()
share = InsuranceMaterialShare(
    token="registration-pack-display-token",
    customer_id=customer.id,
    pet_id=pet.id,
    visit_id=visit.id,
    title="含挂号单的材料包",
    status="active",
    generation_status="completed",
    store="横岗店",
)
plain_share = InsuranceMaterialShare(
    token="plain-pack-display-token",
    customer_id=plain_customer.id,
    pet_id=plain_pet.id,
    visit_id=plain_visit.id,
    title="普通收费材料包",
    status="active",
    generation_status="completed",
    store="横岗店",
)
db.add_all([share, plain_share])
db.flush()
db.add(InsuranceMaterialSnapshot(
    share_id=share.id,
    version=1,
    manifest_json=json.dumps([
        {"kind": "medical_record", "label": "病历（含 SOAP、处方、检查概要）", "filename": "病历.pdf", "path": "病历.pdf", "size": 12},
        {"kind": "registration_invoice", "label": "挂号单 REG-1", "filename": "挂号单_REG-1.pdf", "path": "挂号单_REG-1.pdf", "size": 20},
        {
            "kind": "registration_invoice_image",
            "label": "挂号单 REG-1 · 第 1 页（图片版）",
            "filename": "挂号单_REG-1_第01页.jpg",
            "path": "图片版/挂号单_REG-1_第01页.jpg",
            "size": 8,
        },
        {"kind": "invoice", "label": "收费单 DIRECT-1", "filename": "收费单_DIRECT-1.pdf", "path": "收费单_DIRECT-1.pdf", "size": 18},
    ], ensure_ascii=False),
    zip_path="registration.zip",
    file_count=4,
))
db.add(InsuranceMaterialSnapshot(
    share_id=plain_share.id,
    version=1,
    manifest_json=json.dumps([
        {"kind": "invoice", "label": "收费单 PLAIN-1", "filename": "收费单_PLAIN-1.pdf", "path": "收费单_PLAIN-1.pdf", "size": 18},
    ], ensure_ascii=False),
    zip_path="plain.zip",
    file_count=1,
))
old_share = InsuranceMaterialShare(
    token="old-pack-display-token",
    customer_id=old_customer.id,
    pet_id=old_pet.id,
    visit_id=old_visit.id,
    title="重新生成前的材料包",
    status="active",
    generation_status="completed",
    store="横岗店",
)
db.add(old_share)
db.flush()
old_invoice = Invoice(
    invoice_no="OLD-REG",
    customer_id=old_customer.id,
    pet_id=old_pet.id,
    visit_id=None,
    invoice_date="2026-10-07",
    subtotal=10,
    total_amount=10,
    payment_status="paid",
)
db.add(old_invoice)
db.flush()
db.add(WalkInRegistration(
    customer_id=old_customer.id,
    pet_id=old_pet.id,
    store="横岗店",
    biz_date="2026-10-07",
    kind="normal",
    fee_amount=10,
    status="converted",
    visit_id=old_visit.id,
    invoice_id=old_invoice.id,
))
db.add(InsuranceMaterialSnapshot(
    share_id=old_share.id,
    version=1,
    manifest_json=json.dumps([
        {"kind": "medical_record", "label": "病历（含 SOAP、处方、检查概要）", "filename": "病历.pdf", "path": "病历.pdf", "size": 12},
    ], ensure_ascii=False),
    zip_path="old.zip",
    file_count=1,
))
db.commit()
visit_id = visit.id
share_id = share.id
plain_visit_id = plain_visit.id
old_visit_id = old_visit.id
db.close()

client = TestClient(app, base_url="https://testserver", follow_redirects=False)
login_page = client.get("/admin/login")
csrf = re.search(r'name="csrf_token" value="([^"]+)"', login_page.text).group(1)
login = client.post("/admin/login", data={
    "username": "admin", "password": "insurance-reg-display", "csrf_token": csrf,
})
assert login.status_code == 303

visit_page = client.get(f"/admin/visits/{visit_id}")
assert visit_page.status_code == 200, visit_page.text[:500]
assert "挂号单 REG-1" in visit_page.text
assert "最新材料" in visit_page.text
plain_visit_page = client.get(f"/admin/visits/{plain_visit_id}")
assert plain_visit_page.status_code == 200
assert "挂号单" not in plain_visit_page.text

detail = client.get(f"/admin/insurance-materials/{share_id}")
assert detail.status_code == 200, detail.text[:500]
assert "最新版本文件" in detail.text
assert "挂号单 REG-1" in detail.text
assert detail.text.count("挂号单") >= 2

worklist = client.get("/admin/insurance-materials?status=completed")
assert worklist.status_code == 200, worklist.text[:500]
assert worklist.text.count("含挂号单") == 1
assert worklist.text.count("重新生成后附挂号单") == 1
assert "挂号材料客户" in worklist.text
assert "普通材料客户" in worklist.text
assert "旧包客户" in worklist.text

old_visit_page = client.get(f"/admin/visits/{old_visit_id}")
assert old_visit_page.status_code == 200, old_visit_page.text[:500]
assert "最新材料包尚未包含挂号单" in old_visit_page.text
assert "挂号单" in old_visit_page.text

public = client.get("/insurance-materials/registration-pack-display-token")
assert public.status_code == 200, public.text[:500]
assert "挂号单 REG-1" in public.text
assert "挂号单 REG-1 · 第 1 页（图片版）" in public.text
assert "收费单 DIRECT-1" in public.text
plain_public = client.get("/insurance-materials/plain-pack-display-token")
assert plain_public.status_code == 200
assert "挂号单" not in plain_public.text
assert "收费单 PLAIN-1" in plain_public.text

print("PASS: 病历页、材料包、待办和客户页能看出挂号单已进包")
