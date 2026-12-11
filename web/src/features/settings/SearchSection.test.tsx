import { testAttachmentPolicy } from '../../test/attachmentPolicy';
import { createEvent, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, api } from '../../api/client';
import { formatLocalTimestamp } from '../../shared/time';
import type { HealthResponse, SearchProviderInfo, SearchQuota, SearchSettings, SearchSettingsUpdate } from '../../types';
import { SearchSection } from './SearchSection';
import { SettingsPanel } from './SettingsPanel';

const LABELS: Record<string, string> = {
  open_websearch: 'open-websearch',
  searxng: 'SearXNG',
  anysearch: 'AnySearch',
  parallel_mcp: 'Parallel MCP',
  tavily: 'Tavily',
  exa: 'Exa',
  you: 'You.com',
};
const CLOUD = ['anysearch', 'parallel_mcp', 'tavily', 'exa', 'you'];
const CLOUD_ENV: Record<string, string> = {
  anysearch: 'ANYSEARCH_API_KEY', parallel_mcp: 'PARALLEL_API_KEY', tavily: 'TAVILY_API_KEY',
  exa: 'EXA_API_KEY', you: 'YDC_API_KEY',
};
const REQUIRED = new Set(['tavily', 'exa', 'you']);
const MONTH = '2026-12';
const DEFAULT_ROWS = ['open_websearch', 'exa', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'you'];
const HEALTH: HealthResponse = {
  status: 'ok', version: '0.4.0.dev0', provider: 'deepseek', model: 'deepseek-flash',
  busy: false, active_turn_id: null, single_client: true, attachment_policy: testAttachmentPolicy,
  static_ready: true,
} as HealthResponse;

function provider(id: string, patch: Partial<SearchProviderInfo> = {}): SearchProviderInfo {
  const cloud = CLOUD.includes(id);
  return {
    id,
    label: LABELS[id],
    kind: id === 'open_websearch' ? 'local' : cloud ? 'cloud' : 'self_hosted',
    search: true,
    fetch: id !== 'searxng',
    fetch_reason: id === 'searxng' ? 'unsupported' : '',
    credential_name: cloud ? CLOUD_ENV[id] : '',
    key_required: REQUIRED.has(id),
    has_key: false,
    auth_mode: id === 'open_websearch' ? 'local' : 'anonymous',
    paused: false,
    pause_reason: '',
    resume_at: null,
    quota_supported: false,
    quota: null,
    usage: { month: MONTH, search: 0, fetch: 0 },
    configured: true,
    unconfigured: '',
    ...patch,
  };
}

function keyed(id: string, patch: Partial<SearchProviderInfo> = {}): SearchProviderInfo {
  return provider(id, { has_key: true, auth_mode: 'key', ...patch });
}

function settings(patch: Partial<SearchSettings> = {}): SearchSettings {
  return {
    enabled: true,
    transport: 'http',
    search_providers: ['open_websearch', 'exa'],
    fetch_providers: ['open_websearch', 'exa'],
    providers: [
      provider('open_websearch'),
      provider('searxng'),
      provider('anysearch'),
      provider('parallel_mcp'),
      keyed('tavily'),
      keyed('exa'),
      provider('you'),
    ],
    ...patch,
  };
}

function withProviders(base: SearchSettings, ...changes: SearchProviderInfo[]): SearchSettings {
  return {
    ...base,
    providers: base.providers.map(item => changes.find(change => change.id === item.id) ?? item),
  };
}

function updateOf(value: SearchSettings, warm = false): SearchSettingsUpdate {
  return { ...value, warm_daemon: warm };
}

function quotaOf(id: string, patch: Partial<SearchQuota> = {}): SearchQuota {
  return { provider: id, limit: 100, remaining: 80, reset_at: null, window: '60s', source: 'upstream', at: 0, ...patch };
}

function row(scope: HTMLElement, id: string): HTMLElement {
  return within(scope).getByTestId(`search-route-${id}`);
}

/** 路由列表自上而下的供应商顺序。 */
function rows(scope: HTMLElement): string[] {
  return within(scope).getAllByRole('listitem')
    .map(item => item.getAttribute('data-testid')!.replace('search-route-', ''));
}

function card(id: string): HTMLElement {
  return within(screen.getByTestId('search-cards')).getByTestId(`search-card-${id}`);
}

/** 进度条填充部分的宽度。 */
function fill(progress: HTMLElement): string {
  return (progress.firstElementChild as HTMLElement).style.width;
}

function bar(): HTMLElement {
  return screen.getByTestId('search-unsaved');
}

function selectedTab(): string {
  return within(screen.getByRole('tablist'))
    .getAllByRole('tab').find(tab => tab.getAttribute('aria-selected') === 'true')!.getAttribute('data-testid')!;
}

function isDisabled(element: HTMLElement): boolean {
  return (element as HTMLButtonElement).disabled;
}

function clock(seconds: number): string {
  return formatLocalTimestamp(new Date(seconds * 1000).toISOString());
}

// jsdom 没有 DragEvent，clientY 不会从事件初始化参数里带进来，直接定义在事件对象上。
function dragOver(target: HTMLElement, clientY: number) {
  const event = createEvent.dragOver(target);
  Object.defineProperty(event, 'clientY', { value: clientY });
  fireEvent(target, event);
}

function dragStart(id: string) {
  const setData = vi.fn();
  fireEvent.dragStart(row(screen.getByTestId('settings-search'), id).querySelector('.search-grip')!, {
    dataTransfer: { setData, effectAllowed: 'none' },
  });
  return setData;
}

async function openSection() {
  const view = render(<SearchSection active />);
  await screen.findByTestId('search-route-open_websearch');
  return { ...view, scope: screen.getByTestId('settings-search') };
}

