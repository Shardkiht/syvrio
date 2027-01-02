import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { api } from '../../api/client';
import { usePageHidden } from '../../shared/usePageHidden';
import { formatLocalTimestamp } from '../../shared/time';
import type { MaintenanceDecision, MaintenanceJob, MaintenancePage, MaintenanceSuggestion } from '../../types';
import { CommandDialog } from './CommandUI';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { DateInput } from '../../shared/DateInput';
import { CheckIcon } from '../../shared/Icons';
import { hasTextSelection } from '../../shared/selection';
import { PanelCloseButton } from '../../shared/PanelButtons';
import './maintenance.css';

const maintenanceErrorText: Record<string, string> = {
  RateLimitError: 'The provider rate-limited the last request.',
  TimeoutError: 'The last attempt timed out.',
  ValidationError: 'The last model response failed validation.',
};

const maintenanceStateLabel: Record<MaintenanceJob['state'], string> = {
  idle: 'Idle',
  queued: 'Running',
  failed: 'Failed',
  completed: 'Completed',
};

function formatUnix(seconds?: number | null): string | null {
  if (!seconds || !Number.isFinite(seconds)) return null;
  return formatLocalTimestamp(new Date(seconds * 1000).toISOString());
}

type TFunc = (text: string, params?: Record<string, string | number>) => string;

function describeJob(job: MaintenanceJob, t: TFunc): string {
  if (job.state === 'queued') {
    return job.through != null
      ? t('Checking memories · Audit {cursor} / {through}', { cursor: job.cursor, through: job.through })
      : t('Checking memories…');
  }
  if (job.state === 'failed') {
    const reason = (job.error && maintenanceErrorText[job.error] ? t(maintenanceErrorText[job.error]) : null)
      || (job.error ? t('Check failed ({error}).', { error: job.error }) : t('The last check failed.'));
    const retry = job.next_at && job.next_at * 1000 > Date.now() ? formatUnix(job.next_at) : null;
    return retry ? t('{reason} Next retry at {next}.', { reason, next: retry }) : t('{reason} A retry is pending.', { reason });
  }
  if (job.state === 'completed') return t('The last check finished.');
  return t('Ready to check saved memories for duplicates and conflicts.');
}

function jobProgress(job: MaintenanceJob): { visible: boolean; percent: number; indeterminate: boolean } {
  if (job.state !== 'queued' && job.state !== 'failed') {
    return { visible: false, percent: 0, indeterminate: false };
  }
  const through = job.through ?? 0;
  const start = job.start_cursor ?? 0;
  const span = through - start;
  if (span <= 0) {
    return { visible: job.state === 'queued', percent: 0, indeterminate: true };
  }
  const done = Math.max(0, Math.min(span, job.cursor - start));
  return { visible: true, percent: Math.round((done / span) * 100), indeterminate: false };
}

