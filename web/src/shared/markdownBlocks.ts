// 流式期间文本逐批增长，若整段每次都重新解析 markdown，长回复的解析成本随批次数线性叠加。
// 在已定稿的块边界把文本拆成 [稳定前缀, 活跃尾部]，前缀字符串不变即可命中 memo，只重解析尾部。
// 只在明确的块边界拆：围栏代码内部、列表的空行续项和缩进续段会因拆分改变渲染结果，必须跳过。

const fenceOpen = /^ {0,3}(`{3,}|~{3,})/;
const listItem = /^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:\s|$)/;

/** 返回 [前缀, 尾部]；文本过短或找不到安全边界时返回 null，退回整体解析。 */
export function splitStreamingText(text: string, minHead = 1200): [string, string] | null {
  if (text.length <= minHead) return null;
  const lines = text.split('\n');
  let fence: string | null = null;
  let best = -1;
  let prevList = false;
  // 末行留作尾部起点，不在其后再找边界。
  for (let i = 0; i < lines.length - 1; i += 1) {
    const line = lines[i];
    if (fence !== null) {
      if (new RegExp(`^ {0,3}${fence}{3,}\\s*$`).test(line)) fence = null;
      continue;
    }
    const opening = fenceOpen.exec(line);
    if (opening) {
      fence = opening[1][0];
      continue;
    }
    if (line.trim() === '') {
      const next = lines[i + 1];
      const indented = next.startsWith(' ') || next.startsWith('\t');
      // 列表后跟空行：下一项会重排编号，缩进行可能是续段，都不能拆。
      if (!(prevList && (listItem.test(next) || indented))) best = i;
      prevList = false;
      continue;
    }
    prevList = listItem.test(line);
  }
  if (best < 0) return null;
  // 前缀带分隔空行结束，尾部从下一块首行开始，两段拼接还原原文。
  const cut = lines.slice(0, best + 1).join('\n').length + 1;
  return [text.slice(0, cut), text.slice(cut)];
}
