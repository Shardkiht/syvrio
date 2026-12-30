import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import type { PendingAction, ReviewPanel } from './commands';
import { CommandDialog, DocumentNavigation, moveOption } from './CommandUI';
import { SearchIcon } from '../../shared/Icons';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { api } from '../../api/client';
import type { SourceVersion } from '../../types';
import { usePanelRead } from './usePanelRead';
import { formatLocalTimestamp } from '../../shared/time';
import { PanelCloseButton } from '../../shared/PanelButtons';
import { TabBar } from '../../shared/TabBar';
import { MaintenanceReview } from './MaintenanceReview';
import { InferenceReview } from './documentTabs';

export type InboxTab = 'facts' | 'inferences' | 'suggestions';

const INBOX_TABS = [
  { key: 'facts', label: 'Facts' },
  { key: 'inferences', label: 'Inferences' },
  { key: 'suggestions', label: 'Suggestions' },
] as const;

const PAGE_SIZE = 60;

const INFERENCE_FILTERS_ALL = [
  ['hypothesis', 'Pending'], ['confirmed', 'Confirmed'], ['deprecated', 'Deprecated'],
] as const;
const INFERENCE_FILTERS_DOCUMENTS = [
  ['confirmed', 'Confirmed'], ['deprecated', 'Deprecated'],
] as const;

