const { staffGet, staffPost, staffUpload } = require("../../../utils/api");
const { runWithPrivacyGuard } = require("../../../utils/privacy");

function pad2(value) { return String(value).padStart(2, "0"); }

function fieldObject(specs, fields) {
  const form = {};
  (specs || []).forEach((spec) => {
    const value = fields && fields[spec.key];
    form[spec.key] = value == null ? "" : String(value);
  });
  return form;
}

function decorate(messages) {
  return (messages || []).map((row) => {
    const item = Object.assign({}, row);
    const proposal = item.proposal || null;
    if (!proposal || proposal.kind === "lookup") return item;
    const fields = fieldObject(proposal.field_specs, proposal.fields);
    const items = (proposal.items || []).map((entry) => {
      const copy = {};
      (proposal.item_specs || []).forEach((spec) => {
        const value = entry[spec.key];
        copy[spec.key] = value == null ? "" : String(value);
      });
      return copy;
    });
    item.form = { fields, items, visit_id: proposal.visit_id || 0 };
    item.fieldRows = (proposal.field_specs || []).map((spec) => ({
      key: spec.key, label: spec.label, readonly: !!spec.readonly, value: fields[spec.key] || ""
    }));
    item.itemRows = items.map((entry) => ({
      cells: (proposal.item_specs || []).map((spec) => ({
        key: spec.key, label: spec.label, readonly: !!spec.readonly, value: entry[spec.key] || ""
      }))
    }));
    return item;
  });
}

