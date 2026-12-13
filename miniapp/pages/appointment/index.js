const { getJson, postJson, wxLoginCode } = require("../../utils/api");
const subscribe = require("../../utils/subscribe");
const clinicStores = require("../../utils/clinic_stores");

const BEAUTY_ADDON_OPTIONS = ["去浮毛", "SPA", "护发素", "纯手剪", "药浴", "去油"];
// 与后端 _BEAUTY_ADDON_EXTRA_MINUTES 一致。去浮毛即价目表「去底绒」，按体重加时；
// 没有体重时按体型取更长的一档。接口返回 addon_extra_minutes 后会覆盖这份本地表。
const DESHED_ADDON_RULE = {
  mode: "weight",
  label: "去底绒",
  bands: {
    cat: [
      { lo_kg: null, hi_kg: 3, lo_inclusive: false, hi_inclusive: false, minutes: 30 },
      { lo_kg: 3, hi_kg: 5, lo_inclusive: true, hi_inclusive: true, minutes: 30 },
      { lo_kg: 5, hi_kg: null, lo_inclusive: false, hi_inclusive: false, minutes: 45 },
    ],
    dog: [
      { lo_kg: null, hi_kg: 5, lo_inclusive: false, hi_inclusive: false, minutes: 30 },
      { lo_kg: 5, hi_kg: 10, lo_inclusive: true, hi_inclusive: true, minutes: 30 },
      { lo_kg: 10, hi_kg: 20, lo_inclusive: true, hi_inclusive: true, minutes: 45 },
      { lo_kg: 20, hi_kg: 30, lo_inclusive: true, hi_inclusive: true, minutes: 60 },
      { lo_kg: 30, hi_kg: null, lo_inclusive: false, hi_inclusive: false, minutes: 90 },
    ],
  },
  size_order: ["微小型犬", "中大型犬", "小型犬", "中型犬", "大型犬", "大型猫", "中型猫", "小型猫"],
  size_minutes: {
    "微小型犬": 30, "小型犬": 30, "中型犬": 45, "中大型犬": 60, "大型犬": 90,
    "小型猫": 30, "中型猫": 30, "大型猫": 45,
  },
  species_fallback_minutes: { cat: 45, dog: 90 },
  unknown_minutes: 90,
};
const BEAUTY_ADDON_EXTRA = {
  "去浮毛": DESHED_ADDON_RULE,
  "去底绒": DESHED_ADDON_RULE,
  "SPA": 0,
  "护发素": 0,
  "纯手剪": 0,
  "药浴": 0,
  "去油": 0,
};

function bandContains(band, weight) {
  if (band.lo_kg !== null && band.lo_kg !== undefined) {
    if (band.lo_inclusive ? weight < band.lo_kg : weight <= band.lo_kg) return false;
  }
  if (band.hi_kg !== null && band.hi_kg !== undefined) {
    if (band.hi_inclusive ? weight > band.hi_kg : weight >= band.hi_kg) return false;
  }
  return true;
}
function addonRuleMinutes(rule, service, size, weight) {
  if (typeof rule === "number") return rule > 0 ? rule : 0;
  if (!rule || rule.mode !== "weight") return 0;
  let species = "";
  if (service && service.indexOf("猫") >= 0) species = "cat";
  else if (service && service.indexOf("犬") >= 0) species = "dog";
  else if (size && size.indexOf("猫") >= 0) species = "cat";
  else if (size && size.indexOf("犬") >= 0) species = "dog";
  const w = Number(weight);
  if (w > 0) {
    const speciesList = species === "cat" || species === "dog" ? [species] : ["cat", "dog"];
    let best = 0;
    speciesList.forEach((sp) => {
      (rule.bands[sp] || []).forEach((band) => {
        if (bandContains(band, w)) best = Math.max(best, Number(band.minutes) || 0);
      });
    });
    if (best > 0) return best;
  }
  const order = rule.size_order || [];
  for (let i = 0; i < order.length; i++) {
    if (size && size.indexOf(order[i]) >= 0) return Number((rule.size_minutes || {})[order[i]]) || 0;
  }
  if (species && rule.species_fallback_minutes && rule.species_fallback_minutes[species]) {
    return Number(rule.species_fallback_minutes[species]) || 0;
  }
  return Number(rule.unknown_minutes) || 0;
}
function beautyAddonExtraTotal(map, names, service, size, weight) {
  let total = 0;
  const seen = {};
  (names || []).forEach((name) => {
    const key = String(name || "").trim();
    if (!key || !map) return;
    const rule = map[key];
    if (rule && typeof rule === "object") {
      const label = rule.label || key;
      if (seen[label]) return;
      seen[label] = true;
      total += addonRuleMinutes(rule, service, size, weight);
      return;
    }
    const n = Number(rule);
    if (n > 0) total += n;
  });
  return total;
}
const BEAUTY_COAT_OPTIONS  = ["长毛", "短毛"];
// 与 app.main 的 BEAUTY_DOG_SIZE_OPTIONS / BEAUTY_CAT_SIZE_OPTIONS 一致。下界含、上界不含。
const BEAUTY_SIZE_DOG      = ["微小型犬（不足 3kg）", "小型犬（3kg 至不足 12kg）", "中型犬（12kg 至不足 18kg）", "中大型犬（18kg 至不足 28kg）", "大型犬（28kg 及以上）"];
const BEAUTY_SIZE_CAT      = ["大型猫（5kg 及以上）", "中型猫（3kg 至不足 5kg）", "小型猫（不足 3kg）"];

