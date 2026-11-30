const { staffGet } = require("../../../utils/api");

Page({
  data: { loading: true, refreshing: false, error: "", profile: {}, dateLabel: "", stats: {}, next: null, canAgent: false },
  onShow() { this.loadData(); },
  async loadData() {
    let token = "";
    try { token = wx.getStorageSync("STAFF_TOKEN") || ""; } catch (e) {}
    if (!token) { wx.redirectTo({ url: "/pages/staff/login/login" }); return; }
    this.setData({ loading: true, error: "" });
    try {
      const result = await staffGet("/api/staff-miniapp/dashboard");
      const parts = (result.date || "").split("-");
      const profile = result.profile || {};
      this.setData({
        profile, stats: result.stats || {},
        next: result.next_appointment || null,
        canAgent: profile.role === "superadmin" || profile.mobile_role === "doctor",
        dateLabel: parts.length === 3 ? parts[1] + " / " + parts[2] : result.date || ""
      });
      wx.setStorageSync("STAFF_PROFILE", result.profile || {});
    } catch (e) {
      if (e && e.statusCode === 401) { wx.redirectTo({ url: "/pages/staff/login/login" }); return; }
      this.setData({ error: (e && (e.detail || e.errMsg)) || "工作台加载失败" });
    } finally { this.setData({ loading: false, refreshing: false }); wx.stopPullDownRefresh(); }
  },
  onRefresh() { this.setData({ refreshing: true }); this.loadData(); },
  goTnr() { wx.navigateTo({ url: "/pages/staff/tnr/tnr" }); },
  goMaterials() { wx.navigateTo({ url: "/pages/staff/materials/materials" }); },
  goAnesthesia() { wx.navigateTo({ url: "/pages/staff/anesthesia/anesthesia" }); },
  goInpatientMeds() { wx.navigateTo({ url: "/pages/staff/inpatient-meds/inpatient-meds" }); },
  goFollowups() { wx.navigateTo({ url: "/pages/staff/follow-ups/follow-ups" }); },
  goAgent() { wx.navigateTo({ url: "/pages/staff/agent/agent" }); },
  goToday() {},
  goCalendar() { wx.redirectTo({ url: "/pages/staff/calendar/calendar" }); },
  goCustomers() { wx.redirectTo({ url: "/pages/staff/customers/customers" }); },
  goMe() { wx.redirectTo({ url: "/pages/staff/me/me" }); }
});
