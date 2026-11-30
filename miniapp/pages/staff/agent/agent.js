const { staffGet, staffPost, staffUpload } = require("../../../utils/api");
const { runWithPrivacyGuard } = require("../../../utils/privacy");

const VISIT_FIELDS = ["chief_complaint", "physical_exam", "diagnosis", "treatment_plan", "notes"];
const DRUG_FIELDS = ["drug_name", "route", "dose_amount", "dose_unit", "times_per_day", "duration_days", "instructions", "quantity_num", "quantity_unit"];

function pad2(value) { return String(value).padStart(2, "0"); }

function decorate(messages) {
  return (messages || []).map((row) => {
    const item = Object.assign({}, row);
    const proposal = item.proposal || null;
    if (!proposal) return item;
    if (proposal.kind === "visit_fields") {
      const form = {};
      VISIT_FIELDS.forEach((field) => { form[field] = (proposal.fields && proposal.fields[field]) || ""; });
      item.form = form;
    } else if (proposal.kind === "prescription") {
      item.form = {
        notes: proposal.notes || "",
        items: (proposal.items || []).map((drug) => {
          const copy = {};
          DRUG_FIELDS.forEach((field) => { copy[field] = drug[field] == null ? "" : String(drug[field]); });
          return copy;
        })
      };
    }
    return item;
  });
}

