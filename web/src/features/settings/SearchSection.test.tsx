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
const DEFAULT_ROWS = ['open_websearch', 'exa', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'you'];
const HEALTH: HealthResponse = {
  status: 'ok', version: '0.4.0.dev0', provider: 'deepseek', model: 'deepseek-flash',
  busy: false, active_turn_id: null, attachment_policy: testAttachmentPolicy,
  static_ready: true,
} as HealthResponse;

const provider = (id: string, patch: Partial<SearchProviderInfo> = {}): SearchProviderInfo => ({
  id,
  label: LABELS[id],
  kind: id === 'open_websearch' ? 'local' : CLOUD.includes(id) ? 'cloud' : 'self_hosted',
  search: true,
  fetch: id !== 'searxng',
  fetch_reason: id === 'searxng' ? 'unsupported' : '',
  credential_name: CLOUD.includes(id) ? CLOUD_ENV[id] : '',
  key_required: REQUIRED.has(id),
  has_key: false,
  auth_mode: id === 'open_websearch' ? 'local' : 'anonymous',
  paused: false,
  pause_reason: '',
  resume_at: null,
  quota_supported: false,
  quota: null,
  usage: { month: '2026-12', search: 0, fetch: 0 },
  configured: true,
  unconfigured: '',
  ...patch,
});

const keyed = (id: string, patch: Partial<SearchProviderInfo> = {}) =>
  provider(id, { has_key: true, auth_mode: 'key', ...patch });

const settings = (patch: Partial<SearchSettings> = {}): SearchSettings => ({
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
});

const withProviders = (base: SearchSettings, ...changes: SearchProviderInfo[]): SearchSettings => ({
  ...base,
  providers: base.providers.map(item => changes.find(change => change.id === item.id) ?? item),
});

const updateOf = (value: SearchSettings, warm = false): SearchSettingsUpdate => ({ ...value, warm_daemon: warm });

const quotaOf = (id: string, patch: Partial<SearchQuota> = {}): SearchQuota => ({
  provider: id, limit: 100, remaining: 80, reset_at: null, window: '60s', source: 'upstream', at: 0, ...patch,
});

const row = (scope: HTMLElement, id: string) => within(scope).getByTestId(`search-route-${id}`);
const rows = (scope: HTMLElement) =>
  within(scope).getAllByRole('listitem').map(item => item.getAttribute('data-testid')!.replace('search-route-', ''));
const card = (id: string) => within(screen.getByTestId('search-cards')).getByTestId(`search-card-${id}`);
const fill = (progress: HTMLElement) => (progress.firstElementChild as HTMLElement).style.width;
const bar = () => screen.getByTestId('search-unsaved');
const isDisabled = (el: HTMLElement) => (el as HTMLButtonElement).disabled;
function confirmRoutingSave() {
  const dialog = within(bar()).getByRole('alertdialog', { name: 'Save web search routing changes?' });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm' }));
}
const clock = (seconds: number) => formatLocalTimestamp(new Date(seconds * 1000).toISOString());
const selectedTab = () =>
  within(screen.getByRole('tablist')).getAllByRole('tab').find(tab => tab.getAttribute('aria-selected') === 'true')!.getAttribute('data-testid')!;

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

