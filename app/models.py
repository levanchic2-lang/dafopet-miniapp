from __future__ import annotations

import enum
import json
from datetime import datetime
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from typing import Optional
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class ApplicationStatus(str, enum.Enum):
    draft = "draft"
    pending_ai = "pending_ai"
    pending_manual = "pending_manual"
    pre_approved = "pre_approved"
    approved = "approved"
    scheduled = "scheduled"
    no_show = "no_show"
    cancelled = "cancelled"
    rejected = "rejected"
    arrived_verified = "arrived_verified"
    surgery_completed = "surgery_completed"
    # 提交满 3 个月仍未完成手术，且没有未到期的手术预约。
    quarantined = "quarantined"
    # 救助人已更新近照重新申请，等待员工放行。通过后直接可预约。
    quarantine_restart_pending = "quarantine_restart_pending"


class AppointmentCategory(str, enum.Enum):
    tnr = "tnr"
    outpatient = "outpatient"
    surgery = "surgery"
    beauty = "beauty"
    # 保留旧值以兼容历史数据
    grooming = "grooming"
    washcare = "washcare"


class AppointmentStatus(str, enum.Enum):
    pending = "pending"
    confirmed = "confirmed"
    arrived = "arrived"
    completed = "completed"
    cancelled = "cancelled"
    no_show = "no_show"


class MediaKind(str, enum.Enum):
    application_image = "application_image"
    application_video = "application_video"
    surgery_before = "surgery_before"
    surgery_after = "surgery_after"


class Application(Base):
    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    applicant_name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(40))
    # 小程序订阅消息：申请人 openid（用于推送审核/手术结果）
    wechat_openid: Mapped[str] = mapped_column(String(64), default="")
    # 数据来源：miniapp=小程序申请，history_excel=早期表格人工导入
    data_origin: Mapped[str] = mapped_column(String(30), default="miniapp")
    # 预约信息
    clinic_store: Mapped[str] = mapped_column(String(80), default="")  # 东环店/横岗店
    appointment_at: Mapped[str] = mapped_column(String(40), default="")  # YYYY-MM-DD（仅日期；历史数据可能含时间）
    # 客户定位（可选）
    location_lat: Mapped[str] = mapped_column(String(32), default="")
    location_lng: Mapped[str] = mapped_column(String(32), default="")
    location_address: Mapped[str] = mapped_column(String(500), default="")
    # 身份证号（敏感信息：后台需脱敏展示）
    id_number: Mapped[str] = mapped_column(String(40), default="")
    # 术后打算：申请人勾选的固定中文选项全文（与网页/小程序下拉一致）
    post_surgery_plan: Mapped[str] = mapped_column(String(120), default="")
    address: Mapped[str] = mapped_column(String(500))
    cat_nickname: Mapped[str] = mapped_column(String(120), default="")
    cat_gender: Mapped[str] = mapped_column(String(10))  # male / female / unknown
    cat_breed: Mapped[str] = mapped_column(String(80), default="")        # 品种（猫为主，可空）
    cat_color: Mapped[str] = mapped_column(String(80), default="")        # 毛色 / 颜色描述
    age_estimate: Mapped[str] = mapped_column(String(80), default="")
    weight_estimate: Mapped[str] = mapped_column(String(80), default="")
    health_note: Mapped[str] = mapped_column(Text, default="")
    # 缝合记录。新申请固定 external（皮外）。intradermal 只留在历史申请里，接口不再写入。
    suture_preference: Mapped[str] = mapped_column(String(20), default="external")
    agree_ear_tip: Mapped[bool] = mapped_column(Boolean, default=True)
    agree_no_pet_fraud: Mapped[bool] = mapped_column(Boolean, default=True)

    status: Mapped[str] = mapped_column(String(40), default=ApplicationStatus.pending_ai.value)
    ai_raw_json: Mapped[str] = mapped_column(Text, default="")
    ai_is_likely_stray = mapped_column(Boolean, nullable=True)
    ai_confidence = mapped_column(Float, nullable=True)
    reject_reason: Mapped[str] = mapped_column(Text, default="")

    staff_cat_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    showcase_consent: Mapped[bool] = mapped_column(Boolean, default=False)

    # 代申请信息
    is_proxy: Mapped[bool] = mapped_column(Boolean, default=False)
    proxy_name: Mapped[str] = mapped_column(String(120), default="")
    proxy_phone: Mapped[str] = mapped_column(String(40), default="")
    proxy_relation: Mapped[str] = mapped_column(String(40), default="")

    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)

    # 3 个月隔离从提交时刻起算。重新申请通过后 submitted_at 重置，original_submitted_at 保留首次提交。
    submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)
    original_submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)
    quarantined_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)
    status_before_quarantine: Mapped[str] = mapped_column(String(40), default="")
    restart_reject_reason: Mapped[str] = mapped_column(Text, default="")
    restart_draft_json: Mapped[str] = mapped_column(Text, default="")
    restart_count: Mapped[int] = mapped_column(Integer, default=0)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    media = relationship("MediaFile", back_populates="application", cascade="all, delete-orphan")
    notifications = relationship("NotificationLog", back_populates="application", cascade="all, delete-orphan")
    appointments = relationship("Appointment", back_populates="application")
    revisions = relationship(
        "ApplicationRevision",
        back_populates="application",
        cascade="all, delete-orphan",
        order_by="ApplicationRevision.id.asc()",
    )

    def latest_restart_snapshot(self) -> dict:
        rows = list(self.revisions or [])
        if not rows:
            return {}
        try:
            data = json.loads(rows[-1].snapshot_json or "{}")
        except (TypeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}


class Appointment(Base):
    __tablename__ = "appointments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    wechat_openid: Mapped[str] = mapped_column(String(64), default="")
    category: Mapped[str] = mapped_column(String(40), default=AppointmentCategory.outpatient.value)
    status: Mapped[str] = mapped_column(String(40), default=AppointmentStatus.pending.value)
    service_name: Mapped[str] = mapped_column(String(120), default="")
    customer_name: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    pet_name: Mapped[str] = mapped_column(String(120), default="")
    pet_gender: Mapped[str] = mapped_column(String(20), default="")
    store: Mapped[str] = mapped_column(String(120), default="")
    # 客户在预约页确认换店后，预约门店和申请门店不一致。员工改约不写这个标记。
    store_mismatch: Mapped[bool] = mapped_column(Boolean, default=False)
    appointment_date: Mapped[str] = mapped_column(String(20), default="")
    appointment_time: Mapped[str] = mapped_column(String(20), default="")
    duration_minutes: Mapped[int] = mapped_column(Integer, default=30)
    source: Mapped[str] = mapped_column(String(40), default="admin")
    notes: Mapped[str] = mapped_column(Text, default="")
    # 美容专用附加字段（nullable，其他类型为空）
    pet_size        = mapped_column(String(40),  nullable=True, default=None)
    coat_length     = mapped_column(String(20),  nullable=True, default=None)
    addon_services  = mapped_column(String(200), nullable=True, default=None)
    related_application_id = mapped_column(ForeignKey("applications.id", ondelete="SET NULL"), nullable=True)
    # 代预约信息
    is_proxy: Mapped[bool] = mapped_column(Boolean, default=False)
    proxy_name: Mapped[str] = mapped_column(String(120), default="")
    proxy_phone: Mapped[str] = mapped_column(String(40), default="")
    proxy_relation: Mapped[str] = mapped_column(String(40), default="")  # 家人/朋友/员工代录/其他

    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)

    # 开始前 15 分钟企微提醒：推过一次即记时间，避免重复推
    reminder_pushed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    application = relationship("Application", back_populates="appointments")


class MediaFile(Base):
    __tablename__ = "media_files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(40))
    stored_path: Mapped[str] = mapped_column(String(512))
    original_name: Mapped[str] = mapped_column(String(255), default="")
    # 重新申请后，旧照片保留但不作为当前资料。
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    restart_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    superseded_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    application = relationship("Application", back_populates="media")


class ApplicationRevision(Base):
    """重新申请前的字段与照片快照。只追加，不覆盖历史。"""

    __tablename__ = "application_revisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(40), default="quarantine_restart")
    snapshot_json: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    application = relationship("Application", back_populates="revisions")


class NotificationLog(Base):
    __tablename__ = "notification_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    application_id: Mapped[Optional[int]] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), nullable=True, default=None)
    channel: Mapped[str] = mapped_column(String(40))  # email / log / wechat_miniapp
    payload: Mapped[str] = mapped_column(Text, default="")
    success: Mapped[bool] = mapped_column(Boolean, default=True)
    # 失败时也要能按事件检索；旧行留空，新推送都会写入。
    event_type: Mapped[str] = mapped_column(String(40), default="")
    appointment_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    application = relationship("Application", back_populates="notifications", foreign_keys=[application_id])