/** 打开分区后切到 Keys & quota 页签。 */
async function openQuota() {
  const { scope } = await openSection();
  fireEvent.click(screen.getByTestId('search-tab-quota'));
  return scope;
}

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe('search settings section', () => {
  it('reads the settings once and never queries upstream quota on open', async () => {
    const read = vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const quota = vi.spyOn(api, 'refreshSearchQuota');
    const { scope } = await openSection();
    expect(read).toHaveBeenCalledTimes(1);
    expect(quota).not.toHaveBeenCalled();
    expect(selectedTab()).toBe('search-tab-routing');
    expect(rows(scope)).toEqual(DEFAULT_ROWS);
    expect(within(row(scope, 'open_websearch')).getByText('1')).toBeTruthy();
    expect(within(row(scope, 'open_websearch')).getByText('Local daemon')).toBeTruthy();
    expect(within(row(scope, 'exa')).getByText('2')).toBeTruthy();
    expect(within(row(scope, 'exa')).getByText('Key set')).toBeTruthy();
    expect(within(row(scope, 'searxng')).getByText('Self-hosted')).toBeTruthy();
    expect(within(row(scope, 'searxng')).getByText('Search only')).toBeTruthy();
    expect(within(row(scope, 'searxng')).getByText(/config\.toml/)).toBeTruthy();
    expect(within(row(scope, 'you')).getByText('Key required')).toBeTruthy();
    expect(within(scope).getByText('Not enabled')).toBeTruthy();
    expect(screen.queryByTestId('search-cards')).toBeNull();
    expect(bar().getAttribute('data-open')).toBe('false');
  });

  it('keeps routing and cloud keys & quota on separate tabs', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const { scope } = await openSection();

    fireEvent.click(screen.getByTestId('search-tab-quota'));
    expect(selectedTab()).toBe('search-tab-quota');
    expect(screen.getByTestId('search-tab-quota').textContent).toBe('Keys & quota');
    expect(screen.queryByTestId('search-routes')).toBeNull();
    // 凭据与额度只列云端供应商；本地 daemon 与自托管服务没有卡片。
    expect(within(scope).getAllByTestId(/^search-card-/).map(element => element.getAttribute('data-testid')))
      .toEqual(CLOUD.map(id => `search-card-${id}`));
    const cards = within(scope).getByTestId('search-cards').textContent ?? '';
    expect(cards).not.toContain('SearXNG');
    expect(cards).not.toContain('open-websearch');

    fireEvent.click(screen.getByTestId('search-tab-routing'));
    expect(selectedTab()).toBe('search-tab-routing');
    expect(screen.queryByTestId('search-cards')).toBeNull();
    expect(rows(scope)).toEqual(DEFAULT_ROWS);
  });

  it('merges providers that share one credential into a single card', async () => {
    const shared = 'ZHIHU_ACCESS_SECRET';
    const base = settings();
    const zhihu: SearchProviderInfo = {
      ...keyed('tavily'),
      id: 'zhihu',
      label: 'Zhihu',
      credential_name: shared,
      key_required: true,
      quota_supported: true,
      quota: quotaOf('zhihu'),
    };
    const zhihuGlobal: SearchProviderInfo = {
      ...keyed('tavily'),
      id: 'zhihu_global',
      label: 'Zhihu Global',
      credential_name: shared,
      key_required: true,
    };
    vi.spyOn(api, 'searchSettings').mockResolvedValue({
      ...base,
      providers: [...base.providers, zhihu, zhihuGlobal],
    });
    vi.spyOn(api, 'refreshSearchQuota').mockResolvedValue({
      supported: true,
      quota: quotaOf('zhihu'),
      provider: zhihu,
    });

    const { scope } = await openSection();
    fireEvent.click(screen.getByTestId('search-tab-quota'));

    const ids = within(scope)
      .getAllByTestId(/^search-card-/)
      .map((element) => element.getAttribute('data-testid'));
    // 共一凭据的知乎两家只出一张卡：保留有官方额度的 zhihu 作代表，zhihu_global 不单列。
    expect(ids).toContain('search-card-zhihu');
    expect(ids).not.toContain('search-card-zhihu_global');
    expect(card('zhihu').textContent).toContain('Zhihu');
  });

  it('positions the routing tab underline once settings load and when Search becomes active', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const offsetWidth = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function (this: HTMLElement) {
      if (this.closest('[hidden]')) return 0;
      if (this.dataset.testid === 'search-tab-routing') return 74;
      if (this.dataset.testid === 'search-tab-quota') return 112;
      return 0;
    });
    const offsetLeft = vi.spyOn(HTMLElement.prototype, 'offsetLeft', 'get').mockImplementation(function (this: HTMLElement) {
      if (this.closest('[hidden]')) return 0;
      return this.dataset.testid === 'search-tab-quota' ? 78 : 0;
    });
    try {
      const { rerender } = render(<SearchSection active={false} />);
      rerender(<SearchSection active />);
      await screen.findByTestId('search-route-open_websearch');
      const ink = screen.getByTestId('settings-search').querySelector<HTMLElement>('.tab-bar-ink');
      expect(ink?.style.width).toBe('74px');
      expect(ink?.style.transform).toBe('translateX(0px)');
    } finally {
      offsetWidth.mockRestore();
      offsetLeft.mockRestore();
    }
  });

  it('switches tabs with the arrow keys', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    await openSection();
    const routing = screen.getByTestId('search-tab-routing');
    routing.focus();
    fireEvent.keyDown(routing, { key: 'ArrowRight' });
    expect(selectedTab()).toBe('search-tab-quota');
    expect(document.activeElement).toBe(screen.getByTestId('search-tab-quota'));
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowRight' });
    expect(selectedTab()).toBe('search-tab-routing');
    expect(document.activeElement).toBe(routing);
  });

  it('preloads settings on mount even when hidden and keeps them across toggles', async () => {
    const read = vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const { rerender } = render(<SearchSection active={false} />);
    expect(read).toHaveBeenCalledTimes(1);
    rerender(<SearchSection active />);
    await screen.findByTestId('search-route-open_websearch');
    rerender(<SearchSection active={false} />);
    expect(screen.getByTestId('settings-search').hasAttribute('hidden')).toBe(true);
    rerender(<SearchSection active />);
    expect(read).toHaveBeenCalledTimes(1);
  });

  it('keeps routing edits as a draft until saved or discarded', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const save = vi.spyOn(api, 'updateSearchRouting');
    const { scope } = await openSection();

    fireEvent.click(within(row(scope, 'exa')).getByRole('button', { name: 'Move Exa up' }));
    fireEvent.click(within(row(scope, 'anysearch')).getByRole('switch', { name: 'Enable AnySearch' }));
    expect(rows(scope)).toEqual(['exa', 'open_websearch', 'anysearch', 'searxng', 'parallel_mcp', 'tavily', 'you']);
    expect(within(row(scope, 'anysearch')).getByText('3')).toBeTruthy();
    expect(isDisabled(within(row(scope, 'exa')).getByRole('button', { name: 'Move Exa up' }))).toBe(true);
    expect(bar().getAttribute('data-open')).toBe('true');
    expect(bar().textContent).toContain('Unsaved routing changes');
    expect(save).not.toHaveBeenCalled();

    fireEvent.click(within(bar()).getByRole('button', { name: 'Discard' }));
    expect(rows(scope)).toEqual(DEFAULT_ROWS);
    expect(bar().getAttribute('data-open')).toBe('false');

    fireEvent.click(within(row(scope, 'open_websearch')).getByRole('switch', { name: 'Disable open-websearch' }));
    save.mockResolvedValue(updateOf(settings({ search_providers: ['exa'], fetch_providers: ['exa'] })));
    fireEvent.click(within(bar()).getByRole('button', { name: 'Save' }));
    // 一套顺序同时写入 Search 与 Fetch，两个列表一起保存。
    await waitFor(() => expect(save).toHaveBeenCalledWith({
      enabled: true, search_providers: ['exa'], fetch_providers: ['exa'],
    }));
    await waitFor(() => expect(bar().getAttribute('data-open')).toBe('false'));
    expect(rows(scope)).toEqual(['exa', 'open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'you']);
  });

  it('keeps showing the unsaved bar on the keys & quota tab', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const { scope } = await openSection();
    fireEvent.click(within(row(scope, 'exa')).getByRole('button', { name: 'Move Exa up' }));
    fireEvent.click(screen.getByTestId('search-tab-quota'));
    expect(bar().getAttribute('data-open')).toBe('true');
    fireEvent.click(within(bar()).getByRole('button', { name: 'Discard' }));
    expect(bar().getAttribute('data-open')).toBe('false');
    expect(selectedTab()).toBe('search-tab-quota');
  });

  it('routes a provider that cannot fetch for search only', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const save = vi.spyOn(api, 'updateSearchRouting');
    const { scope } = await openSection();
    fireEvent.click(within(row(scope, 'searxng')).getByRole('switch', { name: 'Enable SearXNG' }));
    expect(rows(scope)).toEqual(['open_websearch', 'exa', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'you']);
    save.mockResolvedValue(updateOf(settings({
      search_providers: ['open_websearch', 'exa', 'searxng'], fetch_providers: ['open_websearch', 'exa'],
    })));
    fireEvent.click(within(bar()).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(save).toHaveBeenCalledWith({
      enabled: true, search_providers: ['open_websearch', 'exa', 'searxng'], fetch_providers: ['open_websearch', 'exa'],
    }));
    await waitFor(() => expect(bar().getAttribute('data-open')).toBe('false'));
  });

  it('merges a provider that is only in the Fetch route into the shared order', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings({
      search_providers: ['open_websearch', 'exa'], fetch_providers: ['open_websearch', 'tavily'],
    }));
    const save = vi.spyOn(api, 'updateSearchRouting');
    const { scope } = await openSection();
    expect(rows(scope)).toEqual(['open_websearch', 'exa', 'tavily', 'searxng', 'anysearch', 'parallel_mcp', 'you']);
    expect(bar().getAttribute('data-open')).toBe('false');
    save.mockResolvedValue(updateOf(settings()));
    fireEvent.click(within(row(scope, 'open_websearch')).getByRole('switch', { name: 'Disable open-websearch' }));
    fireEvent.click(within(row(scope, 'open_websearch')).getByRole('switch', { name: 'Enable open-websearch' }));
    fireEvent.click(within(bar()).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(save).toHaveBeenCalledWith({
      enabled: true, search_providers: ['exa', 'tavily', 'open_websearch'],
      fetch_providers: ['exa', 'tavily', 'open_websearch'],
    }));
  });

  it('moves a row down with the arrow button', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const { scope } = await openSection();
    expect(isDisabled(within(row(scope, 'exa')).getByRole('button', { name: 'Move Exa down' }))).toBe(true);
    fireEvent.click(within(row(scope, 'open_websearch')).getByRole('button', { name: 'Move open-websearch down' }));
    expect(rows(scope)).toEqual(['exa', 'open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'you']);
  });

  it('previews the new order while dragging and keeps it on drop', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(
      settings({ search_providers: ['open_websearch', 'exa', 'tavily'], fetch_providers: ['open_websearch', 'exa', 'tavily'] }));
    const { scope } = await openSection();
    const setData = dragStart('tavily');
    expect(setData).toHaveBeenCalledWith('text/plain', 'tavily');
    expect(bar().getAttribute('data-open')).toBe('false');

    // 指针还在目标行靠上的那一半时不交换，越过中线才交换。
    dragOver(row(scope, 'open_websearch'), 10);
    expect(rows(scope)).toEqual(['open_websearch', 'exa', 'tavily', 'searxng', 'anysearch', 'parallel_mcp', 'you']);
    dragOver(row(scope, 'open_websearch'), -10);
    expect(rows(scope)).toEqual(['tavily', 'open_websearch', 'exa', 'searxng', 'anysearch', 'parallel_mcp', 'you']);
    expect(bar().getAttribute('data-open')).toBe('true');

    // 往回拖：指针越过下面那一行的中线才放回去。
    dragOver(row(scope, 'open_websearch'), -10);
    expect(rows(scope)).toEqual(['tavily', 'open_websearch', 'exa', 'searxng', 'anysearch', 'parallel_mcp', 'you']);
    dragOver(row(scope, 'open_websearch'), 10);
    expect(rows(scope)).toEqual(['open_websearch', 'tavily', 'exa', 'searxng', 'anysearch', 'parallel_mcp', 'you']);

    fireEvent.drop(within(scope).getByTestId('search-routes'));
    fireEvent.dragEnd(row(scope, 'tavily').querySelector('.search-grip')!);
    expect(rows(scope)).toEqual(['open_websearch', 'tavily', 'exa', 'searxng', 'anysearch', 'parallel_mcp', 'you']);
    expect(within(row(scope, 'tavily')).getByText('2')).toBeTruthy();
  });

  it('restores the order when a drag is cancelled', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(
      settings({ search_providers: ['open_websearch', 'exa', 'tavily'], fetch_providers: ['open_websearch', 'exa', 'tavily'] }));
    const { scope } = await openSection();
    dragStart('tavily');
    dragOver(row(scope, 'open_websearch'), -10);
    expect(rows(scope)).toEqual(['tavily', 'open_websearch', 'exa', 'searxng', 'anysearch', 'parallel_mcp', 'you']);
    // 没有 drop 就结束拖动（Esc 或拖到列表外）。
    fireEvent.dragEnd(row(scope, 'tavily').querySelector('.search-grip')!);
    expect(rows(scope)).toEqual(['open_websearch', 'exa', 'tavily', 'searxng', 'anysearch', 'parallel_mcp', 'you']);
    expect(bar().getAttribute('data-open')).toBe('false');
  });

  it('greys out routing when web search is off and refuses an empty routing', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const save = vi.spyOn(api, 'updateSearchRouting');
    const { scope } = await openSection();
    const toggle = within(scope).getByRole('switch', { name: 'Enable web search' });
    expect(toggle.getAttribute('aria-checked')).toBe('true');

    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    expect(within(scope).getByText('When off, conversations and MCP no longer register search tools.')).toBeTruthy();
    expect(isDisabled(within(row(scope, 'exa')).getByRole('switch', { name: 'Disable Exa' }))).toBe(true);
    expect(isDisabled(within(row(scope, 'exa')).getByRole('button', { name: 'Move Exa up' }))).toBe(true);

    fireEvent.click(toggle);
    fireEvent.click(within(row(scope, 'open_websearch')).getByRole('switch', { name: 'Disable open-websearch' }));
    fireEvent.click(within(row(scope, 'exa')).getByRole('switch', { name: 'Disable Exa' }));
    expect(within(bar()).getByText('Enable at least one provider.')).toBeTruthy();
    expect(isDisabled(within(bar()).getByRole('button', { name: 'Save' }))).toBe(true);
    expect(save).not.toHaveBeenCalled();
  });

  it('saves the global switch together with the routing', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const save = vi.spyOn(api, 'updateSearchRouting');
    const { scope } = await openSection();
    fireEvent.click(within(scope).getByRole('switch', { name: 'Enable web search' }));
    save.mockResolvedValue(updateOf(settings({ enabled: false })));
    fireEvent.click(within(bar()).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(save).toHaveBeenCalledWith({
      enabled: false, search_providers: ['open_websearch', 'exa'], fetch_providers: ['open_websearch', 'exa'],
    }));
    await waitFor(() => expect(bar().getAttribute('data-open')).toBe('false'));
    expect(within(scope).getByRole('switch', { name: 'Enable web search' }).getAttribute('aria-checked')).toBe('false');
  });

  it('switches to the keys tab to ask for a missing key, then adds the provider to the routing', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const put = vi.spyOn(api, 'setSearchProviderKey');
    const save = vi.spyOn(api, 'updateSearchRouting');
    const { scope } = await openSection();

    fireEvent.click(within(row(scope, 'you')).getByRole('switch', { name: 'Enable You.com' }));
    const form = await screen.findByTestId('search-key-form');
    expect(selectedTab()).toBe('search-tab-quota');
    expect(within(card('you')).getByText(/You\.com needs an API key first\. Saving one adds it to the end of the routing\./))
      .toBeTruthy();
    expect(within(form).getByText('You.com API key')).toBeTruthy();
    expect(isDisabled(within(form).getByRole('button', { name: 'Save' }))).toBe(true);
    expect(put).not.toHaveBeenCalled();

    put.mockResolvedValue(updateOf(withProviders(settings(), keyed('you'))));
    fireEvent.change(form.querySelector('input')!, { target: { value: '  synthetic-ydc-value  ' } });
    fireEvent.submit(form);
    await waitFor(() => expect(put).toHaveBeenCalledWith('you', 'synthetic-ydc-value'));
    // Key 保存后回到 Routing，供应商已排在末尾等待保存。
    expect(selectedTab()).toBe('search-tab-routing');
    expect(rows(scope)).toEqual(['open_websearch', 'exa', 'you', 'searxng', 'anysearch', 'parallel_mcp', 'tavily']);
    expect(within(row(scope, 'you')).getByText('Key set')).toBeTruthy();
    expect(screen.queryByTestId('search-cards')).toBeNull();
    expect(screen.queryByTestId('search-key-form')).toBeNull();

    save.mockResolvedValue(updateOf(settings({
      search_providers: ['open_websearch', 'exa', 'you'], fetch_providers: ['open_websearch', 'exa', 'you'],
    }), true));
    fireEvent.click(within(bar()).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(save).toHaveBeenCalledWith({
      enabled: true, search_providers: ['open_websearch', 'exa', 'you'],
      fetch_providers: ['open_websearch', 'exa', 'you'],
    }));
    await waitFor(() => expect(bar().getAttribute('data-open')).toBe('false'));
  });

  it('returns to the routing unchanged when the requested key is cancelled', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const put = vi.spyOn(api, 'setSearchProviderKey');
    const { scope } = await openSection();
    fireEvent.click(within(row(scope, 'you')).getByRole('switch', { name: 'Enable You.com' }));
    const form = await screen.findByTestId('search-key-form');
    fireEvent.keyDown(form, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('search-key-form')).toBeNull());
    expect(selectedTab()).toBe('search-tab-routing');
    expect(bar().getAttribute('data-open')).toBe('false');
    expect(rows(scope)).toEqual(DEFAULT_ROWS);
    expect(put).not.toHaveBeenCalled();
  });

  it('keeps the key editor and shows the rejection when saving a key fails', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const message = 'The system credential store is unavailable. The API key was not saved.';
    vi.spyOn(api, 'setSearchProviderKey').mockRejectedValue(new ApiError(message, 'search_credential_store', 503));
    await openQuota();
    fireEvent.click(within(card('tavily')).getByRole('button', { name: 'Update key' }));
    const form = within(card('tavily')).getByTestId('search-key-form');
    fireEvent.change(form.querySelector('input')!, { target: { value: 'synthetic-tavily-value' } });
    fireEvent.submit(form);
    await within(card('tavily')).findByText(message);
    expect((form.querySelector('input') as HTMLInputElement).value).toBe('synthetic-tavily-value');
    expect(bar().getAttribute('data-open')).toBe('false');
  });

  it('warns about anonymous mode before removing an optional key and keeps the routing', async () => {
    const base = settings({ search_providers: ['open_websearch', 'exa', 'anysearch'], fetch_providers: ['open_websearch', 'exa', 'anysearch'] });
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(base, keyed('anysearch')));
    const remove = vi.spyOn(api, 'deleteSearchProviderKey').mockResolvedValue(updateOf(base));
    const scope = await openQuota();

    fireEvent.click(within(card('anysearch')).getByRole('button', { name: 'Remove API key' }));
    const dialog = within(card('anysearch')).getByRole('alertdialog');
    expect(dialog.textContent).toContain('keep running anonymously with a lower quota');
    expect(remove).not.toHaveBeenCalled();
    fireEvent.submit(within(card('anysearch')).getByTestId('search-remove-key'));
    await waitFor(() => expect(remove).toHaveBeenCalledWith('anysearch'));
    await within(card('anysearch')).findByText('AnySearch API key removed.');
    expect(within(card('anysearch')).getByText('Anonymous')).toBeTruthy();
    expect(within(card('anysearch')).queryByRole('button', { name: 'Remove API key' })).toBeNull();
    fireEvent.click(screen.getByTestId('search-tab-routing'));
    expect(rows(scope)).toEqual(['open_websearch', 'exa', 'anysearch', 'searxng', 'parallel_mcp', 'tavily', 'you']);
    expect(bar().getAttribute('data-open')).toBe('false');
  });

  it('drops a provider from the draft routing when its required key is removed', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const remove = vi.spyOn(api, 'deleteSearchProviderKey').mockResolvedValue(updateOf(withProviders(
      settings({ search_providers: ['open_websearch'], fetch_providers: ['open_websearch'] }), provider('exa'),
    )));
    const { scope } = await openSection();
    fireEvent.click(within(row(scope, 'exa')).getByRole('button', { name: 'Move Exa up' }));
    expect(rows(scope)).toEqual(['exa', 'open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'you']);

    fireEvent.click(screen.getByTestId('search-tab-quota'));
    fireEvent.click(within(card('exa')).getByRole('button', { name: 'Remove API key' }));
    expect(within(card('exa')).getByRole('alertdialog').textContent).toContain('also be removed from routing');
    fireEvent.submit(within(card('exa')).getByTestId('search-remove-key'));
    await waitFor(() => expect(remove).toHaveBeenCalledWith('exa'));
    // 草稿里其余未保存的更改保留，exa 按服务端的规则移出，回到未启用区。
    fireEvent.click(screen.getByTestId('search-tab-routing'));
    expect(rows(scope)).toEqual(['open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'exa', 'you']);
    expect(within(row(scope, 'exa')).getByText('Key required')).toBeTruthy();
  });

  it('follows the server routing when the last enabled provider loses its key', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(
      settings({ search_providers: ['exa'], fetch_providers: ['exa'] }));
    vi.spyOn(api, 'deleteSearchProviderKey').mockResolvedValue(
      updateOf(withProviders(settings({ search_providers: ['open_websearch'], fetch_providers: ['open_websearch'] }), provider('exa'))));
    const { scope } = await openSection();
    expect(rows(scope)).toEqual(['exa', 'open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'you']);
    fireEvent.click(screen.getByTestId('search-tab-quota'));
    fireEvent.click(within(card('exa')).getByRole('button', { name: 'Remove API key' }));
    fireEvent.submit(within(card('exa')).getByTestId('search-remove-key'));
    await waitFor(() => expect(within(card('exa')).getByText('Key required')).toBeTruthy());
    fireEvent.click(screen.getByTestId('search-tab-routing'));
    expect(rows(scope)).toEqual(['open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'exa', 'you']);
    expect(bar().getAttribute('data-open')).toBe('false');
  });

  it('shows the pause banner and resumes on request', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(settings(), keyed('exa', {
      paused: true, pause_reason: 'official_quota_exhausted',
    })));
    const resume = vi.spyOn(api, 'resumeSearchProvider').mockResolvedValue(updateOf(settings()));
    await openQuota();
    const banner = within(card('exa')).getByTestId('search-pause-exa');
    expect(banner.textContent).toContain('Paused: Quota exhausted.');
    expect(banner.textContent).toContain('Stays paused until resumed manually');

    fireEvent.click(within(banner).getByRole('button', { name: 'Resume now' }));
    await waitFor(() => expect(resume).toHaveBeenCalledWith('exa'));
    await within(card('exa')).findByText('Exa resumed.');
    expect(within(card('exa')).queryByTestId('search-pause-exa')).toBeNull();
    expect(within(card('exa')).getByText('Key set')).toBeTruthy();
  });

  it('marks a paused provider in the routing list', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(settings(), keyed('exa', {
      paused: true, pause_reason: 'insufficient_credits', resume_at: Date.UTC(2026, 11, 6, 9, 30) / 1000,
    })));
    const resumeAt = Date.UTC(2026, 11, 6, 9, 30) / 1000;
    const { scope } = await openSection();
    expect(within(row(scope, 'exa')).getByText('Paused')).toBeTruthy();
    fireEvent.click(screen.getByTestId('search-tab-quota'));
    const text = within(card('exa')).getByTestId('search-pause-exa').textContent ?? '';
    expect(text).toContain('Paused: Out of credits.');
    expect(text).toContain(`Resumes automatically at ${clock(resumeAt)}.`);
  });

  it('omits the quota bar without an official quota API, and auto-refreshes supported providers', async () => {
    const at = Date.UTC(2026, 11, 6, 8, 0) / 1000;
    const quota = quotaOf('exa', { remaining: 80, reset_at: at + 60, at });
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(settings(),
      keyed('tavily', { usage: { month: MONTH, search: 4, fetch: 1 } }),
      keyed('exa', { quota_supported: true })));
    const refresh = vi.spyOn(api, 'refreshSearchQuota').mockResolvedValue({
      supported: true, quota, provider: keyed('exa', { quota_supported: true, quota }),
    });
    await openQuota();

    // 没有官方额度接口：不画占位灰条、不显示提示与 Refresh 按钮，只保留本月实耗。
    expect(within(card('tavily')).queryByRole('progressbar', { name: 'Remaining quota' })).toBeNull();
    expect(within(card('tavily')).queryByTestId('search-quota-hint-tavily')).toBeNull();
    expect(within(card('tavily')).queryByRole('button', { name: 'Refresh Tavily quota' })).toBeNull();
    const tavilyUsage = within(card('tavily')).getByTestId('search-usage-tavily').textContent ?? '';
    expect(tavilyUsage).toContain('This month');
    expect(tavilyUsage).toContain('4 searches');
    expect(tavilyUsage).toContain('1 fetch');

    // 有官方接口且已配 Key：进入页面即自动刷新，无需手动点击，也不弹噪音提示。
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    expect(refresh).toHaveBeenCalledWith('exa');
    await waitFor(() => {
      const known = within(card('exa')).getByRole('progressbar', { name: 'Remaining quota' });
      expect(known.getAttribute('data-state')).toBe('known');
      expect(fill(known)).toBe('80%');
      expect(known.getAttribute('aria-valuenow')).toBe('80');
      expect(known.getAttribute('aria-valuemax')).toBe('100');
    });
    expect(within(card('exa')).queryByText('Quota updated.')).toBeNull();
    expect(within(card('exa')).getByTestId('search-quota-exa').textContent)
      .toContain(`Remaining 80 / 100 · window 60s · resets at ${clock(at + 60)}`);
    expect(within(card('exa')).queryByTestId('search-quota-hint-exa')).toBeNull();
    expect(within(card('exa')).getByTestId('search-quota-meta-exa').textContent)
      .toBe(`Official quota API · updated ${clock(at)}`);

    // 手动点击 Refresh 仍可主动刷新并显示确认反馈。
    const nextQuota = quotaOf('exa', { remaining: 75, reset_at: at + 60, at: at + 30 });
    refresh.mockResolvedValueOnce({
      supported: true, quota: nextQuota, provider: keyed('exa', { quota_supported: true, quota: nextQuota }),
    });
    fireEvent.click(within(card('exa')).getByRole('button', { name: 'Refresh Exa quota' }));
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(2));
    await within(card('exa')).findByText('Quota updated.');
    expect(fill(within(card('exa')).getByRole('progressbar', { name: 'Remaining quota' }))).toBe('75%');
  });

  it('never offers an upstream refresh for a provider without an official quota API', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(settings(), keyed('you')));
    const refresh = vi.spyOn(api, 'refreshSearchQuota');
    await openQuota();
    expect(within(card('you')).queryByRole('button', { name: 'Refresh You.com quota' })).toBeNull();
    expect(within(card('you')).queryByRole('progressbar', { name: 'Remaining quota' })).toBeNull();
    expect(refresh).not.toHaveBeenCalled();
  });

  it('needs a key before it can query an official quota API', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(
      settings(), provider('exa', { quota_supported: true }),
    ));
    const refresh = vi.spyOn(api, 'refreshSearchQuota');
    await openQuota();
    expect(isDisabled(within(card('exa')).getByRole('button', { name: 'Refresh Exa quota' }))).toBe(true);
    expect(within(card('exa')).getByTestId('search-quota-hint-exa').textContent)
      .toBe('Add an API key to view quota.');
    expect(refresh).not.toHaveBeenCalled();
  });

  it('reports when the backend answers that a quota query is unsupported', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(settings(), keyed('exa', { quota_supported: true })));
    const refresh = vi.spyOn(api, 'refreshSearchQuota')
      .mockResolvedValueOnce({ supported: true, quota: null, provider: keyed('exa', { quota_supported: true }) })
      .mockResolvedValueOnce({ supported: false, quota: null, provider: provider('exa') });
    await openQuota();
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    fireEvent.click(within(card('exa')).getByRole('button', { name: 'Refresh Exa quota' }));
    await within(card('exa')).findByText('This provider has no official quota API, so nothing was queried.');
  });

  it('renders a snapshot captured from response headers', async () => {
    const at = Date.UTC(2026, 11, 6, 8, 0) / 1000;
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(settings(), keyed('tavily', {
      quota: quotaOf('tavily', { limit: 1000, remaining: 250, source: 'headers', at }),
    })));
    await openQuota();
    expect(within(card('tavily')).getByTestId('search-quota-tavily').textContent)
      .toContain('Remaining 250 / 1000 · window 60s');
    expect(within(card('tavily')).getByTestId('search-quota-meta-tavily').textContent)
      .toBe(`Rate-limit headers · updated ${clock(at)}`);
    expect(within(card('tavily')).queryByRole('button', { name: 'Refresh Tavily quota' })).toBeNull();
    expect(within(card('tavily')).getByRole('progressbar', { name: 'Remaining quota' }).getAttribute('aria-valuenow'))
      .toBe('250');
  });

  it('shows only the balance without a progress bar when the quota API returns no total', async () => {
    const quota: SearchQuota = {
      provider: 'you',
      limit: null,
      remaining: 9910,
      reset_at: null,
      window: '',
      source: 'upstream',
      at: 0,
      unit: 'usd_cents',
    };
    const you = keyed('you', { quota_supported: true, quota });
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(settings(), you));
    vi.spyOn(api, 'refreshSearchQuota').mockResolvedValue({ supported: true, quota, provider: you });
    await openQuota();

    // 美元余额无总额：只显示美元余额，不显示「/ 总额」，也不画进度条。
    expect(within(card('you')).getByTestId('search-quota-you').textContent).toContain('Remaining $99.10');
    expect(within(card('you')).queryByRole('progressbar', { name: 'Remaining quota' })).toBeNull();
  });

  it('refreshes quotas when the Search section becomes active', async () => {
    const refresh = vi.spyOn(api, 'refreshSearchQuota').mockResolvedValue({
      supported: true,
      quota: quotaOf('exa'),
      provider: keyed('exa', { quota_supported: true, quota: quotaOf('exa') }),
    });
    vi.spyOn(api, 'searchSettings').mockResolvedValue(
      withProviders(settings(), keyed('exa', { quota_supported: true })),
    );

    // 未进入 Search 分区（active=false）时不预刷新。
    const { rerender } = render(<SearchSection active={false} />);
    await screen.findByTestId('search-route-open_websearch');
    expect(refresh).not.toHaveBeenCalled();

    // 进入 Search 分区（active 变 true）即触发一次额度刷新。
    rerender(<SearchSection active />);
    await waitFor(() => expect(refresh).toHaveBeenCalledWith('exa'));
  });

  it('explains why open-websearch is search only over the MCP transport', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(
      settings({ transport: 'mcp', search_providers: ['exa'], fetch_providers: ['exa'] }),
      provider('open_websearch', { fetch: false, fetch_reason: 'mcp_transport' }),
    ));
    const save = vi.spyOn(api, 'updateSearchRouting');
    const { scope } = await openSection();
    const daemon = row(scope, 'open_websearch');
    expect(within(daemon).getByText('Search only')).toBeTruthy();
    expect(daemon.textContent).toContain('MCP (stdio): search only');

    fireEvent.click(within(daemon).getByRole('switch', { name: 'Enable open-websearch' }));
    save.mockResolvedValue(updateOf(settings({ transport: 'mcp', search_providers: ['exa', 'open_websearch'], fetch_providers: ['exa'] })));
    fireEvent.click(within(bar()).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(save).toHaveBeenCalledWith({
      enabled: true, search_providers: ['exa', 'open_websearch'], fetch_providers: ['exa'],
    }));
  });

  it('does not let an unconfigured local service be switched on', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(settings(),
      provider('searxng', { configured: false, unconfigured: 'instance_url' })));
    const save = vi.spyOn(api, 'updateSearchRouting');
    const { scope } = await openSection();
    const searxng = row(scope, 'searxng');
    expect(within(searxng).getByText('Not configured')).toBeTruthy();
    expect(searxng.textContent).toContain('Set search.searxng_base_url in config.toml');
    expect(searxng.textContent).not.toContain('Configured in config.toml');
    const toggle = within(searxng).getByRole('switch', { name: 'Enable SearXNG' });
    expect(isDisabled(toggle)).toBe(true);
    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    expect(bar().getAttribute('data-open')).toBe('false');
    expect(save).not.toHaveBeenCalled();
  });

  it('still lets an enabled local service be switched off while it is unavailable', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(
      settings(), provider('open_websearch', { configured: false, unconfigured: 'daemon' }),
    ));
    const { scope } = await openSection();
    const daemon = row(scope, 'open_websearch');
    expect(within(daemon).getByText('Not configured')).toBeTruthy();
    expect(daemon.textContent).toContain('Start the daemon or install Node.js');
    const toggle = within(daemon).getByRole('switch', { name: 'Disable open-websearch' });
    expect(isDisabled(toggle)).toBe(false);
    fireEvent.click(toggle);
    expect(rows(scope)).toEqual(['exa', 'open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'you']);
    expect(bar().getAttribute('data-open')).toBe('true');
  });

  it('restores the default routing only after confirmation', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const reset = vi.spyOn(api, 'resetSearchRouting').mockResolvedValue(
      updateOf(settings({ search_providers: ['open_websearch'], fetch_providers: ['open_websearch'] }), true));
    const { scope } = await openSection();
    fireEvent.click(within(row(scope, 'exa')).getByRole('button', { name: 'Move Exa up' }));

    fireEvent.click(within(scope).getByRole('button', { name: 'Restore defaults' }));
    const confirm = within(scope).getByTestId('search-reset-confirm');
    expect(confirm.textContent).toContain('Restoring defaults resets the switch and the order');
    expect(reset).not.toHaveBeenCalled();
    fireEvent.click(within(confirm).getByRole('button', { name: 'Cancel' }));
    expect(scope.querySelector('[data-testid="search-reset-confirm"]')).toBeNull();
    expect(rows(scope)).toEqual(['exa', 'open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'you']);

    fireEvent.click(within(scope).getByRole('button', { name: 'Restore defaults' }));
    fireEvent.click(within(within(scope).getByTestId('search-reset-confirm')).getByRole('button', { name: 'Restore defaults' }));
    await waitFor(() => expect(reset).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(rows(scope)).toEqual(['open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'exa', 'you']));
    expect(scope.querySelector('[data-testid="search-reset-confirm"]')).toBeNull();
    expect(bar().getAttribute('data-open')).toBe('false');
  });

  it('re-reads the settings when the backend rejects a stale draft', async () => {
    const read = vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const message = 'Search provider tavily needs an API key before it can be enabled.';
    vi.spyOn(api, 'updateSearchRouting').mockRejectedValue(new ApiError(message, 'search_key_required', 422));
    const { scope } = await openSection();
    // 模拟服务端的 Key 在面板打开后被删掉：本地视图里 tavily 仍有 Key。
    fireEvent.click(within(row(scope, 'tavily')).getByRole('switch', { name: 'Enable Tavily' }));
    fireEvent.click(within(bar()).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(within(scope).getByRole('alert').textContent).toContain(message));
    await waitFor(() => expect(bar().getAttribute('data-open')).toBe('false'));
    expect(rows(scope)).toEqual(DEFAULT_ROWS);
  });

  it('keeps the draft and reports the failure when saving fails on the network', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    vi.spyOn(api, 'updateSearchRouting').mockRejectedValue(new Error('Offline'));
    const { scope } = await openSection();
    fireEvent.click(within(row(scope, 'exa')).getByRole('button', { name: 'Move Exa up' }));
    fireEvent.click(within(bar()).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(within(scope).getByRole('alert').textContent).toContain('Offline'));
    expect(rows(scope)).toEqual(['exa', 'open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'you']);
    expect(bar().getAttribute('data-open')).toBe('true');
  });

  it('shows a readable error when the settings cannot be read', async () => {
    vi.spyOn(api, 'searchSettings').mockRejectedValue(new Error('Backend offline'));
    render(<SearchSection active />);
    expect((await screen.findByRole('alert')).textContent).toContain('Backend offline');
    expect(screen.queryByTestId('search-unsaved')).toBeNull();
  });

  it('does not animate rows from zero offset on first reorder after mounting hidden', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const offsetTop = vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockImplementation(function (this: HTMLElement) {
      if (this.closest('[hidden]')) return 0;
      const list = this.parentElement;
      if (!this.dataset.row || !list) return 0;
      const siblings = Array.from(list.querySelectorAll<HTMLElement>('[data-row]'));
      return siblings.indexOf(this) * 48;
    });
    const animated: Array<{ id: string; transform: string }> = [];
    const originalAnimate = HTMLElement.prototype.animate;
    HTMLElement.prototype.animate = vi.fn(function (this: HTMLElement, keyframes: Keyframe[] | PropertyIndexedKeyframes | null) {
      const first = Array.isArray(keyframes) ? keyframes[0] : null;
      animated.push({ id: this.dataset.row ?? '', transform: String(first?.transform ?? '') });
      return { cancel: vi.fn() } as unknown as Animation;
    }) as typeof HTMLElement.prototype.animate;
    try {
      const { rerender } = render(<SearchSection active={false} />);
      await screen.findByTestId('search-route-exa');
      // 隐藏态完成挂载后切到可见态：仅采集真实位置，不应触发任何位移动画。
      rerender(<SearchSection active />);
      expect(animated).toEqual([]);

      // 首次交换前两行：只有被交换的两行按 ±48px 移动，其他行不动（不会从 0 飞下）。
      fireEvent.click(within(screen.getByTestId('search-route-exa')).getByRole('button', { name: 'Move Exa up' }));
      expect(animated).toEqual([
        { id: 'exa', transform: 'translateY(48px)' },
        { id: 'open_websearch', transform: 'translateY(-48px)' },
      ]);
    } finally {
      offsetTop.mockRestore();
      HTMLElement.prototype.animate = originalAnimate;
    }
  });
});

describe('settings panel integration', () => {
  it('adds the Search section and keeps its draft across section switches', async () => {
    const searches: string[] = [];
    vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      const payload = url === '/api/search/settings' ? settings()
        : url.startsWith('/api/settings/models?') ? { items: [], unavailable_providers: [] }
          : url === '/api/commands' && method === 'POST'
            ? { status: 'error', command: '', intent: '', message: 'unavailable', data: null, session_id: null, refresh_sessions: false, refresh_history: false }
            : null;
      if (url === '/api/search/settings') searches.push(method);
      const json = async () => payload ?? { error: { code: 'not_found', message: 'Not found' } };
      return { ok: payload !== null, status: payload ? 200 : 404, json } as unknown as Response;
    });
    render(<SettingsPanel health={HEALTH} theme="auto" onTheme={() => {}} onClose={() => {}} onChanged={() => {}} />);
    await screen.findByTestId('settings-models');
    await waitFor(() => expect(searches).toEqual(['GET']));

    fireEvent.click(screen.getByTestId('settings-tab-search'));
    const scope = await screen.findByTestId('settings-search', {});
    await within(scope).findByTestId('search-route-exa');
    expect(searches).toEqual(['GET']);
    expect(scope.hasAttribute('hidden')).toBe(false);
    fireEvent.click(within(scope).getByRole('button', { name: 'Move Exa up' }));

    fireEvent.click(screen.getByTestId('settings-tab-model'));
    expect(scope.hasAttribute('hidden')).toBe(true);
    fireEvent.click(screen.getByTestId('settings-tab-search'));
    expect(rows(scope)).toEqual(['exa', 'open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'you']);
    expect(searches).toEqual(['GET']);
  });
});
