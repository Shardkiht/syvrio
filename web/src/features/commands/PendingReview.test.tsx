import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { PendingReview } from './PendingReview';
import type { ReviewPanel } from './commands';

const facts: ReviewPanel['rows'] = [
  { id: 'f-1', topic: 'food', text: 'Prefers tea', question: 'Still true?', created_at: '2026-01-05T10:00:00+00:00' },
  { id: 'f-2', topic: 'food', text: 'Prefers coffee' },
];

function factsPanel(rows: ReviewPanel['rows'] = facts): ReviewPanel {
  return { kind: 'pending', title: 'Pending', rows, count: rows.length };
}

function inferencePanel(): ReviewPanel {
  return {
    kind: 'inferences',
    title: 'Inferences',
    rows: [{ id: 'i-1', topic: 'profile', text: 'Likes quiet mornings', status: 'hypothesis' }],
    count: 1,
  };
}

afterEach(() => vi.restoreAllMocks());

describe('PendingReview card stream', () => {
  it('shows topic, time and question on each card and approves a fact in a single click', async () => {
    const onResolve = vi.fn().mockResolvedValue(undefined);
    const onRemove = vi.fn();
    render(<PendingReview panel={factsPanel()} onRetry={vi.fn()} onResolve={onResolve} onRemove={onRemove} onClose={vi.fn()} />);

    const cards = screen.getAllByRole('article');
    expect(cards).toHaveLength(2);
    expect(cards[0].querySelector('.review-card-topic')?.textContent).toBe('food');
    expect(cards[0].querySelector('.review-card-question')?.textContent).toBe('Still true?');
    expect(cards[0].querySelector('time')?.textContent).toBeTruthy();
    expect(cards[0].querySelector('.pending-text')?.textContent).toBe('Prefers tea');

    // 搜索状态在处理过程中保持不变。
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search pending' }), { target: { value: 'prefers' } });
    fireEvent.click(within(screen.getAllByRole('article')[0]).getByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(onResolve).toHaveBeenCalledWith('approve', 'f-1', undefined));

    // 处理完成后卡片收起并通知外层移除，其余卡片与搜索状态保持不变。
    await waitFor(() => expect(onRemove).toHaveBeenCalledWith('f-1'));
    const remaining = screen.getAllByRole('article');
    expect(remaining).toHaveLength(1);
    expect(remaining[0].querySelector('.pending-text')?.textContent).toBe('Prefers coffee');
    expect((screen.getByRole('searchbox', { name: 'Search pending' }) as HTMLInputElement).value).toBe('prefers');
  });

  it('confirms a rejection downward before resolving it', async () => {
    const onResolve = vi.fn().mockResolvedValue(undefined);
    render(<PendingReview panel={factsPanel([facts[1]])} onRetry={vi.fn()} onResolve={onResolve} onClose={vi.fn()} />);

    fireEvent.click(screen.getByRole('button', { name: 'Reject' }));
    expect(onResolve).not.toHaveBeenCalled();
    const rejectDialog = screen.getByRole('alertdialog', { name: 'Confirm reject' });
    expect(document.activeElement).toBe(within(rejectDialog).getByRole('button', { name: 'Back' }));
    fireEvent.click(screen.getByRole('button', { name: 'Back' }));
    expect(screen.queryByRole('alertdialog', { name: 'Confirm reject' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Reject' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(onResolve).toHaveBeenCalledWith('reject', 'f-2', undefined));
  });

  it('requires a downward confirmation for confirming an inference', async () => {
    const onResolve = vi.fn().mockResolvedValue(undefined);
    render(<PendingReview panel={inferencePanel()} inferenceScope="inbox" onRetry={vi.fn()} onResolve={onResolve} onClose={vi.fn()} />);

    const card = screen.getByRole('article');
    expect(card.querySelector('.review-card-status')?.textContent).toBe('Pending');
    fireEvent.click(screen.getByRole('button', { name: 'Confirm inference' }));
    expect(onResolve).not.toHaveBeenCalled();
    const approveDialog = screen.getByRole('alertdialog', { name: 'Confirm approve' });
    expect(document.activeElement).toBe(within(approveDialog).getByRole('button', { name: 'Back' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(onResolve).toHaveBeenCalledWith('approve', 'i-1', undefined));
  });

  it('requires a downward confirmation for rejecting an inference', async () => {
    const onResolve = vi.fn().mockResolvedValue(undefined);
    render(<PendingReview panel={inferencePanel()} inferenceScope="inbox" onRetry={vi.fn()} onResolve={onResolve} onClose={vi.fn()} />);

    fireEvent.click(screen.getByRole('button', { name: 'Reject' }));
    expect(onResolve).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(onResolve).toHaveBeenCalledWith('reject', 'i-1', undefined));
  });

  it('edits inline from the body click, ignores drag selection and keeps a single edit open', async () => {
    const onResolve = vi.fn().mockResolvedValue(undefined);
    render(<PendingReview panel={factsPanel()} onRetry={vi.fn()} onResolve={onResolve} onClose={vi.fn()} />);

    // 拖选复制文本时不进入编辑。
    const selected = vi.spyOn(window, 'getSelection').mockReturnValue({ toString: () => 'Prefers tea' } as Selection);
    fireEvent.click(screen.getAllByRole('button', { name: 'Edit' })[0]);
    expect(screen.queryByRole('textbox', { name: 'Edit candidate' })).toBeNull();
    selected.mockRestore();

    fireEvent.click(screen.getAllByRole('button', { name: 'Edit' })[0]);
    expect((screen.getByRole('textbox', { name: 'Edit candidate' }) as HTMLTextAreaElement).value).toBe('Prefers tea');

    // 点击另一条正文切换编辑对象，同一时间只保留一条编辑态。
    fireEvent.click(screen.getAllByRole('button', { name: 'Edit' })[0]);
    const editor = screen.getByRole('textbox', { name: 'Edit candidate' }) as HTMLTextAreaElement;
    expect(screen.getAllByRole('textbox')).toHaveLength(1);
    expect(editor.value).toBe('Prefers coffee');

    // 保存走向下二次确认，提交的是去空白后的文本。
    fireEvent.change(editor, { target: { value: '  Prefers espresso  ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save and approve' }));
    expect(onResolve).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Confirm' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(onResolve).toHaveBeenCalledWith('edit', 'f-2', 'Prefers espresso'));
  });

  it('offers a compact topic filter next to the search box only when topics are available', () => {
    const onTopicChange = vi.fn();
    const first = render(<PendingReview panel={factsPanel()} onRetry={vi.fn()} onResolve={vi.fn()} onClose={vi.fn()}
      topicOptions={[]} topic="" onTopicChange={onTopicChange} />);
    expect(screen.queryByRole('combobox', { name: 'Filter by topic' })).toBeNull();
    first.unmount();

    render(<PendingReview panel={factsPanel()} onRetry={vi.fn()} onResolve={vi.fn()} onClose={vi.fn()}
      topicOptions={[
        { topic: 'food', title: 'Food', entries: 2, updated: '' },
        { topic: 'travel', title: 'Travel', entries: 1, updated: '' },
      ]} topic="" onTopicChange={onTopicChange} />);
    const select = screen.getByRole('combobox', { name: 'Filter by topic' }) as HTMLSelectElement;
    expect(Array.from(select.options).map(option => option.textContent)).toEqual(['All topics', 'Food', 'Travel']);
    fireEvent.change(select, { target: { value: 'travel' } });
    expect(onTopicChange).toHaveBeenCalledWith('travel');
    // 卡片上显示主题标题而不是原始路径。
    expect(screen.getAllByRole('article')[0].querySelector('.review-card-topic')?.textContent).toBe('Food');
  });

  it('loads the next page when the stream reaches the bottom', () => {
    const onLoadMore = vi.fn();
    render(<PendingReview panel={factsPanel()} serverPaginated hasMore onRetry={vi.fn()} onResolve={vi.fn()} onClose={vi.fn()}
      onLoadMore={onLoadMore} />);
    const stream = screen.getByRole('group', { name: 'Candidates' });
    Object.defineProperty(stream, 'scrollHeight', { value: 1000, configurable: true });
    Object.defineProperty(stream, 'clientHeight', { value: 400, configurable: true });
    fireEvent.scroll(stream, { target: { scrollTop: 500 } });
    expect(onLoadMore).toHaveBeenCalledTimes(1);

    fireEvent.scroll(stream, { target: { scrollTop: 100 } });
    expect(onLoadMore).toHaveBeenCalledTimes(1);
  });

  it('blocks switching inbox tabs while a candidate is being edited and explains why', () => {
    render(<PendingReview panel={factsPanel()} onRetry={vi.fn()} onResolve={vi.fn()} onClose={vi.fn()} />);
    fireEvent.click(screen.getAllByRole('button', { name: 'Edit' })[0]);
    expect(screen.getByRole('textbox', { name: 'Edit candidate' })).toBeTruthy();
    fireEvent.click(screen.getByRole('tab', { name: /Inferences/ }));
    expect(screen.getByText('Finish or cancel the current edit before switching tabs.')).toBeTruthy();
    expect(screen.getByRole('textbox', { name: 'Edit candidate' })).toBeTruthy();
  });

  it('clears old cards and resets the stream scroll when a new filtered request starts', () => {
    const props = { serverPaginated: true, onRetry: vi.fn(), onResolve: vi.fn(), onClose: vi.fn() };
    const { rerender } = render(<PendingReview panel={factsPanel()} {...props} />);
    const stream = screen.getByRole('group', { name: 'Candidates' });
    stream.scrollTop = 180;

    rerender(<PendingReview panel={{ kind: 'pending', title: 'Pending', rows: [], count: 0, loading: true }} {...props} />);
    expect(stream.scrollTop).toBe(0);
    expect(screen.queryAllByRole('article')).toHaveLength(0);
    expect(screen.getByRole('status').textContent).toBe('Loading candidates…');
  });

  it('clears the tab hint when editing ends and notifies onEditingChange(false) on unmount', () => {
    const onEditingChange = vi.fn();
    const { unmount } = render(
      <PendingReview
        panel={factsPanel()}
        onRetry={vi.fn()}
        onResolve={vi.fn()}
        onClose={vi.fn()}
        onEditingChange={onEditingChange}
      />,
    );
    fireEvent.click(screen.getAllByRole('button', { name: 'Edit' })[0]);
    expect(onEditingChange).toHaveBeenLastCalledWith(true);
    fireEvent.click(screen.getByRole('tab', { name: /Inferences/ }));
    expect(screen.getByText('Finish or cancel the current edit before switching tabs.')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Cancel edit' }));
    expect(screen.queryByText('Finish or cancel the current edit before switching tabs.')).toBeNull();
    expect(onEditingChange).toHaveBeenLastCalledWith(false);

    // 编辑中途卸载必须回调 onEditingChange(false) 防止外层锁死。
    fireEvent.click(screen.getAllByRole('button', { name: 'Edit' })[0]);
    expect(onEditingChange).toHaveBeenLastCalledWith(true);
    unmount();
    expect(onEditingChange).toHaveBeenLastCalledWith(false);
  });

  it('keeps the close button disabled while editing or confirming', () => {
    const onClose = vi.fn();
    const onResolve = vi.fn().mockResolvedValue(undefined);
    render(<PendingReview panel={factsPanel([facts[0]])} onRetry={vi.fn()} onResolve={onResolve} onClose={onClose} />);
    const close = screen.getByRole<HTMLButtonElement>('button', { name: 'Close pending review' });
    expect(close.disabled).toBe(false);

    fireEvent.click(screen.getAllByRole('button', { name: 'Edit' })[0]);
    expect(close.disabled).toBe(true);
    fireEvent.click(close);
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Cancel edit' }));
    expect(close.disabled).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Reject' }));
    expect(close.disabled).toBe(true);
    fireEvent.click(close);
    expect(onClose).not.toHaveBeenCalled();
  });

  it('ignores repeated approve and reject shortcuts while a card is leaving', async () => {
    vi.useFakeTimers();
    try {
      const onResolve = vi.fn().mockResolvedValue(undefined);
      render(<PendingReview panel={factsPanel([facts[0]])} onRetry={vi.fn()} onResolve={onResolve} onClose={vi.fn()} />);
      const body = screen.getByRole('button', { name: 'Edit' });
      body.focus();
      fireEvent.keyDown(body, { key: 'c' });
      await act(async () => { await Promise.resolve(); await Promise.resolve(); });
      expect(onResolve).toHaveBeenCalledTimes(1);

      fireEvent.keyDown(body, { key: 'c' });
      fireEvent.keyDown(body, { key: 'r' });
      await act(async () => { await Promise.resolve(); });
      expect(onResolve).toHaveBeenCalledTimes(1);
      await act(async () => { await vi.advanceTimersByTimeAsync(300); });
    } finally {
      vi.useRealTimers();
    }
  });

  it('consumes Escape inside an embedded busy reviewer so the parent cannot close', async () => {
    let accept!: () => void;
    const pending = new Promise<void>(resolve => { accept = resolve; });
    const onResolve = vi.fn(() => pending);
    const parentKeyDown = vi.fn();
    render(
      <div onKeyDown={parentKeyDown}>
        <PendingReview panel={factsPanel([facts[0]])} embedded onRetry={vi.fn()} onResolve={onResolve} onClose={vi.fn()} />
      </div>,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    expect(onResolve).toHaveBeenCalledWith('approve', 'f-1', undefined);
    const notCancelled = fireEvent.keyDown(screen.getByRole('button', { name: 'Edit' }), { key: 'Escape' });
    expect(notCancelled).toBe(false);
    expect(parentKeyDown).not.toHaveBeenCalled();
    await act(async () => { accept(); await pending; });
  });

  it('blocks closing the inbox while the inferences tab is busy', async () => {
    const onClose = vi.fn();
    let accept!: (value: { status: string; id: string; status_after: string }) => void;
    const resolve = new Promise<{ status: string; id: string; status_after: string }>(done => { accept = done; });
    vi.spyOn(api, 'inferencesPage').mockResolvedValue({
      items: [{
        id: 'i-1', status: 'hypothesis', text: 'Likes quiet mornings', topic: 'profile',
        created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
      }],
      total: 1, next: null, topics: [],
    });
    const resolveInference = vi.spyOn(api, 'resolveInference').mockReturnValue(resolve);
    render(
      <PendingReview panel={factsPanel()} initialTab="inferences" onRetry={vi.fn()} onResolve={vi.fn()} onClose={onClose} />,
    );
    expect(await screen.findByText('Likes quiet mornings')).toBeTruthy();
    const close = screen.getByRole<HTMLButtonElement>('button', { name: 'Close pending review' });
    expect(close.disabled).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Confirm inference' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(resolveInference).toHaveBeenCalled());
    await waitFor(() => expect(close.disabled).toBe(true));
    fireEvent.click(close);
    fireEvent.keyDown(screen.getByRole('dialog', { name: 'Inbox' }), { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();

    await act(async () => {
      accept({ status: 'ok', id: 'i-1', status_after: 'confirmed' });
      await resolve;
    });
  });
});
