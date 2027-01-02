import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { Sidebar } from './Sidebar';
import { groupSessions, sessionGroupKey } from './sessionGroups';
import type { SessionInfo } from '../../types';

const NOW = new Date('2026-12-05T10:00:00');

function session(id: string, daysAgo: number, overrides: Partial<SessionInfo> = {}): SessionInfo {
  const when = new Date(NOW);
  when.setDate(when.getDate() - daysAgo);
  const stamp = when.toISOString();
  return { id, title: id, messages: 2, started_at: stamp, updated_at: stamp, last_message_at: stamp, current: false, ...overrides };
}

describe('session groups', () => {
  it('classifies by local calendar day and keeps unparsable stamps in the oldest group', () => {
    expect(sessionGroupKey(session('a', 0), NOW)).toBe('today');
    expect(sessionGroupKey(session('b', 1), NOW)).toBe('yesterday');
    expect(sessionGroupKey(session('c', 7), NOW)).toBe('week');
    expect(sessionGroupKey(session('d', 8), NOW)).toBe('older');
    expect(sessionGroupKey(session('e', 0, { last_message_at: undefined, updated_at: 'not-a-date' }), NOW)).toBe('older');
  });

  it('orders groups from newest to oldest and drops empty ones', () => {
    const groups = groupSessions([session('old', 30), session('now', 0), session('mid', 3), session('yest', 1)], NOW);
    expect(groups.map(group => group.label)).toEqual(['Today', 'Yesterday', 'Previous 7 days', 'Older']);
    expect(groups.map(group => group.rows.map(row => row.id))).toEqual([['now'], ['yest'], ['mid'], ['old']]);
    expect(groupSessions([session('only', 0)], NOW).map(group => group.label)).toEqual(['Today']);
  });
  it('places pinned sessions in a dedicated top group regardless of age', () => {
    const pinnedOld = session('pin-old', 40, { pinned_at: '2026-12-05T09:00:00+00:00' });
    const recent = session('recent', 0);
    expect(sessionGroupKey(pinnedOld, NOW)).toBe('pinned');
    const groups = groupSessions([recent, pinnedOld], NOW);
    expect(groups.map(group => group.label)).toEqual(['Pinned', 'Today']);
    expect(groups.map(group => group.rows.map(row => row.id))).toEqual([['pin-old'], ['recent']]);
  });
});

