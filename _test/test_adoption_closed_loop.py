"""领养管理：纸质协议上传建档，小程序不再线上签署。

使用独立 sqlite，不含真实客户信息。
"""

import inspect
import io
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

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

from app.database import SessionLocal, _assert_adoption_schema, _migrate_adoption_tables, init_db
from app.main import app
from app.models import AdminUser, AdoptionAgreementTemplate, AdoptionPet, Customer, Pet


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


def public_client() -> TestClient:
    client = TestClient(app, base_url="https://testserver", follow_redirects=False)
    client.__enter__()
    return client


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


def adopt_paper(client: TestClient, pet_id: int, *, name: str, phone: str, address: str = ""):
    page = client.get(f"/admin/adoption/{pet_id}")
    assert page.status_code == 200
    assert "线下已签协议补录" in page.text or "已签署协议" in page.text
    return client.post(
        f"/admin/adoption/{pet_id}/adopt",
        data={
            "csrf_token": csrf(page.text),
            "adopter_name": name,
            "adopter_phone": phone,
            "adopter_address": address,
        },
        files={"agreement": ("agree.pdf", b"%PDF-1.4 paper-adoption", "application/pdf")},
    )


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
    assert "领养协议模板" not in html
    assert "客户暂时不能在小程序正式签署" not in html
    create_pet(client, name="入口猫", status="paused")
    listed = client.get("/admin/adoption")
    assert listed.status_code == 200
    assert "新增动物" in listed.text
    assert 'href="/admin/adoption/new"' in listed.text
    other = client.get("/admin")
    if other.status_code == 200:
        assert "图像识别结论仅供辅助参考" in other.text
    client.__exit__(None, None, None)


def test_template_entry_hidden_but_data_kept():
    client = login()
    page = client.get("/admin/adoption/template")
    assert page.status_code == 303
    assert page.headers.get("location") == "/admin/adoption"
    db = SessionLocal()
    tpl = db.query(AdoptionAgreementTemplate).first()
    assert tpl is not None
    assert tpl.body_text
    db.close()
    client.__exit__(None, None, None)


def test_paused_hidden_from_public_list_and_online_sign_closed():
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
        "signature": "cG5n",
    })
    assert sign.status_code == 409
    assert "线上签署已关闭" in sign.text
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.status == "paused"
    assert pet.customer_id is None
    db.close()
    client.__exit__(None, None, None)


def test_online_sign_cannot_adopt_or_archive():
    client = login()
    pet_id = create_pet(client, name="线上关闭猫", status="available", images=3)
    public = client.get("/api/adoption")
    assert pet_id in [row["id"] for row in public.json()]
    detail = client.get(f"/api/adoption/{pet_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["sterilized"] == "yes"
    assert body["vaccinated"] == "yes"
    assert body["dewormed"] == "no"
    assert 3 in body["image_indexes"]
    assert body["agreement_ready"] is False
    img3 = client.get(f"/api/adoption/{pet_id}/image/3")
    assert img3.status_code == 200
    assert "adopter_name" not in body
    assert "adopter_phone" not in body

    agreement = client.get("/api/adoption/agreement")
    assert agreement.status_code == 200
    assert agreement.json()["ready"] is False
    assert "线上签署已关闭" in agreement.json()["message"]

    before_customers = SessionLocal().query(Customer).count()
    before_pets = SessionLocal().query(Pet).count()
    send = client.post(f"/api/adoption/{pet_id}/sign/send-code", json={"phone": "13800001003"})
    assert send.status_code == 409
    sign = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人丙",
        "phone": "13800001003",
        "sms_code": "123456",
        "address": "测试路1号",
        "signature": "cG5n",
    })
    assert sign.status_code == 409
    assert "线上签署已关闭" in sign.text

    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.status == "available"
    assert pet.customer_id is None
    assert pet.medical_pet_id is None
    assert db.query(Customer).count() == before_customers
    assert db.query(Pet).count() == before_pets
    db.close()
    client.__exit__(None, None, None)