async function openQuota() {
  const { scope } = await openSection();
  fireEvent.click(screen.getByTestId('search-tab-quota'));
  return scope;
}

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe('search settings section', () => {
  it('reads once without querying quota and separates routing from cloud keys & quota tabs', async () => {
    const read = vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const quota = vi.spyOn(api, 'refreshSearchQuota');
    const { scope } = await openSection();

    expect(read).toHaveBeenCalledTimes(1);
    expect(quota).not.toHaveBeenCalled();
    expect(selectedTab()).toBe('search-tab-routing');
    expect(rows(scope)).toEqual(DEFAULT_ROWS);
    expect(within(row(scope, 'open_websearch')).getByText('Local daemon')).toBeTruthy();
    expect(within(row(scope, 'exa')).getByText('Key set')).toBeTruthy();
    expect(within(row(scope, 'searxng')).getByText('Search only')).toBeTruthy();
    expect(within(row(scope, 'you')).getByText('Key required')).toBeTruthy();
    expect(screen.queryByTestId('search-cards')).toBeNull();
    expect(bar().getAttribute('data-open')).toBe('false');

    fireEvent.click(screen.getByTestId('search-tab-quota'));
    expect(selectedTab()).toBe('search-tab-quota');
    expect(screen.queryByTestId('search-routes')).toBeNull();
    expect(within(scope).getAllByTestId(/^search-card-/).map(el => el.getAttribute('data-testid')))
      .toEqual(CLOUD.map(id => `search-card-${id}`));

    fireEvent.click(screen.getByTestId('search-tab-routing'));
    expect(selectedTab()).toBe('search-tab-routing');
    expect(rows(scope)).toEqual(DEFAULT_ROWS);
  });

  it('merges providers that share one credential into a single card', async () => {
    const shared = 'ZHIHU_ACCESS_SECRET';
    const base = settings();
    const zhihu: SearchProviderInfo = {
      ...keyed('tavily'), id: 'zhihu', label: 'Zhihu', credential_name: shared,
      key_required: true, quota_supported: true, quota: quotaOf('zhihu'),
    };
    const zhihuGlobal: SearchProviderInfo = {
      ...keyed('tavily'), id: 'zhihu_global', label: 'Zhihu Global', credential_name: shared, key_required: true,
    };
    vi.spyOn(api, 'searchSettings').mockResolvedValue({ ...base, providers: [...base.providers, zhihu, zhihuGlobal] });
    vi.spyOn(api, 'refreshSearchQuota').mockResolvedValue({ supported: true, quota: quotaOf('zhihu'), provider: zhihu });
    const scope = await openQuota();
    const ids = within(scope).getAllByTestId(/^search-card-/).map(el => el.getAttribute('data-testid'));
    expect(ids).toContain('search-card-zhihu');
    expect(ids).not.toContain('search-card-zhihu_global');
  });

  it('opens the shared credential card for a non-representative provider and enables the requested one after save', async () => {
    const shared = 'ZHIHU_ACCESS_SECRET';
    const base = settings();
    const zhihu: SearchProviderInfo = {
      ...provider('tavily'), id: 'zhihu', label: 'Zhihu', credential_name: shared,
      key_required: true, quota_supported: true, quota: quotaOf('zhihu'),
    };
    const zhihuGlobal: SearchProviderInfo = {
      ...provider('tavily'), id: 'zhihu_global', label: 'Zhihu Global', credential_name: shared, key_required: true,
    };
    const savedZhihu = keyed('tavily', {
      id: 'zhihu', label: 'Zhihu', credential_name: shared, key_required: true,
      quota_supported: true, quota: quotaOf('zhihu'),
    });
    const savedGlobal = keyed('tavily', {
      id: 'zhihu_global', label: 'Zhihu Global', credential_name: shared, key_required: true,
    });
    vi.spyOn(api, 'searchSettings').mockResolvedValue({ ...base, providers: [...base.providers, zhihu, zhihuGlobal] });
    vi.spyOn(api, 'refreshSearchQuota').mockResolvedValue({ supported: true, quota: quotaOf('zhihu'), provider: savedZhihu });
    const put = vi.spyOn(api, 'setSearchProviderKey').mockResolvedValue(updateOf({
      ...base, providers: [...base.providers, savedZhihu, savedGlobal],
    }));
    const { scope } = await openSection();

    fireEvent.click(within(row(scope, 'zhihu_global')).getByRole('switch', { name: 'Enable Zhihu Global' }));
    const form = await screen.findByTestId('search-key-form');
    expect(selectedTab()).toBe('search-tab-quota');
    expect(card('zhihu').contains(form)).toBe(true);
    expect(within(card('zhihu')).getByText(/Zhihu Global needs an API key first/)).toBeTruthy();

    fireEvent.change(form.querySelector('input')!, { target: { value: '  synthetic-zhihu-value  ' } });
    fireEvent.submit(form);
    await waitFor(() => expect(put).toHaveBeenCalledWith('zhihu', 'synthetic-zhihu-value'));
    await waitFor(() => expect(selectedTab()).toBe('search-tab-routing'));
    expect(rows(scope).slice(0, 3)).toEqual(['open_websearch', 'exa', 'zhihu_global']);
    expect(within(row(scope, 'zhihu_global')).getByRole('switch').getAttribute('aria-checked')).toBe('true');
  });

  it('supports arrow-key tab switching and caches settings when mounted hidden', async () => {
    const read = vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const { rerender } = render(<SearchSection active={false} />);
    expect(read).toHaveBeenCalledTimes(1);
    rerender(<SearchSection active />);
    await screen.findByTestId('search-route-open_websearch');
    const routing = screen.getByTestId('search-tab-routing');
    routing.focus();
    fireEvent.keyDown(routing, { key: 'ArrowRight' });
    expect(selectedTab()).toBe('search-tab-quota');
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowRight' });
    expect(selectedTab()).toBe('search-tab-routing');
    rerender(<SearchSection active={false} />);
    expect(screen.getByTestId('settings-search').hasAttribute('hidden')).toBe(true);
    rerender(<SearchSection active />);
    expect(read).toHaveBeenCalledTimes(1);
  });

  it('keeps routing edits as a draft across tabs until saved or discarded', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const save = vi.spyOn(api, 'updateSearchRouting');
    const { scope } = await openSection();

    fireEvent.click(within(row(scope, 'exa')).getByRole('button', { name: 'Move Exa up' }));
    fireEvent.click(within(row(scope, 'anysearch')).getByRole('switch', { name: 'Enable AnySearch' }));
    expect(rows(scope)).toEqual(['exa', 'open_websearch', 'anysearch', 'searxng', 'parallel_mcp', 'tavily', 'you']);
    expect(bar().getAttribute('data-open')).toBe('true');
    expect(save).not.toHaveBeenCalled();

    // 切到 Keys & quota 仍可见未保存条，可就地丢弃。
    fireEvent.click(screen.getByTestId('search-tab-quota'));
    expect(bar().getAttribute('data-open')).toBe('true');
    fireEvent.click(within(bar()).getByRole('button', { name: 'Discard' }));
    expect(bar().getAttribute('data-open')).toBe('false');
    fireEvent.click(screen.getByTestId('search-tab-routing'));
    expect(rows(scope)).toEqual(DEFAULT_ROWS);

    fireEvent.click(within(row(scope, 'open_websearch')).getByRole('button', { name: 'Move open-websearch down' }));
    expect(rows(scope)).toEqual(['exa', 'open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'you']);
    fireEvent.click(within(row(scope, 'open_websearch')).getByRole('switch', { name: 'Disable open-websearch' }));
    save.mockResolvedValue(updateOf(settings({ search_providers: ['exa'], fetch_providers: ['exa'] })));
    fireEvent.click(within(bar()).getByRole('button', { name: 'Save' }));
    confirmRoutingSave();
    await waitFor(() => expect(save).toHaveBeenCalledWith({
      enabled: true, search_providers: ['exa'], fetch_providers: ['exa'],
    }));
    await waitFor(() => expect(bar().getAttribute('data-open')).toBe('false'));
  });

  it('keeps routing controls visible and only disables them while a save is in flight', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    let resolveSave: (value: SearchSettingsUpdate) => void = () => {};
    vi.spyOn(api, 'updateSearchRouting').mockImplementation(
      () => new Promise<SearchSettingsUpdate>((resolve) => { resolveSave = resolve; }),
    );
    const { scope } = await openSection();
    fireEvent.click(within(row(scope, 'exa')).getByRole('button', { name: 'Move Exa up' }));
    fireEvent.click(within(bar()).getByRole('button', { name: 'Save' }));
    confirmRoutingSave();

    const routes = screen.getByTestId('search-routes').parentElement!;
    expect(routes.getAttribute('data-busy')).toBe('true');
    expect(routes.hasAttribute('data-switch-off')).toBe(false);
    // 请求进行中保留所有控件可见（仅 disabled），不隐藏也不闪暗整表。
    const exaSwitch = within(row(scope, 'exa')).getByRole('switch', { name: 'Disable Exa' });
    const moveDown = within(row(scope, 'exa')).getByRole('button', { name: 'Move Exa down' });
    expect(isDisabled(exaSwitch)).toBe(true);
    expect(isDisabled(moveDown)).toBe(true);
    expect(moveDown.parentElement!.parentElement!.classList.contains('search-route-actions')).toBe(true);
    expect(within(bar()).getByRole('button', { name: 'Saving…' })).toBeTruthy();

    resolveSave(updateOf(settings({
      search_providers: ['exa', 'open_websearch'], fetch_providers: ['exa', 'open_websearch'],
    })));
    await waitFor(() => expect(routes.hasAttribute('data-busy')).toBe(false));
    expect(rows(scope).slice(0, 2)).toEqual(['exa', 'open_websearch']);
    expect(isDisabled(within(row(scope, 'exa')).getByRole('switch', { name: 'Disable Exa' }))).toBe(false);
  });

  it('routes search-only providers and merges fetch-only entries into the shared order', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings({
      search_providers: ['open_websearch', 'exa'], fetch_providers: ['open_websearch', 'tavily'],
    }));
    const save = vi.spyOn(api, 'updateSearchRouting');
    const { scope } = await openSection();
    expect(rows(scope)).toEqual(['open_websearch', 'exa', 'tavily', 'searxng', 'anysearch', 'parallel_mcp', 'you']);
    fireEvent.click(within(row(scope, 'searxng')).getByRole('switch', { name: 'Enable SearXNG' }));
    save.mockResolvedValue(updateOf(settings({
      search_providers: ['open_websearch', 'exa', 'tavily', 'searxng'],
      fetch_providers: ['open_websearch', 'exa', 'tavily'],
    })));
    fireEvent.click(within(bar()).getByRole('button', { name: 'Save' }));
    confirmRoutingSave();
    await waitFor(() => expect(save).toHaveBeenCalledWith({
      enabled: true,
      search_providers: ['open_websearch', 'exa', 'tavily', 'searxng'],
      fetch_providers: ['open_websearch', 'exa', 'tavily'],
    }));
  });

  it('previews drag reorder on drop and restores order on cancel', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(
      settings({ search_providers: ['open_websearch', 'exa', 'tavily'], fetch_providers: ['open_websearch', 'exa', 'tavily'] }),
    );
    const { scope } = await openSection();
    expect(dragStart('tavily')).toHaveBeenCalledWith('text/plain', 'tavily');
    dragOver(row(scope, 'open_websearch'), -10);
    expect(rows(scope)).toEqual(['tavily', 'open_websearch', 'exa', 'searxng', 'anysearch', 'parallel_mcp', 'you']);
    expect(bar().getAttribute('data-open')).toBe('true');

    // 未 drop 直接结束则回滚。
    fireEvent.dragEnd(row(scope, 'tavily').querySelector('.search-grip')!);
    expect(rows(scope)).toEqual(['open_websearch', 'exa', 'tavily', 'searxng', 'anysearch', 'parallel_mcp', 'you']);
    expect(bar().getAttribute('data-open')).toBe('false');

    dragStart('tavily');
    dragOver(row(scope, 'open_websearch'), -10);
    fireEvent.drop(within(scope).getByTestId('search-routes'));
    fireEvent.dragEnd(row(scope, 'tavily').querySelector('.search-grip')!);
    expect(rows(scope)).toEqual(['tavily', 'open_websearch', 'exa', 'searxng', 'anysearch', 'parallel_mcp', 'you']);
  });

  it('disables rows when search is off, refuses empty routing, and saves the global toggle', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const save = vi.spyOn(api, 'updateSearchRouting');
    const { scope } = await openSection();
    const toggle = within(scope).getByRole('switch', { name: 'Enable web search' });
    // 关闭提示常驻占位，只切换可见性，避免拨动总开关时下方内容上下跳动。
    const offHint = scope.querySelector<HTMLElement>('.search-off-hint')!;
    expect(offHint.getAttribute('data-visible')).toBe('false');

    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    expect(offHint.getAttribute('data-visible')).toBe('true');
    expect(isDisabled(within(row(scope, 'exa')).getByRole('switch', { name: 'Disable Exa' }))).toBe(true);

    save.mockResolvedValue(updateOf(settings({ enabled: false })));
    fireEvent.click(within(bar()).getByRole('button', { name: 'Save' }));
    confirmRoutingSave();
    await waitFor(() => expect(save).toHaveBeenCalledWith({
      enabled: false, search_providers: ['open_websearch', 'exa'], fetch_providers: ['open_websearch', 'exa'],
    }));
    await waitFor(() => expect(bar().getAttribute('data-open')).toBe('false'));

    fireEvent.click(within(scope).getByRole('switch', { name: 'Enable web search' }));
    fireEvent.click(within(row(scope, 'open_websearch')).getByRole('switch', { name: 'Disable open-websearch' }));
    fireEvent.click(within(row(scope, 'exa')).getByRole('switch', { name: 'Disable Exa' }));
    expect(within(bar()).getByText('Enable at least one provider.')).toBeTruthy();
    expect(isDisabled(within(bar()).getByRole('button', { name: 'Save' }))).toBe(true);
  });

  it('prompts for a missing key, adds the provider after save, and cancels cleanly', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const put = vi.spyOn(api, 'setSearchProviderKey');
    const { scope } = await openSection();

    fireEvent.click(within(row(scope, 'you')).getByRole('switch', { name: 'Enable You.com' }));
    const cancelledForm = await screen.findByTestId('search-key-form');
    expect(selectedTab()).toBe('search-tab-quota');
    expect(isDisabled(within(cancelledForm).getByRole('button', { name: 'Save' }))).toBe(true);
    fireEvent.keyDown(cancelledForm, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('search-key-form')).toBeNull());
    expect(selectedTab()).toBe('search-tab-routing');
    expect(rows(scope)).toEqual(DEFAULT_ROWS);

    fireEvent.click(within(row(scope, 'you')).getByRole('switch', { name: 'Enable You.com' }));
    const form = await screen.findByTestId('search-key-form');
    put.mockResolvedValue(updateOf(withProviders(settings(), keyed('you'))));
    fireEvent.change(form.querySelector('input')!, { target: { value: '  synthetic-ydc-value  ' } });
    fireEvent.submit(form);
    await waitFor(() => expect(put).toHaveBeenCalledWith('you', 'synthetic-ydc-value'));
    expect(selectedTab()).toBe('search-tab-routing');
    expect(rows(scope)).toEqual(['open_websearch', 'exa', 'you', 'searxng', 'anysearch', 'parallel_mcp', 'tavily']);
    expect(within(row(scope, 'you')).getByText('Key set')).toBeTruthy();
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
    expect(within(card('tavily')).getByRole('alertdialog', { name: 'Confirm update key for Tavily' })).toBeTruthy();
    expect(api.setSearchProviderKey).not.toHaveBeenCalled();
    fireEvent.click(within(within(card('tavily')).getByTestId('search-update-key')).getByRole('button', { name: 'Confirm' }));
    await within(card('tavily')).findByText(message);
    expect((form.querySelector('input') as HTMLInputElement).value).toBe('synthetic-tavily-value');
  });

  it.each([
    {
      name: 'optional key keeps routing and warns about anonymous mode',
      target: 'anysearch',
      initial: () => withProviders(
        settings({ search_providers: ['open_websearch', 'exa', 'anysearch'], fetch_providers: ['open_websearch', 'exa', 'anysearch'] }),
        keyed('anysearch'),
      ),
      after: () => settings({ search_providers: ['open_websearch', 'exa', 'anysearch'], fetch_providers: ['open_websearch', 'exa', 'anysearch'] }),
      warning: 'keep running anonymously with a lower quota',
      expectedBadge: 'Anonymous',
      expectedOrder: ['open_websearch', 'exa', 'anysearch', 'searxng', 'parallel_mcp', 'tavily', 'you'],
    },
    {
      name: 'required key drops provider from routing',
      target: 'exa',
      initial: () => settings({ search_providers: ['exa'], fetch_providers: ['exa'] }),
      after: () => withProviders(settings({ search_providers: ['open_websearch'], fetch_providers: ['open_websearch'] }), provider('exa')),
      warning: 'also be removed from routing',
      expectedBadge: 'Key required',
      expectedOrder: ['open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'exa', 'you'],
    },
  ])('handles key removal ($name)', async ({ target, initial, after, warning, expectedBadge, expectedOrder }) => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(initial());
    const remove = vi.spyOn(api, 'deleteSearchProviderKey').mockResolvedValue(updateOf(after()));
    const scope = await openQuota();

    fireEvent.click(within(card(target)).getByRole('button', { name: 'Remove API key' }));
    expect(within(card(target)).getByRole('alertdialog').textContent).toContain(warning);
    expect(remove).not.toHaveBeenCalled();
    fireEvent.submit(within(card(target)).getByTestId('search-remove-key'));
    await waitFor(() => expect(remove).toHaveBeenCalledWith(target));
    await waitFor(() => expect(within(card(target)).getByText(expectedBadge)).toBeTruthy());
    fireEvent.click(screen.getByTestId('search-tab-routing'));
    expect(rows(scope)).toEqual(expectedOrder);
  });

  it('shows pause state in routing and quota tabs and resumes on request', async () => {
    const resumeAt = Date.UTC(2026, 11, 6, 9, 30) / 1000;
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(settings(), keyed('exa', {
      paused: true, pause_reason: 'insufficient_credits', resume_at: resumeAt,
    })));
    const resume = vi.spyOn(api, 'resumeSearchProvider').mockResolvedValue(updateOf(settings()));
    const { scope } = await openSection();
    expect(within(row(scope, 'exa')).getByText('Paused')).toBeTruthy();
    fireEvent.click(screen.getByTestId('search-tab-quota'));
    const banner = within(card('exa')).getByTestId('search-pause-exa');
    expect(banner.textContent).toContain('Paused: Out of credits.');
    expect(banner.textContent).toContain(`Resumes automatically at ${clock(resumeAt)}.`);

    fireEvent.click(within(banner).getByRole('button', { name: 'Resume now' }));
    await waitFor(() => expect(resume).toHaveBeenCalledWith('exa'));
    await within(card('exa')).findByText('Exa resumed.');
    expect(within(card('exa')).queryByTestId('search-pause-exa')).toBeNull();
  });

  it('renders quota progress only when supported or captured from headers and refreshes when activated', async () => {
    const at = Date.UTC(2026, 11, 6, 8, 0) / 1000;
    const quota = quotaOf('exa', { remaining: 80, reset_at: at + 60, at });
    const nextQuota = quotaOf('exa', { remaining: 75, reset_at: at + 60, at: at + 30 });
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(
      settings(),
      keyed('tavily', {
        usage: { month: '2026-12', search: 4, fetch: 1 },
        quota: quotaOf('tavily', { limit: 1000, remaining: 250, source: 'headers', at }),
      }),
      keyed('exa', { quota_supported: true }),
      keyed('you', {
        quota_supported: false,
        quota: { provider: 'you', limit: null, remaining: 9910, reset_at: null, window: '', source: 'upstream', at: 0, unit: 'usd_cents' },
      }),
    ));
    const refresh = vi.spyOn(api, 'refreshSearchQuota')
      .mockResolvedValueOnce({ supported: true, quota, provider: keyed('exa', { quota_supported: true, quota }) })
      .mockResolvedValueOnce({ supported: true, quota: nextQuota, provider: keyed('exa', { quota_supported: true, quota: nextQuota }) })
      .mockResolvedValueOnce({ supported: false, quota: null, provider: provider('exa') });

    const { rerender } = render(<SearchSection active={false} />);
    await screen.findByTestId('search-route-open_websearch');
    expect(refresh).not.toHaveBeenCalled();

    rerender(<SearchSection active />);
    fireEvent.click(screen.getByTestId('search-tab-quota'));
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    expect(fill(within(card('exa')).getByRole('progressbar', { name: 'Remaining quota' }))).toBe('80%');
    expect(within(card('tavily')).getByTestId('search-quota-meta-tavily').textContent).toBe(`Rate-limit headers · updated ${clock(at)}`);
    expect(within(card('tavily')).queryByRole('button', { name: 'Refresh Tavily quota' })).toBeNull();
    expect(within(card('you')).getByTestId('search-quota-you').textContent).toContain('Remaining $99.10');
    expect(within(card('you')).queryByRole('progressbar', { name: 'Remaining quota' })).toBeNull();

    fireEvent.click(within(card('exa')).getByRole('button', { name: 'Refresh Exa quota' }));
    await waitFor(() => expect(fill(within(card('exa')).getByRole('progressbar', { name: 'Remaining quota' }))).toBe('75%'));

    fireEvent.click(within(card('exa')).getByRole('button', { name: 'Refresh Exa quota' }));
    await within(card('exa')).findByText('This provider has no official quota API, so nothing was queried.');
  });

  it('requires a key before querying an official quota API', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(settings(), provider('exa', { quota_supported: true })));
    const refresh = vi.spyOn(api, 'refreshSearchQuota');
    await openQuota();
    expect(isDisabled(within(card('exa')).getByRole('button', { name: 'Refresh Exa quota' }))).toBe(true);
    expect(refresh).not.toHaveBeenCalled();
  });

  it('handles MCP search-only mode and unconfigured local services', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(withProviders(
      settings({ transport: 'mcp', search_providers: ['open_websearch'], fetch_providers: [] }),
      provider('open_websearch', { fetch: false, fetch_reason: 'mcp_transport', configured: false, unconfigured: 'daemon' }),
      provider('searxng', { configured: false, unconfigured: 'instance_url' }),
    ));
    const { scope } = await openSection();
    expect(within(row(scope, 'open_websearch')).getByText('Search only')).toBeTruthy();
    expect(isDisabled(within(row(scope, 'open_websearch')).getByRole('switch', { name: 'Disable open-websearch' }))).toBe(false);
    expect(isDisabled(within(row(scope, 'searxng')).getByRole('switch', { name: 'Enable SearXNG' }))).toBe(true);
    expect(row(scope, 'searxng').textContent).toContain('Set search.searxng_base_url in search.toml');
  });

  it('restores default routing only after confirmation', async () => {
    vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const reset = vi.spyOn(api, 'resetSearchRouting').mockResolvedValue(
      updateOf(settings({ search_providers: ['open_websearch'], fetch_providers: ['open_websearch'] }), true),
    );
    const { scope } = await openSection();
    fireEvent.click(within(row(scope, 'exa')).getByRole('button', { name: 'Move Exa up' }));
    fireEvent.click(within(scope).getByRole('button', { name: 'Restore defaults' }));
    fireEvent.click(within(within(scope).getByTestId('search-reset-confirm')).getByRole('button', { name: 'Cancel' }));
    expect(reset).not.toHaveBeenCalled();

    fireEvent.click(within(scope).getByRole('button', { name: 'Restore defaults' }));
    fireEvent.click(within(within(scope).getByTestId('search-reset-confirm')).getByRole('button', { name: 'Restore defaults' }));
    await waitFor(() => expect(reset).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(rows(scope)).toEqual(['open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'exa', 'you']));
    expect(bar().getAttribute('data-open')).toBe('false');
  });

  it('handles stale save rejection, network failure, and initial load error', async () => {
    const read = vi.spyOn(api, 'searchSettings').mockResolvedValue(settings());
    const save = vi.spyOn(api, 'updateSearchRouting')
      .mockRejectedValueOnce(new Error('Offline'))
      .mockRejectedValueOnce(new ApiError('tavily needs an API key.', 'search_key_required', 422));
    const { scope, unmount } = await openSection();

    // 网络失败保留草稿。
    fireEvent.click(within(row(scope, 'exa')).getByRole('button', { name: 'Move Exa up' }));
    fireEvent.click(within(bar()).getByRole('button', { name: 'Save' }));
    confirmRoutingSave();
    await waitFor(() => expect(within(scope).getByRole('alert').textContent).toContain('Offline'));
    expect(bar().getAttribute('data-open')).toBe('true');

    // 422 过期草稿自动重读服务端配置并清掉脏状态。
    fireEvent.click(within(bar()).getByRole('button', { name: 'Save' }));
    confirmRoutingSave();
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(bar().getAttribute('data-open')).toBe('false'));
    expect(save).toHaveBeenCalledTimes(2);
    unmount();

    read.mockRejectedValueOnce(new Error('Backend offline'));
    render(<SearchSection active />);
    expect((await screen.findByRole('alert')).textContent).toContain('Backend offline');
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
    const scope = await screen.findByTestId('settings-search');
    await within(scope).findByTestId('search-route-exa');
    fireEvent.click(within(scope).getByRole('button', { name: 'Move Exa up' }));

    fireEvent.click(screen.getByTestId('settings-tab-model'));
    expect(scope.hasAttribute('hidden')).toBe(true);
    fireEvent.click(screen.getByTestId('settings-tab-search'));
    expect(rows(scope)).toEqual(['exa', 'open_websearch', 'searxng', 'anysearch', 'parallel_mcp', 'tavily', 'you']);
    expect(searches).toEqual(['GET']);
  });
});
