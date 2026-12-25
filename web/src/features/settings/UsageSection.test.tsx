import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setLanguage } from '../../shared/i18n';
import { formatUsageCount, UsageSection } from './UsageSection';
import type { LlmUsageResponse } from '../../types';

const USAGE_MONTH: LlmUsageResponse = {
  range: 'month',
  total: { prompt_tokens: 1200, completion_tokens: 300, total_tokens: 1500, requests: 6 },
  by_provider: [
    { provider: 'deepseek', prompt_tokens: 300, completion_tokens: 100, total_tokens: 400, requests: 2 },
    { provider: 'openai', prompt_tokens: 900, completion_tokens: 200, total_tokens: 1100, requests: 4 },
  ],
  by_model: [
    // 故意按升序给出，验证界面按 total_tokens 降序展示。
    { provider: 'deepseek', model: 'deepseek-flash', prompt_tokens: 300, completion_tokens: 100, total_tokens: 400, requests: 2 },
    { provider: 'openai', model: 'gpt-5', prompt_tokens: 900, completion_tokens: 200, total_tokens: 1100, requests: 4 },
  ],
  by_source: [
    { source: 'dream', prompt_tokens: 200, completion_tokens: 50, total_tokens: 250, requests: 1 },
    { source: 'chat', prompt_tokens: 1000, completion_tokens: 250, total_tokens: 1250, requests: 5 },
  ],
};

const USAGE_TODAY: LlmUsageResponse = {
  range: 'today',
  total: { prompt_tokens: 100, completion_tokens: 50, total_tokens: 150, requests: 1 },
  by_provider: [{ provider: 'openai', prompt_tokens: 100, completion_tokens: 50, total_tokens: 150, requests: 1 }],
  by_model: [{ provider: 'openai', model: 'gpt-5', prompt_tokens: 100, completion_tokens: 50, total_tokens: 150, requests: 1 }],
  by_source: [{ source: 'chat', prompt_tokens: 100, completion_tokens: 50, total_tokens: 150, requests: 1 }],
};

function json(payload: unknown, status = 200): Response {
  return { ok: status >= 200 && status < 300, status, json: async () => payload } as unknown as Response;
}

/** 只响应 /api/usage/llm?range=...；state.mode 可在用例中途切换成功/失败。 */
function installFetch() {
  const state = { mode: 'ok' as 'ok' | 'fail', urls: [] as string[] };
  vi.stubGlobal('fetch', async (url: string) => {
    state.urls.push(url);
    if (!url.startsWith('/api/usage/llm')) return json({ error: { code: 'not_found', message: 'Not found' } }, 404);
    if (state.mode === 'fail') {
      return json({ error: { code: 'backend_unavailable', message: 'Backend unavailable.' } }, 503);
    }
    return json(url.includes('range=today') ? USAGE_TODAY : USAGE_MONTH);
  });
  return state;
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); setLanguage('en'); localStorage.removeItem('syvrio.language'); });

