// 流式期间文本逐批增长，若整段每次都重新解析 markdown，长回复的解析成本随批次数线性叠加。
// 在已定稿的块边界把文本拆成 [稳定前缀, 活跃尾部]，前缀字符串不变即可命中 memo，只重解析尾部。
// 只在明确的块边界拆：围栏代码内部、列表的空行续项和缩进续段会因拆分改变渲染结果，必须跳过。

const fenceOpen = /^ {0,3}(`{3,}|~{3,})/;
const listItem = /^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:\s|$)/;
// 脚注定义与引用式链接定义：两段会被喂给不同的 Markdown 实例，定义与引用拆散后无法解析。
const footnoteDef = /^ {0,3}\[\^([^\s\]]+)\]:/;
const linkDef = /^ {0,3}\[([^\s\]]+)\]:/;
const footnoteRef = /\[\^([^\s\]]+)\]/g;
const labelledLinkRef = /\[([^[\]]*)\]\s*\[([^[\]]+)\]/g;

function isDefinitionLine(line: string): boolean {
  return footnoteDef.test(line) || linkDef.test(line);
}

/** 前缀里引用的脚注/链接必须在前缀内有对应定义，否则单独渲染时引用无法解析。 */
function prefixReferencesResolve(lines: string[], boundary: number): boolean {
  const headLines = lines.slice(0, boundary);
  const definitions = new Set<string>();
  for (const line of headLines) {
    const footnote = footnoteDef.exec(line);
    if (footnote) { definitions.add(`^${footnote[1]}`); continue; }
    const link = linkDef.exec(line);
    if (link) definitions.add(`[${link[1]}`);
  }
  const head = headLines.join('\n');
  footnoteRef.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = footnoteRef.exec(head))) {
    if (!definitions.has(`^${match[1]}`)) return false;
  }
  labelledLinkRef.lastIndex = 0;
  while ((match = labelledLinkRef.exec(head))) {
    if (!definitions.has(`[${match[2]}`)) return false;
  }
  return true;
}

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
      let prevContent = '';
      for (let j = i - 1; j >= 0; j -= 1) {
        if (lines[j].trim() !== '') { prevContent = lines[j]; break; }
      }
      const definitionSplit = isDefinitionLine(prevContent) || isDefinitionLine(next);
      // 列表后跟空行：下一项会重排编号，缩进行可能是续段，都不能拆；
      // 脚注/引用定义块也不能与引用或自身的缩进续行拆散。
      if (!(prevList && (listItem.test(next) || indented)) && !definitionSplit
        && prefixReferencesResolve(lines, i)) best = i;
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
