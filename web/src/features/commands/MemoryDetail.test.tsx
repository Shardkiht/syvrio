import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { api, ApiError } from '../../api/client';
import type { MemoryDetail as MemoryDetailData } from '../../types';
import { MemoryDetail } from './MemoryDetail';

const base: MemoryDetailData = {
  id: 'mem-detail',
  topic: 'notes',
  topic_title: 'Notes',
  text: 'Visited the hall.',
  revision: 1,
  status: 'active',
  timestamp: '2026-01-05T10:00:00+00:00',
  context: { event_time: '2026-01', location: 'Old hall' },
  supersedes: 'mem-old',
  source: { session_id: 'sess-1', message_id: 'msg-1' },
  versions: [{
    commit_id: 1, revision: 1, topic: 'notes', status: 'active', text: 'Visited the hall.',
    timestamp: '2026-01-05T10:00:00+00:00', context: { event_time: '2026-01', location: 'Old hall' },
    supersedes: null, changed_at: '2026-01-05T10:00:00+00:00',
  }],
  chain: [
    { id: 'mem-old', topic: 'notes', status: 'deprecated', text: 'Plans to visit.', revision: 2, timestamp: '2025-12-01T09:00:00+00:00', supersedes: null, current: false },
    { id: 'mem-detail', topic: 'notes', status: 'active', text: 'Visited the hall.', revision: 1, timestamp: '2026-01-05T10:00:00+00:00', supersedes: 'mem-old', current: true },
  ],
};
const conflict = new ApiError('The memory changed. Refresh before correcting it.', 'memory_changed', 409);
const node: MemoryDetailData = {
  id: 'mem-old',
  topic: 'notes',
  topic_title: 'Notes',
  text: 'Plans to visit.',
  revision: 5,
  status: 'active',
  timestamp: '2025-12-01T09:00:00+00:00',
  context: { location: 'Hall A' },
  supersedes: null,
  source: null,
  versions: [{
    commit_id: 2, revision: 5, topic: 'notes', status: 'active', text: 'Plans to visit.',
    timestamp: '2025-12-01T09:00:00+00:00', context: { location: 'Hall A' },
    supersedes: null, changed_at: '2025-12-01T09:00:00+00:00',
  }],
  chain: [
    { id: 'mem-old', topic: 'notes', status: 'active', text: 'Plans to visit.', revision: 5, timestamp: '2025-12-01T09:00:00+00:00', supersedes: null, current: true },
    { id: 'mem-detail', topic: 'notes', status: 'deprecated', text: 'Visited the hall.', revision: 2, timestamp: '2026-01-05T10:00:00+00:00', supersedes: 'mem-old', current: false },
  ],
};
function deferred<T>() {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}
const button = (name: string) => screen.getByRole<HTMLButtonElement>('button', { name });
afterEach(() => { vi.restoreAllMocks(); cleanup(); });

it('writes only changed context fields after confirmation and re-confirms against the latest revision', async () => {
  const saved = { ...base, revision: 3, context: { location: 'New hall' } };
  const read = vi.spyOn(api, 'memoryDetail')
    .mockResolvedValueOnce(base)
    .mockResolvedValueOnce({ ...base, revision: 2, text: 'Visited the hall twice.' })
    .mockResolvedValue(saved);
  const edit = vi.spyOn(api, 'editMemoryContext')
    .mockRejectedValueOnce(conflict)
    .mockResolvedValueOnce({ id: base.id, revision: saved.revision, context: saved.context });
  render(<MemoryDetail id={base.id} domId="detail" onDeprecated={vi.fn()} />);
  await screen.findByText('Old hall');
  fireEvent.click(button('Edit context'));
  fireEvent.change(screen.getByLabelText('Location'), { target: { value: 'New hall' } });
  fireEvent.change(screen.getByLabelText('Event date'), { target: { value: '' } });
  fireEvent.click(button('Save'));
  expect(edit).not.toHaveBeenCalled();
  fireEvent.click(button('Confirm save'));
  // 冲突后保留草稿、就地展示最新正文与版本，并收起确认浮层。
  expect(await screen.findByText('Visited the hall twice.')).toBeTruthy();
  expect(screen.getByLabelText<HTMLInputElement>('Location').value).toBe('New hall');
  expect(screen.queryByRole('button', { name: 'Confirm save' })).toBeNull();
  expect(edit).toHaveBeenNthCalledWith(1, base.id, { event_time: null, location: 'New hall' }, 1);
  fireEvent.click(button('Save'));
  fireEvent.click(button('Confirm save'));
  expect(edit).toHaveBeenNthCalledWith(2, base.id, { event_time: null, location: 'New hall' }, 2);
  expect(await screen.findByText('Context saved.')).toBeTruthy();
  expect(screen.queryByLabelText('Location')).toBeNull();
  expect(read).toHaveBeenCalledTimes(3);
});

