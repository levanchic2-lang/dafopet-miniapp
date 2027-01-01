"""领养管理闭环：新增入口、暂不公开、签署建档、重复签署、草稿协议、多图。

使用独立 sqlite，不含真实客户信息。
"""

import io
import os
import re
import sys
import tempfile
from pathlib import Path

from PIL import Image


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-adoption-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["SESSION_SECRET"] = "adoption-closed-loop-test"
os.environ["SESSION_HTTPS_ONLY"] = "0"

from fastapi.testclient import TestClient
from passlib.hash import bcrypt

from app.database import SessionLocal, init_db
from app.main import app
from app.models import AdminUser, AdoptionAgreementTemplate, AdoptionPet, Customer, Pet
from app.services.adoption import DRAFT_MARK, DRAFT_TEMPLATE_BODY


init_db()


def csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match, f"页面缺少 CSRF token: {html[:500]}"
    return match.group(1)


def login() -> TestClient:
    client = TestClient(app, base_url="https://testserver", follow_redirects=False)
    client.__enter__()
    page = client.get("/admin/login")
    assert page.status_code == 200
    resp = client.post("/admin/login", data={
        "username": "adopt_admin",
        "password": "test123456",
        "csrf_token": csrf(page.text),
    })
    assert resp.status_code == 303, resp.text[:300]
    return client


def jpeg_bytes(color=(80, 90, 100)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), color).save(buf, "JPEG")
    return buf.getvalue()


def png_signature() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (120, 40), (20, 20, 20)).save(buf, "PNG")
    import base64
    return base64.b64encode(buf.getvalue()).decode("ascii")


def create_pet(client: TestClient, *, name: str, status: str = "available", images: int = 1) -> int:
    page = client.get("/admin/adoption/new")
    assert page.status_code == 200
    files = []
    data = {
        "csrf_token": csrf(page.text),
        "name": name,
        "species": "cat",
        "breed": "田园",
        "age_estimate": "2岁",
        "gender": "female",
        "personality": "亲人",
        "health_note": "精神好",
        "requirements": "稳定住所",
        "sterilized": "yes",
        "vaccinated": "yes",
        "dewormed": "no",
        "status": status,
    }
    for n in range(1, images + 1):
        files.append((f"image{n}", (f"p{n}.jpg", jpeg_bytes((40 * n, 80, 90)), "image/jpeg")))
    resp = client.post("/admin/adoption/new", data=data, files=files)
    assert resp.status_code == 303, resp.text[:400]
    db = SessionLocal()
    try:
        pet = db.query(AdoptionPet).filter(AdoptionPet.name == name).order_by(AdoptionPet.id.desc()).first()
        assert pet is not None
        return pet.id
    finally:
        db.close()


def confirm_template(client: TestClient) -> None:
    page = client.get("/admin/adoption/template")
    token = csrf(page.text)
    save = client.post("/admin/adoption/template", data={
        "csrf_token": token,
        "title": "领养协议",
        "body_text": "测试用领养协议正文，仅用于自动化测试，非正式法律文本。",
    })
    assert save.status_code == 303
    page = client.get("/admin/adoption/template")
    confirm = client.post("/admin/adoption/template/confirm", data={"csrf_token": csrf(page.text)})
    assert confirm.status_code == 303
    api = client.get("/api/adoption/agreement")
    assert api.status_code == 200
    assert api.json()["ready"] is True


db = SessionLocal()
db.add(AdminUser(
    username="adopt_admin",
    password_hash=bcrypt.hash("test123456"),
    role="superadmin",
    store="",
    is_active=True,
))
db.commit()
db.close()


def test_add_entry_visible_with_and_without_records():
    client = login()
    empty = client.get("/admin/adoption")
    assert empty.status_code == 200
    html = empty.text
    assert "新增动物" in html
    assert 'href="/admin/adoption/new"' in html
    assert "图像识别结论仅供辅助参考" not in html
    create_pet(client, name="入口猫", status="paused")
    listed = client.get("/admin/adoption")
    assert listed.status_code == 200
    assert "新增动物" in listed.text
    assert 'href="/admin/adoption/new"' in listed.text
    other = client.get("/admin")
    if other.status_code == 200:
        assert "图像识别结论仅供辅助参考" in other.text
    client.__exit__(None, None, None)


def test_paused_hidden_from_public_list_and_cannot_sign():
    client = login()
    pet_id = create_pet(client, name="隐身猫", status="paused")
    public = client.get("/api/adoption")
    assert public.status_code == 200
    ids = [row["id"] for row in public.json()]
    assert pet_id not in ids
    detail = client.get(f"/api/adoption/{pet_id}")
    assert detail.status_code == 404
    sign = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人甲",
        "phone": "13800001001",
        "signature": png_signature(),
    })
    assert sign.status_code in {404, 409}
    client.__exit__(None, None, None)


