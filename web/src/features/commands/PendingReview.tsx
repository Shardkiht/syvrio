import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { createContext, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type RefObject } from 'react';
import { topicLabels, type PendingAction, type ReviewPanel } from './commands';
import { CommandDialog, DocumentNavigation } from './CommandUI';
import { SearchIcon } from '../../shared/Icons';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { SurfacePresence } from '../../shared/SurfacePresence';
import { api } from '../../api/client';
import type { SourceVersion, TopicDirectoryItem } from '../../types';
import { usePanelRead } from './usePanelRead';
import { formatLocalTimestamp } from '../../shared/time';
import { hasTextSelection } from '../../shared/selection';
import { PanelCloseButton } from '../../shared/PanelButtons';
import { TabBar } from '../../shared/TabBar';
import { MaintenanceReview } from './MaintenanceReview';
import { InferenceReview } from './documentTabs';
import './review-stream.css';

export type InboxTab = 'facts' | 'inferences' | 'suggestions';

const INBOX_TABS = [
  { key: 'facts', label: 'Facts' },
  { key: 'inferences', label: 'Inferences' },
  { key: 'suggestions', label: 'Suggestions' },
] as const;

const PAGE_SIZE = 60;
/** 卡片收起动画时长，与 review-stream.css 中的过渡保持一致。 */
const COLLAPSE_MS = 240;

const INFERENCE_FILTERS_ALL = [
  ['hypothesis', 'Pending'], ['confirmed', 'Confirmed'], ['deprecated', 'Deprecated'],
] as const;
const INFERENCE_FILTERS_DOCUMENTS = [
  ['confirmed', 'Confirmed'], ['deprecated', 'Deprecated'],
] as const;

type StreamRow = ReviewPanel['rows'][number];

function rowTime(row: StreamRow): { label: string; value: string } | null {
  const value = row.updated_at ?? row.created_at;
  if (!value) return null;
  try {
    return { label: formatLocalTimestamp(value), value };
  } catch {
    return null;
  }
}

function rowStatus(status?: string): string | null {
  if (status === 'hypothesis') return 'Pending';
  if (status === 'confirmed') return 'Confirmed';
  if (status === 'deprecated') return 'Deprecated';
  return null;
}

function isReviewable(row: StreamRow, pending: boolean): boolean {
  return pending || row.status === 'hypothesis' || row.status === 'confirmed';
}

function EvidenceDetails({ id }: { id: string }) {
  const t = useT();
  const { value: result, error, retry } = usePanelRead(
    undefined, signal => api.pendingEvidence(id, signal), true, id,
  );
  if (error) return <div className="review-load-error"><span role="alert">{error}</span>
    <button type="button" onClick={retry}>{t('Retry')}</button></div>;
  if (!result) return <p className="pending-meta" role="status">{t('Loading evidence…')}</p>;
  const { source, related } = result;
  return <>
    {source ? <>
      <div className="pending-meta">{source.title}{source.archived && ` · ${t('Archived')}`}
        {source.at && <> · <time dateTime={source.at}>{formatLocalTimestamp(source.at)}</time></>}</div>
      <blockquote>{source.content || t('This message contains no text.')}</blockquote>
    </> : <p className="pending-meta">{result.state === 'unrecorded'
      ? t('No original message was recorded.') : t('The original message is unavailable.')}</p>}
    {related.length > 0 && <><strong>{t('Related memories')}</strong><ul>
      {related.map(item => <li key={item.id}>{item.text ?? t('Memory unavailable ({id})', { id: item.id })}</li>)}
    </ul></>}
  </>;
}

function SourceFact({ value }: { value: SourceVersion }) {
  const t = useT();
  return <div className="source-fact">
    <small>{value.topic} · {t(value.status)} · v{value.commit}</small>
    <p>{value.text}</p>
    {value.context && <details><summary>{t('Context')}</summary><pre>{JSON.stringify(value.context, null, 2)}</pre></details>}
  </div>;
}

