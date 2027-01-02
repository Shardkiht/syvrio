import { useEffect, useRef, useState } from 'react';
import { api } from '../../api/client';
import { describeError } from '../../shared/errors';
import { CheckIcon } from '../../shared/Icons';
import { PanelRefreshButton } from '../../shared/PanelButtons';
import { useT } from '../../shared/i18n';
import { FeedbackMessage, type ActionFeedback } from '../../shared/ActionFeedback';
import type {
  NgrokCandidateScore,
  NgrokRouteKey,
  NgrokRouteRuntime,
  RemoteSettingsResponse,
} from '../../types';
import './remote-settings.css';

const FALLBACK_REGION_KEYS: readonly string[] = [
  'ap',
  'jp',
  'au',
  'in',
  'us-cal-1',
  'us',
  'eu',
  'sa',
];
const KNOWN_ROUTE_LABELS: Readonly<Record<string, string>> = {
  '': 'Auto',
  ap: 'Singapore (ap)',
  jp: 'Tokyo (jp)',
  au: 'Sydney (au)',
  in: 'Mumbai (in)',
  'us-cal-1': 'California (us-cal-1)',
  us: 'Ohio (us)',
  eu: 'Frankfurt (eu)',
  sa: 'São Paulo (sa)',
};
const STATE_LABELS: Record<NgrokRouteRuntime['state'], string> = {
  idle: 'Idle',
  probing: 'Probing',
  pending_idle: 'Waiting for idle',
  switching: 'Switching',
  cooldown: 'Cooldown',
};
const POLLING_STATES: ReadonlySet<NgrokRouteRuntime['state']> = new Set(['probing', 'pending_idle', 'switching']);
const POLL_INTERVAL_MS = 2000;

function trimZeros(text: string): string {
  return text.replace(/\.0+$/, '').replace(/(\.\d*[1-9])0+$/, '$1');
}

function formatRuleNumber(value: number): string {
  return trimZeros(String(Math.round(value * 100) / 100));
}

function formatMs(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—';
  const rounded = Math.round(value * 10) / 10;
  return `${Number.isInteger(rounded) ? rounded : rounded.toFixed(1)} ms`;
}

function formatRate(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—';
  return `${Math.round(value * 100)}%`;
}

function formatSeconds(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—';
  return `${trimZeros(value.toFixed(2))} s`;
}

function formatTime(value: string | null | undefined): string {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
}

// 仅用于「综合最优」标签的展示；能否切换以后端的 switch_candidate 为准。
function scoreRank(score: NgrokCandidateScore): number | null {
  if (!score.reachable || score.penalized_until || score.effective_ms == null || !Number.isFinite(score.effective_ms)) return null;
  return score.effective_ms;
}