def test_paper_upload_marks_adopted_and_archives():
    client = login()
    pet_id = create_pet(client, name="纸质猫", status="available")
    resp = adopt_paper(client, pet_id, name="测试领养人丙", phone="13800001003", address="测试路1号")
    assert resp.status_code == 303, resp.text
    assert "已补录为已领养" in unquote(resp.headers.get("location", ""))

    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.status == "adopted"
    assert pet.adoption_channel == "paper"
    assert pet.adoption_agreement_path
    assert Path(pet.adoption_agreement_path).exists()
    assert pet.customer_id
    assert pet.medical_pet_id
    customer = db.get(Customer, pet.customer_id)
    medical = db.get(Pet, pet.medical_pet_id)
    assert customer.phone == "13800001003"
    assert customer.name == "测试领养人丙"
    assert medical.name == "纸质猫"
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

    admin = client.get(f"/admin/adoption/{pet_id}")
    assert admin.status_code == 200
    assert "已领养" in admin.text
    assert "测试领养人丙" in admin.text
    assert "13800001003" in admin.text
    assert "查看补录协议" in admin.text
    viewed = client.get(f"/admin/adoption/{pet_id}/agreement")
    assert viewed.status_code == 200
    client.__exit__(None, None, None)


def test_phone_match_does_not_merge_by_name():
    client = login()
    db = SessionLocal()
    existing = Customer(name="同名路人", phone="13800001005", source="manual")
    other = Customer(name="测试领养人戊", phone="13800001006", source="manual")
    db.add_all([existing, other])
    db.commit()
    existing_id = existing.id
    other_id = other.id
    db.close()

    pet_id = create_pet(client, name="匹配猫", status="available")
    resp = adopt_paper(client, pet_id, name="测试领养人戊", phone="13800001005")
    assert resp.status_code == 303, resp.text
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


def test_paused_media_hidden_from_public_but_admin_can_preview():
    client = login()
    pet_id = create_pet(client, name="隐身媒体猫", status="paused", images=2)
    video = Path(TEMP_DIR.name) / "paused.mp4"
    video.write_bytes(b"fake-video")
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    pet.video_path = str(video)
    db.commit()
    db.close()

    guest = public_client()
    assert guest.get(f"/api/adoption/{pet_id}").status_code == 404
    assert guest.get(f"/api/adoption/{pet_id}/image/1").status_code == 404
    assert guest.get(f"/api/adoption/{pet_id}/image/2").status_code == 404
    assert guest.get(f"/api/adoption/{pet_id}/video").status_code == 404
    guest.__exit__(None, None, None)

    assert client.get(f"/api/adoption/{pet_id}/image/1").status_code == 200
    assert client.get(f"/api/adoption/{pet_id}/video").status_code == 200
    page = client.get(f"/admin/adoption/{pet_id}")
    assert page.status_code == 200
    assert f"/api/adoption/{pet_id}/image/1" in page.text
    client.__exit__(None, None, None)


def test_phone_must_be_mainland_mobile():
    client = login()
    paper_id = create_pet(client, name="补录猫", status="paused")
    page = client.get(f"/admin/adoption/{paper_id}")
    bad_paper = client.post(
        f"/admin/adoption/{paper_id}/adopt",
        data={
            "csrf_token": csrf(page.text),
            "adopter_name": "测试领养人子",
            "adopter_phone": "13800001",
        },
        files={"agreement": ("agree.pdf", b"%PDF-1.4 test", "application/pdf")},
    )
    assert bad_paper.status_code == 303
    assert "手机号" in unquote(bad_paper.headers.get("location", ""))
    db = SessionLocal()
    pet = db.get(AdoptionPet, paper_id)
    assert pet.status == "paused"
    assert pet.customer_id is None
    db.close()
    client.__exit__(None, None, None)


