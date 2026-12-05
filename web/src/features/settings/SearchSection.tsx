import { describeError, ErrorCode } from '../../shared/errors';
import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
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
function orderFrom(search: string[], fetch: string[]): string[] {
  return [...new Set([...search, ...fetch])];
}

function draftFrom(settings: SearchSettings): SearchDraft {
  return { enabled: settings.enabled, order: orderFrom(settings.search_providers, settings.fetch_providers) };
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
export function SearchSection({ active }: { active: boolean }) {
  const { settings, loaded, loadError, accept, patch, reload } = useSearchSettings(active);
  const [tab, setTab] = useState<SearchTab>('routing');
  const [draft, setDraft] = useState<SearchDraft | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [confirmReset, setConfirmReset] = useState(false);
  const [keyPrompt, setKeyPrompt] = useState<SearchKeyPrompt | null>(null);
  const tablist = useRef<HTMLDivElement | null>(null);
  // 页签下划线的位置：跟随选中的页签滑动。
  const [ink, setInk] = useState({ left: 0, width: 0 });

  useEffect(() => {
    if (settings && draft === null) setDraft(draftFrom(settings));
  }, [settings, draft]);

  const ready = draft !== null;
  useLayoutEffect(() => {
    if (!active || !ready) return;
    const measure = () => {
      const selected = tablist.current?.querySelector<HTMLElement>('[aria-selected="true"]');
      if (selected) setInk({ left: selected.offsetLeft, width: selected.offsetWidth });
    };
    measure();
    if (typeof ResizeObserver === 'undefined' || !tablist.current) return;
    const observer = new ResizeObserver(measure);
    observer.observe(tablist.current);
    return () => observer.disconnect();
  }, [active, ready, tab]);

  const saved = settings ? draftFrom(settings) : null;
  const dirty = draft !== null && saved !== null && !sameDraft(draft, saved);
  const providers = settings?.providers ?? [];
  const byId = new Map(providers.map((provider) => [provider.id, provider]));
  const cloud = providers.filter((provider) => provider.kind === 'cloud');
  const needsKey = (id: string) => Boolean(byId.get(id)?.key_required && !byId.get(id)?.has_key);
  // 缺少必需 Key 的供应商不能留在路由里，并且至少保留一家。
  const blocked = draft ? draft.order.filter(needsKey) : [];
  const canSave = dirty && draft !== null && draft.order.length > 0 && blocked.length === 0;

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
        note: `${byId.get(id)?.label} needs an API key first. Saving one adds it to the end of the routing.`,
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

  function endPrompt() {
    setKeyPrompt(null);
    setTab('routing');
  }

  function keySaved(id: string) {
    if (keyPrompt?.id !== id) return;
    endPrompt();
    setEnabled(id, true);
  }

  // 可选 Key 的供应商删除后回到匿名模式，路由不变；必需 Key 的供应商由服务端移出路由，
  // 草稿按同一规则同步，有其他未保存的更改时保留它们。
  function keyRemoved(id: string, update: SearchSettingsUpdate) {
    accept(update);
    if (keyPrompt?.id === id) setKeyPrompt(null);
    if (!byId.get(id)?.key_required) return;
    const next = toSettings(update);
    setDraft((current) => {
      if (!current) return current;
      if (!dirty) return draftFrom(next);
      return { ...current, order: current.order.filter((item) => item !== id) };
    });
  }

  function tabKeys(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    const index = TABS.findIndex((item) => item.key === tab);
    const next = TABS[(index + (event.key === 'ArrowRight' ? 1 : -1) + TABS.length) % TABS.length];
    setTab(next.key);
    tablist.current?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[TABS.indexOf(next)]?.focus();
  }

  const notice = draft && blocked.length > 0
    ? `${byId.get(blocked[0])?.label} needs an API key before it can be enabled.`
    : draft && draft.order.length === 0
      ? 'Enable at least one provider.'
      : 'Unsaved routing changes. They are kept while Settings stays open.';

  return (
    <div className="settings-section search-section" data-testid="settings-search" hidden={!active}>
      <div className="search-body">
        <div className="settings-section-title">Web search</div>
        {!loaded && <div className="empty" role="status">Loading search settings…</div>}
        {loadError && <p className="provider-error" role="alert">{loadError}</p>}
        {draft && (
          <>
            <div className="search-topbar">
              <span className="search-switch-row">
                <button
                  type="button"
                  role="switch"
                  className="search-switch search-switch-lg"
                  aria-checked={draft.enabled}
                  aria-label="Enable web search"
                  disabled={busy}
                  onClick={() => setDraft({ ...draft, enabled: !draft.enabled })}
                />
                <span>Enable web search</span>
              </span>
              {confirmReset ? (
                <div className="search-reset-confirm" role="alertdialog" aria-label="Restore default routing"
                  aria-describedby="search-reset-warning" data-testid="search-reset-confirm">
                  <span id="search-reset-warning">
                    Restoring defaults resets the switch and the order, and discards unsaved changes.
                  </span>
                  <button type="button" className="danger" disabled={busy} onClick={() => void reset()}>
                    Restore defaults
                  </button>
                  <button type="button" autoFocus disabled={busy} onClick={() => setConfirmReset(false)}>
                    Cancel
                  </button>
                </div>
              ) : (
                <button type="button" className="search-reset" disabled={busy}
                  onClick={() => { setError(''); setConfirmReset(true); }}>Restore defaults</button>
              )}
            </div>
            {!draft.enabled && (
              <p className="settings-hint search-off-hint">When off, conversations and MCP no longer register search tools.</p>
            )}

            <div className="search-tabs" role="tablist" aria-label="Search settings views" onKeyDown={tabKeys} ref={tablist}>
              {TABS.map((item) => (
                <button
                  key={item.key}
                  type="button"
                  role="tab"
                  id={`search-tab-${item.key}`}
                  aria-selected={tab === item.key}
                  aria-controls="search-tabpanel"
                  tabIndex={tab === item.key ? 0 : -1}
                  data-testid={`search-tab-${item.key}`}
                  onClick={() => setTab(item.key)}
                >
                  {item.label}
                </button>
              ))}
              <span className="search-tab-ink" aria-hidden="true"
                style={{ transform: `translateX(${ink.left}px)`, width: ink.width }} />
            </div>
            <div id="search-tabpanel" role="tabpanel" aria-labelledby={`search-tab-${tab}`} data-testid="search-tabpanel">
              <div className="search-tab-body" key={tab}>
                {tab === 'routing' ? (
                  <>
                    <p className="settings-hint">
                      Providers are tried from top to bottom. Enabling one adds it to both Search and Fetch;
                      a local service can be enabled only once it is configured or running.
                    </p>
                    <SearchRouting
                      order={draft.order}
                      providers={providers}
                      locked={!draft.enabled || busy}
                      onToggle={requestToggle}
                      onMove={move}
                      onDrop={drop}
                      onReorder={(order) => setDraft({ ...draft, order })}
                    />
                  </>
                ) : (
                  <>
                    <p className="settings-hint">
                      API keys are stored in the system credential store and take effect on the next turn. Quota
                      comes from the provider&apos;s official API when you refresh, or from rate-limit headers
                      after a request; providers with neither show a grey bar. Usage counts real requests sent
                      from this device, and cache hits are not counted.
                    </p>
                    <SearchCredentials
                      providers={cloud}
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
              <div className="search-unsaved" role="region" aria-label="Unsaved routing changes" aria-hidden={!dirty}
                data-open={dirty} data-testid="search-unsaved">
                <span>{notice}</span>
                <span className="confirm-actions">
                  <button type="button" disabled={busy} onClick={discard}>Discard</button>
                  <button type="button" className="search-save" disabled={busy || !canSave} onClick={() => void save()}>
                    {busy ? 'Saving…' : 'Save'}
                  </button>
                </span>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
