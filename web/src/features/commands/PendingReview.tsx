import { describeError } from '../../shared/errors';
import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import type { PendingAction, ReviewPanel } from './commands';
import { CommandDialog, DocumentNavigation, moveOption } from './CommandUI';
import { SearchIcon } from '../../shared/Icons';
import { api } from '../../api/client';
import type { SourceVersion } from '../../types';
import { usePanelRead } from './usePanelRead';
import { formatLocalTimestamp } from '../../shared/time';
import { TabBar } from '../../shared/TabBar';
import { MaintenanceReview } from './MaintenanceReview';
import { InferenceReview } from './documentTabs';

export type InboxTab = 'facts' | 'inferences' | 'suggestions';

const INBOX_TABS = [
  { key: 'facts', label: 'Facts' },
  { key: 'inferences', label: 'Inferences' },
  { key: 'suggestions', label: 'Suggestions' },
] as const;

const INFERENCE_FILTERS_ALL = [
  ['hypothesis', 'Pending'], ['confirmed', 'Confirmed'], ['deprecated', 'Deprecated'],
] as const;
const INFERENCE_FILTERS_DOCUMENTS = [
  ['confirmed', 'Confirmed'], ['deprecated', 'Deprecated'],
] as const;

function EvidenceDetails({ id }: { id: string }) {
  const { value: result, error, retry } = usePanelRead(undefined, signal => api.pendingEvidence(id, signal));
  if (error) return <div className="review-load-error"><span role="alert">{error}</span>
    <button type="button" onClick={retry}>Retry</button></div>;
  if (!result) return <p className="pending-meta" role="status">Loading evidence…</p>;
  const { source, related } = result;
  return <>
    {source ? <>
      <div className="pending-meta">{source.title}{source.archived && ' · Archived'}
        {source.at && <> · <time dateTime={source.at}>{formatLocalTimestamp(source.at)}</time></>}</div>
      <blockquote>{source.content || 'This message contains no text.'}</blockquote>
    </> : <p className="pending-meta">{result.state === 'unrecorded'
      ? 'No original message was recorded.' : 'The original message is unavailable.'}</p>}
    {related.length > 0 && <><strong>Related memories</strong><ul>
      {related.map(item => <li key={item.id}>{item.text ?? `Memory unavailable (${item.id})`}</li>)}
    </ul></>}
  </>;
}

function SourceFact({ value }: { value: SourceVersion }) {
  return <div className="source-fact">
    <small>{value.topic} · {value.status} · v{value.commit}</small>
    <p>{value.text}</p>
    {value.context && <details><summary>Context</summary><pre>{JSON.stringify(value.context, null, 2)}</pre></details>}
  </div>;
}

function SourceComparison({ id }: { id: string }) {
  const { value, error, retry } = usePanelRead(undefined, signal => api.inferenceSources(id, signal));
  if (error) return <div role="alert">{error} <button type="button" onClick={retry}>Retry</button></div>;
  if (!value) return <p role="status">Loading sources…</p>;
  if (!value.sources.length) return <p>No sources recorded.</p>;
  return <ul className="inference-sources">{value.sources.map(source => {
    const unchanged = source.cited && source.current && source.cited.commit === source.current.commit;
    return <li key={source.id}>
      <small>{source.id}</small>
      {unchanged && source.current ? <><strong>Unchanged source</strong><SourceFact value={source.current} /></>
        : <div className="source-comparison">
          <section><strong>When cited</strong>{source.cited ? <SourceFact value={source.cited} />
            : <p>{source.cited_commit == null ? 'Version was not recorded.' : 'Cited version unavailable.'}</p>}</section>
          <section><strong>Current</strong>{source.current ? <SourceFact value={source.current} />
            : <p>Current memory unavailable.</p>}</section>
        </div>}
    </li>;
  })}</ul>;
}

