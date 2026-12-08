import { describeError } from '../../shared/errors';
import { useEffect, useState } from 'react';
import { api } from '../../api/client';
import { usePageHidden } from '../../shared/usePageHidden';
import { formatLocalTimestamp } from '../../shared/time';
import type { MaintenanceDecision, MaintenanceJob, MaintenancePage, MaintenanceSuggestion } from '../../types';
import { CommandDialog } from './CommandUI';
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

function describeJob(job: MaintenanceJob): string {
  if (job.state === 'queued') {
    return job.through != null ? `Checking memories · Audit ${job.cursor} / ${job.through}` : 'Checking memories…';
  }
  if (job.state === 'failed') {
    const reason = (job.error && maintenanceErrorText[job.error]) || (job.error ? `Check failed (${job.error}).` : 'The last check failed.');
    const retry = job.next_at && job.next_at * 1000 > Date.now() ? formatUnix(job.next_at) : null;
    return retry ? `${reason} Next retry at ${retry}.` : `${reason} A retry is pending.`;
  }
  if (job.state === 'completed') return 'The last check finished.';
  return 'Ready to check saved memories for duplicates and conflicts.';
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
  const [mode, setMode] = useState<'deprecate' | 'transition'>('deprecate');
  const [selected, select] = useState('');
  const [end, setEnd] = useState('');
  const [start, setStart] = useState('');
  const [decision, setDecision] = useState<MaintenanceDecision | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const chosen = item.facts.find(fact => fact.id === selected);
  const previous = item.facts.find(fact => fact.id !== selected);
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
    <h3>{item.kind === 'duplicate' ? 'Possible duplicate' : 'Possible conflict'}</h3>
    <p>{item.reason}</p>
    {item.facts.map((fact, index) => <section className="source-fact" key={fact.id}>
      <small>Fact {index + 1} · {fact.topic} · {formatLocalTimestamp(fact.recorded_at)}</small>
      <p>{fact.text}</p>
      {Object.entries(fact.context).filter(([k]) => ['event_time','valid_from','valid_to','location'].includes(k))
        .map(([k,v]) => <small key={k}>{k.replaceAll('_', ' ')} · {String(v)} </small>)}
      <details><summary>Original source</summary>
        <small>{fact.session_id ? `${fact.session_id} / ${fact.message_id}` : 'No session source recorded.'}</small>
        {fact.source_archived && <small> · Archived</small>}
        {fact.source_at && <small> · {formatLocalTimestamp(fact.source_at)}</small>}
        {fact.source != null ? <blockquote>{fact.source}</blockquote> : fact.session_id && <p>Source unavailable.</p>}
      </details>
    </section>)}
    {error && <p role="alert">{error}</p>}
    {decision ? <div className="maintenance-confirm">
      <p>{decision.action === 'ignore' ? 'Ignore this pair at these versions?' :
        decision.action === 'transition' ? 'Link both facts as a change over time?' :
        `Keep “${chosen?.text}” and deprecate the other fact?`}</p>
      {decision.action === 'transition' && <ul>
        <li>Previous fact “{previous?.text}” is valid through {decision.previous_end}.</li>
        <li>Later fact “{chosen?.text}” is valid from {decision.current_start}.</li>
      </ul>}
      <button disabled={busy} onClick={() => setDecision(null)}>Back</button>
      <button disabled={busy} onClick={() => void confirm()}>{busy ? 'Saving…' : 'Confirm'}</button>
    </div> : <>
      {item.kind === 'conflict' && <label>Resolution <select value={mode}
        onChange={e => { setMode(e.target.value as typeof mode); select(''); }}>
        <option value="deprecate">One fact was incorrect</option>
        <option value="transition">The situation changed</option></select></label>}
      <label>{mode === 'transition' ? 'Later fact' : 'Fact to keep'} <select value={selected} onChange={e => select(e.target.value)}>
        <option value="">Choose a fact</option>{item.facts.map((f,i) => <option key={f.id} value={f.id}>Fact {i + 1}</option>)}
      </select></label>
      {mode === 'transition' && <><label>Previous fact valid through <input value={end} placeholder="YYYY, YYYY-MM or YYYY-MM-DD"
        onChange={e => setEnd(e.target.value)} /></label>
        <label>Later fact valid from <input value={start} placeholder="YYYY, YYYY-MM or YYYY-MM-DD"
          onChange={e => setStart(e.target.value)} /></label></>}
      <div><button disabled={!chosen || (mode === 'transition' && (!end.trim() || !start.trim()))}
        onClick={() => setDecision({action: mode, selected_id: selected, ...(mode === 'transition' ?
          {previous_end:end.trim(), current_start:start.trim()} : {})})}>Review change</button>
        <button onClick={() => setDecision({action:'ignore'})}>Ignore</button></div>
    </>}
  </article>;
}

