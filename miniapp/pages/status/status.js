const { runWithPrivacyGuard } = require("../../utils/privacy");
const subscribe = require("../../utils/subscribe");
const clinicStores = require("../../utils/clinic_stores");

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

Page({
  onShareAppMessage() {
    return { title: "大风动物医院 · 流浪猫 TNR 申请", path: "/pages/index/index" };
  },
  onShareTimeline() {
    return { title: "大风动物医院 · 流浪猫 TNR 申请" };
  },
  data: {
    myOrders: [],
    myOrdersLoading: false,
    openid: "",
    bindLoading: false,
    bindStatusText: "",
    claimPhone: "",
    claimIdNumber: "",
    claimLoading: false,
    claimStatusText: "",
    notifyPrompt: false,
    notifyOpenSettings: false
  },

  _pendingExpandId: "",

  onLoad(q) {
    const urlId = q.id || wx.getStorageSync("LAST_APP_ID") || "";
    const openid = wx.getStorageSync("WECHAT_OPENID") || "";
    this._pendingExpandId = String(urlId || "").trim().replace(/^#/, "");
    this.setData({ openid: String(openid || "") });
    subscribe.prefetch("status");
    this.fetchMyOrders();
    this._refreshNotifyPrompt();
  },

  async _refreshNotifyPrompt() {
    const openid = this.data.openid || "";
    if (!openid) return;
    const [status, setting] = await Promise.all([
      subscribe.fetchStatus(openid, "status"),
      subscribe.readSetting()
    ]);
    const ids = (status && status.suggested_template_ids) || subscribe.cachedIds("review");
    this._suggestedIds = ids;
    this.setData({
      notifyPrompt: !!(status && status.needs_prompt),
      notifyOpenSettings: subscribe.shouldOpenSettings(setting, ids) || !!(status && status.open_settings)
    });
  },

  onReauthNotify() {
    if (this.data.notifyOpenSettings) {
      subscribe.openSettings();
      return;
    }
    const ids = (this._suggestedIds && this._suggestedIds.length)
      ? this._suggestedIds.slice(0, 3)
      : subscribe.cachedIds("review");
    const openid = this.data.openid || "";
    if (!ids.length) {
      wx.showToast({ title: "通知模板未就绪", icon: "none" });
      return;
    }
    wx.requestSubscribeMessage({
      tmplIds: ids,
      success: (res) => {
        subscribe.report(openid, "status_reauth", res);
        const ok = subscribe.acceptedAny(res);
        this.setData({ notifyPrompt: !ok });
        if (ok) wx.showToast({ title: "通知已开启", icon: "success" });
        else {
          wx.showModal({
            title: "还没有允许通知",
            content: subscribe.PROMPT + "。若弹窗没出现，请到设置里打开订阅消息。",
            confirmText: "去设置",
            cancelText: "知道了",
            success: (modal) => { if (modal.confirm) subscribe.openSettings(); }
          });
        }
      },
      fail: () => subscribe.openSettings()
    });
  },

  // 点击订单卡片：折叠/展开
  tapOrder(e) {
    const id = String(e.currentTarget.dataset.id || "");
    const idx = Number(e.currentTarget.dataset.index);
    if (!id) return;
    const orders = this.data.myOrders;
    const order = orders[idx];
    if (!order) return;

    if (order.expanded) {
      this.setData({ [`myOrders[${idx}].expanded`]: false });
      return;
    }
    if (!this._detailSubscribed) {
      this._detailSubscribed = true;
      const ids = (this._suggestedIds && this._suggestedIds.length)
        ? this._suggestedIds.slice(0, 3)
        : subscribe.cachedIds("status");
      if (ids.length && !this.data.notifyOpenSettings) {
        wx.requestSubscribeMessage({
          tmplIds: ids,
          complete: (res) => subscribe.report(this.data.openid, "status_detail", res || {})
        });
      }
    }
    // 折叠其他已展开的
    orders.forEach((o, i) => {
      if (o.expanded) this.setData({ [`myOrders[${i}].expanded`]: false });
    });
    this.setData({ [`myOrders[${idx}].expanded`]: true });
    // 如果尚未加载详情则拉取
    if (!order.detail) {
      this._fetchOrderDetail(id, idx);
    }
  },

  _fetchOrderDetail(id, idx) {
    this.setData({ [`myOrders[${idx}].detailLoading`]: true, [`myOrders[${idx}].detailError`]: "" });
    wx.login({
      success: (loginRes) => this._requestOrderDetail(id, idx, (loginRes && loginRes.code) || ""),
      fail: () => this.setData({
        [`myOrders[${idx}].detailError`]: "请先完成微信登录",
        [`myOrders[${idx}].detailLoading`]: false
      })
    });
  },

  _requestOrderDetail(id, idx, code) {
    const app = getApp();
    wx.request({
      url: app.globalData.apiBase + `/api/app/${encodeURIComponent(id)}/status`,
      method: "GET",
      data: { code },
      success: (res) => {
        if (res.statusCode >= 200 && res.statusCode < 300) {
          const detail = buildOrderDetail(res.data || {});
          this.setData({
            [`myOrders[${idx}].detail`]: detail,
            [`myOrders[${idx}].detailLoading`]: false
          });
        } else {
          const msg = (res.data && (res.data.detail || res.data.message)) || `加载失败（${res.statusCode}）`;
          this.setData({
            [`myOrders[${idx}].detailError`]: String(msg),
            [`myOrders[${idx}].detailLoading`]: false
          });
        }
      },
      fail: (e) => {
        this.setData({
          [`myOrders[${idx}].detailError`]: (e && e.errMsg) || "网络错误",
          [`myOrders[${idx}].detailLoading`]: false
        });
      }
    });
  },

  fetchMyOrders() {
    this.setData({ myOrdersLoading: true });
    wx.login({
      fail: () => this.setData({ myOrdersLoading: false }),
      success: (loginRes) => {
        const code = (loginRes && loginRes.code) || "";
        if (!code) {
          this.setData({ myOrdersLoading: false });
          return;
        }
        this._requestMyOrders(code);
      }
    });
  },

  _requestMyOrders(code) {
    const app = getApp();
    wx.request({
      url: app.globalData.apiBase + "/api/wechat/my-apps",
      method: "POST",
      data: { code },
      header: { "content-type": "application/json" },
      success: (res) => {
        const j = res.data || {};
        const items = Array.isArray(j.items) ? j.items : [];
        const myOrders = items.map((it) => ({
          ...it,
          status_zh: statusZh(it.status),
          updated: it.updated_at || it.created_at || "",
          cat_title:
            String(it.cat_nickname || "").trim() ||
            (String(it.health_note_brief || "").trim() ? "未命名（可按流浪特征称呼）" : "未命名（按特征称呼）"),
          cat_gender_zh: genderZh(it.cat_gender),
          expanded: false,
          detailLoading: false,
          detailError: "",
          detail: null
        }));
        this.setData({ myOrders, myOrdersLoading: false });
        // 自动展开：优先 URL 指定，否则展开第一条
        const pendingId = this._pendingExpandId || "";
        let targetIdx = pendingId
          ? myOrders.findIndex((o) => String(o.id) === pendingId)
          : 0;
        if (targetIdx < 0) targetIdx = 0;
        if (myOrders.length > targetIdx) {
          const targetId = String(myOrders[targetIdx].id || "");
          this.setData({ [`myOrders[${targetIdx}].expanded`]: true });
          this._fetchOrderDetail(targetId, targetIdx);
        }
      },
      fail: () => this.setData({ myOrdersLoading: false })
    });
  },

  goRestart(e) {
    const idx = Number(e.currentTarget.dataset.index || 0);
    const order = this.data.myOrders[idx] || {};
    const id = (order.detail && order.detail.info && order.detail.info.id) || order.id || "";
    if (!id) return;
    wx.navigateTo({ url: `/pages/reapply/index?id=${id}` });
  },

  goBookTNR(e) {
    const idx = Number(e.currentTarget.dataset.index || 0);
    const order = this.data.myOrders[idx] || {};
    const info = (order.detail && order.detail.info) || {};
    const id = info.id || order.id || "";
    const store = encodeURIComponent(info.clinic_store || "");
    const name = encodeURIComponent(info.applicant_name || "");
    const phone = encodeURIComponent(info.phone || "");
    const cat = encodeURIComponent(info.cat_nickname || "");
    const gender = encodeURIComponent(info.cat_gender || "");
    wx.navigateTo({
      url: `/pages/appointment/index?from_app=${id}&store=${store}&customer_name=${name}&phone=${phone}&pet_name=${cat}&pet_gender=${gender}&category=tnr`
    });
  },

  onClaimPhoneInput(e) {
    this.setData({ claimPhone: String((e && e.detail ? e.detail.value : "") || "").trim() });
  },
  onClaimIdInput(e) {
    this.setData({ claimIdNumber: String((e && e.detail ? e.detail.value : "") || "").trim().toUpperCase() });
  },

  claimHistoryOrders() {
    const phone = String(this.data.claimPhone || "").trim();
    const id_number = String(this.data.claimIdNumber || "").trim().toUpperCase();
    if (!/^1\d{10}$/.test(phone)) {
      wx.showModal({ title: "提示", content: "请填写 11 位中国大陆手机号。", showCancel: false });
      return;
    }
    if (!(id_number.length === 18 ? /^\d{17}[\dX]$/.test(id_number) : id_number.length === 15 ? /^\d{15}$/.test(id_number) : false)) {
      wx.showModal({ title: "提示", content: "请填写正确的 15 或 18 位身份证号（末位可为 X）。", showCancel: false });
      return;
    }
    this.setData({ claimLoading: true, claimStatusText: "正在找回历史订单…" });
    wx.login({
      fail: () => {
        this.setData({ claimLoading: false, claimStatusText: "找回失败：请先完成微信登录" });
      },
      success: (loginRes) => {
        const code = (loginRes && loginRes.code) || "";
        if (!code) {
          this.setData({ claimLoading: false, claimStatusText: "找回失败：请先完成微信登录" });
          return;
        }
        this._requestClaim(code, phone, id_number);
      }
    });
  },

  _requestClaim(code, phone, id_number) {
    const app = getApp();
    wx.request({
      url: app.globalData.apiBase + "/api/wechat/claim-apps",
      method: "POST",
      data: { code, phone, id_number },
      header: { "content-type": "application/json" },
      success: (res) => {
        if (res.statusCode >= 200 && res.statusCode < 300) {
          const updated = Number((res.data || {}).updated || 0);
          this.setData({
            claimStatusText: updated
              ? `找回成功：已关联 ${updated} 条历史订单。`
              : "未找到可关联的历史订单（可能之前已关联或信息不匹配）。"
          });
          this.fetchMyOrders();
        } else {
          const msg = (res.data && (res.data.detail || res.data.message)) || `找回失败（${res.statusCode}）`;
          this.setData({ claimStatusText: "找回失败：" + msg });
          wx.showModal({ title: "找回失败", content: String(msg), showCancel: false });
        }
      },
      fail: (e) => {
        const msg = (e && e.errMsg) || "请求失败，请检查网络与后端地址。";
        this.setData({ claimStatusText: "找回失败：" + msg });
        wx.showModal({ title: "找回失败", content: String(msg), showCancel: false });
      },
      complete: () => this.setData({ claimLoading: false })
    });
  },

  async bindAccount() {
    const app = getApp();
    this.setData({ bindLoading: true, bindStatusText: "正在绑定账号…" });

    const withTimeout = (promise, ms, label) =>
      new Promise((resolve, reject) => {
        const t = setTimeout(() => reject(new Error(label + " 超时")), ms);
        Promise.resolve(promise).then((v) => { clearTimeout(t); resolve(v); })
          .catch((e) => { clearTimeout(t); reject(e); });
      });

    const fetchConfig = () =>
      new Promise((resolve) => {
        wx.request({
          url: app.globalData.apiBase + "/api/wechat/config",
          method: "GET",
          success: (res) => resolve((res && res.data) || {}),
          fail: () => resolve({})
        });
      });

    const postJson = (path, data) =>
      new Promise((resolve, reject) => {
        wx.request({
          url: app.globalData.apiBase + path,
          method: "POST",
          data,
          header: { "content-type": "application/json" },
          success: (res) => {
            if (res.statusCode >= 200 && res.statusCode < 300) resolve(res.data || {});
            else reject(res);
          },
          fail: reject
        });
      });

    try {
      const tmplIds = subscribe.cachedIds("status");
      let subRes = {};
      if (tmplIds.length) {
        this.setData({ bindStatusText: "正在弹出订阅授权…" });
        subRes = await withTimeout(wx.requestSubscribeMessage({ tmplIds }), 12000, "订阅授权");
      }
      this.setData({ bindStatusText: "正在登录…" });
      const loginRes = await withTimeout(wx.login(), 8000, "微信登录");
      const data = await withTimeout(postJson("/api/wechat/login", { code: loginRes.code }), 8000, "换取openid");
      const openid = (data.openid || "").trim();
      if (!openid) throw new Error("未获取到 openid");
      try { wx.setStorageSync("WECHAT_OPENID", openid); } catch (e2) {}
      await subscribe.report(openid, "status_bind", subRes);
      this.setData({ openid, bindStatusText: "绑定成功，正在加载订单…" });
      this.fetchMyOrders();
      this._refreshNotifyPrompt();
      this.setData({
        bindStatusText: subscribe.acceptedAny(subRes)
          ? "绑定成功，通知已开启。"
          : "绑定成功。通知未允许，请点下方按钮重新授权，否则收不到进度。"
      });
    } catch (e) {
      const msg = (e && (e.errMsg || e.message)) || "绑定失败";
      this.setData({ bindStatusText: "绑定失败：" + msg });
      wx.showModal({ title: "绑定失败", content: String(msg), showCancel: false });
    } finally {
      this.setData({ bindLoading: false });
    }
  }
});