it('deprecates only after confirmation, refreshes on conflict, and keeps the receipt in place', async () => {
  const read = vi.spyOn(api, 'memoryDetail')
    .mockResolvedValueOnce(base)
    .mockResolvedValueOnce({ ...base, revision: 2 })
    .mockResolvedValue({ ...base, revision: 3, status: 'deprecated' });
  const deprecate = vi.spyOn(api, 'deprecateMemory')
    .mockRejectedValueOnce(new ApiError('The memory changed. Refresh before deprecating it.', 'memory_changed', 409))
    .mockResolvedValueOnce({ id: base.id, revision: 3, status: 'deprecated' });
  const onDeprecated = vi.fn();
  render(<MemoryDetail id={base.id} domId="detail" onDeprecated={onDeprecated} />);
  await screen.findByText('Old hall');
  fireEvent.click(button('Deprecate'));
  fireEvent.click(button('Back'));
  expect(deprecate).not.toHaveBeenCalled();
  fireEvent.click(button('Deprecate'));
  fireEvent.click(button('Confirm deprecate'));
  expect(await screen.findByText('The memory changed. Refresh before deprecating it.')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Confirm deprecate' })).toBeNull();
  await waitFor(() => expect(button('Deprecate').disabled).toBe(false));
  expect(read).toHaveBeenCalledTimes(2);
  fireEvent.click(button('Deprecate'));
  fireEvent.click(button('Confirm deprecate'));
  expect(deprecate).toHaveBeenNthCalledWith(2, base.id, 2);
  expect(await screen.findByText('Memory deprecated.')).toBeTruthy();
  expect(onDeprecated).toHaveBeenCalledOnce();
  expect(screen.getByText('This memory is deprecated and is no longer recalled.')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Deprecate' })).toBeNull();
});

it('locks edit, deprecate and inspect while a linked node is still loading', async () => {
  const pending = deferred<MemoryDetailData>();
  vi.spyOn(api, 'memoryDetail').mockResolvedValueOnce(base).mockReturnValueOnce(pending.promise);
  const edit = vi.spyOn(api, 'editMemoryContext');
  render(<MemoryDetail id={base.id} domId="detail" onDeprecated={vi.fn()} />);
  await screen.findByText('Old hall');

  fireEvent.click(button('Inspect'));
  expect(screen.getByRole('status').textContent).toBe('Refreshing…');
  // 旧节点详情仍在页面上，但写操作与继续切换都被禁用，不能在旧 detail 上打开编辑器。
  expect(button('Edit context').disabled).toBe(true);
  expect(button('Deprecate').disabled).toBe(true);
  expect(button('Inspect').disabled).toBe(true);
  fireEvent.click(button('Edit context'));
  expect(screen.queryByLabelText('Location')).toBeNull();
  expect(edit).not.toHaveBeenCalled();

  pending.resolve(node);
  expect(await screen.findByText('Plans to visit.')).toBeTruthy();
  await waitFor(() => expect(button('Edit context').disabled).toBe(false));
  expect(screen.getByRole('region', { name: 'Memory details' }).textContent).toContain('Hall A');
  expect(screen.queryByText('Old hall')).toBeNull();
});

it('ignores a save receipt that arrives after switching to another node', async () => {
  const pendingSave = deferred<{ id: string; revision: number; context: { location: string } }>();
  vi.spyOn(api, 'memoryDetail').mockResolvedValueOnce(base).mockResolvedValue(node);
  const edit = vi.spyOn(api, 'editMemoryContext').mockReturnValueOnce(pendingSave.promise);
  render(<MemoryDetail id={base.id} domId="detail" onDeprecated={vi.fn()} />);
  await screen.findByText('Old hall');

  fireEvent.click(button('Edit context'));
  fireEvent.change(screen.getByLabelText('Location'), { target: { value: 'Hall B' } });
  fireEvent.click(button('Save'));
  fireEvent.click(button('Confirm save'));
  expect(edit).toHaveBeenCalledWith(base.id, { location: 'Hall B' }, base.revision);

  fireEvent.click(button('Inspect'));
  expect(await screen.findByText('Plans to visit.')).toBeTruthy();
  await act(async () => {
    pendingSave.resolve({ id: base.id, revision: 2, context: { location: 'Hall B' } });
  });

  // 回执属于旧节点：不得覆盖新节点的详情、提示或版本号。
  expect(screen.queryByText('Context saved.')).toBeNull();
  expect(screen.queryByText('Hall B')).toBeNull();
  const region = screen.getByRole('region', { name: 'Memory details' });
  expect(within(region).getByText('Revision').parentElement?.textContent).toContain('5');
  expect(within(region).getByText('Hall A')).toBeTruthy();
});