function CandidateEvidence({ id, inference }: { id: string; inference: boolean }) {
  const [open, setOpen] = useState(false);
  return <details className="candidate-evidence" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary tabIndex={0}>{inference ? 'Compare sources' : 'View evidence'}</summary>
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
  /** 供外层窗口转发键盘事件：焦点停在窗口上时也能操作内嵌的审核区。 */
  keyHandler?: { current: ((event: KeyboardEvent<HTMLDivElement>) => void) | null };
}) {
  const [selectedId, setSelectedId] = useState<string | null>(panel.edit?.id ?? null);
  const [draft, setDraft] = useState<string | null>(() => panel.edit
    ? panel.edit.text ?? panel.rows.find(row => row.id === panel.edit?.id)?.text ?? null : null);
  const [action, setAction] = useState<PendingAction | null>(null);
  const [busy, setBusy] = useState(false);
  const [filter, setFilter] = useState(0);
  const [inboxTab, setInboxTab] = useState<InboxTab>(initialTab);
  const [query, setQuery] = useState('');
  const [error, setError] = useState('');
  const list = useRef<HTMLDivElement>(null);
  const detail = useRef<HTMLDivElement>(null);
  const confirm = useRef<HTMLButtonElement>(null);
  const childKeyHandler = useRef<((event: KeyboardEvent<HTMLDivElement>) => void) | null>(null);
  const pending = panel.kind === 'pending';
  const inboxMode = pending && !embedded;
  const editing = draft !== null;
  const inferenceFilters = inferenceScope === 'documents' ? INFERENCE_FILTERS_DOCUMENTS : INFERENCE_FILTERS_ALL;
  const needle = query.trim().toLowerCase();
  const scopedRows = pending
    ? panel.rows
    : inferenceScope === 'inbox'
      ? panel.rows.filter(row => row.status === 'hypothesis')
      : inferenceScope === 'documents'
        ? panel.rows.filter(row => row.status === 'confirmed' || row.status === 'deprecated')
        : panel.rows;
  const rows = scopedRows.filter(row =>
    (pending || inferenceScope === 'inbox' || row.status === inferenceFilters[filter]?.[0])
    && (!needle || [row.text, row.topic, row.id, row.question].some(value => value?.toLowerCase().includes(needle))));
  const selected = rows.find((row) => row.id === selectedId);
  const reviewable = selected && (pending || selected.status === 'hypothesis' || selected.status === 'confirmed');
  const unchanged = pending && action === 'edit' && draft?.trim() === selected?.text.trim();

  useEffect(() => { setInboxTab(initialTab); }, [initialTab]);

  const chooseFilter = (index: number) => {
    setFilter(index);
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

  async function resolve() {
    if (!selected || !action || busy) return;
    setBusy(true);
    setError('');
    try {
      await onResolve(action, selected.id, action === 'edit' ? draft?.trim() : undefined);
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
        setAction(key === 'c' ? 'approve' : 'reject');
      }
    }
  };

  useEffect(() => {
    if (!keyHandler) return;
    keyHandler.current = onKeyDown;
    return () => { keyHandler.current = null; };
  });

  const visibleCount = pending ? panel.count : scopedRows.length;
  const inboxBusy = busy || editing || action !== null;

  const factsBody = (
    <>
      {panel.loadError && (
        <div className="review-load-error">
          <span role="alert">{panel.loadError}</span>
          <button type="button" onClick={onRetry}>Retry</button>
        </div>
      )}
      {scopedRows.length > 0 && (
        <label className="review-search">
          <SearchIcon size={16} />
          <input type="search" value={query} aria-label={pending ? 'Search pending' : 'Search inferences'}
            placeholder={pending ? 'Search pending' : 'Search inferences'} disabled={inboxBusy}
            onChange={event => { setQuery(event.target.value); setSelectedId(null); setError(''); }} />
        </label>
      )}
      {!pending && inferenceScope !== 'inbox' && scopedRows.length > 0 && (
        <div className="review-filters" role="group" aria-label="Inference status">
          {inferenceFilters.map(([key, label], index) => (
            <button type="button" key={key} aria-pressed={filter === index}
              disabled={inboxBusy} onClick={() => chooseFilter(index)}>{label}</button>
          ))}
        </div>
      )}
      {scopedRows.length > 0 && (
        <div className={`pending-body${selected ? ' has-selection' : ''}`}>
          <div className="panel-options pending-list" aria-label={pending ? 'Candidates' : 'Inferences'} role="group" ref={list}>
            {!rows.length && <p className="pending-meta">{needle ? 'No matches.' : 'No inferences match this status.'}</p>}
            {rows.map((row) => (
              <button type="button" key={row.id} data-row-id={row.id} aria-pressed={row.id === selectedId}
                disabled={busy || draft !== null || action !== null}
                onClick={() => { setSelectedId(row.id); setError(''); }}>
                <span className="pending-meta">{row.topic}</span>
                <span className="pending-preview">{row.text}</span>
              </button>
            ))}
          </div>
          {(!pending || selected) && <div key={selected?.id} className="pending-detail" ref={detail}>
            {selected ? (
              <>
                <div className="pending-meta">{selected.topic}</div>
                {selected.question && <p className="pending-meta">{selected.question}</p>}
                <div className="pending-text-field" data-editing={editing || undefined}>
                  <p className="pending-text" aria-hidden={editing || undefined}>{draft ?? selected.text}</p>
                  {draft !== null && (
                    <textarea aria-label={pending ? 'Edit candidate' : 'Edit inference'} ref={editor} rows={1}
                      value={draft} readOnly={busy || action !== null}
                      onChange={(event) => setDraft(event.target.value)} />
                  )}
                </div>
                <CandidateEvidence key={selected.id} id={selected.id} inference={!pending} />
              </>
            ) : <p className="pending-meta">Select an item to review.</p>}
          </div>}
        </div>
      )}
      {error && <div className="provider-error" role="alert">{error}</div>}
      {reviewable && (
        <div className="pending-footer">
          {action && (
            <div role="status">
              {unchanged ? 'No changes. Save the original text to memory?'
                : action === 'reject' ? 'Reject this item?' : pending ? 'Save this candidate to memory?'
                : action === 'edit' ? 'Save the correction as a confirmed inference?' : 'Confirm this inference?'}
            </div>
          )}
          <div className="confirm-actions">
            {action ? (
              <>
                <button type="button" disabled={busy} ref={unchanged ? confirm : undefined}
                  onClick={() => { setAction(null); setError(''); }}>Back</button>
                <button type="button" className="confirm-ok" disabled={busy} ref={unchanged ? undefined : confirm}
                  onClick={() => void resolve()}>{busy ? 'Working…' : unchanged ? 'Save unchanged' : 'Confirm'}</button>
              </>
            ) : draft !== null ? (
              <>
                <button type="button" onClick={() => setDraft(null)}>Cancel edit</button>
                <button type="button" className="confirm-ok" disabled={!draft.trim()}
                  onClick={() => setAction('edit')}>{pending ? 'Save and approve' : 'Save correction'}</button>
              </>
            ) : (
              <>
                <button type="button" ref={editButton} onClick={() => setDraft(selected.text)}>Edit</button>
                <button type="button" onClick={() => setAction('reject')}>Reject</button>
                <button type="button" className="confirm-ok" onClick={() => setAction('approve')}>{pending ? 'Approve' : 'Confirm inference'}</button>
              </>
            )}
          </div>
        </div>
      )}
    </>
  );

  const content = (
    <>
      {onBack && <DocumentNavigation onBack={onBack} onClose={onClose}
        backDisabled={inboxBusy} closeDisabled={busy} />}
      <header className="pending-header">
        <div>
          <div className="confirm-title">
            {inboxMode ? 'Inbox' : onBack || embedded ? (inferenceScope === 'inbox' ? 'Pending inferences' : 'Inferences') : panel.title}
          </div>
          {(!inboxMode || inboxTab === 'facts') && (
            <div className="pending-meta" role="status">
              {panel.loading ? (pending ? 'Loading candidates…' : 'Loading inferences…')
                : panel.loadError && !panel.rows.length ? null : pending
                ? (visibleCount === 0 ? 'No pending candidates' : `${visibleCount} pending`)
                : (visibleCount === 0
                  ? (inferenceScope === 'inbox' ? 'No pending inferences' : 'No confirmed inferences')
                  : `${visibleCount} ${visibleCount === 1 ? 'inference' : 'inferences'}`)}
            </div>
          )}
        </div>
        {!onBack && !embedded && <button type="button" className="icon-button" aria-label={`Close ${panel.title.toLowerCase()}`}
          disabled={busy} onClick={onClose}>×</button>}
      </header>
      {inboxMode && (
        <TabBar
          tabs={INBOX_TABS}
          active={inboxTab}
          onChange={(next) => { if (!inboxBusy) setInboxTab(next); }}
          idPrefix="inbox"
          ariaLabel="Inbox sections"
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
    <CommandDialog title={inboxMode ? 'Inbox' : panel.title} className={`command-panel pending-review${inboxMode ? ' inbox-dialog' : onBack ? ' document-subview' : ''}`}
      overlayClass={inboxMode || onBack ? 'fixed-panel-overlay' : ''}
      onClose={() => { if (!busy && !editing && !action) onClose(); }} onKeyDown={onKeyDown}>
      {content}
    </CommandDialog>
  );
}
