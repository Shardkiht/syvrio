import { useCallback, useEffect, useRef, useState } from 'react';
import { describeError } from '../../shared/errors';
import { api } from '../../api/client';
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

function count(value: number): string {
  return value.toLocaleString();
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="usage-stat">
      <span className="usage-stat-label">{label}</span>
      <span className="usage-stat-value">{count(value)}</span>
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
  const inFlight = useRef<AbortController | null>(null);

  const load = useCallback(async (target: LlmUsageRange) => {
    inFlight.current?.abort();
    const controller = new AbortController();
    inFlight.current = controller;
    setBusy(true);
    setError('');
    try {
      setUsage(await api.llmUsage(target, controller.signal));
    } catch (failure) {
      // 卸载或被下一次切换/刷新顶掉时静默放弃，不把过期结果写回界面。
      if (!controller.signal.aborted) setError(describeError(failure));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }, []);

  useEffect(() => {
    void load(range);
    return () => inFlight.current?.abort();
  }, [load, range]);

  const loading = busy && !usage;
  const providers = [...(usage?.by_provider ?? [])].sort((a, b) => b.total_tokens - a.total_tokens);
  const models = [...(usage?.by_model ?? [])].sort((a, b) => b.total_tokens - a.total_tokens);
  const sources = [...(usage?.by_source ?? [])].sort((a, b) => b.total_tokens - a.total_tokens);
  const headers = [t('Input tokens'), t('Output tokens'), t('Total tokens'), t('Requests')];

  return (
    <div className="settings-section usage-section" data-testid="settings-usage">
      <div className="usage-head">
        <div className="settings-section-title">{t('Usage')}</div>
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
            type="button"
            className="usage-refresh icon-button"
            aria-label={t('Refresh usage')}
            title={t('Refresh usage')}
            aria-busy={busy}
            disabled={busy}
            data-testid="usage-refresh"
            onClick={() => void load(range)}
          >
            <RefreshIcon size={20} />
          </button>
        </div>
      </div>
      <p className="settings-hint">{t('LLM token usage recorded on this device.')}</p>

      {error && (
        <p className="provider-error usage-error" role="alert" data-testid="settings-usage-error">
          <span>{error}</span>
          <button type="button" disabled={busy} onClick={() => void load(range)}>{t('Retry')}</button>
        </p>
      )}

      {loading && <div className="empty" role="status">{t('Loading usage…')}</div>}

      {usage && !loading && (
        <>
          <div className="usage-summary" data-testid="usage-totals">
            <Stat label={t('Total tokens')} value={usage.total.total_tokens} />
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
                  <thead>
                    <tr>
                      <th scope="col">{t('Provider')}</th>
                      {headers.map((label) => <th key={label} scope="col">{label}</th>)}
                    </tr>
                  </thead>
                  <tbody>
                    {providers.map((row) => (
                      <tr key={row.provider} data-testid={`usage-provider-${row.provider}`}>
                        <th scope="row">{row.provider}</th>
                        <td>{count(row.prompt_tokens)}</td>
                        <td>{count(row.completion_tokens)}</td>
                        <td>{count(row.total_tokens)}</td>
                        <td>{count(row.requests)}</td>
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
                  <thead>
                    <tr>
                      <th scope="col">{t('Model')}</th>
                      {headers.map((label) => <th key={label} scope="col">{label}</th>)}
                    </tr>
                  </thead>
                  <tbody>
                    {models.map((row) => (
                      <tr key={`${row.provider}/${row.model}`} data-testid={`usage-model-${row.provider}-${row.model}`}>
                        <th scope="row">{row.provider}/{row.model}</th>
                        <td>{count(row.prompt_tokens)}</td>
                        <td>{count(row.completion_tokens)}</td>
                        <td>{count(row.total_tokens)}</td>
                        <td>{count(row.requests)}</td>
                      </tr>
                    ))}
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
                  <thead>
                    <tr>
                      <th scope="col">{t('Source')}</th>
                      {headers.map((label) => <th key={label} scope="col">{label}</th>)}
                    </tr>
                  </thead>
                  <tbody>
                    {sources.map((row) => (
                      <tr key={row.source} data-testid={`usage-source-${row.source}`}>
                        <th scope="row">{t(SOURCE_LABELS[row.source] ?? row.source)}</th>
                        <td>{count(row.prompt_tokens)}</td>
                        <td>{count(row.completion_tokens)}</td>
                        <td>{count(row.total_tokens)}</td>
                        <td>{count(row.requests)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
