"""员工小程序统一对话：点选锁定后才可办理，确认前不落库。"""

import os
import sys
import json
import subprocess
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-staff-agent-")
DB_PATH = Path(TEMP_DIR.name) / "staff-agent.db"
UPLOAD_DIR = Path(TEMP_DIR.name) / "uploads"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["UPLOAD_DIR"] = str(UPLOAD_DIR)
os.environ["DEEPSEEK_API_KEY"] = ""
os.environ["OPENAI_API_KEY"] = ""
os.environ["OPENAI_BASE_URL"] = ""
os.environ["CLINICAL_SPEECH_API_KEY"] = ""
os.environ["ADMIN_PASSWORD"] = "staff-agent-test"
os.environ["SESSION_SECRET"] = "staff-agent-secret"

from fastapi.testclient import TestClient
from passlib.hash import bcrypt

from app.config import settings
from app.database import Base, SessionLocal, _try_sqlite_migrations, engine
from app.main import app
from app.models import (
    AdminUser, AnesthesiaMonitorSheet, AnesthesiaOrder, Appointment, AuditLog, Customer,
    DewormingRecord, ExamOrder, GroomingOrder, InventoryItem, InventoryTransaction, Invoice,
    InvoiceItem, NarcoticsLedger, Payment, Pet, Prescription, PrescriptionItem, SalesOrder, Staff,
    StaffAgentMessage, StaffAgentSession, UnifiedOrderBatch, Vaccination, Visit,
)
from app.services.staff_agent import (
    _plain, confirmed_summary, controlled_drug_match, is_confirmation_only, ready_chat_line,
)
from app.time_utils import beijing_today


settings.database_url = f"sqlite:///{DB_PATH.as_posix()}"
settings.upload_dir = str(UPLOAD_DIR)
settings.deepseek_api_key = ""
settings.openai_api_key = ""
settings.openai_base_url = ""
settings.clinical_speech_api_key = ""
settings.clinical_speech_provider = "openai"
settings.wecom_agent_model = ""
assert DB_PATH.as_posix() in settings.database_url


@asynccontextmanager
async def _quiet_lifespan(_app):
    yield


app.router.lifespan_context = _quiet_lifespan
Base.metadata.create_all(bind=engine)
_try_sqlite_migrations()

TODAY = beijing_today().isoformat()
PHONE = "13900001111"


def _counts(db):
    return {
        "visits": db.query(Visit).count(),
        "prescriptions": db.query(Prescription).count(),
        "invoices": db.query(Invoice).count(),
        "transactions": db.query(InventoryTransaction).count(),
        "grooming": db.query(GroomingOrder).count(),
        "sales": db.query(SalesOrder).count(),
        "anesthesia": db.query(AnesthesiaOrder).count(),
        "monitors": db.query(AnesthesiaMonitorSheet).count(),
        "vaccines": db.query(Vaccination).count(),
        "deworm": db.query(DewormingRecord).count(),
        "ledgers": db.query(NarcoticsLedger).count(),
    }


class StaffAgentDraftTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db = SessionLocal()
        try:
            doctor = AdminUser(
                username="agent_doctor", password_hash=bcrypt.hash("test123456"),
                role="staff", store="横岗店", display_name="横岗医生",
                mobile_role="doctor", is_active=True,
            )
            nurse = AdminUser(
                username="agent_nurse", password_hash=bcrypt.hash("test123456"),
                role="staff", store="横岗店", display_name="横岗助理",
                mobile_role="nurse", is_active=True,
            )
            other = AdminUser(
                username="agent_other", password_hash=bcrypt.hash("test123456"),
                role="staff", store="东环店", display_name="东环医生",
                mobile_role="doctor", is_active=True,
            )
            boss = AdminUser(
                username="agent_boss", password_hash=bcrypt.hash("test123456"),
                role="superadmin", store="", display_name="院长",
                mobile_role="auto", is_active=True,
            )
            customer = Customer(name="横岗客户", phone=PHONE)
            twin = Customer(name="另一客户", phone="13700001111")
            other_customer = Customer(name="东环客户", phone="13900002222")
            db.add_all([doctor, nurse, other, boss, customer, twin, other_customer])
            db.flush()
            pet = Pet(customer_id=customer.id, name="豆豆", species="dog", breed="柯基", gender="male", store="横岗店")
            bare = Pet(customer_id=customer.id, name="小黑", species="cat", breed="狸花", store="横岗店")
            single = Pet(customer_id=customer.id, name="小白", species="cat", breed="英短", store="横岗店")
            twin_pet = Pet(customer_id=twin.id, name="旺财", species="dog", breed="柴犬", store="横岗店")
            other_pet = Pet(customer_id=other_customer.id, name="东环猫", species="cat", store="东环店")
            db.add_all([pet, bare, single, twin_pet, other_pet])
            db.flush()
            main_visit = Visit(
                customer_id=customer.id, pet_id=pet.id, visit_date=TODAY, store="横岗店",
                status="open", chief_complaint="原主诉", physical_exam="原体检",
                diagnosis="", treatment_plan="", notes="", vet_name="横岗医生",
            )
            edge_visit = Visit(
                customer_id=customer.id, pet_id=pet.id, visit_date=TODAY, store="横岗店",
                status="open", chief_complaint="边缘主诉",
            )
            closed_visit = Visit(
                customer_id=customer.id, pet_id=pet.id, visit_date=TODAY, store="横岗店",
                status="closed", chief_complaint="已结束",
            )
            bare_closed = Visit(
                customer_id=customer.id, pet_id=bare.id, visit_date=TODAY, store="横岗店",
                status="closed", chief_complaint="小黑旧病历",
            )
            single_visit = Visit(
                customer_id=customer.id, pet_id=single.id, visit_date=TODAY, store="横岗店",
                status="open", chief_complaint="小白原主诉", physical_exam="小白原体检",
                diagnosis="小白原诊断", treatment_plan="小白原医嘱", notes="小白原备注",
                vet_name="横岗医生", visit_type="outpatient",
            )
            other_visit = Visit(
                customer_id=other_customer.id, pet_id=other_pet.id, visit_date=TODAY,
                store="东环店", status="open",
            )
            db.add_all([main_visit, edge_visit, closed_visit, bare_closed, single_visit, other_visit])
            db.add_all([
                Staff(name="横岗医生", store="横岗店", position="医生", status="active"),
                Staff(name="横岗美容", store="横岗店", position="美容师", status="active"),
            ])
            safe = InventoryItem(
                name="阿莫西林片", category="medication", is_controlled=False, is_service=False,
                unit="片", stock_qty=8, sell_price=3, store="横岗店", is_active=True,
            )
            controlled = InventoryItem(
                name="地西泮注射液", category="medication", is_controlled=True, is_service=False,
                aliases=json.dumps(["安定"], ensure_ascii=False),
                unit="支", stock_qty=3, sell_price=12, store="横岗店", is_active=True,
            )
            bath = InventoryItem(
                name="基础洗澡", category="grooming", is_service=True, is_controlled=False,
                unit="次", stock_qty=0, sell_price=80, store="横岗店", is_active=True,
            )
            spray = InventoryItem(
                name="美容喷雾", category="grooming", is_service=False, is_controlled=False,
                unit="瓶", stock_qty=5, sell_price=20, store="横岗店", is_active=True,
            )
            food = InventoryItem(
                name="猫罐头", category="product", is_service=False, is_controlled=False,
                unit="罐", stock_qty=10, sell_price=15, store="横岗店", is_active=True,
            )
            vaccine = InventoryItem(
                name="猫三联", category="vaccine", is_service=False, is_controlled=False,
                unit="支", stock_qty=6, sell_price=90, store="横岗店", is_active=True,
            )
            deworm = InventoryItem(
                name="体外驱虫", category="antiparasitic", is_service=False, is_controlled=False,
                unit="支", stock_qty=9, sell_price=40, store="横岗店", is_active=True,
            )
            saline = InventoryItem(
                name="生理盐水", category="product", is_service=False, is_controlled=False,
                single_use_pack=True, unit2_ratio=10, unit="ml",
                stock_qty=100, sell_price=10, store="横岗店", is_active=True,
            )
            cbc = InventoryItem(
                name="血常规", category="lab", order_type="exam", is_service=True, is_controlled=False,
                aliases=json.dumps(["血常规检查"], ensure_ascii=False),
                unit="次", stock_qty=0, sell_price=80, store="横岗店", is_active=True,
            )
            cbc_rush = InventoryItem(
                name="血常规加急", category="lab", order_type="exam", is_service=True, is_controlled=False,
                unit="次", stock_qty=0, sell_price=90, store="横岗店", is_active=True,
            )
            biochem = InventoryItem(
                name="生化", category="lab", order_type="exam", is_service=True, is_controlled=False,
                unit="次", stock_qty=0, sell_price=120, store="横岗店", is_active=True,
            )
            xray = InventoryItem(
                name="X光片", category="imaging", order_type="exam", is_service=False, is_controlled=False,
                unit="张", stock_qty=4, sell_price=100, store="横岗店", is_active=True,
            )
            fecal = InventoryItem(
                name="粪检", category="lab", order_type="manual", is_service=True, is_controlled=False,
                unit="次", stock_qty=0, sell_price=30, store="横岗店", is_active=True,
            )
            contrast = InventoryItem(
                name="管控造影", category="imaging", order_type="exam", is_service=False, is_controlled=True,
                unit="次", stock_qty=2, sell_price=200, store="横岗店", is_active=True,
            )
            db.add_all([
                safe, controlled, bath, spray, food, vaccine, deworm, saline,
                cbc, cbc_rush, biochem, xray, fecal, contrast,
            ])
            db.commit()
            cls.customer_id = customer.id
            cls.twin_id = twin.id
            cls.other_customer_id = other_customer.id
            cls.other_pet_id = other_pet.id
            cls.other_visit_id = other_visit.id
            cls.pet_id = pet.id
            cls.bare_id = bare.id
            cls.single_id = single.id
            cls.main_visit_id = main_visit.id
            cls.edge_visit_id = edge_visit.id
            cls.closed_visit_id = closed_visit.id
            cls.bare_closed_id = bare_closed.id
            cls.single_visit_id = single_visit.id
            cls.safe_item_id = safe.id
            cls.controlled_item_id = controlled.id
            cls.spray_id = spray.id
            cls.food_id = food.id
            cls.vaccine_id = vaccine.id
            cls.deworm_id = deworm.id
            cls.saline_id = saline.id
            cls.cbc_id = cbc.id
            cls.cbc_rush_id = cbc_rush.id
            cls.biochem_id = biochem.id
            cls.xray_id = xray.id
            cls.fecal_id = fecal.id
            cls.contrast_id = contrast.id
        finally:
            db.close()
        import app.main as main_module
        main_module.wechat_code2session = lambda code: {"openid": f"openid-{code}"}
        cls.client = TestClient(app)
        cls.client.__enter__()
        cls.doctor = cls._login("agent_doctor", "doc")
        cls.nurse = cls._login("agent_nurse", "nurse")
        cls.other = cls._login("agent_other", "other")
        cls.boss = cls._login("agent_boss", "boss")

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def setUp(self):
        self.client.post("/api/staff-miniapp/agent/unlock", headers=self.doctor)
        self.client.post("/api/staff-miniapp/agent/unlock", headers=self.nurse)
        self.client.post("/api/staff-miniapp/agent/unlock", headers=self.other)

    @classmethod
    def _login(cls, username, code):
        res = cls.client.post("/api/staff-miniapp/login", json={
            "username": username, "password": "test123456", "code": code,
        })
        assert res.status_code == 200, res.text
        return {"Authorization": f"Bearer {res.json()['token']}"}

    def _lock(self, customer_id, pet_id, headers=None):
        return self.client.post("/api/staff-miniapp/agent/lock", json={
            "customer_id": customer_id, "pet_id": pet_id,
        }, headers=headers or self.doctor)

    def _pending(self, body, kind):
        return [
            row for row in body["messages"]
            if row.get("proposal") and row["proposal"]["kind"] == kind and row["proposal"]["status"] == "pending"
        ]

    def _draft(self, text, payload, headers=None):
        captured = {}

        async def fake_generate(**kwargs):
            captured["messages"] = kwargs["messages"]
            return (payload, "{}", "")

        def fake_client():
            return object(), "test-model", "test", False

        with patch("app.services.report_llm.report_llm_configured", return_value=True), \
             patch("app.services.report_llm.report_text_client_model", side_effect=fake_client), \
             patch("app.services.report_llm.generate_json_object", side_effect=fake_generate):
            res = self.client.post(
                "/api/staff-miniapp/agent/messages", json={"text": text},
                headers=headers or self.doctor,
            )
        res.captured = captured
        return res

    def _confirm(self, message_id, body, headers=None):
        return self.client.post(
            f"/api/staff-miniapp/agent/proposals/{message_id}/confirm",
            json=body, headers=headers or self.doctor,
        )

    def test_confirmation_phrase_and_alias_match(self):
        self.assertTrue(is_confirmation_only("确认"))
        self.assertFalse(is_confirmation_only("确认主诉是咳嗽"))
        db = SessionLocal()
        try:
            self.assertEqual(controlled_drug_match(db, "地西泮"), "地西泮注射液")
            self.assertEqual(controlled_drug_match(db, "安定"), "地西泮注射液")
            self.assertIsNone(controlled_drug_match(db, "阿莫西林"))
        finally:
            db.close()

    def test_search_lists_candidates_and_does_not_lock_or_write(self):
        db = SessionLocal()
        try:
            before = _counts(db)
            stock = float(db.get(InventoryItem, self.food_id).stock_qty)
        finally:
            db.close()
        many = self.client.post("/api/staff-miniapp/agent/messages", json={"text": "尾号1111"}, headers=self.doctor)
        self.assertEqual(many.status_code, 200, many.text)
        body = many.json()
        self.assertFalse(body["locked"])
        self.assertFalse(body["wrote"])
        names = {row["customer_name"] for row in body["candidates"]}
        self.assertEqual(names, {"横岗客户", "另一客户"})
        blob = json.dumps(body, ensure_ascii=False)
        self.assertNotIn(PHONE, blob)
        self.assertNotIn('"phone":', blob)
        self.assertIn("phone_masked", blob)
        one = self.client.post("/api/staff-miniapp/agent/messages", json={"text": "柯基"}, headers=self.doctor)
        self.assertEqual(one.status_code, 200, one.text)
        self.assertFalse(one.json()["locked"])
        self.assertEqual(len(one.json()["candidates"]), 1)
        self.assertEqual(one.json()["candidates"][0]["pets"][0]["name"], "豆豆")
        missing = self.client.post("/api/staff-miniapp/agent/messages", json={"text": "不存在的龙猫"}, headers=self.doctor)
        self.assertEqual(missing.json()["candidates"], [])
        self.assertIn("不会新建客户", missing.json()["reply"])
        other = self.client.post("/api/staff-miniapp/agent/messages", json={"text": "豆豆"}, headers=self.other)
        self.assertEqual(other.status_code, 200, other.text)
        self.assertEqual(other.json()["candidates"], [])
        denied = self.client.post("/api/staff-miniapp/agent/lock", json={
            "customer_id": self.customer_id, "pet_id": self.pet_id,
        }, headers=self.other)
        self.assertEqual(denied.status_code, 403, denied.text)
        boss = self.client.post("/api/staff-miniapp/agent/messages", json={"text": "东环猫"}, headers=self.boss)
        self.assertEqual(len(boss.json()["candidates"]), 1)
        db = SessionLocal()
        try:
            self.assertEqual(_counts(db), before)
            self.assertEqual(db.get(InventoryItem, self.food_id).stock_qty, stock)
            self.assertEqual(db.query(Customer).count(), 3)
        finally:
            db.close()

    def test_unlocked_cannot_write_and_closed_visit_is_not_used(self):
        db = SessionLocal()
        try:
            before = _counts(db)
            closed_text = db.get(Visit, self.closed_visit_id).chief_complaint
        finally:
            db.close()
        unlocked = self.client.post("/api/staff-miniapp/agent/proposals/999999/confirm", json={}, headers=self.doctor)
        self.assertEqual(unlocked.status_code, 400, unlocked.text)
        self.assertIn("锁定", unlocked.json()["detail"])
        closed = self.client.get(f"/api/staff-miniapp/agent?visit_id={self.closed_visit_id}", headers=self.doctor)
        self.assertEqual(closed.status_code, 200, closed.text)
        self.assertFalse(closed.json()["locked"])
        self.assertIn("已结束", closed.json()["notice"])
        focus = self.client.get(f"/api/staff-miniapp/agent?customer_id={self.customer_id}", headers=self.doctor)
        self.assertFalse(focus.json()["locked"])
        self.assertEqual(focus.json()["focus"]["customer_name"], "横岗客户")
        self.assertNotIn(PHONE, json.dumps(focus.json(), ensure_ascii=False))
        db = SessionLocal()
        try:
            self.assertEqual(_counts(db), before)
            self.assertEqual(db.get(Visit, self.closed_visit_id).chief_complaint, closed_text)
        finally:
            db.close()

    def test_visit_fields_require_choice_then_write_or_create(self):
        locked = self._lock(self.customer_id, self.pet_id)
        self.assertTrue(locked.json()["locked"])
        drafted = self._draft("咳嗽两天，诊断上呼吸道感染，医嘱对症", {
            "reply": "已整理病历。",
            "drafts": [{
                "kind": "visit_chart",
                "chief_complaint": "咳嗽两天",
                "physical_exam": "体温 38.6",
                "diagnosis": "疑似上呼吸道感染",
                "treatment_plan": "对症处理",
                "notes": "今晚观察食欲",
            }],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        self.assertNotIn(PHONE, json.dumps(drafted.captured["messages"], ensure_ascii=False))
        card = self._pending(drafted.json(), "visit_chart")[0]
        self.assertGreaterEqual(len(card["proposal"]["choices"]), 2)
        self.assertFalse(card["proposal"]["create_new"])
        self.assertEqual(card["proposal"]["fields"]["visit_type"], "门诊")
        self.assertEqual(card["proposal"]["confirm_label"], "确认写入病历")
        db = SessionLocal()
        try:
            before_main = db.get(Visit, self.main_visit_id).chief_complaint
            before_count = db.query(Visit).filter(Visit.pet_id == self.pet_id).count()
        finally:
            db.close()
        missing_choice = self._confirm(card["id"], {"fields": card["proposal"]["fields"], "visit_id": 0})
        self.assertEqual(missing_choice.status_code, 400, missing_choice.text)
        self.assertIn("回复病历号", missing_choice.json()["detail"])
        fields = dict(card["proposal"]["fields"])
        fields["chief_complaint"] = "咳嗽两天，夜间加重"
        fields["diagnosis"] = "疑似上呼吸道感染"
        fields["treatment_plan"] = "对症，今晚复查食欲"
        saved = self._confirm(card["id"], {"fields": fields, "visit_id": self.main_visit_id})
        self.assertEqual(saved.status_code, 200, saved.text)
        db = SessionLocal()
        try:
            row = db.get(Visit, self.main_visit_id)
            self.assertEqual(row.chief_complaint, "咳嗽两天，夜间加重")
            self.assertEqual(row.diagnosis, "疑似上呼吸道感染")
            self.assertEqual(row.treatment_plan, "对症，今晚复查食欲")
            self.assertEqual(row.physical_exam, "体温 38.6")
            self.assertEqual(row.status, "open")
            self.assertEqual(db.get(Visit, self.edge_visit_id).chief_complaint, "边缘主诉")
            self.assertEqual(db.get(Visit, self.closed_visit_id).chief_complaint, "已结束")
            self.assertEqual(db.query(Visit).filter(Visit.pet_id == self.pet_id).count(), before_count)
            self.assertNotEqual(before_main, row.chief_complaint)
        finally:
            db.close()

        self.client.post("/api/staff-miniapp/agent/unlock", headers=self.doctor)
        self._lock(self.customer_id, self.bare_id)
        created = self._draft("小黑没有病历，主诉呕吐，诊断急性胃肠炎，医嘱禁食", {
            "reply": "需要新建。",
            "drafts": [{
                "kind": "visit_chart",
                "chief_complaint": "呕吐一天",
                "diagnosis": "急性胃肠炎",
                "treatment_plan": "禁食观察",
                "notes": "补液待定",
            }],
        })
        self.assertEqual(created.status_code, 200, created.text)
        new_card = self._pending(created.json(), "visit_chart")[0]
        self.assertTrue(new_card["proposal"]["create_new"])
        self.assertIn("新建", new_card["proposal"]["effect"])
        self.assertEqual(new_card["proposal"]["fields"]["visit_type"], "门诊")
        self.assertEqual(
            next(row["label"] for row in new_card["proposal"]["field_specs"] if row["key"] == "visit_type"),
            "病历类型",
        )
        self.assertEqual(new_card["proposal"]["confirm_label"], "确认新建门诊病历")
        self.assertNotIn("outpatient", new_card["proposal"]["fields"].values())
        db = SessionLocal()
        try:
            before_closed = db.get(Visit, self.bare_closed_id).chief_complaint
            before_visits = db.query(Visit).filter(Visit.pet_id == self.bare_id).count()
        finally:
            db.close()
        opened = self._confirm(new_card["id"], {"fields": new_card["proposal"]["fields"]})
        self.assertEqual(opened.status_code, 200, opened.text)
        self.assertTrue(opened.json()["created_visit"])
        db = SessionLocal()
        try:
            self.assertEqual(db.get(Visit, self.bare_closed_id).chief_complaint, before_closed)
            rows = db.query(Visit).filter(Visit.pet_id == self.bare_id, Visit.status != "closed").all()
            self.assertEqual(len(rows), 1)
            self.assertEqual(db.query(Visit).filter(Visit.pet_id == self.bare_id).count(), before_visits + 1)
            self.assertEqual(rows[0].chief_complaint, "呕吐一天")
            self.assertEqual(rows[0].diagnosis, "急性胃肠炎")
            self.assertEqual(rows[0].treatment_plan, "禁食观察")
            self.assertEqual(rows[0].visit_type, "outpatient")
            self.assertEqual(rows[0].vet_name, "横岗医生")
            self.assertEqual(rows[0].visit_date, TODAY)
            self.assertEqual(rows[0].store, "横岗店")
        finally:
            db.close()

    def test_prescription_stays_draft_without_stock_or_invoice(self):
        self._lock(self.customer_id, self.single_id)
        db = SessionLocal()
        try:
            before = _counts(db)
            stock = float(db.get(InventoryItem, self.safe_item_id).stock_qty)
            controlled_stock = float(db.get(InventoryItem, self.controlled_item_id).stock_qty)
        finally:
            db.close()
        drafted = self._draft("阿莫西林一次一片一天两次五天共十片，地西泮不要开", {
            "reply": "处方已整理。",
            "drafts": [{
                "kind": "prescription",
                "notes": "随餐",
                "items": [
                    {
                        "drug_name": "阿莫西林", "route": "口服", "dose_amount": 1, "dose_unit": "片",
                        "times_per_day": 2, "duration_days": "5", "instructions": "随餐喂服",
                        "quantity_num": 10, "quantity_unit": "片", "item_id": self.safe_item_id,
                    },
                    {
                        "drug_name": "地西泮", "route": "口服", "dose_amount": 1, "dose_unit": "片",
                        "times_per_day": 1, "duration_days": "3", "instructions": "不要开",
                        "quantity_num": 3, "quantity_unit": "片",
                    },
                ],
            }],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        self.assertIn("管控", drafted.json()["reply"])
        self.assertFalse(drafted.json()["wrote"])
        card = self._pending(drafted.json(), "prescription")[0]
        self.assertEqual([item["drug_name"] for item in card["proposal"]["items"]], ["阿莫西林"])
        self.assertEqual(card["proposal"]["visit_id"], self.single_visit_id)
        self.assertEqual(card["proposal"]["choices"], [])
        self.assertIn(f"将挂到未结束病历 #{self.single_visit_id}", card["proposal"]["effect"])
        db = SessionLocal()
        try:
            self.assertEqual(_counts(db), before)
        finally:
            db.close()
        saved = self._confirm(card["id"], {
            "fields": {"notes": "随餐"},
            "items": [{
                "drug_name": "阿莫西林", "route": "口服", "dose_amount": "1", "dose_unit": "片",
                "times_per_day": "2", "duration_days": "5", "instructions": "随餐喂服",
                "quantity_num": "12", "quantity_unit": "片",
                "item_id": self.safe_item_id, "unit_price": 88,
            }],
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["status"], "draft")
        db = SessionLocal()
        try:
            presc = db.get(Prescription, saved.json()["prescription_id"])
            self.assertEqual(presc.status, "draft")
            self.assertEqual(presc.visit_id, self.single_visit_id)
            self.assertEqual(float(presc.total_amount or 0), 0)
            item = presc.items[0]
            self.assertIsNone(item.item_id)
            self.assertEqual(item.quantity_num, 12)
            self.assertEqual(float(item.unit_price or 0), 0)
            self.assertEqual(db.get(InventoryItem, self.safe_item_id).stock_qty, stock)
            self.assertEqual(db.get(InventoryItem, self.controlled_item_id).stock_qty, controlled_stock)
            after = _counts(db)
            self.assertEqual(after["prescriptions"], before["prescriptions"] + 1)
            self.assertEqual(after["invoices"], before["invoices"])
            self.assertEqual(after["transactions"], before["transactions"])
            self.assertEqual(after["ledgers"], before["ledgers"])
            audit = db.query(AuditLog).filter(
                AuditLog.action == "staff_miniapp_agent_confirm_prescription",
                AuditLog.detail.like(f'%"result_id": {presc.id}%'),
            ).one()
            self.assertNotIn(PHONE, audit.detail or "")
            self.assertNotIn("横岗客户", audit.detail or "")
        finally:
            db.close()
        word = self.client.post("/api/staff-miniapp/agent/messages", json={"text": "确认"}, headers=self.doctor)
        self.assertEqual(word.status_code, 200, word.text)
        self.assertFalse(word.json()["wrote"])
        db = SessionLocal()
        try:
            session_id = db.query(StaffAgentMessage).filter_by(id=card["id"]).one().session_id
            sneaky = StaffAgentMessage(
                session_id=session_id, role="assistant", proposal_kind="prescription",
                proposal_status="pending",
                proposal_json=json.dumps({"kind": "prescription", "fields": {"notes": ""}, "field_specs": [], "items": [{
                    "drug_name": "地西泮", "route": "口服", "dose_amount": 1, "dose_unit": "片",
                    "times_per_day": 1, "duration_days": "1", "instructions": "手开",
                    "quantity_num": 1, "quantity_unit": "片",
                }], "item_specs": []}, ensure_ascii=False),
            )
            db.add(sneaky)
            db.commit()
            sneaky_id = sneaky.id
        finally:
            db.close()
        blocked = self._confirm(sneaky_id, {"items": [{
            "drug_name": "地西泮", "route": "口服", "dose_amount": 1, "dose_unit": "片",
            "times_per_day": 1, "duration_days": "1", "instructions": "手开",
            "quantity_num": 1, "quantity_unit": "片",
        }]})
        self.assertEqual(blocked.status_code, 400, blocked.text)
        self.assertIn("管控", blocked.json()["detail"])

    def _preview(self, message_id, body, headers=None):
        return self.client.post(
            f"/api/staff-miniapp/agent/proposals/{message_id}/preview",
            json=body, headers=headers or self.doctor,
        )

    def test_prescription_choices_follow_open_visits(self):
        self._lock(self.customer_id, self.pet_id)
        drafted = self._draft("给豆豆开阿莫西林", {
            "reply": "处方草稿。",
            "drafts": [{"kind": "prescription", "items": [{
                "drug_name": "阿莫西林", "route": "口服", "dose_amount": 1, "dose_unit": "片",
                "times_per_day": 2, "duration_days": "3", "instructions": "随餐",
                "quantity_num": 6, "quantity_unit": "片",
            }]}],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        card = self._pending(drafted.json(), "prescription")[0]
        choice_ids = [row["id"] for row in card["proposal"]["choices"]]
        self.assertCountEqual(choice_ids, [self.main_visit_id, self.edge_visit_id])
        self.assertIsNone(card["proposal"]["visit_id"])
        db = SessionLocal()
        try:
            before = db.query(Prescription).count()
            visits = db.query(Visit).filter(Visit.pet_id == self.pet_id).count()
        finally:
            db.close()
        missing = self._confirm(card["id"], {
            "fields": card["proposal"]["fields"], "items": card["proposal"]["items"], "visit_id": 0,
        })
        self.assertEqual(missing.status_code, 400, missing.text)
        self.assertIn("回复病历号", missing.json()["detail"])
        saved = self._confirm(card["id"], {
            "fields": card["proposal"]["fields"], "items": card["proposal"]["items"],
            "visit_id": self.edge_visit_id,
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        db = SessionLocal()
        try:
            presc = db.get(Prescription, saved.json()["prescription_id"])
            self.assertEqual(presc.status, "draft")
            self.assertEqual(presc.visit_id, self.edge_visit_id)
            self.assertEqual(db.query(Prescription).count(), before + 1)
            self.assertEqual(db.query(Visit).filter(Visit.pet_id == self.pet_id).count(), visits)
        finally:
            db.close()

        self.client.post("/api/staff-miniapp/agent/unlock", headers=self.doctor)
        self._lock(self.customer_id, self.bare_id)
        bare = self._draft("小黑没有病历，先存阿莫西林草稿", {
            "reply": "不挂病历。",
            "drafts": [{"kind": "prescription", "items": [{
                "drug_name": "阿莫西林", "route": "口服", "dose_amount": 1, "dose_unit": "片",
                "times_per_day": 1, "duration_days": "1", "instructions": "随餐",
                "quantity_num": 1, "quantity_unit": "片",
            }]}],
        })
        bare_card = self._pending(bare.json(), "prescription")[0]
        self.assertEqual(bare_card["proposal"]["choices"], [])
        self.assertIsNone(bare_card["proposal"]["visit_id"])
        self.assertIn("不挂病历", bare_card["proposal"]["effect"])
        self.assertIn("不会因此新建", bare_card["proposal"]["effect"])
        db = SessionLocal()
        try:
            bare_visits = db.query(Visit).filter(Visit.pet_id == self.bare_id).count()
        finally:
            db.close()
        unattached = self._confirm(bare_card["id"], {
            "fields": bare_card["proposal"]["fields"], "items": bare_card["proposal"]["items"],
        })
        self.assertEqual(unattached.status_code, 200, unattached.text)
        db = SessionLocal()
        try:
            row = db.get(Prescription, unattached.json()["prescription_id"])
            self.assertIsNone(row.visit_id)
            self.assertEqual(row.status, "draft")
            self.assertEqual(db.query(Visit).filter(Visit.pet_id == self.bare_id).count(), bare_visits)
        finally:
            db.close()

        self.client.post("/api/staff-miniapp/agent/unlock", headers=self.doctor)
        opened = self.client.get(
            f"/api/staff-miniapp/agent?visit_id={self.main_visit_id}", headers=self.doctor,
        )
        self.assertEqual(opened.status_code, 200, opened.text)
        self.assertEqual(opened.json()["identity"]["visit_id"], self.main_visit_id)
        preselected = self._draft("从这份病历开阿莫西林", {
            "reply": "预选病历。",
            "drafts": [{"kind": "prescription", "items": [{
                "drug_name": "阿莫西林", "route": "口服", "dose_amount": 1, "dose_unit": "片",
                "times_per_day": 1, "duration_days": "2", "instructions": "随餐",
                "quantity_num": 2, "quantity_unit": "片",
            }]}],
        })
        picked = self._pending(preselected.json(), "prescription")[0]
        self.assertEqual(picked["proposal"]["visit_id"], self.main_visit_id)
        self.assertCountEqual(
            [row["id"] for row in picked["proposal"]["choices"]],
            [self.main_visit_id, self.edge_visit_id],
        )

    def test_changed_quantity_preview_matches_stock(self):
        self._lock(self.customer_id, self.single_id)
        drafted = self._draft("洗澡、盐水、疫苗和驱虫", {
            "reply": "四张。",
            "drafts": [
                {"kind": "grooming", "groomer_name": "横岗美容", "items": [
                    {"name": "基础洗澡", "quantity": 1},
                    {"name": "美容喷雾", "quantity": 1},
                ]},
                {"kind": "sales", "items": [{"name": "生理盐水", "quantity": 1}]},
                {"kind": "vaccine", "name": "猫三联", "vet_name": "横岗医生"},
                {"kind": "deworming", "name": "体外驱虫", "vet_name": "横岗医生", "weight_kg": 4.2, "quantity": 2},
            ],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        cards = {kind: self._pending(drafted.json(), kind)[0] for kind in ("grooming", "sales", "vaccine", "deworming")}
        self.assertIn("将出库 1", cards["grooming"]["proposal"]["effect"])
        self.assertIn("将出库 10", cards["sales"]["proposal"]["effect"])
        self.assertIn("将出库 2", cards["deworming"]["proposal"]["effect"])
        db = SessionLocal()
        try:
            before = _counts(db)
            spray = float(db.get(InventoryItem, self.spray_id).stock_qty)
            saline = float(db.get(InventoryItem, self.saline_id).stock_qty)
            vaccine = float(db.get(InventoryItem, self.vaccine_id).stock_qty)
            deworm = float(db.get(InventoryItem, self.deworm_id).stock_qty)
        finally:
            db.close()

        groom_items = [dict(row) for row in cards["grooming"]["proposal"]["items"]]
        for row in groom_items:
            if row["name"] == "美容喷雾":
                row["quantity"] = 3
        groom_body = {"fields": cards["grooming"]["proposal"]["fields"], "items": groom_items}
        groom_preview = self._preview(cards["grooming"]["id"], groom_body)
        self.assertEqual(groom_preview.status_code, 200, groom_preview.text)
        groom_spray = next(row for row in groom_preview.json()["lines"] if row["name"] == "美容喷雾")
        groom_bath = next(row for row in groom_preview.json()["lines"] if row["name"] == "基础洗澡")
        self.assertEqual(groom_spray["deduct_qty"], 3)
        self.assertEqual(groom_bath["deduct_qty"], 0)
        self.assertIn("将出库 3", groom_preview.json()["effect"])
        self.assertIn("将出库 3", groom_spray["stock_note"])
        self.assertTrue(groom_preview.json()["creates_invoice"])
        self.assertFalse(groom_preview.json()["wrote"])

        sale_items = [dict(row) for row in cards["sales"]["proposal"]["items"]]
        sale_items[0]["quantity"] = 15
        sale_body = {"fields": cards["sales"]["proposal"]["fields"], "items": sale_items}
        sale_preview = self._preview(cards["sales"]["id"], sale_body)
        self.assertEqual(sale_preview.status_code, 200, sale_preview.text)
        sale_line = sale_preview.json()["lines"][0]
        self.assertEqual(sale_line["deduct_qty"], 20)
        self.assertIn("将出库 20", sale_preview.json()["effect"])
        self.assertIn("将出库 20", sale_line["stock_note"])
        self.assertIn("整瓶", sale_line["stock_note"])
        self.assertTrue(sale_preview.json()["creates_invoice"])

        vaccine_fields = dict(cards["vaccine"]["proposal"]["fields"])
        vaccine_fields["unit_price"] = 0
        vaccine_fields["quantity"] = 9
        vaccine_body = {"fields": vaccine_fields, "items": []}
        vaccine_preview = self._preview(cards["vaccine"]["id"], vaccine_body)
        self.assertEqual(vaccine_preview.status_code, 200, vaccine_preview.text)
        self.assertEqual(vaccine_preview.json()["lines"][0]["deduct_qty"], 1)
        self.assertIn("将出库 1", vaccine_preview.json()["effect"])
        self.assertIn("将出库 1", vaccine_preview.json()["lines"][0]["stock_note"])
        self.assertFalse(vaccine_preview.json()["creates_invoice"])
        self.assertIn("不生成收费单", vaccine_preview.json()["effect"])

        deworm_fields = dict(cards["deworming"]["proposal"]["fields"])
        deworm_fields["quantity"] = 5
        deworm_body = {"fields": deworm_fields, "items": []}
        deworm_preview = self._preview(cards["deworming"]["id"], deworm_body)
        self.assertEqual(deworm_preview.status_code, 200, deworm_preview.text)
        self.assertEqual(deworm_preview.json()["lines"][0]["deduct_qty"], 5)
        self.assertIn("将出库 5", deworm_preview.json()["effect"])
        self.assertIn("将出库 5", deworm_preview.json()["lines"][0]["stock_note"])
        self.assertTrue(deworm_preview.json()["creates_invoice"])

        db = SessionLocal()
        try:
            self.assertEqual(_counts(db), before)
            self.assertEqual(db.get(InventoryItem, self.saline_id).stock_qty, saline)
        finally:
            db.close()

        for kind, body, preview in (
            ("grooming", groom_body, groom_preview),
            ("sales", sale_body, sale_preview),
            ("vaccine", vaccine_body, vaccine_preview),
            ("deworming", deworm_body, deworm_preview),
        ):
            saved = self._confirm(cards[kind]["id"], body)
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()["creates_invoice"], preview.json()["creates_invoice"])
            self.assertEqual(
                [row["deduct_qty"] for row in saved.json()["lines"]],
                [row["deduct_qty"] for row in preview.json()["lines"]],
            )
            self.assertIn(preview.json()["lines"][0]["stock_note"], saved.json()["effect"])
        db = SessionLocal()
        try:
            self.assertEqual(db.get(InventoryItem, self.spray_id).stock_qty, spray - 3)
            self.assertEqual(db.get(InventoryItem, self.saline_id).stock_qty, saline - 20)
            self.assertEqual(db.get(InventoryItem, self.vaccine_id).stock_qty, vaccine - 1)
            self.assertEqual(db.get(InventoryItem, self.deworm_id).stock_qty, deworm - 5)
            self.assertEqual(db.query(Invoice).count(), before["invoices"] + 3)
        finally:
            db.close()

    def test_anesthesia_order_and_monitor_wait_for_confirm(self):
        self._lock(self.customer_id, self.single_id)
        db = SessionLocal()
        try:
            before = _counts(db)
            stock = float(db.get(InventoryItem, self.controlled_item_id).stock_qty)
        finally:
            db.close()
        drafted = self._draft("开麻醉单用地西泮，并开启麻醉监护，术式绝育", {
            "reply": "两张草稿。",
            "drafts": [
                {"kind": "anesthesia_order", "vet_name": "横岗医生", "asa_grade": "II", "items": [{
                    "drug_name": "地西泮", "route": "IV", "dose_amount": 2, "dose_unit": "mg",
                    "total_qty": 1, "total_unit": "支",
                }]},
                {"kind": "anesthesia_monitor", "procedure": "绝育", "anesthetist": "横岗医生", "asa_grade": "II"},
            ],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        order_card = self._pending(drafted.json(), "anesthesia_order")[0]
        monitor_card = self._pending(drafted.json(), "anesthesia_monitor")[0]
        self.assertIn("不扣库存", order_card["proposal"]["effect"])
        self.assertIn("不开瓶", monitor_card["proposal"]["effect"])
        db = SessionLocal()
        try:
            self.assertEqual(_counts(db)["anesthesia"], before["anesthesia"])
            self.assertEqual(_counts(db)["monitors"], before["monitors"])
        finally:
            db.close()
        monitor = self._confirm(monitor_card["id"], {"fields": monitor_card["proposal"]["fields"]})
        self.assertEqual(monitor.status_code, 200, monitor.text)
        order = self._confirm(order_card["id"], {
            "fields": order_card["proposal"]["fields"],
            "items": order_card["proposal"]["items"],
        })
        self.assertEqual(order.status_code, 200, order.text)
        db = SessionLocal()
        try:
            sheet = db.get(AnesthesiaMonitorSheet, monitor.json()["monitor_id"])
            self.assertEqual(sheet.status, "open")
            self.assertEqual(sheet.visit_id, self.single_visit_id)
            self.assertEqual(sheet.procedure, "绝育")
            saved = db.get(AnesthesiaOrder, order.json()["anesthesia_order_id"])
            self.assertEqual(saved.status, "issued")
            self.assertEqual(saved.inventory_mode, "monitor")
            self.assertEqual(saved.visit_id, self.single_visit_id)
            self.assertEqual(db.get(InventoryItem, self.controlled_item_id).stock_qty, stock)
            self.assertEqual(db.query(NarcoticsLedger).count(), before["ledgers"])
            invoice = db.query(Invoice).filter(Invoice.visit_id == self.single_visit_id).one()
            self.assertEqual(invoice.payment_status, "unpaid")
            self.assertGreater(invoice.total_amount, 0)
        finally:
            db.close()

    def test_grooming_sales_vaccine_and_deworming_wait_for_confirm(self):
        self._lock(self.customer_id, self.single_id)
        db = SessionLocal()
        try:
            before = _counts(db)
            spray = float(db.get(InventoryItem, self.spray_id).stock_qty)
            food = float(db.get(InventoryItem, self.food_id).stock_qty)
            vaccine = float(db.get(InventoryItem, self.vaccine_id).stock_qty)
            deworm = float(db.get(InventoryItem, self.deworm_id).stock_qty)
        finally:
            db.close()
        drafted = self._draft("洗澡加美容喷雾，卖两罐猫罐头，打猫三联，做体外驱虫", {
            "reply": "四张草稿。",
            "drafts": [
                {"kind": "grooming", "groomer_name": "横岗美容", "items": [
                    {"name": "基础洗澡", "quantity": 1},
                    {"name": "美容喷雾", "quantity": 1},
                ]},
                {"kind": "sales", "items": [{"name": "猫罐头", "quantity": 2}]},
                {"kind": "vaccine", "name": "猫三联", "vet_name": "横岗医生"},
                {"kind": "deworming", "name": "体外驱虫", "vet_name": "横岗医生", "weight_kg": 4.2, "quantity": 2},
            ],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        cards = {kind: self._pending(drafted.json(), kind)[0] for kind in ("grooming", "sales", "vaccine", "deworming")}
        self.assertEqual(cards["vaccine"]["proposal"]["fields"]["vaccine_type"], "猫三联")
        self.assertEqual(cards["deworming"]["proposal"]["fields"]["deworm_type"], "体外")
        self.assertNotIn("combo_3", cards["vaccine"]["proposal"]["fields"].values())
        self.assertNotIn("external", cards["deworming"]["proposal"]["fields"].values())
        self.assertIn("出库", cards["grooming"]["proposal"]["effect"])
        self.assertIn("未收款", cards["grooming"]["proposal"]["effect"])
        self.assertIn("出库", cards["sales"]["proposal"]["effect"])
        self.assertIn("待处理", cards["sales"]["proposal"]["effect"])
        db = SessionLocal()
        try:
            self.assertEqual(_counts(db)["grooming"], before["grooming"])
            self.assertEqual(_counts(db)["sales"], before["sales"])
            self.assertEqual(_counts(db)["vaccines"], before["vaccines"])
            self.assertEqual(_counts(db)["deworm"], before["deworm"])
            self.assertEqual(db.get(InventoryItem, self.food_id).stock_qty, food)
        finally:
            db.close()
        saved = {}
        for kind in ("grooming", "sales", "vaccine", "deworming"):
            card = cards[kind]
            res = self._confirm(card["id"], {
                "fields": card["proposal"]["fields"],
                "items": card["proposal"]["items"],
            })
            self.assertEqual(res.status_code, 200, res.text)
            saved[kind] = res.json()
        db = SessionLocal()
        try:
            groom = db.get(GroomingOrder, saved["grooming"]["grooming_id"])
            self.assertEqual(groom.status, "active")
            self.assertEqual(groom.groomer_name, "横岗美容")
            invoice = db.get(Invoice, groom.invoice_id)
            self.assertEqual(invoice.payment_status, "unpaid")
            self.assertEqual(db.get(InventoryItem, self.spray_id).stock_qty, spray - 1)
            sale = db.get(SalesOrder, saved["sales"]["sales_order_id"])
            self.assertEqual(sale.status, "pending")
            self.assertEqual(sale.payment_method, "")
            self.assertIsNone(sale.visit_id)
            self.assertEqual(db.get(InventoryItem, self.food_id).stock_qty, food - 2)
            sale_invoice = db.query(Invoice).filter(Invoice.notes.like(f"%销售单 #{sale.id}%")).one()
            self.assertEqual(sale_invoice.payment_status, "unpaid")
            self.assertIsNone(sale_invoice.visit_id)
            self.assertEqual(db.query(Vaccination).filter(Vaccination.pet_id == self.single_id).count(), before["vaccines"] + 1)
            saved_vaccine = db.query(Vaccination).filter(Vaccination.pet_id == self.single_id).order_by(Vaccination.id.desc()).first()
            self.assertEqual(saved_vaccine.vaccine_type, "combo_3")
            self.assertEqual(db.get(InventoryItem, self.vaccine_id).stock_qty, vaccine - 1)
            self.assertEqual(db.query(DewormingRecord).filter(DewormingRecord.pet_id == self.single_id).count(), before["deworm"] + 1)
            saved_deworm = db.query(DewormingRecord).filter(DewormingRecord.pet_id == self.single_id).order_by(DewormingRecord.id.desc()).first()
            self.assertEqual(saved_deworm.deworm_type, "external")
            self.assertEqual(db.get(InventoryItem, self.deworm_id).stock_qty, deworm - 2)
            paid = db.query(Invoice).filter(Invoice.payment_status == "paid").count()
            self.assertEqual(paid, 0)
        finally:
            db.close()

    def test_confirm_word_and_missing_model_do_not_write(self):
        self._lock(self.customer_id, self.single_id)
        db = SessionLocal()
        try:
            before = db.get(Visit, self.single_visit_id).chief_complaint
            counts = _counts(db)
        finally:
            db.close()
        word = self.client.post("/api/staff-miniapp/agent/messages", json={"text": "确认"}, headers=self.doctor)
        self.assertEqual(word.status_code, 200, word.text)
        self.assertFalse(word.json()["wrote"])
        self.assertIn("不会", word.json()["reply"])
        missing = self.client.post("/api/staff-miniapp/agent/messages", json={"text": "主诉改成呕吐"}, headers=self.doctor)
        self.assertEqual(missing.status_code, 503, missing.text)
        self.assertIn("没有写入", missing.json()["detail"])
        db = SessionLocal()
        try:
            self.assertEqual(db.get(Visit, self.single_visit_id).chief_complaint, before)
            self.assertEqual(_counts(db), counts)
        finally:
            db.close()

    def test_nurse_can_lock_but_cannot_write_chart(self):
        locked = self._lock(self.customer_id, self.single_id, self.nurse)
        self.assertEqual(locked.status_code, 200, locked.text)
        drafted = self._draft("写病历，主诉咳嗽", {
            "reply": "想写病历。",
            "drafts": [{"kind": "visit_chart", "chief_complaint": "咳嗽", "diagnosis": "待查"}],
        }, self.nurse)
        self.assertEqual(drafted.status_code, 200, drafted.text)
        self.assertEqual(self._pending(drafted.json(), "visit_chart"), [])
        self.assertIn("医生", drafted.json()["reply"])
        pet = self.client.get(f"/api/staff-miniapp/pets/{self.pet_id}", headers=self.nurse)
        self.assertTrue(pet.json()["permissions"]["agent"])
        self.assertFalse(pet.json()["permissions"]["consultation"])
        db = SessionLocal()
        try:
            from app.services.staff_agent import ensure_session
            session = ensure_session(db, "agent_nurse")
            row = StaffAgentMessage(
                session_id=session.id, role="assistant", proposal_kind="visit_chart",
                proposal_status="pending",
                proposal_json=json.dumps({
                    "kind": "visit_chart", "create_new": False, "visit_id": self.single_visit_id,
                    "fields": {"chief_complaint": "不该写", "physical_exam": "", "diagnosis": "不该写",
                               "treatment_plan": "", "notes": "", "follow_up_note": "", "follow_up_at": "",
                               "vet_name": "横岗助理", "visit_type": "outpatient", "visit_date": TODAY},
                    "field_specs": [{"key": "chief_complaint", "label": "主诉"}],
                    "items": [], "item_specs": [], "choices": [],
                }, ensure_ascii=False),
            )
            db.add(row)
            db.commit()
            message_id = row.id
            before = db.get(Visit, self.single_visit_id).chief_complaint
        finally:
            db.close()
        denied = self._confirm(message_id, {"fields": {"chief_complaint": "不该写"}}, self.nurse)
        self.assertEqual(denied.status_code, 403, denied.text)
        db = SessionLocal()
        try:
            self.assertEqual(db.get(Visit, self.single_visit_id).chief_complaint, before)
        finally:
            db.close()

    def test_transcribe_returns_text_without_writing(self):
        self._lock(self.customer_id, self.single_id)
        db = SessionLocal()
        try:
            before = db.get(Visit, self.single_visit_id).chief_complaint
            counts = _counts(db)
        finally:
            db.close()
        missing = self.client.post(
            "/api/staff-miniapp/agent/transcribe",
            files={"file": ("talk.mp3", b"not-audio", "audio/mpeg")},
            headers=self.doctor,
        )
        self.assertEqual(missing.status_code, 400, missing.text)
        seen = {}

        async def fake_transcribe(path):
            seen["path"] = path
            return {"ok": True, "text": "尾号1111的豆豆"}

        with patch("app.services.visit_consultation_ai.speech_transcription_configured", return_value=True), \
             patch("app.services.visit_consultation_ai.transcribe_visit_audio", side_effect=fake_transcribe):
            ok = self.client.post(
                "/api/staff-miniapp/agent/transcribe",
                files={"file": ("talk.mp3", b"not-audio", "audio/mpeg")},
                headers=self.doctor,
            )
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(ok.json()["text"], "尾号1111的豆豆")
        self.assertFalse(ok.json()["wrote"])
        self.assertFalse(Path(seen["path"]).exists())
        db = SessionLocal()
        try:
            self.assertEqual(db.get(Visit, self.single_visit_id).chief_complaint, before)
            self.assertEqual(_counts(db), counts)
        finally:
            db.close()

    def _assert_reply_hides_missing_card(self, reply):
        self.assertNotIn("草稿已整理", reply)
        self.assertNotIn("已准备", reply)
        self.assertNotIn("准备好", reply)
        self.assertNotIn("草稿在下方", reply)
        self.assertNotIn("补充项目", reply)
        self.assertNotIn("补充服务", reply)
        self.assertNotIn("请核对", reply)
        self.assertNotIn("下方", reply)

    def test_clear_conversation_resets_thread_without_touching_records(self):
        self._lock(self.customer_id, self.single_id)
        drafted = self._draft("给小白做基础洗澡", {
            "reply": "洗澡草稿已整理。",
            "drafts": [{"kind": "grooming", "groomer_name": "横岗美容", "items": [{"name": "基础洗澡", "quantity": 1}]}],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        self.assertEqual(len(self._pending(drafted.json(), "grooming")), 1)
        looked = self.client.post(
            "/api/staff-miniapp/agent/messages", json={"text": "尾号1111"}, headers=self.nurse,
        )
        self.assertEqual(looked.status_code, 200, looked.text)
        db = SessionLocal()
        try:
            before = _counts(db)
            customer_name = db.get(Customer, self.customer_id).name
            pet_name = db.get(Pet, self.single_id).name
            complaint = db.get(Visit, self.single_visit_id).chief_complaint
            stock = db.get(InventoryItem, self.safe_item_id).stock_qty
            doctor_rows = db.query(StaffAgentSession).filter(
                StaffAgentSession.created_by == "agent_doctor",
                StaffAgentSession.status == "open",
            ).all()
            self.assertGreaterEqual(len(doctor_rows), 1)
            primary = max(doctor_rows, key=lambda row: row.id)
            primary_id = primary.id
            primary_messages = db.query(StaffAgentMessage).filter(
                StaffAgentMessage.session_id == primary_id,
            ).count()
            self.assertGreater(primary_messages, 0)
            extra = StaffAgentSession(status="open", created_by="agent_doctor", locked_by="横岗医生")
            db.add(extra)
            db.flush()
            db.add(StaffAgentMessage(
                session_id=extra.id, role="assistant", content="旧线程残留",
            ))
            extra_id = extra.id
            nurse = db.query(StaffAgentSession).filter(
                StaffAgentSession.created_by == "agent_nurse",
                StaffAgentSession.status == "open",
            ).one()
            nurse_id = nurse.id
            nurse_messages = db.query(StaffAgentMessage).filter(
                StaffAgentMessage.session_id == nurse_id,
            ).count()
            self.assertGreater(nurse_messages, 0)
            customers = db.query(Customer).count()
            pets = db.query(Pet).count()
            db.commit()
        finally:
            db.close()

        denied = self.client.post("/api/staff-miniapp/agent/clear")
        self.assertEqual(denied.status_code, 401, denied.text)
        cleared = self.client.post("/api/staff-miniapp/agent/clear", headers=self.doctor)
        self.assertEqual(cleared.status_code, 200, cleared.text)
        body = cleared.json()
        self.assertTrue(body["ok"])
        self.assertFalse(body["wrote"])
        self.assertFalse(body["locked"])
        self.assertEqual(body["messages"], [])
        self.assertFalse(body["identity"]["locked"])
        self.assertIsNone(body["identity"]["customer_id"])
        self.assertIsNone(body["identity"]["pet_id"])
        self.assertIsNone(body["identity"]["visit_id"])
        db = SessionLocal()
        try:
            closed = db.get(StaffAgentSession, primary_id)
            self.assertEqual(closed.status, "closed")
            self.assertIsNone(closed.locked_at)
            self.assertIsNone(closed.locked_customer_id)
            self.assertEqual(db.query(StaffAgentMessage).filter(
                StaffAgentMessage.session_id == primary_id,
            ).count(), primary_messages)
            still_pending = db.query(StaffAgentMessage).filter(
                StaffAgentMessage.session_id == primary_id,
                StaffAgentMessage.proposal_status == "pending",
                StaffAgentMessage.proposal_kind != "lookup",
            ).count()
            self.assertEqual(still_pending, 0)
            dismissed = db.query(StaffAgentMessage).filter(
                StaffAgentMessage.session_id == primary_id,
                StaffAgentMessage.proposal_kind == "grooming",
                StaffAgentMessage.proposal_status == "dismissed",
            ).count()
            self.assertGreaterEqual(dismissed, 1)
            leftover = db.get(StaffAgentSession, extra_id)
            self.assertEqual(leftover.status, "closed")
            self.assertEqual(db.query(StaffAgentMessage).filter(
                StaffAgentMessage.session_id == extra_id,
                StaffAgentMessage.content == "旧线程残留",
            ).count(), 1)
            nurse_row = db.get(StaffAgentSession, nurse_id)
            self.assertEqual(nurse_row.status, "open")
            self.assertEqual(db.query(StaffAgentMessage).filter(
                StaffAgentMessage.session_id == nurse_id,
            ).count(), nurse_messages)
            opened = db.query(StaffAgentSession).filter(
                StaffAgentSession.created_by == "agent_doctor",
                StaffAgentSession.status == "open",
            ).all()
            self.assertEqual(len(opened), 1)
            self.assertNotIn(opened[0].id, {primary_id, extra_id})
            self.assertEqual(db.query(StaffAgentMessage).filter(
                StaffAgentMessage.session_id == opened[0].id,
            ).count(), 0)
            self.assertIsNone(opened[0].locked_at)
            self.assertEqual(_counts(db), before)
            self.assertEqual(db.get(Customer, self.customer_id).name, customer_name)
            self.assertEqual(db.get(Pet, self.single_id).name, pet_name)
            self.assertEqual(db.get(Visit, self.single_visit_id).chief_complaint, complaint)
            self.assertEqual(db.get(InventoryItem, self.safe_item_id).stock_qty, stock)
            self.assertEqual(db.query(Customer).count(), customers)
            self.assertEqual(db.query(Pet).count(), pets)
            db.query(StaffAgentSession).filter(
                StaffAgentSession.created_by == "agent_doctor",
                StaffAgentSession.status == "open",
            ).update({"status": "closed"})
            db.commit()
        finally:
            db.close()
        again = self.client.post("/api/staff-miniapp/agent/clear", headers=self.doctor)
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()["messages"], [])
        self.assertFalse(again.json()["locked"])
        self.assertFalse(again.json()["wrote"])
        nurse_after = self.client.get("/api/staff-miniapp/agent", headers=self.nurse)
        self.assertEqual(nurse_after.status_code, 200, nurse_after.text)
        self.assertGreaterEqual(len(nurse_after.json()["messages"]), nurse_messages)

    def test_misleading_empty_draft_reply_does_not_promise_a_card(self):
        self._lock(self.customer_id, self.single_id)
        db = SessionLocal()
        try:
            before = _counts(db)
        finally:
            db.close()
        booked = self._draft("预约下午6点洗澡", {
            "reply": "预约和洗澡草稿已整理，请在下方补充服务项目和美容师。",
            "drafts": [
                {"kind": "appointment", "appointment_time": "18:00", "service": "洗澡"},
                {"kind": "grooming", "items": [{"name": "不存在的皇家洗护", "quantity": 1}]},
            ],
        })
        self.assertEqual(booked.status_code, 200, booked.text)
        reply = booked.json()["reply"]
        self._assert_reply_hides_missing_card(reply)
        self.assertIn("预约日期", reply)
        self.assertIn("没有生成预约卡片", reply)
        self.assertNotIn("不能在对话里", reply)
        self.assertNotIn("没有预约草稿", reply)
        self.assertIn("没能生成美容草稿", reply)
        self.assertIn("在售", reply)
        self.assertIn("不会编造", reply)
        self.assertIn("没有生成待确认卡片", reply)
        self.assertEqual(self._pending(booked.json(), "grooming"), [])
        self.assertEqual(self._pending(booked.json(), "appointment"), [])
        assistants = [row["content"] for row in booked.json()["messages"] if row["role"] == "assistant" and row["content"]]
        self.assertEqual(assistants[-1], reply)

        follow = self._draft("安排三天后随访", {
            "reply": "随访草稿已整理，请在下方补充项目。",
            "drafts": [{"kind": "followup", "note": "三天后"}],
        })
        self.assertEqual(follow.status_code, 200, follow.text)
        follow_reply = follow.json()["reply"]
        self._assert_reply_hides_missing_card(follow_reply)
        self.assertIn("随访页", follow_reply)
        self.assertIn("没有生成待确认卡片", follow_reply)
        self.assertEqual(self._pending(follow.json(), "followup"), [])

        empty = self._draft("卖点东西", {
            "reply": "商品单草稿已准备，请在下方补充项目。",
            "drafts": [],
        })
        self.assertEqual(empty.status_code, 200, empty.text)
        self._assert_reply_hides_missing_card(empty.json()["reply"])
        self.assertIn("没有生成待确认卡片", empty.json()["reply"])
        self.assertIn("没有任何单据被写入", empty.json()["reply"])

        quiet = self._draft("嗯", {
            "reply": "请再说一遍要办理的内容。",
            "drafts": [],
        })
        self.assertEqual(quiet.status_code, 200, quiet.text)
        self.assertEqual(quiet.json()["reply"], "请再说一遍要办理的内容。")
        self.assertNotIn("草稿在下方", quiet.json()["reply"])

        blank = self._draft("再说一次", {"reply": "", "drafts": []})
        self.assertEqual(blank.status_code, 200, blank.text)
        self.assertIn("没有生成待确认卡片", blank.json()["reply"])
        self.assertNotIn("草稿已整理", blank.json()["reply"])
        db = SessionLocal()
        try:
            self.assertEqual(_counts(db), before)
        finally:
            db.close()

    def test_matched_grooming_draft_still_shows_confirm_card(self):
        self._lock(self.customer_id, self.single_id)
        drafted = self._draft("给小白做基础洗澡", {
            "reply": "洗澡草稿已整理。",
            "drafts": [{"kind": "grooming", "groomer_name": "横岗美容", "items": [{"name": "基础洗澡", "quantity": 1}]}],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        reply = drafted.json()["reply"]
        self.assertIn("点确认才会写入", reply)
        self.assertIn("对话里回复确认不会保存", reply)
        cards = self._pending(drafted.json(), "grooming")
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["proposal"]["status"], "pending")
        self.assertEqual(cards[0]["proposal"]["items"][0]["name"], "基础洗澡")
        self.client.post("/api/staff-miniapp/agent/unlock", headers=self.doctor)
        self._lock(self.customer_id, self.single_id)
        mixed = self._draft("预约下午6点做基础洗澡", {
            "reply": "预约草稿和洗澡草稿都准备好了。",
            "drafts": [
                {"kind": "appointment", "appointment_time": "18:00"},
                {"kind": "grooming", "groomer_name": "横岗美容", "items": [{"name": "基础洗澡", "quantity": 1}]},
            ],
        })
        self.assertEqual(mixed.status_code, 200, mixed.text)
        mixed_reply = mixed.json()["reply"]
        self.assertNotIn("不能在对话里", mixed_reply)
        self.assertNotIn("没有预约草稿", mixed_reply)
        self.assertIn("没有生成预约卡片", mixed_reply)
        self.assertIn("点确认才会写入", mixed_reply)
        self.assertNotIn("都准备好了", mixed_reply)
        self.assertEqual(len(self._pending(mixed.json(), "grooming")), 1)
        self.assertEqual(self._pending(mixed.json(), "appointment"), [])

    def _appointment_count(self):
        db = SessionLocal()
        try:
            return db.query(Appointment).count()
        finally:
            db.close()

    def test_unlocked_turn_does_not_book(self):
        before = self._appointment_count()
        asked = self.client.post(
            "/api/staff-miniapp/agent/messages",
            json={"text": "预约今天下午6点洗澡"},
            headers=self.doctor,
        )
        self.assertEqual(asked.status_code, 200, asked.text)
        body = asked.json()
        self.assertFalse(body["locked"])
        self.assertFalse(body["wrote"])
        self.assertEqual(self._pending(body, "appointment"), [])
        self.assertEqual(self._appointment_count(), before)
        locked = self._lock(self.customer_id, self.single_id)
        self.assertEqual(locked.status_code, 200, locked.text)
        state = self.client.get("/api/staff-miniapp/agent", headers=self.doctor)
        self.assertEqual(self._pending(state.json(), "appointment"), [])
        self.assertEqual(self._appointment_count(), before)

    def test_chat_appointment_confirms_through_calendar_path(self):
        self._lock(self.customer_id, self.single_id)
        before_count = self._appointment_count()
        db = SessionLocal()
        try:
            before = _counts(db)
        finally:
            db.close()
        drafted = self._draft("预约今天下午6点洗澡", {
            "reply": "这一期不能在对话里新建预约，请到日历里开。没有预约草稿。",
            "drafts": [],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        reply = drafted.json()["reply"]
        self.assertNotIn("不能在对话里", reply)
        self.assertNotIn("没有预约草稿", reply)
        self.assertIn("点确认才会写入", reply)
        self.assertIn("对话里回复确认不会保存", reply)
        cards = self._pending(drafted.json(), "appointment")
        self.assertEqual(len(cards), 1)
        fields = cards[0]["proposal"]["fields"]
        self.assertEqual(fields["appointment_date"], TODAY)
        self.assertEqual(fields["appointment_time"], "18:00")
        self.assertEqual(fields["service_name"], "猫洗护")
        self.assertEqual(fields["category"], "washcare")
        self.assertEqual(fields["category_label"], "洗护")
        self.assertEqual(fields["store_label"], "横岗店")
        self.assertEqual(fields["customer_name"], "横岗客户")
        self.assertEqual(fields["pet_name"], "小白")
        self.assertIn("不生成收费单", cards[0]["proposal"]["effect"])
        self.assertIn("不扣库存", cards[0]["proposal"]["effect"])
        self.assertNotIn("美容单", cards[0]["proposal"]["title"])
        self.assertEqual(self._appointment_count(), before_count)

        word = self.client.post(
            "/api/staff-miniapp/agent/messages", json={"text": "确认"}, headers=self.doctor,
        )
        self.assertEqual(word.status_code, 200, word.text)
        self.assertFalse(word.json()["wrote"])
        self.assertEqual(len(self._pending(word.json(), "appointment")), 1)
        self.assertEqual(self._appointment_count(), before_count)

        body = {"fields": fields, "items": []}
        preview = self._preview(cards[0]["id"], body)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertFalse(preview.json()["creates_invoice"])
        self.assertIn("不扣库存", preview.json()["effect"])
        self.assertEqual(self._appointment_count(), before_count)

        saved = self._confirm(cards[0]["id"], body)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertTrue(saved.json()["wrote"])
        self.assertFalse(saved.json()["creates_invoice"])
        appointment_id = saved.json()["appointment_id"]
        db = SessionLocal()
        try:
            row = db.get(Appointment, appointment_id)
            self.assertEqual(row.service_name, "猫洗护")
            self.assertEqual(row.category, "washcare")
            self.assertEqual(row.appointment_date, TODAY)
            self.assertEqual(row.appointment_time, "18:00")
            self.assertEqual(row.store, "大风动物医院（横岗店）")
            self.assertEqual(row.customer_id, self.customer_id)
            self.assertEqual(row.pet_id, self.single_id)
            self.assertEqual(row.source, "staff_miniapp")
            self.assertEqual(row.status, "confirmed")
            self.assertEqual(_counts(db), before)
            self.assertEqual(db.query(Appointment).count(), before_count + 1)
            self.assertTrue(db.query(AuditLog).filter(
                AuditLog.action == "staff_miniapp_appointment_create",
            ).count() >= 1)
        finally:
            db.close()

        duplicate = self._draft("预约今天下午6点洗澡", {
            "reply": "预约草稿已整理。",
            "drafts": [{
                "kind": "appointment",
                "appointment_date": "今天",
                "appointment_time": "下午6点",
                "service": "洗澡",
            }],
        })
        self.assertEqual(duplicate.status_code, 200, duplicate.text)
        dup_cards = self._pending(duplicate.json(), "appointment")
        self.assertEqual(len(dup_cards), 1)
        blocked = self._confirm(dup_cards[0]["id"], {"fields": dup_cards[0]["proposal"]["fields"]})
        self.assertEqual(blocked.status_code, 400, blocked.text)
        self.assertIn("时间冲突", blocked.json()["detail"])
        self.assertIn("已有预约", blocked.json()["detail"])
        self.assertEqual(self._appointment_count(), before_count + 1)
        self.assertEqual(len(self._pending(
            self.client.get("/api/staff-miniapp/agent", headers=self.doctor).json(),
            "appointment",
        )), 1)
        dismissed = self.client.post(
            f"/api/staff-miniapp/agent/proposals/{dup_cards[0]['id']}/dismiss",
            json={}, headers=self.doctor,
        )
        self.assertEqual(dismissed.status_code, 200, dismissed.text)
        self.assertFalse(dismissed.json()["wrote"])
        self.assertEqual(self._pending(dismissed.json(), "appointment"), [])
        self.assertEqual(self._appointment_count(), before_count + 1)

        db = SessionLocal()
        try:
            for clock in ("18:00", "18:40", "19:20", "20:00"):
                db.add(Appointment(
                    category="outpatient", status="confirmed", service_name="体检",
                    customer_name="容量占位", phone="13900003333", pet_name="占位",
                    pet_gender="unknown", store="大风动物医院（横岗店）",
                    appointment_date=TODAY, appointment_time=clock, duration_minutes=30,
                    source="admin",
                ))
            db.commit()
            seeded = db.query(Appointment).count()
        finally:
            db.close()
        full = self._draft("预约今天晚上六点半体检", {
            "reply": "体检预约草稿已整理。",
            "drafts": [{
                "kind": "appointment",
                "appointment_date": TODAY,
                "appointment_time": "18:30",
                "service": "体检",
            }],
        })
        self.assertEqual(full.status_code, 200, full.text)
        full_cards = self._pending(full.json(), "appointment")
        self.assertEqual(len(full_cards), 1)
        self.assertEqual(full_cards[0]["proposal"]["fields"]["service_name"], "体检")
        self.assertEqual(full_cards[0]["proposal"]["fields"]["appointment_time"], "18:30")
        rejected = self._confirm(full_cards[0]["id"], {"fields": full_cards[0]["proposal"]["fields"]})
        self.assertEqual(rejected.status_code, 400, rejected.text)
        self.assertIn("容量已满", rejected.json()["detail"])
        self.assertEqual(self._appointment_count(), seeded)
        self.client.post(
            f"/api/staff-miniapp/agent/proposals/{full_cards[0]['id']}/dismiss",
            json={}, headers=self.doctor,
        )
        self.assertEqual(self._appointment_count(), seeded)

        missed = self._draft("预约今天一个不存在的皇家护理", {
            "reply": "预约草稿已整理，请在下方确认。",
            "drafts": [{"kind": "appointment", "appointment_date": "今天", "appointment_time": "16:00", "service": "皇家护理"}],
        })
        self.assertEqual(missed.status_code, 200, missed.text)
        missed_reply = missed.json()["reply"]
        self._assert_reply_hides_missing_card(missed_reply)
        self.assertIn("皇家护理", missed_reply)
        self.assertIn("没有生成预约卡片", missed_reply)
        self.assertIn("没有生成待确认卡片", missed_reply)
        self.assertEqual(self._pending(missed.json(), "appointment"), [])
        self.assertEqual(self._appointment_count(), seeded)

        from datetime import datetime as _dt, timedelta as _td
        tomorrow = (_dt.strptime(TODAY, "%Y-%m-%d").date() + _td(days=1)).isoformat()
        both = self._draft("预约明天上午10点体检，另外开一张基础洗澡的美容单", {
            "reply": "预约和美容单都整理好了。",
            "drafts": [
                {
                    "kind": "appointment",
                    "appointment_date": "明天",
                    "appointment_time": "上午10点",
                    "service": "体检",
                },
                {"kind": "grooming", "groomer_name": "横岗美容", "items": [{"name": "基础洗澡", "quantity": 1}]},
            ],
        })
        self.assertEqual(both.status_code, 200, both.text)
        self.assertEqual(len(self._pending(both.json(), "appointment")), 1)
        self.assertEqual(len(self._pending(both.json(), "grooming")), 1)
        appt_card = self._pending(both.json(), "appointment")[0]
        self.assertEqual(appt_card["proposal"]["fields"]["appointment_date"], tomorrow)
        self.assertEqual(appt_card["proposal"]["fields"]["appointment_time"], "10:00")
        self.assertEqual(appt_card["proposal"]["fields"]["service_name"], "体检")
        booked = self._confirm(appt_card["id"], {"fields": appt_card["proposal"]["fields"]})
        self.assertEqual(booked.status_code, 200, booked.text)
        db = SessionLocal()
        try:
            row = db.get(Appointment, booked.json()["appointment_id"])
            self.assertEqual(row.category, "outpatient")
            self.assertEqual(row.service_name, "体检")
            self.assertEqual(row.appointment_date, tomorrow)
            self.assertEqual(row.appointment_time, "10:00")
            self.assertEqual(_counts(db), before)
            self.assertEqual(len(self._pending(
                self.client.get("/api/staff-miniapp/agent", headers=self.doctor).json(),
                "grooming",
            )), 1)
        finally:
            db.close()


    def _lookup_cards(self, body):
        return [
            row for row in body.get("messages") or []
            if row.get("proposal") and row["proposal"].get("kind") == "lookup"
        ]

    def _message_text(self, body):
        return "\n".join((row.get("content") or "") for row in body.get("messages") or [])

    def test_lock_hides_every_search_until_the_next_lookup(self):
        nurse = self.client.post(
            "/api/staff-miniapp/agent/messages",
            json={"text": "护士隔离检索"},
            headers=self.nurse,
        )
        self.assertEqual(nurse.status_code, 200, nurse.text)
        self.assertIn("不会新建客户", nurse.json()["reply"])

        db = SessionLocal()
        try:
            from app.services.staff_agent import ensure_session
            session = ensure_session(db, "agent_doctor")
            db.add(StaffAgentMessage(
                session_id=session.id, role="user", content="这段病历还在",
            ))
            db.add(StaffAgentMessage(
                session_id=session.id, role="user", content="旧尾号7494",
            ))
            db.add(StaffAgentMessage(
                session_id=session.id, role="assistant",
                content="找到以下客户。请在页面上点选锁定，系统不会自动猜中。",
            ))
            db.add(StaffAgentMessage(
                session_id=session.id, role="assistant", content="",
                proposal_kind="lookup", proposal_status="shown",
                proposal_json=json.dumps({
                    "kind": "lookup", "title": "请点选客户",
                    "candidates": [{"customer_id": self.twin_id, "customer_name": "旧候选", "pets": []}],
                }, ensure_ascii=False),
            ))
            db.add(StaffAgentMessage(
                session_id=session.id, role="user", content="旧未命中词",
            ))
            db.add(StaffAgentMessage(
                session_id=session.id, role="assistant",
                content="没有找到匹配的客户。这次不会新建客户，请换电话尾号、宠物名或品种再试。",
            ))
            db.commit()
            before = _counts(db)
        finally:
            db.close()

        many = self.client.post(
            "/api/staff-miniapp/agent/messages", json={"text": "尾号1111"}, headers=self.doctor,
        )
        self.assertEqual(many.status_code, 200, many.text)
        self.assertFalse(many.json()["locked"])
        self.assertGreaterEqual(len(self._lookup_cards(many.json())), 1)
        self.assertIn("请点选客户", json.dumps(many.json(), ensure_ascii=False))
        one = self.client.post(
            "/api/staff-miniapp/agent/messages", json={"text": "柯基"}, headers=self.doctor,
        )
        self.assertEqual(one.status_code, 200, one.text)
        self.assertFalse(one.json()["locked"])
        miss = self.client.post(
            "/api/staff-miniapp/agent/messages", json={"text": "不存在的龙猫zzz"}, headers=self.doctor,
        )
        self.assertEqual(miss.status_code, 200, miss.text)
        self.assertIn("不会新建客户", miss.json()["reply"])

        locked = self._lock(self.customer_id, self.pet_id)
        self.assertEqual(locked.status_code, 200, locked.text)
        body = locked.json()
        self.assertTrue(body["locked"])
        self.assertFalse(body["wrote"])
        blob = json.dumps(body, ensure_ascii=False)
        self.assertEqual(self._lookup_cards(body), [])
        for phrase in ("请点选客户", "未锁定", "请在页面上点选锁定", "不会新建客户", "另一客户", "旺财", "旧候选", "旧尾号7494", "旧未命中词", "尾号1111", "不存在的龙猫zzz"):
            self.assertNotIn(phrase, blob)
        self.assertNotIn(PHONE, blob)
        self.assertIn("已锁定 豆豆 · 柯基", blob)
        self.assertIn("这段病历还在", self._message_text(body))
        pets = {row["name"]: row for row in body["identity"]["pets"]}
        self.assertEqual(set(pets), {"豆豆", "小黑", "小白"})
        self.assertTrue(pets["豆豆"]["selected"])
        self.assertFalse(pets["小黑"]["selected"])
        self.assertEqual(body["identity"]["customer_id"], self.customer_id)
        self.assertEqual(body["identity"]["pet_name"], "豆豆")
        self.assertEqual(body["identity"]["pet_breed"], "柯基")

        drafted = self._draft("咳嗽两天", {
            "reply": "病历草稿已整理。",
            "drafts": [{"kind": "visit_chart", "chief_complaint": "咳嗽两天"}],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        card = self._pending(drafted.json(), "visit_chart")[0]

        switched = self._lock(self.customer_id, self.bare_id)
        self.assertEqual(switched.status_code, 200, switched.text)
        switched_body = switched.json()
        switched_blob = json.dumps(switched_body, ensure_ascii=False)
        self.assertTrue(switched_body["locked"])
        self.assertEqual(switched_body["identity"]["customer_id"], self.customer_id)
        self.assertEqual(switched_body["identity"]["pet_id"], self.bare_id)
        self.assertEqual(switched_body["identity"]["pet_name"], "小黑")
        self.assertIn("已锁定 小黑 · 狸花", switched_blob)
        self.assertIn("已锁定 豆豆 · 柯基", switched_blob)
        self.assertIn("这段病历还在", switched_blob)
        self.assertEqual(self._lookup_cards(switched_body), [])
        self.assertNotIn("另一客户", switched_blob)
        self.assertNotIn("请点选客户", switched_blob)
        self.assertNotIn(card["id"], [row["id"] for row in switched_body["messages"]])
        db = SessionLocal()
        try:
            hidden = db.get(StaffAgentMessage, card["id"])
            self.assertEqual(hidden.proposal_status, "dismissed")
        finally:
            db.close()
        sibling = {row["name"]: row for row in switched_body["identity"]["pets"]}
        self.assertTrue(sibling["小黑"]["selected"])
        self.assertFalse(sibling["豆豆"]["selected"])
        self.assertIn("小白", sibling)

        again = self._lock(self.customer_id, self.bare_id)
        self.assertEqual(
            sum(1 for row in again.json()["messages"] if row.get("content") == "已锁定 小黑 · 狸花"),
            1,
        )
        self.assertEqual(again.json()["identity"]["pet_id"], self.bare_id)

        db = SessionLocal()
        try:
            self.assertEqual(_counts(db), before)
            legacy_user = db.query(StaffAgentMessage).filter(StaffAgentMessage.content == "旧尾号7494").one()
            self.assertEqual(legacy_user.proposal_kind, "lookup_context")
            self.assertEqual(legacy_user.proposal_status, "retired")
            legacy_card = db.query(StaffAgentMessage).filter(
                StaffAgentMessage.proposal_json.like("%旧候选%"),
            ).one()
            self.assertEqual(legacy_card.proposal_kind, "lookup")
            self.assertEqual(legacy_card.proposal_status, "retired")
            self.assertIn("旧候选", legacy_card.proposal_json)
            from app.services.staff_agent import ensure_session
            doctor_session = ensure_session(db, "agent_doctor")
            fresh = db.query(StaffAgentMessage).filter(
                StaffAgentMessage.session_id == doctor_session.id,
                StaffAgentMessage.content == "尾号1111",
            ).all()
            self.assertTrue(fresh)
            self.assertTrue(all(row.proposal_status == "retired" for row in fresh))
            missed = db.query(StaffAgentMessage).filter(StaffAgentMessage.content == "不存在的龙猫zzz").one()
            self.assertEqual(missed.proposal_kind, "lookup_context")
            self.assertEqual(missed.proposal_status, "retired")
            legacy_miss = db.query(StaffAgentMessage).filter(StaffAgentMessage.content == "旧未命中词").one()
            self.assertEqual(legacy_miss.proposal_kind, "lookup_context")
            self.assertEqual(legacy_miss.proposal_status, "retired")
        finally:
            db.close()

        nurse_now = self.client.get("/api/staff-miniapp/agent", headers=self.nurse)
        self.assertEqual(nurse_now.status_code, 200, nurse_now.text)
        self.assertIn("护士隔离检索", json.dumps(nurse_now.json(), ensure_ascii=False))
        self.assertNotIn("护士隔离检索", json.dumps(again.json(), ensure_ascii=False))

        unlocked = self.client.post("/api/staff-miniapp/agent/unlock", headers=self.doctor)
        self.assertEqual(unlocked.status_code, 200, unlocked.text)
        unlocked_body = unlocked.json()
        unlocked_blob = json.dumps(unlocked_body, ensure_ascii=False)
        self.assertFalse(unlocked_body["locked"])
        self.assertFalse(unlocked_body["wrote"])
        self.assertIsNone(unlocked_body["identity"]["customer_id"])
        self.assertGreater(len(unlocked_body["messages"]), 0)
        self.assertIn("已锁定 小黑 · 狸花", unlocked_blob)
        self.assertIn("这段病历还在", unlocked_blob)
        self.assertEqual(self._lookup_cards(unlocked_body), [])
        self.assertNotIn("请点选客户", unlocked_blob)
        self.assertNotIn("尾号1111", unlocked_blob)
        self.assertNotIn("旧尾号7494", unlocked_blob)

        found = self.client.post(
            "/api/staff-miniapp/agent/messages", json={"text": "柴犬"}, headers=self.doctor,
        )
        self.assertEqual(found.status_code, 200, found.text)
        found_body = found.json()
        self.assertFalse(found_body["locked"])
        cards = self._lookup_cards(found_body)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["proposal"]["status"], "shown")
        names = {row["customer_name"] for row in cards[0]["proposal"]["candidates"]}
        self.assertEqual(names, {"另一客户"})
        self.assertNotIn("尾号1111", self._message_text(found_body))
        self.assertNotIn("旧尾号7494", self._message_text(found_body))
        self.assertIn("柴犬", self._message_text(found_body))

        db = SessionLocal()
        try:
            twin_pet = db.query(Pet).filter(Pet.customer_id == self.twin_id).one()
            twin_pet_id = twin_pet.id
        finally:
            db.close()
        twin_locked = self._lock(self.twin_id, twin_pet_id)
        self.assertEqual(twin_locked.status_code, 200, twin_locked.text)
        twin_blob = json.dumps(twin_locked.json(), ensure_ascii=False)
        self.assertTrue(twin_locked.json()["locked"])
        self.assertEqual(twin_locked.json()["identity"]["customer_name"], "另一客户")
        self.assertEqual(twin_locked.json()["identity"]["pet_name"], "旺财")
        self.assertIn("已锁定 旺财 · 柴犬", twin_blob)
        self.assertEqual(self._lookup_cards(twin_locked.json()), [])
        self.assertNotIn("请点选客户", twin_blob)
        self.assertNotIn("尾号1111", twin_blob)
        self.assertNotIn(PHONE, twin_blob)

        drafted_after = self._draft("主诉打喷嚏", {
            "reply": "只记录打喷嚏。",
            "drafts": [],
        })
        self.assertEqual(drafted_after.status_code, 200, drafted_after.text)
        sent = json.dumps(drafted_after.captured.get("messages") or [], ensure_ascii=False)
        self.assertNotIn("尾号1111", sent)
        self.assertNotIn("旧尾号7494", sent)
        self.assertNotIn("不存在的龙猫zzz", sent)
        self.assertNotIn("请点选客户", sent)
        self.assertNotIn("请在页面上点选锁定", sent)
        self.assertNotIn(PHONE, sent)

        first_open = self.client.get(
            f"/api/staff-miniapp/agent?visit_id={self.single_visit_id}", headers=self.doctor,
        )
        second_open = self.client.get(
            f"/api/staff-miniapp/agent?visit_id={self.single_visit_id}", headers=self.doctor,
        )
        self.assertEqual(first_open.status_code, 200, first_open.text)
        self.assertTrue(first_open.json()["locked"])
        self.assertEqual(first_open.json()["identity"]["pet_name"], "小白")

        def _notice_count(payload):
            return sum(1 for row in payload["messages"] if row.get("content") == "已锁定 小白 · 英短")

        self.assertEqual(_notice_count(first_open.json()), _notice_count(second_open.json()))
        self.assertGreaterEqual(_notice_count(first_open.json()), 1)
        db = SessionLocal()
        try:
            self.assertEqual(_counts(db), before)
        finally:
            db.close()

    def test_visit_type_chinese_label_saves_the_matching_code(self):
        self._lock(self.customer_id, self.single_id)
        drafted = self._draft("主诉咳嗽，诊断感冒", {
            "reply": "病历草稿。",
            "drafts": [{
                "kind": "visit_chart",
                "chief_complaint": "咳嗽",
                "diagnosis": "感冒",
                "visit_type": "outpatient",
            }],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        card = self._pending(drafted.json(), "visit_chart")[0]
        self.assertEqual(card["proposal"]["fields"]["visit_type"], "门诊")
        self.assertEqual(card["proposal"]["title"], "病历")
        fields = dict(card["proposal"]["fields"])
        fields["visit_type"] = "复诊"
        saved = self._confirm(card["id"], {"fields": fields, "visit_id": self.single_visit_id})
        self.assertEqual(saved.status_code, 200, saved.text)
        shown = self._pending(saved.json(), "visit_chart")
        self.assertEqual(shown, [])
        confirmed = [
            row for row in saved.json()["messages"]
            if row.get("proposal") and row["proposal"]["kind"] == "visit_chart"
            and row["proposal"]["status"] == "confirmed"
        ]
        self.assertTrue(confirmed)
        self.assertEqual(confirmed[-1]["proposal"]["fields"]["visit_type"], "复诊")
        db = SessionLocal()
        try:
            self.assertEqual(db.get(Visit, self.single_visit_id).visit_type, "followup")
        finally:
            db.close()

        again = self._draft("主诉改回咳嗽", {
            "reply": "再改。",
            "drafts": [{"kind": "visit_chart", "chief_complaint": "咳嗽", "visit_type": "手术咨询"}],
        })
        card = self._pending(again.json(), "visit_chart")[0]
        self.assertEqual(card["proposal"]["fields"]["visit_type"], "术前面诊")
        fields = dict(card["proposal"]["fields"])
        fields["visit_type"] = "未标明"
        restored = self._confirm(card["id"], {"fields": fields, "visit_id": self.single_visit_id})
        self.assertEqual(restored.status_code, 200, restored.text)
        db = SessionLocal()
        try:
            row = db.get(Visit, self.single_visit_id)
            self.assertEqual(row.visit_type, "outpatient")
            self.assertEqual(row.chief_complaint, "咳嗽")
        finally:
            db.close()

    def _form_payload(self, card, visit_id=None, item_edits=None):
        """按小程序确认卡组请求：项目行不带 item_id，服务端从草稿里补回。"""
        proposal = card["proposal"]
        fields = {}
        for spec in proposal.get("field_specs") or []:
            value = (proposal.get("fields") or {}).get(spec["key"])
            fields[spec["key"]] = "" if value is None else str(value)
        items = []
        for index, entry in enumerate(proposal.get("items") or []):
            copy = {}
            for spec in proposal.get("item_specs") or []:
                value = entry.get(spec["key"])
                copy[spec["key"]] = "" if value is None else str(value)
            if item_edits and index < len(item_edits):
                copy.update(item_edits[index])
            items.append(copy)
        if visit_id is None:
            chosen = proposal.get("visit_id") or 0
        else:
            chosen = visit_id
        return {"fields": fields, "items": items, "visit_id": chosen}

    def _exam_snapshot(self, db):
        return {
            "exams": db.query(ExamOrder).count(),
            "invoices": db.query(Invoice).count(),
            "payments": db.query(Payment).count(),
            "transactions": db.query(InventoryTransaction).count(),
            "vaccines": db.query(Vaccination).count(),
            "visits": db.query(Visit).count(),
            "batches": db.query(UnifiedOrderBatch).count(),
        }

    def test_screenshot_utterance_drafts_named_exam_and_asks_vaccine(self):
        self._lock(self.customer_id, self.single_id)
        text = "帮我给大米的这个病例开一个血常规检查还是什么的检查，然后还要打一个疫苗，全部都开嘛"
        db = SessionLocal()
        try:
            before = self._exam_snapshot(db)
        finally:
            db.close()
        drafted = self._draft(text, {
            "reply": "检查开单走统一开单，对话不调用那条接口。血常规和生化请走统一开单。",
            "drafts": [],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        body = drafted.json()
        self.assertFalse(body["wrote"])
        reply = body["reply"]
        self.assertNotIn("对话不调用那条接口", reply)
        self.assertNotIn("请走统一开单", reply)
        self.assertNotIn("不能开检查", reply)
        self.assertIn("疫苗", reply)
        self.assertIn("没有编造", reply)
        self.assertIn("血常规", reply)
        exam_cards = self._pending(body, "exam")
        self.assertEqual(len(exam_cards), 1)
        card = exam_cards[0]
        self.assertEqual(card["proposal"]["title"], "检查单")
        self.assertEqual(card["proposal"]["confirm_label"], "确认开检查单")
        self.assertEqual([item["name"] for item in card["proposal"]["items"]], ["血常规"])
        self.assertEqual(card["proposal"]["items"][0]["unit_price"], 80)
        self.assertIn("服务项目，不扣库存", card["proposal"]["items"][0]["stock_note"])
        self.assertEqual(card["proposal"]["visit_id"], self.single_visit_id)
        labels = [spec["label"] for spec in card["proposal"]["field_specs"]]
        item_labels = [spec["label"] for spec in card["proposal"]["item_specs"]]
        self.assertEqual(labels, ["开单日期", "备注"])
        self.assertIn("项目", item_labels)
        self.assertIn("单价", item_labels)
        self.assertEqual(self._pending(body, "vaccine"), [])
        sent = json.loads(drafted.captured["messages"][1]["content"])
        self.assertIn("血常规", sent["catalog_names"]["exams"])
        self.assertNotIn("管控造影", sent["catalog_names"]["exams"])
        self.assertIn("exam", sent["allowed_kinds"])
        self.assertIn("检查只输出目录", drafted.captured["messages"][0]["content"])
        db = SessionLocal()
        try:
            self.assertEqual(self._exam_snapshot(db), before)
        finally:
            db.close()

        named_only = self._draft(text, {
            "reply": "检查先不能开。",
            "drafts": [{"kind": "exam", "items": [{"name": "血常规", "quantity": 1}]}],
        })
        self.assertEqual(named_only.status_code, 200, named_only.text)
        named_cards = self._pending(named_only.json(), "exam")
        self.assertEqual(len(named_cards), 1)
        self.assertNotIn(card["id"], [row["id"] for row in named_only.json()["messages"]])
        self.assertIn(text, self._message_text(named_only.json()))
        db = SessionLocal()
        try:
            hidden = db.get(StaffAgentMessage, card["id"])
            self.assertEqual(hidden.proposal_status, "dismissed")
        finally:
            db.close()
        self.assertEqual([item["name"] for item in named_cards[-1]["proposal"]["items"]], ["血常规"])
        self.assertEqual(self._pending(named_only.json(), "vaccine"), [])
        self.assertIn("疫苗", named_only.json()["reply"])
        self.assertNotIn("不能开检查", named_only.json()["reply"])

    def test_exam_confirm_uses_unified_order_and_leaves_the_other_card(self):
        self._lock(self.customer_id, self.single_id)
        drafted = self._draft("开血常规和X光片，再打猫三联", {
            "reply": "两张都先别写。",
            "drafts": [],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        exam = self._pending(drafted.json(), "exam")[0]
        vaccine = self._pending(drafted.json(), "vaccine")[0]
        self.assertEqual([item["name"] for item in exam["proposal"]["items"]], ["血常规", "X光片"])
        self.assertEqual([item["unit_price"] for item in exam["proposal"]["items"]], [80, 100])
        self.assertEqual(vaccine["proposal"]["fields"]["item_name"], "猫三联")
        self.assertEqual(vaccine["proposal"]["fields"]["vaccine_type"], "猫三联")
        self.assertNotIn("combo_3", json.dumps(vaccine["proposal"]["fields"], ensure_ascii=False))
        payload = self._form_payload(exam)
        self.assertNotIn("item_id", payload["items"][0])
        db = SessionLocal()
        try:
            before = self._exam_snapshot(db)
            xray_stock = float(db.get(InventoryItem, self.xray_id).stock_qty)
            cbc_stock = float(db.get(InventoryItem, self.cbc_id).stock_qty)
        finally:
            db.close()
        preview = self._preview(exam["id"], payload)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertFalse(preview.json()["wrote"])
        self.assertTrue(preview.json()["creates_invoice"])
        self.assertIn("不自动收款", preview.json()["effect"])
        self.assertIn("统一开单", preview.json()["effect"])
        db = SessionLocal()
        try:
            self.assertEqual(self._exam_snapshot(db), before)
        finally:
            db.close()
        saved = self._confirm(exam["id"], payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertTrue(saved.json()["wrote"])
        self.assertEqual(self._pending(saved.json(), "vaccine")[0]["id"], vaccine["id"])
        db = SessionLocal()
        try:
            exam_row = db.get(ExamOrder, saved.json()["exam_order_id"])
            self.assertEqual(exam_row.visit_id, self.single_visit_id)
            self.assertEqual(exam_row.status, "pending")
            stored = json.loads(exam_row.items_json)
            self.assertEqual([row["name"] for row in stored], ["血常规", "X光片"])
            self.assertEqual([row["unit_price"] for row in stored], [80, 100])
            batch = db.get(UnifiedOrderBatch, saved.json()["batch_id"])
            refs = json.loads(batch.documents_json)
            self.assertEqual(refs, [{"type": "exam", "id": exam_row.id}])
            lines = db.query(InvoiceItem).filter(
                InvoiceItem.ref_type == "exam_order", InvoiceItem.ref_id == exam_row.id,
            ).all()
            self.assertEqual(sorted(row.description for row in lines), sorted([
                f"[检查#{exam_row.id}] 血常规", f"[检查#{exam_row.id}] X光片",
            ]))
            invoice = db.get(Invoice, lines[0].invoice_id)
            self.assertEqual(invoice.visit_id, self.single_visit_id)
            self.assertEqual(invoice.payment_status, "unpaid")
            self.assertEqual({row.invoice_id for row in lines}, {invoice.id})
            self.assertEqual(db.query(Payment).count(), before["payments"])
            self.assertEqual(db.query(Vaccination).count(), before["vaccines"])
            self.assertEqual(db.query(Visit).count(), before["visits"])
            self.assertEqual(db.get(InventoryItem, self.cbc_id).stock_qty, cbc_stock)
            self.assertEqual(db.get(InventoryItem, self.xray_id).stock_qty, xray_stock - 1)
            tx = db.query(InventoryTransaction).filter(
                InventoryTransaction.item_id == self.xray_id,
                InventoryTransaction.ref_type == "exam_order",
                InventoryTransaction.ref_id == exam_row.id,
            ).one()
            self.assertEqual(tx.qty, 1)
            self.assertEqual(db.query(InventoryTransaction).filter(
                InventoryTransaction.item_id == self.cbc_id,
            ).count(), 0)
        finally:
            db.close()
        word = self.client.post("/api/staff-miniapp/agent/messages", json={"text": "确认"}, headers=self.doctor)
        self.assertFalse(word.json()["wrote"])
        db = SessionLocal()
        try:
            self.assertEqual(db.query(ExamOrder).count(), before["exams"] + 1)
            self.assertEqual(db.query(Vaccination).count(), before["vaccines"])
        finally:
            db.close()
        dropped = self.client.post(
            f"/api/staff-miniapp/agent/proposals/{vaccine['id']}/dismiss", headers=self.doctor,
        )
        self.assertEqual(dropped.status_code, 200, dropped.text)
        self.assertFalse(dropped.json()["wrote"])
        self.assertEqual(self._pending(dropped.json(), "vaccine"), [])
        db = SessionLocal()
        try:
            self.assertEqual(db.query(Vaccination).count(), before["vaccines"])
            self.assertEqual(db.query(ExamOrder).count(), before["exams"] + 1)
        finally:
            db.close()

    def test_dismiss_exam_then_confirm_vaccine_does_not_write_exam(self):
        self._lock(self.customer_id, self.single_id)
        drafted = self._draft("开生化，打猫三联", {"reply": "分开确认。", "drafts": []})
        self.assertEqual(drafted.status_code, 200, drafted.text)
        exam = self._pending(drafted.json(), "exam")[0]
        vaccine = self._pending(drafted.json(), "vaccine")[0]
        self.assertEqual(exam["proposal"]["items"][0]["name"], "生化")
        self.assertEqual(exam["proposal"]["items"][0]["unit_price"], 120)
        db = SessionLocal()
        try:
            before_exams = db.query(ExamOrder).count()
            before_vaccines = db.query(Vaccination).count()
        finally:
            db.close()
        dropped = self.client.post(
            f"/api/staff-miniapp/agent/proposals/{exam['id']}/dismiss", headers=self.doctor,
        )
        self.assertFalse(dropped.json()["wrote"])
        fields = dict(vaccine["proposal"]["fields"])
        saved = self._confirm(vaccine["id"], {"fields": fields, "items": []})
        self.assertEqual(saved.status_code, 200, saved.text)
        db = SessionLocal()
        try:
            self.assertEqual(db.query(ExamOrder).count(), before_exams)
            self.assertEqual(db.query(Vaccination).count(), before_vaccines + 1)
            self.assertEqual(db.get(Vaccination, saved.json()["record_id"]).vaccine_name, "猫三联")
        finally:
            db.close()

    def test_edited_exam_price_is_what_gets_invoiced(self):
        self._lock(self.customer_id, self.single_id)
        drafted = self._draft("开血常规", {"reply": "改价前先看目录价。", "drafts": []})
        card = self._pending(drafted.json(), "exam")[0]
        payload = self._form_payload(card, item_edits=[{"name": "火星检查", "unit_price": "50", "quantity": "1"}])
        saved = self._confirm(card["id"], payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        db = SessionLocal()
        try:
            exam_row = db.get(ExamOrder, saved.json()["exam_order_id"])
            stored = json.loads(exam_row.items_json)
            self.assertEqual(stored[0]["name"], "血常规")
            self.assertEqual(stored[0]["unit_price"], 50)
            self.assertEqual(stored[0]["item_id"], self.cbc_id)
            line = db.query(InvoiceItem).filter(
                InvoiceItem.ref_type == "exam_order", InvoiceItem.ref_id == exam_row.id,
            ).one()
            self.assertEqual(line.unit_price, 50)
            self.assertEqual(line.subtotal, 50)
            invoice = db.get(Invoice, line.invoice_id)
            self.assertEqual(invoice.payment_status, "unpaid")
            self.assertEqual(invoice.visit_id, self.single_visit_id)
            self.assertEqual(db.query(Payment).filter(Payment.invoice_id == invoice.id).count(), 0)
        finally:
            db.close()

    def test_exam_without_open_visit_blocks_and_still_asks_vaccine(self):
        self._lock(self.customer_id, self.bare_id)
        db = SessionLocal()
        try:
            visits = db.query(Visit).filter(Visit.pet_id == self.bare_id).count()
            before = self._exam_snapshot(db)
        finally:
            db.close()
        drafted = self._draft("给小黑开血常规，然后还要打一个疫苗", {
            "reply": "检查开单走统一开单，对话不调用那条接口。",
            "drafts": [],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        reply = drafted.json()["reply"]
        self.assertIn("已经听清要开血常规", reply)
        self.assertIn("没有未结束病历", reply)
        self.assertIn("没有新建病历", reply)
        self.assertIn("疫苗", reply)
        self.assertNotIn("对话不调用那条接口", reply)
        self.assertEqual(self._pending(drafted.json(), "exam"), [])
        self.assertEqual(self._pending(drafted.json(), "vaccine"), [])
        db = SessionLocal()
        try:
            self.assertEqual(db.query(Visit).filter(Visit.pet_id == self.bare_id).count(), visits)
            self.assertEqual(self._exam_snapshot(db), before)
        finally:
            db.close()
        # 这条锁定消息留在开放会话里，会让后面统计「已锁定 小黑」的用例多算一条。
        cleared = self.client.post("/api/staff-miniapp/agent/clear", headers=self.doctor)
        self.assertEqual(cleared.status_code, 200, cleared.text)

    def test_exam_choices_follow_open_visits(self):
        self._lock(self.customer_id, self.pet_id)
        drafted = self._draft("给豆豆开血常规", {"reply": "先选病历。", "drafts": []})
        card = self._pending(drafted.json(), "exam")[0]
        self.assertCountEqual(
            [row["id"] for row in card["proposal"]["choices"]],
            [self.main_visit_id, self.edge_visit_id],
        )
        self.assertNotIn(self.closed_visit_id, [row["id"] for row in card["proposal"]["choices"]])
        self.assertIsNone(card["proposal"]["visit_id"])
        missing = self._confirm(card["id"], self._form_payload(card, visit_id=0))
        self.assertEqual(missing.status_code, 400, missing.text)
        self.assertIn("回复病历号", missing.json()["detail"])
        db = SessionLocal()
        try:
            before = db.query(ExamOrder).count()
        finally:
            db.close()
        saved = self._confirm(card["id"], self._form_payload(card, visit_id=self.edge_visit_id))
        self.assertEqual(saved.status_code, 200, saved.text)
        db = SessionLocal()
        try:
            row = db.get(ExamOrder, saved.json()["exam_order_id"])
            self.assertEqual(row.visit_id, self.edge_visit_id)
            line = db.query(InvoiceItem).filter(
                InvoiceItem.ref_type == "exam_order", InvoiceItem.ref_id == row.id,
            ).one()
            invoice = db.get(Invoice, line.invoice_id)
            self.assertEqual(invoice.visit_id, self.edge_visit_id)
            self.assertEqual(invoice.payment_status, "unpaid")
            self.assertEqual(db.query(ExamOrder).filter(ExamOrder.visit_id == self.main_visit_id).count(), 0)
            self.assertEqual(db.query(ExamOrder).count(), before + 1)
        finally:
            db.close()

        self.client.post("/api/staff-miniapp/agent/unlock", headers=self.doctor)
        opened = self.client.get(
            f"/api/staff-miniapp/agent?visit_id={self.main_visit_id}", headers=self.doctor,
        )
        self.assertEqual(opened.json()["identity"]["visit_id"], self.main_visit_id)
        preselected = self._draft("从这份病历开生化", {"reply": "预选。", "drafts": []})
        picked = self._pending(preselected.json(), "exam")[0]
        self.assertEqual(picked["proposal"]["visit_id"], self.main_visit_id)
        saved = self._confirm(picked["id"], self._form_payload(picked, visit_id=0))
        self.assertEqual(saved.status_code, 200, saved.text)
        db = SessionLocal()
        try:
            self.assertEqual(db.get(ExamOrder, saved.json()["exam_order_id"]).visit_id, self.main_visit_id)
        finally:
            db.close()

    def test_exam_catalog_miss_close_match_store_and_manual_type(self):
        self._lock(self.customer_id, self.single_id)
        unknown = self._draft("开一个火星检查", {
            "reply": "好的。",
            "drafts": [{"kind": "exam", "items": [{"name": "火星检查"}]}],
        })
        self.assertEqual(unknown.status_code, 200, unknown.text)
        self.assertIn("不在当前门店检查目录", unknown.json()["reply"])
        self.assertIn("血常规", unknown.json()["reply"])
        self.assertEqual(self._pending(unknown.json(), "exam"), [])
        self.assertFalse(unknown.json()["wrote"])

        vague = self._draft("开个血常", {
            "reply": "就按这个。",
            "drafts": [{"kind": "exam", "items": [{"name": "血常"}]}],
        })
        self.assertEqual(self._pending(vague.json(), "exam"), [])
        self.assertIn("血常规", vague.json()["reply"])
        self.assertIn("血常规加急", vague.json()["reply"])
        self.assertIn("没有放进草稿", vague.json()["reply"])

        exact = self._draft("开血常规", {"reply": "只开这一项。", "drafts": []})
        exact_card = self._pending(exact.json(), "exam")[0]
        self.assertEqual([item["name"] for item in exact_card["proposal"]["items"]], ["血常规"])
        self.assertEqual(exact_card["proposal"]["items"][0]["unit_price"], 80)

        both = self._draft("血常规和生化都开", {"reply": "一张单。", "drafts": []})
        both_card = self._pending(both.json(), "exam")[-1]
        self.assertEqual([item["name"] for item in both_card["proposal"]["items"]], ["血常规", "生化"])

        fecal = self._draft("开粪检", {"reply": "化验。", "drafts": []})
        fecal_card = self._pending(fecal.json(), "exam")[-1]
        self.assertEqual(fecal_card["proposal"]["items"][0]["name"], "粪检")
        self.assertEqual(fecal_card["proposal"]["items"][0]["unit_price"], 30)
        saved = self._confirm(fecal_card["id"], self._form_payload(fecal_card))
        self.assertEqual(saved.status_code, 200, saved.text)
        db = SessionLocal()
        try:
            stored = json.loads(db.get(ExamOrder, saved.json()["exam_order_id"]).items_json)
            self.assertEqual(stored[0]["name"], "粪检")
            self.assertEqual(stored[0]["item_id"], self.fecal_id)
        finally:
            db.close()

        self.client.post("/api/staff-miniapp/agent/unlock", headers=self.other)
        self._lock(self.other_customer_id, self.other_pet_id, headers=self.other)
        hidden = self._draft("开血常规", {"reply": "东环也开。", "drafts": []}, headers=self.other)
        self.assertEqual(self._pending(hidden.json(), "exam"), [])
        self.assertIn("没有可开的检查项目", hidden.json()["reply"])
        self.assertNotIn("单价", hidden.json()["reply"])
        db = SessionLocal()
        try:
            self.assertEqual(db.query(ExamOrder).filter(ExamOrder.visit_id == self.other_visit_id).count(), 0)
        finally:
            db.close()

    def test_nurse_can_confirm_exam_controlled_item_cannot(self):
        self._lock(self.customer_id, self.single_id, headers=self.nurse)
        drafted = self._draft("开血常规", {"reply": "助理开检查。", "drafts": []}, headers=self.nurse)
        card = self._pending(drafted.json(), "exam")[0]
        saved = self._confirm(card["id"], self._form_payload(card), headers=self.nurse)
        self.assertEqual(saved.status_code, 200, saved.text)
        db = SessionLocal()
        try:
            self.assertEqual(db.get(ExamOrder, saved.json()["exam_order_id"]).created_by, "agent_nurse")
        finally:
            db.close()

        self.client.post("/api/staff-miniapp/agent/unlock", headers=self.doctor)
        self._lock(self.customer_id, self.single_id)
        blocked = self._draft("开管控造影检查", {
            "reply": "开。",
            "drafts": [{"kind": "exam", "items": [{"name": "管控造影"}]}],
        })
        self.assertEqual(self._pending(blocked.json(), "exam"), [])
        self.assertIn("不在当前门店检查目录", blocked.json()["reply"])
        db = SessionLocal()
        try:
            session_id = db.query(StaffAgentMessage).filter_by(
                id=blocked.json()["messages"][-1]["id"],
            ).one().session_id
            sneaky = StaffAgentMessage(
                session_id=session_id, role="assistant", proposal_kind="exam",
                proposal_status="pending",
                proposal_json=json.dumps({
                    "kind": "exam", "title": "检查单",
                    "fields": {"order_date": TODAY, "notes": ""},
                    "field_specs": [
                        {"key": "order_date", "label": "开单日期"},
                        {"key": "notes", "label": "备注"},
                    ],
                    "items": [{
                        "item_id": self.contrast_id, "name": "管控造影", "quantity": 1,
                        "unit_price": 200, "unit": "次", "stock_note": "",
                    }],
                    "item_specs": [
                        {"key": "name", "label": "项目", "readonly": True},
                        {"key": "quantity", "label": "数量"},
                        {"key": "unit_price", "label": "单价"},
                        {"key": "unit", "label": "单位", "readonly": True},
                        {"key": "stock_note", "label": "库存", "readonly": True},
                    ],
                    "visit_id": self.single_visit_id, "choices": [], "create_new": False,
                }, ensure_ascii=False),
            )
            db.add(sneaky)
            db.commit()
            sneaky_id = sneaky.id
            before = db.query(ExamOrder).count()
            contrast_stock = float(db.get(InventoryItem, self.contrast_id).stock_qty)
        finally:
            db.close()
        rejected = self._confirm(sneaky_id, {"fields": {"order_date": TODAY, "notes": ""}, "items": [{
            "name": "管控造影", "quantity": "1", "unit_price": "200", "unit": "次", "stock_note": "",
        }], "visit_id": self.single_visit_id})
        self.assertEqual(rejected.status_code, 400, rejected.text)
        self.assertIn("管控", rejected.json()["detail"])
        db = SessionLocal()
        try:
            self.assertEqual(db.query(ExamOrder).count(), before)
            self.assertEqual(db.get(InventoryItem, self.contrast_id).stock_qty, contrast_stock)
        finally:
            db.close()

    def test_mixed_exam_with_chart_prescription_and_deferred(self):
        self._lock(self.customer_id, self.single_id)
        text = "主诉呕吐一天，诊断急性胃肠炎，开血常规，再开个阿莫西林处方，一次一片口服一天两次三天共六片，另外安排三天后随访"
        drafted = self._draft(text, {
            "reply": "检查开单走统一开单，对话不调用那条接口。",
            "drafts": [],
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        body = drafted.json()
        self.assertFalse(body["wrote"])
        reply = body["reply"]
        self.assertNotIn("对话不调用那条接口", reply)
        self.assertIn("随访页", reply)
        chart = self._pending(body, "visit_chart")[0]
        exam = self._pending(body, "exam")[0]
        prescription = self._pending(body, "prescription")[0]
        self.assertEqual(chart["proposal"]["fields"]["chief_complaint"], "呕吐一天")
        self.assertEqual(chart["proposal"]["fields"]["diagnosis"], "急性胃肠炎")
        self.assertEqual([item["name"] for item in exam["proposal"]["items"]], ["血常规"])
        drug = prescription["proposal"]["items"][0]
        self.assertEqual(drug["drug_name"], "阿莫西林片")
        self.assertEqual(drug["route"], "口服")
        self.assertEqual(drug["dose_amount"], 1)
        self.assertEqual(drug["times_per_day"], 2)
        self.assertEqual(str(drug["duration_days"]), "3")
        self.assertEqual(drug["quantity_num"], 6)
        self.assertIn("不扣库存", prescription["proposal"]["effect"])
        db = SessionLocal()
        try:
            before = self._exam_snapshot(db)
        finally:
            db.close()
        db = SessionLocal()
        try:
            self.assertEqual(self._exam_snapshot(db), before)
        finally:
            db.close()

        self.client.post("/api/staff-miniapp/agent/unlock", headers=self.nurse)
        self._lock(self.customer_id, self.single_id, headers=self.nurse)
        nurse = self._draft(text, {"reply": "都不能办。", "drafts": []}, headers=self.nurse)
        nurse_exam = self._pending(nurse.json(), "exam")
        self.assertEqual([item["name"] for item in nurse_exam[0]["proposal"]["items"]], ["血常规"])
        self.assertEqual(self._pending(nurse.json(), "visit_chart"), [])
        self.assertEqual(self._pending(nurse.json(), "prescription"), [])
        self.assertIn("医生", nurse.json()["reply"])
        self.assertIn("随访页", nurse.json()["reply"])

        report = self._draft("开血常规，检查报告我回头上传，顺便把钱收了", {
            "reply": "报告和钱一起办。",
            "drafts": [],
        })
        self.assertEqual(
            [item["name"] for item in self._pending(report.json(), "exam")[-1]["proposal"]["items"]],
            ["血常规"],
        )
        self.assertIn("检查报告仍在电脑端", report.json()["reply"])
        self.assertIn("对话不收款", report.json()["reply"])
        db = SessionLocal()
        try:
            self.assertEqual(db.query(Payment).count(), before["payments"])
            self.assertEqual(db.query(ExamOrder).count(), before["exams"])
        finally:
            db.close()

        crowded = self._draft("开血常规，打猫三联，还要随访、收款、退款、作废、发药和住院", {
            "reply": "这些都先拒绝。",
            "drafts": [
                {"kind": "followup"}, {"kind": "payment"}, {"kind": "refund"},
                {"kind": "void"}, {"kind": "dispense"}, {"kind": "inpatient"},
            ],
        })
        self.assertEqual(
            [item["name"] for item in self._pending(crowded.json(), "exam")[-1]["proposal"]["items"]],
            ["血常规"],
        )
        self.assertEqual(self._pending(crowded.json(), "vaccine")[-1]["proposal"]["fields"]["item_name"], "猫三联")
        blob = crowded.json()["reply"]
        for phrase in ("随访页", "对话不收款", "对话不退款", "对话不作废", "对话不发药", "住院页"):
            self.assertIn(phrase, blob)

    def test_hallucinated_exam_name_does_not_replace_named_item(self):
        self._lock(self.customer_id, self.single_id)
        drafted = self._draft("开血常规，还有一项全面检查", {
            "reply": "都开上。",
            "drafts": [{"kind": "exam", "items": [{"name": "全面检查"}, {"name": "血常规"}]}],
        })
        card = self._pending(drafted.json(), "exam")[0]
        self.assertEqual([item["name"] for item in card["proposal"]["items"]], ["血常规"])
        self.assertIn("全面检查", drafted.json()["reply"])
        self.assertIn("不在当前门店检查目录", drafted.json()["reply"])
        self.assertFalse(drafted.json()["wrote"])

    def test_chat_replies_replace_draft_cards(self):
        """待确认内容是对话里的短句，不是表单卡。说错了再开口，旧句离开可见线程。"""
        self._lock(self.customer_id, self.single_id)
        db = SessionLocal()
        try:
            before = self._exam_snapshot(db)
        finally:
            db.close()
        solo = self._draft("开血常规", {"reply": "已为你拟好血常规。", "drafts": []})
        self.assertEqual(solo.status_code, 200, solo.text)
        first = self._pending(solo.json(), "exam")[0]
        self.assertEqual(first["proposal"]["display"], "chat")
        self.assertIn("血常规", first["content"])
        self.assertIn("数量", first["content"])
        self.assertIn("单价", first["content"])
        self.assertIn("80", first["content"])
        self.assertIn("点确认才会写入", solo.json()["reply"])
        redo = self._draft("开生化", {"reply": "改成生化。", "drafts": []})
        self.assertEqual(redo.status_code, 200, redo.text)
        current = self._pending(redo.json(), "exam")
        self.assertEqual(len(current), 1)
        self.assertEqual(current[0]["proposal"]["items"][0]["name"], "生化")
        self.assertNotIn(first["id"], [row["id"] for row in redo.json()["messages"]])
        visible = self._message_text(redo.json())
        self.assertIn("开血常规", visible)
        self.assertNotIn("已为你拟好血常规", visible)
        db = SessionLocal()
        try:
            hidden = db.get(StaffAgentMessage, first["id"])
            self.assertEqual(hidden.proposal_status, "dismissed")
            intro = db.query(StaffAgentMessage).filter(
                StaffAgentMessage.content.like("%已为你拟好血常规%"),
            ).one()
            self.assertEqual(intro.proposal_kind, "thread_note")
            self.assertEqual(intro.proposal_status, "retired")
        finally:
            db.close()

        asked = self._draft("开血常规，还要打一个疫苗", {"reply": "血常规先记下。", "drafts": []})
        self.assertEqual(asked.status_code, 200, asked.text)
        exam = self._pending(asked.json(), "exam")[0]
        self.assertEqual(exam["proposal"]["items"][0]["name"], "血常规")
        self.assertEqual(self._pending(asked.json(), "vaccine"), [])
        self.assertIn("目录", asked.json()["reply"])
        clarified = self._draft("猫三联", {
            "reply": "疫苗用猫三联。",
            "drafts": [
                {"kind": "exam", "items": [{"name": "血常规", "quantity": 1}]},
                {"kind": "vaccine", "name": "猫三联"},
            ],
        })
        self.assertEqual(clarified.status_code, 200, clarified.text)
        exams = self._pending(clarified.json(), "exam")
        vaccines = self._pending(clarified.json(), "vaccine")
        self.assertEqual([row["id"] for row in exams], [exam["id"]])
        self.assertEqual(len(vaccines), 1)
        self.assertEqual(vaccines[0]["proposal"]["fields"]["item_name"], "猫三联")
        self.assertIn("猫三联", vaccines[0]["content"])
        self.assertIn("单价", vaccines[0]["content"])

        word = self.client.post(
            "/api/staff-miniapp/agent/messages", json={"text": "确认"}, headers=self.doctor,
        )
        self.assertEqual(word.status_code, 200, word.text)
        self.assertFalse(word.json()["wrote"])
        self.assertIn("不会写入", word.json()["reply"])
        self.assertEqual(self._pending(word.json(), "exam")[0]["id"], exam["id"])
        self.assertEqual(self._pending(word.json(), "vaccine")[0]["id"], vaccines[0]["id"])
        shrug = self._draft("嗯", {
            "reply": "请再说一遍要办理的内容。",
            "drafts": [{"kind": "exam", "items": [{"name": "粪检", "quantity": 1}]}],
        })
        self.assertEqual(shrug.json()["reply"], "请再说一遍要办理的内容。")
        self.assertEqual(self._pending(shrug.json(), "exam")[0]["id"], exam["id"])
        self.assertEqual(self._pending(shrug.json(), "vaccine")[0]["id"], vaccines[0]["id"])
        blank = self.client.post(
            "/api/staff-miniapp/agent/messages", json={"text": "   "}, headers=self.doctor,
        )
        self.assertEqual(blank.status_code, 400, blank.text)

        ambiguous = self.client.post(
            "/api/staff-miniapp/agent/messages", json={"text": "数量改成 3"}, headers=self.doctor,
        )
        self.assertEqual(ambiguous.status_code, 200, ambiguous.text)
        self.assertFalse(ambiguous.json()["wrote"])
        self.assertIn("请说清", ambiguous.json()["reply"])
        self.assertEqual(self._pending(ambiguous.json(), "exam")[0]["id"], exam["id"])
        self.assertEqual(self._pending(ambiguous.json(), "exam")[0]["proposal"]["items"][0]["quantity"], 1)
        self.assertEqual(self._pending(ambiguous.json(), "vaccine")[0]["id"], vaccines[0]["id"])

        changed = self.client.post(
            "/api/staff-miniapp/agent/messages", json={"text": "血常规数量改成 2"}, headers=self.doctor,
        )
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertFalse(changed.json()["wrote"])
        priced_rows = self._pending(changed.json(), "exam")
        self.assertEqual(len(priced_rows), 1)
        self.assertNotEqual(priced_rows[0]["id"], exam["id"])
        self.assertNotIn(exam["id"], [row["id"] for row in changed.json()["messages"]])
        self.assertEqual(priced_rows[0]["proposal"]["items"][0]["quantity"], 2)
        self.assertIn("数量 2", priced_rows[0]["content"])
        self.assertEqual(self._pending(changed.json(), "vaccine")[0]["id"], vaccines[0]["id"])
        priced = self.client.post(
            "/api/staff-miniapp/agent/messages", json={"text": "血常规单价改成 50"}, headers=self.doctor,
        )
        self.assertEqual(priced.status_code, 200, priced.text)
        exam_now = self._pending(priced.json(), "exam")
        self.assertEqual(len(exam_now), 1)
        self.assertEqual(exam_now[0]["proposal"]["items"][0]["quantity"], 2)
        self.assertEqual(exam_now[0]["proposal"]["items"][0]["unit_price"], 50)
        self.assertIn("单价 50", exam_now[0]["content"])
        self.assertEqual(self._pending(priced.json(), "vaccine")[0]["id"], vaccines[0]["id"])
        refused = self.client.post(
            "/api/staff-miniapp/agent/messages", json={"text": "猫三联数量改成 2"}, headers=self.doctor,
        )
        self.assertIn("数量不能改", refused.json()["reply"])
        self.assertFalse(refused.json()["wrote"])
        self.assertEqual(self._pending(refused.json(), "vaccine")[0]["id"], vaccines[0]["id"])
        self.assertEqual(self._pending(refused.json(), "exam")[0]["id"], exam_now[0]["id"])

        saved = self._confirm(exam_now[0]["id"], {})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertTrue(saved.json()["wrote"])
        compact = [
            row for row in saved.json()["messages"]
            if row.get("proposal") and row["proposal"]["kind"] == "exam"
            and row["proposal"]["status"] == "confirmed"
        ][-1]
        self.assertEqual(compact["proposal"]["display"], "compact")
        self.assertEqual(compact["proposal"]["summary"], "已开：血常规")
        self.assertEqual(compact["content"], "已开：血常规")
        self.assertEqual(self._pending(saved.json(), "vaccine")[0]["id"], vaccines[0]["id"])
        db = SessionLocal()
        try:
            exam_row = db.get(ExamOrder, saved.json()["exam_order_id"])
            stored = json.loads(exam_row.items_json)
            self.assertEqual(stored[0]["name"], "血常规")
            self.assertEqual(stored[0].get("quantity", stored[0].get("qty")), 2)
            self.assertEqual(stored[0]["unit_price"], 50)
            line = db.query(InvoiceItem).filter(
                InvoiceItem.ref_type == "exam_order", InvoiceItem.ref_id == exam_row.id,
            ).one()
            self.assertEqual(line.quantity, 2)
            self.assertEqual(line.unit_price, 50)
            self.assertEqual(line.subtotal, 100)
            self.assertEqual(db.query(Vaccination).count(), before["vaccines"])
        finally:
            db.close()
        reloaded = self.client.get("/api/staff-miniapp/agent", headers=self.doctor)
        self.assertEqual(
            [row["proposal"]["summary"] for row in reloaded.json()["messages"]
             if row.get("proposal") and row["proposal"].get("status") == "confirmed"
             and row["proposal"].get("kind") == "exam"][-1],
            "已开：血常规",
        )
        self.assertEqual(self._pending(reloaded.json(), "vaccine")[0]["id"], vaccines[0]["id"])

        typed = self.client.post(
            "/api/staff-miniapp/agent/messages", json={"text": "先不采用"}, headers=self.doctor,
        )
        self.assertEqual(typed.status_code, 200, typed.text)
        self.assertFalse(typed.json()["wrote"])
        self.assertEqual(self._pending(typed.json(), "vaccine"), [])
        self.assertNotIn(vaccines[0]["id"], [row["id"] for row in typed.json()["messages"]])
        self.assertIn("已开：血常规", self._message_text(typed.json()))
        db = SessionLocal()
        try:
            self.assertEqual(db.get(StaffAgentMessage, vaccines[0]["id"]).proposal_status, "dismissed")
            self.assertEqual(db.query(Vaccination).count(), before["vaccines"])
        finally:
            db.close()
        again = self.client.get("/api/staff-miniapp/agent", headers=self.doctor)
        self.assertNotIn(vaccines[0]["id"], [row["id"] for row in again.json()["messages"]])

        chart = self._draft("主诉还在观察", {
            "reply": "记下主诉。",
            "drafts": [{"kind": "visit_chart", "chief_complaint": "还在观察"}],
        })
        chart_id = self._pending(chart.json(), "visit_chart")[0]["id"]
        switched = self._lock(self.customer_id, self.bare_id)
        switched_ids = [row["id"] for row in switched.json()["messages"]]
        self.assertNotIn(chart_id, switched_ids)
        self.assertIn("已开：血常规", self._message_text(switched.json()))
        self.assertIn("主诉还在观察", self._message_text(switched.json()))
        db = SessionLocal()
        try:
            self.assertEqual(db.get(StaffAgentMessage, chart_id).proposal_status, "dismissed")
        finally:
            db.close()
        reopened = self.client.get("/api/staff-miniapp/agent", headers=self.doctor)
        self.assertNotIn(chart_id, [row["id"] for row in reopened.json()["messages"]])
        self.assertNotIn(vaccines[0]["id"], [row["id"] for row in reopened.json()["messages"]])
        self.assertIn("已开：血常规", self._message_text(reopened.json()))

        script = self._draft("开个阿莫西林处方，一次一片口服一天两次三天共六片", {
            "reply": "处方草稿。",
            "drafts": [],
        })
        script_card = self._pending(script.json(), "prescription")[0]
        blocked = self.client.post(
            "/api/staff-miniapp/agent/messages", json={"text": "单价改成 80"}, headers=self.doctor,
        )
        self.assertIn("没有可改的单价", blocked.json()["reply"])
        self.assertEqual(self._pending(blocked.json(), "prescription")[0]["id"], script_card["id"])
        self.client.post("/api/staff-miniapp/agent/clear", headers=self.doctor)

    def test_visit_number_in_chat_updates_the_pending_line(self):
        self._lock(self.customer_id, self.pet_id)
        drafted = self._draft("给豆豆开血常规", {"reply": "先说明病历。", "drafts": []})
        card = self._pending(drafted.json(), "exam")[0]
        self.assertIsNone(card["proposal"]["visit_id"])
        self.assertIn("回复病历号", card["content"])
        edited = self.client.post(
            "/api/staff-miniapp/agent/messages",
            json={"text": f"病历 #{self.edge_visit_id}"},
            headers=self.doctor,
        )
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertFalse(edited.json()["wrote"])
        rows = self._pending(edited.json(), "exam")
        self.assertEqual(len(rows), 1)
        self.assertNotEqual(rows[0]["id"], card["id"])
        self.assertEqual(rows[0]["proposal"]["visit_id"], self.edge_visit_id)
        self.assertIn(f"病历 #{self.edge_visit_id}", rows[0]["content"])
        self.assertNotIn(card["id"], [row["id"] for row in edited.json()["messages"]])
        saved = self._confirm(rows[0]["id"], {})
        self.assertEqual(saved.status_code, 200, saved.text)
        db = SessionLocal()
        try:
            self.assertEqual(db.get(ExamOrder, saved.json()["exam_order_id"]).visit_id, self.edge_visit_id)
        finally:
            db.close()

    def test_same_kind_restatement_keeps_other_pending_kinds(self):
        from app.services.staff_agent import ensure_session, settle_visible_drafts

        self._lock(self.customer_id, self.single_id)
        kinds = [
            "visit_chart", "prescription", "exam", "anesthesia_order", "anesthesia_monitor",
            "grooming", "sales", "vaccine", "deworming", "appointment",
        ]
        db = SessionLocal()
        try:
            session = ensure_session(db, "agent_doctor")
            ids = {}
            for kind in kinds:
                row = StaffAgentMessage(
                    session_id=session.id, role="assistant", content=f"待确认{kind}",
                    proposal_kind=kind, proposal_status="pending",
                    proposal_json=json.dumps({
                        "kind": kind, "items": [{"name": "甲", "drug_name": "甲"}],
                        "fields": {"item_name": "甲", "chief_complaint": "甲", "service_name": "甲"},
                    }, ensure_ascii=False),
                )
                db.add(row)
                db.flush()
                ids[kind] = row.id
            db.commit()
            kept = settle_visible_drafts(db, session, "再开一项检查", [{
                "kind": "exam", "items": [{"name": "乙"}], "fields": {},
            }])
            self.assertEqual([row.get("kind") for row in kept], ["exam"])
            for kind, message_id in ids.items():
                status = db.get(StaffAgentMessage, message_id).proposal_status
                self.assertEqual(status, "dismissed" if kind == "exam" else "pending", kind)
        finally:
            db.close()

    def test_agent_page_uses_chat_actions_not_a_form(self):
        page = (ROOT / "miniapp/pages/staff/agent/agent.wxml").read_text(encoding="utf-8")
        script = (ROOT / "miniapp/pages/staff/agent/agent.js").read_text(encoding="utf-8")
        self.assertNotIn('bindinput="onField"', page)
        self.assertNotIn("draft-field", page)
        self.assertNotIn("先不采用", page)
        self.assertIn("不采用", page)
        self.assertIn("ready-confirm", page)
        self.assertIn("compact-record", page)
        self.assertIn("<textarea", page)
        self.assertIn("wx.showModal", script)
        self.assertIn("确认写入", script)
        self.assertNotIn("onField", script)
        self.assertIn("contentLines", page)
        self.assertIn("bubble-line", page)
        self.assertNotIn("{{item.content || item.proposal.summary}}", page)

    def test_ready_chat_line_breaks_each_item(self):
        """多项各占一行，名称数量单价留在同一行；说明空一行后另起一段。"""
        two = ready_chat_line("exam", {
            "items": [
                {"name": "AI-六分类血常规", "quantity": 1, "unit": "个", "unit_price": 100},
                {"name": "SMT-生化30项检查", "quantity": 1, "unit": "个", "unit_price": 420},
            ],
            "choices": [{"id": 3}, {"id": 1}],
        })
        self.assertEqual(two, "\n".join([
            "AI-六分类血常规，数量 1个，单价 100",
            "SMT-生化30项检查，数量 1个，单价 420",
            "",
            "点确认后写入检查单，不自动收款，不上传报告。",
            "有多份未结束病历（#3、#1），回复病历号后再点确认。",
        ]))
        self.assertEqual(_plain(two, 4000), two)
        self.assertNotIn("；", two)
        item_block, note_block = two.split("\n\n")
        self.assertEqual(item_block.split("\n"), [
            "AI-六分类血常规，数量 1个，单价 100",
            "SMT-生化30项检查，数量 1个，单价 420",
        ])
        self.assertEqual(note_block.split("\n"), [
            "点确认后写入检查单，不自动收款，不上传报告。",
            "有多份未结束病历（#3、#1），回复病历号后再点确认。",
        ])

        single = ready_chat_line("exam", {
            "items": [{"name": "血常规", "quantity": 1, "unit": "次", "unit_price": 80}],
            "visit_id": 7,
        })
        self.assertEqual(single, "\n".join([
            "血常规，数量 1次，单价 80",
            "",
            "点确认后写入检查单，不自动收款，不上传报告。",
            "挂到病历 #7。",
        ]))
        self.assertEqual(single.count("\n\n"), 1)
        self.assertNotIn("\n", single.split("\n\n")[0])
        self.assertIn("数量 1次，单价 80", single.split("\n")[0])

        bare = ready_chat_line("vaccine", {
            "fields": {"item_name": "猫三联", "quantity": 1, "unit_price": 90},
        })
        self.assertEqual(bare, "猫三联，数量 1，单价 90\n\n点确认后开疫苗，不自动收款。")
        self.assertEqual(bare.count("\n\n"), 1)

        deworm = ready_chat_line("deworming", {
            "fields": {"item_name": "体外驱虫", "quantity": 1, "unit_price": 40, "weight_kg": "4.2"},
        })
        self.assertEqual(
            deworm.split("\n\n")[0],
            "体外驱虫，数量 1，单价 40，体重 4.2 公斤",
        )
        self.assertNotIn("\n", deworm.split("\n\n")[0])

        chart = ready_chat_line("visit_chart", {
            "fields": {"chief_complaint": "咳嗽\n两天", "diagnosis": "感冒"},
            "visit_id": 5,
        })
        self.assertEqual(chart, "\n".join([
            "主诉咳嗽 两天",
            "诊断感冒",
            "",
            "点确认后写入病历，不收款。",
            "挂到病历 #5。",
        ]))

        drugs = ready_chat_line("prescription", {
            "items": [
                {
                    "drug_name": "阿莫西林", "route": "口服", "dose_amount": 1, "dose_unit": "片",
                    "times_per_day": 2, "duration_days": "3", "quantity_num": 6, "quantity_unit": "片",
                },
                {
                    "drug_name": "益生菌", "route": "口服", "dose_amount": 1, "dose_unit": "包",
                    "times_per_day": 1, "duration_days": "5", "quantity_num": 5, "quantity_unit": "包",
                },
            ],
            "visit_id": 8,
        })
        drug_lines = drugs.split("\n\n")[0].split("\n")
        self.assertEqual(drug_lines, [
            "阿莫西林，口服，一次1片，一天2次，3天，共6片",
            "益生菌，口服，一次1包，一天1次，5天，共5包",
        ])
        self.assertIn("点确认后只存处方草稿，不扣库存、不收费、不发药。", drugs)

        mixed = ready_chat_line("grooming", {
            "items": [
                {"name": "基础洗澡", "quantity": 1, "unit": "次", "unit_price": 80},
                {"name": "美容喷雾", "quantity": 1, "unit": "瓶", "unit_price": 20},
            ],
            "visit_id": 9,
        })
        self.assertEqual(mixed.split("\n\n")[0].split("\n"), [
            "基础洗澡，数量 1次，单价 80",
            "美容喷雾，数量 1瓶，单价 20",
        ])
        self.assertIn("点确认后开美容单，不自动收款。", mixed)
        self.assertIn("挂到病历 #9。", mixed.split("\n\n")[1])

        anesthesia = ready_chat_line("anesthesia_order", {
            "items": [
                {"drug_name": "丙泊酚", "total_qty": 1, "total_unit": "支", "unit_price": 20},
                {"drug_name": "异氟烷", "total_qty": 2, "total_unit": "瓶", "unit_price": 30},
            ],
        })
        self.assertEqual(anesthesia.split("\n\n")[0].split("\n"), [
            "丙泊酚，数量 1支，单价 20",
            "异氟烷，数量 2瓶，单价 30",
        ])
        self.assertIn("点确认后开麻醉单，不扣库存、不发药。", anesthesia)

        goods = ready_chat_line("sales", {
            "items": [
                {"name": "猫罐头", "quantity": 2, "unit": "罐", "unit_price": 15},
                {"name": "生理盐水", "quantity": 1, "unit": "ml", "unit_price": 10},
            ],
        })
        self.assertEqual(goods.split("\n\n")[0].split("\n"), [
            "猫罐头，数量 2罐，单价 15",
            "生理盐水，数量 1ml，单价 10",
        ])
        self.assertEqual(goods.split("\n\n")[1], "点确认后开商品单，不自动收款。")

        booked = ready_chat_line("appointment", {
            "fields": {
                "service_name": "基础洗澡",
                "appointment_date": "2026-12-02",
                "appointment_time": "14:00",
                "store_label": "横岗店",
            },
        })
        self.assertEqual(
            booked,
            "基础洗澡，2026-12-02 14:00，横岗店\n\n点确认后写入日历，不开单、不收款、不扣库存。",
        )
        self.assertNotIn("\n", booked.split("\n\n")[0])

        self.assertEqual(confirmed_summary("exam", {"items": [{"name": "血常规"}]}), "已开：血常规")
        self.assertEqual(
            confirmed_summary("exam", {"items": [{"name": "血常规"}, {"name": "生化"}]}),
            "已开：血常规、生化",
        )
        self.assertNotIn("\n", confirmed_summary("exam", {"items": [{"name": "血常规"}, {"name": "生化"}]}))

    def test_miniapp_bubble_splits_newlines_into_blocks(self):
        page = (ROOT / "miniapp/pages/staff/agent/agent.wxml").read_text(encoding="utf-8")
        style = (ROOT / "miniapp/pages/staff/agent/agent.wxss").read_text(encoding="utf-8")
        script = (ROOT / "miniapp/pages/staff/agent/agent.js").read_text(encoding="utf-8")
        self.assertEqual(page.count("item.contentLines"), 2)
        self.assertIn("bubble-line", style)
        self.assertIn("is-blank", style)
        self.assertIn("visibleText", script)
        self.assertIn("wx.showModal", script)
        text = ready_chat_line("exam", {
            "items": [
                {"name": "AI-六分类血常规", "quantity": 1, "unit": "个", "unit_price": 100},
                {"name": "SMT-生化30项检查", "quantity": 1, "unit": "个", "unit_price": 420},
            ],
            "choices": [{"id": 3}, {"id": 1}],
        })
        single = ready_chat_line("exam", {
            "items": [{"name": "血常规", "quantity": 1, "unit": "次", "unit_price": 80}],
        })
        node = r"""
const { bubbleLines, visibleText } = require("./miniapp/pages/staff/agent/lines.js");
let raw = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", function (chunk) { raw += chunk; });
process.stdin.on("end", function () {
  const payload = JSON.parse(raw);
  const pending = visibleText({
    content: payload.dense,
    proposal: { status: "pending", summary: payload.two }
  });
  const plain = visibleText({ content: payload.single, proposal: null });
  process.stdout.write(JSON.stringify({
    pending: pending,
    two: bubbleLines(pending),
    one: bubbleLines(plain)
  }));
});
"""
        ran = subprocess.run(
            ["node", "-e", node],
            input=json.dumps({
                "two": text,
                "single": single,
                "dense": "AI-六分类血常规，数量 1个，单价 100；SMT-生化30项检查，数量 1个，单价 420。点确认后写入检查单。",
            }, ensure_ascii=False),
            text=True, capture_output=True, cwd=ROOT, check=False,
        )
        self.assertEqual(ran.returncode, 0, ran.stderr)
        shown = json.loads(ran.stdout)
        self.assertEqual(shown["pending"], text)
        self.assertEqual([row["blank"] for row in shown["two"]], [False, False, True, False, False])
        self.assertEqual(
            [row["text"] for row in shown["two"] if not row["blank"]],
            [
                "AI-六分类血常规，数量 1个，单价 100",
                "SMT-生化30项检查，数量 1个，单价 420",
                "点确认后写入检查单，不自动收款，不上传报告。",
                "有多份未结束病历（#3、#1），回复病历号后再点确认。",
            ],
        )
        self.assertEqual([row["blank"] for row in shown["one"]], [False, True, False])
        self.assertEqual(shown["one"][0]["text"], "血常规，数量 1次，单价 80")
        self.assertNotIn("\n", shown["one"][0]["text"])


if __name__ == "__main__":
    unittest.main()
