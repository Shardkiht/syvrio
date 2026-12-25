import { useEffect, useState, type KeyboardEvent } from 'react';
import { api, ApiError } from '../../api/client';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { describeError, ErrorCode } from '../../shared/errors';
import { formatLocalTimestamp } from '../../shared/time';
import type {
  MemoryContext,
  MemoryDetail as MemoryDetailData,
  MemoryEmotion,
  MessageContextResponse,
} from '../../types';

const DATE_HINT = 'YYYY, YYYY-MM or YYYY-MM-DD';
type ContextKey = 'event_time' | 'valid_from' | 'valid_to' | 'location';
type EmotionKey = 'event' | 'recollection' | 'unspecified';
const CONTEXT_FIELDS: { key: ContextKey; label: string; hint?: string }[] = [
  { key: 'event_time', label: 'Event date', hint: DATE_HINT },
  { key: 'valid_from', label: 'Valid from', hint: DATE_HINT },
  { key: 'valid_to', label: 'Valid to', hint: DATE_HINT },
  { key: 'location', label: 'Location' },
];
const EMOTION_FIELDS: { key: EmotionKey; label: string }[] = [
  { key: 'event', label: 'Feeling at the time' },
  { key: 'recollection', label: 'Feeling when recalled' },
  { key: 'unspecified', label: 'Feeling (time not stated)' },
];

type ContextDraft = Record<ContextKey, string> & Record<EmotionKey, string>;

function draftFrom(context: MemoryContext | null): ContextDraft {
  return {
    event_time: context?.event_time ?? '',
    valid_from: context?.valid_from ?? '',
    valid_to: context?.valid_to ?? '',
    location: context?.location ?? '',
    event: context?.emotion?.event ?? '',
    recollection: context?.emotion?.recollection ?? '',
    unspecified: context?.emotion?.unspecified ?? '',
  };
}

/** 只提交改动过的键：省略的键保持原值，清空的值以 null 显式清除；无改动返回 null。 */
function patchFrom(saved: MemoryContext | null, draft: ContextDraft): MemoryContext | null {
  const patch: MemoryContext = {};
  for (const { key } of CONTEXT_FIELDS) {
    const next = draft[key].trim();
    if (next !== (saved?.[key] ?? '')) patch[key] = next || null;
  }
  const emotion: MemoryEmotion = {};
  for (const { key } of EMOTION_FIELDS) {
    const next = draft[key].trim();
    if (next !== (saved?.emotion?.[key] ?? '')) emotion[key] = next || null;
  }
  if (Object.keys(emotion).length) patch.emotion = emotion;
  return Object.keys(patch).length ? patch : null;
}

function contextRows(context: MemoryContext | null | undefined): { label: string; value: string }[] {
  if (!context) return [];
  const rows: { label: string; value: string }[] = [];
  for (const { key, label } of CONTEXT_FIELDS) {
    const value = context[key];
    if (value) rows.push({ label, value });
  }
  for (const { key, label } of EMOTION_FIELDS) {
    const value = context.emotion?.[key];
    if (value) rows.push({ label, value });
  }
  return rows;
}

function contextSummary(context: MemoryContext | null): string {
  return contextRows(context).map((row) => `${row.label}: ${row.value}`).join(' · ');
}

/** 确认前展示本次写入会改动的内容：清空的值明确标出。 */
function patchRows(patch: MemoryContext): { label: string; value: string }[] {
  const rows: { label: string; value: string }[] = [];
  for (const { key, label } of CONTEXT_FIELDS) {
    if (key in patch) rows.push({ label, value: patch[key] || 'Cleared' });
  }
  for (const { key, label } of EMOTION_FIELDS) {
    if (patch.emotion && key in patch.emotion) rows.push({ label, value: patch.emotion[key] || 'Cleared' });
  }
  return rows;
}

function statusLabel(status: string): string {
  return status === 'deprecated' ? 'Deprecated' : 'Active';
}

function localTime(value: string | null | undefined): string {
  if (!value) return '';
  try { return formatLocalTimestamp(value); }
  catch { return value; }
}