Page({
  data: {
    id: 0, loading: true, busy: false, error: "",
    visits: [], identity: {}, messages: [],
    locked: false, canWrite: false, llmConfigured: true, speechConfigured: false,
    draftText: "", recording: false, startingRecording: false, elapsedLabel: "00:00"
  },

  onLoad(options) {
    this.setData({ id: Number(options.id || 0) });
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
    try {
      if (!this.data.id) {
        const result = await staffGet("/api/staff-miniapp/agent/open-visits");
        this.setData({ visits: result.items || [] });
        wx.setNavigationBarTitle({ title: "选择病历" });
      } else {
        const result = await staffGet(`/api/staff-miniapp/visits/${this.data.id}/agent`);
        this.applyState(result);
      }
    } catch (err) {
      if (err && err.statusCode === 401) { wx.redirectTo({ url: "/pages/staff/login/login" }); return; }
      this.setData({ error: (err && (err.detail || err.errMsg)) || "接诊助手加载失败" });
    } finally {
      if (!silent) this.setData({ loading: false });
      wx.stopPullDownRefresh();
    }
  },

  applyState(result) {
    const identity = result.identity || {};
    this.setData({
      identity,
      messages: decorate(result.messages),
      locked: !!result.locked,
      canWrite: !!result.can_write,
      llmConfigured: result.llm_configured !== false,
      speechConfigured: !!result.speech_configured
    });
    wx.setNavigationBarTitle({ title: `${identity.pet_name || "宠物"} · 接诊助手` });
  },

  openVisit(e) {
    const id = Number(e.currentTarget.dataset.id || 0);
    if (id) wx.navigateTo({ url: "/pages/staff/agent/agent?id=" + id });
  },

  async lockIdentity() {
    if (this.data.busy || !this.data.identity.visit_id) return;
    const name = `${this.data.identity.customer_name} / ${this.data.identity.pet_name} / 病历 #${this.data.identity.visit_id}`;
    const confirmed = await new Promise((resolve) => wx.showModal({
      title: "锁定当前病历",
      content: `请确认接下来的对话只针对：${name}`,
      confirmText: "锁定",
      success: (res) => resolve(Boolean(res.confirm))
    }));
    if (!confirmed) return;
    this.setData({ busy: true, error: "" });
    try {
      const result = await staffPost(`/api/staff-miniapp/visits/${this.data.id}/agent/lock`, {
        customer_id: this.data.identity.customer_id,
        pet_id: this.data.identity.pet_id
      });
      this.applyState(result);
    } catch (err) {
      this.setData({ error: (err && err.detail) || "锁定失败" });
    } finally { this.setData({ busy: false }); }
  },

  onDraft(e) { this.setData({ draftText: e.detail.value || "" }); },

  onVisitField(e) {
    const index = Number(e.currentTarget.dataset.index);
    const field = e.currentTarget.dataset.field;
    if (!VISIT_FIELDS.includes(field)) return;
    this.setData({ [`messages[${index}].form.${field}`]: e.detail.value || "" });
  },

  onDrugField(e) {
    const index = Number(e.currentTarget.dataset.index);
    const drugIndex = Number(e.currentTarget.dataset.drugIndex);
    const field = e.currentTarget.dataset.field;
    if (!DRUG_FIELDS.includes(field)) return;
    this.setData({ [`messages[${index}].form.items[${drugIndex}].${field}`]: e.detail.value || "" });
  },

  onRxNotes(e) {
    const index = Number(e.currentTarget.dataset.index);
    this.setData({ [`messages[${index}].form.notes`]: e.detail.value || "" });
  },

  async sendText() {
    const text = (this.data.draftText || "").trim();
    if (!text || this.data.busy || !this.data.locked) return;
    this.setData({ busy: true, error: "" });
    try {
      const result = await staffPost(`/api/staff-miniapp/visits/${this.data.id}/agent/messages`, { text }, 180000);
      this.setData({ draftText: "" });
      this.applyState(result);
    } catch (err) {
      this.setData({ error: (err && err.detail) || "这次没有生成草稿，病历未改动" });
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
    if (this.data.busy || this.data.recording || this.data.startingRecording || !this.data.locked) return;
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
      const result = await staffUpload(
        `/api/staff-miniapp/visits/${this.data.id}/agent/transcribe`,
        filePath, {}, "file", 180000
      );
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

  confirmVisit(e) {
    const index = Number(e.currentTarget.dataset.index);
    const message = this.data.messages[index];
    if (!message || this.data.busy || !message.form) return;
    const identity = this.data.identity;
    wx.showModal({
      title: "确认写入病历",
      content: `写入 ${identity.customer_name} 的 ${identity.pet_name}，病历 #${identity.visit_id}。请再看一眼上方草稿。`,
      confirmText: "确认写入",
      success: async (res) => {
        if (!res.confirm) return;
        this.setData({ busy: true, error: "" });
        try {
          const result = await staffPost(
            `/api/staff-miniapp/visits/${this.data.id}/agent/proposals/${message.id}/confirm-visit`,
            Object.assign({
              customer_id: identity.customer_id,
              pet_id: identity.pet_id
            }, message.form)
          );
          this.applyState(result);
          wx.showToast({ title: "病历已更新", icon: "success" });
        } catch (err) {
          this.setData({ error: (err && err.detail) || "病历没有写入" });
        } finally { this.setData({ busy: false }); }
      }
    });
  },

  confirmPrescription(e) {
    const index = Number(e.currentTarget.dataset.index);
    const message = this.data.messages[index];
    if (!message || this.data.busy || !message.form) return;
    const identity = this.data.identity;
    const names = (message.form.items || []).map((item) => item.drug_name).filter(Boolean).join("、") || "药品";
    wx.showModal({
      title: "确认处方草稿",
      content: `为 ${identity.pet_name} 保存草稿：${names}。不扣库存，不收费。正式开具请走统一开单。`,
      confirmText: "保存草稿",
      success: async (res) => {
        if (!res.confirm) return;
        this.setData({ busy: true, error: "" });
        try {
          const result = await staffPost(
            `/api/staff-miniapp/visits/${this.data.id}/agent/proposals/${message.id}/confirm-prescription`,
            {
              customer_id: identity.customer_id,
              pet_id: identity.pet_id,
              notes: message.form.notes || "",
              items: message.form.items || []
            }
          );
          this.applyState(result);
          wx.showToast({ title: "草稿已保存", icon: "success" });
        } catch (err) {
          this.setData({ error: (err && err.detail) || "处方草稿没有保存" });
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
      const result = await staffPost(`/api/staff-miniapp/visits/${this.data.id}/agent/proposals/${message.id}/dismiss`, {});
      this.applyState(result);
    } catch (err) {
      this.setData({ error: (err && err.detail) || "没能放弃这份草稿" });
    } finally { this.setData({ busy: false }); }
  }
});
