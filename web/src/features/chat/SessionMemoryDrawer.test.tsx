import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type { SessionMemoryChangesResponse } from '../../types';
import { SessionMemoryDrawer } from './SessionMemoryDrawer';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const SAMPLE: SessionMemoryChangesResponse = {
  session_id: 's-1',
  total: 3,
  topics: [
    { topic: 'drinks', title: 'Drinks', entries: 4 },
    { topic: 'food', title: 'Food', entries: 2 },
  ],
  pending: [
    {
      id: 'p-1',
      topic: 'work',
      text: '下月去深圳出差',
      question: '需要长期保留这条行程吗？',
      created_at: '2026-12-30T01:20:00Z',
      context: null,
      related_ids: [],
    },
  ],
  memories: [
    {
      id: 'm-2',
      topic: 'drinks',
      topic_title: 'Drinks',
      text: '早饭喝黑咖啡',
      status: 'active',
      revision: 12,
      timestamp: '2026-12-30T01:18:00Z',
      changed_at: '2026-12-30T01:19:00Z',
      change_kind: 'updated',
      context: { valid_from: '2026-12' },
      supersedes: 'm-1',
      previous: {
        id: 'm-1',
        status: 'active',
        topic: 'food',
        text: '早饭喝牛奶',
      },
    },
    {
      id: 'm-3',
      topic: 'food',
      topic_title: 'Food',
      text: '中午吃清汤面',
      status: 'active',
      revision: 10,
      timestamp: '2026-12-30T01:10:00Z',
      changed_at: '2026-12-30T01:10:00Z',
      change_kind: 'added',
      context: null,
      supersedes: null,
      previous: null,
    },
  ],
};

