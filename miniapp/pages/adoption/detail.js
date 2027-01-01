const { getJson } = require("../../utils/api");
const app = getApp();

const PHONE_MOBILE = "17820633031";
const PHONE_LANDLINE = "075528704890";

Page({
  onShareAppMessage() {
    const p = this.data.pet;
    if (p && p.id) {
      const tag = p.breed ? `（${p.breed}）` : "";
      return {
        title: `【${p.name || "待领养"}】${tag}等你来接回家 · 大风动物医院`,
        path: `/pages/adoption/detail?id=${p.id}`,
        imageUrl: p.has_image1 ? `${this.data.apiBase}/api/adoption/${p.id}/image/1` : "",
      };
    }
    return { title: "这些猫狗在等你回家 · 大风动物医院", path: "/pages/adoption/list" };
  },
  onShareTimeline() {
    const p = this.data.pet;
    if (p && p.id) {
      const tag = p.breed ? `（${p.breed}）` : "";
      return {
        title: `【${p.name || "待领养"}】${tag}等你来接回家 · 大风动物医院`,
        query: `id=${p.id}`,
        imageUrl: p.has_image1 ? `${this.data.apiBase}/api/adoption/${p.id}/image/1` : "",
      };
    }
    return { title: "这些猫狗在等你回家 · 大风动物医院", query: "" };
  },
  data: { pet: null, images: [], apiBase: "", loadError: "", shareHint: false },

  onLoad(options) {
    const id = parseInt((options && (options.id || options.pet_id)) || "0", 10);
    const base = app.globalData.apiBase;
    this.setData({ apiBase: base });
    if (wx.showShareMenu) {
      wx.showShareMenu({
        withShareTicket: true,
        menus: ["shareAppMessage", "shareTimeline"],
      });
    }
    if (!id) {
      this.setData({ loadError: "未找到这只动物" });
      return;
    }
    this._load(id);
  },

  _load(id) {
    getJson("/api/adoption/" + id).then(pet => {
      if (!pet || !pet.id) {
        this.setData({ loadError: "未找到这只动物", pet: null });
        return;
      }
      wx.setNavigationBarTitle({ title: pet.name || "待领养动物" });
      const images = (pet.image_indexes || []).map(n => `${this.data.apiBase}/api/adoption/${id}/image/${n}`);
      this.setData({ pet, images, loadError: "" });
    }).catch(() => {
      this.setData({ loadError: "该动物暂不公开或不存在", pet: null });
    });
  },

  onShowShareHint() {
    this.setData({ shareHint: true });
    wx.showModal({
      title: "转发这只动物",
      content: "请点右上角「···」，选择转发给好友或分享到朋友圈。小程序不能代您自动发朋友圈。好友打开后会进入这只动物的详情。",
      showCancel: false,
    });
  },

  onApplyAdopt() {
    const pet = this.data.pet;
    if (!pet || !pet.id) return;
    if (pet.status === "adopted") {
      wx.showToast({ title: "该动物已领养", icon: "none" });
      return;
    }
    if (pet.status !== "available") {
      wx.showToast({ title: "当前不可申请领养", icon: "none" });
      return;
    }
    wx.navigateTo({ url: `/pages/adoption/sign?id=${pet.id}` });
  },

  onCallPhone() {
    wx.showActionSheet({
      itemList: ["手机：" + PHONE_MOBILE, "座机：0755-28704890"],
      success: (res) => {
        wx.makePhoneCall({
          phoneNumber: res.tapIndex === 0 ? PHONE_MOBILE : PHONE_LANDLINE,
        });
      }
    });
  },
});