function Suggestion({ item, onResolved }: { item: MaintenanceSuggestion; onResolved: () => void }) {
  const t = useT();
  const [mode, setMode] = useState<'deprecate' | 'transition'>('deprecate');
  const [selected, select] = useState('');
  const [end, setEnd] = useState('');
  const [start, setStart] = useState('');
  const [decision, setDecision] = useState<MaintenanceDecision | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const endId = useId();
  const startId = useId();
  const chosen = item.facts.find(fact => fact.id === selected);
  const previous = item.facts.find(fact => fact.id !== selected);
  function choose(id: string) {
    if (busy) return;
    setDecision(null);
    select(id);
  }
  function switchMode(next: 'deprecate' | 'transition') {
    if (busy || next === mode) return;
    setDecision(null);
    setMode(next);
    select('');
  }
  async function confirm() {
    if (!decision || busy) return;
    setBusy(true);
    setError('');
    try {
      await api.reviewMaintenance(item.id, decision);
      onResolved();
    } catch (e) {
      setError(describeError(e));
      setBusy(false);
      setDecision(null);
    }
  }
  return <article className="maintenance-card">
    <h3>{item.kind === 'duplicate' ? t('Possible duplicate') : t('Possible conflict')}</h3>
    <p>{item.reason}</p>
    {item.kind === 'conflict' && (
      <div className="maintenance-modes" role="group" aria-label={t('Resolution')}>
        <button type="button" aria-pressed={mode === 'deprecate'} disabled={busy}
          onClick={() => switchMode('deprecate')}>{t('One fact was incorrect')}</button>
        <button type="button" aria-pressed={mode === 'transition'} disabled={busy}
          onClick={() => switchMode('transition')}>{t('The situation changed')}</button>
      </div>
    )}
    <p className="maintenance-hint">{mode === 'transition' ? t('Click the newer fact') : t('Click the fact to keep')}</p>
    <div className="maintenance-facts">
      {item.facts.map((fact, index) => <div key={fact.id}
        className={`source-fact maintenance-fact${selected === fact.id ? ' is-selected' : ''}`}
        onClick={(event) => {
          // 展开原始来源与拖选复制文本都不算选择。
          if (event.target instanceof HTMLElement && event.target.closest('details')) return;
          if (hasTextSelection()) return;
          choose(fact.id);
        }}>
        <button type="button" className="maintenance-fact-select" aria-pressed={selected === fact.id} disabled={busy}
          onClick={() => choose(fact.id)}>
          <span className="maintenance-fact-head">
            <small>{t('Fact {index}', { index: index + 1 })} · {fact.topic} · {formatLocalTimestamp(fact.recorded_at)}</small>
            {selected === fact.id && <CheckIcon size={14} className="maintenance-fact-check" />}
          </span>
          <span className="maintenance-fact-text">{fact.text}</span>
          {Object.entries(fact.context).filter(([k]) => ['event_time','valid_from','valid_to','location'].includes(k))
            .map(([k,v]) => <small key={k} className="maintenance-fact-context">{k.replaceAll('_', ' ')} · {String(v)}</small>)}
        </button>
        <details><summary>{t('Original source')}</summary>
          <small>{fact.session_id ? `${fact.session_id} / ${fact.message_id}` : t('No session source recorded.')}</small>
          {fact.source_archived && <small> · {t('Archived')}</small>}
          {fact.source_at && <small> · {formatLocalTimestamp(fact.source_at)}</small>}
          {fact.source != null ? <blockquote>{fact.source}</blockquote> : fact.session_id && <p>{t('Source unavailable.')}</p>}
        </details>
      </div>)}
    </div>
    {error && <p role="alert">{error}</p>}
    {mode === 'transition' && <div className="maintenance-dates">
      <div className="maintenance-date-field">
        <label htmlFor={endId}>{t('Previous fact valid through')}</label>
        <DateInput id={endId} value={end} placeholder={t('YYYY, YYYY-MM or YYYY-MM-DD')} disabled={busy}
          allowPartialMonth onChange={next => { setDecision(null); setEnd(next); }} />
      </div>
      <div className="maintenance-date-field">
        <label htmlFor={startId}>{t('Later fact valid from')}</label>
        <DateInput id={startId} value={start} placeholder={t('YYYY, YYYY-MM or YYYY-MM-DD')} disabled={busy}
          allowPartialMonth onChange={next => { setDecision(null); setStart(next); }} />
      </div>
    </div>}
    <div className="maintenance-card-actions">
      <span className="confirm-anchor">
        <button type="button" disabled={busy || !chosen || (mode === 'transition' && (!end.trim() || !start.trim()))}
          aria-expanded={decision !== null && decision.action !== 'ignore'}
          onClick={() => setDecision(current => (current && current.action !== 'ignore' ? null : {
            action: mode, selected_id: selected,
            ...(mode === 'transition' ? { previous_end: end.trim(), current_start: start.trim() } : {}),
          }))}>{t('Review change')}</button>
        <ConfirmPopover
          open={decision !== null && decision.action !== 'ignore'}
          onDismiss={() => setDecision(null)}
          busy={busy}
          placement="bottom"
          align="start"
          ariaLabel={t('Confirm maintenance change')}
        >
          <p>{decision?.action === 'transition'
            ? t('Link both facts as a change over time?')
            : t('Keep “{text}” and deprecate the other fact?', { text: chosen?.text ?? '' })}</p>
          {decision?.action === 'transition' && <ul>
            <li>{t('Previous fact “{text}” is valid through {date}.', { text: previous?.text ?? '', date: decision.previous_end ?? '' })}</li>
            <li>{t('Later fact “{text}” is valid from {date}.', { text: chosen?.text ?? '', date: decision.current_start ?? '' })}</li>
          </ul>}
          <div className="confirm-popover-actions">
            <button type="button" disabled={busy} onClick={() => setDecision(null)}>{t('Back')}</button>
            <button type="button" className="is-primary" autoFocus disabled={busy} onClick={() => void confirm()}>{busy ? t('Saving…') : t('Confirm')}</button>
          </div>
        </ConfirmPopover>
      </span>
      <span className="confirm-anchor">
        <button type="button" disabled={busy} aria-expanded={decision?.action === 'ignore'}
          onClick={() => setDecision(current => (current?.action === 'ignore' ? null : { action: 'ignore' }))}>{t('Ignore')}</button>
        <ConfirmPopover
          open={decision?.action === 'ignore'}
          onDismiss={() => setDecision(null)}
          busy={busy}
          placement="bottom"
          align="start"
          ariaLabel={t('Confirm ignore')}
        >
          <p>{t('Ignore this pair at these versions?')}</p>
          <div className="confirm-popover-actions">
            <button type="button" disabled={busy} onClick={() => setDecision(null)}>{t('Back')}</button>
            <button type="button" className="is-primary" autoFocus disabled={busy} onClick={() => void confirm()}>{busy ? t('Saving…') : t('Confirm')}</button>
          </div>
        </ConfirmPopover>
      </span>
    </div>
  </article>;
}