describe('SessionMemoryDrawer', () => {
  it('renders pending items and memory changes with before/after diff, supporting single-click approve and confirmed reject', async () => {
    const fetchSpy = vi.spyOn(api, 'sessionMemories').mockResolvedValue(SAMPLE);
    const resolveSpy = vi.spyOn(api, 'resolvePending').mockResolvedValue({
      status: 'approved', id: 'p-1', pending_count: 0,
    });
    const onChanged = vi.fn();

    render(
      <SessionMemoryDrawer
        sessionId="s-1"
        initialData={null}
        onClose={vi.fn()}
        onChanged={onChanged}
      />,
    );

    const pendingCard = await screen.findByTestId('session-pending-p-1');
    expect(pendingCard.textContent).toContain('下月去深圳出差');
    expect(pendingCard.textContent).toContain('需要长期保留这条行程吗？');

    const updatedCard = screen.getByTestId('session-memory-m-2');
    expect(updatedCard.textContent).toContain('Before');
    expect(updatedCard.textContent).toContain('早饭喝牛奶');
    expect(updatedCard.textContent).toContain('After');
    expect(updatedCard.textContent).toContain('早饭喝黑咖啡');

    // 通过待审项属于新增，单次点击直接提交
    fireEvent.click(within(pendingCard).getByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(resolveSpy).toHaveBeenCalledWith('p-1', 'approve', undefined));
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(2));
    expect(onChanged).toHaveBeenCalled();

    // 拒绝待审项需要二次确认
    fireEvent.click(within(pendingCard).getByRole('button', { name: 'Reject' }));
    expect(screen.getByText('Reject this pending memory?')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm reject' }));
    await waitFor(() => expect(resolveSpy).toHaveBeenCalledWith('p-1', 'reject', undefined));
  });

  it('clicking memory or pending content enters inline edit directly without redundant edit buttons', async () => {
    vi.spyOn(api, 'sessionMemories').mockResolvedValue({
      ...SAMPLE,
      memories: [
        ...SAMPLE.memories,
        {
          id: 'm-4',
          topic: 'food',
          topic_title: 'Food',
          text: '已弃用的旧习惯',
          status: 'deprecated',
          revision: 8,
          timestamp: '2026-12-29T01:10:00Z',
          changed_at: '2026-12-30T01:05:00Z',
          change_kind: 'deprecated',
          context: null,
          supersedes: null,
          previous: null,
        },
      ],
    });
    const editSpy = vi.spyOn(api, 'editMemory').mockResolvedValue({ id: 'm-3', revision: 11, topic: 'food' });
    const resolveSpy = vi.spyOn(api, 'resolvePending').mockResolvedValue({
      status: 'approved', id: 'p-1', pending_count: 0,
    });
    vi.spyOn(api, 'memoryDetail').mockResolvedValue({
      id: 'm-2',
      topic: 'drinks',
      topic_title: 'Drinks',
      text: '早饭喝黑咖啡',
      revision: 12,
      status: 'active',
      timestamp: '2026-12-30T01:18:00Z',
      context: { valid_from: '2026-12' },
      supersedes: 'm-1',
      source: null,
      versions: [],
      chain: [],
    });
    const deprecateSpy = vi.spyOn(api, 'deprecateMemory').mockResolvedValue({
      id: 'm-2', revision: 13, status: 'deprecated',
    });

    render(
      <SessionMemoryDrawer
        sessionId="s-1"
        initialData={null}
        onClose={vi.fn()}
        onChanged={vi.fn()}
      />,
    );

    const addedCard = await screen.findByTestId('session-memory-m-3');
    // 顶部操作栏只有详情展开按钮，不再有单独的 Edit 图标按钮
    expect(within(addedCard).queryAllByRole('button').map(el => el.getAttribute('aria-label'))).toEqual(['Details', 'Edit']);

    // 拖选文本时不误触编辑
    const selSpy = vi.spyOn(window, 'getSelection').mockReturnValue({
      toString: () => '清汤面',
    } as Selection);
    fireEvent.click(within(addedCard).getByText('中午吃清汤面'));
    expect(within(addedCard).queryByRole('textbox', { name: 'Memory text' })).toBeNull();
    selSpy.mockRestore();

    // 直接点击已写入记忆正文进入原地编辑，修改后保存需二次确认
    fireEvent.click(within(addedCard).getByText('中午吃清汤面'));
    const textarea = within(addedCard).getByRole('textbox', { name: 'Memory text' });
    fireEvent.change(textarea, { target: { value: '中午吃清汤面配煎蛋' } });
    fireEvent.click(within(addedCard).getByRole('button', { name: 'Save' }));
    expect(editSpy).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm save' }));
    await waitFor(() => expect(editSpy).toHaveBeenCalledWith('m-3', '中午吃清汤面配煎蛋', 10));

    // 待审条目同样点击正文直接编辑，不再有单独 Edit 按钮
    const pendingCard = screen.getByTestId('session-pending-p-1');
    expect(within(pendingCard).queryByRole('button', { name: 'Edit' })?.tagName).toBe('DIV');
    fireEvent.click(within(pendingCard).getByText('下月去深圳出差'));
    const pendingInput = within(pendingCard).getByRole('textbox', { name: 'Memory text' });
    fireEvent.change(pendingInput, { target: { value: '下月中去深圳出差三天' } });
    fireEvent.click(within(pendingCard).getByRole('button', { name: 'Save' }));
    expect(resolveSpy).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm save' }));
    await waitFor(() => expect(resolveSpy).toHaveBeenCalledWith('p-1', 'edit', '下月中去深圳出差三天'));

    // 已弃用记忆点击正文不进入编辑态
    const deprecatedCard = screen.getByTestId('session-memory-m-4');
    fireEvent.click(within(deprecatedCard).getByText('已弃用的旧习惯'));
    expect(within(deprecatedCard).queryByRole('textbox', { name: 'Memory text' })).toBeNull();

    // 展开详情后可弃用记忆（需二次确认）
    const updatedCard = screen.getByTestId('session-memory-m-2');
    fireEvent.click(within(updatedCard).getByRole('button', { name: 'Details' }));
    const deprecateBtn = await within(updatedCard).findByRole('button', { name: 'Deprecate' });
    fireEvent.click(deprecateBtn);
    expect(deprecateSpy).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm deprecate' }));
    await waitFor(() => expect(deprecateSpy).toHaveBeenCalledWith('m-2', 12));
  });

  it('clears a stale editing key when a refresh removes the item being edited', async () => {
    vi.spyOn(api, 'sessionMemories')
      .mockResolvedValueOnce(SAMPLE)
      .mockResolvedValue({ ...SAMPLE, total: 2, pending: [] });

    render(
      <SessionMemoryDrawer
        sessionId="s-1"
        initialData={null}
        onClose={vi.fn()}
        onChanged={vi.fn()}
      />,
    );

    const pendingCard = await screen.findByTestId('session-pending-p-1');
    fireEvent.click(within(pendingCard).getByText('下月去深圳出差'));
    expect(within(pendingCard).getByRole('textbox', { name: 'Memory text' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Refresh session memories' }));
    await waitFor(() => expect(screen.queryByTestId('session-pending-p-1')).toBeNull());

    const memoryCard = screen.getByTestId('session-memory-m-3');
    fireEvent.click(within(memoryCard).getByText('中午吃清汤面'));
    expect(await within(memoryCard).findByRole('textbox', { name: 'Memory text' })).toBeTruthy();
  });
});
