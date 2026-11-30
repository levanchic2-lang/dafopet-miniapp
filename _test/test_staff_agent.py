"""员工小程序对话助手：确认前不写病历、不建处方；确认后才落草稿。"""

import os
import sys
import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import timedelta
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
    AdminUser, AuditLog, Customer, Hospitalization, InventoryItem, InventoryTransaction,
    Invoice, InvoiceItem, MedicationAdminLog, Pet, Prescription, PrescriptionItem,
    StaffAgentMessage, StaffAgentSession, Visit,
)
from app.services.staff_agent import controlled_drug_match, is_confirmation_only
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
YESTERDAY = (beijing_today() - timedelta(days=1)).isoformat()
PHONE = "13900001111"


def _visit_snapshot(db, visit_id):
    row = db.get(Visit, visit_id)
    return {
        "chief_complaint": row.chief_complaint or "",
        "physical_exam": row.physical_exam or "",
        "diagnosis": row.diagnosis or "",
        "treatment_plan": row.treatment_plan or "",
        "notes": row.notes or "",
        "status": row.status or "",
    }


def _counts(db, visit_id):
    return {
        "prescriptions": db.query(Prescription).filter(Prescription.visit_id == visit_id).count(),
        "invoices": db.query(Invoice).count(),
        "invoice_items": db.query(InvoiceItem).count(),
        "transactions": db.query(InventoryTransaction).count(),
        "med_logs": db.query(MedicationAdminLog).count(),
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
            other_customer = Customer(name="东环客户", phone="13900002222")
            db.add_all([doctor, nurse, other, boss, customer, other_customer])
            db.flush()
            pet = Pet(customer_id=customer.id, name="豆豆", species="dog", breed="柯基", gender="male", store="横岗店")
            other_pet = Pet(customer_id=other_customer.id, name="东环猫", species="cat", store="东环店")
            db.add_all([pet, other_pet])
            db.flush()
            main_visit = Visit(
                customer_id=customer.id, pet_id=pet.id, visit_date=TODAY, store="横岗店",
                status="open", chief_complaint="原主诉", physical_exam="原体检",
                diagnosis="", treatment_plan="", notes="",
            )
            edge_visit = Visit(
                customer_id=customer.id, pet_id=pet.id, visit_date=TODAY, store="横岗店",
                status="open", chief_complaint="边缘主诉",
            )
            closed_visit = Visit(
                customer_id=customer.id, pet_id=pet.id, visit_date=TODAY, store="横岗店",
                status="closed", chief_complaint="已结束",
            )
            orphan_visit = Visit(
                customer_id=None, pet_id=pet.id, visit_date=TODAY, store="横岗店", status="open",
            )
            old_visit = Visit(
                customer_id=customer.id, pet_id=pet.id, visit_date=YESTERDAY, store="横岗店", status="open",
            )
            other_visit = Visit(
                customer_id=other_customer.id, pet_id=other_pet.id, visit_date=TODAY,
                store="东环店", status="open",
            )
            db.add_all([main_visit, edge_visit, closed_visit, orphan_visit, old_visit, other_visit])
            db.flush()
            db.add(Hospitalization(
                customer_id=customer.id, pet_id=pet.id, visit_id=main_visit.id,
                store="横岗店", status="admitted", reason="测试",
                staff_token="agent-staff-token", owner_token="agent-owner-token",
            ))
            safe = InventoryItem(
                name="阿莫西林片", category="medication", is_controlled=False,
                unit="片", stock_qty=8, sell_price=3, store="横岗店", is_active=True,
            )
            controlled = InventoryItem(
                name="地西泮注射液", category="medication", is_controlled=True,
                aliases=json.dumps(["安定"], ensure_ascii=False),
                unit="支", stock_qty=3, sell_price=12, store="横岗店", is_active=True,
            )
            db.add_all([safe, controlled])
            db.commit()
            cls.customer_id = customer.id
            cls.pet_id = pet.id
            cls.main_visit_id = main_visit.id
            cls.edge_visit_id = edge_visit.id
            cls.closed_visit_id = closed_visit.id
            cls.orphan_visit_id = orphan_visit.id
            cls.old_visit_id = old_visit.id
            cls.other_visit_id = other_visit.id
            cls.safe_item_id = safe.id
            cls.controlled_item_id = controlled.id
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

    @classmethod
    def _login(cls, username, code):
        res = cls.client.post("/api/staff-miniapp/login", json={
            "username": username, "password": "test123456", "code": code,
        })
        assert res.status_code == 200, res.text
        return {"Authorization": f"Bearer {res.json()['token']}"}

    def _state(self, visit_id, headers=None):
        res = self.client.get(f"/api/staff-miniapp/visits/{visit_id}/agent", headers=headers or self.doctor)
        return res

    def _lock(self, visit_id, headers=None):
        state = self._state(visit_id, headers).json()
        res = self.client.post(
            f"/api/staff-miniapp/visits/{visit_id}/agent/lock",
            json={"customer_id": state["identity"]["customer_id"], "pet_id": state["identity"]["pet_id"]},
            headers=headers or self.doctor,
        )
        return res

    def test_confirmation_phrase_and_alias_match(self):
        self.assertTrue(is_confirmation_only("确认"))
        self.assertTrue(is_confirmation_only("是的"))
        self.assertFalse(is_confirmation_only("确认主诉是咳嗽"))
        db = SessionLocal()
        try:
            self.assertEqual(controlled_drug_match(db, "地西泮"), "地西泮注射液")
            self.assertEqual(controlled_drug_match(db, "安定"), "地西泮注射液")
            self.assertIsNone(controlled_drug_match(db, "阿莫西林"))
        finally:
            db.close()

    def test_permissions_store_and_privacy(self):
        denied = self._state(self.main_visit_id, self.nurse)
        self.assertEqual(denied.status_code, 403, denied.text)
        self.assertEqual(self.client.get("/api/staff-miniapp/agent/open-visits", headers=self.nurse).status_code, 403)
        self.assertEqual(self._state(self.main_visit_id, self.other).status_code, 403)
        boss = self._state(self.main_visit_id, self.boss)
        self.assertEqual(boss.status_code, 200, boss.text)
        doctor = self._state(self.main_visit_id)
        self.assertEqual(doctor.status_code, 200, doctor.text)
        body = doctor.json()
        self.assertTrue(body["can_write"])
        closed = self._state(self.closed_visit_id)
        self.assertEqual(closed.status_code, 200, closed.text)
        self.assertFalse(closed.json()["can_write"])
        self.assertFalse(closed.json()["locked"])
        self.assertEqual(body["identity"]["customer_name"], "横岗客户")
        self.assertEqual(body["identity"]["pet_name"], "豆豆")
        self.assertEqual(body["identity"]["pet_species"], "犬")
        blob = json.dumps(body, ensure_ascii=False)
        self.assertNotIn(PHONE, blob)
        self.assertNotIn("phone", blob)
        pet = self.client.get(f"/api/staff-miniapp/pets/{self.pet_id}", headers=self.doctor)
        self.assertTrue(pet.json()["permissions"]["agent"])
        self.assertTrue(pet.json()["permissions"]["consultation"])
        nurse_pet = self.client.get(f"/api/staff-miniapp/pets/{self.pet_id}", headers=self.nurse)
        self.assertFalse(nurse_pet.json()["permissions"]["agent"])

    def test_open_visit_list_is_today_and_same_store(self):
        res = self.client.get("/api/staff-miniapp/agent/open-visits", headers=self.doctor)
        self.assertEqual(res.status_code, 200, res.text)
        ids = {row["id"] for row in res.json()["items"]}
        self.assertIn(self.main_visit_id, ids)
        self.assertIn(self.edge_visit_id, ids)
        self.assertNotIn(self.closed_visit_id, ids)
        self.assertNotIn(self.orphan_visit_id, ids)
        self.assertNotIn(self.old_visit_id, ids)
        self.assertNotIn(self.other_visit_id, ids)
        blob = json.dumps(res.json(), ensure_ascii=False)
        self.assertNotIn(PHONE, blob)

    def test_unlocked_closed_and_unlinked_cannot_write(self):
        db = SessionLocal()
        try:
            before = _visit_snapshot(db, self.old_visit_id)
            before_counts = _counts(db, self.old_visit_id)
        finally:
            db.close()
        unlocked = self.client.post(
            f"/api/staff-miniapp/visits/{self.old_visit_id}/agent/messages",
            json={"text": "主诉咳嗽"}, headers=self.doctor,
        )
        self.assertEqual(unlocked.status_code, 400, unlocked.text)
        self.assertIn("锁定", unlocked.json()["detail"])
        mismatch = self.client.post(
            f"/api/staff-miniapp/visits/{self.old_visit_id}/agent/lock",
            json={"customer_id": 999999, "pet_id": self.pet_id}, headers=self.doctor,
        )
        self.assertEqual(mismatch.status_code, 409, mismatch.text)
        closed = self.client.post(
            f"/api/staff-miniapp/visits/{self.closed_visit_id}/agent/lock",
            json={"customer_id": self.customer_id, "pet_id": self.pet_id}, headers=self.doctor,
        )
        self.assertEqual(closed.status_code, 403, closed.text)
        orphan = self.client.post(
            f"/api/staff-miniapp/visits/{self.orphan_visit_id}/agent/lock",
            json={"customer_id": self.customer_id, "pet_id": self.pet_id}, headers=self.doctor,
        )
        self.assertEqual(orphan.status_code, 400, orphan.text)
        db = SessionLocal()
        try:
            self.assertEqual(_visit_snapshot(db, self.old_visit_id), before)
            self.assertEqual(_counts(db, self.old_visit_id), before_counts)
            self.assertEqual(_visit_snapshot(db, self.closed_visit_id)["chief_complaint"], "已结束")
        finally:
            db.close()

    def test_saying_confirm_and_missing_model_do_not_write(self):
        locked = self._lock(self.edge_visit_id)
        self.assertEqual(locked.status_code, 200, locked.text)
        self.assertTrue(locked.json()["locked"])
        db = SessionLocal()
        try:
            before = _visit_snapshot(db, self.edge_visit_id)
            counts = _counts(db, self.edge_visit_id)
        finally:
            db.close()
        word = self.client.post(
            f"/api/staff-miniapp/visits/{self.edge_visit_id}/agent/messages",
            json={"text": "确认"}, headers=self.doctor,
        )
        self.assertEqual(word.status_code, 200, word.text)
        self.assertFalse(word.json()["wrote_visit"])
        self.assertFalse(word.json()["created_prescription"])
        self.assertIn("不会写入", word.json()["reply"])
        missing = self.client.post(
            f"/api/staff-miniapp/visits/{self.edge_visit_id}/agent/messages",
            json={"text": "主诉改成呕吐一天"}, headers=self.doctor,
        )
        self.assertEqual(missing.status_code, 503, missing.text)
        self.assertIn("没有写入病历", missing.json()["detail"])
        db = SessionLocal()
        try:
            self.assertEqual(_visit_snapshot(db, self.edge_visit_id), before)
            self.assertEqual(_counts(db, self.edge_visit_id), counts)
        finally:
            db.close()

    def test_draft_then_page_confirm_writes_visit_and_prescription_only(self):
        locked = self._lock(self.main_visit_id)
        self.assertEqual(locked.status_code, 200, locked.text)
        db = SessionLocal()
        try:
            before = _visit_snapshot(db, self.main_visit_id)
            counts = _counts(db, self.main_visit_id)
            stock = float(db.get(InventoryItem, self.safe_item_id).stock_qty)
            controlled_stock = float(db.get(InventoryItem, self.controlled_item_id).stock_qty)
        finally:
            db.close()

        captured = {}

        async def fake_generate(**kwargs):
            captured["messages"] = kwargs["messages"]
            return ({
                "reply": "已按口述整理。",
                "visit_draft": {
                    "chief_complaint": "咳嗽两天",
                    "physical_exam": "体温 38.6",
                    "diagnosis": "疑似上呼吸道感染",
                    "treatment_plan": "对症处理",
                    "notes": "今晚观察食欲",
                },
                "prescription_draft": {
                    "notes": "随餐",
                    "items": [
                        {
                            "drug_name": "阿莫西林", "route": "口服", "dose_amount": 1,
                            "dose_unit": "片", "times_per_day": 2, "duration_days": "5",
                            "instructions": "随餐喂服", "quantity_num": 10, "quantity_unit": "片",
                            "item_id": self.safe_item_id,
                        },
                        {
                            "drug_name": "地西泮", "route": "口服", "dose_amount": 1,
                            "dose_unit": "片", "times_per_day": 1, "duration_days": "3",
                            "instructions": "不要开", "quantity_num": 3, "quantity_unit": "片",
                        },
                    ],
                },
            }, "{}", "")

        def fake_client():
            return object(), "test-model", "test", False

        with patch("app.services.report_llm.report_llm_configured", return_value=True), \
             patch("app.services.report_llm.report_text_client_model", side_effect=fake_client), \
             patch("app.services.report_llm.generate_json_object", side_effect=fake_generate):
            drafted = self.client.post(
                f"/api/staff-miniapp/visits/{self.main_visit_id}/agent/messages",
                json={"text": "咳嗽两天，体温三十八点六，考虑上呼吸道感染。阿莫西林一次一片一天两次五天共十片。另外地西泮不要开。"},
                headers=self.doctor,
            )
        self.assertEqual(drafted.status_code, 200, drafted.text)
        payload_blob = json.dumps(captured["messages"], ensure_ascii=False)
        self.assertNotIn(PHONE, payload_blob)
        body = drafted.json()
        self.assertFalse(body["wrote_visit"])
        self.assertFalse(body["created_prescription"])
        self.assertIn("管控", body["reply"])
        proposals = [row["proposal"] for row in body["messages"] if row.get("proposal")]
        visit_cards = [row for row in proposals if row["kind"] == "visit_fields" and row["status"] == "pending"]
        rx_cards = [row for row in proposals if row["kind"] == "prescription" and row["status"] == "pending"]
        self.assertEqual(len(visit_cards), 1)
        self.assertEqual(len(rx_cards), 1)
        self.assertEqual([item["drug_name"] for item in rx_cards[0]["items"]], ["阿莫西林"])
        db = SessionLocal()
        try:
            self.assertEqual(_visit_snapshot(db, self.main_visit_id), before)
            self.assertEqual(_counts(db, self.main_visit_id), counts)
        finally:
            db.close()

        visit_message_id = next(
            row["id"] for row in body["messages"]
            if row.get("proposal") and row["proposal"]["kind"] == "visit_fields"
        )
        wrong_patient = self.client.post(
            f"/api/staff-miniapp/visits/{self.main_visit_id}/agent/proposals/{visit_message_id}/confirm-visit",
            json={
                "customer_id": 999999, "pet_id": self.pet_id,
                "chief_complaint": "不该写上", "physical_exam": "不该写上",
                "diagnosis": "不该写上", "treatment_plan": "不该写上", "notes": "不该写上",
            },
            headers=self.doctor,
        )
        self.assertEqual(wrong_patient.status_code, 409, wrong_patient.text)
        confirmed = self.client.post(
            f"/api/staff-miniapp/visits/{self.main_visit_id}/agent/proposals/{visit_message_id}/confirm-visit",
            json={
                "customer_id": self.customer_id, "pet_id": self.pet_id,
                "chief_complaint": "咳嗽两天，夜间加重", "physical_exam": "体温 38.6",
                "diagnosis": "疑似上呼吸道感染", "treatment_plan": "对症处理",
                "notes": "今晚观察食欲",
            },
            headers=self.doctor,
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        db = SessionLocal()
        try:
            saved = _visit_snapshot(db, self.main_visit_id)
            self.assertEqual(saved["chief_complaint"], "咳嗽两天，夜间加重")
            self.assertEqual(saved["diagnosis"], "疑似上呼吸道感染")
            self.assertEqual(saved["status"], "open")
            self.assertEqual(_counts(db, self.main_visit_id)["prescriptions"], counts["prescriptions"])
        finally:
            db.close()
        again = self.client.post(
            f"/api/staff-miniapp/visits/{self.main_visit_id}/agent/proposals/{visit_message_id}/confirm-visit",
            json={
                "customer_id": self.customer_id, "pet_id": self.pet_id,
                "chief_complaint": "不该覆盖", "physical_exam": "不该覆盖",
                "diagnosis": "不该覆盖", "treatment_plan": "不该覆盖", "notes": "不该覆盖",
            },
            headers=self.doctor,
        )
        self.assertEqual(again.status_code, 200, again.text)
        db = SessionLocal()
        try:
            self.assertEqual(db.get(Visit, self.main_visit_id).chief_complaint, "咳嗽两天，夜间加重")
        finally:
            db.close()

        rx_message_id = next(
            row["id"] for row in body["messages"]
            if row.get("proposal") and row["proposal"]["kind"] == "prescription"
        )
        rx = self.client.post(
            f"/api/staff-miniapp/visits/{self.main_visit_id}/agent/proposals/{rx_message_id}/confirm-prescription",
            json={
                "customer_id": self.customer_id, "pet_id": self.pet_id, "notes": "随餐",
                "items": [{
                    "drug_name": "阿莫西林", "route": "口服", "dose_amount": "1",
                    "dose_unit": "片", "times_per_day": "2", "duration_days": "5",
                    "instructions": "随餐喂服", "quantity_num": "12", "quantity_unit": "片",
                    "item_id": self.safe_item_id, "unit_price": 88,
                }],
            },
            headers=self.doctor,
        )
        self.assertEqual(rx.status_code, 200, rx.text)
        self.assertEqual(rx.json()["status"], "draft")
        prescription_id = rx.json()["prescription_id"]
        db = SessionLocal()
        try:
            presc = db.get(Prescription, prescription_id)
            self.assertEqual(presc.status, "draft")
            self.assertEqual(presc.visit_id, self.main_visit_id)
            self.assertEqual(presc.customer_id, self.customer_id)
            self.assertEqual(presc.pet_id, self.pet_id)
            self.assertEqual(float(presc.total_amount or 0), 0)
            self.assertEqual(len(presc.items), 1)
            item = presc.items[0]
            self.assertIsNone(item.item_id)
            self.assertEqual(item.drug_name, "阿莫西林")
            self.assertEqual(item.drug_type, "口服")
            self.assertEqual(item.dose_amount, 1)
            self.assertEqual(item.dose_unit, "片")
            self.assertEqual(item.times_per_day, 2)
            self.assertEqual(item.duration_days, "5")
            self.assertEqual(item.instructions, "随餐喂服")
            self.assertEqual(item.quantity_num, 12)
            self.assertEqual(float(item.unit_price or 0), 0)
            self.assertEqual(float(item.subtotal or 0), 0)
            self.assertEqual(db.get(InventoryItem, self.safe_item_id).stock_qty, stock)
            self.assertEqual(db.get(InventoryItem, self.controlled_item_id).stock_qty, controlled_stock)
            after = _counts(db, self.main_visit_id)
            self.assertEqual(after["prescriptions"], counts["prescriptions"] + 1)
            self.assertEqual(after["invoices"], counts["invoices"])
            self.assertEqual(after["invoice_items"], counts["invoice_items"])
            self.assertEqual(after["transactions"], counts["transactions"])
            self.assertEqual(after["med_logs"], counts["med_logs"])
            audit = db.query(AuditLog).filter(AuditLog.action == "staff_miniapp_agent_confirm_prescription").one()
            self.assertNotIn(PHONE, audit.detail or "")
            self.assertNotIn("横岗客户", audit.detail or "")
        finally:
            db.close()

        word = self.client.post(
            f"/api/staff-miniapp/visits/{self.main_visit_id}/agent/messages",
            json={"text": "确认"}, headers=self.doctor,
        )
        self.assertEqual(word.status_code, 200, word.text)
        repeat = self.client.post(
            f"/api/staff-miniapp/visits/{self.main_visit_id}/agent/proposals/{rx_message_id}/confirm-prescription",
            json={
                "customer_id": self.customer_id, "pet_id": self.pet_id,
                "items": [{
                    "drug_name": "阿莫西林", "route": "口服", "dose_amount": 1,
                    "dose_unit": "片", "times_per_day": 2, "duration_days": "5",
                    "instructions": "随餐喂服", "quantity_num": 12, "quantity_unit": "片",
                }],
            },
            headers=self.doctor,
        )
        self.assertEqual(repeat.status_code, 200, repeat.text)
        self.assertTrue(repeat.json()["already"])
        db = SessionLocal()
        try:
            self.assertEqual(_counts(db, self.main_visit_id)["prescriptions"], counts["prescriptions"] + 1)
            self.assertEqual(db.get(Visit, self.main_visit_id).chief_complaint, "咳嗽两天，夜间加重")
            session = db.query(StaffAgentSession).filter_by(visit_id=self.main_visit_id).one()
            sneaky = StaffAgentMessage(
                session_id=session.id, role="assistant", proposal_kind="prescription",
                proposal_status="pending",
                proposal_json=json.dumps({"notes": "", "items": [{
                    "drug_name": "地西泮", "route": "口服", "dose_amount": 1, "dose_unit": "片",
                    "times_per_day": 1, "duration_days": "1", "instructions": "",
                    "quantity_num": 1, "quantity_unit": "片",
                }]}, ensure_ascii=False),
            )
            db.add(sneaky)
            db.commit()
            sneaky_id = sneaky.id
        finally:
            db.close()
        blocked = self.client.post(
            f"/api/staff-miniapp/visits/{self.main_visit_id}/agent/proposals/{sneaky_id}/confirm-prescription",
            json={
                "customer_id": self.customer_id, "pet_id": self.pet_id,
                "items": [{
                    "drug_name": "地西泮", "route": "口服", "dose_amount": 1, "dose_unit": "片",
                    "times_per_day": 1, "duration_days": "1", "instructions": "手开",
                    "quantity_num": 1, "quantity_unit": "片",
                }],
            },
            headers=self.doctor,
        )
        self.assertEqual(blocked.status_code, 400, blocked.text)
        self.assertIn("管控", blocked.json()["detail"])
        db = SessionLocal()
        try:
            self.assertEqual(_counts(db, self.main_visit_id)["prescriptions"], counts["prescriptions"] + 1)
            self.assertEqual(db.get(InventoryItem, self.controlled_item_id).stock_qty, controlled_stock)
            issued = db.query(Prescription).filter(
                Prescription.visit_id == self.main_visit_id, Prescription.status == "issued",
            ).count()
            self.assertEqual(issued, 0)
            saved_item = db.query(PrescriptionItem).filter_by(prescription_id=prescription_id).one()
            self.assertIsNone(saved_item.item_id)
        finally:
            db.close()

    def test_transcribe_returns_text_without_writing(self):
        locked = self._lock(self.main_visit_id)
        self.assertEqual(locked.status_code, 200, locked.text)
        db = SessionLocal()
        try:
            before = _visit_snapshot(db, self.main_visit_id)
            prescriptions = _counts(db, self.main_visit_id)["prescriptions"]
        finally:
            db.close()
        missing = self.client.post(
            f"/api/staff-miniapp/visits/{self.main_visit_id}/agent/transcribe",
            files={"file": ("talk.mp3", b"not-audio", "audio/mpeg")},
            headers=self.doctor,
        )
        self.assertEqual(missing.status_code, 400, missing.text)
        self.assertIn("转写", missing.json()["detail"])
        seen = {}

        async def fake_transcribe(path):
            seen["path"] = path
            return {"ok": True, "text": "体温正常，咳嗽两天"}

        with patch("app.services.visit_consultation_ai.speech_transcription_configured", return_value=True), \
             patch("app.services.visit_consultation_ai.transcribe_visit_audio", side_effect=fake_transcribe):
            ok = self.client.post(
                f"/api/staff-miniapp/visits/{self.main_visit_id}/agent/transcribe",
                files={"file": ("talk.mp3", b"not-audio", "audio/mpeg")},
                headers=self.doctor,
            )
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(ok.json()["text"], "体温正常，咳嗽两天")
        self.assertFalse(ok.json()["wrote_visit"])
        self.assertFalse(Path(seen["path"]).exists())
        db = SessionLocal()
        try:
            self.assertEqual(_visit_snapshot(db, self.main_visit_id), before)
            self.assertEqual(db.query(Prescription).filter_by(visit_id=self.main_visit_id).count(), prescriptions)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
