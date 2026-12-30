import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import { api, ApiError } from '../../api/client';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { DateInput } from '../../shared/DateInput';
import { describeError, ErrorCode } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { formatLocalTimestamp } from '../../shared/time';
import { useHeightTransition } from '../../shared/useHeightTransition';
import type {
  MemoryContext,
  MemoryDetail as MemoryDetailData,
  MemoryEmotion,
  MessageContextResponse,
} from '../../types';
import './topics.css';

const DATE_HINT = 'YYYY, YYYY-MM or YYYY-MM-DD';
type ContextKey = 'event_time' | 'valid_from' | 'valid_to' | 'location';
type EmotionKey = 'event' | 'recollection' | 'unspecified';
const CONTEXT_FIELDS: { key: ContextKey; label: string; hint?: string; date?: boolean }[] = [
  { key: 'event_time', label: 'Event date', hint: DATE_HINT, date: true },
  { key: 'valid_from', label: 'Valid from', hint: DATE_HINT, date: true },
  { key: 'valid_to', label: 'Valid to', hint: DATE_HINT, date: true },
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

function contextSummary(context: MemoryContext | null, t: (text: string) => string): string {
  return contextRows(context).map((row) => `${t(row.label)}: ${row.value}`).join(' · ');
}

/** 确认前展示本次写入会改动的内容：清空的值明确标出。 */
function patchRows(patch: MemoryContext, t: (text: string) => string): { label: string; value: string }[] {
  const rows: { label: string; value: string }[] = [];
  for (const { key, label } of CONTEXT_FIELDS) {
    if (key in patch) rows.push({ label: t(label), value: patch[key] || t('Cleared') });
  }
  for (const { key, label } of EMOTION_FIELDS) {
    if (patch.emotion && key in patch.emotion) rows.push({ label: t(label), value: patch.emotion[key] || t('Cleared') });
  }
  return rows;
}

function statusLabel(status: string, t: (text: string) => string): string {
  return status === 'deprecated' ? t('Deprecated') : t('Active');
}

function localTime(value: string | null | undefined): string {
  if (!value) return '';
  try { return formatLocalTimestamp(value); }
  catch { return value; }
}

function ContextEditor({ id, detail, busy, refreshing, conflict, onCancel, onSave }: {
  id: string;
  detail: MemoryDetailData;
  busy: boolean;
  refreshing: boolean;
  conflict: boolean;
  onCancel: () => void;
  onSave: (patch: MemoryContext) => Promise<boolean>;
}) {
  const t = useT();
  const fieldPrefix = useId();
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
    <div id={id} className="memory-editor memory-context-editor" onKeyDown={handleKeyDown}>
      {conflict && (
        <section className="memory-conflict">
          {refreshing ? <p role="status">{t('Loading the latest version…')}</p> : <>
            <p role="alert">
              {t('This memory changed while you were editing.')}{' '}
              {t('Compare your draft with revision {revision} before saving.', { revision: detail.revision })}
            </p>
            <strong>{t('Latest saved text')}</strong>
            <p>{detail.text}</p>
            <strong>{t('Latest saved context')}</strong>
            {latest.length
              ? <ul>{latest.map((row) => <li key={row.label}>{t(row.label)}: {row.value}</li>)}</ul>
              : <p>{t('No context is saved.')}</p>}
          </>}
        </section>
      )}
      <div className="memory-context-grid">
        {CONTEXT_FIELDS.map(({ key, label, hint, date }) => {
          const fieldId = `${fieldPrefix}-${key}`;
          if (date) {
            return (
              <div key={key} className="memory-context-field">
                <label htmlFor={fieldId}>{t(label)}</label>
                <DateInput
                  id={fieldId}
                  value={draft[key]}
                  placeholder={hint ? t(hint) : undefined}
                  readOnly={confirm || busy}
                  allowPartialMonth
                  onChange={(next) => setDraft((value) => ({ ...value, [key]: next }))}
                />
              </div>
            );
          }
          return (
            <label key={key}>
              {t(label)}
              <input
                value={draft[key]}
                placeholder={hint ? t(hint) : undefined}
                readOnly={confirm || busy}
                onChange={(event) => setDraft((value) => ({ ...value, [key]: event.target.value }))}
              />
            </label>
          );
        })}
        {EMOTION_FIELDS.map(({ key, label }) => (
          <label key={key}>
            {t(label)}
            <input
              value={draft[key]}
              readOnly={confirm || busy}
              onChange={(event) => setDraft((value) => ({ ...value, [key]: event.target.value }))}
            />
          </label>
        ))}
      </div>
      <div className="memory-editor-actions">
        <button type="button" disabled={busy} onClick={onCancel}>{t('Cancel')}</button>
        <span className="confirm-anchor">
          <button
            type="button"
            disabled={busy || refreshing || !patch}
            aria-expanded={confirm}
            onClick={() => setConfirm((open) => !open)}
          >
            {t('Save')}
          </button>
          <ConfirmPopover
            open={confirm}
            onDismiss={() => setConfirm(false)}
            busy={busy}
            placement="bottom"
            align="start"
            role="group"
            ariaLabel={t('Confirm save')}
          >
            <p>{t('Save this context change to the existing memory?')}</p>
            {patch && <ul>{patchRows(patch, t).map((row) => <li key={row.label}>{row.label}: {row.value}</li>)}</ul>}
            <div className="confirm-popover-actions">
              <button type="button" autoFocus disabled={busy} onClick={() => setConfirm(false)}>{t('Back')}</button>
              <button type="button" className="is-primary" disabled={busy} onClick={() => void save()}>
                {busy ? t('Saving…') : t('Confirm save')}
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
  onOpenSource?: (
    sessionId: string,
    messageId: string,
    options?: { archived?: boolean; title?: string },
  ) => void;
}) {
  const t = useT();
  const [activeId, setActiveId] = useState(id);
  // 用 ref 同步记录当前节点：请求返回后据此判断回执是否仍属于正在查看的记忆。
  const activeIdRef = useRef(id);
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
  const sectionRef = useRef<HTMLElement>(null);
  useHeightTransition(
    sectionRef,
    `${Boolean(detail)}-${editing}-${sourceOpen}-${Boolean(sourceContext)}-${Boolean(loadError)}`,
    { expandMs: 210, collapseMs: 175 },
  );

  function showNode(nodeId: string) {
    activeIdRef.current = nodeId;
    setActiveId(nodeId);
  }

  useEffect(() => {
    activeIdRef.current = id;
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
    api.messageContext(sourceSessionId, sourceMessageId, controller.signal, true).then(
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
    const targetId = detail.id;
    const targetRevision = detail.revision;
    setBusy(true);
    setActionError('');
    setNotice('');
    setConflict(false);
    try {
      const saved = await api.editMemoryContext(targetId, patch, targetRevision);
      // 已切换到其他节点或新响应已到达：过期回执不覆盖当前详情状态。
      if (activeIdRef.current !== targetId) return false;
      setDetail((current) => (
        current && current.id === targetId
          ? { ...current, revision: saved.revision, context: saved.context }
          : current
      ));
      setEditing(false);
      setNotice(t('Context saved.'));
      // 版本历史与演进链不在写入回执里，保留当前内容静默补读一次。
      setAttempt((value) => value + 1);
      return true;
    } catch (err) {
      if (activeIdRef.current !== targetId) return false;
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
    const targetId = detail.id;
    const targetRevision = detail.revision;
    setBusy(true);
    setActionError('');
    setNotice('');
    try {
      const retired = await api.deprecateMemory(targetId, targetRevision);
      if (activeIdRef.current === targetId) {
        setDetail((current) => (
          current && current.id === targetId
            ? { ...current, revision: retired.revision, status: retired.status }
            : current
        ));
        setConfirmDeprecate(false);
        setEditing(false);
        setNotice(t('Memory deprecated.'));
        setAttempt((value) => value + 1);
      }
      // 无论界面当前查看哪个节点，目标记忆已经弃用，通知列表刷新。
      onDeprecated();
    } catch (err) {
      if (activeIdRef.current !== targetId) return;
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
      <section ref={sectionRef} className="memory-detail" id={domId} aria-label={t('Memory details')}>
        {loadError
          ? <p role="alert">{t('Couldn’t load the details.')} {loadError} <button type="button" onClick={() => setAttempt((value) => value + 1)}>{t('Retry')}</button></p>
          : <p role="status">{t('Loading details…')}</p>}
      </section>
    );
  }

  const deprecated = detail.status === 'deprecated';
  // 节点已切换但新详情尚未到达时，锁定旧详情上的编辑与写操作。
  const locked = loading || detail.id !== activeId;
  const contextEditorId = `${domId}-context-editor`;
  return (
    <section ref={sectionRef} className="memory-detail" id={domId} aria-label={t('Memory details')}>
      {loading && <p className="memory-detail-status" role="status">{t('Refreshing…')}</p>}
      {loadError && (
        <p role="alert">
          {t('Couldn’t refresh the details.')} {loadError}
          <button type="button" onClick={() => setAttempt((value) => value + 1)}>{t('Retry')}</button>
        </p>
      )}
      <dl className="memory-detail-meta">
        <div><dt>{t('Status')}</dt><dd>{statusLabel(detail.status, t)}</dd></div>
        <div><dt>{t('Revision')}</dt><dd>{detail.revision}</dd></div>
        <div><dt>{t('Recorded')}</dt><dd>{localTime(detail.timestamp)}</dd></div>
        <div><dt>{t('Topic')}</dt><dd>{detail.topic_title || detail.topic}</dd></div>
        {contextRows(detail.context).map((row) => (
          <div key={row.label}><dt>{t(row.label)}</dt><dd>{row.value}</dd></div>
        ))}
        {detail.source && (
          <div>
            <dt>{t('Source')}</dt>
            <dd className="memory-source-actions">
              <button
                type="button"
                aria-expanded={sourceOpen}
                onClick={() => setSourceOpen((open) => !open)}
              >
                {sourceOpen ? t('Hide source message') : t('View source message')}
              </button>
              {onOpenSource && (
                <button
                  type="button"
                  onClick={() => onOpenSource(
                    detail.source!.session_id,
                    detail.source!.message_id,
                    sourceContext
                      ? {
                          ...(sourceContext.archived !== undefined ? { archived: sourceContext.archived } : {}),
                          ...(sourceContext.title ? { title: sourceContext.title } : {}),
                        }
                      : undefined,
                  )}
                >
                  {t('Open in chat')}
                </button>
              )}
            </dd>
          </div>
        )}
        {detail.supersedes && <div><dt>{t('Supersedes')}</dt><dd>{detail.supersedes}</dd></div>}
      </dl>
      {sourceOpen && detail.source && (
        <div className="memory-detail-block">
          <h3>
            {sourceContext?.title || t('Source message')}
            {sourceContext?.archived && <span className="memory-archived-badge"> {t('Archived')}</span>}
          </h3>
          {sourceLoading ? (
            <p className="memory-detail-status" role="status">{t('Loading source message…')}</p>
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
          {t('Viewing linked memory {id}.', { id: activeId })}{' '}
          <button type="button" disabled={locked} onClick={() => showNode(id)}>{t('Back to selected')}</button>
        </p>
      )}
      {/* 仅存在多次修订时才展示版本历史；未修订过的单版本内容已在上方完整展示，避免重复。 */}
      {detail.versions.length > 1 && (
        <div className="memory-detail-block">
          <h3>{t('Version history')}</h3>
          <ol className="memory-detail-list">
            {detail.versions.map((version) => (
              <li key={version.commit_id}>
                <p className="memory-detail-caption">
                  {t('Revision {revision}', { revision: version.revision })} · {statusLabel(version.status, t)} · {localTime(version.changed_at)}
                </p>
                <p>{version.text}</p>
                {contextSummary(version.context, t) && (
                  <p className="memory-detail-caption">{contextSummary(version.context, t)}</p>
                )}
              </li>
            ))}
          </ol>
        </div>
      )}
      {detail.chain.length > 1 && (
        <div className="memory-detail-block">
          <h3>{t('Evolution')}</h3>
          <ol className="memory-detail-list">
            {detail.chain.map((node) => (
              <li key={node.id} aria-current={node.current ? 'true' : undefined}>
                <p className="memory-detail-caption">
                  {node.current ? t('This memory') : statusLabel(node.status, t)} · {localTime(node.timestamp)}
                  {!node.current && (
                    <>
                      {' · '}
                      <button type="button" disabled={locked} onClick={() => showNode(node.id)}>{t('Inspect')}</button>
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
        ? <p className="memory-detail-status">{t('This memory is deprecated and is no longer recalled.')}</p>
        : (
          <div className="memory-detail-actions">
            <button
              type="button"
              aria-expanded={editing}
              aria-controls={editing ? contextEditorId : undefined}
              disabled={busy || locked}
              onClick={() => {
                setActionError('');
                setConflict(false);
                setEditing((open) => !open);
              }}
            >
              {editing ? t('Close context editor') : t('Edit context')}
            </button>
            <span className="confirm-anchor">
              <button
                type="button"
                disabled={busy || locked}
                aria-expanded={confirmDeprecate}
                onClick={() => setConfirmDeprecate((open) => !open)}
              >
                {t('Deprecate')}
              </button>
              <ConfirmPopover
                open={confirmDeprecate}
                onDismiss={() => setConfirmDeprecate(false)}
                busy={busy}
                placement="bottom"
                align="end"
                role="group"
                ariaLabel={t('Confirm deprecate')}
              >
                <p>{t('Deprecate this memory? It will no longer be recalled in chats or searches.')}</p>
                <div className="confirm-popover-actions">
                  <button type="button" autoFocus disabled={busy} onClick={() => setConfirmDeprecate(false)}>{t('Back')}</button>
                  <button type="button" className="is-danger" disabled={busy} onClick={() => void deprecate()}>
                    {busy ? t('Deprecating…') : t('Confirm deprecate')}
                  </button>
                </div>
              </ConfirmPopover>
            </span>
          </div>
        )}
      {editing && !deprecated && detail.id === activeId && (
        <ContextEditor
          key={detail.id}
          id={contextEditorId}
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
