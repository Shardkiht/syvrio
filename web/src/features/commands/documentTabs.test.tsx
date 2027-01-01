import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { InboxPanel, InferenceReview } from './documentTabs';

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function row(id: string, status: string, text: string) {
  return {
    id, status, text, topic: 'general', kind: 'general', question: '',
    created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
    source_ids: [], source_versions: {},
  };
}

it('drops a stale Load more page after switching inference filters', async () => {
  let resolvePending!: (value: Awaited<ReturnType<typeof api.inferencesPage>>) => void;
  const pending = new Promise<Awaited<ReturnType<typeof api.inferencesPage>>>(resolve => {
    resolvePending = resolve;
  });
  const page = vi.spyOn(api, 'inferencesPage')
    .mockResolvedValueOnce({
      items: [row('a', 'confirmed', 'Confirmed first page')], total: 2, next: 'cursor', topics: [],
    })
    .mockReturnValueOnce(pending)
    .mockResolvedValueOnce({
      items: [row('b', 'deprecated', 'Deprecated current page')], total: 1, next: null, topics: [],
    });
  render(<InferenceReview scope="documents" />);
  expect(await screen.findByText('Confirmed first page')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: /Load more/ }));
  await waitFor(() => expect(page).toHaveBeenCalledTimes(2));
  fireEvent.click(screen.getByRole('button', { name: /Deprecated/ }));
  expect(await screen.findByText('Deprecated current page')).toBeTruthy();
  await act(async () => {
    resolvePending({
      items: [row('stale', 'confirmed', 'Stale second page')], total: 3, next: 'another', topics: [],
    });
    await pending;
  });
  expect(screen.queryByText('Stale second page')).toBeNull();
  expect(screen.getByText('Deprecated current page')).toBeTruthy();
  expect(screen.queryByRole('button', { name: /Load more/ })).toBeNull();
});

it('keeps the first page and retries the same cursor when loading more fails', async () => {
  const page = vi.spyOn(api, 'inferencesPage')
    .mockResolvedValueOnce({
      items: [row('a', 'confirmed', 'First page')], total: 2, next: 'cursor', topics: [],
    })
    .mockRejectedValueOnce(new Error('Pagination failed.'))
    .mockResolvedValueOnce({
      items: [row('b', 'confirmed', 'Second page')], total: 1, next: null, topics: [],
    });
  render(<InferenceReview scope="documents" />);
  expect(await screen.findByText('First page')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: /Load more/ }));
  await waitFor(() => expect(page).toHaveBeenCalledTimes(2));
  // 首屏条目不被替换，失败就地显示在列表底部，不挂顶部横幅。
  expect(screen.getByText('First page')).toBeTruthy();
  expect(screen.getByRole('alert').textContent).toContain('Pagination failed.');
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
  const [status, query, cursor, limit, , topic] = page.mock.calls[2];
  expect([status, query, cursor, limit, topic]).toEqual(['confirmed', '', 'cursor', 30, '']);
  await screen.findByText('Second page');
  expect(screen.queryByRole('alert')).toBeNull();
});

it('drops a stale facts load-more page after the search query changes', async () => {
  vi.useFakeTimers();
  let resolveStale!: (value: Awaited<ReturnType<typeof api.pendingPage>>) => void;
  const stale = new Promise<Awaited<ReturnType<typeof api.pendingPage>>>(resolve => {
    resolveStale = resolve;
  });
  vi.spyOn(api, 'inboxCounts').mockResolvedValue({ facts: 2, inferences: 0, suggestions: 0, total: 2 });
  vi.spyOn(api, 'topics').mockResolvedValue({ topics: [] });
  const pending = vi.spyOn(api, 'pendingPage')
    .mockResolvedValueOnce({ items: [row('a', 'hypothesis', 'First fact')], total: 2, next: 1, topics: [] })
    .mockReturnValueOnce(stale)
    .mockResolvedValueOnce({ items: [row('b', 'hypothesis', 'Fresh fact')], total: 1, next: null, topics: [] });
  render(<InboxPanel onClose={vi.fn()} />);
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(screen.getByText('First fact')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: /Load more/ }));
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(pending).toHaveBeenCalledTimes(2);
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'fresh' } });
  await act(async () => { await vi.advanceTimersByTimeAsync(350); });
  expect(pending.mock.calls[2][0]).toBe('fresh');
  await act(async () => {
    resolveStale({ items: [row('stale', 'hypothesis', 'Stale fact')], total: 3, next: null, topics: [] });
  });
  expect(screen.queryByText('Stale fact')).toBeNull();
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(screen.getByText('Fresh fact')).toBeTruthy();
});