function ContextEditor({ detail, busy, refreshing, conflict, onCancel, onSave }: {
  detail: MemoryDetailData;
  busy: boolean;
  refreshing: boolean;
  conflict: boolean;
  onCancel: () => void;
  onSave: (patch: MemoryContext) => Promise<boolean>;
}) {
  // 草稿只在打开编辑器时取一次：冲突后的刷新不会冲掉用户输入。
  const [draft, setDraft] = useState(() => draftFrom(detail.context));
  const [confirm, setConfirm] = useState(false);
  const patch = patchFrom(detail.context, draft);
  const latest = contextRows(detail.context);

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    if (busy) return;
    if (confirm) setConfirm(false);
    else onCancel();
  }

  async function save() {
    if (!patch) return;
    const saved = await onSave(patch);
    if (!saved) setConfirm(false);
  }

  return (
    <div className="memory-editor memory-context-editor" onKeyDown={handleKeyDown}>
      {conflict && (
        <section className="memory-conflict">
          {refreshing ? <p role="status">Loading the latest version…</p> : <>
            <p role="alert">This memory changed while you were editing. Compare your draft with revision {detail.revision} before saving.</p>
            <strong>Latest saved text</strong>
            <p>{detail.text}</p>
            <strong>Latest saved context</strong>
            {latest.length
              ? <ul>{latest.map((row) => <li key={row.label}>{row.label}: {row.value}</li>)}</ul>
              : <p>No context is saved.</p>}
          </>}
        </section>
      )}
      <div className="memory-context-grid">
        {CONTEXT_FIELDS.map(({ key, label, hint }) => (
          <label key={key}>
            {label}
            <input
              value={draft[key]}
              placeholder={hint}
              readOnly={confirm || busy}
              onChange={(event) => setDraft((value) => ({ ...value, [key]: event.target.value }))}
            />
          </label>
        ))}
        {EMOTION_FIELDS.map(({ key, label }) => (
          <label key={key}>
            {label}
            <input
              value={draft[key]}
              readOnly={confirm || busy}
              onChange={(event) => setDraft((value) => ({ ...value, [key]: event.target.value }))}
            />
          </label>
        ))}
      </div>
      <div className="memory-editor-actions">
        <button type="button" disabled={busy} onClick={onCancel}>Cancel</button>
        <span className="confirm-anchor">
          <button
            type="button"
            disabled={busy || refreshing || !patch}
            aria-expanded={confirm}
            onClick={() => setConfirm((open) => !open)}
          >
            Save
          </button>
          <ConfirmPopover
            open={confirm}
            onDismiss={() => setConfirm(false)}
            busy={busy}
            placement="top"
            align="start"
            role="group"
            ariaLabel="Confirm save"
          >
            <p>Save this context change to the existing memory?</p>
            {patch && <ul>{patchRows(patch).map((row) => <li key={row.label}>{row.label}: {row.value}</li>)}</ul>}
            <div className="confirm-popover-actions">
              <button type="button" autoFocus disabled={busy} onClick={() => setConfirm(false)}>Back</button>
              <button type="button" className="is-primary" disabled={busy} onClick={() => void save()}>
                {busy ? 'Saving…' : 'Confirm save'}
              </button>
            </div>
          </ConfirmPopover>
        </span>
      </div>
    </div>
  );
}