class WechatSubscribeGrant(Base):
    """小程序订阅消息授权台账：按 openid + 模板记最近结果和剩余可发次数。

    一次性订阅每点一次「允许」加 1 次；发送成功扣 1；43101 清零并标未授权。
    """

    __tablename__ = "wechat_subscribe_grants"
    __table_args__ = (
        UniqueConstraint("openid", "template_id", name="uq_wechat_subscribe_openid_tmpl"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    openid: Mapped[str] = mapped_column(String(64), default="")
    template_id: Mapped[str] = mapped_column(String(80), default="")
    template_key: Mapped[str] = mapped_column(String(40), default="")
    last_status: Mapped[str] = mapped_column(String(20), default="")
    available_count: Mapped[int] = mapped_column(Integer, default=0)
    scene: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    action: Mapped[str] = mapped_column(String(80))  # manual_approve / reject / surgery_done ...
    actor: Mapped[str] = mapped_column(String(80), default="admin")
    application_id = mapped_column(Integer, nullable=True)
    ip: Mapped[str] = mapped_column(String(80), default="")
    user_agent: Mapped[str] = mapped_column(String(300), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class FeedbackStatus(str, enum.Enum):
    pending = "pending"
    resolved = "resolved"


class Feedback(Base):
    __tablename__ = "feedback"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    openid: Mapped[str] = mapped_column(String(64), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="pending")
    admin_note: Mapped[str] = mapped_column(Text, default="")
    image_paths: Mapped[str] = mapped_column(Text, default="")  # JSON list of stored paths
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    resolved_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, default=None)


class StaffStatus(str, enum.Enum):
    probation = "probation"   # 试用中
    active = "active"         # 在职
    resigned = "resigned"     # 离职


class ContractType(str, enum.Enum):
    formal = "formal"         # 正式合同
    probation = "probation"   # 试用期合同
    parttime = "parttime"     # 兼职合同
    labor = "labor"           # 劳务合同


class Staff(Base):
    __tablename__ = "staff"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80))
    gender: Mapped[str] = mapped_column(String(10), default="")          # male / female
    birthday: Mapped[str] = mapped_column(String(20), default="")        # YYYY-MM-DD
    phone: Mapped[str] = mapped_column(String(40), default="")
    id_number: Mapped[str] = mapped_column(String(40), default="")
    store: Mapped[str] = mapped_column(String(80), default="")           # 东环店 / 横岗店
    position: Mapped[str] = mapped_column(String(80), default="")        # 前台/医生/美容师/助理/其他
    hire_date: Mapped[str] = mapped_column(String(20), default="")       # YYYY-MM-DD
    probation_end_date: Mapped[str] = mapped_column(String(20), default="")
    status: Mapped[str] = mapped_column(String(20), default=StaffStatus.active.value)
    resign_date: Mapped[str] = mapped_column(String(20), default="")
    resign_reason: Mapped[str] = mapped_column(Text, default="")
    emergency_contact_name: Mapped[str] = mapped_column(String(80), default="")
    emergency_contact_phone: Mapped[str] = mapped_column(String(40), default="")
    emergency_contact_relation: Mapped[str] = mapped_column(String(40), default="")
    admin_user_id = mapped_column(ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    admin_user = relationship("AdminUser", backref="staff_profile", foreign_keys=[admin_user_id])
    contracts = relationship("Contract", back_populates="staff", cascade="all, delete-orphan")


class Contract(Base):
    __tablename__ = "contracts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    staff_id: Mapped[int] = mapped_column(ForeignKey("staff.id", ondelete="CASCADE"))
    contract_type: Mapped[str] = mapped_column(String(20), default=ContractType.formal.value)
    start_date: Mapped[str] = mapped_column(String(20), default="")     # YYYY-MM-DD
    end_date: Mapped[str] = mapped_column(String(20), default="")       # 空=无固定期限
    file_path: Mapped[str] = mapped_column(String(512), default="")
    original_filename: Mapped[str] = mapped_column(String(255), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    staff = relationship("Staff", back_populates="contracts")


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    # 备用手机号（一个客户可能有多个号码 — 老公/老婆/家人 等），CSV 存储
    phones_extra: Mapped[str] = mapped_column(String(500), default="")
    wechat_openid: Mapped[str] = mapped_column(String(64), default="")
    id_number: Mapped[str] = mapped_column(String(40), default="")
    address: Mapped[str] = mapped_column(String(500), default="")
    source: Mapped[str] = mapped_column(String(40), default="")   # tnr / outpatient / beauty / surgery / manual
    notes: Mapped[str] = mapped_column(Text, default="")
    # 已付收费单净额。NULL 表示尚未回填；计算见 app/services/customer_spend.py。
    lifetime_spend: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    # JSON：{"东环店": 10.0, "横岗店": 20.0}，只存有金额的门店。
    lifetime_spend_stores: Mapped[str] = mapped_column(Text, default="")
    # 员工内购档案：True 时单价按进价填、所有业绩/收入报表排除
    is_internal: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    # 关联的员工（可选，用于内购报表归属）
    internal_staff_id: Mapped[int] = mapped_column(ForeignKey("staff.id", ondelete="SET NULL"), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    pets = relationship("Pet", back_populates="customer", cascade="all, delete-orphan")


class SmsVerificationCode(Base):
    """短信验证码。明文不落库，两个 worker 共用这一张表。"""
    __tablename__ = "sms_verification_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    phone: Mapped[str] = mapped_column(String(20), default="", index=True)
    purpose: Mapped[str] = mapped_column(String(40), default="customer_binding", index=True)
    code_hash: Mapped[str] = mapped_column(String(64), default="")
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    used: Mapped[bool] = mapped_column(Boolean, default=False)
    client_ip: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class Pet(Base):
    __tablename__ = "pets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(120), default="")
    species: Mapped[str] = mapped_column(String(40), default="cat")   # cat / dog / other
    breed: Mapped[str] = mapped_column(String(80), default="")
    gender: Mapped[str] = mapped_column(String(10), default="unknown")  # male / female / unknown
    birthday_estimate: Mapped[str] = mapped_column(String(40), default="")
    is_neutered: Mapped[bool] = mapped_column(Boolean, default=False)
    color_pattern: Mapped[str] = mapped_column(String(80), default="")
    is_stray: Mapped[bool] = mapped_column(Boolean, default=False)
    microchip_id: Mapped[str] = mapped_column(String(40), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    # 新版客户档案中心化所需字段
    store: Mapped[str] = mapped_column(String(40), default="")              # 短名：东环店/横岗店
    medical_record_no: Mapped[str] = mapped_column(String(40), default="")  # 病历号 DC2605xxxxx / HC2605xxxxx
    life_status: Mapped[str] = mapped_column(String(20), default="alive")   # alive / deceased
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    customer = relationship("Customer", back_populates="pets")


class Prescription(Base):
    __tablename__ = "prescriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    visit_id = mapped_column(ForeignKey("visits.id", ondelete="SET NULL"), nullable=True, default=None)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None)
    prescribed_date: Mapped[str] = mapped_column(String(20), default="")
    vet_name: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft / issued / dispensed / voided
    total_amount: Mapped[float] = mapped_column(Float, default=0.0)
    # 打包价（整单议价总额）：>0 时收费单按此价出（保留明细 + 加一行差额调整）；0=按明细合计
    package_price: Mapped[float] = mapped_column(Float, default=0.0)
    notes: Mapped[str] = mapped_column(Text, default="")
    voided_by:  Mapped[str] = mapped_column(String(80), default="")
    voided_at:  Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    void_reason: Mapped[str] = mapped_column(String(200), default="")
    # M2 助理"已配齐"动作 — 标记客户带药取走 / 出院前配药完成
    dispensed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    dispensed_by: Mapped[str] = mapped_column(String(80), default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    items = relationship("PrescriptionItem", back_populates="prescription", cascade="all, delete-orphan")
    customer = relationship("Customer", foreign_keys=[customer_id], backref="prescriptions")
    pet = relationship("Pet", foreign_keys=[pet_id], backref="prescriptions")


class PrescriptionItem(Base):
    __tablename__ = "prescription_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    prescription_id: Mapped[int] = mapped_column(ForeignKey("prescriptions.id", ondelete="CASCADE"))
    item_id = mapped_column(ForeignKey("inventory_items.id", ondelete="SET NULL"), nullable=True, default=None)
    drug_name: Mapped[str] = mapped_column(String(120), default="")
    drug_type: Mapped[str] = mapped_column(String(40), default="")  # 给药途径默认留空，须医生主动选（避免静默落口服）
    dosage: Mapped[str] = mapped_column(String(80), default="")
    frequency: Mapped[str] = mapped_column(String(80), default="")
    duration_days: Mapped[str] = mapped_column(String(40), default="")
    quantity_num: Mapped[float] = mapped_column(Float, default=1.0)   # 数量（数字）
    quantity: Mapped[str] = mapped_column(String(40), default="")     # 显示用（如 14片）
    unit_price: Mapped[float] = mapped_column(Float, default=0.0)
    subtotal: Mapped[float] = mapped_column(Float, default=0.0)
    instructions: Mapped[str] = mapped_column(Text, default="")
    # ── 细化字段（与库存单位关联） ──
    dose_amount: Mapped[float] = mapped_column(Float, default=0.0)        # 单次用量数字
    dose_unit: Mapped[str] = mapped_column(String(20), default="")        # 单次用量单位 (ml/mg/片)
    times_per_day: Mapped[float] = mapped_column(Float, default=0.0)      # 次/天
    item_unit: Mapped[str] = mapped_column(String(20), default="")        # 出库单位（粒/支/盒）
    print_note: Mapped[str] = mapped_column(Text, default="")             # 打印备注（客户可见）
    # 住院发药定时（CSV 时刻表 "08:00,14:00,20:00"）；为空则不生成发药任务
    schedule_times: Mapped[str] = mapped_column(String(200), default="")

    prescription = relationship("Prescription", back_populates="items")
    inventory_item = relationship("InventoryItem", foreign_keys=[item_id])


class SalesOrder(Base):
    __tablename__ = "sales_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    visit_id = mapped_column(ForeignKey("visits.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None)
    order_date: Mapped[str] = mapped_column(String(20), default="")
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending / paid / cancelled / voided
    total_amount: Mapped[float] = mapped_column(Float, default=0.0)
    payment_method: Mapped[str] = mapped_column(String(40), default="")  # 现金/微信/支付宝/挂账
    notes: Mapped[str] = mapped_column(Text, default="")
    voided_by:  Mapped[str] = mapped_column(String(80), default="")
    voided_at:  Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    void_reason: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    items = relationship("SalesOrderItem", back_populates="order", cascade="all, delete-orphan")
    customer = relationship("Customer", foreign_keys=[customer_id], backref="sales_orders")


class SalesOrderItem(Base):
    __tablename__ = "sales_order_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("sales_orders.id", ondelete="CASCADE"))
    item_id = mapped_column(ForeignKey("inventory_items.id", ondelete="SET NULL"), nullable=True, default=None)
    item_name: Mapped[str] = mapped_column(String(120), default="")
    item_type: Mapped[str] = mapped_column(String(40), default="product")  # product/service/medication/vaccine
    unit_price: Mapped[float] = mapped_column(Float, default=0.0)
    quantity: Mapped[float] = mapped_column(Float, default=1.0)
    subtotal: Mapped[float] = mapped_column(Float, default=0.0)
    notes: Mapped[str] = mapped_column(String(200), default="")

    order = relationship("SalesOrder", back_populates="items")
    inventory_item = relationship("InventoryItem", foreign_keys=[item_id])


class Visit(Base):
    __tablename__ = "visits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None)
    appointment_id = mapped_column(ForeignKey("appointments.id", ondelete="SET NULL"), nullable=True, default=None)

    visit_date: Mapped[str] = mapped_column(String(20), default="")        # YYYY-MM-DD
    visit_type: Mapped[str] = mapped_column(String(40), default="outpatient")  # outpatient/followup/postop/vaccine/surgery_consult/other
    store: Mapped[str] = mapped_column(String(40), default="")              # 操作门店短名：这次就诊在哪家店做的（账单/收据/营收按它走）
    chief_complaint: Mapped[str] = mapped_column(Text, default="")          # 主诉
    physical_exam: Mapped[str] = mapped_column(Text, default="")            # 体格检查（体温/体重/心率等）
    diagnosis: Mapped[str] = mapped_column(Text, default="")                # 诊断结论
    treatment_plan: Mapped[str] = mapped_column(Text, default="")           # 处理方案
    notes: Mapped[str] = mapped_column(Text, default="")                    # 补充备注

    vet_name: Mapped[str] = mapped_column(String(80), default="")
    # 7 步 SOAP 工作流之"回访"步骤
    follow_up_note: Mapped[str] = mapped_column(Text, default="")           # 回访备注
    follow_up_at: Mapped[str] = mapped_column(String(20), default="")       # 回访日期 YYYY-MM-DD
    # 病历结束（合规要求：closed 后病历及关联处方/检查不可改；不可重开）
    status: Mapped[str] = mapped_column(String(20), default="open")         # open / closed
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    closed_by: Mapped[str] = mapped_column(String(80), default="")
    # 空 = 本系统接诊。warmsoft / import = 历史批量导入。
    # 仅超级管理员可修正已结束的导入病历；正常结束的病历不写这个值。
    data_origin: Mapped[str] = mapped_column(String(30), default="")
    # 主人带回家自治、不需要医院回访 → 勾选关闭，所有 pending 自动取消，未来 sync 不再衍生
    followup_disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # 保险理赔材料待办：材料包生成成功后自动视为已完成，不再增加人工完成步骤。
    insurance_claim_needed: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    insurance_claim_marked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    insurance_claim_marked_by: Mapped[str] = mapped_column(String(80), default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    customer = relationship("Customer", backref="visits", foreign_keys=[customer_id])
    pet = relationship("Pet", backref="visits", foreign_keys=[pet_id])


class InventoryItem(Base):
    """品目表：药品/耗材/商品/服务项目"""
    __tablename__ = "inventory_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)              # 品名
    # 大类：medication/consumable/product/vaccine/antiparasitic/grooming/lab/imaging/microscopy
    category: Mapped[str] = mapped_column(String(60), default="medication")
    # 小类：controlled/general/washcare/styling/addon/routine_lab/external_lab/dr/ct/mri/ultrasound/optical/electron
    subcategory: Mapped[str] = mapped_column(String(60), default="")
    # 统一开单归属：prescription/exam/anesthesia/product/vaccine/deworming/grooming/inpatient/manual
    # manual = 开单时选择；这里只描述应生成哪类业务单，不替代 category/subcategory 的专业分类。
    order_type: Mapped[str] = mapped_column(String(30), default="manual")
    is_service: Mapped[bool] = mapped_column(Boolean, default=False)            # 服务项目不占库存
    is_controlled: Mapped[bool] = mapped_column(Boolean, default=False)         # 精神类/麻药管控标记
    # 检查类品目专用：是否需要出报告（保定费 / 拍片操作费 等纯收费项 → False，工作台不再提醒）
    requires_report: Mapped[bool] = mapped_column(Boolean, default=True)
    # 整支/整瓶计费（玻璃瓶针剂等单次开封即整支算）：开 0.1ml 与开 1ml 同价、同扣 1 整支
    single_use_pack: Mapped[bool] = mapped_column(Boolean, default=False)
    unit: Mapped[str] = mapped_column(String(20), default="个")                 # 主单位（片/ml/盒/次）
    unit2: Mapped[str] = mapped_column(String(20), default="")                  # 副单位（盒/瓶）
    unit2_ratio: Mapped[float] = mapped_column(Float, default=1.0)              # 1副单位 = N主单位
    sell_price: Mapped[float] = mapped_column(Float, default=0.0)               # 销售单价（按主单位）
    cost_price: Mapped[float] = mapped_column(Float, default=0.0)               # 进价
    stock_qty: Mapped[float] = mapped_column(Float, default=0.0)                # 当前库存（服务项目忽略）
    low_stock_min: Mapped[float] = mapped_column(Float, default=0.0)            # 低库存预警线
    supplier: Mapped[str] = mapped_column(String(200), default="")              # 供应商
    manufacturer: Mapped[str] = mapped_column(String(200), default="")          # 生产企业（管控药必填）
    notes: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)              # 下架/停用
    # 多门店分离：空 = 通用两店共享，"东环店" / "横岗店" = 仅该店
    store: Mapped[str] = mapped_column(String(40), default="")
    # 进货单上的标准名 / 厂家名 别名，用于下次拍照入库时模糊匹配命中
    # 格式：JSON 字符串数组 ["盐酸多西环素片 100mg×30片", ...]；显示仍用 name
    aliases: Mapped[str] = mapped_column(Text, default="")
    last_counted_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)  # 上次盘点时间
    # 门店级价格覆盖（JSON 字符串，方案 H）
    # 格式：{"东环店": {"sell": 99.5, "cost": 50}, "横岗店": {"sell": 105, "cost": 52}}
    # 未配置的门店 → 回退到 sell_price / cost_price 默认价
    # 加店无需改 schema，直接 JSON 添 key
    store_overrides: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    transactions = relationship("InventoryTransaction", back_populates="item", cascade="all, delete-orphan")
    batches = relationship("InventoryBatch", back_populates="item", cascade="all, delete-orphan",
                           order_by="InventoryBatch.expiry_date")


class InventoryTransaction(Base):
    """出入库流水记录"""
    __tablename__ = "inventory_transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False)
    # type: in（入库）/ out（出库）/ adjust（盘点调整）/ return（退货）
    tx_type: Mapped[str] = mapped_column(String(20), default="in")
    qty: Mapped[float] = mapped_column(Float, nullable=False)                   # 变动数量（正数）
    qty_before: Mapped[float] = mapped_column(Float, default=0.0)              # 变动前库存
    qty_after: Mapped[float] = mapped_column(Float, default=0.0)               # 变动后库存
    unit_price: Mapped[float] = mapped_column(Float, default=0.0)              # 本次单价（入库用进价，出库用售价）
    # ref_type: manual/prescription/sales_order/lab_order/imaging_order
    ref_type: Mapped[str] = mapped_column(String(40), default="manual")
    ref_id: Mapped[int] = mapped_column(Integer, nullable=True)
    operator: Mapped[str] = mapped_column(String(80), default="")
    note: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    item = relationship("InventoryItem", back_populates="transactions")


class InventoryBatch(Base):
    """库存批次：记录每批入库的有效期与剩余数量"""
    __tablename__ = "inventory_batches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False)
    batch_no: Mapped[str] = mapped_column(String(80), default="")       # 批次号（选填）
    quantity: Mapped[float] = mapped_column(Float, default=0.0)         # 该批次剩余数量
    expiry_date: Mapped[str] = mapped_column(String(20), default="")    # YYYY-MM-DD
    received_date: Mapped[str] = mapped_column(String(20), default="")  # 入库日期
    notes: Mapped[str] = mapped_column(String(500), default="")
    is_depleted: Mapped[bool] = mapped_column(Boolean, default=False)   # 手动标记已用完
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    item = relationship("InventoryItem", back_populates="batches")


class StocktakeSession(Base):
    """盘点会话：一次循环盘点"""
    __tablename__ = "stocktake_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), default="")          # 盘点备注名
    category_filter: Mapped[str] = mapped_column(String(60), default="")  # 空=全部；否则限定大类
    status: Mapped[str] = mapped_column(String(20), default="open")     # open / completed
    operator: Mapped[str] = mapped_column(String(80), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    item_count: Mapped[int] = mapped_column(Integer, default=0)         # 参与品目数
    variance_count: Mapped[int] = mapped_column(Integer, default=0)     # 有差异品目数
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    completed_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)

    items = relationship("StocktakeItem", back_populates="session", cascade="all, delete-orphan")


class StocktakeItem(Base):
    """盘点明细：盘点会话中每个品目的实盘记录"""
    __tablename__ = "stocktake_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("stocktake_sessions.id", ondelete="CASCADE"), nullable=False)
    item_id: Mapped[int] = mapped_column(ForeignKey("inventory_items.id", ondelete="SET NULL"), nullable=True)
    item_name: Mapped[str] = mapped_column(String(200), default="")     # 冗余品名，防品目删除后丢失
    category: Mapped[str] = mapped_column(String(60), default="")
    unit: Mapped[str] = mapped_column(String(20), default="")
    system_qty: Mapped[float] = mapped_column(Float, default=0.0)       # 建单时的系统库存
    actual_qty: Mapped[float] = mapped_column(Float, nullable=True)     # 实盘数量（NULL=未盘）
    variance: Mapped[float] = mapped_column(Float, default=0.0)         # actual - system
    is_adjusted: Mapped[bool] = mapped_column(Boolean, default=False)   # 是否已产生调整流水
    notes: Mapped[str] = mapped_column(String(500), default="")

    session = relationship("StocktakeSession", back_populates="items")
    item = relationship("InventoryItem")


class RabiesVaccineRecord(Base):
    """狂犬疫苗免疫登记表"""
    __tablename__ = "rabies_vaccine_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cert_no: Mapped[str] = mapped_column(String(60), default="")          # 免疫证号（最后录入）

    # 关联客户/宠物档案
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)
    consent_task_id = mapped_column(ForeignKey("consent_tasks.id", ondelete="SET NULL"), nullable=True, default=None, index=True)

    # 第一部分：主人填写
    owner_name:    Mapped[str] = mapped_column(String(120), default="")   # 姓名
    owner_address: Mapped[str] = mapped_column(String(500), default="")   # 地址
    owner_phone:   Mapped[str] = mapped_column(String(40),  default="")   # 电话

    # 动物基本情况（主人填）
    animal_name:   Mapped[str] = mapped_column(String(80),  default="")   # 动物名称
    animal_breed:  Mapped[str] = mapped_column(String(80),  default="")   # 品种
    animal_dob:    Mapped[str] = mapped_column(String(40),  default="")   # 出生年月/年龄
    animal_gender: Mapped[str] = mapped_column(String(10),  default="")   # 性别
    animal_color:  Mapped[str] = mapped_column(String(80),  default="")   # 毛色

    # 主人上传的动物登记照片（相对 uploads/ 路径）
    front_photo_path: Mapped[str] = mapped_column(String(512), default="")
    side_photo_path:  Mapped[str] = mapped_column(String(512), default="")

    # 主人签名
    owner_signature_path: Mapped[str] = mapped_column(String(512), default="")
    owner_signed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)

    # 第二部分：医护填写
    vaccine_manufacturer: Mapped[str] = mapped_column(String(120), default="")  # 厂家
    vaccine_batch_no:     Mapped[str] = mapped_column(String(80),  default="")  # 批号
    vaccine_date:         Mapped[str] = mapped_column(String(20),  default="")  # 免疫时间

    # 医护签名
    staff_name:           Mapped[str] = mapped_column(String(80),  default="")
    staff_signature_path: Mapped[str] = mapped_column(String(512), default="")
    staff_signed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)

    clinic_store: Mapped[str] = mapped_column(String(60), default="横岗店")

    # 状态: owner_pending / staff_pending / completed
    status: Mapped[str] = mapped_column(String(20), default="owner_pending")

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    customer = relationship("Customer", foreign_keys=[customer_id])
    pet      = relationship("Pet",      foreign_keys=[pet_id])
    consent_task = relationship("ConsentTask", foreign_keys=[consent_task_id])


class Invoice(Base):
    """收费单"""
    __tablename__ = "invoices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    invoice_no: Mapped[str] = mapped_column(String(40), default="")          # YYYYMMDD-序号
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    visit_id    = mapped_column(ForeignKey("visits.id",    ondelete="SET NULL"), nullable=True, default=None)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)
    invoice_date: Mapped[str] = mapped_column(String(20), default="")
    subtotal: Mapped[float] = mapped_column(Float, default=0.0)              # 合计
    discount_amount: Mapped[float] = mapped_column(Float, default=0.0)       # 折扣/减免
    total_amount: Mapped[float] = mapped_column(Float, default=0.0)          # 实收
    payment_status: Mapped[str] = mapped_column(String(20), default="unpaid")  # unpaid / paid
    payment_method: Mapped[str] = mapped_column(String(40), default="")      # cash/wechat/alipay/credit
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)
    notes: Mapped[str] = mapped_column(Text, default="")
    store: Mapped[str] = mapped_column(String(40), default="", index=True)  # 门店短名（东环店/横岗店）
    is_insurance_service: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    items    = relationship("InvoiceItem", back_populates="invoice", cascade="all, delete-orphan")
    customer = relationship("Customer", foreign_keys=[customer_id])
    pet      = relationship("Pet",      foreign_keys=[pet_id])


class InvoiceItem(Base):
    """收费明细行"""
    __tablename__ = "invoice_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"))
    ref_type: Mapped[str] = mapped_column(String(40), default="manual")  # prescription/sales_order/manual
    ref_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=None)
    description: Mapped[str] = mapped_column(String(300), default="")
    quantity: Mapped[float] = mapped_column(Float, default=1.0)
    unit_price: Mapped[float] = mapped_column(Float, default=0.0)
    subtotal: Mapped[float] = mapped_column(Float, default=0.0)

    invoice = relationship("Invoice", back_populates="items")