function SourceComparison({ id }: { id: string }) {
  const t = useT();
  const { value, error, retry } = usePanelRead(
    undefined, signal => api.inferenceSources(id, signal), true, id,
  );
  if (error) return <div role="alert">{error} <button type="button" onClick={retry}>{t('Retry')}</button></div>;
  if (!value) return <p role="status">{t('Loading sources…')}</p>;
  if (!value.sources.length) return <p>{t('No sources recorded.')}</p>;
  return <ul className="inference-sources">{value.sources.map(source => {
    const unchanged = source.cited && source.current && source.cited.commit === source.current.commit;
    return <li key={source.id}>
      <small>{source.id}</small>
      {unchanged && source.current ? <><strong>{t('Unchanged source')}</strong><SourceFact value={source.current} /></>
        : <div className="source-comparison">
          <section><strong>{t('When cited')}</strong>{source.cited ? <SourceFact value={source.cited} />
            : <p>{source.cited_commit == null ? t('Version was not recorded.') : t('Cited version unavailable.')}</p>}</section>
          <section><strong>{t('Current')}</strong>{source.current ? <SourceFact value={source.current} />
            : <p>{t('Current memory unavailable.')}</p>}</section>
        </div>}
    </li>;
  })}</ul>;
}

/** 单列流式审阅卡片：主题标签 + 时间/状态 + 完整正文 + 紧凑底部操作栏（左来源/右动作）+ 可折叠证据。 */
function ReviewCard({
  row, pending, topicTitle, editing, draft, action, busy, error, leaving,
  onStartEdit, onDraftChange, onCancelEdit, onToggleAction, onConfirm, onApprove,
  editorRef, confirmRef,
}: {
  row: StreamRow;
  pending: boolean;
  topicTitle: string;
  editing: boolean;
  draft: string | null;
  action: PendingAction | null;
  busy: boolean;
  error: string;
  leaving: boolean;
  onStartEdit: () => void;
  onDraftChange: (next: string) => void;
  onCancelEdit: () => void;
  onToggleAction: (kind: PendingAction | null) => void;
  onConfirm: () => void;
  onApprove: () => void;
  editorRef: RefObject<HTMLTextAreaElement>;
  confirmRef: RefObject<HTMLButtonElement>;
}) {
  const t = useT();
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const time = rowTime(row);
  const status = rowStatus(row.status);
  const unchanged = pending && action === 'edit' && draft?.trim() === row.text.trim();
  const locked = busy || leaving;
  return (
    <div className="review-card-slot" data-card-id={row.id} data-leaving={leaving || undefined}>
      <div className="review-card-clip">
        <article className="review-card">
          <header className="review-card-head">
            <span className="review-card-topic">{topicTitle}</span>
            <span className="review-card-meta">
              {status && <span className="review-card-status" data-status={row.status}>{t(status)}</span>}
              {time && <time dateTime={time.value}>{time.label}</time>}
            </span>
          </header>
          {row.question && <p className="pending-meta review-card-question">{row.question}</p>}
          {editing ? (
            <div className="pending-text-field" data-editing>
              <p className="pending-text" aria-hidden>{draft ?? row.text}</p>
              <textarea aria-label={pending ? t('Edit candidate') : t('Edit inference')} ref={editorRef} rows={1}
                value={draft ?? ''} readOnly={busy || action !== null}
                onChange={event => onDraftChange(event.target.value)} />
            </div>
          ) : (
            <div
              role="button"
              tabIndex={leaving ? -1 : 0}
              className="review-card-body"
              data-row-id={row.id}
              aria-label={t('Edit')}
              aria-disabled={leaving || undefined}
              onClick={() => { if (!hasTextSelection()) onStartEdit(); }}
              onKeyDown={(event) => {
                if (event.key !== 'Enter' && event.key !== ' ') return;
                event.preventDefault();
                onStartEdit();
              }}
            >
              <div className="pending-text-field">
                <p className="pending-text">{row.text}</p>
              </div>
            </div>
          )}
          {error && <p className="provider-error" role="alert">{error}</p>}
          <footer className="review-card-footer">
            <button type="button" className="review-evidence-toggle" aria-expanded={evidenceOpen}
              onClick={() => setEvidenceOpen(value => !value)}>
              {pending ? t('View source') : t('Compare evidence')}
            </button>
            {isReviewable(row, pending) && (
              <div className="confirm-actions review-card-actions">
                {editing ? (
                  <>
                    <button type="button" disabled={locked} onClick={onCancelEdit}>{t('Cancel edit')}</button>
                    <span className="confirm-anchor">
                      <button type="button" className="confirm-ok" disabled={locked || !draft?.trim()}
                        aria-expanded={action === 'edit'}
                        onClick={() => onToggleAction('edit')}>
                        {pending ? t('Save and approve') : t('Save correction')}
                      </button>
                      <ConfirmPopover
                        open={action === 'edit'}
                        onDismiss={() => onToggleAction(null)}
                        busy={busy}
                        placement="bottom"
                        align="end"
                        role="group"
                        ariaLabel={t('Confirm save')}
                      >
                        <div role="status">
                          {unchanged ? t('No changes. Save the original text to memory?')
                            : pending ? t('Save this candidate to memory?')
                            : t('Save the correction as a confirmed inference?')}
                        </div>
                        <div className="confirm-popover-actions">
                          <button type="button" disabled={busy} ref={unchanged ? confirmRef : undefined}
                            onClick={() => onToggleAction(null)}>{t('Back')}</button>
                          <button type="button" className="is-primary" disabled={busy} ref={unchanged ? undefined : confirmRef}
                            onClick={onConfirm}>{busy ? t('Working…') : unchanged ? t('Save unchanged') : t('Confirm')}</button>
                        </div>
                      </ConfirmPopover>
                    </span>
                  </>
                ) : (
                  <>
                    <span className="confirm-anchor">
                      <button type="button" disabled={locked} aria-expanded={action === 'reject'}
                        onClick={() => onToggleAction('reject')}>{t('Reject')}</button>
                      <ConfirmPopover
                        open={action === 'reject'}
                        onDismiss={() => onToggleAction(null)}
                        busy={busy}
                        placement="bottom"
                        align="end"
                        ariaLabel={t('Confirm reject')}
                      >
                        <div role="status">{t('Reject this item?')}</div>
                        <div className="confirm-popover-actions">
                          <button type="button" disabled={busy} ref={confirmRef} onClick={() => onToggleAction(null)}>{t('Back')}</button>
                          <button type="button" className="is-danger" disabled={busy}
                            onClick={onConfirm}>{busy ? t('Working…') : t('Confirm')}</button>
                        </div>
                      </ConfirmPopover>
                    </span>
                    {pending ? (
                      <button type="button" className="confirm-ok" disabled={locked} onClick={onApprove}>{t('Approve')}</button>
                    ) : row.status === 'hypothesis' ? (
                      <span className="confirm-anchor">
                        <button type="button" className="confirm-ok" disabled={locked} aria-expanded={action === 'approve'}
                          onClick={() => onToggleAction('approve')}>{t('Confirm inference')}</button>
                        <ConfirmPopover
                          open={action === 'approve'}
                          onDismiss={() => onToggleAction(null)}
                          busy={busy}
                          placement="bottom"
                          align="end"
                          ariaLabel={t('Confirm approve')}
                        >
                          <div role="status">{t('Confirm this inference?')}</div>
                          <div className="confirm-popover-actions">
                            <button type="button" disabled={busy} ref={confirmRef} onClick={() => onToggleAction(null)}>{t('Back')}</button>
                            <button type="button" className="is-primary" disabled={busy}
                              onClick={onConfirm}>{busy ? t('Working…') : t('Confirm')}</button>
                          </div>
                        </ConfirmPopover>
                      </span>
                    ) : null}
                  </>
                )}
              </div>
            )}
          </footer>
          <SurfacePresence>
            {evidenceOpen ? (
              <div key="evidence" className="review-evidence review-evidence-collapse">
                <div className="review-evidence-clip">
                  <div className="review-evidence-inner">
                    {pending ? <EvidenceDetails id={row.id} /> : <SourceComparison id={row.id} />}
                  </div>
                </div>
              </div>
            ) : null}
          </SurfacePresence>
        </article>
      </div>
    </div>
  );
}