Page({
  data: {
    loading: true, busy: false, error: "",
    identity: {}, focus: null, notice: "", messages: [],
    locked: false, canChart: false, llmConfigured: true, speechConfigured: false,
    draftText: "", recording: false, startingRecording: false, elapsedLabel: "00:00",
    customerId: 0, petId: 0, visitId: 0
  },

  onLoad(options) {
    this.setData({
      customerId: Number(options.customer_id || 0),
      petId: Number(options.pet_id || 0),
      visitId: Number(options.visit_id || options.id || 0)
    });
    this.setupRecorder();
    this.load();
  },

  onShow() {
    if (!this.data.loading && !this.data.busy && !this.data.recording) this.load(true);
  },

  onUnload() {
    this.clearTimers();
    if (this.data.recording && this.recorder) this.recorder.stop();
  },

  onPullDownRefresh() { this.load(); },

  setupRecorder() {
    this.recorder = wx.getRecorderManager();
    this.recorder.onStart(() => {
      if (this.recordStartTimer) clearTimeout(this.recordStartTimer);
      this.recordStartTimer = null;
      this.recordStartedAt = Date.now();
      this.setData({ recording: true, startingRecording: false, elapsedLabel: "00:00", error: "" });
      this.recordTimer = setInterval(() => {
        const seconds = Math.floor((Date.now() - this.recordStartedAt) / 1000);
        this.setData({ elapsedLabel: `${pad2(Math.floor(seconds / 60))}:${pad2(seconds % 60)}` });
      }, 500);
    });
    this.recorder.onStop((res) => {
      if (this.recordTimer) clearInterval(this.recordTimer);
      this.recordTimer = null;
      this.setData({ recording: false, startingRecording: false });
      if (res.tempFilePath) this.transcribe(res.tempFilePath);
      else this.setData({ error: "没有取得录音文件，请重新录音" });
    });
    this.recorder.onError((err) => {
      this.clearTimers();
      this.setData({ recording: false, startingRecording: false, error: (err && err.errMsg) || "录音失败，请检查麦克风权限" });
    });
  },

  clearTimers() {
    if (this.recordTimer) clearInterval(this.recordTimer);
    if (this.recordStartTimer) clearTimeout(this.recordStartTimer);
    this.recordTimer = null;
    this.recordStartTimer = null;
  },

  async load(silent) {
    if (!silent) this.setData({ loading: true, error: "" });
    const query = [];
    if (this.data.visitId) query.push("visit_id=" + this.data.visitId);
    else if (this.data.customerId) {
      query.push("customer_id=" + this.data.customerId);
      if (this.data.petId) query.push("pet_id=" + this.data.petId);
    }
    try {
      const result = await staffGet("/api/staff-miniapp/agent" + (query.length ? "?" + query.join("&") : ""));
      this.applyState(result);
    } catch (err) {
      if (err && err.statusCode === 401) { wx.redirectTo({ url: "/pages/staff/login/login" }); return; }
      this.setData({ error: (err && (err.detail || err.errMsg)) || "对话加载失败" });
    } finally {
      if (!silent) this.setData({ loading: false });
      wx.stopPullDownRefresh();
    }
  },

  applyState(result) {
    const identity = result.identity || {};
    this.setData({
      identity, focus: result.focus || null, notice: result.notice || "",
      messages: decorate(result.messages),
      locked: !!result.locked, canChart: !!result.can_chart,
      llmConfigured: result.llm_configured !== false,
      speechConfigured: !!result.speech_configured
    });
    const title = identity.pet_name ? `${identity.pet_name} · 对话` : (identity.customer_name ? `${identity.customer_name} · 对话` : "对话办理");
    wx.setNavigationBarTitle({ title });
  },

  async lockCandidate(e) {
    if (this.data.busy) return;
    const customerId = Number(e.currentTarget.dataset.customer || 0);
    const petId = Number(e.currentTarget.dataset.pet || 0);
    if (!customerId) return;
    this.setData({ busy: true, error: "" });
    try {
      const result = await staffPost("/api/staff-miniapp/agent/lock", { customer_id: customerId, pet_id: petId });
      this.applyState(result);
    } catch (err) {
      this.setData({ error: (err && err.detail) || "锁定失败" });
    } finally { this.setData({ busy: false }); }
  },

  async changeCustomer() {
    if (this.data.busy) return;
    this.setData({ busy: true, error: "" });
    try {
      const result = await staffPost("/api/staff-miniapp/agent/unlock", {});
      this.setData({ customerId: 0, petId: 0, visitId: 0 });
      this.applyState(result);
    } catch (err) {
      this.setData({ error: (err && err.detail) || "没能更换客户" });
    } finally { this.setData({ busy: false }); }
  },

  clearConversation() {
    if (this.data.busy || this.data.recording) return;
    wx.showModal({
      title: "清空对话",
      content: "将结束当前对话并开始一段空白对话。已经写入的病历和单据不会删除，旧消息会留在后台备查。",
      confirmText: "清空",
      cancelText: "取消",
      success: (res) => {
        if (!res.confirm) return;
        this.applyClear();
      }
    });
  },

  async applyClear() {
    this.data.customerId = 0;
    this.data.petId = 0;
    this.data.visitId = 0;
    this.setData({ busy: true, error: "", customerId: 0, petId: 0, visitId: 0, draftText: "" });
    try {
      const result = await staffPost("/api/staff-miniapp/agent/clear", {});
      this.applyState(result);
    } catch (err) {
      this.setData({ error: (err && err.detail) || "没能清空对话" });
    } finally { this.setData({ busy: false }); }
  },

  onDraft(e) { this.setData({ draftText: e.detail.value || "" }); },

  onField(e) {
    const index = Number(e.currentTarget.dataset.index);
    const field = e.currentTarget.dataset.field;
    const rowIndex = Number(e.currentTarget.dataset.rowIndex);
    const value = e.detail.value || "";
    this.setData({
      [`messages[${index}].form.fields.${field}`]: value,
      [`messages[${index}].fieldRows[${rowIndex}].value`]: value
    });
  },

  onItemField(e) {
    const index = Number(e.currentTarget.dataset.index);
    const itemIndex = Number(e.currentTarget.dataset.itemIndex);
    const cellIndex = Number(e.currentTarget.dataset.cellIndex);
    const field = e.currentTarget.dataset.field;
    const value = e.detail.value || "";
    this.setData({
      [`messages[${index}].form.items[${itemIndex}].${field}`]: value,
      [`messages[${index}].itemRows[${itemIndex}].cells[${cellIndex}].value`]: value
    });
  },

  chooseVisit(e) {
    const index = Number(e.currentTarget.dataset.index);
    const visitId = Number(e.currentTarget.dataset.visit || 0);
    this.setData({ [`messages[${index}].form.visit_id`]: visitId });
  },

  async sendText() {
    const text = (this.data.draftText || "").trim();
    if (!text || this.data.busy) return;
    this.setData({ busy: true, error: "" });
    try {
      const result = await staffPost("/api/staff-miniapp/agent/messages", { text }, 180000);
      this.setData({ draftText: "" });
      this.applyState(result);
    } catch (err) {
      this.setData({ error: (err && err.detail) || "这次没有生成草稿，没有写入" });
      this.load(true);
    } finally { this.setData({ busy: false }); }
  },

  ensureRecordPermission() {
    return new Promise((resolve, reject) => {
      wx.getSetting({
        success: (setting) => {
          if (setting.authSetting && setting.authSetting["scope.record"] === true) { resolve(); return; }
          wx.authorize({ scope: "scope.record", success: resolve, fail: reject });
        },
        fail: reject
      });
    });
  },

  async startRecording() {
    if (this.data.busy || this.data.recording || this.data.startingRecording) return;
    if (!this.data.speechConfigured) {
      wx.showModal({ title: "语音转写未配置", content: "服务器尚未配置接诊录音转写服务，请改用文字输入。", showCancel: false });
      return;
    }
    this.setData({ startingRecording: true, error: "" });
    try {
      await runWithPrivacyGuard("语音转写", () => this.ensureRecordPermission());
      this.recordStartTimer = setTimeout(() => {
        if (!this.data.recording) this.setData({ startingRecording: false, error: "录音设备没有响应，请检查麦克风权限。" });
      }, 5000);
      this.recorder.start({
        duration: 60000, sampleRate: 16000, numberOfChannels: 1,
        encodeBitRate: 48000, format: "mp3"
      });
    } catch (err) {
      this.setData({ startingRecording: false, error: (err && err.errMsg) || "麦克风授权未完成" });
    }
  },

  stopRecording() {
    if (this.data.recording && this.recorder) this.recorder.stop();
  },

  async transcribe(filePath) {
    this.setData({ busy: true, error: "" });
    wx.showLoading({ title: "正在转写", mask: true });
    try {
      const result = await staffUpload("/api/staff-miniapp/agent/transcribe", filePath, {}, "file", 180000);
      const text = (result.text || "").trim();
      if (!text) throw new Error("没有识别出文字");
      const draft = this.data.draftText ? `${this.data.draftText}${this.data.draftText.endsWith("\n") ? "" : "\n"}${text}` : text;
      this.setData({ draftText: draft });
      wx.showToast({ title: "已填入输入框", icon: "none" });
    } catch (err) {
      this.setData({ error: (err && (err.detail || err.errMsg || err.message)) || "语音转写失败" });
    } finally {
      wx.hideLoading();
      this.setData({ busy: false });
    }
  },

  async confirmProposal(e) {
    const index = Number(e.currentTarget.dataset.index);
    const message = this.data.messages[index];
    if (!message || this.data.busy || !message.form || !message.proposal) return;
    const identity = this.data.identity || {};
    const who = [identity.customer_name, identity.pet_name].filter(Boolean).join(" / ");
    const payload = {
      fields: message.form.fields || {},
      items: message.form.items || [],
      visit_id: message.form.visit_id || 0
    };
    this.setData({ busy: true, error: "" });
    let preview;
    try {
      preview = await staffPost(`/api/staff-miniapp/agent/proposals/${message.id}/preview`, payload);
    } catch (err) {
      this.setData({ busy: false, error: (err && err.detail) || "没能算出这次会出库多少" });
      return;
    }
    this.setData({ busy: false });
    const lines = (preview.lines || []).map((item) => {
      return [item.name, item.stock_note, item.unit_price != null && item.unit_price !== "" ? ("单价 " + item.unit_price) : ""].filter(Boolean).join(" ");
    }).filter(Boolean).join("\n");
    const content = [who, preview.effect || message.proposal.effect || "", lines].filter(Boolean).join("\n");
    wx.showModal({
      title: message.proposal.title || "确认",
      content: content.slice(0, 900),
      confirmText: "确认写入",
      success: async (res) => {
        if (!res.confirm) return;
        this.setData({ busy: true, error: "" });
        try {
          const result = await staffPost(`/api/staff-miniapp/agent/proposals/${message.id}/confirm`, payload);
          this.applyState(result);
          wx.showToast({ title: "已写入", icon: "success" });
        } catch (err) {
          this.setData({ error: (err && err.detail) || "没有写入" });
        } finally { this.setData({ busy: false }); }
      }
    });
  },

  async dismissProposal(e) {
    const index = Number(e.currentTarget.dataset.index);
    const message = this.data.messages[index];
    if (!message || this.data.busy) return;
    this.setData({ busy: true, error: "" });
    try {
      const result = await staffPost(`/api/staff-miniapp/agent/proposals/${message.id}/dismiss`, {});
      this.applyState(result);
    } catch (err) {
      this.setData({ error: (err && err.detail) || "没能放弃这份草稿" });
    } finally { this.setData({ busy: false }); }
  }
});