class Vaccination(Base):
    """疫苗接种记录"""
    __tablename__ = "vaccinations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)

    # 疫苗信息
    # vaccine_type: rabies/combo_3/combo_6/canine_8/deworming/other
    vaccine_type: Mapped[str]  = mapped_column(String(40),  default="other")
    vaccine_name: Mapped[str]  = mapped_column(String(120), default="")   # 品牌/商品名
    batch_no:     Mapped[str]  = mapped_column(String(80),  default="")   # 批次号
    dose_number:  Mapped[int]  = mapped_column(Integer,     default=1)    # 第几针（99=加强）
    vaccinated_date: Mapped[str] = mapped_column(String(20), default="")  # 接种日期
    next_due_date:   Mapped[str] = mapped_column(String(20), default="")  # 下次到期日

    # 关联库存品目（出库用）
    inventory_item_id = mapped_column(ForeignKey("inventory_items.id", ondelete="SET NULL"), nullable=True, default=None)

    # 是否免费（狂犬疫苗 = True，不开收费单）
    is_free: Mapped[bool] = mapped_column(Boolean, default=False)

    # 关联来源
    rabies_record_id = mapped_column(ForeignKey("rabies_vaccine_records.id", ondelete="SET NULL"), nullable=True, default=None)
    invoice_id       = mapped_column(ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True, default=None)
    consent_task_id  = mapped_column(ForeignKey("consent_tasks.id", ondelete="SET NULL"), nullable=True, default=None)

    vet_name:   Mapped[str] = mapped_column(String(80), default="")
    notes:      Mapped[str] = mapped_column(Text, default="")
    # 锁定支持：active = 正常；voided = 已作废
    status:     Mapped[str] = mapped_column(String(20), default="active")
    voided_by:  Mapped[str] = mapped_column(String(80), default="")
    voided_at:  Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    void_reason: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)

    pet           = relationship("Pet",                 foreign_keys=[pet_id])
    customer      = relationship("Customer",            foreign_keys=[customer_id])
    inventory_item = relationship("InventoryItem",      foreign_keys=[inventory_item_id])
    rabies_record = relationship("RabiesVaccineRecord", foreign_keys=[rabies_record_id])
    consent_task = relationship("ConsentTask", foreign_keys=[consent_task_id])


class ComboVaccineRegistration(Base):
    """联苗接种登记：主人预登记、知情同意、医护审核、接种出库与收费闭环。"""
    __tablename__ = "combo_vaccine_registrations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None, index=True)
    pet_id = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None, index=True)
    original_pet_id = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None)
    consent_task_id = mapped_column(ForeignKey("consent_tasks.id", ondelete="SET NULL"), nullable=True, default=None, index=True)
    vaccination_id = mapped_column(ForeignKey("vaccinations.id", ondelete="SET NULL"), nullable=True, default=None, unique=True)

    clinic_store: Mapped[str] = mapped_column(String(40), default="")
    vaccine_type: Mapped[str] = mapped_column(String(20), default="combo")
    # primary_1 / primary_2 / primary_3 / booster / annual
    immunization_stage: Mapped[str] = mapped_column(String(30), default="primary_1")
    requested_date: Mapped[str] = mapped_column(String(20), default="")
    questionnaire_json: Mapped[str] = mapped_column(Text, default="{}")
    risk_flags_json: Mapped[str] = mapped_column(Text, default="[]")

    # pending_signature / pending_review / approved / vaccinated / rejected / cancelled / needs_resign
    status: Mapped[str] = mapped_column(String(30), default="pending_signature", index=True)
    physical_exam_note: Mapped[str] = mapped_column(Text, default="")
    rejection_reason: Mapped[str] = mapped_column(Text, default="")
    pet_correction_note: Mapped[str] = mapped_column(Text, default="")
    post_care_notice_snapshot: Mapped[str] = mapped_column(Text, default="")
    reviewer: Mapped[str] = mapped_column(String(80), default="")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    vaccinated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    created_by: Mapped[str] = mapped_column(String(80), default="miniapp")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    customer = relationship("Customer", foreign_keys=[customer_id])
    pet = relationship("Pet", foreign_keys=[pet_id])
    original_pet = relationship("Pet", foreign_keys=[original_pet_id])
    consent_task = relationship("ConsentTask", foreign_keys=[consent_task_id])
    vaccination = relationship("Vaccination", foreign_keys=[vaccination_id])


class AdoptionPet(Base):
    __tablename__ = "adoption_pets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80), default="")
    species: Mapped[str] = mapped_column(String(40), default="cat")   # cat / dog / other
    breed: Mapped[str] = mapped_column(String(80), default="")
    age_estimate: Mapped[str] = mapped_column(String(40), default="")  # e.g. "2岁"
    gender: Mapped[str] = mapped_column(String(20), default="unknown") # male/female/unknown
    personality: Mapped[str] = mapped_column(Text, default="")
    health_note: Mapped[str] = mapped_column(Text, default="")
    requirements: Mapped[str] = mapped_column(Text, default="")        # 领养要求
    sterilized: Mapped[str] = mapped_column(String(20), default="unknown")  # unknown/yes/no
    vaccinated: Mapped[str] = mapped_column(String(20), default="unknown")
    dewormed: Mapped[str] = mapped_column(String(20), default="unknown")
    image1_path: Mapped[str] = mapped_column(String(512), default="")
    image2_path: Mapped[str] = mapped_column(String(512), default="")
    image3_path: Mapped[str] = mapped_column(String(512), default="")
    image4_path: Mapped[str] = mapped_column(String(512), default="")
    image5_path: Mapped[str] = mapped_column(String(512), default="")
    image6_path: Mapped[str] = mapped_column(String(512), default="")
    video_path: Mapped[str] = mapped_column(String(512), default="")
    status: Mapped[str] = mapped_column(String(20), default="paused")  # available/adopted/paused
    adoption_agreement_path: Mapped[str] = mapped_column(String(512), default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    adopter_name: Mapped[str] = mapped_column(String(120), default="")
    adopter_phone: Mapped[str] = mapped_column(String(40), default="")
    adopter_address: Mapped[str] = mapped_column(String(500), default="")
    adopter_id_number: Mapped[str] = mapped_column(String(40), default="")
    adopted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)
    adoption_channel: Mapped[str] = mapped_column(String(20), default="")  # online / paper
    signature_path: Mapped[str] = mapped_column(String(512), default="")
    signed_agreement_text: Mapped[str] = mapped_column(Text, default="")
    customer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    medical_pet_id: Mapped[Optional[int]] = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    customer = relationship("Customer", foreign_keys=[customer_id])
    medical_pet = relationship("Pet", foreign_keys=[medical_pet_id])

    def image_path(self, n: int) -> str:
        if n < 1 or n > 6:
            return ""
        return getattr(self, f"image{n}_path", "") or ""


class AdoptionAgreementTemplate(Base):
    """领养协议模板。默认草稿，院长确认后才允许客户正式签署。"""
    __tablename__ = "adoption_agreement_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(120), default="领养协议")
    body_text: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft / confirmed
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)
    confirmed_by: Mapped[str] = mapped_column(String(80), default="")
    updated_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class TnrStoreConfig(Base):
    """每家门店的 TNR 预约配额配置"""
    __tablename__ = "tnr_store_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    tnr_monthly_quota: Mapped[int] = mapped_column(Integer, default=30)   # 每月最大已确认 TNR 预约数
    tnr_accepting: Mapped[bool] = mapped_column(Boolean, default=True)    # 管理员手动开关
    tnr_extra_daily_slot: Mapped[bool] = mapped_column(Boolean, default=False)  # 横岗店临时每日+1，默认关
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by: Mapped[str] = mapped_column(String(80), default="")


class ExamOrder(Base):
    """检查单（关联就诊记录）"""
    __tablename__ = "exam_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    visit_id = mapped_column(ForeignKey("visits.id", ondelete="CASCADE"), nullable=False)

    items_json: Mapped[str] = mapped_column(Text, default="[]")   # [{name, item_id, notes}]
    notes:      Mapped[str] = mapped_column(Text, default="")
    status:     Mapped[str] = mapped_column(String(20), default="pending")  # pending/completed/voided
    # 打包价（整单议价总额）：>0 时收费单按此价出（保留明细 + 加一行差额调整）；0=按明细合计
    package_price: Mapped[float] = mapped_column(Float, default=0.0)

    # 手机上传 token（24小时有效）
    upload_token:     Mapped[str]           = mapped_column(String(80), unique=True, default="")
    token_expires_at: Mapped[datetime|None] = mapped_column(DateTime, nullable=True, default=None)

    voided_by:  Mapped[str] = mapped_column(String(80), default="")
    voided_at:  Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    void_reason: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[str]      = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    visit   = relationship("Visit",       backref="exam_orders", foreign_keys=[visit_id])
    reports = relationship("ExamReport",  backref="exam_order",  cascade="all, delete-orphan")


