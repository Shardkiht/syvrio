// 流式期间文本逐批增长，若整段每次都重新解析 markdown，长回复的解析成本随批次数线性叠加。
// 在已定稿的块边界把文本拆成 [稳定前缀, 活跃尾部]，前缀字符串不变即可命中 memo，只重解析尾部。
// 只在明确的块边界拆：围栏代码内部、列表的空行续项、缩进续段以及跨越边界的脚注/引用链接定义与引用必须跳过。

const fenceOpen = /^ {0,3}(`{3,}|~{3,})/;
const listItem = /^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:\s|$)/;
// 脚注定义与引用式链接定义：两段会被喂给不同的 Markdown 实例，定义与引用拆散后无法解析。
const footnoteDef = /^ {0,3}\[\^([^\s\]]+)\]:/;
const linkDef = /^ {0,3}\[(?!\^)([^[\]]+)\]:/;
const footnoteRef = /\[\^([^\s\]]+)\]/g;
const fullOrCollapsedLinkRef = /\[([^[\]]*)\]\[([^[\]]*)\]/g;
const bracketSpan = /\[([^[\]]+)\]/g;

function normalizeLabel(raw: string): string {
  return raw.trim().replace(/\s+/g, ' ').toLowerCase();
}

function isIndented(line: string): boolean {
  return line.startsWith(' ') || line.startsWith('\t');
}

function isFenceClose(line: string, char: string, minLen: number): boolean {
  let pos = 0;
  while (pos < 3 && pos < line.length && line[pos] === ' ') pos += 1;
  let count = 0;
  while (pos + count < line.length && line[pos + count] === char) count += 1;
  if (count < minLen) return false;
  for (let k = pos + count; k < line.length; k += 1) {
    if (line[k] !== ' ' && line[k] !== '\t') return false;
  }
  return true;
}

function recordRef(
  firstMap: Map<string, number>,
  lastMap: Map<string, number>,
  key: string,
  lineIndex: number,
) {
  if (!firstMap.has(key)) firstMap.set(key, lineIndex);
  lastMap.set(key, lineIndex);
}

/** 返回 [前缀, 尾部]；文本过短或找不到安全边界时返回 null，退回整体解析。 */
export function splitStreamingText(text: string, minHead = 1200): [string, string] | null {
  if (text.length <= minHead) return null;
  const lines = text.split('\n');
  let fenceChar: string | null = null;
  let fenceLen = 0;
  let inList = false;
  let inDefinition = false;

  const firstDef = new Map<string, number>();
  const explicitFirstRef = new Map<string, number>();
  const explicitLastRef = new Map<string, number>();
  const shortcutFirstRef = new Map<string, number>();
  const shortcutLastRef = new Map<string, number>();
  const candidates: number[] = [];

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    if (fenceChar !== null) {
      if (isFenceClose(line, fenceChar, fenceLen)) {
        fenceChar = null;
        fenceLen = 0;
      }
      continue;
    }
    const opening = fenceOpen.exec(line);
    if (opening) {
      fenceChar = opening[1][0];
      fenceLen = opening[1].length;
      inList = false;
      inDefinition = false;
      continue;
    }
    if (line.trim() === '') {
      if (i < lines.length - 1) {
        const next = lines[i + 1];
        const nextIndented = isIndented(next);
        // 列表后跟列表项或缩进续段、以及定义块后跟缩进续段时，拆分会改变渲染结果。
        const unsafeList = inList && (listItem.test(next) || nextIndented);
        const unsafeDef = inDefinition && nextIndented;
        if (!unsafeList && !unsafeDef) candidates.push(i);
      }
      continue;
    }

    const footnote = footnoteDef.exec(line);
    const link = footnote ? null : linkDef.exec(line);
    let scan = line;
    if (footnote) {
      const label = normalizeLabel(footnote[1]);
      if (label && !firstDef.has(`^${label}`)) firstDef.set(`^${label}`, i);
      scan = line.slice(footnote[0].length);
      inDefinition = true;
      inList = false;
    } else if (link) {
      const label = normalizeLabel(link[1]);
      if (label && !firstDef.has(`[${label}`)) firstDef.set(`[${label}`, i);
      scan = '';
      inDefinition = true;
      inList = false;
    } else if (listItem.test(line)) {
      inList = true;
      inDefinition = false;
    } else if (!isIndented(line)) {
      inList = false;
      inDefinition = false;
    }

    if (scan) {
      footnoteRef.lastIndex = 0;
      let match: RegExpExecArray | null;
      while ((match = footnoteRef.exec(scan))) {
        const label = normalizeLabel(match[1]);
        if (label) recordRef(explicitFirstRef, explicitLastRef, `^${label}`, i);
      }

      fullOrCollapsedLinkRef.lastIndex = 0;
      while ((match = fullOrCollapsedLinkRef.exec(scan))) {
        const rawLabel = match[2].trim() ? match[2] : match[1];
        if (rawLabel.startsWith('^')) continue;
        const label = normalizeLabel(rawLabel);
        if (label) recordRef(explicitFirstRef, explicitLastRef, `[${label}`, i);
      }

      bracketSpan.lastIndex = 0;
      while ((match = bracketSpan.exec(scan))) {
        const inner = match[1];
        if (inner.startsWith('^')) continue;
        const before = match.index > 0 ? scan[match.index - 1] : '';
        const after = scan[match.index + match[0].length];
        if (before === ']' || after === '(' || after === '[' || after === ':') continue;
        const label = normalizeLabel(inner);
        if (label) recordRef(shortcutFirstRef, shortcutLastRef, `[${label}`, i);
      }
    }
  }

  if (!candidates.length) return null;

  // 用差分数组在 O(n) 内标记全部会拆散引用与定义的禁止区间：
  // 1) 未定义显式引用 r：禁止所有 b > r（前缀不可出现悬空引用）；
  // 2) 已定义项 d 及其引用区间 [minRef, maxRef]：禁止 (min(d, minRef), max(d, maxRef)]，
  //    同时防范「前缀引用 + 尾部定义」与「前缀定义 + 尾部引用」。
  const blocked = new Int32Array(lines.length + 1);
  for (const [key, firstRef] of explicitFirstRef) {
    if (!firstDef.has(key) && firstRef + 1 < blocked.length) {
      blocked[firstRef + 1] += 1;
    }
  }
  for (const [key, defLine] of firstDef) {
    const expFirst = explicitFirstRef.get(key);
    const shortFirst = shortcutFirstRef.get(key);
    const expLast = explicitLastRef.get(key);
    const shortLast = shortcutLastRef.get(key);
    const minRef = expFirst !== undefined && shortFirst !== undefined
      ? Math.min(expFirst, shortFirst)
      : (expFirst ?? shortFirst);
    const maxRef = expLast !== undefined && shortLast !== undefined
      ? Math.max(expLast, shortLast)
      : (expLast ?? shortLast);
    if (minRef === undefined || maxRef === undefined) continue;
    const lo = Math.min(defLine, minRef);
    const hi = Math.max(defLine, maxRef);
    if (lo < hi) {
      blocked[lo + 1] += 1;
      if (hi + 1 < blocked.length) blocked[hi + 1] -= 1;
    }
  }
  for (let i = 1; i < blocked.length; i += 1) {
    blocked[i] += blocked[i - 1];
  }

  // 逆向单次扫描候选边界，命中最后一个安全边界即停止。
  let best = -1;
  for (let idx = candidates.length - 1; idx >= 0; idx -= 1) {
    const candidate = candidates[idx];
    if (blocked[candidate] === 0) {
      best = candidate;
      break;
    }
  }
  if (best < 0) return null;

  // 前缀带分隔空行结束，尾部从下一块首行开始，两段拼接还原原文。
  const cut = lines.slice(0, best + 1).join('\n').length + 1;
  return [text.slice(0, cut), text.slice(cut)];
}
