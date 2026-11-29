import type { ComposerDraft } from './Composer';

// 输入框草稿只在本标签页保存正文。附件是 File 句柄无法序列化，
// 刷新后附件清空，与失败消息气泡（outbox）的持久化降级行为一致。
const key = 'syvrio.drafts.v1';
const delay = 300;
let timer: ReturnType<typeof setTimeout> | undefined;

export function loadDrafts(): Map<string | null, ComposerDraft> {
  const drafts = new Map<string | null, ComposerDraft>();
  try {
    const saved: unknown = JSON.parse(sessionStorage.getItem(key) ?? 'null');
    if (!saved || typeof saved !== 'object') return drafts;
    for (const [id, text] of Object.entries(saved as Record<string, unknown>)) {
      if (typeof text === 'string' && text) drafts.set(id === '' ? null : id, { text, files: [] });
    }
  } catch { /* 存储被禁用或数据损坏时，退回仅内存保存。 */ }
  return drafts;
}

export function persistDrafts(drafts: Map<string | null, ComposerDraft>): void {
  const saved: Record<string, string> = {};
  for (const [id, draft] of drafts) if (draft.text) saved[id === null ? '' : id] = draft.text;
  try {
    if (Object.keys(saved).length) sessionStorage.setItem(key, JSON.stringify(saved));
    else sessionStorage.removeItem(key);
  } catch { /* 额度不足或存储被禁用时只放弃持久化，不影响内存草稿。 */ }
}

export function schedulePersist(drafts: Map<string | null, ComposerDraft>): void {
  clearTimeout(timer);
  timer = setTimeout(() => {
    timer = undefined;
    persistDrafts(drafts);
  }, delay);
}

export function flushDrafts(drafts: Map<string | null, ComposerDraft>): void {
  clearTimeout(timer);
  timer = undefined;
  persistDrafts(drafts);
}
