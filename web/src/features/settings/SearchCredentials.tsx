import { describeError } from '../../shared/errors';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api } from '../../api/client';
import { FeedbackMessage, type ActionFeedback } from '../../shared/ActionFeedback';
import { RefreshIcon } from '../../shared/Icons';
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
  note: string;
}

const PAUSE_REASONS: Record<string, string> = {
  official_quota_exhausted: 'Quota exhausted',
  insufficient_credits: 'Out of credits',
};

/** 后端记录的暂停原因是稳定标识：认识的译成短语，其余去掉下划线直接展示。 */
function pauseText(reason: string): string {
  const text = PAUSE_REASONS[reason] ?? reason.replaceAll('_', ' ');
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : 'Paused';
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
  const quota = provider.quota;
  const showQuota = provider.quota_supported || quota !== null;
  const percent = quota?.limit && quota.remaining !== null
    ? Math.max(0, Math.min(100, quota.remaining / quota.limit * 100))
    : null;
  const low = percent !== null && percent <= 10;
  const state: QuotaState = quota ? 'known' : 'ready';
  const waitingText = busy
    ? 'Fetching quota…'
    : !provider.has_key
      ? 'Add an API key to view quota.'
      : 'Quota not fetched yet.';

  return (
    <div className="search-metrics" data-has-quota={showQuota} data-testid={`search-quota-${provider.id}`}>
      {showQuota && (
        <div className="search-quota">
          <div className="search-quota-head">
            {quota ? (
              <div className="search-quota-summary">
                <span className="search-quota-label">Remaining</span>{' '}
                <strong className="search-quota-value">{quota.remaining ?? '—'}</strong>
                <span className="search-quota-total"> / {quota.limit ?? '—'}</span>
                {quota.window && <span className="search-quota-extra"> · window {quota.window}</span>}
                {quota.reset_at !== null && (
                  <span className="search-quota-extra"> · resets at {clock(quota.reset_at)}</span>
                )}
              </div>
            ) : (
              <div className="search-quota-hint" data-testid={`search-quota-hint-${provider.id}`}>
                {waitingText}
              </div>
            )}
            {provider.quota_supported && (
              <button
                type="button"
                className="search-refresh"
                disabled={busy || !provider.has_key}
                aria-busy={busy}
                aria-label={`Refresh ${provider.label} quota`}
                title={provider.has_key
                  ? 'Query the provider for the latest quota'
                  : 'Add an API key to query the official quota API'}
                onClick={onRefresh}
              >
                <RefreshIcon size={13} />
                <span>Refresh</span>
              </button>
            )}
          </div>
          <div
            className="search-quota-bar"
            role="progressbar"
            aria-label="Remaining quota"
            data-state={state}
            data-low={low || undefined}
            aria-valuemin={0}
            aria-valuemax={quota?.limit ?? undefined}
            aria-valuenow={quota?.remaining ?? undefined}
            aria-valuetext={quota ? undefined : waitingText}
          >
            <span style={{ width: percent === null ? '0%' : `${percent}%` }} />
          </div>
        </div>
      )}
      <div className="search-usage-row">
        <div className="search-usage" data-testid={`search-usage-${provider.id}`}>
          <span className="search-usage-label">This month</span>
          <span className="search-usage-metric">
            <strong>{provider.usage.search}</strong> {noun(provider.usage.search, 'search')}
          </span>
          <span className="search-usage-sep" aria-hidden="true">·</span>
          <span className="search-usage-metric">
            <strong>{provider.usage.fetch}</strong> {noun(provider.usage.fetch, 'fetch')}
          </span>
        </div>
        {quota && (
          <div className="search-quota-meta" data-testid={`search-quota-meta-${provider.id}`}>
            {quota.source === 'upstream' ? 'Official quota API' : 'Rate-limit headers'} · updated {clock(quota.at)}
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
export function SearchCredentials({ providers, active = true, prompt, onPromptEnd, onSaved, onKeyRemoved, onProvider }: {
  providers: SearchProviderInfo[];
  active?: boolean;
  prompt: SearchKeyPrompt | null;
  onPromptEnd: () => void;
  onSaved: (update: SearchSettingsUpdate, id: string) => void;
  onKeyRemoved: (id: string, update: SearchSettingsUpdate) => void;
  onProvider: (provider: SearchProviderInfo) => void;
}) {
  const [opened, setOpened] = useState<KeyEditor | null>(null);
  const [feedback, setFeedback] = useState<(ActionFeedback & { target: string }) | null>(null);
  const [refreshingIds, setRefreshingIds] = useState<ReadonlySet<string>>(() => new Set());
  const busy = feedback?.kind === 'pending';
  const opener = useRef<HTMLButtonElement | null>(null);
  const restoreFocus = useRef(false);
  const mounted = useRef(true);
  const autoRefreshed = useRef<Set<string>>(new Set());
  const onProviderRef = useRef(onProvider);
  useLayoutEffect(() => { onProviderRef.current = onProvider; }, [onProvider]);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  // 打开“Keys & quota”页时，自动刷新所有支持官方额度接口且已配置 Key 的供应商。
  useEffect(() => {
    if (!active) return;
    for (const provider of providers) {
      if (!provider.has_key) {
        autoRefreshed.current.delete(provider.id);
      }
    }
    const targets = providers.filter(
      (provider) => provider.quota_supported && provider.has_key && !autoRefreshed.current.has(provider.id),
    );
    if (targets.length === 0) return;

    for (const provider of targets) {
      autoRefreshed.current.add(provider.id);
    }
    setRefreshingIds((current) => {
      const next = new Set(current);
      for (const provider of targets) next.add(provider.id);
      return next;
    });

    for (const provider of targets) {
      const { id } = provider;
      void api.refreshSearchQuota(id)
        .then((result) => {
          if (mounted.current) onProviderRef.current(result.provider);
        })
        .catch(() => {
          // 自动刷新静默失败，用户可随时手动点 Refresh 查看具体错误。
        })
        .finally(() => {
          if (!mounted.current) return;
          setRefreshingIds((current) => {
            if (!current.has(id)) return current;
            const next = new Set(current);
            next.delete(id);
            return next;
          });
        });
    }
  }, [active, providers]);

  // 路由区请求补 Key 时，这家供应商的输入框直接打开，直到请求结束。
  const prompted = prompt ? providers.find((item) => item.id === prompt.id) : undefined;
  const editor: KeyEditor | null = prompted
    ? { id: prompted.id, mode: prompted.has_key ? 'update' : 'set' }
    : opened;
  const editorKey = editor ? `${editor.id}:${editor.mode}` : '';
  // 输入内容绑定到具体的编辑器；换一家或换一种操作时自然清空。
  const [entry, setEntry] = useState({ key: '', value: '' });
  const value = entry.key === editorKey ? entry.value : '';

  function closeEditor() {
    if (prompted) onPromptEnd();
    else {
      restoreFocus.current = true;
      setOpened(null);
    }
  }

  function openEditor(provider: SearchProviderInfo, mode: KeyMode, button: HTMLButtonElement) {
    setFeedback(null);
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
    setFeedback({ target: id, kind: 'pending', message: keyLabels[mode].pending });
    try {
      if (mode === 'remove') {
        const update = await api.deleteSearchProviderKey(id);
        // 删除后原按钮会消失，把焦点交给同一家供应商剩下的 Key 按钮。
        opener.current = opener.current?.parentElement?.querySelector('button') ?? null;
        onKeyRemoved(id, update);
      } else {
        onSaved(await api.setSearchProviderKey(id, value.trim()), id);
      }
      closeEditor();
      setFeedback({
        target: id, kind: 'success', message: `${label} API key ${mode === 'remove' ? 'removed' : 'saved'}.`,
      });
    } catch (failure) {
      setFeedback({ target: id, kind: 'error', message: describeError(failure) });
    }
  }

  async function resume(provider: SearchProviderInfo) {
    if (busy) return;
    setFeedback({ target: provider.id, kind: 'pending', message: 'Resuming…' });
    try {
      onSaved(await api.resumeSearchProvider(provider.id), provider.id);
      setFeedback({ target: provider.id, kind: 'success', message: `${provider.label} resumed.` });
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
        message: result.supported ? 'Quota updated.' : 'This provider has no official quota API, so nothing was queried.',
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
        const editorId = `search-key-editor-${id}`;
        const tag = provider.paused ? 'paused' : provider.has_key ? 'key' : provider.key_required ? 'missing' : 'anonymous';
        const isRefreshing = refreshingIds.has(id);
        return (
          <div className="search-card" key={id} data-testid={`search-card-${id}`}>
            <div className="search-card-head">
              <div className="search-card-identity">
                <div className="search-card-title-row">
                  <span className="search-card-name">{label}</span>
                  <span className="search-tag" data-kind={tag}>
                    {provider.paused ? 'Paused' : provider.has_key ? 'Key set'
                      : provider.key_required ? 'Key required' : 'Anonymous'}
                  </span>
                </div>
                <span className="search-card-env">{provider.key_env}</span>
              </div>
              <div className="provider-buttons search-card-buttons">
                <button type="button" disabled={busy} aria-expanded={keyField}
                  aria-controls={keyField ? editorId : undefined}
                  onClick={(event) => openEditor(provider, provider.has_key ? 'update' : 'set', event.currentTarget)}>
                  {provider.has_key ? 'Update key' : 'Add key'}
                </button>
                {provider.has_key && (
                  <button type="button" className="danger" disabled={busy} aria-expanded={mode === 'remove'}
                    aria-controls={mode === 'remove' ? editorId : undefined}
                    onClick={(event) => openEditor(provider, 'remove', event.currentTarget)}>Remove API key</button>
                )}
              </div>
            </div>
            {provider.paused && (
              <div className="search-pause" role="status" data-testid={`search-pause-${id}`}>
                <span>
                  Paused: {pauseText(provider.pause_reason)}.
                  {provider.resume_at !== null
                    ? ` Resumes automatically at ${clock(provider.resume_at)}.`
                    : ' Stays paused until resumed manually.'}
                </span>
                <button type="button" disabled={busy} onClick={() => void resume(provider)}>Resume now</button>
              </div>
            )}
            {prompt?.id === id && <p className="settings-hint">{prompt.note}</p>}
            {mode && (
              <form key={editorKey} id={editorId} className="provider-form provider-editor"
                role={mode === 'remove' ? 'alertdialog' : undefined}
                aria-label={mode === 'remove' ? `Remove API key for ${label}` : `Edit ${label} API key`}
                aria-describedby={mode === 'remove' ? `${editorId}-warning` : undefined}
                data-testid={mode === 'remove' ? 'search-remove-key' : 'search-key-form'}
                onKeyDown={(event) => {
                  if (event.key !== 'Escape' || event.nativeEvent.isComposing) return;
                  event.preventDefault();
                  event.stopPropagation();
                  if (!busy) { closeEditor(); setFeedback(null); }
                }}
                onSubmit={(event) => { event.preventDefault(); void apply(provider, mode); }}>
                {mode === 'remove' ? (
                  <div id={`${editorId}-warning`}>
                    {provider.key_required
                      ? `Remove the saved API key for ${label}? It will also be removed from routing.`
                      : `Remove the saved API key for ${label}? It will keep running anonymously with a lower quota.`}
                  </div>
                ) : (
                  <label>
                    {label} API key ({provider.key_env})
                    <input autoFocus type="password" value={value} readOnly={busy} autoComplete="off" spellCheck={false}
                      onChange={(event) => setEntry({ key: editorKey, value: event.target.value })} />
                  </label>
                )}
                <div className="confirm-actions">
                  <button type="button" autoFocus={mode === 'remove'} disabled={busy}
                    onClick={() => { closeEditor(); setFeedback(null); }}>Cancel</button>
                  <button type="submit" className={mode === 'remove' ? 'danger' : undefined}
                    disabled={busy || (mode !== 'remove' && !value.trim())}>
                    {busy ? keyLabels[mode].pending : keyLabels[mode].submit}
                  </button>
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