def test_undo_adoption_keeps_records_and_can_republish():
    client = login()
    pet_id = create_pet(client, name="纠错猫", status="available")
    signed = adopt_paper(client, pet_id, name="测试领养人丑", phone="13800001012")
    assert signed.status_code == 303, signed.text
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    customer_id = pet.customer_id
    medical_pet_id = pet.medical_pet_id
    agreement_path = pet.adoption_agreement_path
    agreement_text = pet.signed_agreement_text
    db.close()
    assert customer_id and medical_pet_id and agreement_path

    guest = public_client()
    denied = guest.post(f"/admin/adoption/{pet_id}/undo-adopt", data={"confirm_undo": "yes"})
    assert denied.status_code in {303, 401, 403}
    guest.__exit__(None, None, None)

    page = client.get(f"/admin/adoption/{pet_id}")
    assert "撤销已领养" in page.text
    missing_confirm = client.post(
        f"/admin/adoption/{pet_id}/undo-adopt",
        data={"csrf_token": csrf(page.text)},
    )
    assert missing_confirm.status_code == 303
    db = SessionLocal()
    assert db.get(AdoptionPet, pet_id).status == "adopted"
    db.close()

    undone = client.post(
        f"/admin/adoption/{pet_id}/undo-adopt",
        data={"csrf_token": csrf(page.text), "confirm_undo": "yes"},
    )
    assert undone.status_code == 303
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.status == "paused"
    assert pet.customer_id == customer_id
    assert pet.medical_pet_id == medical_pet_id
    assert pet.adoption_agreement_path == agreement_path
    assert pet.signed_agreement_text == agreement_text
    assert pet.adopter_name == "测试领养人丑"
    assert db.get(Customer, customer_id) is not None
    assert db.get(Pet, medical_pet_id) is not None
    assert Path(agreement_path).exists()
    db.close()

    guest = public_client()
    assert guest.get(f"/api/adoption/{pet_id}").status_code == 404
    assert guest.get(f"/api/adoption/{pet_id}/image/1").status_code == 404
    guest.__exit__(None, None, None)

    page = client.get(f"/admin/adoption/{pet_id}")
    assert "测试领养人丑" in page.text
    assert "查看补录协议" in page.text
    saved = client.post(
        f"/admin/adoption/{pet_id}/edit",
        data={
            "csrf_token": csrf(page.text),
            "name": "纠错猫",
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
            "status": "available",
        },
    )
    assert saved.status_code == 303
    public = client.get("/api/adoption")
    assert pet_id in [row["id"] for row in public.json()]
    client.__exit__(None, None, None)


def test_readopt_reuses_medical_pet_for_new_customer():
    client = login()
    pet_id = create_pet(client, name="再领养猫", status="available")
    first = adopt_paper(client, pet_id, name="测试领养人寅", phone="13800001013")
    assert first.status_code == 303, first.text
    db = SessionLocal()
    adoption = db.get(AdoptionPet, pet_id)
    first_customer_id = adoption.customer_id
    medical_pet_id = adoption.medical_pet_id
    pet_count = db.query(Pet).count()
    db.close()
    assert first_customer_id and medical_pet_id

    page = client.get(f"/admin/adoption/{pet_id}")
    undone = client.post(
        f"/admin/adoption/{pet_id}/undo-adopt",
        data={"csrf_token": csrf(page.text), "confirm_undo": "yes"},
    )
    assert undone.status_code == 303

    second = adopt_paper(client, pet_id, name="测试领养人卯", phone="13800001014")
    assert second.status_code == 303, second.text
    db = SessionLocal()
    adoption = db.get(AdoptionPet, pet_id)
    medical = db.get(Pet, medical_pet_id)
    new_customer = db.get(Customer, adoption.customer_id)
    assert adoption.status == "adopted"
    assert adoption.medical_pet_id == medical_pet_id
    assert db.query(Pet).count() == pet_count
    assert medical is not None
    assert new_customer is not None
    assert new_customer.phone == "13800001014"
    assert medical.customer_id == new_customer.id
    assert medical.customer_id != first_customer_id
    assert db.get(Customer, first_customer_id) is not None
    db.close()
    client.__exit__(None, None, None)


def test_adoption_migration_failure_is_not_swallowed():
    src = inspect.getsource(_migrate_adoption_tables)
    assert "migration skipped" not in src
    assert "except Exception" not in src
    _assert_adoption_schema()
    db = SessionLocal()
    cols = {row[1] for row in db.execute(__import__("sqlalchemy").text("PRAGMA table_info(adoption_pets)")).fetchall()}
    db.close()
    for col in ("customer_id", "medical_pet_id", "signature_path", "image6_path"):
        assert col in cols


if __name__ == "__main__":
    tests = [
        test_add_entry_visible_with_and_without_records,
        test_template_entry_hidden_but_data_kept,
        test_paused_hidden_from_public_list_and_online_sign_closed,
        test_online_sign_cannot_adopt_or_archive,
        test_paper_upload_marks_adopted_and_archives,
        test_phone_match_does_not_merge_by_name,
        test_more_than_two_photos,
        test_paused_media_hidden_from_public_but_admin_can_preview,
        test_phone_must_be_mainland_mobile,
        test_undo_adoption_keeps_records_and_can_republish,
        test_readopt_reuses_medical_pet_for_new_customer,
        test_adoption_migration_failure_is_not_swallowed,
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
