const { getJson, postJson } = require("../../utils/api");

Page({
  data: {
    pet: null,
    agreement: null,
    name: "",
    phone: "",
    smsCode: "",
    address: "",
    idNumber: "",
    error: "",
    submitting: false,
    sending: false,
    cooldown: 0,
    signed: false,
    done: false,
  },

  _timer: null,

  onLoad(options) {
    const id = parseInt((options && options.id) || "0", 10);
    this.petId = id;
    this.drawing = false;
    this.hasStroke = false;
    if (!id) {
      this.setData({ error: "未找到这只动物" });
      return;
    }
    Promise.all([
      getJson("/api/adoption/" + id),
      getJson("/api/adoption/agreement"),
    ]).then(([pet, agreement]) => {
      this.setData({ pet, agreement, error: "" });
      if (pet.status === "adopted") {
        this.setData({ error: "该动物已被领养" });
      } else if (pet.status !== "available") {
        this.setData({ error: "该动物暂不可签署领养" });
      } else if (!agreement.ready) {
        this.setData({ error: agreement.message || "领养协议尚未确认，暂不能正式签署" });
      }
    }).catch(() => {
      this.setData({ error: "该动物暂不公开或不存在" });
    });
  },

  onReady() {
    this.ctx = wx.createCanvasContext("signCanvas", this);
    this.ctx.setStrokeStyle("#171717");
    this.ctx.setLineWidth(3);
    this.ctx.setLineCap("round");
    this.ctx.setLineJoin("round");
  },

  onName(e) { this.setData({ name: e.detail.value }); },
  onPhone(e) { this.setData({ phone: (e.detail.value || "").trim() }); },
  onSmsCode(e) { this.setData({ smsCode: (e.detail.value || "").trim() }); },
  onAddress(e) { this.setData({ address: e.detail.value }); },
  onIdNumber(e) { this.setData({ idNumber: e.detail.value }); },

  startCooldown() {
    this.setData({ cooldown: 60 });
    this._timer = setInterval(() => {
      const next = this.data.cooldown - 1;
      if (next <= 0) {
        clearInterval(this._timer);
        this._timer = null;
        this.setData({ cooldown: 0 });
      } else {
        this.setData({ cooldown: next });
      }
    }, 1000);
  },
  onUnload() {
    if (this._timer) clearInterval(this._timer);
  },

  onSendCode() {
    const phone = (this.data.phone || "").trim();
    if (!/^1\d{10}$/.test(phone)) {
      this.setData({ error: "请填写 11 位中国大陆手机号" });
      return;
    }
    this.setData({ sending: true, error: "" });
    postJson("/api/adoption/" + this.petId + "/sign/send-code", { phone }).then((res) => {
      this.setData({ sending: false });
      if (!res || res.ok === false) {
        this.setData({ error: (res && res.error) || "验证码发送失败" });
        return;
      }
      wx.showToast({ title: "请查收短信", icon: "success" });
      this.startCooldown();
    }).catch((err) => {
      const detail = (err && (err.detail || err.message)) || "验证码发送失败";
      this.setData({ sending: false, error: typeof detail === "string" ? detail : "验证码发送失败" });
    });
  },

  onTouchStart(e) {
    if (!this.ctx) return;
    const t = e.touches[0];
    this.drawing = true;
    this.ctx.moveTo(t.x, t.y);
  },
  onTouchMove(e) {
    if (!this.drawing || !this.ctx) return;
    const t = e.touches[0];
    this.ctx.lineTo(t.x, t.y);
    this.ctx.stroke();
    this.ctx.draw(true);
    this.ctx.moveTo(t.x, t.y);
    this.hasStroke = true;
    if (!this.data.signed) this.setData({ signed: true });
  },
  onTouchEnd() {
    this.drawing = false;
  },

  onClearSign() {
    if (!this.ctx) return;
    this.ctx.clearRect(0, 0, 600, 240);
    this.ctx.draw();
    this.hasStroke = false;
    this.setData({ signed: false });
  },

  onSubmit() {
    if (this.data.submitting || this.data.done) return;
    const pet = this.data.pet;
    const agreement = this.data.agreement;
    if (!pet || pet.status !== "available") {
      this.setData({ error: pet && pet.status === "adopted" ? "该动物已被领养" : "该动物暂不可签署领养" });
      return;
    }
    if (!agreement || !agreement.ready) {
      this.setData({ error: "领养协议尚未确认，暂不能正式签署" });
      return;
    }
    const name = (this.data.name || "").trim();
    const phone = (this.data.phone || "").trim();
    const smsCode = (this.data.smsCode || "").trim();
    if (!name) {
      this.setData({ error: "请填写领养人姓名" });
      return;
    }
    if (!/^1\d{10}$/.test(phone)) {
      this.setData({ error: "请填写 11 位中国大陆手机号" });
      return;
    }
    if (!/^\d{6}$/.test(smsCode)) {
      this.setData({ error: "请填写短信验证码" });
      return;
    }
    if (!this.hasStroke) {
      this.setData({ error: "请手写签名" });
      return;
    }
    this.setData({ submitting: true, error: "" });
    wx.canvasToTempFilePath({
      canvasId: "signCanvas",
      success: (res) => {
        wx.getFileSystemManager().readFile({
          filePath: res.tempFilePath,
          encoding: "base64",
          success: (fileRes) => {
            postJson("/api/adoption/" + this.petId + "/sign", {
              name,
              phone,
              sms_code: smsCode,
              address: (this.data.address || "").trim(),
              id_number: (this.data.idNumber || "").trim(),
              signature: fileRes.data,
            }).then(() => {
              this.setData({ submitting: false, done: true });
              wx.showModal({
                title: "签署成功",
                content: "领养协议已签署，医院将为您建立档案。这只动物已标记为已领养。",
                showCancel: false,
                success: () => {
                  wx.redirectTo({ url: "/pages/adoption/detail?id=" + this.petId });
                },
              });
            }).catch((err) => {
              const detail = (err && (err.detail || err.message)) || "签署失败";
              this.setData({ submitting: false, error: typeof detail === "string" ? detail : "签署失败" });
              if (String(detail).indexOf("已被领养") >= 0) {
                this.setData({ pet: Object.assign({}, pet, { status: "adopted", status_zh: "已领养" }) });
              }
            });
          },
          fail: () => this.setData({ submitting: false, error: "读取签名失败" }),
        });
      },
      fail: () => this.setData({ submitting: false, error: "生成签名失败" }),
    }, this);
  },
});
