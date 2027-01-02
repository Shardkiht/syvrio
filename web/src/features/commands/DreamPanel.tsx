import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { useCallback, useEffect, useRef, useState } from 'react';
import type { DreamPanelState } from './commands';
import { formatLocalTimestamp } from '../../shared/time';
import { CommandDialog } from './CommandUI';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { CheckIcon } from '../../shared/Icons';
import { PanelRefreshButton } from '../../shared/PanelButtons';

const POLL_MS = 3000;

const runStatus: Record<string, string> = {
  queued: 'Dream is queued to run in the background.',
  running: 'Dream is running in the background.',
  idle: 'Ready to run.',
  paused: 'Dream is paused.',
  cancelled: 'The last run was cancelled.',
  completed: 'The last run finished.',
};

const failureReason: Record<string, string> = {
  DreamOutputTruncated: 'The model reached its output limit.',
  ValidationError: 'The last model response failed validation.',
  TimeoutError: 'The last attempt timed out.',
  RateLimitError: 'The provider rate-limited the last request.',
};

type TFunc = (text: string, params?: Record<string, string | number>) => string;

function describeRun(panel: DreamPanelState, t: TFunc): string {
  if (panel.runHint) return panel.runHint;
  const reason = t(failureReason[panel.errorKind ?? ''] ?? 'The last attempt failed.');
  const retry = panel.state === 'queued' && (panel.retryAt || panel.failures || panel.errorKind);
  if (panel.state !== 'failed' && !retry) return runStatus[panel.state] ? t(runStatus[panel.state]) : '';

  if (panel.state === 'failed') {
    return panel.failures && panel.failures > 1
      ? t('Dream stopped after {count} failed attempts. {reason}', { count: panel.failures, reason })
      : t('Dream stopped. {reason}', { reason });
  }
  if (panel.retryAt && panel.retryAt * 1000 > Date.now()) {
    const next = formatLocalTimestamp(new Date(panel.retryAt * 1000).toISOString());
    return t('{reason} Next retry at {next}.', { reason, next });
  }
  return t('{reason} A retry is pending.', { reason });
}

function dreamProgress(panel: DreamPanelState, t: TFunc): {
  visible: boolean;
  percent: number;
  indeterminate: boolean;
  active: boolean;
  profileDone: boolean;
  inferencesDone: boolean;
  summary: string;
} {
  const active = panel.state === 'running' || panel.state === 'queued';
  const completed = panel.state === 'completed';
  const visible = active || completed || panel.state === 'paused' || panel.state === 'failed';
  if (!visible) {
    return { visible: false, percent: 0, indeterminate: false, active: false, profileDone: false, inferencesDone: false, summary: '' };
  }
  const itemsDone = panel.itemsDone ?? 0;
  const itemsTotal = panel.itemsTotal ?? 0;
  const phaseDone = panel.phaseDone ?? 0;
  const phaseTotal = panel.phaseTotal ?? 0;
  const inHypotheses = panel.phase === 'hypotheses';
  const profileDone = completed || inHypotheses;
  const inferencesDone = completed;

  let percent: number;
  if (completed) {
    percent = 100;
  } else if (itemsTotal > 0) {
    percent = Math.min(99, Math.round((itemsDone / itemsTotal) * 100));
  } else if (inHypotheses) {
    percent = phaseTotal > 0 ? Math.min(99, 50 + Math.round((phaseDone / phaseTotal) * 50)) : 50;
  } else if (phaseTotal > 0 && phaseDone > 0) {
    percent = Math.min(50, Math.round((phaseDone / phaseTotal) * 50));
  } else {
    percent = 0;
  }

  const indeterminate = active && percent === 0;
  const parts: string[] = [];
  if (itemsTotal > 0) {
    parts.push(t('{done} / {total} items', { done: completed ? itemsTotal : itemsDone, total: itemsTotal }));
  } else if (phaseTotal > 0) {
    parts.push(t('{done} / {total} items', { done: completed ? phaseTotal : phaseDone, total: phaseTotal }));
  } else {
    parts.push(t('0 items'));
  }
  if (panel.requests) {
    parts.push(panel.requests === 1 ? t('1 request') : t('{count} requests', { count: panel.requests }));
  }
  if (panel.proposed) {
    parts.push(panel.proposed === 1 ? t('1 proposal') : t('{count} proposals', { count: panel.proposed }));
  }
  return { visible: true, percent, indeterminate, active, profileDone, inferencesDone, summary: parts.join(' · ') };
}

