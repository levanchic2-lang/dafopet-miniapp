"""用虚构档案截电子疫苗本 / 电子驱虫本预览。不连生产库。"""

import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-booklet-shot-")
DB_PATH = Path(TEMP_DIR.name) / "shot.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["UPLOAD_DIR"] = str(Path(TEMP_DIR.name) / "uploads")
os.environ["ADMIN_PASSWORD"] = "booklet-shot"
os.environ["SESSION_SECRET"] = "booklet-shot-session"

from app.database import Base, SessionLocal, engine
import app.main as main_module
from app.models import Customer, DewormingRecord, InventoryItem, Pet, RabiesVaccineRecord, Vaccination

OUT = Path("/opt/cursor/artifacts/health-booklets")
OUT.mkdir(parents=True, exist_ok=True)
PORT = 8766

main_module._acquire_scheduler_lock = lambda: False
Base.metadata.create_all(bind=engine)
db = SessionLocal()
owner = Customer(name="测试主人", phone="13900001111")
db.add(owner)
db.flush()
xiaoman = Pet(
    customer_id=owner.id, name="小满", species="cat", breed="英国短毛猫",
    gender="female", birthday_estimate="2022-04-18", color_pattern="蓝白",
    medical_record_no="DC26050001", microchip_id="", store="东环店",
)
doubao = Pet(
    customer_id=owner.id, name="豆包", species="dog", breed="柴犬",
    gender="male", birthday_estimate="2024-08-01", color_pattern="赤白",
    medical_record_no="DC26050002", microchip_id="CHIP-TEST-001", store="东环店",
)
empty_pet = Pet(
    customer_id=owner.id, name="空空", species="cat", breed="",
    gender="unknown", birthday_estimate="", color_pattern="",
    medical_record_no="", microchip_id="", store="东环店",
)
db.add_all([xiaoman, doubao, empty_pet])
db.flush()
rabies_item = InventoryItem(name="瑞比克", category="vaccine", manufacturer="勃林格", store="东环店")
combo_item = InventoryItem(name="妙三多", category="vaccine", manufacturer="硕腾", store="东环店")
single_item = InventoryItem(name="英特威狂犬", category="vaccine", manufacturer="英特威", store="东环店")
db.add_all([rabies_item, combo_item, single_item])
db.flush()
rabies_reg = RabiesVaccineRecord(
    customer_id=owner.id, pet_id=xiaoman.id, cert_no="深免测20260088",
    vaccine_manufacturer="勃林格", vaccine_batch_no="R260208",
    staff_name="测试医生", clinic_store="东环店",
)
db.add(rabies_reg)
db.flush()


def vacc(**kwargs):
    db.add(Vaccination(customer_id=owner.id, status="active", vet_name="测试医生", **kwargs))


vacc(pet_id=xiaoman.id, vaccine_type="combo_3", vaccine_name="妙三多", dose_number=1,
     vaccinated_date="2024-03-12", next_due_date="2024-04-02", batch_no="M240312",
     inventory_item_id=combo_item.id)
vacc(pet_id=xiaoman.id, vaccine_type="combo_3", vaccine_name="妙三多", dose_number=2,
     vaccinated_date="2024-04-02", next_due_date="2024-04-23", batch_no="M240402",
     inventory_item_id=combo_item.id)
vacc(pet_id=xiaoman.id, vaccine_type="combo_3", vaccine_name="妙三多", dose_number=3,
     vaccinated_date="2024-04-23", next_due_date="2025-04-23", batch_no="M240423",
     inventory_item_id=combo_item.id)
vacc(pet_id=xiaoman.id, vaccine_type="combo_3", vaccine_name="妙三多", dose_number=99,
     vaccinated_date="2025-04-20", next_due_date="2026-04-20", batch_no="M250420",
     inventory_item_id=combo_item.id)
vacc(pet_id=xiaoman.id, vaccine_type="rabies", vaccine_name="瑞比克", dose_number=99,
     vaccinated_date="2026-02-08", next_due_date="2027-02-08", batch_no="R260208",
     inventory_item_id=rabies_item.id, rabies_record_id=rabies_reg.id)
