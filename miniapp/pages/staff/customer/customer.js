const { staffGet, staffPost } = require("../../../utils/api");
const { preferLabel } = require("../../../utils/staff-text");

const depositLabels = { surgery: "手术押金", boarding: "寄养押金", beauty: "美容押金", other: "其他押金" };
const statusLabels = { active: "使用中", exhausted: "已用完", expired: "已过期", refunded: "已退款", held: "可用", applied: "已抵扣", partial_refund: "部分退款", issued: "可使用", used: "已使用", cancelled: "已取消" };
const txLabels = { recharge: "充值", consume: "消费", refund: "退款", adjust: "余额调整" };

Page({
  data: { id: 0, loading: true, error: "", activeTab: "pets", customer: {}, summary: {}, invoices: [], walletTransactions: [], packages: [], deposits: [], coupons: [] },
  onLoad(options) { this.setData({ id: Number(options.id || 0) }); this.load(); },
  async load() {
    if (!this.data.id) return;
    this.setData({ loading: true, error: "" });
    try {
      const result = await staffGet("/api/staff-miniapp/customers/" + this.data.id);
      const packages = (result.packages || []).map(x => Object.assign({}, x, { status_label: preferLabel(x.status_label, x.status, statusLabels, "未标明") }));
      const deposits = (result.deposits || []).map(x => Object.assign({}, x, {
        category_label: preferLabel(x.category_label, x.category, depositLabels, "押金"),
        status_label: preferLabel(x.status_label, x.status, statusLabels, "未标明")
      }));
      const coupons = (result.coupons || []).map(x => Object.assign({}, x, {
        status_label: preferLabel(x.status_label, x.status, statusLabels, "未标明"),
        value_label: x.kind === "discount" ? Math.round(x.discount_pct * 10) + "折" : "¥" + x.face_value.toFixed(2)
      }));
      const walletTransactions = (result.wallet_transactions || []).map(x => Object.assign({}, x, {
        type_label: preferLabel(x.type_label, x.type, txLabels, "未标明"),
        amount_label: (x.amount > 0 ? "+" : "") + x.amount.toFixed(2)
      }));
      const summary = Object.assign({}, result.summary || {});
      const spend = Number(summary.lifetime_spend || 0);
      summary.lifetime_spend_text = (Number.isFinite(spend) ? spend : 0).toFixed(2);
      summary.lifetime_spend_split_text = (summary.lifetime_spend_split || [])
        .map(row => row.store + " ¥" + Number(row.amount || 0).toFixed(2)).join(" · ");
      this.setData({ customer: result.customer || {}, summary, invoices: result.invoices || [], packages, deposits, coupons, walletTransactions });
      wx.setNavigationBarTitle({ title: (result.customer && result.customer.name) || "客户档案" });
    } catch (e) {
      if (e && e.statusCode === 401) { wx.redirectTo({ url: "/pages/staff/login/login" }); return; }
      this.setData({ error: (e && (e.detail || e.errMsg)) || "客户档案加载失败" });
    } finally { this.setData({ loading: false }); wx.stopPullDownRefresh(); }
  },
  setTab(e) { this.setData({ activeTab: e.currentTarget.dataset.tab }); },
  openBilling() { this.setData({ activeTab: "billing" }); },
  openPet(e) { const id = Number(e.currentTarget.dataset.id || 0); if (id) wx.navigateTo({ url: "/pages/staff/pet/pet?id=" + id }); },
  openAgent() { if (this.data.id) wx.navigateTo({ url: "/pages/staff/agent/agent?customer_id=" + this.data.id }); },
  callCustomer() { if (this.data.customer.phone) wx.makePhoneCall({ phoneNumber: this.data.customer.phone }); },
  unbindWechat() {
    wx.showModal({
      title: "解除微信绑定",
      content: "解除后，客户需要重新验证手机号才能再绑定微信。",
      success: (modal) => {
        if (!modal.confirm) return;
        staffPost("/api/staff-miniapp/customers/" + this.data.id + "/unbind-wechat", {}).then(() => {
          wx.showToast({ title: "已解除绑定", icon: "success" });
          this.load();
        }).catch((e) => {
          wx.showToast({ title: (e && e.detail) || "解除失败", icon: "none" });
        });
      }
    });
  },
  onPullDownRefresh() { this.load(); }
});