class ExamReport(Base):
    """检查报告文件（PDF 或图片）"""
    __tablename__ = "exam_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    exam_order_id = mapped_column(ForeignKey("exam_orders.id", ondelete="CASCADE"), nullable=False)

    file_path:     Mapped[str] = mapped_column(String(500), default="")
    original_name: Mapped[str] = mapped_column(String(200), default="")
    file_type:     Mapped[str] = mapped_column(String(10),  default="image")  # pdf / image
    item_label:    Mapped[str] = mapped_column(String(120), default="")        # 归属检查项（可选标注）
    uploaded_by:   Mapped[str] = mapped_column(String(80),  default="")
    uploaded_at:   Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class InsuranceMaterialShare(Base):
    """保险理赔材料包分享入口。一个入口可有多个历史快照版本。"""
    __tablename__ = "insurance_material_shares"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, default="", index=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None)
    visit_id = mapped_column(ForeignKey("visits.id", ondelete="SET NULL"), nullable=True, default=None, index=True)
    title: Mapped[str] = mapped_column(String(160), default="")
    status: Mapped[str] = mapped_column(String(20), default="active")  # active / revoked
    generation_status: Mapped[str] = mapped_column(String(20), default="idle")  # idle / processing / completed / failed
    generation_error: Mapped[str] = mapped_column(Text, default="")
    generation_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    generation_completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    store: Mapped[str] = mapped_column(String(40), default="")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    revoked_by: Mapped[str] = mapped_column(String(80), default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    notes: Mapped[str] = mapped_column(Text, default="")

    customer = relationship("Customer", foreign_keys=[customer_id])
    pet = relationship("Pet", foreign_keys=[pet_id])
    visit = relationship("Visit", foreign_keys=[visit_id])
    snapshots = relationship("InsuranceMaterialSnapshot", back_populates="share", cascade="all, delete-orphan")


class InsuranceMaterialSnapshot(Base):
    """保险理赔材料包快照版本。manifest 固定当时生成的文件清单。"""
    __tablename__ = "insurance_material_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    share_id = mapped_column(ForeignKey("insurance_material_shares.id", ondelete="CASCADE"), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    manifest_json: Mapped[str] = mapped_column(Text, default="[]")
    zip_path: Mapped[str] = mapped_column(String(500), default="")
    zip_size: Mapped[int] = mapped_column(Integer, default=0)
    zip_sha256: Mapped[str] = mapped_column(String(64), default="")
    file_count: Mapped[int] = mapped_column(Integer, default=0)
    generated_by: Mapped[str] = mapped_column(String(80), default="")
    generated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    note: Mapped[str] = mapped_column(Text, default="")

    share = relationship("InsuranceMaterialShare", back_populates="snapshots")


class CalendarBlock(Base):
    """日程封锁，或美容早班。

    start_time 与 end_time 都空表示全天封锁；都有值表示当天的一段时间（如美容师请假）。
    block_kind 为空是封锁。early_shift 是美容早班（09:00–18:00），不是封锁，
    不能靠起止时间表达，否则会被当成挡住这一段。
    """
    __tablename__ = "calendar_blocks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), default="")         # 标题，如"美容师休息"
    block_date: Mapped[str] = mapped_column(String(20), default="")     # YYYY-MM-DD
    store: Mapped[str] = mapped_column(String(40), default="")          # 短名；空=全部门店
    # 封锁业务线：beauty=美容线（美容/洗护/造型）/ medical=医疗线（门诊/手术/TNR）/ all=全部
    track: Mapped[str] = mapped_column(String(20), default="all")
    # 空字符串 = 全天。两个都填且开始早于结束 = 只挡这一段。
    start_time: Mapped[str] = mapped_column(String(5), default="")
    end_time: Mapped[str] = mapped_column(String(5), default="")
    # 空=封锁；early_shift=美容早班。早班不占用起止时间。
    block_kind: Mapped[str] = mapped_column(String(20), default="", server_default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class DewormingRecord(Base):
    """驱虫记录（独立于疫苗管理）"""
    __tablename__ = "deworming_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id      = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None)
    deworm_date: Mapped[str] = mapped_column(String(20), default="")         # 驱虫日期 YYYY-MM-DD
    deworm_type: Mapped[str] = mapped_column(String(40), default="external") # external/internal/combo
    product_name: Mapped[str] = mapped_column(String(120), default="")       # 药品名称
    weight_kg: Mapped[float] = mapped_column(Float, default=0.0)             # 当时体重
    dose: Mapped[str] = mapped_column(String(80), default="")                # 剂量
    next_due_date: Mapped[str] = mapped_column(String(20), default="")       # 下次到期日
    vet_name: Mapped[str] = mapped_column(String(80), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    # 关联收费单（用于锁定判定）
    invoice_id = mapped_column(ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True, default=None)
    # 精确对应的库存品目。旧记录为空，不能靠药名猜测。
    inventory_item_id = mapped_column(ForeignKey("inventory_items.id", ondelete="SET NULL"), nullable=True, default=None)
    # 锁定支持
    status:     Mapped[str] = mapped_column(String(20), default="active")
    voided_by:  Mapped[str] = mapped_column(String(80), default="")
    voided_at:  Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    void_reason: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)

    pet      = relationship("Pet",      backref="deworming_records", foreign_keys=[pet_id])
    customer = relationship("Customer", backref="deworming_records", foreign_keys=[customer_id])


class GroomingOrder(Base):
    """美容单：洗澡/造型/SPA 等服务记录。

    与 Appointment(category=beauty) 关联，但独立成单，记录服务细节 + 前后照片。
    锁定规则：invoice paid 即锁，作废可退款。
    """
    __tablename__ = "grooming_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id    = mapped_column(ForeignKey("customers.id",    ondelete="SET NULL"), nullable=True, default=None)
    pet_id         = mapped_column(ForeignKey("pets.id",         ondelete="SET NULL"), nullable=True, default=None)
    appointment_id = mapped_column(ForeignKey("appointments.id", ondelete="SET NULL"), nullable=True, default=None)
    invoice_id     = mapped_column(ForeignKey("invoices.id",     ondelete="SET NULL"), nullable=True, default=None)

    groom_date:  Mapped[str] = mapped_column(String(20), default="")
    start_time:  Mapped[str] = mapped_column(String(10), default="")
    end_time:    Mapped[str] = mapped_column(String(10), default="")
    groomer_name: Mapped[str] = mapped_column(String(80), default="")
    assistant_name: Mapped[str] = mapped_column(String(80), default="")

    # 服务清单 JSON：[{name, qty, price, subtotal, notes}]
    services_json: Mapped[str] = mapped_column(Text, default="[]")
    total_amount:  Mapped[float] = mapped_column(Float, default=0.0)

    # 美容前/后照片（路径 CSV）
    before_photos: Mapped[str] = mapped_column(Text, default="")
    after_photos:  Mapped[str] = mapped_column(Text, default="")

    # 状况描述
    pet_size:        Mapped[str] = mapped_column(String(20), default="")   # small/medium/large/xlarge
    coat_length:     Mapped[str] = mapped_column(String(20), default="")   # short/medium/long
    skin_condition:  Mapped[str] = mapped_column(String(200), default="")  # 皮肤情况
    behavior_note:   Mapped[str] = mapped_column(String(200), default="")  # 行为反应（合作/紧张/咬人等）

    store:       Mapped[str] = mapped_column(String(40), default="")
    notes:       Mapped[str] = mapped_column(Text, default="")
    status:      Mapped[str] = mapped_column(String(20), default="active")   # active / voided
    voided_by:   Mapped[str] = mapped_column(String(80), default="")
    voided_at:   Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    void_reason: Mapped[str] = mapped_column(String(200), default="")

    created_by:  Mapped[str] = mapped_column(String(80), default="")
    created_at:  Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at:  Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    pet      = relationship("Pet",      foreign_keys=[pet_id])
    customer = relationship("Customer", foreign_keys=[customer_id])


class Cage(Base):
    """笼位：自由增删改，按门店分。
    kind: general(普通) / iso(隔离) / icu / other
    daily_rate: 每天住院费（元）；过夜算 1 天
    """
    __tablename__ = "cages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store: Mapped[str] = mapped_column(String(40), default="")    # 短名 东环店/横岗店
    code:  Mapped[str] = mapped_column(String(40), default="")    # 笼号 A1 / ICU-2 等
    kind:  Mapped[str] = mapped_column(String(20), default="general")  # general/iso/icu/other
    daily_rate: Mapped[float] = mapped_column(Float, default=0.0)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)   # 看板排序
    notes: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CageRateRule(Base):
    """按门店、物种和体重区间自动匹配的住院日费率。"""
    __tablename__ = "cage_rate_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store: Mapped[str] = mapped_column(String(40), default="")    # 短名；规则必须归属具体门店
    label: Mapped[str] = mapped_column(String(80), default="")
    species: Mapped[str] = mapped_column(String(20), default="")  # cat / dog
    min_weight_kg: Mapped[float] = mapped_column(Float, default=0.0)
    max_weight_kg: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    daily_rate: Mapped[float] = mapped_column(Float, default=0.0)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Hospitalization(Base):
    """住院档案：从 visit 转入，到出院结账闭环。

    时间规则：admitted_at → discharged_at 之间，每过午夜 00:00 算一天。
    日数计算：max(1, (discharge_date - admit_date).days)
    费率：优先 daily_rate_override > Cage.daily_rate
    """
    __tablename__ = "hospitalizations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    visit_id    = mapped_column(ForeignKey("visits.id",    ondelete="SET NULL"), nullable=True, default=None)
    cage_id     = mapped_column(ForeignKey("cages.id",     ondelete="SET NULL"), nullable=True, default=None)
    invoice_id  = mapped_column(ForeignKey("invoices.id",  ondelete="SET NULL"), nullable=True, default=None)

    store: Mapped[str] = mapped_column(String(40), default="")   # 短名（冗余，方便筛选）
    reason: Mapped[str] = mapped_column(Text, default="")        # 入院原因/初步诊断
    admitted_at:    Mapped[datetime]      = mapped_column(DateTime, default=datetime.utcnow)
    expected_discharge_date: Mapped[str]  = mapped_column(String(20), default="")  # YYYY-MM-DD
    discharged_at:  Mapped[datetime|None] = mapped_column(DateTime, nullable=True, default=None)
    discharge_summary: Mapped[str]        = mapped_column(Text, default="")

    # 收费：留空走 Cage.daily_rate
    daily_rate_override: Mapped[float] = mapped_column(Float, default=0.0)
    # 轻量住院单：入住时锁定物种、体重、匹配规则和价格，后续调价不追溯。
    billing_mode: Mapped[str] = mapped_column(String(20), default="legacy")  # legacy / weight
    species_snapshot: Mapped[str] = mapped_column(String(20), default="")
    admission_weight_kg: Mapped[float] = mapped_column(Float, default=0.0)
    rate_rule_id = mapped_column(ForeignKey("cage_rate_rules.id", ondelete="SET NULL"), nullable=True, default=None)
    rate_label: Mapped[str] = mapped_column(String(120), default="")
    billing_days: Mapped[float] = mapped_column(Float, default=0.0)
    same_day_waived: Mapped[bool] = mapped_column(Boolean, default=False)
    # 住院收费单可能延后生成，因此保险标记需要先随住院单保存。
    is_insurance_service: Mapped[bool] = mapped_column(Boolean, default=False)

    # admitted / discharged / cancelled
    status: Mapped[str] = mapped_column(String(20), default="admitted")

    # 扫码 token
    staff_token: Mapped[str] = mapped_column(String(40), unique=True, default="")  # 员工扫 → admin 页
    owner_token: Mapped[str] = mapped_column(String(40), unique=True, default="")  # 业主扫 → 只读 H5

    created_by: Mapped[str] = mapped_column(String(80), default="")
    closed_by:  Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    pet      = relationship("Pet",      foreign_keys=[pet_id])
    customer = relationship("Customer", foreign_keys=[customer_id])
    visit    = relationship("Visit",    foreign_keys=[visit_id])
    cage     = relationship("Cage",     foreign_keys=[cage_id])
    rate_rule = relationship("CageRateRule", foreign_keys=[rate_rule_id])


class MedicationAdminLog(Base):
    """住院发药打勾日志：每条 PrescriptionItem × 每个发药时刻 = 一行任务。

    生成时机：处方 status=issued 且关联了 admitted 的住院时自动批量生成。
    单条流程：pending → done/skipped/refused/cancelled。
    cancelled 用于办理出院或医生停药时关闭尚未执行的住院用药任务。
    """
    __tablename__ = "medication_admin_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    hospitalization_id = mapped_column(ForeignKey("hospitalizations.id", ondelete="CASCADE"), nullable=False)
    prescription_id      = mapped_column(ForeignKey("prescriptions.id", ondelete="CASCADE"), nullable=False)
    prescription_item_id = mapped_column(ForeignKey("prescription_items.id", ondelete="CASCADE"), nullable=False)

    scheduled_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    day_index:    Mapped[int] = mapped_column(Integer, default=1)  # 用药第几天
    dose_index:   Mapped[int] = mapped_column(Integer, default=1)  # 当天第几次

    # pending / done / skipped / refused / cancelled
    status: Mapped[str] = mapped_column(String(20), default="pending")

    administered_at:   Mapped[datetime|None] = mapped_column(DateTime, nullable=True, default=None)
    administered_by:   Mapped[str] = mapped_column(String(80), default="")  # 执行者 username
    dose_actual:       Mapped[str] = mapped_column(String(80), default="")  # 实际给药量（可与处方默认值不同）
    notes:             Mapped[str] = mapped_column(String(300), default="") # 备注 / 跳过原因
    # 漏药提醒：标记该条已推送过企微，避免每 5 分钟重复推
    reminder_sent_at:  Mapped[datetime|None] = mapped_column(DateTime, nullable=True, default=None)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    hospitalization   = relationship("Hospitalization", foreign_keys=[hospitalization_id])
    prescription      = relationship("Prescription",   foreign_keys=[prescription_id])
    prescription_item = relationship("PrescriptionItem", foreign_keys=[prescription_item_id])


class InpatientTemporaryMedication(Base):
    """先执行、后补处方的住院临时用药记录。

    该表只保存临床执行证据，不直接扣库存；医生补开正式处方时由处方统一扣库和计费，
    避免同一剂量被临时记录与正式处方重复扣减。
    """
    __tablename__ = "inpatient_temporary_medications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    hospitalization_id = mapped_column(ForeignKey("hospitalizations.id", ondelete="CASCADE"), nullable=False)
    inventory_item_id = mapped_column(ForeignKey("inventory_items.id", ondelete="SET NULL"), nullable=True, default=None)
    linked_prescription_item_id = mapped_column(ForeignKey("prescription_items.id", ondelete="SET NULL"), nullable=True, default=None)

    drug_name: Mapped[str] = mapped_column(String(200), default="")
    dose_actual: Mapped[str] = mapped_column(String(80), default="")
    route: Mapped[str] = mapped_column(String(40), default="")
    ordered_by: Mapped[str] = mapped_column(String(80), default="")
    administered_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    administered_by: Mapped[str] = mapped_column(String(80), default="")
    notes: Mapped[str] = mapped_column(String(300), default="")
    # pending_prescription / linked / voided
    status: Mapped[str] = mapped_column(String(30), default="pending_prescription")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    hospitalization = relationship("Hospitalization", foreign_keys=[hospitalization_id])
    inventory_item = relationship("InventoryItem", foreign_keys=[inventory_item_id])
    linked_prescription_item = relationship("PrescriptionItem", foreign_keys=[linked_prescription_item_id])


class VitalSignsLog(Base):
    """生命体征记录：T/HR/RR/黏膜/CRT/体重。

    异常阈值（参考；实际由模板里渲染时判断）：
      T   猫 38.0-39.5，犬 37.5-39.0
      HR  猫 120-220，犬 60-160
      RR  猫 16-40，犬 10-30
      MM  pink=正常，pale/cyanotic/jaundice/brick_red 异常
      CRT < 2s 正常，>= 2s 异常
    """
    __tablename__ = "vital_signs_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    hospitalization_id = mapped_column(ForeignKey("hospitalizations.id", ondelete="CASCADE"), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    recorded_by: Mapped[str] = mapped_column(String(80), default="")

    temperature_c: Mapped[float] = mapped_column(Float, default=0.0)   # 0 = 未测
    hr:            Mapped[int]   = mapped_column(Integer, default=0)
    rr:            Mapped[int]   = mapped_column(Integer, default=0)
    mm_color:      Mapped[str]   = mapped_column(String(20), default="")  # pink/pale/cyanotic/jaundice/brick_red
    crt_sec:       Mapped[float] = mapped_column(Float, default=0.0)
    weight_kg:     Mapped[float] = mapped_column(Float, default=0.0)
    notes:         Mapped[str]   = mapped_column(String(300), default="")

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class IOLog(Base):
    """输入/输出记录：用于评估液体平衡。"""
    __tablename__ = "io_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    hospitalization_id = mapped_column(ForeignKey("hospitalizations.id", ondelete="CASCADE"), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    recorded_by: Mapped[str] = mapped_column(String(80), default="")

    direction: Mapped[str] = mapped_column(String(10), default="in")   # in / out
    # in: iv_fluid / oral / injection / other
    # out: urine / stool / vomit / drainage / other
    category:  Mapped[str] = mapped_column(String(20), default="other")
    amount_ml: Mapped[float] = mapped_column(Float, default=0.0)
    notes:     Mapped[str] = mapped_column(String(300), default="")

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class FeedingLog(Base):
    """进食记录：吃了什么 / 提供 / 实际 / 食欲评分（0-4）。"""
    __tablename__ = "feeding_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    hospitalization_id = mapped_column(ForeignKey("hospitalizations.id", ondelete="CASCADE"), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    recorded_by: Mapped[str] = mapped_column(String(80), default="")

    food_type: Mapped[str] = mapped_column(String(120), default="")    # 自由文本
    offered_g: Mapped[float] = mapped_column(Float, default=0.0)
    eaten_g:   Mapped[float] = mapped_column(Float, default=0.0)
    # 0 拒食 1 强饲 2 少量 3 正常 4 旺盛
    appetite_score: Mapped[int] = mapped_column(Integer, default=3)
    notes: Mapped[str] = mapped_column(String(300), default="")

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class HandoverNote(Base):
    """交班一句话：早/中/夜班轮转时留言。新班接手第一眼看到的就是上班的提醒。"""
    __tablename__ = "handover_notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    hospitalization_id = mapped_column(ForeignKey("hospitalizations.id", ondelete="CASCADE"), nullable=False)
    # morning(早) / afternoon(中) / night(夜)
    shift: Mapped[str] = mapped_column(String(20), default="morning")
    content: Mapped[str] = mapped_column(Text, default="")
    recorded_by: Mapped[str] = mapped_column(String(80), default="")
    recorded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class WeightRecord(Base):
    """体重记录（用于体重曲线）"""
    __tablename__ = "weight_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pet_id      = mapped_column(ForeignKey("pets.id", ondelete="CASCADE"), nullable=False)
    visit_id    = mapped_column(ForeignKey("visits.id", ondelete="SET NULL"), nullable=True, default=None)
    record_date: Mapped[str] = mapped_column(String(20), default="")         # YYYY-MM-DD
    weight_kg: Mapped[float] = mapped_column(Float, default=0.0)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    pet = relationship("Pet", backref="weight_records", foreign_keys=[pet_id])


class ExamTemplate(Base):
    """检查单套餐模板（常用检查组合一键套用，如『猫三联』『犬血液生化』）"""
    __tablename__ = "exam_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), default="")            # 模板名
    category: Mapped[str] = mapped_column(String(40), default="")         # 标签
    items_json: Mapped[str] = mapped_column(Text, default="[]")           # 项目明细 JSON
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    use_count: Mapped[int] = mapped_column(Integer, default=0)


class PrescriptionTemplate(Base):
    """处方套餐模板（常用处方一键套用）"""
    __tablename__ = "prescription_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), default="")            # 模板名，如"猫上呼吸道感染"
    category: Mapped[str] = mapped_column(String(40), default="")         # 类别标签（可选）
    items_json: Mapped[str] = mapped_column(Text, default="[]")           # 药品明细 JSON
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    use_count: Mapped[int] = mapped_column(Integer, default=0)            # 使用次数


class UnifiedOrderTemplate(Base):
    """统一开单模板：可同时保存处方、检查、商品、疫苗和驱虫项目。"""
    __tablename__ = "unified_order_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    items_json: Mapped[str] = mapped_column(Text, default="[]")
    notes: Mapped[str] = mapped_column(Text, default="")
    store: Mapped[str] = mapped_column(String(40), default="", index=True)
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    use_count: Mapped[int] = mapped_column(Integer, default=0)


class UnifiedOrderBatch(Base):
    """一次统一开单生成的正式单据集合，用作统一改单入口。"""
    __tablename__ = "unified_order_batches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    visit_id = mapped_column(ForeignKey("visits.id", ondelete="SET NULL"), nullable=True, default=None, index=True)
    order_date: Mapped[str] = mapped_column(String(20), default="")
    vet_name: Mapped[str] = mapped_column(String(80), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    is_insurance_service: Mapped[bool] = mapped_column(Boolean, default=False)
    submitted_items_json: Mapped[str] = mapped_column(Text, default="[]")
    documents_json: Mapped[str] = mapped_column(Text, default="[]")
    store: Mapped[str] = mapped_column(String(40), default="", index=True)
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AnesthesiaTemplate(Base):
    """麻醉方案模板（麻醉单常用项目一键套用）"""
    __tablename__ = "anesthesia_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    category: Mapped[str] = mapped_column(String(40), default="")
    items_json: Mapped[str] = mapped_column(Text, default="[]")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    use_count: Mapped[int] = mapped_column(Integer, default=0)


class MedicalDocument(Base):
    """医疗文书（同意书、协议、报告等）"""
    __tablename__ = "medical_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)
    visit_id    = mapped_column(ForeignKey("visits.id",    ondelete="SET NULL"), nullable=True, default=None)

    doc_type: Mapped[str] = mapped_column(String(40), default="consent")     # consent/agreement/report/other
    title: Mapped[str] = mapped_column(String(200), default="")              # 文书名称
    file_path: Mapped[str] = mapped_column(String(500), default="")
    original_name: Mapped[str] = mapped_column(String(200), default="")
    file_type: Mapped[str] = mapped_column(String(10), default="pdf")        # pdf/image
    file_size: Mapped[int] = mapped_column(Integer, default=0)               # bytes
    notes: Mapped[str] = mapped_column(Text, default="")
    uploaded_by: Mapped[str] = mapped_column(String(80), default="")
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    pet      = relationship("Pet",      backref="medical_documents", foreign_keys=[pet_id])
    customer = relationship("Customer", backref="medical_documents", foreign_keys=[customer_id])


class VisitConsultationDraft(Base):
    """手机接诊录音生成的可审核病历草稿。确认前不写入正式 Visit。"""
    __tablename__ = "visit_consultation_drafts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    visit_id: Mapped[int] = mapped_column(ForeignKey("visits.id", ondelete="CASCADE"), nullable=False, index=True)
    pet_id = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None)
    base_draft_id = mapped_column(ForeignKey("visit_consultation_drafts.id", ondelete="SET NULL"), nullable=True, default=None)
    status: Mapped[str] = mapped_column(String(20), default="processing")  # processing/ready/failed/confirmed/superseded
    audio_path: Mapped[str] = mapped_column(String(500), default="")
    original_name: Mapped[str] = mapped_column(String(200), default="")
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    transcript: Mapped[str] = mapped_column(Text, default="")
    chief_complaint: Mapped[str] = mapped_column(Text, default="")
    physical_exam: Mapped[str] = mapped_column(Text, default="")
    diagnosis: Mapped[str] = mapped_column(Text, default="")
    treatment_plan: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    ai_error: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    confirmed_by: Mapped[str] = mapped_column(String(80), default="")
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    visit = relationship("Visit", foreign_keys=[visit_id])
    pet = relationship("Pet", foreign_keys=[pet_id])


class StaffAgentSession(Base):
    """员工小程序的一段对话。先锁定客户，再在该客户下连续办理。锁定前不能写入。"""
    __tablename__ = "staff_agent_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    visit_id: Mapped[int | None] = mapped_column(ForeignKey("visits.id", ondelete="SET NULL"), nullable=True, index=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None)
    locked_customer_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    locked_pet_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    locked_by: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(20), default="open")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    visit = relationship("Visit", foreign_keys=[visit_id])


class StaffAgentMessage(Base):
    """对话消息。处方/病历内容在确认前只放在 proposal_json，不写正式表。"""
    __tablename__ = "staff_agent_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("staff_agent_sessions.id", ondelete="CASCADE"), nullable=False, index=True,
    )
    role: Mapped[str] = mapped_column(String(20), default="assistant")
    content: Mapped[str] = mapped_column(Text, default="")
    proposal_kind: Mapped[str] = mapped_column(String(30), default="")  # 动作注册表里的 kind，或 lookup
    proposal_status: Mapped[str] = mapped_column(String(20), default="")  # pending / confirmed / dismissed
    proposal_json: Mapped[str] = mapped_column(Text, default="")
    result_ref_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    session = relationship("StaffAgentSession", foreign_keys=[session_id])


