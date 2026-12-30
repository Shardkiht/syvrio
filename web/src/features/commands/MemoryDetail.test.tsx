import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { api, ApiError } from '../../api/client';
import { setLanguage } from '../../shared/i18n';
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
afterEach(() => { vi.restoreAllMocks(); cleanup(); setLanguage('en'); localStorage.removeItem('syvrio.language'); });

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
  // 未经历修订（versions 仅 1 条）时不重复渲染 Version history，只展示演进链 2 条。
  expect(within(region).queryByText('Version history')).toBeNull();
  expect(within(region).getAllByRole('listitem')).toHaveLength(2);

  fireEvent.click(button('View source message'));
  expect(await within(region).findByText('I visited the old hall.')).toBeTruthy();
  expect(readSource).toHaveBeenCalledWith('sess-1', 'msg-1', expect.any(AbortSignal), true);

  fireEvent.click(button('Open in chat'));
  expect(onOpenSource).toHaveBeenCalledWith('sess-1', 'msg-1', { title: 'Hall chat' });
  view.unmount();

  // 重新打开后读取一直挂起：关闭详情必须中止它，迟到的响应不会再渲染。
  const reopened = render(<MemoryDetail id={base.id} domId="detail" onDeprecated={vi.fn()} />);
  expect(screen.getByRole('status').textContent).toBe('Loading details…');
  reopened.unmount();
  expect(read.mock.calls[1][1].aborted).toBe(true);
});

it('shows Version history when a memory has multiple revisions', async () => {
  vi.spyOn(api, 'memoryDetail').mockResolvedValueOnce({
    ...base,
    revision: 2,
    text: 'Visited the new hall.',
    versions: [
      {
        commit_id: 2, revision: 2, topic: 'notes', status: 'active', text: 'Visited the new hall.',
        timestamp: '2026-01-05T10:00:00+00:00', context: { event_time: '2026-01', location: 'New hall' },
        supersedes: null, changed_at: '2026-01-06T10:00:00+00:00',
      },
      ...base.versions,
    ],
    chain: [],
  });
  render(<MemoryDetail id={base.id} domId="detail" onDeprecated={vi.fn()} />);
  const region = await screen.findByRole('region', { name: 'Memory details' });
  expect(within(region).getByText('Version history')).toBeTruthy();
  expect(within(region).getAllByRole('listitem')).toHaveLength(2);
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

it('lets users pick a date or partial month from the calendar popover for context date fields', async () => {
  vi.spyOn(api, 'memoryDetail').mockResolvedValue(base);
  const edit = vi.spyOn(api, 'editMemoryContext').mockResolvedValue({
    id: base.id, revision: 2, context: { event_time: '2026-01-15', valid_from: '2026-02' },
  });
  render(<MemoryDetail id={base.id} domId="detail" onDeprecated={vi.fn()} />);
  await screen.findByText('Old hall');

  fireEvent.click(button('Edit context'));
  const pickers = screen.getAllByRole('button', { name: 'Choose date' });
  expect(pickers).toHaveLength(3);

  // 打开事件日期日历并选择 2026-01-15（只填草稿，不直接保存）
  fireEvent.click(pickers[0]);
  const calendar = screen.getByRole('dialog', { name: 'Choose date' });
  fireEvent.click(within(calendar).getByRole('button', { name: '15' }));
  expect(screen.getByLabelText<HTMLInputElement>('Event date').value).toBe('2026-01-15');
  expect(edit).not.toHaveBeenCalled();

  // 打开 Valid from 日历，切到下个月并选择仅选年月（YYYY-MM）
  fireEvent.click(pickers[1]);
  const validFromCal = screen.getByRole('dialog', { name: 'Choose date' });
  fireEvent.click(within(validFromCal).getByRole('button', { name: 'Use month' }));
  expect(screen.getByLabelText<HTMLInputElement>('Valid from').value).toMatch(/^\d{4}-\d{2}$/);
  expect(edit).not.toHaveBeenCalled();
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

it('previews archived sources and forwards archived state when opening in chat', async () => {
  setLanguage('zh');
  vi.spyOn(api, 'memoryDetail').mockResolvedValue(base);
  const readSource = vi.spyOn(api, 'messageContext').mockResolvedValueOnce({
    title: '旧会话',
    archived: true,
    messages: [{ message_id: 'msg-1', role: 'user', content: '旧消息', at: '2026-01-05T10:00:00+00:00' }],
  });
  const onOpenSource = vi.fn();
  render(<MemoryDetail id={base.id} domId="detail" onDeprecated={vi.fn()} onOpenSource={onOpenSource} />);
  await screen.findByRole('region', { name: '记忆详情' });

  fireEvent.click(button('查看来源消息'));
  expect(await screen.findByText('旧消息')).toBeTruthy();
  expect(readSource).toHaveBeenCalledWith('sess-1', 'msg-1', expect.any(AbortSignal), true);
  expect(screen.getByText('已归档')).toBeTruthy();

  fireEvent.click(button('在对话中打开'));
  expect(onOpenSource).toHaveBeenCalledWith('sess-1', 'msg-1', { archived: true, title: '旧会话' });
});

it('renders memory detail labels and editor controls in Chinese', async () => {
  setLanguage('zh');
  vi.spyOn(api, 'memoryDetail').mockResolvedValue({
    ...base,
    versions: [
      { ...base.versions[0], commit_id: 2, revision: 2, text: 'Visited the hall again.' },
      ...base.versions,
    ],
  });
  render(<MemoryDetail id={base.id} domId="detail" onDeprecated={vi.fn()} onOpenSource={vi.fn()} />);
  await act(async () => { await Promise.resolve(); });
  const region = screen.getByRole('region', { name: '记忆详情' });
  expect(within(region).getByText('状态')).toBeTruthy();
  expect(within(region).getByText('版本历史')).toBeTruthy();
  expect(within(region).getByText('演进链')).toBeTruthy();
  expect(within(region).getByText('地点')).toBeTruthy();
  expect(within(region).getByText('查看来源消息')).toBeTruthy();

  fireEvent.click(button('编辑上下文'));
  expect(screen.getByLabelText('事件日期')).toBeTruthy();
  expect(screen.getByLabelText('当时的感受')).toBeTruthy();
  expect(screen.getByRole('button', { name: '保存' })).toBeTruthy();
  fireEvent.click(button('收起上下文编辑'));
  expect(button('弃用')).toBeTruthy();
  expect(screen.getByRole('button', { name: '查看' })).toBeTruthy();
});
