const clinicStores = require("./clinic_stores");

const STATUS_ZH = {
  draft: "草稿",
  pending_ai: "系统处理中",
  pending_manual: "待人工审核",
  pre_approved: "预通过（待复核）",
  approved: "已通过",
  scheduled: "已预约",
  arrived_verified: "到院已核对",
  surgery_completed: "手术已完成",
  rejected: "未通过",
  cancelled: "已取消",
  no_show: "爽约",
  quarantined: "隔离区",
  quarantine_restart_pending: "隔离区·待审核"
};

const STATUS_DESC = {
  pending_ai: "系统正在进行预审，请稍后刷新或等待通知。",
  pending_manual: "需要医院人工复核，请保持电话畅通。",
  pre_approved: "已进入优先复核队列，医院会尽快确认。",
  approved: "已通过预审，可等待医院联系预约或主动联系医院确认到院时间。",
  scheduled: "已预约，请按约定时间携带猫咪到院。",
  arrived_verified: "到院已核对，等待手术安排或按医嘱处理。",
  surgery_completed: "手术已完成，请按医嘱护理。",
  rejected: "未通过审核，可联系医院了解原因，必要时重新提交材料。",
  cancelled: "本次申请已取消，如需继续请联系医院或重新提交。",
  no_show: "已标记爽约，如需继续请联系医院重新安排。",
  quarantined: "申请已进入隔离区。可以查看，但不能预约手术。",
  quarantine_restart_pending: "重新申请已提交，正在等待医院审核。"
};

const CHANNEL_ZH = {
  wechat_miniapp: "小程序订阅消息",
  email: "邮件",
  log: "系统记录"
};

const FLOW_STEPS = [
  { key: "submitted", label: "已提交" },
  { key: "review", label: "复核中" },
  { key: "approved", label: "已通过" },
  { key: "scheduled", label: "已预约" },
  { key: "arrived_verified", label: "到院核对" },
  { key: "surgery_completed", label: "手术完成" }
];

const CLINIC_CONTACTS = {
  "大风动物医院（东环店）": {
    phone: "18026901718",
    landline: "075528018071",
    address: "深圳市龙华区龙华街道三联社区建设路150号聚豪国际108",
    lat: null, lng: null
  },
  "大风动物医院（横岗店）": {
    phone: "17820633031",
    landline: "075528704890",
    address: "深圳市龙岗区横岗街道华侨新村社区隆盛花园S2栋商铺A1013",
    lat: null, lng: null
  }
};

function statusZh(code) {
  const k = String(code || "").trim();
  return STATUS_ZH[k] || k || "—";
}

function statusDesc(code) {
  const k = String(code || "").trim();
  return STATUS_DESC[k] || "—";
}

function isTerminated(code) {
  const s = String(code || "").trim();
  return s === "rejected" || s === "cancelled" || s === "no_show";
}

function isQuarantine(code) {
  const s = String(code || "").trim();
  return s === "quarantined" || s === "quarantine_restart_pending";
}

function deriveStepIndex(code) {
  const s = String(code || "").trim();
  if (!s) return 0;
  if (s === "draft") return 0;
  if (s === "pending_ai" || s === "pending_manual" || s === "pre_approved") return 1;
  if (s === "approved") return 2;
  if (s === "scheduled") return 3;
  if (s === "arrived_verified") return 4;
  if (s === "surgery_completed") return 5;
  if (isTerminated(s)) return 1;
  return 1;
}

function buildTimelineSteps(code) {
  const stepIndex = deriveStepIndex(code);
  const quarantine = isQuarantine(code);
  const halted = isTerminated(code) || quarantine;
  const currentStatusZh = statusZh(code);
  return FLOW_STEPS.map((step, idx) => {
    let state = "upcoming";
    if (idx < stepIndex) state = "done";
    else if (idx === stepIndex) state = halted ? "halted" : "current";
    return {
      ...step,
      idx,
      state,
      tag: state === "current" ? "当前" : state === "halted" ? (quarantine ? "隔离" : "终止") : "",
      meta: idx === stepIndex && currentStatusZh && currentStatusZh !== step.label ? currentStatusZh : "",
      is_last: idx === FLOW_STEPS.length - 1,
      line_state: idx < stepIndex ? "done" : ""
    };
  });
}