vacc(pet_id=doubao.id, vaccine_type="rabies", vaccine_name="英特威狂犬", dose_number=99,
     vaccinated_date="2026-03-01", next_due_date="2027-03-01", batch_no="INT260301",
     inventory_item_id=single_item.id)


def dew(**kwargs):
    db.add(DewormingRecord(customer_id=owner.id, status="active", vet_name="测试医生", **kwargs))


dew(pet_id=xiaoman.id, deworm_type="external", deworm_date="2026-03-01", product_name="大宠爱",
    dose="1支", next_due_date="2026-04-01", notes="批号：NXA2301")
dew(pet_id=xiaoman.id, deworm_type="external", deworm_date="2026-06-01", product_name="大宠爱",
    dose="1支", next_due_date="2026-07-01", notes="批号：NXA2606")
dew(pet_id=xiaoman.id, deworm_type="external", deworm_date="2026-09-01", product_name="大宠爱",
    dose="1支", next_due_date="2026-10-01", notes="批号：NXA2609")
dew(pet_id=xiaoman.id, deworm_type="internal", deworm_date="2026-10-18", product_name="海乐妙",
    dose="1片", next_due_date="2027-01-18", notes="批号：HLM1018")
dew(pet_id=xiaoman.id, deworm_type="combo", deworm_date="2026-11-08", product_name="爱沃克",
    dose="0.8ml", next_due_date="2027-02-08", notes="批号：AVK1108")
db.commit()
ids = {"customer": owner.id, "xiaoman": xiaoman.id, "doubao": doubao.id, "empty": empty_pet.id}
db.close()

import subprocess
server = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
    cwd=str(ROOT),
    env={**os.environ, "DATABASE_URL": os.environ["DATABASE_URL"]},
    stdout=subprocess.DEVNULL,
    stderr=subprocess.PIPE,
)
try:
    import urllib.request
    for _ in range(40):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/admin/login", timeout=1)
            break
        except Exception:
            time.sleep(0.25)
    else:
        raise SystemExit(server.stderr.read().decode()[-2000:])

    from playwright.sync_api import sync_playwright

    base = f"http://127.0.0.1:{PORT}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path="/usr/bin/google-chrome",
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        context = browser.new_context(viewport={"width": 1440, "height": 1200}, device_scale_factor=2)
        page = context.new_page()
        page.goto(f"{base}/admin/login")
        page.fill('input[name="username"]', "admin")
        page.fill('input[name="password"]', "booklet-shot")
        page.click('button[type="submit"]')
        page.wait_for_load_state("networkidle")

        page.goto(f"{base}/admin/customers/{ids['customer']}?pet_id={ids['xiaoman']}&tab=vaccines")
        page.wait_for_selector("text=预览电子疫苗本")
        page.locator("nav.uk-tabs-main").evaluate("node => node.scrollIntoView({block: 'start'})")
        page.wait_for_timeout(300)
        nav = page.locator("nav.uk-tabs-main").bounding_box()
        page.screenshot(path=str(OUT / "01-customer-entry.png"), clip={
            "x": max(nav["x"] - 12, 0),
            "y": max(nav["y"] - 8, 0),
            "width": min(nav["width"] + 24, 1360),
            "height": 980,
        })

        booklet = context.new_page()
        booklet.set_viewport_size({"width": 980, "height": 1400})

        def shoot(url, name):
            booklet.goto(base + url)
            booklet.wait_for_selector("article.sheet")
            booklet.screenshot(path=str(OUT / name), full_page=True)

        shoot(f"/admin/pets/{ids['xiaoman']}/vaccine-booklet", "02-vaccine-many.png")
        shoot(f"/admin/pets/{ids['doubao']}/vaccine-booklet", "03-vaccine-one.png")
        shoot(f"/admin/pets/{ids['xiaoman']}/deworming-booklet", "04-deworming.png")
        shoot(f"/admin/pets/{ids['empty']}/vaccine-booklet", "05-empty.png")
        browser.close()
finally:
    server.terminate()
    try:
        server.wait(timeout=5)
    except Exception:
        server.kill()
    err = server.stderr.read().decode()[-1500:]
    if err.strip():
        print(err)

print("screenshots", sorted(p.name for p in OUT.iterdir()))
