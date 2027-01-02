import { describeError } from '../../shared/errors';
import { useLanguage, useT } from '../../shared/i18n';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api } from '../../api/client';
import { FeedbackMessage, type ActionFeedback } from '../../shared/ActionFeedback';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { RefreshIcon } from '../../shared/Icons';
import { useRefreshSpin } from '../../shared/useRefreshSpin';
import { formatLocalTimestamp } from '../../shared/time';
import type { SearchProviderInfo, SearchSettingsUpdate } from '../../types';

type KeyMode = 'set' | 'update' | 'remove';
type KeyEditor = { id: string; mode: KeyMode };

const keyLabels: Record<KeyMode, { submit: string; pending: string }> = {
  set: { submit: 'Save', pending: 'Saving key…' },
  update: { submit: 'Save', pending: 'Saving key…' },
  remove: { submit: 'Remove key', pending: 'Removing API key…' },
};

/** 路由区请求为某家供应商补 Key；保存后由路由区把它加入路由末尾。 */
export interface SearchKeyPrompt {
  id: string;
  /** 该供应商使用的共享凭据名；同凭据合并展示时用它定位代表卡。 */
  credentialName?: string;
  note: string;
}

const PAUSE_REASONS: Record<string, string> = {
  official_quota_exhausted: 'Quota exhausted',
  insufficient_credits: 'Out of credits',
};

/** 后端记录的暂停原因是稳定标识：认识的译成短语，其余去掉下划线直接展示。 */
function pauseText(reason: string, t: (text: string) => string): string {
  const known = PAUSE_REASONS[reason];
  if (known) return t(known);
  const text = reason.replaceAll('_', ' ');
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : t('Paused');
}

function clock(seconds: number): string {
  return formatLocalTimestamp(new Date(seconds * 1000).toISOString());
}

function noun(total: number, word: 'search' | 'fetch'): string {
  return `${word}${total === 1 ? '' : 'es'}`;
}

type QuotaState = 'known' | 'ready';

/**
 * 额度与本月实耗：仅对支持官方额度接口或已有响应头额度快照的供应商展示进度条与刷新按钮；
 * 没有额度来源的供应商不画占位灰条，只保留清晰易读的本月实耗统计。
 */
function QuotaBlock({ provider, busy, onRefresh }: {
  provider: SearchProviderInfo;
  busy: boolean;
  onRefresh: () => void;
}) {
  const t = useT();
  const language = useLanguage();
  const refreshControl = useRefreshSpin(busy, provider.quota_supported);
  const quota = provider.quota;
  const showQuota = provider.quota_supported || quota !== null;
  // 只返回余额、没有总额（limit）的接口（如 You.com 预付余额、仅响应头给出剩余额度）
  // 画不了百分比：不画进度条、不显示「/ 总额」，只展示余额。美分金额按美元格式化。
  const money = quota?.unit === 'usd_cents';
  const hasLimit = quota?.limit != null;
  const amount = (value: number | null | undefined) =>
    value == null ? '—' : money ? `$${(value / 100).toFixed(2)}` : String(value);
  const percent = quota?.limit && quota.remaining !== null
    ? Math.max(0, Math.min(100, quota.remaining / quota.limit * 100))
    : null;
  const low = percent !== null && percent <= 10;
  const state: QuotaState = quota ? 'known' : 'ready';
  const waitingText = busy
    ? t('Fetching quota…')
    : !provider.has_key
      ? t('Add an API key to view quota.')
      : t('Quota not fetched yet.');

  return (
    <div className="search-metrics" data-has-quota={showQuota} data-testid={`search-quota-${provider.id}`}>
      {showQuota && (
        <div className="search-quota">
          <div className="search-quota-head">
            {quota ? (
              <div className="search-quota-summary">
                <span className="search-quota-label">{t('Remaining')}</span>{' '}
                <strong className="search-quota-value">{amount(quota.remaining)}</strong>
                {hasLimit && <span className="search-quota-total"> / {amount(quota.limit)}</span>}
                {quota.window && <span className="search-quota-extra">{t(' · window {window}', { window: quota.window })}</span>}
                {quota.reset_at !== null && (
                  <span className="search-quota-extra">{t(' · resets at {time}', { time: clock(quota.reset_at) })}</span>
                )}
              </div>
            ) : (
              <div className="search-quota-hint" data-testid={`search-quota-hint-${provider.id}`}>
                {waitingText}
              </div>
            )}
            {provider.quota_supported && (
              <button
                ref={refreshControl}
                type="button"
                className="search-refresh refresh-spin"
                disabled={busy || !provider.has_key}
                aria-busy={busy}
                aria-label={t('Refresh {provider} quota', { provider: provider.label })}
                title={provider.has_key ? undefined : t('Add an API key to query the official quota API')}
                onClick={onRefresh}
              >
                <RefreshIcon size={13} />
                <span>{t('Refresh')}</span>
              </button>
            )}
          </div>
          {hasLimit && (
            <div
              className="search-quota-bar"
              role="progressbar"
              aria-label={t('Remaining quota')}
              data-state={state}
              data-low={low || undefined}
              aria-valuemin={0}
              aria-valuemax={quota?.limit ?? undefined}
              aria-valuenow={quota?.remaining ?? undefined}
              aria-valuetext={quota ? undefined : waitingText}
            >
              <span style={{ width: percent === null ? '0%' : `${percent}%` }} />
            </div>
          )}
        </div>
      )}
      <div className="search-usage-row">
        <div className="search-usage" data-testid={`search-usage-${provider.id}`}>
          <span className="search-usage-label">{t('This month')}</span>
          <span className="search-usage-metric">
            {language === 'zh'
              ? <><strong>{provider.usage.search}</strong> 次搜索</>
              : <><strong>{provider.usage.search}</strong> {noun(provider.usage.search, 'search')}</>}
          </span>
          <span className="search-usage-sep" aria-hidden="true">·</span>
          <span className="search-usage-metric">
            {language === 'zh'
              ? <><strong>{provider.usage.fetch}</strong> 次抓取</>
              : <><strong>{provider.usage.fetch}</strong> {noun(provider.usage.fetch, 'fetch')}</>}
          </span>
        </div>
        {quota && (
          <div className="search-quota-meta" data-testid={`search-quota-meta-${provider.id}`}>
            {quota.source === 'upstream' ? t('Official quota API') : t('Rate-limit headers')} · {t('updated {time}', { time: clock(quota.at) })}
          </div>
        )}
      </div>
    </div>
  );
}