export function MaintenanceReview({
  onBack,
  onClose,
  embedded = false,
}: {
  onBack?: () => void;
  onClose: () => void;
  embedded?: boolean;
}) {
  const [pages, setPages] = useState([0]);
  const after = pages[pages.length - 1];
  const [version, refresh] = useState(0);
  const [page, setPage] = useState<MaintenancePage | null>(null);
  const [running, setRunning] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const hidden = usePageHidden();
  useEffect(() => {
    // 后台标签页暂停审计进度轮询，回前台立即重新读取当前页。
    if (hidden) return;
    const ctl = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const result = await api.maintenance(after, ctl.signal);
        if (ctl.signal.aborted) return;
        setPage(result);
        setError('');
        if (result.job.state === 'queued') timer = setTimeout(() => void read(), 1500);
      } catch (e) {
        if (!ctl.signal.aborted) setError(describeError(e));
      } finally {
        if (!ctl.signal.aborted) setRefreshing(false);
      }
    }
    void read();
    return () => { ctl.abort(); clearTimeout(timer); };
  }, [after, version, hidden]);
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
    ? 'Starting…'
    : job?.state === 'queued'
      ? 'Checking…'
      : job?.state === 'failed'
        ? 'Retry now'
        : 'Run check';
  const nextTime = job?.next_at && job.next_at * 1000 > Date.now() ? formatUnix(job.next_at) : null;
  const startedTime = formatUnix(job?.started_at);
  const completedTime = formatUnix(job?.completed_at);

  if (embedded) {
    return (
      <div className="maintenance-embedded">
        <div className="maintenance-embedded-bar">
          <span className="pending-meta" role="status">
            {!page && !error ? 'Loading suggestions…'
              : page ? (page.items.length === 0 ? 'No pending suggestions' : `${page.items.length}${page.next != null ? '+' : ''} suggestions`) : ''}
          </span>
          <button type="button" disabled={refreshing} onClick={() => { setRefreshing(true); refresh(n => n + 1); }}>
            {refreshing ? 'Refreshing…' : 'Refresh'}
          </button>
        </div>
        {error && <p role="alert">{error}</p>}
        <div className="maintenance-list">{page?.items.map(item => <Suggestion key={item.id} item={item}
          onResolved={() => { setPage(p => p && {...p, items:p.items.filter(v => v.id !== item.id)}); refresh(n => n + 1); }} />)}
          {page && !page.items.length && <p>No maintenance suggestions on this page.</p>}</div>
        {(pages.length > 1 || page?.next != null) && (
          <footer>{pages.length > 1 && <button onClick={() => navigate(pages.slice(0,-1))}>Previous page</button>}
            {page?.next != null && <button onClick={() => navigate([...pages, page.next!])}>Next page</button>}</footer>
        )}
      </div>
    );
  }

  return <CommandDialog title="Maintenance suggestions" className="command-panel pending-review pending-drawer"
    overlayClass="pending-drawer-overlay" onClose={onClose}>
    <header className="pending-header"><div>{onBack && <button onClick={onBack}>← Pending</button>}
      <h2 className="confirm-title">Maintenance suggestions</h2></div>
      <button className="icon-button" aria-label="Close maintenance" onClick={onClose}>×</button></header>
    <div className="maintenance-status-card" data-state={job?.state ?? 'loading'}>
      <div className="maintenance-controls">
        <button className={job?.state === 'failed' ? 'maintenance-retry' : undefined}
          disabled={running || !job || job.state === 'queued'} onClick={() => void run()}>
          {actionLabel}
        </button>
        <button disabled={refreshing} onClick={() => { setRefreshing(true); refresh(n => n + 1); }}>
          {refreshing ? 'Refreshing…' : 'Refresh'}
        </button>
      </div>
      {job && <p className="maintenance-summary" role="status">{describeJob(job)}</p>}
      {progress?.visible && (
        <div className="maintenance-progress">
          <div className="maintenance-progress-bar" role="progressbar"
            aria-label="Maintenance progress"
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
          <div><dt>State</dt><dd>{maintenanceStateLabel[job.state] ?? job.state}</dd></div>
          <div><dt>Audit cursor</dt><dd>{job.through != null ? `${job.cursor} / ${job.through}` : job.cursor}</dd></div>
          {job.checked != null && <div><dt>Checked</dt><dd>{job.checked}</dd></div>}
          <div><dt>Pending</dt><dd>{page.items.length}{page.next != null ? '+' : ''}</dd></div>
          {job.suggestions_found != null && <div><dt>Found (last run)</dt><dd>{job.suggestions_found}</dd></div>}
          {(job.failures ?? 0) > 0 && <div><dt>Failures</dt><dd>{job.failures}</dd></div>}
          {startedTime && <div><dt>Started</dt><dd>{startedTime}</dd></div>}
          {completedTime && job.state === 'completed' && <div><dt>Completed</dt><dd>{completedTime}</dd></div>}
          {nextTime && <div><dt>{job.state === 'failed' ? 'Next retry' : 'Next check'}</dt><dd>{nextTime}</dd></div>}
        </dl>
      )}
    </div>
    {error && <p role="alert">{error}</p>}
    {!page && !error && <p role="status">Loading suggestions…</p>}
    <div className="maintenance-list">{page?.items.map(item => <Suggestion key={item.id} item={item}
      onResolved={() => { setPage(p => p && {...p, items:p.items.filter(v => v.id !== item.id)}); refresh(n => n + 1); }} />)}
      {page && !page.items.length && <p>No maintenance suggestions on this page.</p>}</div>
    <footer>{pages.length > 1 && <button onClick={() => navigate(pages.slice(0,-1))}>Previous page</button>}
      {page?.next != null && <button onClick={() => navigate([...pages, page.next!])}>Next page</button>}</footer>
  </CommandDialog>;
}