class Wallet(Base):
    """客户钱包：现金预存款。一个客户一个钱包行。"""
    __tablename__ = "wallets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, unique=True)
    balance:           Mapped[float] = mapped_column(Float, default=0.0)   # 当前余额 = principal + bonus
    balance_principal: Mapped[float] = mapped_column(Float, default=0.0)   # 余额-本金部分（充值实付）
    balance_bonus:     Mapped[float] = mapped_column(Float, default=0.0)   # 余额-赠送部分（送的部分）
    lifetime_recharge: Mapped[float] = mapped_column(Float, default=0.0)   # 累计充值
    lifetime_consume:  Mapped[float] = mapped_column(Float, default=0.0)   # 钱包累计扣款
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    customer = relationship("Customer", foreign_keys=[customer_id])


class WalletTransaction(Base):
    """钱包流水：每一笔充值/消费/退款/调账。"""
    __tablename__ = "wallet_transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    wallet_id   = mapped_column(ForeignKey("wallets.id",   ondelete="CASCADE"), nullable=False)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    # type: recharge / consume / refund / adjust / reversal
    type:          Mapped[str]   = mapped_column(String(20), default="consume")
    amount:        Mapped[float] = mapped_column(Float, default=0.0)        # 本次变动，正=进，负=出
    balance_after: Mapped[float] = mapped_column(Float, default=0.0)        # 操作后余额
    # 关联（充值时可记 pay_method，消费时关联 invoice_id）
    pay_method: Mapped[str] = mapped_column(String(40), default="")         # 充值时记 cash/wechat/...
    invoice_id  = mapped_column(ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True, default=None)
    bonus_amount: Mapped[float] = mapped_column(Float, default=0.0)         # 赠送金额（充 500 送 50 时）
    consumed_principal: Mapped[float] = mapped_column(Float, default=0.0)   # 本笔消费扣的本金部分
    consumed_bonus:     Mapped[float] = mapped_column(Float, default=0.0)   # 本笔消费扣的赠送部分
    status:      Mapped[str] = mapped_column(String(20), default="active")  # active / reversed
    reversal_of_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    reversed_by: Mapped[str] = mapped_column(String(80), default="")
    ref_no:      Mapped[str] = mapped_column(String(120), default="")       # 外部支付流水号
    store:      Mapped[str] = mapped_column(String(40), default="")         # 当时门店短名
    note:       Mapped[str] = mapped_column(Text, default="")
    operator:   Mapped[str] = mapped_column(String(80), default="")         # 经办人 username
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    wallet   = relationship("Wallet",   foreign_keys=[wallet_id])
    customer = relationship("Customer", foreign_keys=[customer_id])


class PackageProduct(Base):
    """套餐商品（目录）：例如 美容套餐 10 次卡 ¥800。"""
    __tablename__ = "package_products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:        Mapped[str] = mapped_column(String(120), default="")
    category:    Mapped[str] = mapped_column(String(40),  default="beauty")  # beauty/bath/medical/other
    total_uses:  Mapped[int] = mapped_column(Integer, default=10)            # 包次卡总次数
    sell_price:  Mapped[float] = mapped_column(Float, default=0.0)
    # 单次抵扣的服务参考价（导出/报表用）
    unit_price:  Mapped[float] = mapped_column(Float, default=0.0)
    validity_days: Mapped[int] = mapped_column(Integer, default=365)         # 0 = 无限期
    is_active:   Mapped[bool]  = mapped_column(Boolean, default=True)
    notes:       Mapped[str]   = mapped_column(Text, default="")
    # 多门店分离：空 = 通用套餐两店共享，"东环店" / "横岗店" = 仅该店
    store:       Mapped[str]   = mapped_column(String(40), default="")
    # 从品目开出的组合。旧目录这些字段为空，不改已售卡上的快照。
    primary_item_id = mapped_column(ForeignKey("inventory_items.id", ondelete="SET NULL"), nullable=True, default=None)
    buy_count:   Mapped[int] = mapped_column(Integer, default=0)
    gift_count:  Mapped[int] = mapped_column(Integer, default=0)  # 同一主品目再送的次数
    fingerprint: Mapped[str] = mapped_column(String(64), default="")
    # "" 老套餐（目录里手建、靠绑定品目抵扣） / offer 开单时勾选生成
    offer_kind:  Mapped[str] = mapped_column(String(20), default="")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    created_at:  Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    primary_item = relationship("InventoryItem", foreign_keys=[primary_item_id])
    offer_gifts = relationship("PackageOfferGift", back_populates="product", order_by="PackageOfferGift.id")
    offer_aliases = relationship("PackageOfferAlias", back_populates="product", order_by="PackageOfferAlias.id")


class CustomerPackage(Base):
    """客户已购套餐（实例）：1 张包次卡。"""
    __tablename__ = "customer_packages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), nullable=False)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)
    product_id  = mapped_column(ForeignKey("package_products.id", ondelete="SET NULL"), nullable=True, default=None)

    # 售卖时快照（防止 product 改名/改价后影响历史）
    name:       Mapped[str]   = mapped_column(String(120), default="")
    category:   Mapped[str]   = mapped_column(String(40),  default="")
    total_uses: Mapped[int]   = mapped_column(Integer, default=10)
    used_count: Mapped[int]   = mapped_column(Integer, default=0)
    sell_price: Mapped[float] = mapped_column(Float, default=0.0)
    unit_price: Mapped[float] = mapped_column(Float, default=0.0)

    purchase_date: Mapped[str] = mapped_column(String(20), default="")
    expires_at:    Mapped[str] = mapped_column(String(20), default="")        # 空 = 无限期
    # status: active / exhausted / expired / refunded
    status:    Mapped[str] = mapped_column(String(20), default="active")
    store:     Mapped[str] = mapped_column(String(40), default="")
    operator:  Mapped[str] = mapped_column(String(80), default="")
    invoice_id = mapped_column(ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True, default=None)
    note:      Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    customer = relationship("Customer",       foreign_keys=[customer_id])
    pet      = relationship("Pet",            foreign_keys=[pet_id])
    product  = relationship("PackageProduct", foreign_keys=[product_id])
    components = relationship(
        "CustomerPackageComponent",
        foreign_keys="CustomerPackageComponent.customer_package_id",
        order_by="CustomerPackageComponent.id",
    )


