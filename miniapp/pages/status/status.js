const subscribe = require("../../utils/subscribe");
const tnrStatus = require("../../utils/tnr_status");

const PAGE_SIZE = 20;
const SEARCH_DELAY = 320;

Page({
  onShareAppMessage() {
    return { title: "大风动物医院 · 流浪猫 TNR 申请", path: "/pages/index/index" };
  },
  onShareTimeline() {
    return { title: "大风动物医院 · 流浪猫 TNR 申请" };
  },
  data: {
    myOrders: [],
    monthGroups: [],
    myOrdersLoading: false,
    loadingMore: false,
    openid: "",
    bindLoading: false,
    bindStatusText: "",
    claimPhone: "",
    claimIdNumber: "",
    claimLoading: false,
    claimStatusText: "",
    notifyPrompt: false,
    notifyOpenSettings: false,
    keyword: "",
    statusGroup: "all",
    viewMode: "list",
    page: 1,
    hasMore: false,
    total: 0,
    counts: { all: 0, in_progress: 0, completed: 0 },
    emptyKind: "",
    loadedAll: false
  },

  _pendingDetailId: "",
  _searchTimer: null,
  _fetchSeq: 0,

  onLoad(q) {
    const urlId = (q && q.id) || "";
    const openid = wx.getStorageSync("WECHAT_OPENID") || "";
    this._pendingDetailId = String(urlId || "").trim().replace(/^#/, "");
    let viewMode = "list";
    try {
      const saved = wx.getStorageSync("STATUS_VIEW_MODE") || "";
      if (saved === "grid" || saved === "list") viewMode = saved;
    } catch (e) {}
    this.setData({ openid: String(openid || ""), viewMode });
    subscribe.prefetch("status");
    this.fetchMyOrders(true);
    this._refreshNotifyPrompt();
  },

  onShow() {
    if (this._pendingDetailId) {
      const id = this._pendingDetailId;
      this._pendingDetailId = "";
      wx.navigateTo({ url: `/pages/status/detail?id=${encodeURIComponent(id)}` });
    }
    if (this._needRefresh) {
      this._needRefresh = false;
      this.fetchMyOrders(true);
    }
  },

  onHide() {
    this._needRefresh = true;
  },

  onPullDownRefresh() {
    this.fetchMyOrders(true, () => wx.stopPullDownRefresh());
  },

  onReachBottom() {
    if (this.data.myOrdersLoading || this.data.loadingMore || !this.data.hasMore) return;
    this.fetchMyOrders(false);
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

  onKeywordInput(e) {
    const keyword = String((e && e.detail && e.detail.value) || "");
    this.setData({ keyword });
    if (this._searchTimer) clearTimeout(this._searchTimer);
    this._searchTimer = setTimeout(() => this.fetchMyOrders(true), SEARCH_DELAY);
  },

  clearKeyword() {
    if (this._searchTimer) clearTimeout(this._searchTimer);
    this.setData({ keyword: "" });
    this.fetchMyOrders(true);
  },

  onStatusGroupTap(e) {
    const group = String((e.currentTarget.dataset.group || "all"));
    if (group === this.data.statusGroup) return;
    this.setData({ statusGroup: group });
    this.fetchMyOrders(true);
  },

  toggleViewMode() {
    const viewMode = this.data.viewMode === "grid" ? "list" : "grid";
    this.setData({ viewMode });
    try { wx.setStorageSync("STATUS_VIEW_MODE", viewMode); } catch (e) {}
  },

  openDetail(e) {
    const id = String(e.currentTarget.dataset.id || "");
    if (!id) return;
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
    wx.navigateTo({ url: `/pages/status/detail?id=${encodeURIComponent(id)}` });
  },

  previewCover(e) {
    const url = String(e.currentTarget.dataset.url || "");
    if (!url) return;
    wx.previewImage({ current: url, urls: [url] });
  },

  fetchMyOrders(reset, done) {
    const nextPage = reset ? 1 : (this.data.page + 1);
    if (reset) this.setData({ myOrdersLoading: true, loadedAll: false });
    else this.setData({ loadingMore: true });
    const seq = ++this._fetchSeq;
    wx.login({
      fail: () => {
        if (seq !== this._fetchSeq) return;
        this.setData({ myOrdersLoading: false, loadingMore: false });
        if (typeof done === "function") done();
      },
      success: (loginRes) => {
        const code = (loginRes && loginRes.code) || "";
        if (!code) {
          if (seq !== this._fetchSeq) return;
          this.setData({ myOrdersLoading: false, loadingMore: false });
          if (typeof done === "function") done();
          return;
        }
        this._requestMyOrders(code, nextPage, reset, seq, done);
      }
    });
  },

  _requestMyOrders(code, page, reset, seq, done) {
    const app = getApp();
    wx.request({
      url: app.globalData.apiBase + "/api/wechat/my-apps",
      method: "POST",
      data: {
        code,
        page,
        page_size: PAGE_SIZE,
        q: String(this.data.keyword || "").trim(),
        status_group: this.data.statusGroup || "all"
      },
      header: { "content-type": "application/json" },
      success: (res) => {
        if (seq !== this._fetchSeq) return;
        const j = res.data || {};
        const items = Array.isArray(j.items) ? j.items.map(tnrStatus.decorateOrder) : [];
        const myOrders = reset ? items : (this.data.myOrders || []).concat(items);
        const keyword = String(this.data.keyword || "").trim();
        const counts = j.counts || { all: 0, in_progress: 0, completed: 0 };
        let emptyKind = "";
        if (!myOrders.length) {
          emptyKind = keyword ? "search" : "none";
        }
        this.setData({
          myOrders,
          monthGroups: tnrStatus.groupOrdersByMonth(myOrders),
          myOrdersLoading: false,
          loadingMore: false,
          page: Number(j.page || page) || page,
          hasMore: !!j.has_more,
          total: Number(j.total || myOrders.length) || 0,
          counts: {
            all: Number(counts.all || 0),
            in_progress: Number(counts.in_progress || 0),
            completed: Number(counts.completed || 0)
          },
          emptyKind,
          loadedAll: myOrders.length > 0 && !j.has_more
        });
      },
      fail: () => {
        if (seq !== this._fetchSeq) return;
        this.setData({ myOrdersLoading: false, loadingMore: false });
      },
      complete: () => {
        if (typeof done === "function") done();
      }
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
          this.fetchMyOrders(true);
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
      this.fetchMyOrders(true);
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
