// 待确认句在服务端用换行分段。微信 <text> 对 \n 的处理不稳定：
// 父级 view 的 white-space:pre-wrap 传不进原生 text，连续 \n 在部分基础库里会被折成一次换行。
// 这里拆成一行一块，空行用不断行空格撑开，气泡才会画出「两项各一行，说明另起一段」。

function bubbleLines(text) {
  const raw = String(text == null ? "" : text).replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  if (!raw) return [];
  return raw.split("\n").map(function (line, index) {
    const blank = line.trim() === "";
    return {
      id: "l" + index,
      text: blank ? "\u00A0" : line,
      blank: blank
    };
  });
}

function visibleText(item) {
  const proposal = item && item.proposal;
  if (proposal && proposal.status === "pending" && proposal.summary) return proposal.summary;
  if (item && item.content) return item.content;
  return (proposal && proposal.summary) || "";
}

module.exports = { bubbleLines, visibleText };