/** 记忆详情：就地展开在列表项内，读取、溯源预览/跳转、编辑上下文、弃用与二次确认都在同一区域完成。 */
export function MemoryDetail({ id, domId, onDeprecated, onOpenSource }: {
  id: string;
  domId: string;
  onDeprecated: () => void;
  onOpenSource?: (sessionId: string, messageId: string) => void;
}) {
  const [activeId, setActiveId] = useState(id);
  const [detail, setDetail] = useState<MemoryDetailData | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [editing, setEditing] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [confirmDeprecate, setConfirmDeprecate] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [actionError, setActionError] = useState('');
  const [sourceOpen, setSourceOpen] = useState(false);
  const [sourceContext, setSourceContext] = useState<MessageContextResponse | null>(null);
  const [sourceLoading, setSourceLoading] = useState(false);
  const [sourceError, setSourceError] = useState('');

  useEffect(() => {
    setActiveId(id);
  }, [id]);

  // 切换到演进链上的其他记忆节点时才收起旧节点的子面板，冲突刷新不打断当前编辑草稿。
  useEffect(() => {
    setSourceOpen(false);
    setSourceContext(null);
    setSourceError('');
    setEditing(false);
    setConflict(false);
    setConfirmDeprecate(false);
    setNotice('');
    setActionError('');
  }, [activeId]);

  // 关闭或切换时中止读取：迟到的响应不会重新打开或覆盖当前详情。
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setLoadError(null);
    api.memoryDetail(activeId, controller.signal).then(
      (value) => {
        if (controller.signal.aborted) return;
        setDetail(value);
        setLoading(false);
      },
      (reason: unknown) => {
        if (controller.signal.aborted) return;
        setLoadError(describeError(reason));
        setLoading(false);
      },
    );
    return () => controller.abort();
  }, [activeId, attempt]);

  const sourceSessionId = detail?.source?.session_id ?? '';
  const sourceMessageId = detail?.source?.message_id ?? '';

  useEffect(() => {
    if (!sourceOpen || !sourceSessionId || !sourceMessageId) return;
    const controller = new AbortController();
    setSourceLoading(true);
    setSourceError('');
    api.messageContext(sourceSessionId, sourceMessageId, controller.signal).then(
      (value) => {
        if (controller.signal.aborted) return;
        setSourceContext(value);
        setSourceLoading(false);
      },
      (reason: unknown) => {
        if (controller.signal.aborted) return;
        setSourceError(describeError(reason));
        setSourceLoading(false);
      },
    );
    return () => controller.abort();
  }, [sourceOpen, sourceSessionId, sourceMessageId]);

  async function saveContext(patch: MemoryContext): Promise<boolean> {
    if (!detail) return false;
    setBusy(true);
    setActionError('');
    setNotice('');
    setConflict(false);
    try {
      const saved = await api.editMemoryContext(detail.id, patch, detail.revision);
      setDetail((current) => current && { ...current, revision: saved.revision, context: saved.context });
      setEditing(false);
      setNotice('Context saved.');
      // 版本历史与演进链不在写入回执里，保留当前内容静默补读一次。
      setAttempt((value) => value + 1);
      return true;
    } catch (err) {
      if (err instanceof ApiError && err.code === ErrorCode.MEMORY_CHANGED) {
        // 保留草稿并读取最新版本；下一次写入仍需重新确认。
        setConflict(true);
        setAttempt((value) => value + 1);
      } else {
        setActionError(describeError(err));
      }
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function deprecate() {
    if (!detail) return;
    setBusy(true);
    setActionError('');
    setNotice('');
    try {
      const retired = await api.deprecateMemory(detail.id, detail.revision);
      setDetail((current) => current && { ...current, revision: retired.revision, status: retired.status });
      setConfirmDeprecate(false);
      setEditing(false);
      setNotice('Memory deprecated.');
      setAttempt((value) => value + 1);
      onDeprecated();
    } catch (err) {
      // 确认浮层在失败后收起：再次弃用必须重新确认。
      setConfirmDeprecate(false);
      setActionError(describeError(err));
      if (err instanceof ApiError && err.code === ErrorCode.MEMORY_CHANGED) setAttempt((value) => value + 1);
    } finally {
      setBusy(false);
    }
  }

  if (!detail) {
    return (
      <section className="memory-detail" id={domId} aria-label="Memory details">
        {loadError
          ? <p role="alert">Couldn’t load the details. {loadError} <button type="button" onClick={() => setAttempt((value) => value + 1)}>Retry</button></p>
          : <p role="status">Loading details…</p>}
      </section>
    );
  }

  const deprecated = detail.status === 'deprecated';
  return (
    <section className="memory-detail" id={domId} aria-label="Memory details">
      {loading && <p className="memory-detail-status" role="status">Refreshing…</p>}
      {loadError && (
        <p role="alert">
          Couldn’t refresh the details. {loadError}
          <button type="button" onClick={() => setAttempt((value) => value + 1)}>Retry</button>
        </p>
      )}
      <dl className="memory-detail-meta">
        <div><dt>Status</dt><dd>{statusLabel(detail.status)}</dd></div>
        <div><dt>Revision</dt><dd>{detail.revision}</dd></div>
        <div><dt>Recorded</dt><dd>{localTime(detail.timestamp)}</dd></div>
        <div><dt>Topic</dt><dd>{detail.topic_title || detail.topic}</dd></div>
        {contextRows(detail.context).map((row) => (
          <div key={row.label}><dt>{row.label}</dt><dd>{row.value}</dd></div>
        ))}
        {detail.source && (
          <div>
            <dt>Source</dt>
            <dd className="memory-source-actions">
              <button
                type="button"
                aria-expanded={sourceOpen}
                onClick={() => setSourceOpen((open) => !open)}
              >
                {sourceOpen ? 'Hide source message' : 'View source message'}
              </button>
              {onOpenSource && (
                <button
                  type="button"
                  onClick={() => onOpenSource(detail.source!.session_id, detail.source!.message_id)}
                >
                  Open in chat
                </button>
              )}
            </dd>
          </div>
        )}
        {detail.supersedes && <div><dt>Supersedes</dt><dd>{detail.supersedes}</dd></div>}
      </dl>
      {sourceOpen && detail.source && (
        <div className="memory-detail-block">
          <h3>{sourceContext?.title || 'Source message'}</h3>
          {sourceLoading ? (
            <p className="memory-detail-status" role="status">Loading source message…</p>
          ) : sourceError ? (
            <p role="alert">{sourceError}</p>
          ) : sourceContext ? (
            <ol className="memory-detail-list">
              {sourceContext.messages.map((msg) => (
                <li
                  key={msg.message_id}
                  aria-current={msg.message_id === detail.source?.message_id ? 'true' : undefined}
                >
                  <p className="memory-detail-caption">
                    {msg.role} · {localTime(msg.at)}
                  </p>
                  <p>{msg.content}</p>
                </li>
              ))}
            </ol>
          ) : null}
        </div>
      )}
      {activeId !== id && (
        <p className="memory-detail-caption">
          Viewing linked memory {activeId}.{' '}
          <button type="button" onClick={() => setActiveId(id)}>Back to selected</button>
        </p>
      )}
      {detail.versions.length > 0 && (
        <div className="memory-detail-block">
          <h3>Version history</h3>
          <ol className="memory-detail-list">
            {detail.versions.map((version) => (
              <li key={version.commit_id}>
                <p className="memory-detail-caption">
                  Revision {version.revision} · {statusLabel(version.status)} · {localTime(version.changed_at)}
                </p>
                <p>{version.text}</p>
                {contextSummary(version.context) && (
                  <p className="memory-detail-caption">{contextSummary(version.context)}</p>
                )}
              </li>
            ))}
          </ol>
        </div>
      )}
      {detail.chain.length > 1 && (
        <div className="memory-detail-block">
          <h3>Evolution</h3>
          <ol className="memory-detail-list">
            {detail.chain.map((node) => (
              <li key={node.id} aria-current={node.current ? 'true' : undefined}>
                <p className="memory-detail-caption">
                  {node.current ? 'This memory' : statusLabel(node.status)} · {localTime(node.timestamp)}
                  {!node.current && (
                    <>
                      {' · '}
                      <button type="button" onClick={() => setActiveId(node.id)}>Inspect</button>
                    </>
                  )}
                </p>
                <p>{node.text}</p>
              </li>
            ))}
          </ol>
        </div>
      )}
      {notice && <p className="memory-notice" role="status">{notice}</p>}
      {actionError && <p role="alert">{actionError}</p>}
      {deprecated
        ? <p className="memory-detail-status">This memory is deprecated and is no longer recalled.</p>
        : (
          <div className="memory-detail-actions">
            <button
              type="button"
              aria-expanded={editing}
              disabled={busy}
              onClick={() => {
                setActionError('');
                setConflict(false);
                setEditing((open) => !open);
              }}
            >
              {editing ? 'Close context editor' : 'Edit context'}
            </button>
            <span className="confirm-anchor">
              <button
                type="button"
                disabled={busy || loading}
                aria-expanded={confirmDeprecate}
                onClick={() => setConfirmDeprecate((open) => !open)}
              >
                Deprecate
              </button>
              <ConfirmPopover
                open={confirmDeprecate}
                onDismiss={() => setConfirmDeprecate(false)}
                busy={busy}
                placement="top"
                align="start"
                role="group"
                ariaLabel="Confirm deprecate"
              >
                <p>Deprecate this memory? It will no longer be recalled in chats or searches.</p>
                <div className="confirm-popover-actions">
                  <button type="button" autoFocus disabled={busy} onClick={() => setConfirmDeprecate(false)}>Back</button>
                  <button type="button" className="is-danger" disabled={busy} onClick={() => void deprecate()}>
                    {busy ? 'Deprecating…' : 'Confirm deprecate'}
                  </button>
                </div>
              </ConfirmPopover>
            </span>
          </div>
        )}
      {editing && !deprecated && (
        <ContextEditor
          detail={detail}
          busy={busy}
          refreshing={loading}
          conflict={conflict}
          onCancel={() => {
            setEditing(false);
            setConflict(false);
          }}
          onSave={saveContext}
        />
      )}
    </section>
  );
}