function EvidenceDetails({ id }: { id: string }) {
  const t = useT();
  const { value: result, error, retry } = usePanelRead(undefined, signal => api.pendingEvidence(id, signal));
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
  const { value, error, retry } = usePanelRead(undefined, signal => api.inferenceSources(id, signal));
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

function CandidateEvidence({ id, inference }: { id: string; inference: boolean }) {
  const t = useT();
  const [open, setOpen] = useState(false);
  return <details className="candidate-evidence" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary tabIndex={0}>{inference ? t('Compare sources') : t('View evidence')}</summary>
    {open && (inference ? <SourceComparison id={id} /> : <EvidenceDetails id={id} />)}
  </details>;
}

export function PendingReview({
  panel,
  onRetry,
  onResolve,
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
  keyHandler,
}: {
  panel: ReviewPanel;
  onRetry: () => void;
  onResolve: (action: PendingAction, id: string, text?: string) => Promise<void>;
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
  /** 供外层窗口转发键盘事件：焦点停在窗口上时也能操作内嵌的审核区。 */
  keyHandler?: { current: ((event: KeyboardEvent<HTMLDivElement>) => void) | null };
}) {
  const t = useT();
  const [selectedId, setSelectedId] = useState<string | null>(panel.edit?.id ?? null);
  const [draft, setDraft] = useState<string | null>(() => panel.edit
    ? panel.edit.text ?? panel.rows.find(row => row.id === panel.edit?.id)?.text ?? null : null);
  const [action, setAction] = useState<PendingAction | null>(null);
  const [busy, setBusy] = useState(false);
  const [localFilter, setLocalFilter] = useState(0);
  const [inboxTab, setInboxTab] = useState<InboxTab>(initialTab);
  const [localQuery, setLocalQuery] = useState('');
  const [visibleLimit, setVisibleLimit] = useState(PAGE_SIZE);
  const [error, setError] = useState('');
  const list = useRef<HTMLDivElement>(null);
  const detail = useRef<HTMLDivElement>(null);
  const confirm = useRef<HTMLButtonElement>(null);
  const childKeyHandler = useRef<((event: KeyboardEvent<HTMLDivElement>) => void) | null>(null);
  const pending = panel.kind === 'pending';
  const inboxMode = pending && !embedded;
  const editing = draft !== null;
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
  const selected = rows.find((row) => row.id === selectedId);
  const reviewable = selected && (pending || selected.status === 'hypothesis' || selected.status === 'confirmed');
  const unchanged = pending && action === 'edit' && draft?.trim() === selected?.text.trim();

  useEffect(() => { setInboxTab(initialTab); }, [initialTab]);
  useEffect(() => { setVisibleLimit(PAGE_SIZE); }, [query, filter, panel.kind, inferenceScope]);

  const selectedIndex = selectedId ? rows.findIndex(row => row.id === selectedId) : -1;
  const effectiveLimit = selectedIndex >= visibleLimit ? selectedIndex + 1 : visibleLimit;
  const visibleRows = serverPaginated
    ? rows
    : rows.length > effectiveLimit ? rows.slice(0, effectiveLimit) : rows;
  const remainingCount = serverPaginated
    ? Math.max(0, panel.count - rows.length)
    : rows.length - visibleRows.length;

  const chooseFilter = (index: number) => {
    if (onFilterChange) onFilterChange(index);
    else setLocalFilter(index);
    setSelectedId(null);
    setError('');
  };

  useEffect(() => { if (action) confirm.current?.focus(); }, [action]);
  const editor = useRef<HTMLTextAreaElement>(null);
  const editButton = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (!action && editing) editor.current?.focus({ preventScroll: true }); }, [action, editing]);
  useEffect(() => {
    if (action || draft !== null || document.activeElement !== document.body) return;
    (editButton.current ?? list.current?.querySelector<HTMLButtonElement>('button'))?.focus();
  }, [action, draft, filter, selectedId]);

  async function resolve(target?: 'approve' | 'reject' | 'edit') {
    const chosen = target ?? action;
    if (!selected || !chosen || busy) return;
    setBusy(true);
    setError('');
    try {
      await onResolve(chosen, selected.id, chosen === 'edit' ? draft?.trim() : undefined);
      setSelectedId(null);
      setDraft(null);
      setAction(null);
    } catch (failure) {
      setError(describeError(failure));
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
        onClose();
      }
      return;
    }
    if (event.key === 'Escape') {
      if (embedded) {
        // 页签内不关闭 Documents：逐级收起进行中的确认或编辑，其余交给外层窗口。
        if (busy || (action === null && draft === null)) return;
        event.preventDefault();
        event.stopPropagation();
        setError('');
        if (action) setAction(null);
        else setDraft(null);
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      if (busy) return;
      setError('');
      if (action) {
        setAction(null);
      } else if (draft !== null) {
        setDraft(null);
      } else {
        onClose();
      }
      return;
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's' && draft !== null) {
      event.preventDefault();
      if (!busy && !action && draft.trim()) setAction('edit');
      return;
    }
    if (busy || draft !== null || action !== null || event.target instanceof HTMLInputElement
      || event.ctrlKey || event.metaKey || event.altKey) return;
    if (!pending && inferenceScope !== 'inbox' && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
      event.preventDefault();
      const step = event.key === 'ArrowLeft' ? -1 : 1;
      chooseFilter((filter + step + inferenceFilters.length) % inferenceFilters.length);
    } else if (event.key === 'PageUp' || event.key === 'PageDown') {
      event.preventDefault();
      detail.current?.scrollBy?.({ top: detail.current.clientHeight * (event.key === 'PageUp' ? -1 : 1) });
    } else if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
      moveOption(event, Array.from(list.current?.querySelectorAll('button') ?? []));
      const id = (document.activeElement as HTMLElement | null)?.dataset.rowId;
      if (id) { setSelectedId(id); setError(''); }
    } else if (reviewable) {
      const key = event.key.toLowerCase();
      if (key === 'e') { event.preventDefault(); setDraft(selected.text); }
      else if (key === 'c' || key === 'r') {
        event.preventDefault();
        // 新候选的通过属于新增记忆，单次操作直接生效；推断确认与拒绝仍需二次确认。
        if (key === 'c' && pending) void resolve('approve');
        else setAction(key === 'c' ? 'approve' : 'reject');
      }
    }
  };

  useEffect(() => {
    if (!keyHandler) return;
    keyHandler.current = onKeyDown;
    return () => { keyHandler.current = null; };
  });

  const visibleCount = serverPaginated || pending ? panel.count : scopedRows.length;
  const inboxBusy = busy || editing || action !== null;
  const showControls = serverPaginated || scopedRows.length > 0;
  const showBody = scopedRows.length > 0 || (serverPaginated && !panel.loading && !panel.loadError);
  const canLoadMore = serverPaginated ? hasMore : remainingCount > 0;

  const factsBody = (
    <>
      {panel.loadError && (
        <div className="review-load-error">
          <span role="alert">{panel.loadError}</span>
          <button type="button" onClick={onRetry}>{t('Retry')}</button>
        </div>
      )}
      {showControls && (
        <label className="review-search">
          <SearchIcon size={16} />
          <input type="search" value={query} aria-label={pending ? t('Search pending') : t('Search inferences')}
            placeholder={pending ? t('Search pending') : t('Search inferences')} disabled={inboxBusy}
            onChange={event => { setQuery(event.target.value); setSelectedId(null); setError(''); }} />
        </label>
      )}
      {!pending && inferenceScope !== 'inbox' && showControls && (
        <div className="review-filters" role="group" aria-label={t('Inference status')}>
          {inferenceFilters.map(([key, label], index) => (
            <button type="button" key={key} aria-pressed={filter === index}
              disabled={inboxBusy} onClick={() => chooseFilter(index)}>{t(label)}</button>
          ))}
        </div>
      )}
      {embedded && pending && panel.loading && (
        <p className="pending-meta" role="status">{t('Loading candidates…')}</p>
      )}
      {showBody && (
        <div className={`pending-body${selected ? ' has-selection' : ''}`}>
          <div
            className="panel-options pending-list"
            aria-label={pending ? t('Candidates') : t('Inferences')}
            role="group"
            ref={list}
            onScroll={(event) => {
              if (!canLoadMore || loadingMore) return;
              const el = event.currentTarget;
              if (el.scrollHeight - el.scrollTop - el.clientHeight < 200) {
                if (serverPaginated) onLoadMore?.();
                else setVisibleLimit(current => current + PAGE_SIZE);
              }
            }}
          >
            {!rows.length && !panel.loading && (
              <p className="pending-meta">
                {needle ? t('No matches.') : pending ? t('No pending candidates.') : t('No inferences match this status.')}
              </p>
            )}
            {visibleRows.map((row) => (
              <button type="button" key={row.id} data-row-id={row.id} aria-pressed={row.id === selectedId}
                disabled={busy || draft !== null || action !== null}
                onClick={() => { setSelectedId(row.id); setError(''); }}>
                <span className="pending-meta">{row.topic}</span>
                <span className="pending-preview">{row.text}</span>
              </button>
            ))}
            {loadingMore && <p className="pending-meta pending-load-more" role="status">{t('Loading more…')}</p>}
            {!loadingMore && canLoadMore && (
              <button type="button" className="pending-load-more"
                disabled={busy || draft !== null || action !== null}
                onClick={() => {
                  if (serverPaginated) onLoadMore?.();
                  else setVisibleLimit(current => current + PAGE_SIZE);
                }}>
                {remainingCount > 0 ? t('Load more ({count} remaining)', { count: remainingCount }) : t('Load more')}
              </button>
            )}
          </div>
          {(!pending || selected) && <div key={selected?.id} className="pending-detail" ref={detail}>
            {selected ? (
              <>
                <div className="pending-meta">{selected.topic}</div>
                {selected.question && <p className="pending-meta">{selected.question}</p>}
                <div className="pending-text-field" data-editing={editing || undefined}>
                  <p className="pending-text" aria-hidden={editing || undefined}>{draft ?? selected.text}</p>
                  {draft !== null && (
                    <textarea aria-label={pending ? t('Edit candidate') : t('Edit inference')} ref={editor} rows={1}
                      value={draft} readOnly={busy || action !== null}
                      onChange={(event) => setDraft(event.target.value)} />
                  )}
                </div>
                <CandidateEvidence key={selected.id} id={selected.id} inference={!pending} />
              </>
            ) : <p className="pending-meta">{t('Select an item to review.')}</p>}
          </div>}
        </div>
      )}
      {error && <div className="provider-error" role="alert">{error}</div>}
      {reviewable && (
        <div className="pending-footer">
          <div className="confirm-actions">
            {draft !== null ? (
              <>
                <button type="button" disabled={busy} onClick={() => { setAction(null); setDraft(null); }}>{t('Cancel edit')}</button>
                <span className="confirm-anchor">
                  <button type="button" className="confirm-ok" disabled={busy || !draft.trim()}
                    aria-expanded={action === 'edit'}
                    onClick={() => setAction(current => (current === 'edit' ? null : 'edit'))}>
                    {pending ? t('Save and approve') : t('Save correction')}
                  </button>
                  <ConfirmPopover
                    open={action === 'edit'}
                    onDismiss={() => { setAction(null); setError(''); }}
                    busy={busy}
                    placement="bottom"
                    align="end"
                    ariaLabel={t('Confirm save')}
                  >
                    <div role="status">
                      {unchanged ? t('No changes. Save the original text to memory?')
                        : pending ? t('Save this candidate to memory?')
                        : t('Save the correction as a confirmed inference?')}
                    </div>
                    <div className="confirm-popover-actions">
                      <button type="button" disabled={busy} ref={unchanged ? confirm : undefined}
                        onClick={() => { setAction(null); setError(''); }}>{t('Back')}</button>
                      <button type="button" className="is-primary" disabled={busy} ref={unchanged ? undefined : confirm}
                        onClick={() => void resolve()}>{busy ? t('Working…') : unchanged ? t('Save unchanged') : t('Confirm')}</button>
                    </div>
                  </ConfirmPopover>
                </span>
              </>
            ) : (
              <>
                <button type="button" ref={editButton} disabled={busy} onClick={() => { setAction(null); setDraft(selected.text); }}>{t('Edit')}</button>
                <span className="confirm-anchor">
                  <button type="button" disabled={busy} aria-expanded={action === 'reject'}
                    onClick={() => setAction(current => (current === 'reject' ? null : 'reject'))}>{t('Reject')}</button>
                  <ConfirmPopover
                    open={action === 'reject'}
                    onDismiss={() => { setAction(null); setError(''); }}
                    busy={busy}
                    placement="bottom"
                    align="end"
                    ariaLabel={t('Confirm reject')}
                  >
                    <div role="status">{t('Reject this item?')}</div>
                    <div className="confirm-popover-actions">
                      <button type="button" disabled={busy} onClick={() => { setAction(null); setError(''); }}>{t('Back')}</button>
                      <button type="button" className="is-danger" disabled={busy} ref={action === 'reject' ? confirm : undefined}
                        onClick={() => void resolve()}>{busy ? t('Working…') : t('Confirm')}</button>
                    </div>
                  </ConfirmPopover>
                </span>
                {pending ? (
                  <button type="button" className="confirm-ok" disabled={busy}
                    onClick={() => void resolve('approve')}>
                    {t('Approve')}
                  </button>
                ) : (
                  <span className="confirm-anchor">
                    <button type="button" className="confirm-ok" disabled={busy} aria-expanded={action === 'approve'}
                      onClick={() => setAction(current => (current === 'approve' ? null : 'approve'))}>
                      {t('Confirm inference')}
                    </button>
                    <ConfirmPopover
                      open={action === 'approve'}
                      onDismiss={() => { setAction(null); setError(''); }}
                      busy={busy}
                      placement="bottom"
                      align="end"
                      ariaLabel={t('Confirm approve')}
                    >
                      <div role="status">{t('Confirm this inference?')}</div>
                      <div className="confirm-popover-actions">
                        <button type="button" disabled={busy} onClick={() => { setAction(null); setError(''); }}>{t('Back')}</button>
                        <button type="button" className="is-primary" disabled={busy} ref={action === 'approve' ? confirm : undefined}
                          onClick={() => void resolve()}>{busy ? t('Working…') : t('Confirm')}</button>
                      </div>
                    </ConfirmPopover>
                  </span>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </>
  );

  const inboxTabs = INBOX_TABS.map((item) => ({ key: item.key, label: t(item.label) }));
  const closeAriaLabel = pending ? t('Close pending review') : t('Close inference review');

  const content = (
    <>
      {onBack && <DocumentNavigation onBack={onBack} onClose={onClose}
        backDisabled={inboxBusy} closeDisabled={busy} />}
      {!(embedded && pending) && (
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
          {!onBack && !embedded && <PanelCloseButton aria-label={closeAriaLabel} disabled={busy} onClick={onClose} />}
        </header>
      )}
      {inboxMode && (
        <TabBar
          tabs={inboxTabs}
          active={inboxTab}
          onChange={(next) => { if (!inboxBusy) setInboxTab(next); }}
          idPrefix="inbox"
          ariaLabel={t('Inbox sections')}
        />
      )}
      {inboxMode && inboxTab === 'inferences' ? (
        <InferenceReview scope="inbox" keyHandler={childKeyHandler} />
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
      onClose={() => { if (!busy && !editing && !action) onClose(); }} onKeyDown={onKeyDown}>
      {content}
    </CommandDialog>
  );
}