function todayString() {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

Page({
  onShareAppMessage() {
    return { title: "大风动物医院 · TNR手术预约", path: "/pages/appointment/index" };
  },
  onShareTimeline() {
    return { title: "大风动物医院 · TNR手术预约" };
  },
  data: {
    loading: true,
    submitting: false,
    notifyPrompt: false,
    notifyOpenSettings: false,
    // 老顾客识别
    boundProfile: { bound: false, pets: [] },
    selectedPetId: 0,
    lookupHit: false,
    lookupPhone: "",
    categories: [],
    stores: [],
    petGenders: [],
    serviceOptions: [],
    selectedCategoryMeta: null,
    selectedServiceMeta: null,
    timeSlots: [],
    dateStart: "",
    timeRangeStart: "",
    timeRangeEnd: "",
    tnrHourHint: "",
    categoryIndex: 0,
    serviceIndex: 0,
    storeIndex: -1,
    storeCards: clinicStores.CARDS,
    tnrStoreCard: null,
    tnrAppStore: "",
    tnrStoreKicker: "",
    tnrStoreMissing: false,
    storeOverrideAck: "",
    petGenderIndex: 0,
    // 代预约
    proxyRelations: [
      { label: '本人预约', value: '' },
      { label: '家人代预约', value: '家人' },
      { label: '朋友 / 同事代预约', value: '朋友' },
      { label: '其他', value: '其他' },
    ],
    proxyRelationIndex: 0,
    isProxy: false,
    proxyConsent: false,
    // 美容专属
    isBeauty: false,
    beautyAddonOptions: BEAUTY_ADDON_OPTIONS.map(n => ({ name: n, checked: false })),
    beautySizeOptions: [],
    beautyCoatOptions: BEAUTY_COAT_OPTIONS,
    beautySizeIndex: 0,
    beautyCoatIndex: 0,
    // 美容时段
    beautyDuration: 0,
    beautyDurationDisplay: "",
    beautySlots: [],
    beautySlotIndex: -1,
    beautySlotLoading: false,
    beautySlotError: "",
    beautyDisclaimer: "以上占用时间为估算时间。如动物不配合或毛量超出预估，实际服务时长可能有所浮动，具体以门店实际执行时间为准。",
    editMode: false,
    editApptId: 0,
    arrivalNoticeVisible: false,
    // TNR 已通过申请列表（用于自动/手动关联）
    tnrApps: [],
    tnrAppIndex: 0,
    canBookTnr: false,
    form: {
      category: "",
      service_name: "",
      duration_minutes: 30,
      store: "",
      appointment_date: "",
      appointment_time: "13:00",
      customer_name: "",
      phone: "",
      pet_name: "",
      pet_gender: "unknown",
      related_application_id: "",
      notes: "",
      // 代预约
      is_proxy: false,
      proxy_name: "",
      proxy_phone: "",
      proxy_relation: "",
      // 美容附加（提交时填充）
      pet_size: "",
      coat_length: "",
      addon_services: ""
    }
  },

  onLoad(options) {
    if (options && options.mode === 'edit' && options.id) {
      this._editId = Number(options.id);
      this.setData({ editMode: true, editApptId: this._editId });
    }
    if (options) {
      this._prefill = {};
      if (options.from_app)      this._prefill.related_application_id = options.from_app;
      if (options.store)         this._prefill.store = decodeURIComponent(options.store);
      if (options.customer_name) this._prefill.customer_name = decodeURIComponent(options.customer_name);
      if (options.phone)         this._prefill.phone = decodeURIComponent(options.phone);
      if (options.pet_name)      this._prefill.pet_name = decodeURIComponent(options.pet_name);
      if (options.pet_gender)    this._prefill.pet_gender = decodeURIComponent(options.pet_gender);
      if (options.category)      this._prefill.category = decodeURIComponent(options.category);
    }
    this.loadConfig();
    this.loadMyProfile();
  },

  onShow() {
    // bind 页 navigateBack 回来时重新查档案 → 显示新绑定的客户信息
    if (this._mounted) this.loadMyProfile();
    this._mounted = true;
    subscribe.prefetch("appointment");
    this._refreshNotifyPrompt();
  },

  async _refreshNotifyPrompt() {
    let openid = "";
    try { openid = wx.getStorageSync("WECHAT_OPENID") || ""; } catch (e) {}
    if (!openid) return;
    const [status, setting] = await Promise.all([
      subscribe.fetchStatus(openid, "appointment"),
      subscribe.readSetting()
    ]);
    const ids = (status && status.suggested_template_ids) || subscribe.cachedIds("appointment");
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
    const ids = (this._suggestedIds && this._suggestedIds.length) ? this._suggestedIds : subscribe.cachedIds("appointment");
    let openid = "";
    try { openid = wx.getStorageSync("WECHAT_OPENID") || ""; } catch (e) {}
    if (!ids.length) {
      wx.showToast({ title: "通知模板未就绪", icon: "none" });
      return;
    }
    wx.requestSubscribeMessage({
      tmplIds: ids.slice(0, 3),
      success: (res) => {
        subscribe.report(openid, "appointment_reauth", res);
        const ok = subscribe.acceptedAny(res);
        this.setData({ notifyPrompt: !ok });
        if (!ok) {
          wx.showModal({
            title: "还没有允许通知",
            content: subscribe.PROMPT + "。若弹窗没出现，请到设置里打开订阅消息。",
            confirmText: "去设置",
            cancelText: "知道了",
            success: (modal) => { if (modal.confirm) subscribe.openSettings(); }
          });
        } else {
          wx.showToast({ title: "通知已开启", icon: "success" });
        }
      },
      fail: () => subscribe.openSettings()
    });
  },

  // 老顾客识别：用 openid 查档案
  async loadMyProfile() {
    try {
      const { getJson, wxLoginCode } = require("../../utils/api");
      const code = await wxLoginCode();
      const data = await getJson("/api/wechat/my-profile", { code });
      if (data && data.bound) {
        const patch = { boundProfile: data };
        // 自动填客户名 + 手机号（如果用户表单还没填）
        if (!this.data.form.customer_name && data.name) {
          patch["form.customer_name"] = data.name;
        }
        if (!this.data.form.phone && data.phone) {
          patch["form.phone"] = data.phone;
        }
        this.setData(patch);
      } else {
        this.setData({ boundProfile: { bound: false, pets: [] } });
      }
    } catch (e) {
      // 静默：识别失败不影响预约流程
    }
  },

  // 点击宠物 chip 自动填本次预约的宠物信息
  onSelectMyPet(e) {
    const petId = Number(e.currentTarget.dataset.petid || 0);
    const petName = String(e.currentTarget.dataset.petname || "");
    const petGender = String(e.currentTarget.dataset.petgender || "unknown");
    const idx = (this.data.petGenders || []).findIndex(g => g.value === petGender);
    this.setData({
      selectedPetId: petId,
      "form.pet_name": petName,
      "form.pet_gender": petGender,
      petGenderIndex: idx >= 0 ? idx : 0,
    });
  },

  // 手机号失焦时如果未绑老顾客，查这个号有没有档案
  async onPhoneBlur(e) {
    const phone = String((e.detail && e.detail.value) || this.data.form.phone || "").trim();
    if (this.data.boundProfile.bound) return; // 已绑就不查
    if (!/^1\d{10}$/.test(phone)) {
      this.setData({ lookupHit: false });
      return;
    }
    if (phone === this.data.lookupPhone) return; // 没变就不重复查
    try {
      const { getJson } = require("../../utils/api");
      const data = await getJson("/api/customer/lookup?phone=" + encodeURIComponent(phone));
      this.setData({
        lookupHit: !!(data && data.found),
        lookupPhone: phone,
      });
    } catch (e) {}
  },

  // 跳绑定页 → 完成后 navigateBack 自动回来
  goBind() {
    wx.navigateTo({ url: "/pages/bind/bind?phone=" + encodeURIComponent(this.data.form.phone || "") });
  },

  goStatus() {
    wx.navigateTo({ url: "/pages/status/status" });
  },

  async ensureOpenid() {
    try {
      const saved = wx.getStorageSync("WECHAT_OPENID") || "";
      if (saved) return String(saved);
    } catch (e) {}
    const loginRes = await wx.login();
    if (!loginRes || !loginRes.code) throw new Error("微信登录失败");
    const data = await postJson("/api/wechat/login", { code: loginRes.code });
    const openid = (data && data.openid) || "";
    if (!openid) throw new Error("未获取到 openid");
    try { wx.setStorageSync("WECHAT_OPENID", openid); } catch (e) {}
    return openid;
  },

  async loadConfig() {
    this.setData({ loading: true });
    try {
      // 并行拉取配置 + 用户 TNR 审核状态 + TNR 门店配额状态
      const { wxLoginCode } = require("../../utils/api");
      let tnrCode = "";
      let banCode = "";
      try { tnrCode = await wxLoginCode(); } catch (e) {}
      try { banCode = await wxLoginCode(); } catch (e) {}
      const phone = wx.getStorageSync("USER_PHONE") || "";
      const [cfg, tnrStatus, tnrStoreStatus] = await Promise.all([
        getJson("/api/appointments/config"),
        tnrCode ? getJson("/api/wechat/my-tnr-status", { code: tnrCode }).catch(() => ({ has_approved: false })) : Promise.resolve({ has_approved: false }),
        getJson("/api/tnr-store-status", { code: banCode, phone }).catch(() => ({ stores: [], is_banned: false })),
      ]);
      const hasApprovedTnr = !!(tnrStatus && tnrStatus.has_approved);
      this._hasApprovedTnr = hasApprovedTnr;
      this._tnrHours = (cfg && cfg.tnr_hours) || {};
      this._approvedApps = (tnrStatus && Array.isArray(tnrStatus.approved_apps)) ? tnrStatus.approved_apps : [];
      this._tnrStoreStatus = tnrStoreStatus || { stores: [], is_banned: false };

      // 小程序只开放审核通过后的 TNR 手术预约；普通业务由员工在桌面端代约。
      const categories = (Array.isArray(cfg.categories) ? cfg.categories : [])
        .filter(c => c.value === "tnr");
      const stores      = Array.isArray(cfg.stores)       ? cfg.stores      : [];
      const petGenders  = Array.isArray(cfg.pet_genders)  ? cfg.pet_genders : [];
      const bookingWindow = cfg.booking_window || {};
      const firstCategory = categories[0] || { value: "", services: [], time_slots: [] };
      const serviceOptions = Array.isArray(firstCategory.services) ? firstCategory.services : [];
      const firstService  = serviceOptions[0] || { name: "", duration_minutes: 30 };
      let initialStoreIndex = -1;
      let initialStore = "";
      const firstGender   = petGenders[0] || { value: "unknown" };
      const startDate     = bookingWindow.start_date || todayString();
      const timeRange     = firstCategory.time_range || {};
      const firstTime =
        (Array.isArray(firstCategory.time_slots) && firstCategory.time_slots[0]) ||
        timeRange.start || firstService.default_time || "13:00";

      const isBeauty = firstCategory.value === "beauty";
      if (isBeauty) {
        const gangIdx = stores.findIndex(s => s.indexOf("横岗") >= 0);
        if (gangIdx >= 0) {
          initialStoreIndex = gangIdx;
          initialStore = stores[gangIdx];
        }
      }
      const initSizeOpts = isBeauty ? this._beautySizeFor(firstService.name) : [];
      // 如果第一个板块是 TNR 且有已通过申请，自动填入第一个
      const initTnrApps = this._approvedApps;
      const initTnrAppId = (firstCategory.value === "tnr" && initTnrApps.length > 0)
        ? String(initTnrApps[0].id) : "";
      this.setData({
        loading: false,
        categories,
        stores,
        petGenders,
        serviceOptions,
        selectedCategoryMeta: firstCategory,
        selectedServiceMeta: firstService,
        timeSlots: Array.isArray(firstCategory.time_slots) ? firstCategory.time_slots : [],
        dateStart: startDate,
        timeRangeStart: timeRange.start || "",
        timeRangeEnd:   timeRange.end   || "",
        isBeauty,
        beautySizeOptions: initSizeOpts,
        beautySizeIndex: 0,
        beautyCoatIndex: 0,
        tnrApps: initTnrApps,
        tnrAppIndex: 0,
        canBookTnr: hasApprovedTnr,
        storeIndex: initialStoreIndex,
        "form.category":          firstCategory.value || "",
        "form.service_name":      firstService.name   || "",
        "form.duration_minutes":  firstService.duration_minutes || 30,
        "form.store":             initialStore,
        "form.pet_gender":        firstGender.value || "unknown",
        "form.appointment_date":  startDate,
        "form.appointment_time":  firstTime,
        "form.pet_size":    isBeauty ? (initSizeOpts[0] || "") : "",
        "form.coat_length": isBeauty ? (BEAUTY_COAT_OPTIONS[0] || "") : "",
        "form.related_application_id": initTnrAppId,
      });
      const prefillSnapshot = this._prefill || {};
      this._applyPrefill(categories, stores, petGenders);
      if (!this._editId && firstCategory.value === "tnr") {
        this.setData(this._bindTnrApplicationStore(
          stores,
          prefillSnapshot.related_application_id || initTnrAppId,
          prefillSnapshot.store || ""
        ));
      }
      // 编辑模式：加载原预约数据并覆盖预填
      if (this._editId) {
        this._loadEditData(categories, stores, petGenders);
      }
    } catch (e) {
      this.setData({ loading: false });
      wx.showModal({
        title: "加载预约配置失败",
        content: (e && (e.detail || e.message || e.errMsg)) || "请检查本地联调后端是否已启动。",
        showCancel: false
      });
    }
  },

  // ── 本地估算时长（与后端 _calc_beauty_duration 逻辑一致） ──
  _addonExtraMinutes(addonOptions) {
    const map = this._beautyAddonExtra || BEAUTY_ADDON_EXTRA;
    const checked = Array.isArray(addonOptions) ? addonOptions.filter(a => a.checked) : [];
    const form = (this.data && this.data.form) || {};
    return beautyAddonExtraTotal(
      map,
      checked.map(item => item.name),
      form.service_name || "",
      form.pet_size || "",
      null,
    );
  },

  _calcBeautyDuration(sn, sz, cl, addonOptions) {
    const isLong  = cl === "长毛";
    const isWash  = sn.indexOf("洗护") >= 0;
    let base = 60;
    if (sn.indexOf("犬") >= 0) {
      if      (sz.indexOf("微小型") >= 0) base = isWash ? 30  : 90;
      else if (sz.indexOf("小型犬") >= 0) base = isWash ? 60  : 120;
      else if (sz.indexOf("中大型") >= 0) base = isWash ? (isLong ? 120 : 90)  : 180;
      else if (sz.indexOf("中型犬") >= 0) base = isWash ? (isLong ? 90  : 60)  : 150;
      else if (sz.indexOf("大型犬") >= 0) base = isWash ? (isLong ? 150 : 120) : 210;
    } else if (sn.indexOf("猫") >= 0) {
      if      (sz.indexOf("大型猫") >= 0) base = isWash ? 120 : 150;
      else if (sz.indexOf("中型猫") >= 0) base = 120;
      else if (sz.indexOf("小型猫") >= 0) base = isWash ? 90 : 120;
    }
    base += this._addonExtraMinutes(addonOptions);
    return base;
  },

  _durationDisplay(mins) {
    const h = Math.floor(mins / 60);
    const m = mins % 60;
    if (h === 0) return `${m}分钟`;
    return m ? `${h}小时${m}分钟` : `${h}小时`;
  },

  // ── 触发时段查询（防抖 400ms） ──
  scheduleBeautySlots() {
    if (this._beautySlotTimer) clearTimeout(this._beautySlotTimer);
    this._beautySlotTimer = setTimeout(() => this.fetchBeautySlots(), 400);
  },

  async fetchBeautySlots() {
    const { form, beautyAddonOptions } = this.data;
    const sn = form.service_name  || "";
    const sz = form.pet_size      || "";
    const cl = form.coat_length   || "";

    // 先本地计算时长，立即更新显示
    const dur = this._calcBeautyDuration(sn, sz, cl, beautyAddonOptions);
    const durDisplay = this._durationDisplay(dur);
    const patch = {
      beautyDuration: dur,
      beautyDurationDisplay: durDisplay,
      "form.duration_minutes": dur,
    };

    if (!sn || !sz || !cl) {
      this.setData(Object.assign(patch, { beautySlots: [], beautySlotIndex: -1 }));
      return;
    }

    // 若无日期，只更新时长不查时段
    if (!form.appointment_date || !form.store) {
      this.setData(Object.assign(patch, { beautySlots: [], beautySlotIndex: -1 }));
      return;
    }

    this.setData(Object.assign(patch, { beautySlotLoading: true, beautySlotError: "" }));
    try {
      const checked = beautyAddonOptions.filter(a => a.checked).map(a => a.name).join(",");
      const qs = `service=${encodeURIComponent(sn)}&pet_size=${encodeURIComponent(sz)}&coat_length=${encodeURIComponent(cl)}&addons=${encodeURIComponent(checked)}&date=${form.appointment_date}&store=${encodeURIComponent(form.store)}`;
      const res = await getJson(`/api/appointments/beauty-slots?${qs}`);
      if (res.addon_extra_minutes && typeof res.addon_extra_minutes === "object") {
        this._beautyAddonExtra = res.addon_extra_minutes;
      }
      const slots = res.available_slots || [];
      const slotIndex = slots.length > 0 ? 0 : -1;
      const serverDur = Number(res.duration_minutes || dur);
      this.setData({
        beautySlotLoading: false,
        beautySlots: slots,
        beautySlotIndex: slotIndex,
        beautyDuration: serverDur,
        beautyDurationDisplay: res.duration_display || this._durationDisplay(serverDur),
        "form.appointment_time": slotIndex >= 0 ? slots[0] : form.appointment_time,
        "form.duration_minutes": serverDur,
      });
    } catch (e) {
      const msg = (e && (e.errMsg || e.detail || e.message)) ? `获取时段失败（${e.errMsg || e.detail || e.message}）` : "获取可预约时段失败，请稍后重试。";
      this.setData({
        beautySlotLoading: false,
        beautySlotError: msg,
      });
    }
  },

  onRetryBeautySlots() {
    this.setData({ beautySlotError: "" });
    this.fetchBeautySlots();
  },

  onBeautySlotTap(e) {
    const idx  = Number(e.currentTarget.dataset.idx);
    const time = e.currentTarget.dataset.time || "";
    this.setData({ beautySlotIndex: idx, "form.appointment_time": time });
  },

  _beautySizeFor(serviceName) {
    if (!serviceName) return [];
    if (serviceName.indexOf("犬") >= 0) return BEAUTY_SIZE_DOG;
    if (serviceName.indexOf("猫") >= 0) return BEAUTY_SIZE_CAT;
    return [];
  },

  async _loadEditData(categories, stores, petGenders) {
    try {
      const { wxLoginCode } = require("../../utils/api");
      const code = await wxLoginCode();
      const appt = await postJson(`/api/wechat/appointments/${this._editId}/get`, { code });
      const patch = {
        "form.customer_name":    appt.customer_name  || "",
        "form.phone":            appt.phone_masked   || "",   // 脱敏显示，用户可重填
        "form.pet_name":         appt.pet_name       || "",
        "form.pet_gender":       appt.pet_gender     || "unknown",
        "form.appointment_date": appt.appointment_date || "",
        "form.appointment_time": appt.appointment_time || "",
        "form.notes":            appt.notes          || "",
        "form.category":         appt.category       || "",
        "form.service_name":     appt.service_name   || "",
        "form.store":            appt.store          || "",
        "form.related_application_id": String(appt.related_application_id || ""),
      };
      // 同步 storeIndex
      const sIdx = stores.indexOf(appt.store || "");
      if (sIdx >= 0) patch.storeIndex = sIdx;
      // 同步 petGenderIndex
      const gIdx = petGenders.findIndex(g => g.value === appt.pet_gender);
      if (gIdx >= 0) patch.petGenderIndex = gIdx;
      // 同步 categoryIndex（category 和 service 锁定，只影响显示）
      const cIdx = categories.findIndex(c => c.value === appt.category);
      if (cIdx >= 0) {
        patch.categoryIndex = cIdx;
        const cat = categories[cIdx];
        patch.selectedCategoryMeta = cat;
        const svcs = Array.isArray(cat.services) ? cat.services : [];
        patch.serviceOptions = svcs;
        const svcIdx = svcs.findIndex(s => s.name === appt.service_name);
        patch.serviceIndex = svcIdx >= 0 ? svcIdx : 0;
        if (svcIdx >= 0) patch.selectedServiceMeta = svcs[svcIdx];
      }
      // 手机号需用户重新输入（脱敏），提示用户
      patch["form.phone"] = "";
      Object.assign(patch, this._tnrHourPatch(appt.store || "", true, appt.appointment_time || ""));
      const lockedCard = clinicStores.cardFor(appt.store || "");
      if (lockedCard) {
        patch.tnrStoreCard = lockedCard;
        patch.tnrStoreKicker = "预约门店";
        patch.tnrStoreMissing = false;
        patch.storeOverrideAck = "";
      }
      this.setData(patch);
      wx.showToast({ title: "预约信息已加载", icon: "none", duration: 1500 });
    } catch (e) {
      wx.showModal({
        title: "加载预约信息失败",
        content: (e && (e.detail || e.message)) || "请返回重试",
        showCancel: false
      });
    }
  },

  _applyPrefill(categories, stores, petGenders) {
    const p = this._prefill;
    if (!p) return;
    const patch = {};
    if (p.category) {
      const catIdx = categories.findIndex((c) => c.value === p.category);
      if (catIdx >= 0) {
        const cat  = categories[catIdx];
        const svcs = Array.isArray(cat.services) ? cat.services : [];
        const firstSvc = svcs[0] || { name: "", duration_minutes: 30 };
        const slots = Array.isArray(cat.time_slots) ? cat.time_slots : [];
        const isBeauty = cat.value === "beauty";
        Object.assign(patch, {
          categoryIndex: catIdx,
          serviceIndex: 0,
          serviceOptions: svcs,
          selectedCategoryMeta: cat,
          selectedServiceMeta: firstSvc,
          timeSlots: slots,
          isBeauty,
          beautySizeOptions: isBeauty ? this._beautySizeFor(firstSvc.name) : [],
          "form.category":         cat.value,
          "form.service_name":     firstSvc.name || "",
          "form.duration_minutes": firstSvc.duration_minutes || 30,
          "form.appointment_time": slots[0] || this.data.form.appointment_time
        });
        if (isBeauty && !p.store) {
          const gangIdx = stores.findIndex(s => s.indexOf("横岗") >= 0);
          if (gangIdx >= 0) {
            patch.storeIndex = gangIdx;
            patch["form.store"] = stores[gangIdx];
          }
        }
      }
    }
    if (p.store) {
      const stIdx = stores.indexOf(p.store);
      if (stIdx >= 0) { patch.storeIndex = stIdx; patch["form.store"] = p.store; }
    }
    if (p.customer_name) patch["form.customer_name"] = p.customer_name;
    if (p.phone)         patch["form.phone"]         = p.phone;
    if (p.pet_name)      patch["form.pet_name"]      = p.pet_name;
    if (p.pet_gender) {
      const gIdx = petGenders.findIndex((g) => g.value === p.pet_gender);
      if (gIdx >= 0) { patch.petGenderIndex = gIdx; patch["form.pet_gender"] = p.pet_gender; }
    }
    if (p.related_application_id) patch["form.related_application_id"] = p.related_application_id;
    const nextStore = patch["form.store"] || this.data.form.store;
    if (nextStore) {
      Object.assign(
        patch,
        this._tnrHourPatch(nextStore, false, patch["form.appointment_time"] || this.data.form.appointment_time)
      );
    }
    if (Object.keys(patch).length) this.setData(patch);
    this._prefill = null;
  },

  onCategoryChange(e) {
    const idx = Number(e.detail.value || 0);
    const category     = this.data.categories[idx] || { value: "", services: [], time_slots: [] };
    const serviceOptions = Array.isArray(category.services) ? category.services : [];
    const firstService  = serviceOptions[0] || { name: "", duration_minutes: 30 };
    const timeSlots     = Array.isArray(category.time_slots) ? category.time_slots : [];
    const timeRange     = category.time_range || {};
    const nextTime = timeSlots[0] || timeRange.start || firstService.default_time || this.data.form.appointment_time || "10:00";
    const wasBeauty = this.data.isBeauty;
    const isBeauty = category.value === "beauty";
    const stores = this.data.stores;
    // 美容只能横岗店
    let storeIndex = this.data.storeIndex;
    let storeVal   = this.data.form.store;
    if (isBeauty) {
      const gangIdx = stores.findIndex(s => s.indexOf("横岗") >= 0);
      if (gangIdx >= 0) { storeIndex = gangIdx; storeVal = stores[gangIdx]; }
    } else if (wasBeauty) {
      storeIndex = -1;
      storeVal = "";
    }
    const patch = {
      categoryIndex: idx,
      serviceIndex: 0,
      serviceOptions,
      selectedCategoryMeta: category,
      selectedServiceMeta: firstService,
      timeSlots,
      timeRangeStart: timeRange.start || "",
      timeRangeEnd:   timeRange.end   || "",
      isBeauty,
      storeIndex,
      beautySizeOptions: isBeauty ? this._beautySizeFor(firstService.name) : [],
      beautySizeIndex: 0,
      beautyCoatIndex: 0,
      beautyAddonOptions: BEAUTY_ADDON_OPTIONS.map(n => ({ name: n, checked: false })),
      "form.category":         category.value || "",
      "form.service_name":     firstService.name || "",
      "form.duration_minutes": firstService.duration_minutes || 30,
      "form.appointment_time": nextTime,
      "form.store":            storeVal,
      "form.related_application_id": (() => {
        if (!category.supports_related_application) return "";
        if (category.value === "tnr" && this._approvedApps && this._approvedApps.length > 0) {
          return String(this._approvedApps[0].id);
        }
        return this.data.form.related_application_id;
      })(),
      tnrAppIndex: 0,
      "form.pet_size":    isBeauty ? (this._beautySizeFor(firstService.name)[0] || "") : "",
      "form.coat_length": isBeauty ? (BEAUTY_COAT_OPTIONS[0] || "") : "",
      "form.addon_services": ""
    };
    if (category.value === "tnr") {
      Object.assign(patch, this._bindTnrApplicationStore(stores, patch["form.related_application_id"], ""));
    }
    this.setData(patch);
    if (isBeauty) this.scheduleBeautySlots();
  },

  onTnrAppChange(e) {
    const idx = Number(e.detail.value || 0);
    const app = (this._approvedApps || [])[idx];
    const patch = this._bindTnrApplicationStore(this.data.stores, app ? app.id : "", "");
    patch.tnrAppIndex = idx;
    this.setData(patch);
  },

  _bindTnrApplicationStore(stores, preferredAppId, queryStore) {
    const apps = this._approvedApps || [];
    let app = null;
    if (preferredAppId) {
      app = apps.find((item) => String(item.id) === String(preferredAppId)) || null;
    }
    if (!app && apps.length) app = apps[0];
    const appStore = app ? (app.clinic_store || "") : "";
    const appCard = clinicStores.cardFor(appStore);
    let storeValue = appCard ? appCard.value : "";
    if (!appCard && queryStore) {
      const fallback = clinicStores.cardFor(queryStore);
      if (fallback) storeValue = fallback.value;
    }
    const list = stores || [];
    const canonical = clinicStores.canonicalStore(storeValue);
    const idx = list.findIndex((item) => clinicStores.canonicalStore(item) === canonical);
    const appIndex = app ? apps.findIndex((item) => String(item.id) === String(app.id)) : 0;
    return Object.assign({
      tnrAppIndex: appIndex >= 0 ? appIndex : 0,
      "form.related_application_id": app ? String(app.id) : "",
      storeIndex: idx,
      "form.store": storeValue,
    }, this._tnrStoreFields(storeValue, appStore, ""), this._tnrHourPatch(storeValue, false));
  },

  _tnrStoreFields(storeValue, appStore, ack) {
    const card = clinicStores.cardFor(storeValue);
    const appCard = clinicStores.cardFor(appStore);
    const overridden = !!(ack && card && appCard && card.value !== appCard.value);
    let kicker = "请选择门店";
    if (overridden) kicker = "您已确认更换门店";
    else if (appCard) kicker = "申请时登记的门店";
    else if (card) kicker = "请确认门店";
    return {
      tnrStoreCard: card,
      tnrAppStore: appCard ? appCard.value : "",
      tnrStoreMissing: !appCard && !card,
      tnrStoreKicker: kicker,
      storeOverrideAck: overridden ? clinicStores.OVERRIDE_ACK : "",
    };
  },

  _setTnrStore(storeValue, ack) {
    const card = clinicStores.cardFor(storeValue);
    const value = card ? card.value : "";
    const list = this.data.stores || [];
    const idx = list.findIndex((item) => clinicStores.canonicalStore(item) === clinicStores.canonicalStore(value));
    this.setData(Object.assign({
      storeIndex: idx,
      "form.store": value,
    }, this._tnrStoreFields(value, this.data.tnrAppStore, ack), this._tnrHourPatch(value, false)));
  },

  onPickTnrStore(e) {
    if (this.data.editMode) return;
    const value = (e.currentTarget.dataset && e.currentTarget.dataset.value) || "";
    this._setTnrStore(value, "");
  },

  onRequestStoreChange() {
    if (this.data.editMode) return;
    const appStore = this.data.tnrAppStore;
    if (this.data.storeOverrideAck && appStore) {
      const back = clinicStores.cardFor(appStore);
      wx.showModal({
        title: "改回申请门店",
        content: [back ? back.title : "", back ? back.address : "", "手术和复查都在这家店。"].filter(Boolean).join("\n"),
        confirmText: "确认改回",
        cancelText: "返回修改",
        success: (res) => {
          if (!res.confirm || !back) return;
          this._setTnrStore(back.value, "");
        }
      });
      return;
    }
    const other = clinicStores.otherCard(this.data.form.store);
    if (!other) return;
    wx.showModal({
      title: "更换门店",
      content: other.title + "\n" + other.address + "\n手术和复查都在这家店。",
      confirmText: "确认更换",
      cancelText: "返回修改",
      success: (res) => {
        if (!res.confirm) return;
        this._setTnrStore(other.value, clinicStores.OVERRIDE_ACK);
      }
    });
  },

  onServiceChange(e) {
    const idx = Number(e.detail.value || 0);
    const row = this.data.serviceOptions[idx] || { name: "", duration_minutes: 30 };
    const patch = {
      serviceIndex: idx,
      selectedServiceMeta: row,
      "form.service_name":     row.name || "",
      "form.duration_minutes": row.duration_minutes || 30
    };
    if (this.data.isBeauty) {
      const newSizeOpts = this._beautySizeFor(row.name);
      patch.beautySizeOptions       = newSizeOpts;
      patch.beautySizeIndex         = 0;
      patch["form.pet_size"]        = newSizeOpts[0] || "";
      // 毛发长度保持当前选中值（或重置为默认第一项）
      if (!this.data.form.coat_length) {
        patch["form.coat_length"] = BEAUTY_COAT_OPTIONS[0] || "";
        patch.beautyCoatIndex     = 0;
      }
    }
    // 门诊：时长由科目决定（疫苗/驱虫=30，其余=60）
    if (this.data.form.category === "outpatient") {
      const isVaccine = row.name && (row.name.indexOf("疫苗") >= 0 || row.name.indexOf("驱虫") >= 0);
      patch["form.duration_minutes"] = isVaccine ? 30 : 60;
    }
    this.setData(patch);
    if (this.data.isBeauty) this.scheduleBeautySlots();
  },

  _storeLabel(store) {
    const text = store || "";
    if (text.indexOf("东环") >= 0) return "东环店";
    if (text.indexOf("横岗") >= 0) return "横岗店";
    return text || "该门店";
  },

  _tnrFloor(store) {
    const hours = this._tnrHours || {};
    const by = hours.by_store || {};
    const win = by[store] || null;
    const start = win && win.start ? win.start : "";
    const base = hours.default_start || "";
    if (start && base && start > base) return { start: start, end: win.end || "" };
    return null;
  },

  _tnrHourPatch(store, keepTime, timeValue) {
    const floor = this._tnrFloor(store);
    const current = timeValue != null
      ? timeValue
      : ((this.data.form && this.data.form.appointment_time) || "");
    if (!floor) {
      return { timeRangeStart: "", timeRangeEnd: "", tnrHourHint: "" };
    }
    let start = floor.start;
    if (keepTime && current && current < floor.start) start = current;
    const patch = {
      timeRangeStart: start,
      timeRangeEnd: floor.end || "",
      tnrHourHint: this._storeLabel(store) + " TNR 手术从 " + floor.start + " 开始，更早的时段不可预约。",
    };
    if (current && current < floor.start && !keepTime) {
      patch["form.appointment_time"] = floor.start;
    }
    return patch;
  },

  onStoreChange(e) {
    const idx = Number(e.detail.value || 0);
    const store = this.data.stores[idx] || "";
    this.setData(Object.assign(
      { storeIndex: idx, "form.store": store },
      this._tnrHourPatch(store, false)
    ));
  },

  onPetGenderChange(e) {
    const idx = Number(e.detail.value || 0);
    const row = this.data.petGenders[idx] || { value: "unknown" };
    this.setData({ petGenderIndex: idx, "form.pet_gender": row.value || "unknown" });
  },

  onDateChange(e) {
    this.setData({ "form.appointment_date": e.detail.value || "" });
    if (this.data.isBeauty) this.scheduleBeautySlots();
  },
  onTimeChange(e)    { this.setData({ "form.appointment_time": e.detail.value || "" }); },
  onQuickTimeTap(e)  { const t = e.currentTarget.dataset.time || ""; if (t) this.setData({ "form.appointment_time": t }); },
  onInput(e)         { const k = e.currentTarget.dataset.k; this.setData({ [`form.${k}`]: e.detail.value || "" }); },

  // 代预约
  onProxyRelationChange(e) {
    const idx = Number(e.detail.value || 0);
    const rel = this.data.proxyRelations[idx] || { value: '' };
    const isProxy = idx > 0;
    this.setData({
      proxyRelationIndex: idx,
      isProxy,
      'form.proxy_relation': rel.value || '',
      'form.is_proxy': isProxy,
      // 切回"本人"时清空代预约信息
      'form.proxy_name': isProxy ? this.data.form.proxy_name : '',
      'form.proxy_phone': isProxy ? this.data.form.proxy_phone : '',
      proxyConsent: isProxy ? this.data.proxyConsent : false,
    });
  },
  onProxyConsentChange(e) {
    this.setData({ proxyConsent: (e.detail.value || []).length > 0 });
  },

  // 美容：体型选择
  onBeautySizeChange(e) {
    const idx = Number(e.detail.value || 0);
    this.setData({
      beautySizeIndex: idx,
      "form.pet_size": this.data.beautySizeOptions[idx] || ""
    });
    this.scheduleBeautySlots();
  },

  // 美容：毛发长度
  onBeautyCoatChange(e) {
    const idx = Number(e.detail.value || 0);
    this.setData({
      beautyCoatIndex: idx,
      "form.coat_length": BEAUTY_COAT_OPTIONS[idx] || ""
    });
    this.scheduleBeautySlots();
  },

  // 美容：附加服务 checkbox toggle
  onAddonTap(e) {
    const idx = Number(e.currentTarget.dataset.idx);
    const list = this.data.beautyAddonOptions.map((item, i) =>
      i === idx ? { ...item, checked: !item.checked } : item
    );
    this.setData({ beautyAddonOptions: list });
    if (this.data.isBeauty) this.scheduleBeautySlots();
  },

  preventArrivalScroll() {},

  onArrivalNoticeConfirm() {
    if (this._noticeClosing) return;
    this._noticeClosing = true;
    const next = this._afterArrivalNotice;
    this._afterArrivalNotice = null;
    this._arrivalLocked = false;
    this.setData({ arrivalNoticeVisible: false, submitting: false });
    if (typeof next === "function") next();
  },

  _continueAfterTnrReminder(toastTitle, next) {
    if ((this.data.form && this.data.form.category) !== "tnr") {
      wx.showToast({ title: toastTitle, icon: "success" });
      next();
      return;
    }
    this._arrivalLocked = true;
    this._noticeClosing = false;
    this._afterArrivalNotice = next;
    try { wx.hideKeyboard(); } catch (err) {}
    this.setData({ arrivalNoticeVisible: true, submitting: false });
  },

  async onSubmit() {
    if (this._bookingInFlight || this._arrivalLocked || this.data.arrivalNoticeVisible) return;
    this._bookingInFlight = true;
    this.setData({ submitting: true });
    let waitingConfirm = false;
    try {
      if (!this.data.editMode && (!this.data.canBookTnr || this.data.form.category !== "tnr" || !this.data.form.related_application_id)) {
        wx.showModal({
          title: "暂不能预约",
          content: "请先提交TNR申请并等待医院审核通过，再从申请进度页进入预约。",
          showCancel: false
        });
        this.setData({ submitting: false });
        return;
      }
      if (!String(this.data.form.store || "").trim()) {
        wx.showModal({
          title: "请选择预约门店",
          content: "请先选择本次预约的门店后再提交。",
          showCancel: false
        });
        this.setData({ submitting: false });
        return;
      }
      // TNR 门店配额 & 爽约封禁前置校验（仅新建模式）
      if (!this.data.editMode && this.data.form.category === "tnr") {
        const storeStatus = this._tnrStoreStatus || {};
        // 爽约封禁
        if (storeStatus.is_banned) {
          wx.showModal({
            title: "账户受限",
            content: `您本月 TNR 爽约次数已达上限，账户已被限制至 ${storeStatus.ban_until || "解封日"} 前无法预约 TNR。如有疑问请联系门店。`,
            showCancel: false
          });
          this.setData({ submitting: false });
          return;
        }
        // 门店配额检查
        const storeList = Array.isArray(storeStatus.stores) ? storeStatus.stores : [];
        const targetStore = this.data.form.store;
        const storeInfo = storeList.find(s => s.store === targetStore);
        if (storeInfo && !storeInfo.is_open) {
          const reason = !storeInfo.accepting
            ? "该门店 TNR 预约暂停接受，请联系门店咨询。"
            : `该门店本月 TNR 预约已达上限（${storeInfo.monthly_count}/${storeInfo.monthly_quota}），如有疑问请联系门店。`;
          wx.showModal({ title: "暂无法预约", content: reason, showCancel: false });
          this.setData({ submitting: false });
          return;
        }
      }
      // 代预约校验
      if (this.data.isProxy) {
        if (!this.data.form.proxy_name.trim()) {
          wx.showModal({ title: '请填写代预约人姓名', showCancel: false });
          this.setData({ submitting: false });
          return;
        }
        if (!this.data.proxyConsent) {
          wx.showModal({ title: '请勾选授权声明', content: '代预约需确认已获得就诊人本人授权。', showCancel: false });
          this.setData({ submitting: false });
          return;
        }
      }
      if (!this.data.editMode && this.data.form.category === "tnr" && !this._bookingStoreConfirmed) {
        const card = clinicStores.cardFor(this.data.form.store);
        const lines = [
          card ? card.title : this.data.form.store,
          card ? card.address : "",
          "手术和复查都在这家店。",
        ];
        if (this.data.storeOverrideAck) lines.push("您已确认更换门店。");
        wx.showModal({
          title: "请确认门店",
          content: lines.filter(Boolean).join("\n"),
          confirmText: "确认提交",
          cancelText: "返回修改",
          success: (modal) => {
            this._bookingInFlight = false;
            this.setData({ submitting: false });
            if (!modal.confirm) return;
            this._bookingStoreConfirmed = true;
            this.onSubmit();
          },
          fail: () => {
            this._bookingInFlight = false;
            this.setData({ submitting: false });
          }
        });
        waitingConfirm = true;
        return;
      }
      this._bookingStoreConfirmed = false;
      // 同步拉起授权，必须发生在后面的 await 之前，否则微信认为不是用户点击。
      const tmplIds = subscribe.cachedIds("appointment");
      const subPromise = tmplIds.length ? subscribe.requestSubscribe(tmplIds) : Promise.resolve({});
      const openid = await this.ensureOpenid();
      const loginCode = await wxLoginCode();
      const payload = Object.assign({}, this.data.form, { code: loginCode });
      // 若用户在 banner 里选了已有宠物 chip → 带 pet_id 给后端绑定到 Pet 档案
      if (this.data.selectedPetId) {
        payload.pet_id = this.data.selectedPetId;
      }
      // 缓存手机号供下次配额检查使用
      if (payload.phone && /^1\d{10}$/.test((payload.phone || "").trim())) {
        try { wx.setStorageSync("USER_PHONE", payload.phone.trim()); } catch(e2) {}
      }
      let subResult = {};
      try { subResult = await subPromise; } catch (subErr) { subResult = {}; }
      await subscribe.report(
        openid,
        this.data.editMode ? "appointment_update" : "appointment_submit",
        subResult
      );
      if (!subscribe.acceptedAny(subResult)) {
        this.setData({ notifyPrompt: true });
      }

      if (this.data.editMode && this._editId) {
        // ── 修改模式：只更新允许的字段 ──
        if (!payload.phone || !/^1\d{10}$/.test(payload.phone.trim())) {
          wx.showModal({ title: "请填写正确的11位手机号", showCancel: false });
          this.setData({ submitting: false });
          return;
        }
        await postJson(`/api/wechat/appointments/${this._editId}/update`, {
          code: loginCode,
          store:            payload.store,
          appointment_date: payload.appointment_date,
          appointment_time: payload.appointment_time,
          customer_name:    payload.customer_name,
          phone:            payload.phone.trim(),
          pet_name:         payload.pet_name,
          pet_gender:       payload.pet_gender,
          notes:            payload.notes,
        });
        this._continueAfterTnrReminder("修改成功", () => {
          wx.navigateBack();
        });
      } else {
        // ── 新建模式 ──
        // 美容：附加字段
        if (this.data.isBeauty) {
          const checked = this.data.beautyAddonOptions.filter(a => a.checked).map(a => a.name);
          payload.addon_services = checked.join(",");
          payload.pet_size    = this.data.form.pet_size;
          payload.coat_length = this.data.form.coat_length;
        }
        if (this.data.form.category === "tnr" && this.data.storeOverrideAck) {
          payload.store_override_ack = this.data.storeOverrideAck;
        }
        const res = await postJson("/api/appointments/create", payload);
        this._continueAfterTnrReminder("预约已提交", () => {
          if (res && res.appointment && res.appointment.id) {
            wx.navigateTo({ url: `/pages/appointment/list?highlight=${res.appointment.id}` });
          } else {
            wx.navigateTo({ url: "/pages/appointment/list" });
          }
        });
      }
    } catch (e) {
      wx.showModal({
        title: "提交预约失败",
        content: (e && (e.detail || e.message || e.errMsg)) || "请稍后重试。",
        showCancel: false
      });
    } finally {
      if (waitingConfirm) return;
      this._bookingInFlight = false;
      if (!this._arrivalLocked) this.setData({ submitting: false });
    }
  }
});
