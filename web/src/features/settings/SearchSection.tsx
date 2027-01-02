import { describeError, ErrorCode } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { useEffect, useRef, useState } from 'react';
import { TabBar } from '../../shared/TabBar';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { ApiError, api } from '../../api/client';
import type { SearchProviderInfo, SearchRoutingRequest, SearchSettings, SearchSettingsUpdate } from '../../types';
import { SearchCredentials, type SearchKeyPrompt } from './SearchCredentials';
import { SearchRouting } from './SearchRouting';
import { toSettings, useSearchSettings } from './useSearchSettings';
import './search-settings.css';

type SearchTab = 'routing' | 'quota';

const TABS: { key: SearchTab; label: string }[] = [
  { key: 'routing', label: 'Routing' },
  { key: 'quota', label: 'Keys & quota' },
];

/** 尚未保存的路由草稿；一套顺序同时决定 Search 与 Fetch。 */
interface SearchDraft {
  enabled: boolean;
  order: string[];
}

/** 两组路由合成一套顺序：先按 Search 的顺序，再补上只出现在 Fetch 里的供应商。 */
function orderFrom(search?: string[], fetch?: string[]): string[] {
  return [...new Set([...(Array.isArray(search) ? search : []), ...(Array.isArray(fetch) ? fetch : [])])];
}

function draftFrom(settings: SearchSettings): SearchDraft {
  return { enabled: Boolean(settings.enabled), order: orderFrom(settings.search_providers, settings.fetch_providers) };
}

function sameDraft(left: SearchDraft, right: SearchDraft): boolean {
  return left.enabled === right.enabled && left.order.join('\n') === right.order.join('\n');
}

/** 一套顺序按能力拆成两组路由：不能抓取的供应商只进 Search。 */
function routingOf(draft: SearchDraft, providers: SearchProviderInfo[]): SearchRoutingRequest {
  const able = (ability: 'search' | 'fetch') => {
    const ids = new Set(providers.filter((provider) => provider[ability]).map((provider) => provider.id));
    return draft.order.filter((id) => ids.has(id));
  };
  return { enabled: draft.enabled, search_providers: able('search'), fetch_providers: able('fetch') };
}

const STALE_CODES: string[] = [
  ErrorCode.SEARCH_KEY_REQUIRED, ErrorCode.SEARCH_INVALID_ROUTING, ErrorCode.SEARCH_UNKNOWN_PROVIDER,
];

/**
 * 设置面板的 Search 区：总开关，以及左右切换的两个页签——Routing 管启用与优先级，
 * Keys & quota 管云端供应商的 Key 与额度。路由更改先进草稿，点保存才写入；
 * Key 与暂停恢复立即生效。
 */
/**
 * 共用同一凭据（credential_name）的云端供应商（如知乎站内 + 全网）在 Keys & quota 只显示一张卡：
 * 保留有官方额度的那个作代表（否则取第一个），其余不单独出现；路由页签仍按 provider 分开。
 */
function mergeSharedCredentialCards(providers: SearchProviderInfo[]): SearchProviderInfo[] {
  const order: string[] = [];
  const groups = new Map<string, SearchProviderInfo[]>();
  for (const provider of providers) {
    const key = provider.credential_name || `id:${provider.id}`;
    const members = groups.get(key);
    if (members) members.push(provider);
    else {
      groups.set(key, [provider]);
      order.push(key);
    }
  }
  return order.map((key) => {
    const members = groups.get(key)!;
    return members.find((item) => item.quota_supported) ?? members[0];
  });
}

