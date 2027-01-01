Page({
  data: {
    error: "线上签署已关闭。请到院签署纸质领养协议，由医院上传后完成建档。",
  },

  onLoad() {
    wx.setNavigationBarTitle({ title: "领养说明" });
  },

  onBack() {
    const pages = getCurrentPages();
    if (pages.length > 1) {
      wx.navigateBack();
      return;
    }
    wx.redirectTo({ url: "/pages/adoption/list" });
  },
});
