import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { describeError } from '../../shared/errors';
import { api } from '../../api/client';
import { FeedbackMessage, type ActionFeedback } from '../../shared/ActionFeedback';
import { useT } from '../../shared/i18n';
import { RefreshIcon } from '../../shared/Icons';
import type { LlmUsageRange, LlmUsageResponse } from '../../types';
import './usage.css';

const RANGES: { key: LlmUsageRange; label: string }[] = [
  { key: 'today', label: 'Today' },
  { key: 'month', label: 'This month' },
  { key: 'all', label: 'All time' },
];

const SOURCE_LABELS: Record<string, string> = {
  chat: 'Chat',
  compaction: 'Compaction',
  distillation: 'Distillation',
  dream: 'Dream',
  maintenance: 'Maintenance',
  title: 'Title',
  context_fill: 'Context fill',
  background: 'Background',
};

function trimZeros(text: string): string {
  return text.replace(/\.0+$/, '').replace(/(\.\d*[1-9])0+$/, '$1');
}

/**
 * 大数量级自动缩写为 K / M / B，避免百万级 token 挤爆卡片和表格列宽；
 * 小于 10,000 保留精确千分位，发生缩写时返回精确值供 title 悬浮查看。
 */
export function formatUsageCount(value: number): { text: string; title?: string } {
  const safe = Number.isFinite(value) ? Math.max(0, Math.round(value)) : 0;
  const exact = safe.toLocaleString();
  if (safe < 10_000) return { text: exact };
  if (safe < 1_000_000) {
    const scaled = Math.round((safe / 1_000) * 10) / 10;
    if (scaled < 1_000) return { text: `${trimZeros(scaled.toFixed(1))}K`, title: exact };
  }
  if (safe < 1_000_000_000) {
    const scaled = Math.round((safe / 1_000_000) * 100) / 100;
    if (scaled < 1_000) return { text: `${trimZeros(scaled.toFixed(2))}M`, title: exact };
  }
  const scaled = Math.round((safe / 1_000_000_000) * 100) / 100;
  return { text: `${trimZeros(scaled.toFixed(2))}B`, title: exact };
}

function CountCell({ value }: { value: number }) {
  const formatted = formatUsageCount(value);
  return <td title={formatted.title}>{formatted.text}</td>;
}

/** 仅当文本因列宽不足实际发生省略截断时，才向 TooltipLayer 暴露完整名称。 */
function TruncatedName({ text, children }: { text: string; children: ReactNode }) {
  function syncTitle(el: HTMLSpanElement) {
    if (el.scrollWidth > el.clientWidth + 1) {
      el.setAttribute('title', text);
    } else {
      el.removeAttribute('title');
      el.removeAttribute('data-tooltip');
    }
  }
  return (
    <span
      className="usage-name-ellipsis"
      onPointerOver={(event) => syncTitle(event.currentTarget)}
      onFocus={(event) => syncTitle(event.currentTarget)}
    >
      {children}
    </span>
  );
}

function UsageTableCols() {
  return (
    <colgroup>
      <col className="usage-col-name" />
      <col className="usage-col-input" />
      <col className="usage-col-output" />
      <col className="usage-col-total" />
      <col className="usage-col-requests" />
    </colgroup>
  );
}

function Stat({ label, value, primary = false }: { label: string; value: number; primary?: boolean }) {
  const formatted = formatUsageCount(value);
  return (
    <div className={`usage-stat${primary ? ' is-primary' : ''}`}>
      <span className="usage-stat-label">{label}</span>
      <span className="usage-stat-value" title={formatted.title}>{formatted.text}</span>
    </div>
  );
}

/**
 * 设置面板的 Usage 分区：展示 GET /api/usage/llm 返回的 LLM token 用量。
 * 支持今日 / 本月 / 全部范围切换，按总计、单个供应商、单模型与调用来源聚合展示。
 */