class PackageApplicableItem(Base):
    """套餐目录明确可抵扣的库存品目。只认人工勾选，不按名字推断。"""
    __tablename__ = "package_applicable_items"
    __table_args__ = (UniqueConstraint("product_id", "inventory_item_id", name="uq_pkg_applicable_item"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id = mapped_column(ForeignKey("package_products.id", ondelete="CASCADE"), nullable=False)
    inventory_item_id = mapped_column(ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    product = relationship("PackageProduct", foreign_keys=[product_id])
    inventory_item = relationship("InventoryItem", foreign_keys=[inventory_item_id])


class PackageOfferGift(Base):
    """结构化套餐的附加赠送项目。主品目的买、送次数记在目录上。"""
    __tablename__ = "package_offer_gifts"
    __table_args__ = (UniqueConstraint("product_id", "inventory_item_id", name="uq_pkg_offer_gift"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id = mapped_column(ForeignKey("package_products.id", ondelete="CASCADE"), nullable=False)
    inventory_item_id = mapped_column(ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    product = relationship("PackageProduct", back_populates="offer_gifts")
    inventory_item = relationship("InventoryItem", foreign_keys=[inventory_item_id])


class PackageOfferAlias(Base):
    """同一服务在另一门店的品目，和主品目或某个赠品共享次数。"""
    __tablename__ = "package_offer_aliases"
    __table_args__ = (UniqueConstraint("product_id", "inventory_item_id", name="uq_pkg_offer_alias"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id = mapped_column(ForeignKey("package_products.id", ondelete="CASCADE"), nullable=False)
    inventory_item_id = mapped_column(ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False)
    # primary / gift
    kind: Mapped[str] = mapped_column(String(20), default="primary")
    # kind=gift 时，指向被共享次数的那条赠品品目
    gift_item_id: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    product = relationship("PackageProduct", back_populates="offer_aliases")
    inventory_item = relationship("InventoryItem", foreign_keys=[inventory_item_id])


class CustomerPackageComponent(Base):
    """客户这张卡上，某个品目还剩几次、分到多少钱。售卖时写入，之后不跟目录改。"""
    __tablename__ = "customer_package_components"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_package_id = mapped_column(ForeignKey("customer_packages.id", ondelete="CASCADE"), nullable=False)
    inventory_item_id = mapped_column(ForeignKey("inventory_items.id", ondelete="SET NULL"), nullable=True, default=None)
    role: Mapped[str] = mapped_column(String(20), default="primary")  # primary / gift
    item_name: Mapped[str] = mapped_column(String(200), default="")
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    used_count: Mapped[int] = mapped_column(Integer, default=0)
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    consumed_cents: Mapped[int] = mapped_column(Integer, default=0)
    # 能扣这次数的品目编号，含另一店的同名品目
    match_ids_json: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    customer_package = relationship("CustomerPackage", foreign_keys=[customer_package_id], overlaps="components")
    inventory_item = relationship("InventoryItem", foreign_keys=[inventory_item_id])


class PackageRedemption(Base):
    """套餐核销：每次扣 1 次的流水。"""
    __tablename__ = "package_redemptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_package_id = mapped_column(ForeignKey("customer_packages.id", ondelete="CASCADE"), nullable=False)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)
    visit_id    = mapped_column(ForeignKey("visits.id",    ondelete="SET NULL"), nullable=True, default=None)
    invoice_id  = mapped_column(ForeignKey("invoices.id",  ondelete="SET NULL"), nullable=True, default=None)
    used_count:  Mapped[int]   = mapped_column(Integer, default=1)
    remaining_after: Mapped[int] = mapped_column(Integer, default=0)
    store:       Mapped[str]   = mapped_column(String(40), default="")
    operator:    Mapped[str]   = mapped_column(String(80), default="")
    note:        Mapped[str]   = mapped_column(Text, default="")
    # active = 有效扣次；reversed = 已按这一笔冲回。历史记录保留，不删除。
    status:      Mapped[str]   = mapped_column(String(20), default="active")
    payment_id   = mapped_column(ForeignKey("payments.id", ondelete="SET NULL"), nullable=True, default=None)
    covered_json: Mapped[str]  = mapped_column(Text, default="")
    idempotency_key: Mapped[str] = mapped_column(String(80), default="")
    pet_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    confirm_note: Mapped[str] = mapped_column(String(300), default="")
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    reversed_by: Mapped[str] = mapped_column(String(80), default="")
    created_at:  Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class PackageBypassLog(Base):
    """收银员明确选择不使用已匹配套餐时的原因。只追加，不改历史卡。"""
    __tablename__ = "package_bypass_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    invoice_id = mapped_column(ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True, default=None)
    payment_id = mapped_column(ForeignKey("payments.id", ondelete="SET NULL"), nullable=True, default=None)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None)
    reason: Mapped[str] = mapped_column(Text, default="")
    protected_amount: Mapped[float] = mapped_column(Float, default=0.0)
    paid_amount: Mapped[float] = mapped_column(Float, default=0.0)
    store: Mapped[str] = mapped_column(String(40), default="")
    operator: Mapped[str] = mapped_column(String(80), default="")
    detail_json: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class PaymentIdempotency(Base):
    """同一次收银提交只入账一次。重复点击命中同一键时不再扣次、不再收款。"""
    __tablename__ = "payment_idempotency"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idempotency_key: Mapped[str] = mapped_column(String(80), unique=True)
    invoice_id = mapped_column(ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True, default=None)
    payment_id = mapped_column(Integer, nullable=True, default=None)
    batch_no: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Deposit(Base):
    """业务押金：手术押金、寄养押金等。关联具体业务实体。"""
    __tablename__ = "deposits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)
    # 关联到具体业务（二选一）
    appointment_id = mapped_column(ForeignKey("appointments.id", ondelete="SET NULL"), nullable=True, default=None)
    visit_id       = mapped_column(ForeignKey("visits.id",       ondelete="SET NULL"), nullable=True, default=None)
    hospitalization_id = mapped_column(ForeignKey("hospitalizations.id", ondelete="SET NULL"), nullable=True, default=None)
    # category: surgery / boarding / beauty / other
    category:   Mapped[str]   = mapped_column(String(40), default="surgery")
    amount:     Mapped[float] = mapped_column(Float, default=0.0)
    pay_method: Mapped[str]   = mapped_column(String(40), default="cash")
    # status: held（已收待结算）/ applied（已抵扣到收费单）/ refunded（已退款）/ partial_refund
    status:     Mapped[str]   = mapped_column(String(20), default="held")
    # 抵扣到的收费单
    applied_invoice_id = mapped_column(ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True, default=None)
    applied_amount:    Mapped[float] = mapped_column(Float, default=0.0)
    refunded_amount:   Mapped[float] = mapped_column(Float, default=0.0)
    refunded_at:       Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)
    store:      Mapped[str] = mapped_column(String(40), default="")
    operator:   Mapped[str] = mapped_column(String(80), default="")
    note:       Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    customer    = relationship("Customer",    foreign_keys=[customer_id])
    pet         = relationship("Pet",         foreign_keys=[pet_id])
    appointment = relationship("Appointment", foreign_keys=[appointment_id])
    visit       = relationship("Visit",       foreign_keys=[visit_id])
    hospitalization = relationship("Hospitalization", foreign_keys=[hospitalization_id])


class Payment(Base):
    """收款明细：一张收费单可以拆成多笔（混合支付）。
    Invoice.total_amount = sum(Payment.amount where status=success)。
    """
    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    invoice_id = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    # method: cash / wechat / alipay / shouqianba / meituan / third_party /
    #         wallet / package / deposit / coupon
    method:  Mapped[str]   = mapped_column(String(20), default="cash")
    amount:  Mapped[float] = mapped_column(Float, default=0.0)
    # 关联引用：method 决定 ref_id 指向哪个表
    #   wallet  → WalletTransaction.id
    #   package → CustomerPackage.id（同时记 PackageRedemption）
    #   deposit → Deposit.id
    #   coupon  → Coupon.id
    #   其他    → NULL
    ref_id:   Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    ref_no:   Mapped[str] = mapped_column(String(120), default="")   # 外部流水号（微信/支付宝/收钱吧 等）
    status:   Mapped[str] = mapped_column(String(20), default="success")  # success / cancelled
    store:    Mapped[str] = mapped_column(String(40), default="")
    operator: Mapped[str] = mapped_column(String(80), default="")
    note:     Mapped[str] = mapped_column(Text, default="")
    # 合并结算批次号：同一次结算（一笔钱付了多张单）的所有 Payment 共享一个 batch_no，
    # 收银台「已收款」据此把一起收的单聚成一笔显示。单单结算为 NULL。
    batch_no: Mapped[str | None] = mapped_column(String(40), nullable=True, default=None, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    invoice  = relationship("Invoice",  foreign_keys=[invoice_id])
    customer = relationship("Customer", foreign_keys=[customer_id])


class ConsentTemplate(Base):
    """协议/同意书模板。后台维护、富文本正文、支持 {{变量}} 占位。"""
    __tablename__ = "consent_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:     Mapped[str] = mapped_column(String(120), default="")   # 如 "麻醉知情同意书"
    category: Mapped[str] = mapped_column(String(40),  default="general")
    # category: anesthesia/surgery/vaccination/euthanasia/boarding/general
    body_html: Mapped[str] = mapped_column(Text, default="")          # Quill 输出的 HTML 正文
    # 占位符使用 {{pet_name}} / {{cust_name}} / {{visit_date}} / {{vet_name}} / {{date}} 等
    # 发起任务时按 fields 自动替换并保存到 ConsentTask.snapshot_html
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes:     Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ConsentTask(Base):
    """协议签署任务：给指定客户发的 1 次签署请求。"""
    __tablename__ = "consent_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    template_id = mapped_column(ForeignKey("consent_templates.id", ondelete="SET NULL"), nullable=True, default=None)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), nullable=False)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)
    visit_id    = mapped_column(ForeignKey("visits.id",    ondelete="SET NULL"), nullable=True, default=None)

    title:         Mapped[str] = mapped_column(String(120), default="")
    # 发起任务时把模板正文 + 变量替换一次性快照，避免模板后续改了影响历史
    snapshot_html: Mapped[str] = mapped_column(Text, default="")
    # 客户端访问凭证（无登录链接）
    token:         Mapped[str] = mapped_column(String(40), default="", index=True)
    # status: pending / signed / cancelled / expired
    status:        Mapped[str] = mapped_column(String(20), default="pending")
    # 客户端签名数据（base64 PNG，签后立刻存）
    signature_path: Mapped[str] = mapped_column(String(500), default="")
    signed_at:     Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)
    signed_ip:     Mapped[str] = mapped_column(String(60), default="")
    expires_at:    Mapped[str] = mapped_column(String(20), default="")   # YYYY-MM-DD 空=不限期

    store:         Mapped[str] = mapped_column(String(40), default="")
    initiated_by:  Mapped[str] = mapped_column(String(80), default="")    # 发起人 username
    initiated_at:  Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    notes:         Mapped[str] = mapped_column(Text, default="")

    customer = relationship("Customer", foreign_keys=[customer_id])
    pet      = relationship("Pet",      foreign_keys=[pet_id])
    visit    = relationship("Visit",    foreign_keys=[visit_id])
    template = relationship("ConsentTemplate", foreign_keys=[template_id])


class ConsentDocument(Base):
    """签署完成后归档的 PDF 文档（一对一 ConsentTask）。"""
    __tablename__ = "consent_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id     = mapped_column(ForeignKey("consent_tasks.id", ondelete="CASCADE"), nullable=False, unique=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)
    visit_id    = mapped_column(ForeignKey("visits.id",    ondelete="SET NULL"), nullable=True, default=None)

    pdf_path:     Mapped[str] = mapped_column(String(500), default="")
    pdf_size:     Mapped[int] = mapped_column(Integer, default=0)
    title:        Mapped[str] = mapped_column(String(120), default="")
    created_at:   Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ConsentAuditLog(Base):
    """协议签署审计日志：每一步操作都记录，作为打官司时的证据链。
    打开链接 / 发验证码 / 验证手机号 / 提交签字 / 失败原因 等都记。
    任何字段都不应允许修改（仅追加）。
    """
    __tablename__ = "consent_audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id = mapped_column(ForeignKey("consent_tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    # event:
    #   link_opened       客户打开链接（GET /consent/{token}）
    #   code_sent         发短信验证码
    #   code_verify_ok    验证码 / 手机号 校验通过
    #   code_verify_fail  校验失败
    #   sign_submit       提交签字（payload size、签字图哈希）
    #   sign_success      签字成功落档
    #   sign_fail         签字失败（含错误原因）
    event:       Mapped[str] = mapped_column(String(40), default="")
    ip:          Mapped[str] = mapped_column(String(60), default="")
    user_agent:  Mapped[str] = mapped_column(String(500), default="")
    # 验证时输入的手机号（脱敏：仅前 3 + 后 4，例 138****1234）
    phone_masked: Mapped[str] = mapped_column(String(20), default="")
    # 文档正文 snapshot_html 的 SHA256（防文档被改后说当时签的是另一版）
    doc_sha256:  Mapped[str] = mapped_column(String(64), default="")
    # 签字 PNG 的 SHA256
    sig_sha256:  Mapped[str] = mapped_column(String(64), default="")
    # session 标识（防重放）— 用 session_id 的 SHA256，不存原值
    session_hash: Mapped[str] = mapped_column(String(64), default="")
    # 备注 / 错误原因
    note:        Mapped[str] = mapped_column(Text, default="")
    created_at:  Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Coupon(Base):
    """优惠券：自家发放、自家核销。
    kind:
      cash      — 面额抵扣（face_value 元，满 min_amount 可用）
      discount  — 折扣（discount_pct=0.9 = 9 折；满 min_amount 可用）
      free_item — 兑换券（如 免费洗澡 1 次，face_value 当参考价）
    """
    __tablename__ = "coupons"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)  # 系统生成或自填，唯一
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    # 留空 = 任意客户可用（通用券）；填了 = 仅指定客户可用
    title:     Mapped[str] = mapped_column(String(120), default="")
    kind:      Mapped[str] = mapped_column(String(20), default="cash")
    face_value:   Mapped[float] = mapped_column(Float, default=0.0)
    discount_pct: Mapped[float] = mapped_column(Float, default=0.0)   # 0.9 = 9 折
    min_amount:   Mapped[float] = mapped_column(Float, default=0.0)   # 最低消费门槛
    expires_at:   Mapped[str] = mapped_column(String(20), default="") # YYYY-MM-DD，空 = 不限期
    # status: issued / used / expired / cancelled
    status:    Mapped[str] = mapped_column(String(20), default="issued")
    used_invoice_id = mapped_column(ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True, default=None)
    used_amount: Mapped[float] = mapped_column(Float, default=0.0)
    used_at:     Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)
    issued_by:   Mapped[str] = mapped_column(String(80), default="")
    issued_at:   Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    notes:       Mapped[str] = mapped_column(Text, default="")
    store:       Mapped[str] = mapped_column(String(40), default="")

    customer = relationship("Customer", foreign_keys=[customer_id])


class FollowUp(Base):
    """回访任务：诊断匹配模板后，按 (visit_id, round_no) 自动衍生 N 条。

    status 流转：
      pending          → 计划中，未到日期
      due              → 到日期未发送（dispatch 扫到后会发）
      sent             → 已发送，等待客户反馈
      responded        → 客户已点反馈（看 response 判断是好转/需复诊）
      phone_pending    → 自动渠道全部失败 / 客户 48h 未点 → 转人工电话
      closed           → 已完成（好转/已联系/忽略）
    """
    __tablename__ = "follow_ups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # 病例随访关联 Visit；疫苗/驱虫/健康筛查是宠物级任务，可以没有 Visit。
    visit_id    = mapped_column(ForeignKey("visits.id",    ondelete="SET NULL"), nullable=True, default=None, index=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)

    # ── 多模板/多轮 ──────────────────────────
    template_id   = mapped_column(ForeignKey("follow_up_templates.id", ondelete="SET NULL"), nullable=True, default=None, index=True)
    template_name: Mapped[str] = mapped_column(String(120), default="")   # 快照（模板被改名/删时仍可读）
    round_no:      Mapped[int] = mapped_column(Integer, default=1)        # 第几轮
    round_name:    Mapped[str] = mapped_column(String(80), default="")    # 如「术后 3 天复查」
    response_data: Mapped[str] = mapped_column(Text, default="")          # 结构化答案 JSON
    question_schema_json: Mapped[str] = mapped_column(Text, default="[]") # 安排时的问题快照
    staff_response_data: Mapped[str] = mapped_column(Text, default="")    # 员工结构化答案 + 建议 JSON

    # ── 来源与执行意图（健康运营 / 复诊计划） ─────────────────
    source_type: Mapped[str] = mapped_column(String(40), default="visit_default")  # visit_default/care_plan/chronic/manual
    source_id:   Mapped[int] = mapped_column(Integer, nullable=True, default=None, index=True)
    reason:      Mapped[str] = mapped_column(Text, default="")           # 为什么回访
    question_text: Mapped[str] = mapped_column(Text, default="")         # 回访时问什么
    expected_reply_type: Mapped[str] = mapped_column(String(20), default="text")  # text/photo/phone/visit
    risk_trigger: Mapped[str] = mapped_column(Text, default="")          # 什么情况升级给医生
    priority:    Mapped[str] = mapped_column(String(20), default="normal")  # low/normal/high/urgent

    store:        Mapped[str] = mapped_column(String(40), default="")
    created_by:   Mapped[str] = mapped_column(String(80), default="")
    assigned_to:  Mapped[str] = mapped_column(String(80), default="")
    planned_date: Mapped[str] = mapped_column(String(20), default="")

    status:       Mapped[str] = mapped_column(String(20), default="pending")
    channel:      Mapped[str] = mapped_column(String(20), default="")
    sent_at:      Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)

    response:     Mapped[str] = mapped_column(String(20), default="")
    response_at:  Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    response_note: Mapped[str] = mapped_column(Text, default="")

    feedback_token: Mapped[str] = mapped_column(String(32), default="", index=True)

    handled_by:   Mapped[str] = mapped_column(String(80), default="")
    handled_at:   Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    handle_note:  Mapped[str] = mapped_column(Text, default="")
    # 员工端结构化处理结果。与 response（客户自行反馈）分开保存，避免覆盖客户原话。
    staff_outcome: Mapped[str] = mapped_column(String(30), default="")
    next_action: Mapped[str] = mapped_column(String(30), default="")
    next_action_ref_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    next_contact_date: Mapped[str] = mapped_column(String(20), default="")

    created_at:   Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at:   Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    visit    = relationship("Visit",    foreign_keys=[visit_id])
    customer = relationship("Customer", foreign_keys=[customer_id])
    pet      = relationship("Pet",      foreign_keys=[pet_id])
    template = relationship("FollowUpTemplate", foreign_keys=[template_id])


class FollowUpTemplate(Base):
    """回访模板：按疾病系统分类，存关键词 + 多轮配置。

    rounds_json 结构：
        [{
            "day_offset": 3,
            "round_name": "术后 3 天复查",
            "channel": "auto",
            "questions": [
                {"key":"spirit","type":"scale1to5","label":"精神状态","required":true},
                {"key":"appetite","type":"scale1to5","label":"食欲"},
                {"key":"stool","type":"select","label":"排便",
                    "options":["正常","软便","拉稀","便血","便秘"]},
                {"key":"photos","type":"upload","label":"伤口/便便照片","max":3},
                {"key":"note","type":"text","label":"其他想说的"}
            ]
        }, ...]
    """
    __tablename__ = "follow_up_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:        Mapped[str] = mapped_column(String(120), default="", unique=True)
    system:      Mapped[str] = mapped_column(String(40), default="")    # 消化/呼吸/皮肤/口腔/...
    keywords:    Mapped[str] = mapped_column(Text, default="")           # CSV
    priority:    Mapped[int] = mapped_column(Integer, default=50)        # 高优先级先匹配
    rounds_json: Mapped[str] = mapped_column(Text, default="[]")
    is_active:   Mapped[bool] = mapped_column(Boolean, default=True)
    is_builtin:  Mapped[bool] = mapped_column(Boolean, default=False)   # 系统预置（防止误删）
    notes:       Mapped[str] = mapped_column(Text, default="")
    created_at:  Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at:  Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ClientCareSummary(Base):
    """客户版诊后说明：AI 起草、医生确认，给主人看的解释与护理说明。"""
    __tablename__ = "client_care_summaries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    visit_id    = mapped_column(ForeignKey("visits.id",    ondelete="CASCADE"), nullable=False, index=True)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None, index=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None, index=True)
    store:      Mapped[str] = mapped_column(String(40), default="")

    # draft / confirmed / archived
    status:     Mapped[str] = mapped_column(String(20), default="draft", index=True)
    source_snapshot_json: Mapped[str] = mapped_column(Text, default="")
    ai_draft_text: Mapped[str] = mapped_column(Text, default="")
    final_text:    Mapped[str] = mapped_column(Text, default="")
    doctor_note:   Mapped[str] = mapped_column(Text, default="")

    confirmed_by: Mapped[str] = mapped_column(String(80), default="")
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)
    created_by:   Mapped[str] = mapped_column(String(80), default="")
    created_at:   Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at:   Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    visit    = relationship("Visit",    foreign_keys=[visit_id])
    pet      = relationship("Pet",      foreign_keys=[pet_id])
    customer = relationship("Customer", foreign_keys=[customer_id])


class CarePlan(Base):
    """复诊计划：医生确认后按 tasks_json 创建 FollowUp 执行任务。"""
    __tablename__ = "care_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    visit_id    = mapped_column(ForeignKey("visits.id",    ondelete="CASCADE"), nullable=False, index=True)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None, index=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None, index=True)
    summary_id  = mapped_column(ForeignKey("client_care_summaries.id", ondelete="SET NULL"), nullable=True, default=None, index=True)
    store:      Mapped[str] = mapped_column(String(40), default="")

    title:      Mapped[str] = mapped_column(String(160), default="")
    reason:     Mapped[str] = mapped_column(Text, default="")
    risk_level: Mapped[str] = mapped_column(String(20), default="low")  # low/medium/high
    # draft / confirmed / active / completed / cancelled
    status:     Mapped[str] = mapped_column(String(20), default="draft", index=True)
    plan_text:  Mapped[str] = mapped_column(Text, default="")
    tasks_json: Mapped[str] = mapped_column(Text, default="[]")

    confirmed_by: Mapped[str] = mapped_column(String(80), default="")
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)
    created_by:   Mapped[str] = mapped_column(String(80), default="")
    created_at:   Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at:   Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    visit    = relationship("Visit",    foreign_keys=[visit_id])
    pet      = relationship("Pet",      foreign_keys=[pet_id])
    customer = relationship("Customer", foreign_keys=[customer_id])
    summary  = relationship("ClientCareSummary", foreign_keys=[summary_id])


class Disease(Base):
    """疾病字典：用于 diagnosis 输入框 autocomplete + 关键词索引。

    可由后台维护 / 内置库 seed / 在病例诊断里被引用统计。
    """
    __tablename__ = "diseases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:    Mapped[str] = mapped_column(String(160), default="", unique=True, index=True)
    system:  Mapped[str] = mapped_column(String(40), default="", index=True)  # 系统分类
    aliases: Mapped[str] = mapped_column(Text, default="")  # 别名 CSV，autocomplete 搜全词
    severity: Mapped[str] = mapped_column(String(20), default="")  # mild/moderate/severe/chronic
    species: Mapped[str] = mapped_column(String(40), default="")    # cat/dog/both
    notes:   Mapped[str] = mapped_column(Text, default="")
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    use_count:  Mapped[int] = mapped_column(Integer, default=0)     # 被诊断引用次数（autocomplete 排序用）
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AdminUser(Base):
    __tablename__ = "admin_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    # role: 'superadmin' | 'staff'
    role: Mapped[str] = mapped_column(String(20), default="staff")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # store: '东环店' | '横岗店' | '' (空=不限，超级管理员)
    store: Mapped[str] = mapped_column(String(40), default="")
    # 显示名（医生真名）：回访任务按 display_name 匹配 Visit.vet_name，
    # 让"只看我的"功能正确生效。留空则回退到 username。
    display_name: Mapped[str] = mapped_column(String(80), default="")
    # 企业微信 userid（自建应用 OAuth 登录后绑定，员工在企微内免密进系统）
    wecom_userid: Mapped[str] = mapped_column(String(80), default="", index=True)
    # 企微通知偏好：CSV 字符串，存「不想收的事件 key」（默认空 = 全部都收）
    # 可选事件：tnr_pending / rabies_submitted / consent_signed / appointment_created / workbench_digest
    wecom_notify_disabled: Mapped[str] = mapped_column(String(500), default="")
    # 手机端默认身份：决定登录后跳哪个 /m/* 首页
    # auto = 按 role 自动判（superadmin → doctor，其他 → nurse）
    # doctor / nurse / groomer = 强制指定
    mobile_role: Mapped[str] = mapped_column(String(20), default="auto")
    # 微信小程序员工端：一个后台账号只绑定一个员工微信。
    # 访问令牌仅保存 SHA-256 摘要，数据库泄露时不能直接冒用。
    miniapp_openid: Mapped[str] = mapped_column(String(64), default="", index=True)
    miniapp_token_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    miniapp_token_created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class WecomCustomerLink(Base):
    """企业微信外部联系人 ↔ 我们系统 Customer 的映射。

    611 个企微客户同步进来时一对一建一条；按 remark_mobile 自动匹配 Customer。
    sync_status: matched(自动匹配上) / unmatched(待人工) / created(同步时新建客户) / ignored(明确跳过)
    """
    __tablename__ = "wecom_customer_links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    external_userid: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    # 跟进员工的企微 userid（员工对客户的所属关系）
    follow_userid: Mapped[str] = mapped_column(String(80), default="", index=True)
    # 员工在企微里给客户起的备注名（最有用，比客户自己设的昵称准）
    remark_name:   Mapped[str] = mapped_column(String(120), default="")
    # 员工填写的备注手机号 — 主要匹配字段
    remark_mobile: Mapped[str] = mapped_column(String(40), default="", index=True)
    # 微信 unionid（需要绑定开发者ID才有，目前留空）
    unionid:       Mapped[str] = mapped_column(String(80), default="")
    # 客户微信昵称 + 头像（外部联系人自报）
    name:          Mapped[str] = mapped_column(String(120), default="")
    avatar:        Mapped[str] = mapped_column(String(500), default="")
    sync_status:   Mapped[str] = mapped_column(String(20), default="unmatched", index=True)
    # 完整 API 返回 JSON，备查/未来字段扩展用
    raw_json:      Mapped[str] = mapped_column(Text, default="")
    last_synced_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    created_at:    Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    customer = relationship("Customer", foreign_keys=[customer_id])


# ════════════════════════════════════════════════════════════════
# 麻醉单 + 麻醉/管控药台账
# 麻醉单由负责麻醉的执业兽医签署；特殊药品另行处方、专册登记并保留复核记录。
# ════════════════════════════════════════════════════════════════
class AnesthesiaOrder(Base):
    """麻醉单（独立于处方单）"""
    __tablename__ = "anesthesia_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    visit_id    = mapped_column(ForeignKey("visits.id",    ondelete="SET NULL"), nullable=True, default=None)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)
    anesth_date: Mapped[str] = mapped_column(String(20), default="")
    asa_grade:   Mapped[str] = mapped_column(String(10), default="")
    vet_name:    Mapped[str] = mapped_column(String(80), default="")
    cosigner:    Mapped[str] = mapped_column(String(80), default="")
    start_time:  Mapped[str] = mapped_column(String(10), default="")
    end_time:    Mapped[str] = mapped_column(String(10), default="")
    recovery:    Mapped[str] = mapped_column(String(40), default="")
    status:      Mapped[str] = mapped_column(String(20), default="issued")
    # legacy_order: 历史麻醉单曾直接扣库存；monitor: 新流程仅收费，库存由监护表实际给药扣减。
    inventory_mode: Mapped[str] = mapped_column(String(20), default="monitor")
    total_amount: Mapped[float] = mapped_column(Float, default=0.0)
    store:       Mapped[str] = mapped_column(String(40), default="")
    notes:       Mapped[str] = mapped_column(Text, default="")
    voided_by:   Mapped[str] = mapped_column(String(80), default="")
    voided_at:   Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    void_reason: Mapped[str] = mapped_column(String(200), default="")
    created_by:  Mapped[str] = mapped_column(String(80), default="")
    created_at:  Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at:  Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    items = relationship("AnesthesiaOrderItem", back_populates="order", cascade="all, delete-orphan")
    customer = relationship("Customer", foreign_keys=[customer_id])
    pet      = relationship("Pet",      foreign_keys=[pet_id])


class AnesthesiaOrderItem(Base):
    __tablename__ = "anesthesia_order_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("anesthesia_orders.id", ondelete="CASCADE"))
    item_id   = mapped_column(ForeignKey("inventory_items.id", ondelete="SET NULL"), nullable=True, default=None)
    drug_name:     Mapped[str] = mapped_column(String(120), default="")
    route:         Mapped[str] = mapped_column(String(20), default="IV")
    concentration: Mapped[str] = mapped_column(String(40), default="")
    dose_amount:   Mapped[float] = mapped_column(Float, default=0.0)
    dose_unit:     Mapped[str] = mapped_column(String(20), default="mg")
    total_qty:     Mapped[float] = mapped_column(Float, default=0.0)
    total_unit:    Mapped[str] = mapped_column(String(20), default="")
    unit_price:    Mapped[float] = mapped_column(Float, default=0.0)
    subtotal:      Mapped[float] = mapped_column(Float, default=0.0)
    is_service:    Mapped[bool] = mapped_column(Boolean, default=False)
    note:          Mapped[str] = mapped_column(String(200), default="")

    order = relationship("AnesthesiaOrder", back_populates="items")
    inventory_item = relationship("InventoryItem", foreign_keys=[item_id])


class NarcoticsLedger(Base):
    """麻醉/管控药台账：自动 + 手动 双源汇总，国标月度盘点用。"""
    __tablename__ = "narcotics_ledger"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_date: Mapped[str] = mapped_column(String(20), default="", index=True)
    item_id     = mapped_column(ForeignKey("inventory_items.id", ondelete="SET NULL"), nullable=True, default=None)
    item_name:  Mapped[str] = mapped_column(String(120), default="", index=True)
    direction:  Mapped[str] = mapped_column(String(10), default="out")
    source:     Mapped[str] = mapped_column(String(30), default="manual")
    # anesth_order / manual_refill / manual_consume / stocktake / loss
    qty:        Mapped[float] = mapped_column(Float, default=0.0)
    unit:       Mapped[str] = mapped_column(String(20), default="")
    balance_after: Mapped[float] = mapped_column(Float, default=0.0)
    batch_no:   Mapped[str] = mapped_column(String(80), default="")
    manufacturer: Mapped[str] = mapped_column(String(200), default="")
    operator:   Mapped[str] = mapped_column(String(80), default="")
    cosigner:   Mapped[str] = mapped_column(String(80), default="")
    visit_id        = mapped_column(ForeignKey("visits.id",            ondelete="SET NULL"), nullable=True, default=None)
    anesth_order_id = mapped_column(ForeignKey("anesthesia_orders.id", ondelete="SET NULL"), nullable=True, default=None)
    monitor_sheet_id = mapped_column(ForeignKey("anesthesia_monitor_sheets.id", ondelete="SET NULL"), nullable=True, default=None)
    medication_event_id = mapped_column(ForeignKey("anesthesia_medication_events.id", ondelete="SET NULL"), nullable=True, default=None)
    store:      Mapped[str] = mapped_column(String(40), default="", index=True)
    notes:      Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    inventory_item = relationship("InventoryItem", foreign_keys=[item_id])
    visit          = relationship("Visit",         foreign_keys=[visit_id])
    anesth_order   = relationship("AnesthesiaOrder", foreign_keys=[anesth_order_id])


class MicroscopyReport(Base):
    """显微镜检查报告（皮肤刮片 / 耳道分泌物 / 粪检 / 阴道脱落细胞等）
    - 关联 ExamOrder 上的某一项（item_label 标识）
    - findings_json 存结构化检出物及等级
    - 生成的 PDF 同时写入 ExamReport（exam_report_id 反向链接），自动出现在已上传报告列表
    """
    __tablename__ = "microscopy_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    exam_order_id   = mapped_column(ForeignKey("exam_orders.id", ondelete="CASCADE"), nullable=False)
    exam_report_id  = mapped_column(ForeignKey("exam_reports.id", ondelete="SET NULL"), nullable=True, default=None)
    customer_id     = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id          = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None)
    visit_id        = mapped_column(ForeignKey("visits.id", ondelete="SET NULL"), nullable=True, default=None)

    item_label:     Mapped[str] = mapped_column(String(120), default="")   # 归属检查项名称
    template_type:  Mapped[str] = mapped_column(String(20),  default="general")  # skin / ear / fecal / general
    vet_name:       Mapped[str] = mapped_column(String(80),  default="")
    magnification:  Mapped[str] = mapped_column(String(20),  default="")   # 10x / 40x / 100x
    sample_site:    Mapped[str] = mapped_column(String(120), default="")   # 左耳 / 右耳 / 腹部 等
    findings_json:  Mapped[str] = mapped_column(Text, default="[]")        # [{"name":"马拉色菌","grade":"++"}]
    narrative:      Mapped[str] = mapped_column(Text, default="")          # 镜下所见自由文本
    conclusion:     Mapped[str] = mapped_column(Text, default="")
    advice:         Mapped[str] = mapped_column(Text, default="")
    photos_json:    Mapped[str] = mapped_column(Text, default="[]")        # ["microscopy_photos/<id>/xxx.jpg", ...]

    store:          Mapped[str] = mapped_column(String(40), default="", index=True)
    operator:       Mapped[str] = mapped_column(String(80), default="")
    created_at:     Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at:     Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class UltrasoundReport(Base):
    """B超 / 超声检查报告（心超 / 腹部 / 泌尿生殖 等）
    - 关联 ExamOrder 上的某一项（item_label 标识）
    - 测量字段不固定：measurements_json 存「动态分组」，机器导出多少存多少
    - 工作流：上传机器导出的测量 PDF + B超图片 + 医生主观描述
      → 系统解析 PDF 测量值 + LLM 结合宠物信息生成「所见/结论/建议」三段
      → 医生微调 → 出 PDF（写入 ExamReport，自动进已上传报告）
    """
    __tablename__ = "ultrasound_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    exam_order_id   = mapped_column(ForeignKey("exam_orders.id", ondelete="CASCADE"), nullable=False)
    exam_report_id  = mapped_column(ForeignKey("exam_reports.id", ondelete="SET NULL"), nullable=True, default=None)
    customer_id     = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id          = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None)
    visit_id        = mapped_column(ForeignKey("visits.id", ondelete="SET NULL"), nullable=True, default=None)

    item_label:     Mapped[str] = mapped_column(String(120), default="")   # 归属检查项名称
    exam_type:      Mapped[str] = mapped_column(String(20),  default="cardiac")  # cardiac/abdominal/urogenital/general（仅标签提示，不约束字段）
    device:         Mapped[str] = mapped_column(String(120), default="")   # 设备型号 / 探头
    vet_name:       Mapped[str] = mapped_column(String(80),  default="")
    # 动态测量分组：[{"group":"2D测量·主动脉与主动脉瓣","rows":[{"name":"LA Diam","value":"0.96","unit":"cm"}]}]
    measurements_json: Mapped[str] = mapped_column(Text, default="[]")
    raw_pdf_path:   Mapped[str] = mapped_column(String(500), default="")   # 上传的机器测量 PDF 原件（留档）
    vet_findings:   Mapped[str] = mapped_column(Text, default="")          # 医生主观描述（肿瘤/囊肿/积液等机器测不出的）
    findings:       Mapped[str] = mapped_column(Text, default="")          # 超声所见（AI 生成，可编辑）
    conclusion:     Mapped[str] = mapped_column(Text, default="")          # 超声提示 / 结论
    advice:         Mapped[str] = mapped_column(Text, default="")          # 建议
    photos_json:    Mapped[str] = mapped_column(Text, default="[]")        # ["ultrasound_photos/<id>/xxx.jpg", ...]

    # AI/PDF recognition runs after the upload request has returned.  Keeping
    # the state on the report makes failures visible and allows safe retries.
    ai_status:      Mapped[str] = mapped_column(String(20), default="idle")
    ai_error:       Mapped[str] = mapped_column(Text, default="")
    ai_started_at   = mapped_column(DateTime, nullable=True, default=None)
    ai_completed_at = mapped_column(DateTime, nullable=True, default=None)

    store:          Mapped[str] = mapped_column(String(40), default="", index=True)
    operator:       Mapped[str] = mapped_column(String(80), default="")
    created_at:     Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at:     Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class XrayReport(Base):
    """X 光 / 放射检查报告（胸部 / 腹部 / 肌骨 / 关节）
    - 关联 ExamOrder 上的某一项（item_label 标识）
    - 走「医生读片 + AI 帮写中文报告」模式：AI 不读片诊断，只把医生的结构化勾选 + 描述
      整理成「X线所见 / 提示 / 建议」三段
    - findings_json 存结构化勾选：[{"structure":"肺野/肺型","tags":["肺泡型"],"note":"右中肺叶"}]
    - 生成 PDF 写入 ExamReport（exam_report_id 反链），自动进已上传报告
    """
    __tablename__ = "xray_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    exam_order_id   = mapped_column(ForeignKey("exam_orders.id", ondelete="CASCADE"), nullable=False)
    exam_report_id  = mapped_column(ForeignKey("exam_reports.id", ondelete="SET NULL"), nullable=True, default=None)
    customer_id     = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id          = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None)
    visit_id        = mapped_column(ForeignKey("visits.id", ondelete="SET NULL"), nullable=True, default=None)

    item_label:     Mapped[str] = mapped_column(String(120), default="")   # 归属检查项名称
    region:         Mapped[str] = mapped_column(String(20),  default="thorax")  # thorax/abdomen/msk/joint
    projection:     Mapped[str] = mapped_column(String(120), default="")   # 体位/投照（右侧位+腹背位等）
    image_quality:  Mapped[str] = mapped_column(String(40),  default="")   # 满意/体位欠正/曝光不足…
    vet_name:       Mapped[str] = mapped_column(String(80),  default="")
    # 结构化勾选：[{"structure":..., "tags":[...], "note":...}]
    findings_json:  Mapped[str] = mapped_column(Text, default="[]")
    # 测量值（VHS/Norberg角等）：[{"name":..., "value":..., "unit":...}]
    measurements_json: Mapped[str] = mapped_column(Text, default="[]")
    vet_findings:   Mapped[str] = mapped_column(Text, default="")          # 医生综合主观描述
    findings:       Mapped[str] = mapped_column(Text, default="")          # X线所见（AI 生成，可编辑）
    conclusion:     Mapped[str] = mapped_column(Text, default="")          # 提示 / 结论
    advice:         Mapped[str] = mapped_column(Text, default="")          # 建议
    photos_json:    Mapped[str] = mapped_column(Text, default="[]")        # ["xray_photos/<id>/xxx.jpg", ...]
    # 阅片工作台数据：原始影像/预览/像素间距/矢量标注/带标注导出图。
    viewer_json:    Mapped[str] = mapped_column(Text, default="[]")

    store:          Mapped[str] = mapped_column(String(40), default="", index=True)
    operator:       Mapped[str] = mapped_column(String(80), default="")
    created_at:     Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at:     Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CbcReport(Base):
    """BC-60R 血常规照片识别报告（首版仅犬猫）。"""
    __tablename__ = "cbc_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    exam_order_id = mapped_column(ForeignKey("exam_orders.id", ondelete="CASCADE"), nullable=False, unique=True)
    exam_report_id = mapped_column(ForeignKey("exam_reports.id", ondelete="SET NULL"), nullable=True, default=None)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None, index=True)
    visit_id = mapped_column(ForeignKey("visits.id", ondelete="SET NULL"), nullable=True, default=None)

    item_label: Mapped[str] = mapped_column(String(120), default="")
    device_model: Mapped[str] = mapped_column(String(40), default="BC-60R")
    sample_no: Mapped[str] = mapped_column(String(40), default="")
    tested_at: Mapped[str] = mapped_column(String(30), default="")
    species: Mapped[str] = mapped_column(String(20), default="")
    raw_image_path: Mapped[str] = mapped_column(String(500), default="")
    results_json: Mapped[str] = mapped_column(Text, default="[]")
    validation_json: Mapped[str] = mapped_column(Text, default="{}")
    previous_report_id = mapped_column(ForeignKey("cbc_reports.id", ondelete="SET NULL"), nullable=True, default=None)
    ai_analysis: Mapped[str] = mapped_column(Text, default="")
    doctor_conclusion: Mapped[str] = mapped_column(Text, default="")
    vet_name: Mapped[str] = mapped_column(String(80), default="")

    ai_status: Mapped[str] = mapped_column(String(20), default="idle")
    ai_error: Mapped[str] = mapped_column(Text, default="")
    ai_started_at = mapped_column(DateTime, nullable=True, default=None)
    ai_completed_at = mapped_column(DateTime, nullable=True, default=None)
    store: Mapped[str] = mapped_column(String(40), default="", index=True)
    operator: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class NeurologicExam(Base):
    """一次病历对应一份结构化神经学检查记录。"""
    __tablename__ = "neurologic_exams"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    visit_id = mapped_column(ForeignKey("visits.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None, index=True)

    exam_date: Mapped[str] = mapped_column(String(20), default="")
    examiner: Mapped[str] = mapped_column(String(80), default="")
    findings_json: Mapped[str] = mapped_column(Text, default="{}")
    generated_description: Mapped[str] = mapped_column(Text, default="")
    localization_hint: Mapped[str] = mapped_column(Text, default="")
    final_localization: Mapped[str] = mapped_column(String(120), default="")
    conclusion: Mapped[str] = mapped_column(Text, default="")
    motor_grade: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    store: Mapped[str] = mapped_column(String(40), default="", index=True)
    operator: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    visit = relationship("Visit", foreign_keys=[visit_id])
    customer = relationship("Customer", foreign_keys=[customer_id])
    pet = relationship("Pet", foreign_keys=[pet_id])


class ClinicalScoreAssessment(Base):
    """疼痛/瘙痒量表的一次评估；同一病历可重复记录以观察趋势。"""
    __tablename__ = "clinical_score_assessments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    visit_id = mapped_column(ForeignKey("visits.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, default=None, index=True)

    assessment_type: Mapped[str] = mapped_column(String(20), default="", index=True)  # pain / pruritus
    scale_code: Mapped[str] = mapped_column(String(30), default="")  # cmps_sf / fgs / pvas10 / vascat
    assessed_at: Mapped[str] = mapped_column(String(30), default="")
    assessor: Mapped[str] = mapped_column(String(80), default="")
    assessor_role: Mapped[str] = mapped_column(String(20), default="vet")
    answers_json: Mapped[str] = mapped_column(Text, default="{}")
    score: Mapped[float] = mapped_column(Float, default=0.0)
    score_max: Mapped[float] = mapped_column(Float, default=10.0)
    normalized_score: Mapped[float] = mapped_column(Float, default=0.0)
    interpretation: Mapped[str] = mapped_column(Text, default="")
    ai_analysis: Mapped[str] = mapped_column(Text, default="")
    doctor_note: Mapped[str] = mapped_column(Text, default="")
    store: Mapped[str] = mapped_column(String(40), default="", index=True)
    operator: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    visit = relationship("Visit", foreign_keys=[visit_id])
    customer = relationship("Customer", foreign_keys=[customer_id])
    pet = relationship("Pet", foreign_keys=[pet_id])


# ════════════════════════════════════════════════════════════════
# 麻醉监护表（手术中逐时段生命体征监护）
# 与 AnesthesiaOrder（麻醉单）刻意分开：麻醉单只记录计划项目并参与收费；
# 监护表记录术中实际给药和生命体征，实际给药才影响库存及管控药台账。
# HR/RR/SpO₂/EtCO₂/体温/血压/麻醉浓度…，导出 PDF 给主人或麻醉师看。
# ════════════════════════════════════════════════════════════════
class AnesthesiaMonitorSheet(Base):
    """麻醉监护表（一次手术麻醉 = 一张表，下挂多条时间点 entry）。"""
    __tablename__ = "anesthesia_monitor_sheets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    visit_id    = mapped_column(ForeignKey("visits.id",    ondelete="SET NULL"), nullable=True, default=None, index=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, default=None)
    pet_id      = mapped_column(ForeignKey("pets.id",      ondelete="SET NULL"), nullable=True, default=None)

    monitor_date: Mapped[str] = mapped_column(String(20), default="")    # YYYY-MM-DD
    procedure:    Mapped[str] = mapped_column(String(200), default="")   # 术式 / 手术名称
    anesthetist:  Mapped[str] = mapped_column(String(80), default="")    # 麻醉师 / 监护人
    surgeon:      Mapped[str] = mapped_column(String(80), default="")    # 术者
    asa_grade:    Mapped[str] = mapped_column(String(10), default="")    # I~V
    agent:        Mapped[str] = mapped_column(String(80), default="")    # 主麻醉药（异氟烷/丙泊酚…）
    weight_kg:    Mapped[float] = mapped_column(Float, default=0.0)      # 麻醉时体重快照
    start_time:   Mapped[str] = mapped_column(String(10), default="")    # HH:MM 麻醉开始
    end_time:     Mapped[str] = mapped_column(String(10), default="")    # HH:MM 麻醉结束
    extubation_time: Mapped[str] = mapped_column(String(10), default="") # HH:MM 拔管
    recovery_status: Mapped[str] = mapped_column(String(40), default="") # 苏醒良好/延迟等
    recovery_notes: Mapped[str] = mapped_column(Text, default="")        # 拔管后及复苏区记录
    notes:        Mapped[str] = mapped_column(Text, default="")          # 总体备注

    status:       Mapped[str] = mapped_column(String(20), default="open")  # open / closed
    store:        Mapped[str] = mapped_column(String(40), default="", index=True)
    created_by:   Mapped[str] = mapped_column(String(80), default="")
    closed_at:    Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    created_at:   Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at:   Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    entries  = relationship("AnesthesiaMonitorEntry", back_populates="sheet",
                            cascade="all, delete-orphan",
                            order_by="AnesthesiaMonitorEntry.recorded_at")
    medication_events = relationship("AnesthesiaMedicationEvent", back_populates="sheet",
                                     cascade="all, delete-orphan",
                                     order_by="AnesthesiaMedicationEvent.administered_at")
    opened_vials = relationship("AnesthesiaOpenVial", back_populates="opened_sheet",
                                foreign_keys="AnesthesiaOpenVial.opened_sheet_id")
    customer = relationship("Customer", foreign_keys=[customer_id])
    pet      = relationship("Pet",      foreign_keys=[pet_id])
    visit    = relationship("Visit",    foreign_keys=[visit_id])


class AnesthesiaMonitorEntry(Base):
    """麻醉监护表的一个时间点（一行）。数值 0 / 空 = 未测。"""
    __tablename__ = "anesthesia_monitor_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sheet_id: Mapped[int] = mapped_column(ForeignKey("anesthesia_monitor_sheets.id", ondelete="CASCADE"), nullable=False, index=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    recorded_by: Mapped[str] = mapped_column(String(80), default="")

    hr:        Mapped[int]   = mapped_column(Integer, default=0)    # 心率 bpm
    rr:        Mapped[int]   = mapped_column(Integer, default=0)    # 呼吸 /min
    spo2:      Mapped[int]   = mapped_column(Integer, default=0)    # 血氧 %
    etco2:     Mapped[int]   = mapped_column(Integer, default=0)    # 呼末 CO₂ mmHg
    temperature_c: Mapped[float] = mapped_column(Float, default=0.0)  # 体温 ℃
    bp_sys:    Mapped[int]   = mapped_column(Integer, default=0)    # 收缩压
    bp_dia:    Mapped[int]   = mapped_column(Integer, default=0)    # 舒张压
    bp_map:    Mapped[int]   = mapped_column(Integer, default=0)    # 平均动脉压
    agent_pct: Mapped[float] = mapped_column(Float, default=0.0)    # 麻醉药浓度 %
    o2_flow:   Mapped[float] = mapped_column(Float, default=0.0)    # 氧流量 L/min
    depth:     Mapped[str]   = mapped_column(String(20), default="")   # light / adequate / deep
    event:     Mapped[str]   = mapped_column(String(200), default="")  # 事件 / 备注

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    sheet = relationship("AnesthesiaMonitorSheet", back_populates="entries")


class AnesthesiaOpenVial(Base):
    """按门店、日期和批号追踪的一次开瓶；当天可跨多只动物共同使用。"""
    __tablename__ = "anesthesia_open_vials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_id = mapped_column(ForeignKey("inventory_items.id", ondelete="SET NULL"), nullable=True, default=None, index=True)
    batch_id = mapped_column(ForeignKey("inventory_batches.id", ondelete="SET NULL"), nullable=True, default=None, index=True)
    opened_sheet_id = mapped_column(ForeignKey("anesthesia_monitor_sheets.id", ondelete="SET NULL"), nullable=True, default=None)
    drug_name: Mapped[str] = mapped_column(String(120), default="")
    batch_no: Mapped[str] = mapped_column(String(80), default="")
    manufacturer: Mapped[str] = mapped_column(String(200), default="")
    opened_date: Mapped[str] = mapped_column(String(20), default="", index=True)
    opened_qty: Mapped[float] = mapped_column(Float, default=0.0)
    used_qty: Mapped[float] = mapped_column(Float, default=0.0)
    destroyed_qty: Mapped[float] = mapped_column(Float, default=0.0)
    unit: Mapped[str] = mapped_column(String(20), default="")
    status: Mapped[str] = mapped_column(String(20), default="open", index=True)
    store: Mapped[str] = mapped_column(String(40), default="", index=True)
    opened_by: Mapped[str] = mapped_column(String(80), default="")
    opened_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    notes: Mapped[str] = mapped_column(Text, default="")

    inventory_item = relationship("InventoryItem", foreign_keys=[item_id])
    inventory_batch = relationship("InventoryBatch", foreign_keys=[batch_id])
    opened_sheet = relationship("AnesthesiaMonitorSheet", back_populates="opened_vials", foreign_keys=[opened_sheet_id])
    events = relationship("AnesthesiaMedicationEvent", back_populates="open_vial",
                          foreign_keys="AnesthesiaMedicationEvent.open_vial_id")


class AnesthesiaMedicationEvent(Base):
    """监护表实际给药、残余销毁和更正记录；只影响库存，不参与收费。"""
    __tablename__ = "anesthesia_medication_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sheet_id = mapped_column(ForeignKey("anesthesia_monitor_sheets.id", ondelete="CASCADE"), nullable=False, index=True)
    open_vial_id = mapped_column(ForeignKey("anesthesia_open_vials.id", ondelete="SET NULL"), nullable=True, default=None, index=True)
    item_id = mapped_column(ForeignKey("inventory_items.id", ondelete="SET NULL"), nullable=True, default=None)
    ledger_id = mapped_column(Integer, nullable=True, default=None)
    event_type: Mapped[str] = mapped_column(String(20), default="administer")  # administer/destroy/reversal
    drug_name: Mapped[str] = mapped_column(String(120), default="")
    batch_no: Mapped[str] = mapped_column(String(80), default="")
    manufacturer: Mapped[str] = mapped_column(String(200), default="")
    qty: Mapped[float] = mapped_column(Float, default=0.0)
    unit: Mapped[str] = mapped_column(String(20), default="")
    phase: Mapped[str] = mapped_column(String(20), default="intraoperative")
    dose_text: Mapped[str] = mapped_column(String(80), default="")
    route: Mapped[str] = mapped_column(String(30), default="")
    administered_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    operator: Mapped[str] = mapped_column(String(80), default="")
    review_status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    reviewed_by: Mapped[str] = mapped_column(String(80), default="")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    note: Mapped[str] = mapped_column(Text, default="")
    store: Mapped[str] = mapped_column(String(40), default="", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    sheet = relationship("AnesthesiaMonitorSheet", back_populates="medication_events")
    open_vial = relationship("AnesthesiaOpenVial", back_populates="events", foreign_keys=[open_vial_id])
    inventory_item = relationship("InventoryItem", foreign_keys=[item_id])


class BrandSettings(Base):
    """公开网站与品牌的单一配置源。

    公开页面不直接写死医院名称和 Logo，为未来更名保留一次切换能力。
    """
    __tablename__ = "brand_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    display_name: Mapped[str] = mapped_column(String(160), default="大风动物医院")
    legal_name: Mapped[str] = mapped_column(String(200), default="")
    english_name: Mapped[str] = mapped_column(String(200), default="Dafo Animal Hospital")
    tagline: Mapped[str] = mapped_column(String(240), default="独立、审慎、有记录的动物医疗")
    logo_url: Mapped[str] = mapped_column(String(500), default="/static/logo.png")
    public_domain: Mapped[str] = mapped_column(String(300), default="https://dafopet.com")
    phone: Mapped[str] = mapped_column(String(80), default="")
    address: Mapped[str] = mapped_column(String(500), default="")
    business_hours: Mapped[str] = mapped_column(String(300), default="")
    footer_text: Mapped[str] = mapped_column(String(500), default="")
    social_links_json: Mapped[str] = mapped_column(Text, default="{}")
    public_site_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    allow_indexing: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_by: Mapped[str] = mapped_column(String(80), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PublicContent(Base):
    """经脱敏和人工审核后的公开内容副本。

    公开网站只读本表，不会直接查询客户病历、报告或签名文书。
    """
    __tablename__ = "public_contents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    content_type: Mapped[str] = mapped_column(String(24), default="article", index=True)  # service/faq/case/article
    title: Mapped[str] = mapped_column(String(240), default="")
    slug: Mapped[str] = mapped_column(String(240), unique=True, nullable=False, index=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    body: Mapped[str] = mapped_column(Text, default="")
    cover_image_url: Mapped[str] = mapped_column(String(500), default="")
    seo_title: Mapped[str] = mapped_column(String(240), default="")
    seo_description: Mapped[str] = mapped_column(String(500), default="")
    source_type: Mapped[str] = mapped_column(String(30), default="manual")
    source_visit_id: Mapped[int | None] = mapped_column(
        ForeignKey("visits.id", ondelete="SET NULL"), nullable=True, default=None
    )
    medical_reviewer: Mapped[str] = mapped_column(String(120), default="")
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)  # draft/reviewed/published/archived
    is_featured: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str] = mapped_column(String(80), default="")
    reviewed_by: Mapped[str] = mapped_column(String(80), default="")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    source_visit = relationship("Visit", foreign_keys=[source_visit_id])


class RegistrationSettings(Base):
    """全院共用的挂号费与日间时段。两家门店同一套，只允许超级管理员修改。"""
    __tablename__ = "registration_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    normal_fee: Mapped[float] = mapped_column(Float, default=10.0)
    emergency_fee: Mapped[float] = mapped_column(Float, default=200.0)
    # 日间为 [day_start, day_end)，北京时间。之外是急诊。
    day_start: Mapped[str] = mapped_column(String(5), default="09:00")
    day_end: Mapped[str] = mapped_column(String(5), default="22:00")
    updated_by: Mapped[str] = mapped_column(String(80), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class WalkInRegistration(Base):
    """到店挂号。不依赖病历；挂号费单独成一张收费单，避免被病历账单重算冲掉。"""
    __tablename__ = "walk_in_registrations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True)
    pet_id = mapped_column(ForeignKey("pets.id", ondelete="SET NULL"), nullable=True, index=True)
    store: Mapped[str] = mapped_column(String(40), default="", index=True)  # 短名：东环店 / 横岗店
    registered_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)  # UTC
    biz_date: Mapped[str] = mapped_column(String(20), default="", index=True)  # 北京日期 YYYY-MM-DD
    kind: Mapped[str] = mapped_column(String(20), default="normal")  # normal / emergency
    fee_amount: Mapped[float] = mapped_column(Float, default=0.0)
    auto_kind: Mapped[str] = mapped_column(String(20), default="")
    auto_fee: Mapped[float] = mapped_column(Float, default=0.0)
    # open 待处理 / converted 已转病历 / no_visit 无需就诊 / cancelled 已取消
    status: Mapped[str] = mapped_column(String(20), default="open", index=True)
    visit_id = mapped_column(ForeignKey("visits.id", ondelete="SET NULL"), nullable=True, default=None)
    invoice_id = mapped_column(ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True, default=None)
    note: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    resolved_by: Mapped[str] = mapped_column(String(80), default="")
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    customer = relationship("Customer", foreign_keys=[customer_id])
    pet = relationship("Pet", foreign_keys=[pet_id])
    visit = relationship("Visit", foreign_keys=[visit_id])
    invoice = relationship("Invoice", foreign_keys=[invoice_id])


class AiCsMessage(Base):
    """小程序客服对话。时间是北京时间，内容里的手机号已打码。"""
    __tablename__ = "ai_cs_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    openid: Mapped[str] = mapped_column(String(64), default="", index=True)
    role: Mapped[str] = mapped_column(String(20), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    msg_type: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class AiCsToolLog(Base):
    """客服工具调用。参数和结果都不保留完整手机号。"""
    __tablename__ = "ai_cs_tool_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    openid: Mapped[str] = mapped_column(String(64), default="", index=True)
    tool_name: Mapped[str] = mapped_column(String(60), default="")
    arguments_json: Mapped[str] = mapped_column(Text, default="")
    result_summary: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class AiCsHandoff(Base):
    """转人工记录。staff_notify_status 留给第 5 步的服务号模板通知。"""
    __tablename__ = "ai_cs_handoffs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    openid: Mapped[str] = mapped_column(String(64), default="", index=True)
    reason: Mapped[str] = mapped_column(String(80), default="")
    method: Mapped[str] = mapped_column(String(40), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    staff_notify_status: Mapped[str] = mapped_column(String(40), default="pending_step5")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class AiCsHandoffSession(Base):
    """一次人工接待。ended_at 为空表示还在排队或接待中，这段时间不调用 AI。

    时间都是北京时间。ended_at 为空闲超时或员工点「结束人工、恢复AI」时写入。
    end_reason：idle 空闲超时 / staff 员工结束。
    """
    __tablename__ = "ai_cs_handoff_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    openid: Mapped[str] = mapped_column(String(64), default="", index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    last_customer_msg_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    end_reason: Mapped[str] = mapped_column(String(40), default="")


class AiCsSeenMsg(Base):
    """微信消息去重。MsgId 或事件时间组成的键只处理一次。"""
    __tablename__ = "ai_cs_seen_msgs"

    msg_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    openid: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AiCsPending(Base):
    """客户尚未确认的预约、改期或取消。确认前不写预约表。"""
    __tablename__ = "ai_cs_pending"

    openid: Mapped[str] = mapped_column(String(64), primary_key=True)
    action: Mapped[str] = mapped_column(String(20), default="")
    payload_json: Mapped[str] = mapped_column(Text, default="")
    script: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AiCsMediaCache(Base):
    """微信临时素材。客服小程序卡片封面大约 3 天过期，到期前重新上传。"""
    __tablename__ = "ai_cs_media_cache"

    cache_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    media_id: Mapped[str] = mapped_column(String(128), default="")
    source_stamp: Mapped[str] = mapped_column(String(80), default="")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)


class PriceList(Base):
    """对外公示价目表配置。只存勾选与展示设置，价格每次按门店实时读取。"""
    __tablename__ = "price_lists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store: Mapped[str] = mapped_column(String(40), default="", index=True)   # 门店短名
    name: Mapped[str] = mapped_column(String(120), default="")                # 后台管理用名称
    title: Mapped[str] = mapped_column(String(160), default="")               # 对外标题
    subtitle: Mapped[str] = mapped_column(String(300), default="")
    footer_note: Mapped[str] = mapped_column(Text, default="")
    # 展示分组顺序：JSON 字符串数组 ["手术", "疫苗", "套餐"]
    group_order_json: Mapped[str] = mapped_column(Text, default="[]")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    updated_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    entries = relationship(
        "PriceListEntry", back_populates="price_list", cascade="all, delete-orphan",
        order_by="PriceListEntry.sort_order, PriceListEntry.id",
    )


class PriceListEntry(Base):
    """价目表里的一行。source_kind=item 指 inventory_items，package 指 package_products。

    不建外键：来源被删时保留这一行，配置页提示「已删除」，导出时跳过。
    """
    __tablename__ = "price_list_entries"
    __table_args__ = (
        UniqueConstraint("price_list_id", "source_kind", "source_id", name="uq_price_list_entry_source"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    price_list_id: Mapped[int] = mapped_column(
        ForeignKey("price_lists.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_kind: Mapped[str] = mapped_column(String(20), default="item")
    source_id: Mapped[int] = mapped_column(Integer, nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), default="")   # 空 = 用来源品名
    group_name: Mapped[str] = mapped_column(String(80), default="")
    note: Mapped[str] = mapped_column(String(300), default="")           # 对外说明，手填
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    price_list = relationship("PriceList", back_populates="entries")
