import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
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
const button = (name: string) => screen.getByRole<HTMLButtonElement>('button', { name });
afterEach(() => vi.restoreAllMocks());

it('shows context, source preview/jump, versions and evolution, and aborts the read when closed', async () => {
  const read = vi.spyOn(api, 'memoryDetail')
    .mockResolvedValueOnce(base)
    .mockReturnValueOnce(new Promise(() => {}));
  const readSource = vi.spyOn(api, 'messageContext').mockResolvedValueOnce({
    title: 'Hall chat',
    messages: [{ message_id: 'msg-1', role: 'user', content: 'I visited the old hall.', at: '2026-01-05T10:00:00+00:00' }],
  });
  const onOpenSource = vi.fn();
  const view = render(
    <MemoryDetail id={base.id} domId="detail" onDeprecated={vi.fn()} onOpenSource={onOpenSource} />,
  );
  expect(screen.getByRole('status').textContent).toBe('Loading details…');
  const region = await screen.findByRole('region', { name: 'Memory details' });
  expect(within(region).getByText('Old hall')).toBeTruthy();
  expect(within(region).getByText('2026-01')).toBeTruthy();
  expect(within(region).getByRole('listitem', { current: true }).textContent).toContain('This memory');
  // 版本历史 1 条 + 演进链 2 条。
  expect(within(region).getAllByRole('listitem')).toHaveLength(3);

  fireEvent.click(button('View source message'));
  expect(await within(region).findByText('I visited the old hall.')).toBeTruthy();
  expect(readSource).toHaveBeenCalledWith('sess-1', 'msg-1', expect.any(AbortSignal));

  fireEvent.click(button('Open in chat'));
  expect(onOpenSource).toHaveBeenCalledWith('sess-1', 'msg-1');
  view.unmount();

  // 重新打开后读取一直挂起：关闭详情必须中止它，迟到的响应不会再渲染。
  const reopened = render(<MemoryDetail id={base.id} domId="detail" onDeprecated={vi.fn()} />);
  expect(screen.getByRole('status').textContent).toBe('Loading details…');
  reopened.unmount();
  expect(read.mock.calls[1][1].aborted).toBe(true);
});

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

it('keeps a failed context write open for retry without losing the draft', async () => {
  vi.spyOn(api, 'memoryDetail').mockResolvedValue(base);
  const edit = vi.spyOn(api, 'editMemoryContext')
    .mockRejectedValueOnce(new ApiError('Check the memory context.', 'invalid_memory', 422))
    .mockResolvedValueOnce({ id: base.id, revision: 2, context: { location: 'Hall B' } });
  render(<MemoryDetail id={base.id} domId="detail" onDeprecated={vi.fn()} />);
  await screen.findByText('Old hall');
  fireEvent.click(button('Edit context'));
  fireEvent.change(screen.getByLabelText('Location'), { target: { value: 'Hall B' } });
  fireEvent.change(screen.getByLabelText('Event date'), { target: { value: '2026-13' } });
  fireEvent.click(button('Save'));
  fireEvent.click(button('Confirm save'));
  expect(await screen.findByText('Check the memory context.')).toBeTruthy();
  expect(screen.getByLabelText<HTMLInputElement>('Event date').value).toBe('2026-13');
  fireEvent.change(screen.getByLabelText('Event date'), { target: { value: '2026-02' } });
  fireEvent.click(button('Save'));
  fireEvent.click(button('Confirm save'));
  await act(async () => undefined);
  expect(edit).toHaveBeenNthCalledWith(2, base.id, { event_time: '2026-02', location: 'Hall B' }, 1);
});