function nextActionText(info) {
  const s = String(info?.status || "").trim();
  if (s === "pending_ai" || s === "pending_manual" || s === "pre_approved") {
    return "等待医院复核。请保持电话畅通，如需补充材料医院会联系你。";
  }
  if (s === "approved") {
    return "已通过审核，请点击下方「去预约」选择手术时间。";
  }
  if (s === "scheduled") {
    const d = (info?.appointment_at || "").trim();
    return d ? `请按预约日期 ${d} 到院。` : "请按约定时间到院。";
  }
  if (s === "arrived_verified") {
    return "到院已核对，请按医院安排与医嘱处理。";
  }
  if (s === "surgery_completed") {
    return "手术已完成，请按医嘱护理；如同意展示，可在展示页查看术前术后资料。";
  }
  if (s === "rejected") return "可联系医院了解原因；如需继续，可补充材料后重新提交。";
  if (s === "cancelled") return "如需继续，请联系医院或重新提交申请。";
  if (s === "no_show") return "如需继续，请联系医院重新安排。";
  if (s === "quarantined") return "请点「重新申请」，上传猫咪近照后再提交。医院审核通过前不能预约，通过后即可预约。";
  if (s === "quarantine_restart_pending") return "近照已提交，请等待医院审核。通过后即可预约，通过前不能预约手术。";
  return "请联系医院确认进度。";
}

function normalizeNotifications(list) {
  const arr = Array.isArray(list) ? list : [];
  return arr.map((n) => ({
    ...n,
    channel_zh: CHANNEL_ZH[String(n?.channel || "").trim()] || (n?.channel || "—"),
    success_zh: n?.success ? "成功" : "失败"
  }));
}

function clinicContact(storeName) {
  const card = clinicStores.cardFor(storeName);
  const key = card ? card.value : String(storeName || "").trim();
  const row = CLINIC_CONTACTS[key];
  if (!row) return { phone: "", address: "", lat: null, lng: null };
  return Object.assign({}, row, card ? { address: card.address } : {});
}

function genderZh(g) {
  const k = String(g || "").trim().toLowerCase();
  if (!k) return "未填";
  if (k === "male") return "公";
  if (k === "female") return "母";
  if (k === "unknown") return "未知";
  return k || "未填";
}

function catTitle(item) {
  return (
    String(item?.cat_nickname || "").trim() ||
    (String(item?.health_note_brief || item?.health_note || "").trim()
      ? "未命名（可按流浪特征称呼）"
      : "未命名（按特征称呼）")
  );
}

function monthLabel(monthKey) {
  const m = /^(\d{4})-(\d{2})$/.exec(String(monthKey || "").trim());
  if (!m) return "更早";
  return `${m[1]}年${Number(m[2])}月`;
}

function groupOrdersByMonth(orders) {
  const groups = [];
  let current = null;
  (orders || []).forEach((order) => {
    const key = String(order.month_key || "").trim();
    if (!current || current.month_key !== key) {
      current = { month_key: key || "unknown", month_label: monthLabel(key), orders: [] };
      groups.push(current);
    }
    current.orders.push(order);
  });
  return groups;
}

function decorateOrder(item) {
  return {
    ...item,
    status_zh: statusZh(item.status),
    updated: item.updated_at || item.created_at || "",
    cat_title: catTitle(item),
    cat_gender_zh: genderZh(item.cat_gender),
    has_cover: !!item.cover_thumb_url
  };
}

function buildOrderDetail(info) {
  const st = String(info?.status || "").trim();
  const note = (info?.reject_reason || info?.note || "").trim();
  const terminated = isTerminated(st);
  const reasonText = terminated ? (note || "如需了解原因，请联系医院。") : note;
  const contact = clinicContact(info?.clinic_store);
  const view = {
    status: st,
    status_zh: statusZh(st),
    status_desc: statusDesc(st),
    step_index: deriveStepIndex(st),
    timeline_steps: buildTimelineSteps(st),
    terminated: terminated && !isQuarantine(st),
    quarantined: isQuarantine(st),
    can_book: info.can_book === true,
    can_restart: info.can_restart === true,
    restart_pending: info.restart_pending === true,
    idle_notice: info.idle_notice || "",
    quarantine_notice: info.quarantine_notice || "",
    restart_reject_reason: info.restart_reject_reason || "",
    next_action: nextActionText(info),
    reason_text: reasonText,
    contact,
    notifications: normalizeNotifications(info?.notifications)
  };
  return { info, view };
}

function photoUrls(list) {
  return (Array.isArray(list) ? list : []).map((p) => p && p.url).filter(Boolean);
}

module.exports = {
  statusZh,
  statusDesc,
  genderZh,
  catTitle,
  monthLabel,
  groupOrdersByMonth,
  decorateOrder,
  buildOrderDetail,
  photoUrls
};