/** 内嵌审核区把自身的处理中状态上报给外层 Inbox，避免外层关闭按钮或 Escape 绕过忙态。 */
const ReviewBusyContext = createContext<((busy: boolean) => void) | null>(null);

export function PendingReview({
  panel,
  onRetry,
  onResolve,
  onRemove,
  onClose,
  onBack,
  embedded = false,
  initialTab = 'facts',
  inferenceScope = 'all',
  serverPaginated = false,
  hasMore = false,
  loadingMore = false,
  onLoadMore,
  query: controlledQuery,
  onQueryChange,
  filterIndex: controlledFilter,
  onFilterChange,
  topicOptions = [],
  topic = '',
  onTopicChange,
  keepsEdited = false,
  keyHandler,
  onEditingChange,
}: {
  panel: ReviewPanel;
  onRetry: () => void;
  onResolve: (action: PendingAction, id: string, text?: string) => Promise<void>;
  /** 卡片收起动画结束后通知外层移除该行。 */
  onRemove?: (id: string) => void;
  onClose: () => void;
  onBack?: () => void;
  /** 页签内嵌：只渲染内容，不弹层，也不显示返回与关闭按钮。 */
  embedded?: boolean;
  /** Inbox 模式下默认打开的页签。 */
  initialTab?: InboxTab;
  /** Inferences 视图作用域：Documents 仅展示已确认/历史，Inbox 仅展示待审。 */
  inferenceScope?: 'documents' | 'inbox' | 'all';
  /** 后端游标分页模式：由外层按需分页加载与搜索，不在前端全量过滤。 */
  serverPaginated?: boolean;
  hasMore?: boolean;
  loadingMore?: boolean;
  onLoadMore?: () => void;
  query?: string;
  onQueryChange?: (next: string) => void;
  filterIndex?: number;
  onFilterChange?: (next: number) => void;
  /** 主题筛选项与当前选中值；两者齐备时才显示筛选器。 */
  topicOptions?: TopicDirectoryItem[];
  topic?: string;
  onTopicChange?: (next: string) => void;
  /** 编辑后保留该行（Documents 中已确认推断的修正）。 */
  keepsEdited?: boolean;
  /** 供外层窗口转发键盘事件：焦点停在窗口上时也能操作内嵌的审核区。 */
  keyHandler?: { current: ((event: KeyboardEvent<HTMLDivElement>) => void) | null };
  onEditingChange?: (editing: boolean) => void;
}) {
  const t = useT();
  const [editingId, setEditingId] = useState<string | null>(panel.edit?.id ?? null);
  const [draft, setDraft] = useState<string | null>(() => panel.edit
    ? panel.edit.text ?? panel.rows.find(row => row.id === panel.edit?.id)?.text ?? null : null);
  const [action, setAction] = useState<{ id: string; kind: PendingAction } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{ id: string; message: string } | null>(null);
  const [leaving, setLeaving] = useState<string[]>([]);
  const [dismissed, setDismissed] = useState<string[]>([]);
  const [localFilter, setLocalFilter] = useState(0);
  const [inboxTab, setInboxTab] = useState<InboxTab>(initialTab);
  const [localQuery, setLocalQuery] = useState('');
  const [visibleLimit, setVisibleLimit] = useState(PAGE_SIZE);
  const [inferencesEditing, setInferencesEditing] = useState(false);
  const [tabHint, setTabHint] = useState('');
  const stream = useRef<HTMLDivElement>(null);
  const editor = useRef<HTMLTextAreaElement>(null);
  const confirm = useRef<HTMLButtonElement>(null);
  const childKeyHandler = useRef<((event: KeyboardEvent<HTMLDivElement>) => void) | null>(null);
  const onRemoveRef = useRef(onRemove);
  useEffect(() => { onRemoveRef.current = onRemove; }, [onRemove]);
  const [inferencesBusy, setInferencesBusy] = useState(false);
  const reportBusy = useContext(ReviewBusyContext);
  useEffect(() => { reportBusy?.(busy); }, [busy, reportBusy]);
  useEffect(() => () => { reportBusy?.(false); }, [reportBusy]);

  const pending = panel.kind === 'pending';
  const inboxMode = pending && !embedded;
  const filter = controlledFilter ?? localFilter;
  const query = controlledQuery ?? localQuery;
  const setQuery = (next: string) => {
    if (onQueryChange) onQueryChange(next);
    else setLocalQuery(next);
  };
  const inferenceFilters = inferenceScope === 'documents' ? INFERENCE_FILTERS_DOCUMENTS : INFERENCE_FILTERS_ALL;
  const needle = query.trim().toLowerCase();
  const scopedRows = serverPaginated
    ? panel.rows
    : pending
      ? panel.rows
      : inferenceScope === 'inbox'
        ? panel.rows.filter(row => row.status === 'hypothesis')
        : inferenceScope === 'documents'
          ? panel.rows.filter(row => row.status === 'confirmed' || row.status === 'deprecated')
          : panel.rows;
  const rows = serverPaginated
    ? panel.rows
    : scopedRows.filter(row =>
      (pending || inferenceScope === 'inbox' || row.status === inferenceFilters[filter]?.[0])
      && (!needle || [row.text, row.topic, row.id, row.question].some(value => value?.toLowerCase().includes(needle))));
  const visibleRows = serverPaginated
    ? rows
    : rows.length > visibleLimit ? rows.slice(0, visibleLimit) : rows;
  const cards = visibleRows.filter(row => !dismissed.includes(row.id));
  const remainingCount = serverPaginated
    ? Math.max(0, panel.count - rows.length)
    : rows.length - visibleRows.length;
  const topicTitles = useMemo(
    () => new Map(topicOptions.map(item => [item.topic, topicLabels(item.topic, item.title).title])),
    [topicOptions],
  );

  const activeEditing = inboxMode ? (inboxTab === 'inferences' ? inferencesEditing : editingId !== null) : editingId !== null;
  const closeLocked = busy || activeEditing || inferencesBusy || action !== null;
  const requestClose = () => {
    if (!closeLocked) onClose();
  };
  useEffect(() => { setInboxTab(initialTab); }, [initialTab]);
  useEffect(() => { onEditingChange?.(editingId !== null); }, [editingId, onEditingChange]);
  useEffect(() => () => { onEditingChange?.(false); }, [onEditingChange]);
  useEffect(() => {
    if (!activeEditing) setTabHint('');
  }, [activeEditing]);
  useEffect(() => { setVisibleLimit(PAGE_SIZE); }, [query, filter, topic, panel.kind, inferenceScope]);
  // 打开二次确认时聚焦取消/返回按钮（编辑确认内容有改动时聚焦确认）。
  useEffect(() => { if (action) confirm.current?.focus(); }, [action]);
  useEffect(() => { if (!action && editingId) editor.current?.focus({ preventScroll: true }); }, [action, editingId]);
  // 已从外层消失的条目不再需要本地隐藏记录，避免同一条目再次出现时被误隐藏。
  useEffect(() => {
    setDismissed(current => {
      if (!current.length) return current;
      const present = new Set(panel.rows.map(row => row.id));
      const next = current.filter(id => present.has(id));
      return next.length === current.length ? current : next;
    });
  }, [panel.rows]);
  // 处理完成的卡片先平滑收起，再通知外层移除；焦点跟随到相邻卡片，不清空状态也不跳回顶部。
  useEffect(() => {
    if (!leaving.length) return;
    const reduced = !window.matchMedia?.('(prefers-reduced-motion: no-preference)').matches;
    const timer = window.setTimeout(() => {
      const slots = Array.from(stream.current?.querySelectorAll<HTMLElement>('[data-card-id]') ?? []);
      for (const id of leaving) {
        const slot = slots.find(item => item.dataset.cardId === id);
        const focusInside = Boolean(slot && document.activeElement && slot.contains(document.activeElement));
        const next = slot?.nextElementSibling?.querySelector<HTMLElement>('.review-card-body')
          ?? slot?.previousElementSibling?.querySelector<HTMLElement>('.review-card-body') ?? null;
        if (next && (focusInside || document.activeElement === document.body)) next.focus({ preventScroll: true });
      }
      setLeaving([]);
      setDismissed(current => [...current, ...leaving]);
      for (const id of leaving) onRemoveRef.current?.(id);
    }, reduced ? 0 : COLLAPSE_MS);
    return () => window.clearTimeout(timer);
  }, [leaving]);

  const chooseFilter = (index: number) => {
    if (onFilterChange) onFilterChange(index);
    else setLocalFilter(index);
    setError(null);
  };

  function startEdit(row: StreamRow) {
    if (busy || leaving.includes(row.id) || dismissed.includes(row.id)) return;
    setAction(null);
    setError(null);
    setEditingId(row.id);
    setDraft(row.text);
  }

  function toggleAction(id: string, kind: PendingAction | null) {
    setError(null);
    setAction(current => {
      if (kind === null) return current?.id === id ? null : current;
      return current?.id === id && current.kind === kind ? null : { id, kind };
    });
  }

  async function resolve(id: string, kind: PendingAction) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await onResolve(kind, id, kind === 'edit' ? draft?.trim() : undefined);
      setAction(null);
      if (editingId === id) {
        setEditingId(null);
        setDraft(null);
      }
      if (!(kind === 'edit' && keepsEdited)) {
        setLeaving(current => (current.includes(id) ? current : [...current, id]));
      }
    } catch (failure) {
      setError({ id, message: describeError(failure) });
    } finally {
      setBusy(false);
    }
  }

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (inboxMode && inboxTab !== 'facts') {
      if (inboxTab === 'inferences') {
        childKeyHandler.current?.(event);
        if (event.defaultPrevented) return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        requestClose();
      }
      return;
    }
    if (event.key === 'Escape') {
      if (embedded) {
        if (busy) {
          event.preventDefault();
          event.stopPropagation();
          return;
        }
        // 页签内不关闭 Documents：逐级收起进行中的确认或编辑，其余交给外层窗口。
        if (action === null && editingId === null) return;
        event.preventDefault();
        event.stopPropagation();
        setError(null);
        if (action) setAction(null);
        else {
          setEditingId(null);
          setDraft(null);
        }
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      if (busy) return;
      setError(null);
      if (action) {
        setAction(null);
      } else if (editingId !== null) {
        setEditingId(null);
        setDraft(null);
      } else {
        onClose();
      }
      return;
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's' && editingId !== null) {
      event.preventDefault();
      if (!busy && !action && draft?.trim()) setAction({ id: editingId, kind: 'edit' });
      return;
    }
    if (busy || editingId !== null || action !== null || event.target instanceof HTMLInputElement
      || event.target instanceof HTMLTextAreaElement || event.target instanceof HTMLSelectElement
      || event.ctrlKey || event.metaKey || event.altKey) return;
    if (!pending && inferenceScope !== 'inbox' && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
      event.preventDefault();
      const step = event.key === 'ArrowLeft' ? -1 : 1;
      chooseFilter((filter + step + inferenceFilters.length) % inferenceFilters.length);
      return;
    }
    if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
      const bodies = Array.from(stream.current?.querySelectorAll<HTMLElement>('.review-card-body') ?? []);
      if (!bodies.length) return;
      event.preventDefault();
      const current = bodies.indexOf(document.activeElement as HTMLElement);
      const next = current < 0
        ? (event.key === 'ArrowDown' ? 0 : bodies.length - 1)
        : (current + (event.key === 'ArrowDown' ? 1 : -1) + bodies.length) % bodies.length;
      bodies[next].focus();
      return;
    }
    const focusedId = (document.activeElement as HTMLElement | null)?.dataset.rowId;
    const row = focusedId ? rows.find(item => item.id === focusedId) : undefined;
    if (!row || !isReviewable(row, pending)) return;
    const key = event.key.toLowerCase();
    if (key === 'e') {
      event.preventDefault();
      startEdit(row);
    } else if (key === 'c' || key === 'r') {
      if (leaving.includes(row.id) || dismissed.includes(row.id)) return;
      if (key === 'c' && !pending && row.status !== 'hypothesis') return;
      event.preventDefault();
      // 新候选的通过属于新增记忆，单次操作直接生效；推断确认与拒绝仍需二次确认。
      if (key === 'c' && pending) void resolve(row.id, 'approve');
      else setAction({ id: row.id, kind: key === 'c' ? 'approve' : 'reject' });
    }
  };

  useEffect(() => {
    if (!keyHandler) return;
    keyHandler.current = onKeyDown;
    return () => { keyHandler.current = null; };
  });

  const visibleCount = serverPaginated || pending ? panel.count : scopedRows.length;
  const inboxBusy = busy || editingId !== null || action !== null;
  const showControls = serverPaginated || scopedRows.length > 0;
  const showBody = scopedRows.length > 0 || (serverPaginated && (panel.loading || !panel.loadError));
  const canLoadMore = serverPaginated ? hasMore : remainingCount > 0;

  useLayoutEffect(() => {
    if (panel.loading && stream.current) stream.current.scrollTop = 0;
  }, [panel.loading, panel.rows]);

  const factsBody = (
    <>
      {panel.loadError && (
        <div className="review-load-error">
          <span role="alert">{panel.loadError}</span>
          <button type="button" onClick={onRetry}>{t('Retry')}</button>
        </div>
      )}
      {showControls && (
        <div className="review-toolbar">
          {!pending && inferenceScope !== 'inbox' && (
            <div className="review-filters" role="group" aria-label={t('Inference status')}>
              {inferenceFilters.map(([key, label], index) => (
                <button type="button" key={key} aria-pressed={filter === index}
                  disabled={inboxBusy} onClick={() => chooseFilter(index)}>{t(label)}</button>
              ))}
            </div>
          )}
          <label className="review-search">
            <SearchIcon size={16} />
            <input type="search" value={query} aria-label={pending ? t('Search pending') : t('Search inferences')}
              placeholder={pending ? t('Search pending') : t('Search inferences')} disabled={inboxBusy}
              onChange={event => { setQuery(event.target.value); setError(null); }} />
          </label>
          {onTopicChange && topicOptions.length > 0 && (
            <select className="review-topic-filter" aria-label={pending ? t('Filter by topic') : t('Filter by type')} value={topic}
              disabled={inboxBusy}
              onChange={event => { setError(null); onTopicChange(event.target.value); }}>
              <option value="">{pending ? t('All topics') : t('All types')}</option>
              {topicOptions.map(item => (
                <option key={item.topic} value={item.topic}>{topicLabels(item.topic, item.title).title}</option>
              ))}
            </select>
          )}
        </div>
      )}
      {embedded && panel.loading && (
        <p className="pending-meta" role="status">{pending ? t('Loading candidates…') : t('Loading inferences…')}</p>
      )}
      {showBody && (
        <div
          className="review-stream"
          aria-label={pending ? t('Candidates') : t('Inferences')}
          role="group"
          ref={stream}
          onScroll={(event) => {
            if (!canLoadMore || loadingMore) return;
            const el = event.currentTarget;
            if (el.scrollHeight - el.scrollTop - el.clientHeight < 200) {
              if (serverPaginated) onLoadMore?.();
              else setVisibleLimit(current => current + PAGE_SIZE);
            }
          }}
        >
          {!cards.length && !panel.loading && (
            <p className="pending-meta">
              {needle || topic ? t('No matches.') : pending ? t('No pending candidates.') : t('No inferences match this status.')}
            </p>
          )}
          {cards.map((row) => (
            <ReviewCard
              key={row.id}
              row={row}
              pending={pending}
              topicTitle={topicTitles.get(row.topic) ?? row.topic}
              editing={editingId === row.id}
              draft={editingId === row.id ? draft : null}
              action={action?.id === row.id ? action.kind : null}
              busy={busy}
              error={error?.id === row.id ? error.message : ''}
              leaving={leaving.includes(row.id)}
              onStartEdit={() => startEdit(row)}
              onDraftChange={setDraft}
              onCancelEdit={() => { setAction(null); setEditingId(null); setDraft(null); }}
              onToggleAction={kind => toggleAction(row.id, kind)}
              onConfirm={() => { if (action) void resolve(row.id, action.kind); }}
              onApprove={() => { void resolve(row.id, 'approve'); }}
              editorRef={editor}
              confirmRef={confirm}
            />
          ))}
          {loadingMore && <p className="pending-meta pending-load-more" role="status">{t('Loading more…')}</p>}
          {!loadingMore && canLoadMore && (
            <button type="button" className="pending-load-more" disabled={inboxBusy}
              onClick={() => {
                if (serverPaginated) onLoadMore?.();
                else setVisibleLimit(current => current + PAGE_SIZE);
              }}>
              {remainingCount > 0 ? t('Load more ({count} remaining)', { count: remainingCount }) : t('Load more')}
            </button>
          )}
        </div>
      )}
    </>
  );

  const inboxTabs = INBOX_TABS.map((item) => ({ key: item.key, label: t(item.label) }));
  const closeAriaLabel = pending ? t('Close pending review') : t('Close inference review');

  const content = (
    <>
      {onBack && <DocumentNavigation onBack={onBack} onClose={requestClose}
        backDisabled={inboxBusy} closeDisabled={closeLocked} />}
      {!embedded && (
        <header className="pending-header">
          <div>
            <div className="confirm-title">
              {inboxMode ? t('Inbox') : onBack || embedded ? (inferenceScope === 'inbox' ? t('Pending inferences') : t('Inferences')) : t(panel.title)}
            </div>
            {(!inboxMode || inboxTab === 'facts') && (
              <div className="pending-meta" role="status">
                {panel.loading ? (pending ? t('Loading candidates…') : t('Loading inferences…'))
                  : panel.loadError && !panel.rows.length ? null : pending
                  ? (visibleCount === 0 ? t('No pending candidates') : t('{count} pending', { count: visibleCount }))
                  : (visibleCount === 0
                    ? (inferenceScope === 'inbox' ? t('No pending inferences') : t('No confirmed inferences'))
                    : (visibleCount === 1 ? t('1 inference') : t('{count} inferences', { count: visibleCount })))}
              </div>
            )}
          </div>
          {!onBack && !embedded && <PanelCloseButton aria-label={closeAriaLabel} disabled={closeLocked} onClick={requestClose} />}
        </header>
      )}
      {inboxMode && (
        <>
          <TabBar
            tabs={inboxTabs}
            active={inboxTab}
            onChange={(next) => {
              if (next === inboxTab) return;
              if (activeEditing) {
                setTabHint(t('Finish or cancel the current edit before switching tabs.'));
                return;
              }
              if (!inboxBusy) {
                setTabHint('');
                setInboxTab(next);
              }
            }}
            idPrefix="inbox"
            ariaLabel={t('Inbox sections')}
          />
          {tabHint && <p className="pending-meta" role="status">{tabHint}</p>}
        </>
      )}
      {inboxMode && inboxTab === 'inferences' ? (
        <ReviewBusyContext.Provider value={setInferencesBusy}>
          <InferenceReview scope="inbox" keyHandler={childKeyHandler} onEditingChange={setInferencesEditing} />
        </ReviewBusyContext.Provider>
      ) : inboxMode && inboxTab === 'suggestions' ? (
        <MaintenanceReview embedded onClose={onClose} />
      ) : (
        factsBody
      )}
    </>
  );

  if (embedded) {
    return <div className="pending-review pending-embedded" onKeyDown={onKeyDown}>{content}</div>;
  }
  return (
    <CommandDialog title={inboxMode ? t('Inbox') : t(panel.title)} className={`command-panel pending-review${inboxMode ? ' inbox-dialog' : onBack ? ' document-subview' : ''}`}
      overlayClass={inboxMode || onBack ? 'fixed-panel-overlay' : ''}
      onClose={requestClose} onKeyDown={onKeyDown}>
      {content}
    </CommandDialog>
  );
}