describe('usage section', () => {
  it('shows totals, providers, models, sources and switches ranges', async () => {
    const state = installFetch();
    render(<UsageSection />);
    await screen.findByTestId('usage-totals');
    // 每次重新查询：切换范围期间旧的 totals 节点会被加载过渡态移除。
    const stat = (label: string) => within(screen.getByTestId('usage-totals')).getByText(label).parentElement!;
    expect(stat('Total tokens').textContent).toContain((1500).toLocaleString());
    expect(stat('Input tokens').textContent).toContain((1200).toLocaleString());
    expect(stat('Output tokens').textContent).toContain((300).toLocaleString());
    expect(stat('Requests').textContent).toContain((6).toLocaleString());

    const providers = screen.getAllByTestId(/^usage-provider-/).map(row => row.querySelector('th')?.textContent);
    expect(providers).toEqual(['openai', 'deepseek']);
    const models = screen.getAllByTestId(/^usage-model-/).map(row => row.querySelector('th')?.textContent);
    expect(models).toEqual(['openai/gpt-5', 'deepseek/deepseek-flash']);
    const modelName = screen.getByTestId('usage-model-openai-gpt-5').querySelector<HTMLElement>('.usage-name-ellipsis')!;
    // 未截断时不挂浮窗提示，仅当实际溢出截断时才在悬停时提供完整名称。
    Object.defineProperty(modelName, 'clientWidth', { configurable: true, value: 200 });
    Object.defineProperty(modelName, 'scrollWidth', { configurable: true, value: 120 });
    fireEvent.pointerOver(modelName);
    expect(modelName.getAttribute('title')).toBeNull();

    Object.defineProperty(modelName, 'scrollWidth', { configurable: true, value: 260 });
    fireEvent.pointerOver(modelName);
    expect(modelName.getAttribute('title')).toBe('openai/gpt-5');

    Object.defineProperty(modelName, 'scrollWidth', { configurable: true, value: 120 });
    fireEvent.pointerOver(modelName);
    expect(modelName.getAttribute('title')).toBeNull();
    const sources = screen.getAllByTestId(/^usage-source-/).map(row => row.querySelector('th')?.textContent);
    expect(sources).toEqual(['Chat', 'Dream']);
    expect(state.urls).toEqual(['/api/usage/llm?range=month']);

    fireEvent.click(screen.getByTestId('usage-range-today'));
    await waitFor(() => expect(stat('Total tokens').textContent).toBe(`Total tokens${(150).toLocaleString()}`));
    expect(state.urls).toEqual(['/api/usage/llm?range=month', '/api/usage/llm?range=today']);
  });

  it('shows a retryable error when the first load fails', async () => {
    const state = installFetch();
    state.mode = 'fail';
    render(<UsageSection />);
    const alert = await screen.findByTestId('settings-usage-error');
    expect(alert.textContent).toContain('Backend unavailable.');
    expect(screen.queryByTestId('usage-totals')).toBeNull();

    state.mode = 'ok';
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByTestId('usage-totals')).toBeTruthy();
    expect(screen.queryByTestId('settings-usage-error')).toBeNull();
    expect(state.urls).toHaveLength(2);
  });

  it('keeps the loaded numbers visible when a refresh fails', async () => {
    const state = installFetch();
    render(<UsageSection />);
    await screen.findByTestId('usage-totals');

    state.mode = 'fail';
    fireEvent.click(screen.getByTestId('usage-refresh'));
    expect(await screen.findByTestId('settings-usage-error')).toBeTruthy();
    expect(screen.getByTestId('usage-totals')).toBeTruthy();

    state.mode = 'ok';
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(screen.queryByTestId('settings-usage-error')).toBeNull());
    expect(screen.getByTestId('usage-totals')).toBeTruthy();
    expect(state.urls).toHaveLength(3);
  });

  it('shows a loading transition while switching ranges instead of stale numbers', async () => {
    let resolveToday: (response: Response) => void = () => {};
    const urls: string[] = [];
    vi.stubGlobal('fetch', (url: string) => {
      urls.push(url);
      if (url.includes('range=today')) {
        return new Promise<Response>((resolve) => { resolveToday = resolve; });
      }
      return Promise.resolve(json(USAGE_MONTH));
    });
    render(<UsageSection />);
    const totals = await screen.findByTestId('usage-totals');
    expect(totals.textContent).toContain((1500).toLocaleString());

    fireEvent.click(screen.getByTestId('usage-range-today'));
    expect(screen.getByTestId('usage-range-today').getAttribute('aria-pressed')).toBe('true');
    // 新范围高亮期间不展示旧范围数字，而是给出明确的加载过渡态。
    expect(screen.queryByTestId('usage-totals')).toBeNull();
    const loading = screen.getByTestId('usage-loading');
    expect(loading.textContent).toBe('Loading usage…');
    expect(loading.getAttribute('aria-busy')).toBe('true');
    expect(loading.getAttribute('role')).toBe('status');
    expect(screen.queryByTestId('settings-usage-error')).toBeNull();

    await act(async () => { resolveToday(json(USAGE_TODAY)); });
    expect(screen.queryByTestId('usage-loading')).toBeNull();
    expect(screen.getByTestId('usage-totals').textContent).toContain((150).toLocaleString());
    expect(urls).toEqual(['/api/usage/llm?range=month', '/api/usage/llm?range=today']);
  });

  it('compacts large counts into K/M/B units and exposes exact numbers via title', async () => {
    expect(formatUsageCount(9_999)).toEqual({ text: (9_999).toLocaleString() });
    expect(formatUsageCount(78_350)).toEqual({ text: '78.4K', title: (78_350).toLocaleString() });
    expect(formatUsageCount(999_950)).toEqual({ text: '1M', title: (999_950).toLocaleString() });
    expect(formatUsageCount(1_250_400)).toEqual({ text: '1.25M', title: (1_250_400).toLocaleString() });
    expect(formatUsageCount(1_080_000_000)).toEqual({ text: '1.08B', title: (1_080_000_000).toLocaleString() });

    const large: LlmUsageResponse = {
      range: 'month',
      total: { prompt_tokens: 1_250_400, completion_tokens: 78_350, total_tokens: 1_328_750, requests: 420 },
      by_provider: [{ provider: 'openai', prompt_tokens: 1_250_400, completion_tokens: 78_350, total_tokens: 1_328_750, requests: 420 }],
      by_model: [{ provider: 'openai', model: 'gpt-5', prompt_tokens: 1_250_400, completion_tokens: 78_350, total_tokens: 1_328_750, requests: 420 }],
      by_source: [{ source: 'chat', prompt_tokens: 1_250_400, completion_tokens: 78_350, total_tokens: 1_328_750, requests: 420 }],
    };
    vi.stubGlobal('fetch', async () => json(large));
    render(<UsageSection />);
    const totals = await screen.findByTestId('usage-totals');
    const totalValue = within(totals).getByText('1.33M');
    expect(totalValue.getAttribute('title')).toBe((1_328_750).toLocaleString());
    const providerRow = screen.getByTestId('usage-provider-openai');
    expect(within(providerRow).getByText('1.25M').getAttribute('title')).toBe((1_250_400).toLocaleString());
    expect(within(providerRow).getByText('78.4K').getAttribute('title')).toBe((78_350).toLocaleString());
  });

  it('plays a full refresh spin animation and reports refreshed status on manual refresh', async () => {
    installFetch();
    const updateTiming = vi.fn();
    const play = vi.fn(() => { fakeAnimation.playState = 'running'; });
    const fakeAnimation = {
      playState: 'paused',
      currentTime: 0,
      effect: { getTiming: () => ({ duration: 900 }), updateTiming },
      play,
    };

    render(<UsageSection />);
    await screen.findByTestId('usage-totals');
    const refreshBtn = screen.getByTestId('usage-refresh');
    const svg = refreshBtn.querySelector('svg')!;
    Object.defineProperty(svg, 'getAnimations', { configurable: true, value: () => [fakeAnimation] });

    fireEvent.click(refreshBtn);
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('Usage refreshed.'));
    expect(play).toHaveBeenCalledTimes(1);
    expect(updateTiming).toHaveBeenCalledWith({ iterations: Infinity });
    expect(updateTiming).toHaveBeenLastCalledWith({ iterations: 1 });
  });
});