/**
 * 云端供应商的凭据、暂停与额度。只接收云端卡片：本地 daemon 与自托管服务没有 Key，
 * 不应出现在这里。Key 的增删改沿用 Providers 的内联编辑与确认交互。
 */
export function SearchCredentials({ providers, autoRefreshingIds, prompt, onPromptEnd, onSaved, onKeyRemoved, onProvider }: {
  providers: SearchProviderInfo[];
  autoRefreshingIds?: ReadonlySet<string>;
  prompt: SearchKeyPrompt | null;
  onPromptEnd: () => void;
  onSaved: (update: SearchSettingsUpdate, id: string) => void;
  onKeyRemoved: (id: string, update: SearchSettingsUpdate) => void;
  onProvider: (provider: SearchProviderInfo) => void;
}) {
  const t = useT();
  const [opened, setOpened] = useState<KeyEditor | null>(null);
  const [confirmKey, setConfirmKey] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<(ActionFeedback & { target: string }) | null>(null);
  const [refreshingIds, setRefreshingIds] = useState<ReadonlySet<string>>(() => new Set());
  const busy = feedback?.kind === 'pending';
  const opener = useRef<HTMLButtonElement | null>(null);
  const restoreFocus = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  // 路由区请求补 Key 时，这家供应商的输入框直接打开，直到请求结束。
  // 多个供应商共用凭据时合并卡只保留代表卡，因此先按 id 精确匹配，未命中再按 credential_name 找代表卡。
  const prompted = prompt
    ? providers.find((item) => item.id === prompt.id)
      ?? (prompt.credentialName ? providers.find((item) => item.credential_name === prompt.credentialName) : undefined)
    : undefined;
  const editor: KeyEditor | null = prompted
    ? { id: prompted.id, mode: prompted.has_key ? 'update' : 'set' }
    : opened;
  const editorKey = editor ? `${editor.id}:${editor.mode}` : '';
  // 输入内容绑定到具体的编辑器；换一家或换一种操作时自然清空。
  const [entry, setEntry] = useState({ key: '', value: '' });
  const value = entry.key === editorKey ? entry.value : '';

  function closeEditor() {
    setConfirmKey(null);
    if (prompted) onPromptEnd();
    else {
      restoreFocus.current = true;
      setOpened(null);
    }
  }

  function openEditor(provider: SearchProviderInfo, mode: KeyMode, button: HTMLButtonElement) {
    setFeedback(null);
    setConfirmKey(null);
    if (!prompted && editor?.id === provider.id && editor.mode === mode) {
      closeEditor();
      return;
    }
    opener.current = button;
    setOpened({ id: provider.id, mode });
  }

  useLayoutEffect(() => {
    if (!editorKey && restoreFocus.current) {
      restoreFocus.current = false;
      opener.current?.focus();
    }
  }, [editorKey]);

  async function apply(provider: SearchProviderInfo, mode: KeyMode) {
    const { id, label } = provider;
    if (busy || (mode !== 'remove' && !value.trim())) return;
    setFeedback({ target: id, kind: 'pending', message: t(keyLabels[mode].pending) });
    try {
      if (mode === 'remove') {
        const update = await api.deleteSearchProviderKey(id);
        // 删除后原按钮会消失，把焦点交给同一家供应商剩下的 Key 按钮。
        opener.current = opener.current?.closest('.provider-buttons')?.querySelector('button') ?? null;
        onKeyRemoved(id, update);
      } else {
        onSaved(await api.setSearchProviderKey(id, value.trim()), id);
      }
      closeEditor();
      setFeedback({
        target: id,
        kind: 'success',
        message: mode === 'remove'
          ? t('{provider} API key removed.', { provider: label })
          : t('{provider} API key saved.', { provider: label }),
      });
    } catch (failure) {
      setFeedback({ target: id, kind: 'error', message: describeError(failure) });
    }
  }

  async function resume(provider: SearchProviderInfo) {
    if (busy) return;
    setFeedback({ target: provider.id, kind: 'pending', message: t('Resuming…') });
    try {
      onSaved(await api.resumeSearchProvider(provider.id), provider.id);
      setFeedback({ target: provider.id, kind: 'success', message: t('{provider} resumed.', { provider: provider.label }) });
    } catch (failure) {
      setFeedback({ target: provider.id, kind: 'error', message: describeError(failure) });
    }
  }

  async function refresh(provider: SearchProviderInfo) {
    const { id } = provider;
    if (busy || refreshingIds.has(id)) return;
    setRefreshingIds((current) => {
      const next = new Set(current);
      next.add(id);
      return next;
    });
    try {
      const result = await api.refreshSearchQuota(id);
      if (!mounted.current) return;
      onProvider(result.provider);
      setFeedback({
        target: id,
        kind: result.supported ? 'success' : 'warning',
        message: result.supported
          ? t('Quota updated.')
          : t('This provider has no official quota API, so nothing was queried.'),
      });
    } catch (failure) {
      if (mounted.current) {
        setFeedback({ target: id, kind: 'error', message: describeError(failure) });
      }
    } finally {
      if (mounted.current) {
        setRefreshingIds((current) => {
          if (!current.has(id)) return current;
          const next = new Set(current);
          next.delete(id);
          return next;
        });
      }
    }
  }

  return (
    <div className="search-cards" data-testid="search-cards">
      {providers.map((provider) => {
        const { id, label } = provider;
        const mode = editor?.id === id ? editor.mode : null;
        const keyField = mode === 'set' || mode === 'update';
        const confirmingUpdate = mode === 'update' && confirmKey === editorKey;
        const editorId = `search-key-editor-${id}`;
        const tag = provider.paused ? 'paused' : provider.has_key ? 'key' : provider.key_required ? 'missing' : 'anonymous';
        const isRefreshing = refreshingIds.has(id) || Boolean(autoRefreshingIds?.has(id));
        return (
          <div className="search-card" key={id} data-testid={`search-card-${id}`}>
            <div className="search-card-head">
              <div className="search-card-identity">
                <div className="search-card-title-row">
                  <span className="search-card-name">{label}</span>
                  <span className="search-tag" data-kind={tag}>
                    {provider.paused ? t('Paused') : provider.has_key ? t('Key set')
                      : provider.key_required ? t('Key required') : t('Anonymous')}
                  </span>
                </div>
              </div>
              <div className="provider-buttons search-card-buttons">
                <button type="button" disabled={busy} aria-expanded={keyField}
                  aria-controls={keyField ? editorId : undefined}
                  onClick={(event) => openEditor(provider, provider.has_key ? 'update' : 'set', event.currentTarget)}>
                  {provider.has_key ? t('Update key') : t('Add key')}
                </button>
                {provider.has_key && (
                  <span className="confirm-anchor">
                    <button type="button" className="danger" disabled={busy} aria-expanded={mode === 'remove'}
                      aria-controls={mode === 'remove' ? editorId : undefined}
                      onClick={(event) => openEditor(provider, 'remove', event.currentTarget)}>{t('Remove API key')}</button>
                    <ConfirmPopover
                      open={mode === 'remove'}
                      onDismiss={() => { closeEditor(); setFeedback(null); }}
                      onSubmit={() => { void apply(provider, 'remove'); }}
                      busy={busy}
                      placement="bottom"
                      align="end"
                      ariaLabel={t('Remove API key for {provider}', { provider: label })}
                      ariaDescribedBy={`${editorId}-warning`}
                      testId="search-remove-key"
                    >
                      <div id={`${editorId}-warning`}>
                        {provider.key_required
                          ? t('Remove the saved API key for {provider}? It will also be removed from routing.', { provider: label })
                          : t('Remove the saved API key for {provider}? It will keep running anonymously with a lower quota.', { provider: label })}
                      </div>
                      <div className="confirm-popover-actions">
                        <button type="button" autoFocus disabled={busy}
                          onClick={() => { closeEditor(); setFeedback(null); }}>{t('Cancel')}</button>
                        <button type="submit" className="danger" disabled={busy} aria-busy={busy || undefined}>
                          {t(keyLabels.remove.submit)}
                        </button>
                      </div>
                    </ConfirmPopover>
                  </span>
                )}
              </div>
            </div>
            {provider.paused && (
              <div className="search-pause" role="status" data-testid={`search-pause-${id}`}>
                <span>
                  {t('Paused: {reason}.', { reason: pauseText(provider.pause_reason, t) })}
                  {' '}
                  {provider.resume_at !== null
                    ? t('Resumes automatically at {time}.', { time: clock(provider.resume_at) })
                    : t('Stays paused until resumed manually.')}
                </span>
                <button type="button" disabled={busy} onClick={() => void resume(provider)}>{t('Resume now')}</button>
              </div>
            )}
            {prompt && prompted?.id === id && <p className="settings-hint">{prompt.note}</p>}
            {mode && mode !== 'remove' && (
              <form key={editorKey} id={editorId} className="provider-form provider-editor"
                aria-label={t('Edit {provider} API key', { provider: label })}
                data-testid="search-key-form"
                onKeyDown={(event) => {
                  if (event.key !== 'Escape' || event.nativeEvent.isComposing) return;
                  event.preventDefault();
                  event.stopPropagation();
                  if (!busy) { closeEditor(); setFeedback(null); }
                }}
                onSubmit={(event) => {
                  event.preventDefault();
                  if (busy || !value.trim()) return;
                  if (mode === 'update') setConfirmKey(editorKey);
                  else void apply(provider, mode);
                }}>
                <label>
                  {t('{provider} API key', { provider: label })}
                  <input autoFocus type="password" value={value} readOnly={busy || confirmingUpdate} autoComplete="off" spellCheck={false}
                    onChange={(event) => setEntry({ key: editorKey, value: event.target.value })} />
                </label>
                <div className="confirm-actions">
                  <button type="button" disabled={busy}
                    onClick={() => { closeEditor(); setFeedback(null); }}>{t('Cancel')}</button>
                  {mode === 'update' ? (
                    <span className="confirm-anchor">
                      <button type="submit" disabled={busy || !value.trim()} aria-busy={busy || undefined} aria-expanded={confirmingUpdate}>
                        {t(keyLabels[mode].submit)}
                      </button>
                      <ConfirmPopover
                        open={confirmingUpdate}
                        onDismiss={() => setConfirmKey(null)}
                        busy={busy}
                        placement="bottom"
                        align="end"
                        ariaLabel={t('Confirm update key for {provider}', { provider: label })}
                        testId="search-update-key"
                      >
                        <p>{t('Update the saved API key for {provider}?', { provider: label })}</p>
                        <div className="confirm-popover-actions">
                          <button type="button" autoFocus disabled={busy} onClick={() => setConfirmKey(null)}>{t('Cancel')}</button>
                          <button type="button" className="is-primary" disabled={busy} aria-busy={busy || undefined}
                            onClick={() => { void apply(provider, mode); }}>
                            {t('Confirm')}
                          </button>
                        </div>
                      </ConfirmPopover>
                    </span>
                  ) : (
                    <button type="submit" disabled={busy || !value.trim()} aria-busy={busy || undefined}>
                      {t(keyLabels[mode].submit)}
                    </button>
                  )}
                </div>
              </form>
            )}
            <FeedbackMessage feedback={feedback?.target === id ? feedback : null} />
            <QuotaBlock provider={provider} busy={isRefreshing} onRefresh={() => void refresh(provider)} />
          </div>
        );
      })}
    </div>
  );
}