def test_draft_template_cannot_sign():
    client = login()
    db = SessionLocal()
    tpl = db.query(AdoptionAgreementTemplate).first()
    tpl.body_text = DRAFT_TEMPLATE_BODY
    tpl.status = "draft"
    db.commit()
    db.close()
    pet_id = create_pet(client, name="草稿猫", status="available")
    agreement = client.get("/api/adoption/agreement")
    assert agreement.json()["ready"] is False
    assert DRAFT_MARK in agreement.json()["body_text"]
    sign = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人乙",
        "phone": "13800001002",
        "address": "测试地址",
        "signature": png_signature(),
    })
    assert sign.status_code == 409
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.status == "available"
    db.close()
    client.__exit__(None, None, None)


def test_sign_success_archives_customer_and_blocks_repeat():
    client = login()
    confirm_template(client)
    pet_id = create_pet(client, name="闭环猫", status="available", images=3)
    public = client.get("/api/adoption")
    assert pet_id in [row["id"] for row in public.json()]
    detail = client.get(f"/api/adoption/{pet_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["sterilized"] == "yes"
    assert body["vaccinated"] == "yes"
    assert body["dewormed"] == "no"
    assert 3 in body["image_indexes"]
    img3 = client.get(f"/api/adoption/{pet_id}/image/3")
    assert img3.status_code == 200
    assert "adopter_name" not in body
    assert "adopter_phone" not in body

    first = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人丙",
        "phone": "13800001003",
        "address": "测试路1号",
        "signature": png_signature(),
    })
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "adopted"

    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.status == "adopted"
    assert pet.customer_id
    assert pet.medical_pet_id
    customer = db.get(Customer, pet.customer_id)
    medical = db.get(Pet, pet.medical_pet_id)
    assert customer.phone == "13800001003"
    assert customer.name == "测试领养人丙"
    assert medical.name == "闭环猫"
    assert medical.customer_id == customer.id
    assert medical.is_neutered is True
    db.close()

    adopted_detail = client.get(f"/api/adoption/{pet_id}")
    assert adopted_detail.status_code == 200
    assert adopted_detail.json()["status"] == "adopted"
    assert adopted_detail.json()["status_zh"] == "已领养"
    assert "测试领养人丙" not in adopted_detail.text
    assert "13800001003" not in adopted_detail.text
    public_after = client.get("/api/adoption")
    assert pet_id not in [row["id"] for row in public_after.json()]

    second = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人丁",
        "phone": "13800001004",
        "signature": png_signature(),
    })
    assert second.status_code == 409
    assert "已被领养" in second.text

    admin = client.get(f"/admin/adoption/{pet_id}")
    assert admin.status_code == 200
    assert "已领养" in admin.text
    assert "测试领养人丙" in admin.text
    assert "13800001003" in admin.text
    client.__exit__(None, None, None)


def test_phone_match_does_not_merge_by_name():
    client = login()
    confirm_template(client)
    db = SessionLocal()
    existing = Customer(name="同名路人", phone="13800001005", source="manual")
    other = Customer(name="测试领养人戊", phone="13800001006", source="manual")
    db.add_all([existing, other])
    db.commit()
    existing_id = existing.id
    other_id = other.id
    db.close()

    pet_id = create_pet(client, name="匹配猫", status="available")
    resp = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人戊",
        "phone": "13800001005",
        "signature": png_signature(),
    })
    assert resp.status_code == 200, resp.text
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.customer_id == existing_id
    assert pet.customer_id != other_id
    db.close()
    client.__exit__(None, None, None)


def test_more_than_two_photos():
    client = login()
    pet_id = create_pet(client, name="六图猫", status="available", images=4)
    detail = client.get(f"/api/adoption/{pet_id}")
    assert detail.status_code == 200
    assert detail.json()["image_count"] == 4
    for n in range(1, 5):
        img = client.get(f"/api/adoption/{pet_id}/image/{n}")
        assert img.status_code == 200, n
    client.__exit__(None, None, None)


if __name__ == "__main__":
    tests = [
        test_add_entry_visible_with_and_without_records,
        test_paused_hidden_from_public_list_and_cannot_sign,
        test_draft_template_cannot_sign,
        test_sign_success_archives_customer_and_blocks_repeat,
        test_phone_match_does_not_merge_by_name,
        test_more_than_two_photos,
    ]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"  ✓ {fn.__name__}")
        except Exception as exc:
            failed += 1
            print(f"  ✗ {fn.__name__}: {type(exc).__name__}: {exc}")
    sys.exit(1 if failed else 0)
