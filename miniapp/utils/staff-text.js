function preferLabel(serverLabel, raw, map, missing) {
  if (serverLabel) return serverLabel;
  const text = raw == null ? "" : String(raw).trim();
  if (map && text && Object.prototype.hasOwnProperty.call(map, text)) return map[text];
  if (!text) return missing || "未填写";
  if (/^[A-Za-z0-9_]+$/.test(text)) return "未标明";
  return text;
}

module.exports = { preferLabel };