export function DreamPanel({ panel, onPick, onClose }: {
  panel: DreamPanelState;
  onPick: (line: string, confirmed?: boolean) => Promise<unknown>;
  onClose: () => void;
}) {
  const t = useT();
  const [submitting, setSubmitting] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState('');
  const [pollError, setPollError] = useState('');
  const [retryDueAt, setRetryDueAt] = useState<number | null>(null);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const status = describeRun(panel, t);
  const loading = panel.state === 'loading';
  const progress = dreamProgress(panel, t);
  const onPickRef = useRef(onPick);
  const submittingRef = useRef(submitting);
  onPickRef.current = onPick;
  submittingRef.current = submitting;

  // 后台轮询失败时展示非阻塞提示，成功拿到状态后清空。
  const pollStatus = useCallback(async () => {
    try {
      await onPickRef.current('/dream status');
      if (mounted.current) setPollError('');
    } catch (cause) {
      if (mounted.current) setPollError(describeError(cause));
    }
  }, []);

  const retryAtSeconds = panel.state === 'queued' ? panel.retryAt ?? null : null;
  const waitingRetry = Boolean(
    retryAtSeconds && retryAtSeconds * 1000 > Date.now() && retryDueAt !== retryAtSeconds,
  );
  const queuedRetry = Boolean(panel.state === 'queued' && (panel.retryAt || panel.failures || panel.errorKind));
  const shouldPoll = (panel.state === 'running' || panel.state === 'queued') && !waitingRetry;
  const activeRun = panel.state === 'running' || (panel.state === 'queued' && !queuedRetry);
  const actionLabel = panel.state === 'paused'
    ? t('Resume Dream')
    : (panel.state === 'failed' || queuedRetry)
      ? t('Retry now')
      : t('Run Dream');
  const confirmPrompt = panel.state === 'paused'
    ? t('Resume the paused Dream run in the background?')
    : (panel.state === 'failed' || queuedRetry)
      ? t('Retry the existing Dream run now?')
      : t('Use your saved memories to update your profile and suggest inferences?');

  useEffect(() => {
    if (!shouldPoll) return;
    let inFlight = false;
    const timer = window.setInterval(() => {
      if (inFlight || submittingRef.current !== null) return;
      inFlight = true;
      void pollStatus().finally(() => { inFlight = false; });
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [shouldPoll, pollStatus]);

  useEffect(() => {
    if (panel.state !== 'queued') setRetryDueAt(null);
  }, [panel.state]);

  // 等待下次重试时停掉高频轮询，到点只唤回一次状态查询并恢复常规轮询。
  useEffect(() => {
    if (!waitingRetry || !retryAtSeconds) return;
    const delay = Math.max(0, retryAtSeconds * 1000 - Date.now());
    const timer = window.setTimeout(() => {
      setRetryDueAt(retryAtSeconds);
      if (submittingRef.current === null) void pollStatus();
    }, Math.min(delay, 2_147_483_647));
    return () => window.clearTimeout(timer);
  }, [waitingRetry, retryAtSeconds, pollStatus]);

  async function pick(id: 'run' | 'status') {
    if (submitting !== null) return;
    setSubmitting(id);
    setError('');
    try {
      await (id === 'run' ? onPick('/dream run', true) : onPick('/dream status'));
      if (id === 'run') setConfirming(false);
      else setPollError('');
    } catch (cause) {
      setError(describeError(cause));
    } finally {
      setSubmitting(null);
    }
  }

  return (
    <CommandDialog title={t('Dream')} className="command-panel dream-panel" onClose={onClose}>
      <header className="dream-heading">
        <strong>{t('Dream')}</strong>
        <PanelRefreshButton className="dream-refresh" refreshing={submitting === 'status'}
          aria-label={t('Refresh Dream status')}
          disabled={loading} onClick={() => void pick('status')} />
      </header>
      {loading && <span role="status">{t('Checking status…')}</span>}
      {submitting === 'status' && <span className="sr-only" role="status">{t('Checking status…')}</span>}
      <div className="command-result-body">
        {t('Dream uses your saved memories to update your profile and suggest inferences for review.')}
      </div>
      {progress.visible && (
        <div className="dream-progress" data-testid="dream-progress" data-state={panel.state}>
          <div className="dream-progress-head">
            <div className="dream-steps" aria-hidden="true">
              <span className="dream-step" data-done={progress.profileDone || undefined} data-active={(!progress.profileDone && progress.active) || undefined}>
                {progress.profileDone ? <CheckIcon size={13} /> : <span className="dream-step-num">1</span>}
                {t('Profile')}
              </span>
              <span className="dream-step-arrow">→</span>
              <span className="dream-step" data-done={progress.inferencesDone || undefined} data-active={(progress.profileDone && !progress.inferencesDone && progress.active) || undefined}>
                {progress.inferencesDone ? <CheckIcon size={13} /> : <span className="dream-step-num">2</span>}
                {t('Inferences')}
              </span>
            </div>
            <span className="dream-progress-pct" data-testid="dream-progress-pct">{progress.percent}%</span>
          </div>
          <div
            className="dream-progress-bar"
            role="progressbar"
            aria-label={t('Dream progress')}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={progress.percent}
            aria-valuetext={`${progress.percent}% · ${progress.summary}`}
          >
            {progress.indeterminate
              ? <span className="dream-progress-sweep" />
              : <span className="dream-progress-fill" style={{ width: `${progress.percent}%` }} />}
          </div>
          <div className="dream-progress-meta" data-testid="dream-progress-meta">{progress.summary}</div>
        </div>
      )}
      {panel.receipt && <p className="action-feedback" data-kind="success" role="status">{panel.receipt}</p>}
      {status && <div className="confirm-message" aria-live="polite">{status}</div>}
      {(error || pollError) && <div role="alert" className="confirm-message">{error || pollError}</div>}
      <div className="confirm-actions">
        <button type="button" onClick={onClose}>{t('Close')}</button>
        {!activeRun && (
          <span className="confirm-anchor">
            <button type="button" className="dream-run" autoFocus disabled={loading || submitting !== null || panel.canRun === false}
              aria-expanded={confirming}
              onClick={() => { setError(''); setConfirming(open => !open); }}>
              {actionLabel}
            </button>
            <ConfirmPopover
              open={confirming}
              onDismiss={() => setConfirming(false)}
              busy={submitting !== null}
              placement="bottom"
              align="end"
              ariaLabel={t('Confirm {action}', { action: actionLabel })}
              ariaDescribedBy="dream-confirm-message"
            >
              <span id="dream-confirm-message">{confirmPrompt}</span>
              <div className="confirm-popover-actions">
                <button type="button" disabled={submitting !== null} onClick={() => setConfirming(false)}>{t('Cancel')}</button>
                <button type="button" className="is-primary" autoFocus disabled={submitting !== null}
                  onClick={() => void pick('run')}>
                  {submitting === 'run' ? <span role="status">{t('Submitting…')}</span> : t('Confirm')}
                </button>
              </div>
            </ConfirmPopover>
          </span>
        )}
      </div>
    </CommandDialog>
  );
}
