import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api } from '../../api/client';
import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { CheckIcon, ChevronDownIcon, RefreshIcon } from '../../shared/Icons';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { SurfacePresence } from '../../shared/SurfacePresence';
import { formatLocalTimestamp } from '../../shared/time';
import { usePageHidden } from '../../shared/usePageHidden';
import type { BackgroundStatus, DreamJobStatus, MaintenanceJob } from '../../types';
import { CommandDialog, moveOption } from './CommandUI';
import './background.css';

const POLL_MS = 3000;

const INTERVAL_PRESETS: ReadonlyArray<{ hours: number; label: string }> = [
  { hours: 12, label: 'Every 12 hours' },
  { hours: 24, label: 'Every day' },
  { hours: 72, label: 'Every 3 days' },
  { hours: 168, label: 'Every 7 days' },
  { hours: 336, label: 'Every 14 days' },
  { hours: 720, label: 'Every 30 days' },
];

type TFunc = (text: string, params?: Record<string, string | number>) => string;

function formatIntervalLabel(hours: number, t: TFunc): string {
  const preset = INTERVAL_PRESETS.find(item => item.hours === hours);
  if (preset) return t(preset.label);
  if (hours >= 24 && hours % 24 === 0) {
    const days = hours / 24;
    return days === 1 ? t('Every day') : t('Every {days} days', { days });
  }
  return t('Every {hours}h', { hours });
}

function intervalOptions(current: number | undefined, t: TFunc): ReadonlyArray<{ hours: number; label: string }> {
  const base = INTERVAL_PRESETS.map(item => ({ hours: item.hours, label: t(item.label) }));
  if (!current || !Number.isFinite(current) || current <= 0) return base;
  if (INTERVAL_PRESETS.some(item => item.hours === current)) return base;
  return [...base, { hours: current, label: formatIntervalLabel(current, t) }]
    .sort((a, b) => a.hours - b.hours);
}

function IntervalPicker({
  id,
  label,
  value,
  disabled,
  onChange,
}: {
  id: string;
  label: string;
  value: number;
  disabled: boolean;
  onChange: (hours: number) => void;
}) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const options = intervalOptions(value, t);
  const currentLabel = formatIntervalLabel(value, t);

  useLayoutEffect(() => {
    if (open) menu.current?.querySelector<HTMLButtonElement>('[aria-checked="true"]')?.focus();
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const dismiss = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('pointerdown', dismiss);
    return () => document.removeEventListener('pointerdown', dismiss);
  }, [open]);

  useEffect(() => {
    if (disabled && open) setOpen(false);
  }, [disabled, open]);

  function close() {
    setOpen(false);
    trigger.current?.focus();
  }

  return (
    <div
      ref={root}
      className="bg-interval-picker"
      onBlur={event => {
        if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false);
      }}
    >
      <button
        ref={trigger}
        type="button"
        className="bg-interval-trigger"
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        disabled={disabled}
        onClick={() => setOpen(current => !current)}
        onKeyDown={event => {
          if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            event.preventDefault();
            setOpen(true);
          }
        }}
      >
        <span>{currentLabel}</span>
        <ChevronDownIcon size={14} />
      </button>
      <SurfacePresence>
        {open && (
          <div
            key={id}
            id={id}
            ref={menu}
            className="model-type-menu bg-interval-menu"
            role="menu"
            aria-label={label}
            onKeyDown={event => {
              const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button'));
              if (event.key === 'Escape') {
                event.preventDefault();
                event.stopPropagation();
                close();
              } else if (event.key === 'Home' || event.key === 'End') {
                event.preventDefault();
                items[event.key === 'Home' ? 0 : items.length - 1]?.focus();
              } else {
                moveOption(event, items);
              }
            }}
          >
            {options.map(opt => (
              <button
                key={opt.hours}
                type="button"
                role="menuitemradio"
                tabIndex={-1}
                aria-checked={opt.hours === value}
                onClick={() => { onChange(opt.hours); close(); }}
              >
                <span>{opt.label}</span>
                {opt.hours === value && <CheckIcon size={15} />}
              </button>
            ))}
          </div>
        )}
      </SurfacePresence>
    </div>
  );
}