/** 设置面板的 Remote 分区：ngrok 线路优选、节点测速与热切状态。 */
export function RemoteSection({ active }: { active: boolean }) {
  const t = useT();
  const [data, setData] = useState<RemoteSettingsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [feedback, setFeedback] = useState<ActionFeedback | null>(null);
  const [pending, setPending] = useState<'save' | 'probe' | 'switch' | null>(null);
  const [reloadToken, setReloadToken] = useState(0);
  const requestRef = useRef(0);
  const pollInFlight = useRef(false);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const requestId = ++requestRef.current;
    setLoading(true);
    setLoadError('');
    void api.remoteSettings(controller.signal)
      .then((result) => {
        if (!controller.signal.aborted && requestId === requestRef.current) setData(result);
      })
      .catch((failure) => {
        if (!controller.signal.aborted && requestId === requestRef.current) {
          setLoadError(describeError(failure));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted && requestId === requestRef.current) setLoading(false);
      });
    return () => controller.abort();
  }, [active, reloadToken]);

  const busy = pending !== null;
  const controlsDisabled = busy || !data?.configured;
  const runtime = data?.runtime ?? null;
  const runtimeState: NgrokRouteRuntime['state'] = runtime?.state ?? 'idle';
  const currentKey: NgrokRouteKey = runtime?.current_key ?? '';
  const polling = Boolean(active && data?.share_active && POLLING_STATES.has(runtimeState));

  // 热切、空闲等待和重新测速期间轻量轮询运行态；页面隐藏或切出本页签时不再发请求。
  useEffect(() => {
    if (!polling || busy) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'hidden' || pollInFlight.current) return;
      pollInFlight.current = true;
      const requestId = requestRef.current;
      void api.remoteSettings()
        .then((next) => {
          if (!cancelled && mounted.current && requestId === requestRef.current) setData(next);
        })
        .catch(() => {
          // 轮询失败保留上一份状态，用户可手动测速或重试加载查看错误。
        })
        .finally(() => { pollInFlight.current = false; });
    }, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [polling, busy]);

  async function runAction(
    kind: 'save' | 'probe' | 'switch',
    work: () => Promise<RemoteSettingsResponse>,
    pendingMessage: string,
    done: string | ((result: RemoteSettingsResponse) => ActionFeedback),
  ) {
    if (pending !== null) return;
    // 写操作开始即让在途的加载/轮询结果失效，避免旧的 GET 回包覆盖稍后的新状态。
    requestRef.current += 1;
    setLoading(false);
    setPending(kind);
    setFeedback({ kind: 'pending', message: pendingMessage });
    try {
      const result = await work();
      if (!mounted.current) return;
      requestRef.current += 1;
      setLoading(false);
      setData(result);
      setFeedback(typeof done === 'function' ? done(result) : { kind: 'success', message: done });
    } catch (failure) {
      if (mounted.current) setFeedback({ kind: 'error', message: describeError(failure) });
    } finally {
      if (mounted.current) setPending(null);
    }
  }

  function routeLabel(key: NgrokRouteKey): string {
    const known = KNOWN_ROUTE_LABELS[key];
    return known ? t(known) : key;
  }

  function switchFeedback(result: RemoteSettingsResponse, previousKey: NgrokRouteKey): ActionFeedback {
    const outcome = result.probe_outcome;
    if (!outcome) {
      return { kind: 'warning', message: t('Switch result unavailable; check the current route above.') };
    }
    const route = routeLabel(outcome.target_key);
    switch (outcome.outcome) {
      case 'switched': {
        const latency = new Map<NgrokRouteKey, number | null | undefined>(
          result.scores.map((score) => [score.key, score.effective_ms]),
        );
        const before = latency.get(previousKey);
        const after = latency.get(outcome.target_key);
        return {
          kind: 'success',
          message: t('Switched to {route}.', { route })
            + (before != null && after != null ? t(' Effective latency {before} → {after}.', { before: formatMs(before), after: formatMs(after) }) : ''),
        };
      }
      case 'queued':
        return { kind: 'warning', message: t('Switch to {route} is queued; it happens after the interface has been idle for a few minutes.', { route }) };
      case 'failed':
        return {
          kind: 'error',
          message: t('Switch to {route} failed: {error} The current route is kept and {route} is not retried for 2 hours.', { route, error: outcome.error }),
        };
      default:
        if (outcome.reason === 'already_best') return { kind: 'warning', message: t('The current route is already the fastest.') };
        if (outcome.reason === 'no_candidate') return { kind: 'warning', message: t('No other route is usable right now; the current route is kept.') };
        return { kind: 'error', message: t('Route probe failed: {error}', { error: outcome.error }) };
    }
  }

  function updateSettings(body: { auto_route?: boolean; preferred_route?: NgrokRouteKey }) {
    void runAction(
      'save',
      () => api.updateRemoteSettings(body),
      t('Saving…'),
      t('Remote settings saved.'),
    );
  }

  function probeRoutes() {
    void runAction(
      'probe',
      () => api.probeRemoteRoutes(false),
      t('Testing routes…'),
      t('Route probe complete.'),
    );
  }

  function switchToFastest() {
    const previousKey = currentKey;
    void runAction(
      'switch',
      () => api.probeRemoteRoutes(true),
      t('Requesting route switch…'),
      (result) => switchFeedback(result, previousKey),
    );
  }

  const scoreByKey = new Map((data?.scores ?? []).map((score) => [score.key, score]));
  const candidateByKey = new Map((data?.candidates ?? []).map((candidate) => [candidate.key, candidate]));
  const regionKeys: string[] = [];
  const seenKeys = new Set<string>();
  const addRegionKey = (key: string | null | undefined) => {
    const trimmed = key?.trim();
    if (!trimmed || seenKeys.has(trimmed)) return;
    seenKeys.add(trimmed);
    regionKeys.push(trimmed);
  };
  for (const candidate of data?.candidates ?? []) addRegionKey(candidate.key);
  for (const score of data?.scores ?? []) addRegionKey(score.key);
  addRegionKey(data?.preferred_route);
  addRegionKey(runtime?.current_key);
  if (regionKeys.length === 0) {
    for (const key of FALLBACK_REGION_KEYS) addRegionKey(key);
  }
  const routeOptions: NgrokRouteKey[] = ['', ...regionKeys];
  // 测速后优先按后端排序（综合延迟由低到高）展示节点列表；未测速时保持候选顺序。
  const rowKeys: string[] = [];
  if (data && data.scores.length > 0) {
    const listed = new Set<string>();
    for (const score of data.scores) {
      if (score.key && !listed.has(score.key)) {
        listed.add(score.key);
        rowKeys.push(score.key);
      }
    }
    for (const key of regionKeys) {
      if (!listed.has(key)) rowKeys.push(key);
    }
  } else {
    rowKeys.push(...regionKeys);
  }
  let fastest: NgrokCandidateScore | null = null;
  let fastestRank: number | null = null;
  for (const score of data?.scores ?? []) {
    const rank = scoreRank(score);
    if (rank !== null && (fastestRank === null || rank < fastestRank)) {
      fastest = score;
      fastestRank = rank;
    }
  }
  const hasScores = Boolean(data && data.scores.length > 0);
  const switching = runtimeState === 'switching';
  // 能否切换、切到哪条，直接读后端判定，前端不再另算一套。
  const switchCandidate: NgrokRouteKey = runtime?.switch_candidate ?? '';
  const hasBetter = switchCandidate !== '';
  const lastHealth = runtime?.last_health ?? null;
  const hasSummary = Boolean(
    data?.scores_at || lastHealth || runtime?.last_switch_at || (runtime?.cooldown_remaining_s ?? 0) > 0,
  );

  return (
    <div className="settings-section remote-section" data-testid="settings-remote" hidden={!active}>
      <div className="remote-head">
        <div className="remote-head-row">
          <div className="settings-section-title">{t('Remote access')}</div>
          <div className="remote-head-actions">
            <div className="remote-feedback-slot">
              <FeedbackMessage feedback={feedback} />
            </div>
            <PanelRefreshButton
              refreshing={loading}
              resetKey={active ? 'remote-active' : 'remote-idle'}
              aria-label={t('Refresh remote status')}
              disabled={busy || loading}
              onClick={() => setReloadToken(value => value + 1)}
            />
          </div>
        </div>
        <p className="settings-hint">
          {t('ngrok tunnels switch with make-before-break: a new node tunnel starts and drains in-flight streams before the old node goes offline, so switching does not drop connections.')}
        </p>
      </div>

      {loadError && (
        <p className="provider-error remote-error" role="alert">
          <span>{loadError}</span>
          <button type="button" className="remote-inline-retry" disabled={loading} onClick={() => setReloadToken(value => value + 1)}>
            {t('Retry')}
          </button>
        </p>
      )}

      {loading && !data && <div className="empty" role="status">{t('Loading remote settings…')}</div>}

      {data && (
        <>
          <div className="remote-status" data-mode={data.share_active ? 'shared' : data.configured ? 'local' : 'unconfigured'} data-testid="remote-status">
            <div className="remote-readiness" data-testid="remote-readiness">
              <span className="remote-readiness-item">
                <span className="remote-readiness-label">{t('ngrok CLI')}</span>
                <span className="remote-tag" data-tone={data.ngrok_installed ? 'ok' : 'danger'}>
                  {t(data.ngrok_installed ? 'Installed' : 'Not installed')}
                </span>
              </span>
              <span className="remote-readiness-item">
                <span className="remote-readiness-label">{t('ngrok token')}</span>
                <span className="remote-tag" data-tone={data.ngrok_token_configured ? 'ok' : 'warn'}>
                  {t(data.ngrok_token_configured ? 'Detected' : 'Missing')}
                </span>
              </span>
              <span className="remote-readiness-item">
                <span className="remote-readiness-label">{t('Share config')}</span>
                <span className="remote-tag" data-tone={data.configured ? 'ok' : 'warn'}>
                  {t(data.configured ? 'Configured' : 'Not configured')}
                </span>
              </span>
              <span className="remote-readiness-item">
                <span className="remote-readiness-label">{t('Tunnel')}</span>
                <span className="remote-tag" data-tone={data.share_active ? 'accent' : 'muted'}>
                  {t(data.share_active ? 'Running' : 'Stopped')}
                </span>
              </span>
            </div>
            {!data.share_active ? (
              <div className="remote-status-local">
                <p className="remote-status-title">
                  {t(data.configured ? 'Local mode' : 'ngrok not configured')}
                </p>
                <p className="remote-status-copy">
                  {t(
                    data.configured
                      ? 'Running in local mode. Settings and latency tests can be saved now; live route switching takes effect after starting syvrio web share.'
                      : 'Configure ngrok sharing locally via syvrio web share --domain <domain> --github-id <id> before enabling route acceleration.',
                  )}
                </p>
                {data.domain && (
                  <p className="remote-status-domain">
                    <span>{t('Domain')}</span>
                    <strong>{data.domain}</strong>
                  </p>
                )}
              </div>
            ) : (
              <>
                <div className="remote-status-head">
                  <div className="remote-status-fields">
                    <div className="remote-status-item">
                      <span>{t('Current domain')}</span>
                      <strong>{data.domain || '—'}</strong>
                    </div>
                    <div className="remote-status-item">
                      <span>{t('Current route')}</span>
                      <strong>{currentKey ? routeLabel(currentKey) : '—'}</strong>
                    </div>
                  </div>
                  <div className="remote-badges">
                    {runtime && (
                      <span className="remote-badge" data-tone={runtime.pooling_supported ? 'accent' : 'muted'}>
                        {t(runtime.pooling_supported ? 'Zero-downtime pooling' : 'Fast fallback')}
                      </span>
                    )}
                    <span className="remote-badge" data-testid="remote-state" data-state={runtimeState} data-tone="state" role="status">
                      {t(STATE_LABELS[runtimeState])}
                    </span>
                  </div>
                </div>
                {runtime?.current_url && <p className="remote-status-url">{runtime.current_url}</p>}
                {runtime && (
                  <div className="remote-runtime-stats">
                    <span>{t('Active streams')}: <strong>{runtime.active_streams}</strong></span>
                    <span>{t('In flight')}: <strong>{runtime.in_flight}</strong></span>
                    {runtime.pending_target_key && (
                      <span>{t('Next route')}: <strong>{routeLabel(runtime.pending_target_key)}</strong></span>
                    )}
                  </div>
                )}
                {runtime?.last_error && <p className="provider-error" role="alert">{runtime.last_error}</p>}
              </>
            )}
          </div>

          <section className="remote-card" data-testid="remote-controls" data-disabled={!data.configured || undefined}>
            <div className="remote-card-head">
              <h3 className="remote-card-title">{t('Route acceleration')}</h3>
            </div>
            <div className="remote-switch-row">
              <button
                type="button"
                role="switch"
                className="remote-switch"
                aria-checked={data.auto_route}
                aria-label={t('Automatic route selection')}
                aria-busy={pending === 'save' || undefined}
                disabled={controlsDisabled}
                data-testid="remote-auto-route"
                onClick={() => { if (!controlsDisabled) updateSettings({ auto_route: !data.auto_route }); }}
              />
              <span className="remote-switch-label">{t('Automatic route selection')}</span>
            </div>
            <div
              className="setting-options remote-choices"
              role="radiogroup"
              aria-label={t('Preferred route')}
              onKeyDown={(event) => {
                if (controlsDisabled) return;
                const step = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 }[event.key];
                if (!step) return;
                event.preventDefault();
                const choices = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)'));
                const index = choices.indexOf(event.target as HTMLButtonElement);
                if (index < 0) return;
                const next = choices[(index + step + choices.length) % choices.length];
                next.focus();
                next.click();
              }}
            >
              {routeOptions.map((key) => {
                const selected = data.preferred_route === key;
                return (
                  <button
                    key={key || 'auto'}
                    type="button"
                    role="radio"
                    aria-checked={selected}
                    className="setting-choice remote-choice"
                    tabIndex={selected ? 0 : -1}
                    disabled={controlsDisabled}
                    data-testid={`remote-pref-${key || 'auto'}`}
                    onClick={() => {
                      if (controlsDisabled || selected) return;
                      updateSettings({ preferred_route: key });
                    }}
                  >
                    <span>{routeLabel(key)}</span>
                    <CheckIcon size={14} className={selected ? 'choice-check' : 'choice-check choice-check-idle'} />
                  </button>
                );
              })}
            </div>
            <p className="settings-hint">
              {!data.configured
                ? t('Configure ngrok sharing locally via syvrio web share --domain <domain> --github-id <id> before enabling route acceleration.')
                : runtime?.auto_rule
                  ? t(
                      'Selecting a specific region switches seamlessly while sharing. With automatic selection on, routes are re-checked every {interval} min and switched while idle when another route is at least {ratio}% and {ms} ms faster.',
                      {
                        interval: formatRuleNumber(runtime.auto_rule.check_interval_s / 60),
                        ratio: formatRuleNumber(runtime.auto_rule.improve_ratio * 100),
                        ms: formatRuleNumber(runtime.auto_rule.improve_min_ms),
                      },
                    )
                  : t('Selecting a specific region switches seamlessly while sharing. With automatic selection on, routes are re-checked periodically and switched while idle when another route is clearly faster.')}
            </p>
          </section>

          <section className="remote-card" data-testid="remote-latency">
            <div className="remote-card-head">
              <h3 className="remote-card-title">{t('Node latency and health')}</h3>
              <div className="remote-card-actions">
                <button
                  type="button"
                  className="remote-action"
                  disabled={busy}
                  aria-busy={pending === 'probe' || undefined}
                  data-testid="remote-probe"
                  onClick={() => { if (!busy) probeRoutes(); }}
                >
                  {t('Test routes')}
                </button>
                {data.share_active && (
                  <button
                    type="button"
                    className="remote-action remote-action-accent"
                    disabled={busy || switching || !hasBetter}
                    aria-busy={pending === 'switch' || undefined}
                    title={!hasBetter ? t(hasScores ? 'Current route is already the fastest or no other route is usable' : 'Test routes first to see whether a faster route exists') : undefined}
                    data-testid="remote-switch-fastest"
                    onClick={() => { if (!busy && !switching && hasBetter) switchToFastest(); }}
                  >
                    {t('Switch to fastest')}{switchCandidate ? ` · ${routeLabel(switchCandidate)}` : ''}
                  </button>
                )}
              </div>
            </div>

            <div className="remote-scores" data-testid="remote-scores">
              {rowKeys.map((key) => {
                const score = scoreByKey.get(key);
                const url = score?.url || candidateByKey.get(key)?.url || '';
                const cooling = Boolean(score?.penalized_until);
                const unreachable = Boolean(score && !score.reachable);
                const isCurrent = Boolean(currentKey === key);
                const isFastest = Boolean(fastest && fastest.key === key);
                return (
                  <div
                    className="remote-score"
                    key={key}
                    data-testid={`remote-score-${key}`}
                    data-unreachable={unreachable || undefined}
                  >
                    <div className="remote-score-identity">
                      <div className="remote-score-name-row">
                        <span className="remote-score-name">{routeLabel(key)}</span>
                        {isCurrent && <span className="remote-tag" data-tone="accent">{t('Current')}</span>}
                        {isFastest && <span className="remote-tag" data-tone="ok">{t('Fastest')}</span>}
                        {cooling && <span className="remote-tag" data-tone="warn">{t('Cooling down')}</span>}
                        {unreachable && <span className="remote-tag" data-tone="danger">{t('Unreachable')}</span>}
                      </div>
                      {url && <span className="remote-score-url">{url}</span>}
                      {score?.error && <span className="remote-score-error">{score.error}</span>}
                    </div>
                    <dl className="remote-metrics">
                      <div>
                        <dt>{t('Effective')}</dt>
                        <dd>{score ? formatMs(score.effective_ms) : '—'}</dd>
                      </div>
                      <div>
                        <dt>P50</dt>
                        <dd>{score ? formatMs(score.p50_ms) : '—'}</dd>
                      </div>
                      <div>
                        <dt>P90</dt>
                        <dd>{score ? formatMs(score.p90_ms) : '—'}</dd>
                      </div>
                      <div>
                        <dt>{t('Loss / stall')}</dt>
                        <dd>{score ? `${formatRate(score.failure_rate)} / ${formatRate(score.stall_rate)}` : '—'}</dd>
                      </div>
                    </dl>
                  </div>
                );
              })}
            </div>
            {!hasScores && (
              <p className="settings-hint remote-scores-hint">{t('Click Test routes to check latency for each region.')}</p>
            )}
            {hasSummary && (
              <div className="remote-summary" data-testid="remote-summary">
                {data.scores_at && (
                  <span>{t('Last probe')}: <strong>{formatTime(data.scores_at)}</strong></span>
                )}
                {lastHealth && (
                  <span>
                    {t('Health')}: <strong>{lastHealth.ok ? t('Healthy') : t('Degraded')}</strong>
                    {' · '}P50 {formatSeconds(lastHealth.p50_s)} · P90 {formatSeconds(lastHealth.p90_s)}
                  </span>
                )}
                {runtime?.last_switch_at && (
                  <span>{t('Last switch')}: <strong>{formatTime(runtime.last_switch_at)}</strong></span>
                )}
                {runtime && runtime.cooldown_remaining_s > 0 && (
                  <span>{t('Cooldown remaining')}: <strong>{runtime.cooldown_remaining_s}s</strong></span>
                )}
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