export function UsageSection() {
  const t = useT();
  const [range, setRange] = useState<LlmUsageRange>('month');
  const [usage, setUsage] = useState<LlmUsageResponse | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [feedback, setFeedback] = useState<ActionFeedback | null>(null);
  const inFlight = useRef<AbortController | null>(null);
  const refreshControl = useRef<HTMLButtonElement>(null);
  const earliestStop = useRef(1);

  const load = useCallback(async (target: LlmUsageRange, manual = false) => {
    inFlight.current?.abort();
    const controller = new AbortController();
    inFlight.current = controller;
    setBusy(true);
    setError('');
    if (manual) {
      setRefreshing(true);
      setFeedback({ kind: 'pending', message: t('Refreshing usage…') });
    } else {
      setRefreshing(false);
      setFeedback(null);
    }
    try {
      setUsage(await api.llmUsage(target, controller.signal));
      if (!controller.signal.aborted && manual) {
        setFeedback({ kind: 'success', message: t('Usage refreshed.') });
      }
    } catch (failure) {
      // 卸载或被下一次切换/刷新顶掉时静默放弃，不把过期结果写回界面。
      if (!controller.signal.aborted) {
        setError(describeError(failure));
        if (manual) setFeedback(null);
      }
    } finally {
      if (!controller.signal.aborted) {
        setBusy(false);
        setRefreshing(false);
      }
    }
  }, [t]);

  useEffect(() => {
    void load(range, false);
    return () => inFlight.current?.abort();
  }, [load, range]);

  // 复用 SettingsPanel 的刷新旋转动画模板：即使本地查询几毫秒返回，也至少完整平滑转满一圈再停在原位。
  useLayoutEffect(() => {
    const spin = refreshControl.current?.querySelector('svg')?.getAnimations?.()[0];
    if (!spin?.effect) return;
    if (refreshing && spin.playState === 'finished') spin.currentTime = 0;
    const duration = Number(spin.effect.getTiming().duration) || 900;
    const turns = Number(spin.currentTime || 0) / duration;
    if (refreshing) {
      earliestStop.current = Math.ceil(turns) + 1;
      spin.effect.updateTiming({ iterations: Infinity });
      spin.play();
    } else if (spin.playState === 'running') {
      spin.effect.updateTiming({ iterations: Math.max(earliestStop.current, Math.ceil(turns)) });
    }
  }, [refreshing]);

  const loading = busy && !usage;
  // 切换范围时旧范围的数字不再对应新选中的按钮：先显示加载过渡态，避免静默展示过期数据。
  const switching = busy && usage !== null && usage.range !== range;
  const providers = [...(usage?.by_provider ?? [])].sort((a, b) => b.total_tokens - a.total_tokens);
  const models = [...(usage?.by_model ?? [])].sort((a, b) => b.total_tokens - a.total_tokens);
  const sources = [...(usage?.by_source ?? [])].sort((a, b) => b.total_tokens - a.total_tokens);
  const headers = [t('Input tokens'), t('Output tokens'), t('Total tokens'), t('Requests')];

  return (
    <div className="settings-section usage-section" data-testid="settings-usage">
      <div className="usage-head">
        <div className="usage-title-group">
          <div className="settings-section-title">{t('Usage')}</div>
          <p className="settings-hint usage-hint">{t('LLM token usage recorded on this device.')}</p>
        </div>
        <div className="usage-controls">
          <div className="usage-ranges" role="group" aria-label={t('Usage range')}>
            {RANGES.map((item) => (
              <button
                key={item.key}
                type="button"
                className={`usage-range-btn${range === item.key ? ' is-active' : ''}`}
                aria-pressed={range === item.key}
                data-testid={`usage-range-${item.key}`}
                onClick={() => setRange(item.key)}
              >
                {t(item.label)}
              </button>
            ))}
          </div>
          <button
            ref={refreshControl}
            type="button"
            className="usage-refresh icon-button"
            aria-label={t('Refresh usage')}
            title={t('Refresh usage')}
            aria-busy={refreshing}
            disabled={busy}
            aria-disabled={busy || refreshing}
            data-testid="usage-refresh"
            onClick={() => void load(range, true)}
          >
            <RefreshIcon size={20} />
          </button>
        </div>
      </div>

      <FeedbackMessage feedback={feedback} />

      {error && (
        <p className="provider-error usage-error" role="alert" data-testid="settings-usage-error">
          <span>{error}</span>
          <button type="button" disabled={busy} onClick={() => void load(range, true)}>{t('Retry')}</button>
        </p>
      )}

      {loading && <div className="empty" role="status">{t('Loading usage…')}</div>}
      {switching && (
        <div className="empty usage-switching" role="status" aria-busy="true" data-testid="usage-loading">
          {t('Loading usage…')}
        </div>
      )}

      {usage && !loading && !switching && (
        <div className="usage-body" aria-busy={busy}>
          <div className="usage-summary" data-testid="usage-totals">
            <Stat label={t('Total tokens')} value={usage.total.total_tokens} primary />
            <Stat label={t('Input tokens')} value={usage.total.prompt_tokens} />
            <Stat label={t('Output tokens')} value={usage.total.completion_tokens} />
            <Stat label={t('Requests')} value={usage.total.requests} />
          </div>

          <section className="usage-block">
            <h3 className="usage-block-title">{t('By provider')}</h3>
            {providers.length === 0 ? (
              <p className="settings-hint" role="status">{t('No usage recorded yet.')}</p>
            ) : (
              <div className="usage-table-wrap">
                <table className="usage-table">
                  <UsageTableCols />
                  <thead>
                    <tr>
                      <th scope="col">{t('Provider')}</th>
                      {headers.map((label) => <th key={label} scope="col">{label}</th>)}
                    </tr>
                  </thead>
                  <tbody>
                    {providers.map((row) => (
                      <tr key={row.provider} data-testid={`usage-provider-${row.provider}`}>
                        <th scope="row">
                          <TruncatedName text={row.provider}>{row.provider}</TruncatedName>
                        </th>
                        <CountCell value={row.prompt_tokens} />
                        <CountCell value={row.completion_tokens} />
                        <CountCell value={row.total_tokens} />
                        <CountCell value={row.requests} />
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="usage-block">
            <h3 className="usage-block-title">{t('By model')}</h3>
            {models.length === 0 ? (
              <p className="settings-hint" role="status">{t('No usage recorded yet.')}</p>
            ) : (
              <div className="usage-table-wrap">
                <table className="usage-table">
                  <UsageTableCols />
                  <thead>
                    <tr>
                      <th scope="col">{t('Model')}</th>
                      {headers.map((label) => <th key={label} scope="col">{label}</th>)}
                    </tr>
                  </thead>
                  <tbody>
                    {models.map((row) => {
                      const fullModel = `${row.provider}/${row.model}`;
                      return (
                        <tr key={fullModel} data-testid={`usage-model-${row.provider}-${row.model}`}>
                          <th scope="row">
                            <TruncatedName text={fullModel}>
                              <span className="usage-model-provider">{row.provider}/</span>
                              <span className="usage-model-name">{row.model}</span>
                            </TruncatedName>
                          </th>
                          <CountCell value={row.prompt_tokens} />
                          <CountCell value={row.completion_tokens} />
                          <CountCell value={row.total_tokens} />
                          <CountCell value={row.requests} />
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="usage-block">
            <h3 className="usage-block-title">{t('By source')}</h3>
            {sources.length === 0 ? (
              <p className="settings-hint" role="status">{t('No usage recorded yet.')}</p>
            ) : (
              <div className="usage-table-wrap">
                <table className="usage-table">
                  <UsageTableCols />
                  <thead>
                    <tr>
                      <th scope="col">{t('Source')}</th>
                      {headers.map((label) => <th key={label} scope="col">{label}</th>)}
                    </tr>
                  </thead>
                  <tbody>
                    {sources.map((row) => {
                      const sourceLabel = t(SOURCE_LABELS[row.source] ?? row.source);
                      return (
                        <tr key={row.source} data-testid={`usage-source-${row.source}`}>
                          <th scope="row">
                            <TruncatedName text={sourceLabel}>{sourceLabel}</TruncatedName>
                          </th>
                          <CountCell value={row.prompt_tokens} />
                          <CountCell value={row.completion_tokens} />
                          <CountCell value={row.total_tokens} />
                          <CountCell value={row.requests} />
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