const ERROR_TEXT: Record<string, string> = {
  DreamOutputTruncated: 'The model reached its output limit.',
  ValidationError: 'The last model response failed validation.',
  TimeoutError: 'The last attempt timed out.',
  RateLimitError: 'The provider rate-limited the last request.',
};

function formatUnix(seconds?: number | null): string | null {
  if (!seconds || !Number.isFinite(seconds)) return null;
  return formatLocalTimestamp(new Date(seconds * 1000).toISOString());
}

function dreamProgress(job: DreamJobStatus, t: TFunc) {
  const active = job.state === 'running' || job.state === 'queued';
  const completed = job.state === 'completed';
  const visible = active || completed || job.state === 'paused' || job.state === 'failed';
  if (!visible) return { visible: false, percent: 0, indeterminate: false, profileDone: false, inferencesDone: false, summary: '' };
  const total = job.items_total ?? 0;
  const done = Math.min(job.items_done ?? 0, total);
  const percent = completed ? 100 : total > 0 ? Math.min(99, Math.round((done / total) * 100)) : 0;
  const indeterminate = active && total === 0;
  const profileDone = completed || job.phase === 'hypotheses';
  const inferencesDone = completed;
  const parts: string[] = [];
  if (total > 0) parts.push(t('{done} / {total} items', { done: completed ? total : done, total }));
  if (job.requests) parts.push(job.requests === 1 ? t('1 request') : t('{count} requests', { count: job.requests }));
  if (job.proposed) parts.push(job.proposed === 1 ? t('1 proposal') : t('{count} proposals', { count: job.proposed }));
  return { visible: true, percent, indeterminate, profileDone, inferencesDone, summary: parts.join(' · ') };
}

function dreamDescription(job: DreamJobStatus, t: TFunc): string {
  if (job.pause_reason === 'budget_disabled') return t('Paused because dream.default_budget is 0.');
  if (job.pause_reason === 'budget_exhausted') return t('Used its request budget for this burst. Will auto-resume or run manually.');
  if (job.pause_reason === 'output_limit') return t('The model reached its output limit. Retry to continue this batch.');
  const reason = (job.error && ERROR_TEXT[job.error] ? t(ERROR_TEXT[job.error]) : null)
    || (job.error ? t('Last error: {error}.', { error: job.error }) : t('The last attempt failed.'));
  const retry = job.state === 'queued' && (job.retry_at || job.failures || job.error);
  if (job.state === 'failed') {
    return job.failures && job.failures > 1
      ? t('Stopped after {count} failed attempts. {reason}', { count: job.failures, reason })
      : t('Stopped. {reason}', { reason });
  }
  if (retry) {
    const next = job.retry_at && job.retry_at * 1000 > Date.now() ? formatUnix(job.retry_at) : null;
    return next ? t('{reason} Next retry at {next}.', { reason, next }) : t('{reason} A retry is pending.', { reason });
  }
  if (job.state === 'running') return t('Updating your profile and suggesting inferences.');
  if (job.state === 'queued') return t('Queued to run in the background.');
  if (job.state === 'completed') return t('The last run finished.');
  if (job.state === 'paused') return t('Dream is paused.');
  return t('Ready to summarize your profile and suggest inferences.');
}

function maintenanceProgress(job: MaintenanceJob) {
  if (job.state !== 'queued' && job.state !== 'failed') {
    return { visible: false, percent: 0, indeterminate: false };
  }
  const through = job.through ?? 0;
  const start = job.start_cursor ?? 0;
  const span = through - start;
  if (span <= 0) return { visible: job.state === 'queued', percent: 0, indeterminate: true };
  const done = Math.max(0, Math.min(span, job.cursor - start));
  return { visible: true, percent: Math.round((done / span) * 100), indeterminate: false };
}

