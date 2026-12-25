import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setLanguage } from '../../shared/i18n';
import { UsageSection } from './UsageSection';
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
    const totals = await screen.findByTestId('usage-totals');
    const stat = (label: string) => within(totals).getByText(label).parentElement!;
    expect(stat('Total tokens').textContent).toContain((1500).toLocaleString());
    expect(stat('Input tokens').textContent).toContain((1200).toLocaleString());
    expect(stat('Output tokens').textContent).toContain((300).toLocaleString());
    expect(stat('Requests').textContent).toContain((6).toLocaleString());

    const providers = screen.getAllByTestId(/^usage-provider-/).map(row => row.querySelector('th')?.textContent);
    expect(providers).toEqual(['openai', 'deepseek']);
    const models = screen.getAllByTestId(/^usage-model-/).map(row => row.querySelector('th')?.textContent);
    expect(models).toEqual(['openai/gpt-5', 'deepseek/deepseek-flash']);
    const sources = screen.getAllByTestId(/^usage-source-/).map(row => row.querySelector('th')?.textContent);
    expect(sources).toEqual(['Chat', 'Dream']);
    expect(state.urls).toEqual(['/api/usage/llm?range=month']);

    fireEvent.click(screen.getByTestId('usage-range-today'));
    await waitFor(() => expect(stat('Total tokens').textContent).toContain((150).toLocaleString()));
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
});
