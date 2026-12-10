import { describeError } from '../../shared/errors';
import { useEffect, useRef, useState } from 'react';
import type { DreamPanelState } from './commands';
import { formatLocalTimestamp } from '../../shared/time';
import { CommandDialog } from './CommandUI';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { CheckIcon, RefreshIcon } from '../../shared/Icons';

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

function describeRun(panel: DreamPanelState): string {
  if (panel.runHint) return panel.runHint;
  const reason = failureReason[panel.errorKind ?? ''] ?? 'The last attempt failed.';
  const retry = panel.state === 'queued' && (panel.retryAt || panel.failures || panel.errorKind);
  if (panel.state !== 'failed' && !retry) return runStatus[panel.state] ?? '';

  if (panel.state === 'failed') {
    const attempts = panel.failures && panel.failures > 1 ? ` after ${panel.failures} failed attempts` : '';
    return `Dream stopped${attempts}. ${reason}`;
  }
  if (panel.retryAt && panel.retryAt * 1000 > Date.now()) {
    const next = formatLocalTimestamp(new Date(panel.retryAt * 1000).toISOString());
    return `${reason} Next retry at ${next}.`;
  }
  return `${reason} A retry is pending.`;
}

function dreamProgress(panel: DreamPanelState): {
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
    parts.push(`${completed ? itemsTotal : itemsDone} / ${itemsTotal} items`);
  } else if (phaseTotal > 0) {
    parts.push(`${completed ? phaseTotal : phaseDone} / ${phaseTotal} items`);
  } else {
    parts.push('0 items');
  }
  if (panel.requests) {
    parts.push(`${panel.requests} ${panel.requests === 1 ? 'request' : 'requests'}`);
  }
  if (panel.proposed) {
    parts.push(`${panel.proposed} ${panel.proposed === 1 ? 'proposal' : 'proposals'}`);
  }
  return { visible: true, percent, indeterminate, active, profileDone, inferencesDone, summary: parts.join(' · ') };
}

export function DreamPanel({ panel, onPick, onClose }: {
  panel: DreamPanelState;
  onPick: (line: string, confirmed?: boolean) => Promise<unknown>;
  onClose: () => void;
}) {
  const [submitting, setSubmitting] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState('');
  const status = describeRun(panel);
  const loading = panel.state === 'loading';
  const progress = dreamProgress(panel);
  const onPickRef = useRef(onPick);
  const submittingRef = useRef(submitting);
  onPickRef.current = onPick;
  submittingRef.current = submitting;

  const waitingRetry = Boolean(panel.state === 'queued' && panel.retryAt && panel.retryAt * 1000 > Date.now());
  const queuedRetry = Boolean(panel.state === 'queued' && (panel.retryAt || panel.failures || panel.errorKind));
  const shouldPoll = (panel.state === 'running' || panel.state === 'queued') && !waitingRetry;
  const activeRun = panel.state === 'running' || (panel.state === 'queued' && !queuedRetry);
  const actionLabel = panel.state === 'paused'
    ? 'Resume Dream'
    : (panel.state === 'failed' || queuedRetry)
      ? 'Retry now'
      : 'Run Dream';
  const confirmPrompt = panel.state === 'paused'
    ? 'Resume the paused Dream run in the background?'
    : (panel.state === 'failed' || queuedRetry)
      ? 'Retry the existing Dream run now?'
      : 'Use your saved memories to update your profile and suggest inferences?';

  useEffect(() => {
    if (!shouldPoll) return;
    let inFlight = false;
    const timer = window.setInterval(() => {
      if (inFlight || submittingRef.current !== null) return;
      inFlight = true;
      void onPickRef.current('/dream status')
        .catch(() => {})
        .finally(() => { inFlight = false; });
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [shouldPoll]);

  async function pick(id: 'run' | 'status') {
    if (submitting !== null) return;
    setSubmitting(id);
    setError('');
    try {
      await (id === 'run' ? onPick('/dream run', true) : onPick('/dream status'));
      if (id === 'run') setConfirming(false);
    } catch (cause) {
      setError(describeError(cause));
    } finally {
      setSubmitting(null);
    }
  }

  return (
    <CommandDialog title="Dream" className="command-panel dream-panel" onClose={onClose}>
      <header className="dream-heading">
        <strong>Dream</strong>
        <button type="button" className="icon-button dream-refresh" aria-label="Refresh Dream status"
          title="Refresh Dream status" aria-busy={submitting === 'status' || undefined}
          disabled={loading} onClick={() => void pick('status')}>
          <RefreshIcon size={18} />
        </button>
      </header>
      {loading && <span role="status">Checking status…</span>}
      {submitting === 'status' && <span className="sr-only" role="status">Checking status…</span>}
      <div className="command-result-body">
        Dream uses your saved memories to update your profile and suggest inferences for review.
      </div>
      {progress.visible && (
        <div className="dream-progress" data-testid="dream-progress" data-state={panel.state}>
          <div className="dream-progress-head">
            <div className="dream-steps" aria-hidden="true">
              <span className="dream-step" data-done={progress.profileDone || undefined} data-active={(!progress.profileDone && progress.active) || undefined}>
                {progress.profileDone ? <CheckIcon size={13} /> : <span className="dream-step-num">1</span>}
                Profile
              </span>
              <span className="dream-step-arrow">→</span>
              <span className="dream-step" data-done={progress.inferencesDone || undefined} data-active={(progress.profileDone && !progress.inferencesDone && progress.active) || undefined}>
                {progress.inferencesDone ? <CheckIcon size={13} /> : <span className="dream-step-num">2</span>}
                Inferences
              </span>
            </div>
            <span className="dream-progress-pct" data-testid="dream-progress-pct">{progress.percent}%</span>
          </div>
          <div
            className="dream-progress-bar"
            role="progressbar"
            aria-label="Dream progress"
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
      {error && <div role="alert" className="confirm-message">{error}</div>}
      <div className="confirm-actions">
        <button type="button" onClick={onClose}>Close</button>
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
              placement="top"
              align="end"
              ariaLabel={`Confirm ${actionLabel}`}
              ariaDescribedBy="dream-confirm-message"
            >
              <span id="dream-confirm-message">{confirmPrompt}</span>
              <div className="confirm-popover-actions">
                <button type="button" disabled={submitting !== null} onClick={() => setConfirming(false)}>Cancel</button>
                <button type="button" className="is-primary" autoFocus disabled={submitting !== null}
                  onClick={() => void pick('run')}>
                  {submitting === 'run' ? <span role="status">Submitting…</span> : 'Confirm'}
                </button>
              </div>
            </ConfirmPopover>
          </span>
        )}
      </div>
    </CommandDialog>
  );
}