describe('sidebar', () => {
  it('renders one heading per non-empty recency group', () => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW);
    try {
      render(
        <Sidebar
          sessions={[session('now', 0), session('yest', 1), session('old', 40)]}
          previewTitle={row => row.title}
          replyingSessionIds={new Set<string>()}
          currentId="now"
          open
          onNew={() => {}}
          onSelect={() => {}}
          onArchive={() => {}}
          onOpenArchive={() => {}}
          onClose={() => {}}
        />,
      );
      expect(screen.getByText('Today')).toBeTruthy();
      expect(screen.getByText('Yesterday')).toBeTruthy();
      expect(screen.getByText('Older')).toBeTruthy();
      expect(screen.queryByText('Previous 7 days')).toBeNull();
      expect(within(screen.getByRole('region', { name: 'Today' })).getByTestId('session-now')).toBeTruthy();
      expect(within(screen.getByRole('region', { name: 'Older' })).getByTestId('session-old')).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows the replying indicator dot only for unselected replying sessions', () => {
    render(
      <Sidebar
        sessions={[session('active-chat', 0), session('bg-chat', 0), session('idle-chat', 0)]}
        previewTitle={row => row.title}
        replyingSessionIds={new Set(['active-chat', 'bg-chat'])}
        currentId="active-chat"
        open
        onNew={() => {}}
        onSelect={() => {}}
        onArchive={() => {}}
        onOpenArchive={() => {}}
        onClose={() => {}}
      />,
    );
    expect(within(screen.getByTestId('session-active-chat')).queryByRole('img', { name: 'Generating a reply' })).toBeNull();
    expect(within(screen.getByTestId('session-bg-chat')).getByRole('img', { name: 'Generating a reply' })).toBeTruthy();
    expect(within(screen.getByTestId('session-idle-chat')).queryByRole('img', { name: 'Generating a reply' })).toBeNull();
  });

  it('opens row actions via ellipsis button, right-click, and mobile long-press', () => {
    vi.useFakeTimers();
    try {
      const onPin = vi.fn();
      const onSelect = vi.fn();
      const onArchive = vi.fn();
      const onClose = vi.fn();
      const onOpenBackground = vi.fn();
      const onOpenCommands = vi.fn();
      const onOpenPending = vi.fn();
      const pinned = session('pinned-chat', 10, { pinned_at: '2026-12-05T08:00:00+00:00' });
      const plain = session('plain-chat', 0);
      render(
        <Sidebar
          sessions={[pinned, plain]}
          previewTitle={row => row.title}
          replyingSessionIds={new Set<string>()}
          currentId={null}
          open
          onNew={() => {}}
          onSelect={onSelect}
          onPin={onPin}
          onArchive={onArchive}
          onOpenArchive={() => {}}
          onOpenBackground={onOpenBackground}
          onOpenCommands={onOpenCommands}
          onOpenPending={onOpenPending}
          pendingCount={3}
          onClose={onClose}
        />,
      );
      expect(screen.getByRole('region', { name: 'Pinned' })).toBeTruthy();
      // 默认不平铺行内操作按钮，只在展开菜单后出现。
      expect(screen.queryByTestId('pin-pinned-chat')).toBeNull();
      expect(screen.queryByTestId('pin-plain-chat')).toBeNull();

      // 方式 1：点击缩略符号（⋯）展开菜单。
      fireEvent.click(screen.getByTestId('session-more-pinned-chat'));
      expect(screen.getByTestId('pin-pinned-chat').getAttribute('aria-pressed')).toBe('true');

      // 方式 2：右键会话行打开拓展菜单并触发置顶。
      fireEvent.contextMenu(screen.getByTestId('session-plain-chat'), { clientX: 120, clientY: 160 });
      const pinBtn = screen.getByTestId('pin-plain-chat');
      expect(pinBtn.getAttribute('aria-pressed')).toBe('false');
      fireEvent.click(pinBtn);
      expect(onPin).toHaveBeenCalledWith(plain);
      expect(screen.queryByRole('menu')).toBeNull();

      // 方式 3：手机端长按呼出拓展菜单且不误触发会话切换（桌面鼠标按住不触发长按菜单）。
      const pointerDown = (target: Element, pointerType: string, clientX = 0, clientY = 0) => {
        const event = new MouseEvent('pointerdown', { bubbles: true, button: 0, clientX, clientY });
        Object.defineProperty(event, 'pointerType', { value: pointerType });
        fireEvent(target, event);
      };
      const plainRowBtn = screen.getByTestId('session-plain-chat');
      pointerDown(plainRowBtn, 'mouse', 40, 80);
      act(() => { vi.advanceTimersByTime(460); });
      fireEvent.pointerUp(plainRowBtn);
      expect(screen.queryByRole('menu')).toBeNull();

      pointerDown(plainRowBtn, 'touch', 40, 80);
      act(() => { vi.advanceTimersByTime(460); });
      fireEvent.pointerUp(plainRowBtn);
      fireEvent.click(plainRowBtn);
      expect(onSelect).not.toHaveBeenCalled();
      expect(screen.getByTestId('session-menu-plain-chat')).toBeTruthy();
      fireEvent.click(screen.getByTestId('archive-plain-chat'));
      expect(onArchive).toHaveBeenCalledWith(plain, plainRowBtn);

      fireEvent.click(screen.getByTestId('sidebar-background'));
      fireEvent.click(screen.getByTestId('sidebar-commands'));
      fireEvent.click(screen.getByTestId('sidebar-pending'));
      expect(onOpenBackground).toHaveBeenCalledOnce();
      expect(onOpenCommands).toHaveBeenCalledOnce();
      expect(onOpenPending).toHaveBeenCalledOnce();
      expect(onClose).toHaveBeenCalledTimes(3);
    } finally {
      vi.useRealTimers();
    }
  });

  it('exports session markdown from the context menu and surfaces failures', async () => {
    const exportSpy = vi.spyOn(api, 'exportSessionMarkdown')
      .mockResolvedValueOnce('chat.md')
      .mockRejectedValueOnce(new Error('Export failed'));
    const chat = session('export-chat', 0);
    render(
      <Sidebar
        sessions={[chat]}
        previewTitle={row => row.title}
        replyingSessionIds={new Set<string>()}
        currentId={null}
        open
        onNew={() => {}}
        onSelect={() => {}}
        onArchive={() => {}}
        onOpenArchive={() => {}}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByTestId('session-more-export-chat'));
    fireEvent.click(screen.getByTestId('export-export-chat'));
    await waitFor(() => expect(exportSpy).toHaveBeenNthCalledWith(1, 'export-chat', false));

    fireEvent.contextMenu(screen.getByTestId('session-export-chat'));
    fireEvent.click(screen.getByTestId('export-export-chat'));
    expect((await screen.findByRole('alert')).textContent).toContain('Export failed');
  });

  it('disables export across every session menu while one export is still in flight', async () => {
    let resolveExport: (value: string) => void = () => {};
    const exportSpy = vi.spyOn(api, 'exportSessionMarkdown').mockReturnValue(
      new Promise<string>((resolve) => { resolveExport = resolve; }),
    );
    render(
      <Sidebar
        sessions={[session('first-chat', 0), session('second-chat', 0)]}
        previewTitle={row => row.title}
        replyingSessionIds={new Set<string>()}
        currentId={null}
        open
        onNew={() => {}}
        onSelect={() => {}}
        onArchive={() => {}}
        onOpenArchive={() => {}}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByTestId('session-more-first-chat'));
    const first = screen.getByTestId<HTMLButtonElement>('export-first-chat');
    expect(first.disabled).toBe(false);
    fireEvent.click(first);
    expect(exportSpy).toHaveBeenCalledOnce();

    fireEvent.click(screen.getByTestId('session-more-second-chat'));
    const second = screen.getByTestId<HTMLButtonElement>('export-second-chat');
    expect(second.disabled).toBe(true);
    fireEvent.click(second);
    expect(exportSpy).toHaveBeenCalledOnce();

    resolveExport('first.md');
    await waitFor(() => expect(screen.getByTestId<HTMLButtonElement>('export-second-chat').disabled).toBe(false));
  });

  it('shows the loading state while the sessions list is loading', () => {
    render(
      <Sidebar
        sessions={[]}
        previewTitle={row => row.title}
        replyingSessionIds={new Set<string>()}
        currentId={null}
        open
        sessionsLoading
        onNew={() => {}}
        onSelect={() => {}}
        onArchive={() => {}}
        onOpenArchive={() => {}}
        onClose={() => {}}
      />,
    );
    expect(screen.getByRole('status').textContent).toBe('Loading…');
    expect(screen.queryByText('No conversations yet')).toBeNull();
  });

  it('shows the sessions error inline with a retry action', () => {
    const onRetrySessions = vi.fn();
    render(
      <Sidebar
        sessions={[]}
        previewTitle={row => row.title}
        replyingSessionIds={new Set<string>()}
        currentId={null}
        open
        sessionsError='Could not reach the backend.'
        onRetrySessions={onRetrySessions}
        onNew={() => {}}
        onSelect={() => {}}
        onArchive={() => {}}
        onOpenArchive={() => {}}
        onClose={() => {}}
      />,
    );
    expect(screen.getByText('Could not reach the backend.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetrySessions).toHaveBeenCalledOnce();
  });

  it('keeps loaded sessions visible with an inline retry banner when a background refresh fails', async () => {
    let resolveRetry!: () => void;
    const onRetrySessions = vi.fn(() => new Promise<void>(resolve => { resolveRetry = resolve; }));
    render(
      <Sidebar
        sessions={[session('existing-chat', 0)]}
        previewTitle={row => row.title}
        replyingSessionIds={new Set<string>()}
        currentId="existing-chat"
        open
        sessionsError="Network error. Check your connection and retry."
        onRetrySessions={onRetrySessions}
        onNew={() => {}}
        onSelect={() => {}}
        onArchive={() => {}}
        onOpenArchive={() => {}}
        onClose={() => {}}
      />,
    );
    expect(screen.getByTestId('session-existing-chat')).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('Network error. Check your connection and retry.');

    const retry = screen.getByRole<HTMLButtonElement>('button', { name: 'Retry' });
    fireEvent.click(retry);
    expect(onRetrySessions).toHaveBeenCalledOnce();
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Refreshing…' }).disabled).toBe(true);

    await act(async () => { resolveRetry(); });
    await waitFor(() => expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Retry' }).disabled).toBe(false));
  });

  it('renders load-more button, loading state and inline error', () => {
    const onLoadMore = vi.fn();
    const { rerender } = render(
      <Sidebar
        sessions={[session('now', 0)]}
        previewTitle={row => row.title}
        replyingSessionIds={new Set<string>()}
        currentId="now"
        open
        sessionsHasMore
        onLoadMore={onLoadMore}
        onNew={() => {}}
        onSelect={() => {}}
        onArchive={() => {}}
        onOpenArchive={() => {}}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
    expect(onLoadMore).toHaveBeenCalledOnce();

    rerender(
      <Sidebar
        sessions={[session('now', 0)]}
        previewTitle={row => row.title}
        replyingSessionIds={new Set<string>()}
        currentId="now"
        open
        sessionsHasMore
        loadingMore
        onLoadMore={onLoadMore}
        onNew={() => {}}
        onSelect={() => {}}
        onArchive={() => {}}
        onOpenArchive={() => {}}
        onClose={() => {}}
      />,
    );
    expect(screen.getByRole('status').textContent).toBe('Loading more…');

    rerender(
      <Sidebar
        sessions={[session('now', 0)]}
        previewTitle={row => row.title}
        replyingSessionIds={new Set<string>()}
        currentId="now"
        open
        sessionsHasMore
        loadMoreError='Couldn’t load more.'
        onLoadMore={onLoadMore}
        onNew={() => {}}
        onSelect={() => {}}
        onArchive={() => {}}
        onOpenArchive={() => {}}
        onClose={() => {}}
      />,
    );
    expect(screen.getByText('Couldn’t load more.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onLoadMore).toHaveBeenCalledTimes(2);
  });

  it('shows the exporting status inline while markdown export is pending', async () => {
    let resolveExport!: (value: string) => void;
    const exportSpy = vi.spyOn(api, 'exportSessionMarkdown')
      .mockImplementation(() => new Promise(resolve => { resolveExport = resolve; }));
    render(
      <Sidebar
        sessions={[session('first-chat', 0)]}
        previewTitle={row => row.title}
        replyingSessionIds={new Set<string>()}
        currentId="first-chat"
        open
        onNew={() => {}}
        onSelect={() => {}}
        onArchive={() => {}}
        onOpenArchive={() => {}}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByTestId('session-more-first-chat'));
    fireEvent.click(screen.getByTestId('export-first-chat'));
    expect((await screen.findByRole('status')).textContent).toBe('Exporting…');
    resolveExport('first.md');
    await waitFor(() => expect(exportSpy).toHaveBeenCalledOnce());
  });
});
