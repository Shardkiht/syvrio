import { describeError } from '../../shared/errors';
import { useLayoutEffect, useRef, useState } from 'react';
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

function count(total: number, noun: 'search' | 'fetch'): string {
  return `${total} ${noun}${total === 1 ? '' : 'es'}`;
}

type QuotaState = 'known' | 'ready' | 'none';

/**
 * 额度行：始终画进度条。有快照时按剩余量填充；有官方接口但还没查过时轨道留空并提示刷新；
 * 没有官方额度接口时画灰色进度条，小字说明没有。本机实耗三种情况都列出。
 */
function QuotaBlock({ provider, busy, onRefresh }: {
  provider: SearchProviderInfo;
  busy: boolean;
  onRefresh: () => void;
}) {
  const quota = provider.quota;
  const percent = quota?.limit && quota.remaining !== null
    ? Math.max(0, Math.min(100, quota.remaining / quota.limit * 100))
    : null;
  const state: QuotaState = quota ? 'known' : provider.quota_supported ? 'ready' : 'none';
  const unfilled = state === 'ready'
    ? 'Not fetched yet. Click Refresh to get the latest quota.'
    : 'No official quota API.';
  return (
    <div className="search-quota" data-testid={`search-quota-${provider.id}`}>
      <div className="search-quota-body">
        <div className="search-quota-bar" role="progressbar" aria-label="Remaining quota"
          data-state={state} aria-valuemin={0} aria-valuemax={quota?.limit ?? undefined}
          aria-valuenow={quota?.remaining ?? undefined} aria-valuetext={quota ? undefined : unfilled}>
          <span style={{ width: percent === null ? (state === 'ready' ? '0%' : '100%') : `${percent}%` }} />
        </div>
        {quota ? (
          <div>
            Remaining {quota.remaining ?? '—'} / {quota.limit ?? '—'}
            {quota.window ? ` · window ${quota.window}` : ''}
            {quota.reset_at !== null ? ` · resets at ${clock(quota.reset_at)}` : ''}
          </div>
        ) : (
          <div className="settings-hint search-quota-hint" data-testid={`search-quota-hint-${provider.id}`}>
            {unfilled}
          </div>
        )}
        <div data-testid={`search-usage-${provider.id}`}>
          This month: {count(provider.usage.search, 'search')} · {count(provider.usage.fetch, 'fetch')}
          {quota ? ` · ${quota.source === 'upstream' ? 'official quota API' : 'rate-limit headers'}` : ''}
          {quota ? ` · updated ${clock(quota.at)}` : ''}
        </div>
      </div>
      <button type="button" className="search-refresh"
        disabled={busy || !provider.quota_supported || !provider.has_key}
        aria-busy={busy} aria-label={`Refresh ${provider.label} quota`}
        title={provider.quota_supported
          ? 'Query the provider for the latest quota'
          : 'This provider has no official quota API'}
        onClick={onRefresh}>
        <RefreshIcon size={14} />Refresh
      </button>
    </div>
  );
}

/**
 * 云端供应商的凭据、暂停与额度。只接收云端卡片：本地 daemon 与自托管服务没有 Key，
 * 不应出现在这里。Key 的增删改沿用 Providers 的内联编辑与确认交互。
 */
export function SearchCredentials({ providers, prompt, onPromptEnd, onSaved, onKeyRemoved, onProvider }: {
  providers: SearchProviderInfo[];
  prompt: SearchKeyPrompt | null;
  onPromptEnd: () => void;
  onSaved: (update: SearchSettingsUpdate, id: string) => void;
  onKeyRemoved: (id: string, update: SearchSettingsUpdate) => void;
  onProvider: (provider: SearchProviderInfo) => void;
}) {
  const [opened, setOpened] = useState<KeyEditor | null>(null);
  const [feedback, setFeedback] = useState<(ActionFeedback & { target: string }) | null>(null);
  const [refreshing, setRefreshing] = useState<string | null>(null);
  const busy = feedback?.kind === 'pending';
  const working = busy || refreshing !== null;
  const opener = useRef<HTMLButtonElement | null>(null);
  const restoreFocus = useRef(false);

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
    if (working || (mode !== 'remove' && !value.trim())) return;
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
    if (working) return;
    setFeedback({ target: provider.id, kind: 'pending', message: 'Resuming…' });
    try {
      onSaved(await api.resumeSearchProvider(provider.id), provider.id);
      setFeedback({ target: provider.id, kind: 'success', message: `${provider.label} resumed.` });
    } catch (failure) {
      setFeedback({ target: provider.id, kind: 'error', message: describeError(failure) });
    }
  }

  async function refresh(provider: SearchProviderInfo) {
    if (working) return;
    const { id } = provider;
    setRefreshing(id);
    try {
      const result = await api.refreshSearchQuota(id);
      onProvider(result.provider);
      setFeedback({
        target: id,
        kind: result.supported ? 'success' : 'warning',
        message: result.supported ? 'Quota updated.' : 'This provider has no official quota API, so nothing was queried.',
      });
    } catch (failure) {
      setFeedback({ target: id, kind: 'error', message: describeError(failure) });
    } finally {
      setRefreshing(null);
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
        return (
          <div className="search-card" key={id} data-testid={`search-card-${id}`}>
            <div className="search-card-head">
              <span className="search-card-name">{label}</span>
              <span className="search-card-env">{provider.key_env}</span>
              <span className="search-tag" data-kind={tag}>
                {provider.paused ? 'Paused' : provider.has_key ? 'Key set'
                  : provider.key_required ? 'Key required' : 'Anonymous'}
              </span>
              <div className="provider-buttons search-card-buttons">
                <button type="button" disabled={working} aria-expanded={keyField}
                  aria-controls={keyField ? editorId : undefined}
                  onClick={(event) => openEditor(provider, provider.has_key ? 'update' : 'set', event.currentTarget)}>
                  {provider.has_key ? 'Update key' : 'Add key'}
                </button>
                {provider.has_key && (
                  <button type="button" className="danger" disabled={working} aria-expanded={mode === 'remove'}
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
                <button type="button" disabled={working} onClick={() => void resume(provider)}>Resume now</button>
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
            <QuotaBlock provider={provider} busy={refreshing === id} onRefresh={() => void refresh(provider)} />
          </div>
        );
      })}
    </div>
  );
}