export function SearchSection({ active }: { active: boolean }) {
  const t = useT();
  const { settings, loaded, loadError, accept, patch, reload } = useSearchSettings();
  const [tab, setTab] = useState<SearchTab>('routing');
  const [draft, setDraft] = useState<SearchDraft | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [retrying, setRetrying] = useState(false);
  const [confirmReset, setConfirmReset] = useState(false);
  const [confirmSave, setConfirmSave] = useState(false);
  const [keyPrompt, setKeyPrompt] = useState<SearchKeyPrompt | null>(null);
  const [autoRefreshingIds, setAutoRefreshingIds] = useState<ReadonlySet<string>>(() => new Set());
  const mounted = useRef(true);
  const lastAutoRefresh = useRef(0);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => {
    if (settings && draft === null) setDraft(draftFrom(settings));
  }, [settings, draft]);

  // 每次进入 Search 分区（或拿到供应商列表）时，并发刷新支持官方额度且已配 Key 的供应商。
  // 用时间节流避免分区内反复切换轰炸上游；失败不记缓存，下次进入会重新尝试。
  useEffect(() => {
    if (!active) return;
    const list = settings?.providers;
    if (!list) return;
    const targets = list.filter(
      (provider) => provider.kind === 'cloud' && provider.quota_supported && provider.has_key,
    );
    if (targets.length === 0) return;
    const now = Date.now();
    if (now - lastAutoRefresh.current < 20_000) return;
    lastAutoRefresh.current = now;

    setAutoRefreshingIds((current) => {
      const next = new Set(current);
      for (const provider of targets) next.add(provider.id);
      return next;
    });

    for (const provider of targets) {
      const { id } = provider;
      void api.refreshSearchQuota(id)
        .then((result) => {
          if (mounted.current) patch(result.provider);
        })
        .catch(() => {
          // 静默：可随时手动点 Refresh 查看具体错误；下次进入本分区会重试。
        })
        .finally(() => {
          if (!mounted.current) return;
          setAutoRefreshingIds((current) => {
            if (!current.has(id)) return current;
            const next = new Set(current);
            next.delete(id);
            return next;
          });
        });
    }
  }, [active, patch, settings?.providers]);

  const saved = settings ? draftFrom(settings) : null;
  const dirty = draft !== null && saved !== null && !sameDraft(draft, saved);
  const providers = settings?.providers ?? [];
  const byId = new Map(providers.map((provider) => [provider.id, provider]));
  const cloud = mergeSharedCredentialCards(providers.filter((provider) => provider.kind === 'cloud'));
  const needsKey = (id: string) => Boolean(byId.get(id)?.key_required && !byId.get(id)?.has_key);
  // 缺少必需 Key 的供应商不能留在路由里，并且至少保留一家。
  const blocked = draft ? draft.order.filter(needsKey) : [];
  const canSave = dirty && draft !== null && draft.order.length > 0 && blocked.length === 0;
  useEffect(() => {
    if (!dirty || busy) setConfirmSave(false);
  }, [dirty, busy]);

  const change = (edit: (order: string[]) => string[]) => setDraft((current) => (
    current ? { ...current, order: edit(current.order) } : current
  ));

  function setEnabled(id: string, on: boolean) {
    change((order) => (on ? [...order.filter((item) => item !== id), id] : order.filter((item) => item !== id)));
  }

  function requestToggle(id: string, on: boolean) {
    if (on && needsKey(id)) {
      // 必需 Key 还没有：切到 Keys & quota 页签直接打开这家供应商的输入框。
      setError('');
      setTab('quota');
      setKeyPrompt({
        id,
        credentialName: byId.get(id)?.credential_name || undefined,
        note: t('{provider} needs an API key first. Saving one adds it to the end of the routing.', {
          provider: byId.get(id)?.label ?? id,
        }),
      });
      return;
    }
    setEnabled(id, on);
  }

  function move(id: string, offset: number) {
    change((order) => {
      const list = [...order];
      const index = list.indexOf(id);
      const target = index + offset;
      if (index < 0 || target < 0 || target >= list.length) return order;
      [list[index], list[target]] = [list[target], list[index]];
      return list;
    });
  }

  function drop(id: string, target: string) {
    change((order) => {
      const to = order.indexOf(target);
      const list = order.filter((item) => item !== id);
      if (to < 0) return order;
      list.splice(to, 0, id);
      return list;
    });
  }

  function discard() {
    setConfirmSave(false);
    setDraft(saved ? { ...saved, order: [...saved.order] } : null);
    setError('');
  }

  async function save() {
    if (!draft || !canSave || busy) return;
    setBusy(true);
    setError('');
    try {
      const update = await api.updateSearchRouting(routingOf(draft, providers));
      accept(update);
      setDraft(draftFrom(toSettings(update)));
    } catch (failure) {
      setError(describeError(failure));
      // 被拒绝说明后端状态已与面板不一致（Key 或供应商发生变化），重新读取对齐。
      if (failure instanceof ApiError && failure.code && STALE_CODES.includes(failure.code)) {
        setDraft(null);
        await reload();
      }
    } finally {
      setBusy(false);
    }
  }

  async function reset() {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      const update = await api.resetSearchRouting();
      accept(update);
      setDraft(draftFrom(toSettings(update)));
      setConfirmReset(false);
    } catch (failure) {
      setError(describeError(failure));
    } finally {
      setBusy(false);
    }
  }

  async function retryLoad() {
    if (retrying) return;
    setRetrying(true);
    try {
      await reload();
    } finally {
      setRetrying(false);
    }
  }

  function endPrompt() {
    setKeyPrompt(null);
    setTab('routing');
  }

  function promptMatchesCard(prompt: SearchKeyPrompt, id: string): boolean {
    if (prompt.id === id) return true;
    const credential = byId.get(id)?.credential_name;
    return Boolean(prompt.credentialName && credential === prompt.credentialName);
  }

  function keySaved(id: string) {
    if (!keyPrompt || !promptMatchesCard(keyPrompt, id)) return;
    const requested = keyPrompt.id;
    endPrompt();
    setEnabled(requested, true);
  }

  // 可选 Key 的供应商删除后回到匿名模式，路由不变；必需 Key 的供应商由服务端移出路由，
  // 草稿按同一规则同步，有其他未保存的更改时保留它们。
  function keyRemoved(id: string, update: SearchSettingsUpdate) {
    accept(update);
    if (keyPrompt && promptMatchesCard(keyPrompt, id)) setKeyPrompt(null);
    if (!byId.get(id)?.key_required) return;
    const next = toSettings(update);
    setDraft((current) => {
      if (!current) return current;
      if (!dirty) return draftFrom(next);
      return { ...current, order: current.order.filter((item) => item !== id) };
    });
  }

  const notice = draft && blocked.length > 0
    ? t('{provider} needs an API key before it can be enabled.', { provider: byId.get(blocked[0])?.label ?? blocked[0] })
    : draft && draft.order.length === 0
      ? t('Enable at least one provider.')
      : t('Unsaved routing changes. They are kept while Settings stays open.');
  const tabs = TABS.map((item) => ({ key: item.key, label: t(item.label) }));

  return (
    <div className="settings-section search-section" data-testid="settings-search" hidden={!active}>
      <div className="search-body">
        <div className="settings-section-title">{t('Web search')}</div>
        {!loaded && <div className="empty" role="status">{t('Loading search settings…')}</div>}
        {loadError && (
          <p className="provider-error" role="alert">
            {loadError}
            <button type="button" onClick={() => void retryLoad()} disabled={retrying}>
              {retrying ? t('Retrying…') : t('Retry')}
            </button>
          </p>
        )}
        {draft && (
          <>
            <div className="search-topbar">
              <span className="search-switch-row">
                <button
                  type="button"
                  role="switch"
                  className="search-switch search-switch-lg"
                  aria-checked={draft.enabled}
                  aria-label={t('Enable web search')}
                  disabled={busy}
                  onClick={() => setDraft({ ...draft, enabled: !draft.enabled })}
                />
                <span>{t('Enable web search')}</span>
              </span>
              <span className="confirm-anchor">
                <button type="button" className="search-reset" disabled={busy} aria-expanded={confirmReset}
                  onClick={() => { setError(''); setConfirmReset(open => !open); }}>{t('Restore defaults')}</button>
                <ConfirmPopover
                  open={confirmReset}
                  onDismiss={() => setConfirmReset(false)}
                  busy={busy}
                  placement="bottom"
                  align="end"
                  ariaLabel={t('Restore default routing')}
                  ariaDescribedBy="search-reset-warning"
                  testId="search-reset-confirm"
                >
                  <span id="search-reset-warning">
                    {t('Restoring defaults resets the switch and the order, and discards unsaved changes.')}
                  </span>
                  <div className="confirm-popover-actions">
                    <button type="button" autoFocus disabled={busy} onClick={() => setConfirmReset(false)}>
                      {t('Cancel')}
                    </button>
                    <button type="button" className="danger" disabled={busy} onClick={() => void reset()}>
                      {t('Restore defaults')}
                    </button>
                  </div>
                </ConfirmPopover>
              </span>
            </div>
            <p className="settings-hint search-off-hint" data-visible={!draft.enabled} aria-hidden={draft.enabled}>
              {t('When off, conversations and MCP no longer register search tools.')}
            </p>

            <TabBar tabs={tabs} active={tab} onChange={setTab} idPrefix="search" ariaLabel={t('Search settings views')} />
            <div id="search-tabpanel" role="tabpanel" aria-labelledby={`search-tab-${tab}`} data-testid="search-tabpanel">
              <div className="search-tab-body" key={tab}>
                {tab === 'routing' ? (
                  <>
                    <p className="settings-hint">
                      {t('Providers are tried from top to bottom. Enabling one adds it to both Search and Fetch; a local service can be enabled only once it is configured or running.')}
                    </p>
                    <SearchRouting
                      active={active}
                      order={draft.order}
                      providers={providers}
                      disabledBySwitch={!draft.enabled}
                      busy={busy}
                      onToggle={requestToggle}
                      onMove={move}
                      onDrop={drop}
                      onReorder={(order) => setDraft({ ...draft, order })}
                    />
                  </>
                ) : (
                  <>
                    <p className="settings-hint">
                      {t('API keys are stored in the system credential store and take effect on the next turn. Quota refreshes automatically for providers with an official API, or updates from rate-limit headers after a request. Usage counts real requests sent from this device (cache hits excluded).')}
                    </p>
                    <SearchCredentials
                      providers={cloud}
                      autoRefreshingIds={autoRefreshingIds}
                      prompt={keyPrompt}
                      onPromptEnd={endPrompt}
                      onSaved={(update, id) => { accept(update); keySaved(id); }}
                      onKeyRemoved={keyRemoved}
                      onProvider={patch}
                    />
                  </>
                )}
              </div>
            </div>

            <div className="search-dock">
              {error && <p className="provider-error search-dock-error" role="alert">{error}</p>}
              <div className="search-unsaved" role="region" aria-label={t('Unsaved routing changes')} aria-hidden={!dirty}
                data-open={dirty} data-testid="search-unsaved">
                <span>{notice}</span>
                <span className="confirm-actions">
                  <button type="button" disabled={busy} onClick={discard}>{t('Discard')}</button>
                  <span className="confirm-anchor">
                    <button type="button" className="search-save" disabled={busy || !canSave}
                      aria-busy={busy || undefined}
                      aria-expanded={confirmSave}
                      onClick={() => { setError(''); setConfirmSave(open => !open); }}>
                      {busy ? t('Saving…') : t('Save')}
                    </button>
                    <ConfirmPopover
                      open={confirmSave && canSave}
                      onDismiss={() => setConfirmSave(false)}
                      busy={busy}
                      placement="bottom"
                      align="end"
                      ariaLabel={t('Save web search routing changes?')}
                      testId="search-save-confirm"
                    >
                      <p>{t('Save web search routing changes?')}</p>
                      <div className="confirm-popover-actions">
                        <button type="button" autoFocus disabled={busy} onClick={() => setConfirmSave(false)}>
                          {t('Cancel')}
                        </button>
                        <button type="button" className="is-primary" disabled={busy}
                          onClick={() => { setConfirmSave(false); void save(); }}>
                          {t('Confirm')}
                        </button>
                      </div>
                    </ConfirmPopover>
                  </span>
                </span>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