function maintenanceDescription(job: MaintenanceJob, t: TFunc): string {
  if (job.state === 'queued') {
    return job.through != null
      ? t('Checking memories · Audit {cursor} / {through}', { cursor: job.cursor, through: job.through })
      : t('Checking memories…');
  }
  if (job.state === 'failed') {
    const reason = (job.error && ERROR_TEXT[job.error] ? t(ERROR_TEXT[job.error]) : null)
      || (job.error ? t('Check failed ({error}).', { error: job.error }) : t('The last check failed.'));
    const retry = job.next_at && job.next_at * 1000 > Date.now() ? formatUnix(job.next_at) : null;
    return retry ? t('{reason} Next retry at {next}.', { reason, next: retry }) : t('{reason} A retry is pending.', { reason });
  }
  if (job.state === 'completed') {
    return job.checked === 0 ? t('No new memories to check since the last run.') : t('The last check finished.');
  }
  return t('Ready to scan saved memories for duplicates and conflicts.');
}

function badgeTone(state: string): 'running' | 'attention' | 'done' | 'idle' {
  if (state === 'running' || state === 'queued') return 'running';
  if (state === 'failed' || state === 'paused') return 'attention';
  if (state === 'completed') return 'done';
  return 'idle';
}

export function BackgroundPanel({
  onClose,
  onOpenInbox,
  onChanged,
}: {
  onClose: () => void;
  onOpenInbox: (tab: 'facts' | 'inferences' | 'suggestions') => void;
  onChanged?: () => void;
}) {
  const t = useT();
  const [status, setStatus] = useState<BackgroundStatus | null>(null);
  const [error, setError] = useState('');
  const [refreshing, setRefreshing] = useState(false);
  const spinTimer = useRef<number | null>(null);
  const mounted = useRef(true);
  const [busy, setBusy] = useState<'dream' | 'maintenance' | 'distillation' | null>(null);
  const [savingTask, setSavingTask] = useState<'dream' | 'maintenance' | 'distillation' | null>(null);
  const [confirmDream, setConfirmDream] = useState(false);
  const hidden = usePageHidden();

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (spinTimer.current !== null) window.clearTimeout(spinTimer.current);
    };
  }, []);

  const load = useCallback(async (signal?: AbortSignal) => {
    try {
      const next = await api.backgroundStatus(signal);
      if (signal?.aborted) return;
      setStatus(prev => (prev && JSON.stringify(prev) === JSON.stringify(next) ? prev : next));
      setError('');
    } catch (cause) {
      if (!signal?.aborted) setError(describeError(cause));
    }
  }, []);

  const handleRefresh = useCallback(async () => {
    if (refreshing) return;
    setRefreshing(true);
    const startedAt = performance.now();
    await load();
    onChanged?.();
    const remaining = Math.max(0, 600 - (performance.now() - startedAt));
    if (remaining === 0) {
      if (mounted.current) setRefreshing(false);
      return;
    }
    if (spinTimer.current !== null) window.clearTimeout(spinTimer.current);
    spinTimer.current = window.setTimeout(() => {
      spinTimer.current = null;
      if (mounted.current) setRefreshing(false);
    }, remaining);
  }, [load, onChanged, refreshing]);

  const anyActive = Boolean(
    status && (
      status.dream.state === 'running' || status.dream.state === 'queued'
      || status.maintenance.state === 'queued'
      || status.distillation.state === 'running' || status.distillation.state === 'queued'
    ),
  );

  useEffect(() => {
    if (hidden) return;
    const ctl = new AbortController();
    void load(ctl.signal);
    return () => ctl.abort();
  }, [hidden, load]);

  useEffect(() => {
    if (hidden || !anyActive) return;
    const ctl = new AbortController();
    let inFlight = false;
    const timer = window.setInterval(() => {
      if (inFlight) return;
      inFlight = true;
      void load(ctl.signal).finally(() => { inFlight = false; });
    }, POLL_MS);
    return () => { ctl.abort(); window.clearInterval(timer); };
  }, [anyActive, hidden, load]);

  async function updateSchedule(
    task: 'dream' | 'maintenance' | 'distillation',
    patch: { enabled?: boolean; interval_hours?: number },
  ) {
    if (savingTask !== null) return;
    setSavingTask(task);
    setError('');
    try {
      const next = await api.updateBackgroundSchedule(task, patch);
      setStatus(next);
      onChanged?.();
    } catch (cause) {
      setError(describeError(cause));
    } finally {
      setSavingTask(null);
    }
  }

  async function runDream() {
    if (busy) return;
    setBusy('dream');
    setError('');
    try {
      await api.runCommand({ line: '/dream run', session_id: null, confirmed: true });
      setConfirmDream(false);
      await load();
      onChanged?.();
    } catch (cause) {
      setError(describeError(cause));
    } finally {
      setBusy(null);
    }
  }

  async function runMaintenance() {
    if (busy) return;
    setBusy('maintenance');
    setError('');
    try {
      await api.runMaintenance();
      await load();
      onChanged?.();
    } catch (cause) {
      setError(describeError(cause));
    } finally {
      setBusy(null);
    }
  }

  async function retryDistillation() {
    if (busy) return;
    setBusy('distillation');
    setError('');
    try {
      await api.retryDistillation();
      await load();
      onChanged?.();
    } catch (cause) {
      setError(describeError(cause));
    } finally {
      setBusy(null);
    }
  }

  const dream = status?.dream;
  const dreamProg = dream ? dreamProgress(dream, t) : null;
  const dreamQueuedRetry = Boolean(dream?.state === 'queued' && (dream.retry_at || dream.failures || dream.error));
  const dreamActive = Boolean(dream && (dream.state === 'running' || (dream.state === 'queued' && !dreamQueuedRetry)));
  const dreamActionLabel = dream?.state === 'paused' ? t('Resume Dream')
    : (dream?.state === 'failed' || dreamQueuedRetry) ? t('Retry now') : t('Run Dream');

  const maint = status?.maintenance;
  const maintProg = maint ? maintenanceProgress(maint) : null;
  const maintActionLabel = busy === 'maintenance' ? t('Starting…')
    : maint?.state === 'queued' ? t('Checking…')
    : maint?.state === 'failed' ? t('Retry now') : t('Run check');

  const dist = status?.distillation;
  const distDesc = !dist ? ''
    : dist.state === 'running'
      ? t('Extracting facts from recent chats ({count} in queue).', { count: dist.queued })
      : dist.state === 'failed'
        ? (dist.error && dist.next_retry_at
          ? t('{count} session(s) failed extraction ({error}). Next retry at {next}.', { count: dist.failed, error: dist.error, next: formatUnix(dist.next_retry_at) ?? '' })
          : dist.error
            ? t('{count} session(s) failed extraction ({error}).', { count: dist.failed, error: dist.error })
            : dist.next_retry_at
              ? t('{count} session(s) failed extraction. Next retry at {next}.', { count: dist.failed, next: formatUnix(dist.next_retry_at) ?? '' })
              : t('{count} session(s) failed extraction.', { count: dist.failed }))
        : dist.queued > 0
          ? t('{count} session(s) queued for fact extraction.', { count: dist.queued })
          : t('All recent chats have been distilled.');

  return (
    <CommandDialog title={t('Background tasks')} className="command-panel background-panel" overlayClass="fixed-panel-overlay" onClose={onClose}>
      <header className="bg-panel-head">
        <div>
          <h2 className="confirm-title">{t('Background tasks')}</h2>
          <p className="bg-panel-sub">{t('Monitor automatic memory jobs and retry interrupted runs.')}</p>
        </div>
        <div className="bg-panel-head-actions">
          <button
            type="button"
            className="icon-button bg-refresh"
            aria-label={t('Refresh background tasks')}
            title={t('Refresh')}
            aria-busy={refreshing || undefined}
            onClick={() => { void handleRefresh(); }}
          >
            <RefreshIcon size={18} />
          </button>
          <button type="button" className="icon-button" aria-label={t('Close background tasks')} onClick={onClose}>×</button>
        </div>
      </header>

      {error && <p className="bg-error" role="alert">{error}</p>}
      {!status && !error && <p className="bg-loading" role="status">{t('Loading background tasks…')}</p>}

      {status && dream && maint && dist && (
        <div className="bg-cards">
          {/* 1. Dream */}
          <section className="bg-card" data-testid="bg-card-dream">
            <div className="bg-card-head">
              <div className="bg-card-title">
                <h3>{t('Dream')}</h3>
                <span className={`bg-badge is-${badgeTone(dream.state)}`}>{t(dream.state)}</span>
              </div>
              <div className="bg-card-actions">
                {(dream.proposed ?? 0) > 0 && (
                  <button type="button" onClick={() => onOpenInbox('inferences')}>
                    {t('Inferences ({count})', { count: dream.proposed ?? 0 })}
                  </button>
                )}
                {!dreamActive && (
                  <span className="confirm-anchor">
                    <button type="button" className={dream.state === 'failed' || dreamQueuedRetry ? 'is-primary' : undefined}
                      disabled={!dream.can_run || busy !== null}
                      aria-expanded={confirmDream}
                      onClick={() => setConfirmDream(open => !open)}>
                      {dreamActionLabel}
                    </button>
                    <ConfirmPopover
                      open={confirmDream}
                      onDismiss={() => setConfirmDream(false)}
                      busy={busy === 'dream'}
                      placement="bottom"
                      align="end"
                      ariaLabel={t('Confirm {action}', { action: dreamActionLabel })}
                    >
                      <p>{t('Start or resume Dream in the background?')}</p>
                      <div className="confirm-popover-actions">
                        <button type="button" disabled={busy !== null} onClick={() => setConfirmDream(false)}>{t('Cancel')}</button>
                        <button type="button" className="is-primary" autoFocus disabled={busy !== null} onClick={() => void runDream()}>
                          {busy === 'dream' ? t('Starting…') : t('Confirm')}
                        </button>
                      </div>
                    </ConfirmPopover>
                  </span>
                )}
              </div>
            </div>
            <p className="bg-card-desc" data-tone={dream.state === 'failed' ? 'danger' : undefined}>
              {dreamDescription(dream, t)}
            </p>
            {dreamProg?.visible && (
              <div className="bg-progress">
                <div className="bg-steps" aria-hidden="true">
                  <span className="bg-step" data-done={dreamProg.profileDone || undefined}>
                    {dreamProg.profileDone ? <CheckIcon size={12} /> : <span className="bg-step-num">1</span>}
                    {t('Profile')}
                  </span>
                  <span className="bg-step-sep">→</span>
                  <span className="bg-step" data-done={dreamProg.inferencesDone || undefined}>
                    {dreamProg.inferencesDone ? <CheckIcon size={12} /> : <span className="bg-step-num">2</span>}
                    {t('Inferences')}
                  </span>
                  <span className="bg-progress-right">
                    {dreamProg.summary && <span className="bg-progress-meta">{dreamProg.summary}</span>}
                    {!dreamProg.indeterminate && <span className="bg-pct">{dreamProg.percent}%</span>}
                  </span>
                </div>
                <div className="bg-bar" role="progressbar" aria-label={t('Dream progress')}
                  aria-valuemin={0} aria-valuemax={100}
                  aria-valuenow={dreamProg.indeterminate ? undefined : dreamProg.percent}>
                  <span className={dreamProg.indeterminate ? 'bg-bar-fill is-indeterminate' : 'bg-bar-fill'}
                    style={dreamProg.indeterminate ? undefined : { width: `${dreamProg.percent}%` }} />
                </div>
              </div>
            )}
            <div className="bg-schedule">
              <button
                type="button"
                role="switch"
                className="bg-switch"
                aria-checked={dream.enabled}
                aria-label={t('Automatic Dream')}
                disabled={savingTask !== null}
                onClick={() => void updateSchedule('dream', { enabled: !dream.enabled })}
              >
                <span className="bg-switch-track" aria-hidden="true"><span className="bg-switch-thumb" /></span>
                <span>{t('Auto')}</span>
              </button>
              <div className="bg-interval">
                <span>{t('Interval')}</span>
                <IntervalPicker
                  id="bg-dream-interval-menu"
                  label={t('Dream interval')}
                  value={dream.interval_hours ?? 168}
                  disabled={savingTask !== null || !dream.enabled}
                  onChange={hours => void updateSchedule('dream', { interval_hours: hours })}
                />
              </div>
              {savingTask === 'dream' && <span className="bg-saving" role="status">{t('Saving…')}</span>}
            </div>
            <dl className="bg-stats">
              <div><dt>{t('Schedule')}</dt><dd>{dream.enabled ? (formatUnix(dream.next_at) ?? formatIntervalLabel(dream.interval_hours ?? 168, t)) : t('Disabled')}</dd></div>
              {dream.requests != null && dream.requests > 0 && <div><dt>{t('Requests')}</dt><dd>{dream.requests}</dd></div>}
              {dream.remaining_requests != null && dream.state !== 'idle' && dream.state !== 'completed' && (
                <div><dt>{t('Budget left')}</dt><dd>{dream.remaining_requests}</dd></div>
              )}
              {dream.proposed != null && dream.proposed > 0 && <div><dt>{t('Proposed')}</dt><dd>{dream.proposed}</dd></div>}
              {(dream.failures ?? 0) > 0 && <div><dt>{t('Failures')}</dt><dd>{dream.failures}</dd></div>}
            </dl>
          </section>

          {/* 2. Maintenance */}
          <section className="bg-card" data-testid="bg-card-maintenance">
            <div className="bg-card-head">
              <div className="bg-card-title">
                <h3>{t('Maintenance')}</h3>
                <span className={`bg-badge is-${badgeTone(maint.state)}`}>
                  {t(maint.state === 'queued' ? 'running' : maint.state)}
                </span>
              </div>
              <div className="bg-card-actions">
                {(maint.pending_count ?? 0) > 0 && (
                  <button type="button" onClick={() => onOpenInbox('suggestions')}>
                    {t('Suggestions ({count})', { count: maint.pending_count ?? 0 })}
                  </button>
                )}
                <button
                  type="button"
                  className={maint.state === 'failed' ? 'is-primary' : undefined}
                  disabled={busy !== null || maint.state === 'queued'}
                  onClick={() => void runMaintenance()}
                >
                  {maintActionLabel}
                </button>
              </div>
            </div>
            <p className="bg-card-desc" data-tone={maint.state === 'failed' ? 'danger' : undefined}>
              {maintenanceDescription(maint, t)}
            </p>
            {maintProg?.visible && (
              <div className="bg-progress">
                <div className="bg-bar-row">
                  <div className="bg-bar" role="progressbar" aria-label={t('Maintenance progress')}
                    aria-valuemin={0} aria-valuemax={100}
                    aria-valuenow={maintProg.indeterminate ? undefined : maintProg.percent}>
                    <span className={maintProg.indeterminate ? 'bg-bar-fill is-indeterminate' : 'bg-bar-fill'}
                      style={maintProg.indeterminate ? undefined : { width: `${maintProg.percent}%` }} />
                  </div>
                  {!maintProg.indeterminate && <span className="bg-pct">{maintProg.percent}%</span>}
                </div>
              </div>
            )}
            <div className="bg-schedule">
              <button
                type="button"
                role="switch"
                className="bg-switch"
                aria-checked={maint.enabled !== false}
                aria-label={t('Automatic Maintenance')}
                disabled={savingTask !== null}
                onClick={() => void updateSchedule('maintenance', { enabled: maint.enabled === false })}
              >
                <span className="bg-switch-track" aria-hidden="true"><span className="bg-switch-thumb" /></span>
                <span>{t('Auto')}</span>
              </button>
              <div className="bg-interval">
                <span>{t('Interval')}</span>
                <IntervalPicker
                  id="bg-maintenance-interval-menu"
                  label={t('Maintenance interval')}
                  value={maint.interval_hours ?? 168}
                  disabled={savingTask !== null || maint.enabled === false}
                  onChange={hours => void updateSchedule('maintenance', { interval_hours: hours })}
                />
              </div>
              {savingTask === 'maintenance' && <span className="bg-saving" role="status">{t('Saving…')}</span>}
            </div>
            <dl className="bg-stats">
              <div><dt>{t('Schedule')}</dt><dd>{maint.enabled === false ? t('Disabled') : (maint.next_at && maint.next_at * 1000 > Date.now() ? formatUnix(maint.next_at) : formatIntervalLabel(maint.interval_hours ?? 168, t))}</dd></div>
              <div><dt>{t('Audit')}</dt><dd>{maint.through != null ? `${maint.cursor} / ${maint.through}` : maint.cursor}</dd></div>
              {maint.checked != null && <div><dt>{t('Checked')}</dt><dd>{maint.checked}</dd></div>}
              <div><dt>{t('Pending')}</dt><dd>{maint.pending_count ?? 0}</dd></div>
              {maint.suggestions_found != null && <div><dt>{t('Found')}</dt><dd>{maint.suggestions_found}</dd></div>}
              {(maint.failures ?? 0) > 0 && <div><dt>{t('Failures')}</dt><dd>{maint.failures}</dd></div>}
              {formatUnix(maint.started_at) && <div><dt>{t('Started')}</dt><dd>{formatUnix(maint.started_at)}</dd></div>}
              {maint.state === 'completed' && formatUnix(maint.completed_at) && (
                <div><dt>{t('Completed')}</dt><dd>{formatUnix(maint.completed_at)}</dd></div>
              )}
            </dl>
          </section>

          {/* 3. Distillation */}
          <section className="bg-card bg-card--compact" data-testid="bg-card-distillation">
            <div className="bg-card-head">
              <div className="bg-card-title">
                <h3>{t('Distillation')}</h3>
                <span className={`bg-badge is-${badgeTone(dist.state)}`}>{t(dist.state)}</span>
              </div>
              {(dist.failed > 0 || dist.queued > 0) && (
                <div className="bg-card-actions">
                  <button type="button" onClick={() => onOpenInbox('facts')}>{t('Open Inbox')}</button>
                  {dist.failed > 0 && (
                    <button type="button" className="is-primary" disabled={busy !== null}
                      onClick={() => void retryDistillation()}>
                      {busy === 'distillation' ? t('Retrying…') : t('Retry now')}
                    </button>
                  )}
                </div>
              )}
            </div>
            <p className="bg-card-desc" data-tone={dist.state === 'failed' ? 'danger' : undefined}>
              {distDesc}
            </p>
            <div className="bg-schedule">
              <button
                type="button"
                role="switch"
                className="bg-switch"
                aria-checked={dist.enabled !== false}
                aria-label={t('Automatic Distillation')}
                disabled={savingTask !== null}
                onClick={() => void updateSchedule('distillation', { enabled: dist.enabled === false })}
              >
                <span className="bg-switch-track" aria-hidden="true"><span className="bg-switch-thumb" /></span>
                <span>{t('Auto')}</span>
              </button>
              {savingTask === 'distillation' && <span className="bg-saving" role="status">{t('Saving…')}</span>}
            </div>
            <dl className="bg-stats">
              <div><dt>{t('Queued')}</dt><dd>{dist.queued}</dd></div>
              {dist.failed > 0 && <div><dt>{t('Failed')}</dt><dd>{dist.failed}</dd></div>}
              {dist.max_failures > 0 && <div><dt>{t('Max retries')}</dt><dd>{dist.max_failures}</dd></div>}
              {dist.next_retry_at && <div><dt>{t('Next retry')}</dt><dd>{formatUnix(dist.next_retry_at)}</dd></div>}
            </dl>
          </section>
        </div>
      )}
    </CommandDialog>
  );
}
