const tnrStatus = require("../../utils/tnr_status");

Page({
  data: {
    loading: true,
    loadError: "",
    info: null,
    view: null,
    catTitle: "",
    genderZh: "",
    applicationImages: [],
    beforeImages: [],
    afterImages: [],
    hasAnyPhoto: false
  },

  onLoad(query) {
    this.appId = String((query && query.id) || "").replace(/^#/, "");
    this._openid = wx.getStorageSync("WECHAT_OPENID") || "";
    if (!this.appId) {
      this.setData({ loading: false, loadError: "缺少申请编号。" });
      return;
    }
    this.loadDetail();
  },

  onPullDownRefresh() {
    this.loadDetail(() => wx.stopPullDownRefresh());
  },

  loadDetail(done) {
    this.setData({ loading: true, loadError: "" });
    wx.login({
      fail: () => {
        this.setData({ loading: false, loadError: "请先完成微信登录" });
        if (typeof done === "function") done();
      },
      success: (loginRes) => {
        const code = (loginRes && loginRes.code) || "";
        if (!code) {
          this.setData({ loading: false, loadError: "请先完成微信登录" });
          if (typeof done === "function") done();
          return;
        }
        this._requestDetail(code, done);
      }
    });
  },

  _requestDetail(code, done) {
    const app = getApp();
    wx.request({
      url: app.globalData.apiBase + `/api/app/${encodeURIComponent(this.appId)}/status`,
      method: "GET",
      data: { code },
      success: (res) => {
        if (res.statusCode >= 200 && res.statusCode < 300) {
          const info = res.data || {};
          const detail = tnrStatus.buildOrderDetail(info);
          const applicationImages = Array.isArray(info.application_images) ? info.application_images : [];
          const beforeImages = Array.isArray(info.surgery_before_images) ? info.surgery_before_images : [];
          const afterImages = Array.isArray(info.surgery_after_images) ? info.surgery_after_images : [];
          this.setData({
            loading: false,
            info,
            view: detail.view,
            catTitle: tnrStatus.catTitle(info),
            genderZh: tnrStatus.genderZh(info.cat_gender),
            applicationImages,
            beforeImages,
            afterImages,
            hasAnyPhoto: !!(applicationImages.length || beforeImages.length || afterImages.length)
          });
        } else {
          const msg = (res.data && (res.data.detail || res.data.message)) || `加载失败（${res.statusCode}）`;
          this.setData({ loading: false, loadError: String(msg) });
        }
      },
      fail: (e) => {
        this.setData({ loading: false, loadError: (e && e.errMsg) || "网络错误" });
      },
      complete: () => {
        if (typeof done === "function") done();
      }
    });
  },

  previewPhoto(e) {
    const group = String(e.currentTarget.dataset.group || "");
    const index = Number(e.currentTarget.dataset.index || 0);
    const map = {
      application: this.data.applicationImages,
      before: this.data.beforeImages,
      after: this.data.afterImages
    };
    const urls = tnrStatus.photoUrls(map[group] || []);
    if (!urls.length) return;
    wx.previewImage({
      current: urls[index] || urls[0],
      urls
    });
  },

  goRestart() {
    if (!this.appId) return;
    wx.navigateTo({ url: `/pages/reapply/index?id=${this.appId}` });
  },

  goBookTNR() {
    const info = this.data.info || {};
    const store = encodeURIComponent(info.clinic_store || "");
    const name = encodeURIComponent(info.applicant_name || "");
    const phone = encodeURIComponent(info.phone || "");
    const cat = encodeURIComponent(info.cat_nickname || "");
    const gender = encodeURIComponent(info.cat_gender || "");
    wx.navigateTo({
      url: `/pages/appointment/index?from_app=${this.appId}&store=${store}&customer_name=${name}&phone=${phone}&pet_name=${cat}&pet_gender=${gender}&category=tnr`
    });
  }
});