export function MaintenanceReview({
  onBack,
  onClose,
  embedded = false,
  onCountChange,
}: {
  onBack?: () => void;
  onClose: () => void;
  embedded?: boolean;
  onCountChange?: (total: number) => void;
}) {
  const t = useT();
  const [pages, setPages] = useState([0]);
  const after = embedded ? 0 : pages[pages.length - 1];
  const [version, refresh] = useState(0);
  const [page, setPage] = useState<MaintenancePage | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [running, setRunning] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const moreInFlight = useRef(false);
  const requestVersion = useRef(0);
  const moreController = useRef<AbortController | null>(null);
  const totalRef = useRef<number | undefined>(undefined);
  const onCountChangeRef = useRef(onCountChange);
  onCountChangeRef.current = onCountChange;
  const hidden = usePageHidden();
  useEffect(() => {
    // 后台标签页暂停审计进度轮询，回前台立即重新读取当前页。
    if (hidden) return;
    const ctl = new AbortController();
    const versionId = ++requestVersion.current;
    moreController.current?.abort();
    moreController.current = null;
    moreInFlight.current = false;
    setLoadingMore(false);
    let timer: ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const result = await api.maintenance(after, ctl.signal);
        if (ctl.signal.aborted || versionId !== requestVersion.current) return;
        totalRef.current = result.total;
        setPage(result);
        if (result.total != null) onCountChangeRef.current?.(result.total);
        setError('');
        if (!embedded && result.job.state === 'queued') {
          timer = setTimeout(() => void read(), 1500);
        }
      } catch (e) {
        if (!ctl.signal.aborted && versionId === requestVersion.current) {
          setError(describeError(e));
        }
      } finally {
        if (!ctl.signal.aborted && versionId === requestVersion.current) setRefreshing(false);
      }
    }
    void read();
    return () => {
      ctl.abort();
      moreController.current?.abort();
      moreController.current = null;
      clearTimeout(timer);
    };
  }, [after, embedded, version, hidden]);

  const loadMore = useCallback(async () => {
    const nextCursor = page?.next;
    if (nextCursor == null || moreInFlight.current) return;
    const versionId = requestVersion.current;
    const ctl = new AbortController();
    moreController.current?.abort();
    moreController.current = ctl;
    moreInFlight.current = true;
    setLoadingMore(true);
    try {
      const result = await api.maintenance(nextCursor, ctl.signal);
      if (ctl.signal.aborted || versionId !== requestVersion.current) return;
      totalRef.current = result.total;
      setPage(prev => {
        if (!prev) return result;
        const seen = new Set(prev.items.map(item => item.id));
        return {
          ...result,
          items: [...prev.items, ...result.items.filter(item => !seen.has(item.id))],
        };
      });
      if (result.total != null) onCountChangeRef.current?.(result.total);
      setError('');
    } catch (e) {
      if (!ctl.signal.aborted && versionId === requestVersion.current) setError(describeError(e));
    } finally {
      if (moreController.current === ctl) {
        moreController.current = null;
        moreInFlight.current = false;
        setLoadingMore(false);
      }
    }
  }, [page?.next]);
  async function run() {
    setRunning(true);
    try {
      const job = await api.runMaintenance();
      setPage(current => current && {...current, job});
      refresh(n => n + 1);
    } catch (e) { setError(describeError(e)); }
    finally { setRunning(false); }
  }
  function navigate(next: number[]) { setPage(null); setPages(next); }
  const job = page?.job;
  const progress = job ? jobProgress(job) : null;
  const actionLabel = running
    ? t('Starting…')
    : job?.state === 'queued'
      ? t('Checking…')
      : job?.state === 'failed'
        ? t('Retry now')
        : t('Run check');
  const nextTime = job?.next_at && job.next_at * 1000 > Date.now() ? formatUnix(job.next_at) : null;
  const startedTime = formatUnix(job?.started_at);
  const completedTime = formatUnix(job?.completed_at);

  if (embedded) {
    const total = page?.total;
    const loadedCount = page?.items.length ?? 0;
    const remaining = total != null ? Math.max(0, total - loadedCount) : 0;
    const countLabel = !page && !error
      ? t('Loading suggestions…')
      : page
        ? (total != null
          ? (total === 0 ? t('No pending suggestions') : (total === 1 ? t('1 suggestion') : t('{count} suggestions', { count: total })))
          : (page.items.length === 0 ? t('No pending suggestions') : (page.next != null ? t('{count}+ suggestions', { count: page.items.length }) : (page.items.length === 1 ? t('1 suggestion') : t('{count} suggestions', { count: page.items.length })))))
        : '';
    return (
      <div className="maintenance-embedded">
        <div className="maintenance-embedded-bar">
          <span className="pending-meta" role="status">{countLabel}</span>
          <button type="button" disabled={refreshing} onClick={() => { setRefreshing(true); refresh(n => n + 1); }}>
            {refreshing ? t('Refreshing…') : t('Refresh')}
          </button>
        </div>
        {error && <p role="alert">{error}</p>}
        <div
          className="maintenance-list"
          onScroll={(event) => {
            if (page?.next == null || loadingMore) return;
            const el = event.currentTarget;
            if (el.scrollHeight - el.scrollTop - el.clientHeight < 240) {
              void loadMore();
            }
          }}
        >
          {page?.items.map(item => <Suggestion key={item.id} item={item}
            onResolved={() => {
              const currentTotal = totalRef.current;
              const nextTotal = currentTotal != null ? Math.max(0, currentTotal - 1) : currentTotal;
              totalRef.current = nextTotal;
              setPage(p => p && {
                ...p,
                items: p.items.filter(v => v.id !== item.id),
                total: nextTotal,
              });
              if (nextTotal != null) onCountChangeRef.current?.(nextTotal);
            }} />)}
          {page && !page.items.length && <p>{t('No maintenance suggestions on this page.')}</p>}
          {loadingMore && <p className="pending-meta maintenance-load-more" role="status">{t('Loading more…')}</p>}
          {!loadingMore && page?.next != null && (
            <button type="button" className="maintenance-load-more-btn" onClick={() => void loadMore()}>
              {remaining > 0 ? t('Load more ({count} remaining)', { count: remaining }) : t('Load more')}
            </button>
          )}
        </div>
      </div>
    );
  }

  return <CommandDialog title={t('Maintenance suggestions')} className="command-panel pending-review pending-drawer"
    overlayClass="pending-drawer-overlay" onClose={onClose}>
    <header className="pending-header"><div>{onBack && <button onClick={onBack}>{t('← Pending')}</button>}
      <h2 className="confirm-title">{t('Maintenance suggestions')}</h2></div>
      <PanelCloseButton aria-label={t('Close maintenance')} onClick={onClose} /></header>
    <div className="maintenance-status-card" data-state={job?.state ?? 'loading'}>
      <div className="maintenance-controls">
        <button className={job?.state === 'failed' ? 'maintenance-retry' : undefined}
          disabled={running || !job || job.state === 'queued'} onClick={() => void run()}>
          {actionLabel}
        </button>
        <button disabled={refreshing} onClick={() => { setRefreshing(true); refresh(n => n + 1); }}>
          {refreshing ? t('Refreshing…') : t('Refresh')}
        </button>
      </div>
      {job && <p className="maintenance-summary" role="status">{describeJob(job, t)}</p>}
      {progress?.visible && (
        <div className="maintenance-progress">
          <div className="maintenance-progress-bar" role="progressbar"
            aria-label={t('Maintenance progress')}
            aria-valuemin={0} aria-valuemax={100}
            aria-valuenow={progress.indeterminate ? undefined : progress.percent}>
            <span className={progress.indeterminate ? 'maintenance-progress-fill is-indeterminate' : 'maintenance-progress-fill'}
              style={progress.indeterminate ? undefined : { width: `${progress.percent}%` }} />
          </div>
          {!progress.indeterminate && <span className="maintenance-progress-pct">{progress.percent}%</span>}
        </div>
      )}
      {job && (
        <dl className="maintenance-stats">
          <div><dt>{t('State')}</dt><dd>{t(maintenanceStateLabel[job.state] ?? job.state)}</dd></div>
          <div><dt>{t('Audit cursor')}</dt><dd>{job.through != null ? `${job.cursor} / ${job.through}` : job.cursor}</dd></div>
          {job.checked != null && <div><dt>{t('Checked')}</dt><dd>{job.checked}</dd></div>}
          <div><dt>{t('Pending')}</dt><dd>{page.items.length}{page.next != null ? '+' : ''}</dd></div>
          {job.suggestions_found != null && <div><dt>{t('Found (last run)')}</dt><dd>{job.suggestions_found}</dd></div>}
          {(job.failures ?? 0) > 0 && <div><dt>{t('Failures')}</dt><dd>{job.failures}</dd></div>}
          {startedTime && <div><dt>{t('Started')}</dt><dd>{startedTime}</dd></div>}
          {completedTime && job.state === 'completed' && <div><dt>{t('Completed')}</dt><dd>{completedTime}</dd></div>}
          {nextTime && <div><dt>{job.state === 'failed' ? t('Next retry') : t('Next check')}</dt><dd>{nextTime}</dd></div>}
        </dl>
      )}
    </div>
    {error && <p role="alert">{error}</p>}
    {!page && !error && <p role="status">{t('Loading suggestions…')}</p>}
    <div className="maintenance-list">{page?.items.map(item => <Suggestion key={item.id} item={item}
      onResolved={() => { setPage(p => p && {...p, items:p.items.filter(v => v.id !== item.id)}); refresh(n => n + 1); }} />)}
      {page && !page.items.length && <p>{t('No maintenance suggestions on this page.')}</p>}</div>
    <footer>{pages.length > 1 && <button onClick={() => navigate(pages.slice(0,-1))}>{t('Previous page')}</button>}
      {page?.next != null && <button onClick={() => navigate([...pages, page.next!])}>{t('Next page')}</button>}</footer>
  </CommandDialog>;
}
