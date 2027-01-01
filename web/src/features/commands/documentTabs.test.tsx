import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { InferenceReview } from './documentTabs';

afterEach(() => vi.restoreAllMocks());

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
