import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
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

  it('renders pin toggles and mobile footer actions', () => {
    const onPin = vi.fn();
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
        onSelect={() => {}}
        onPin={onPin}
        onArchive={() => {}}
        onOpenArchive={() => {}}
        onOpenBackground={onOpenBackground}
        onOpenCommands={onOpenCommands}
        onOpenPending={onOpenPending}
        pendingCount={3}
        onClose={onClose}
      />,
    );
    expect(screen.getByRole('region', { name: 'Pinned' })).toBeTruthy();
    const unpinBtn = screen.getByTestId('pin-pinned-chat');
    const pinBtn = screen.getByTestId('pin-plain-chat');
    expect(unpinBtn.getAttribute('aria-pressed')).toBe('true');
    expect(pinBtn.getAttribute('aria-pressed')).toBe('false');
    fireEvent.click(pinBtn);
    expect(onPin).toHaveBeenCalledWith(plain);

    fireEvent.click(screen.getByTestId('sidebar-background'));
    fireEvent.click(screen.getByTestId('sidebar-commands'));
    fireEvent.click(screen.getByTestId('sidebar-pending'));
    expect(onOpenBackground).toHaveBeenCalledOnce();
    expect(onOpenCommands).toHaveBeenCalledOnce();
    expect(onOpenPending).toHaveBeenCalledOnce();
    expect(onClose).toHaveBeenCalledTimes(3);
  });

  it('exports session markdown from the row action and surfaces failures', async () => {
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
    const exportBtn = screen.getByTestId('export-export-chat');
    fireEvent.click(exportBtn);
    await waitFor(() => expect(exportSpy).toHaveBeenNthCalledWith(1, 'export-chat', false));

    fireEvent.click(exportBtn);
    expect((await screen.findByRole('alert')).textContent).toContain('Export failed');
  });

  it('disables every row export while one export is still in flight', async () => {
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
    const first = screen.getByTestId<HTMLButtonElement>('export-first-chat');
    const second = screen.getByTestId<HTMLButtonElement>('export-second-chat');
    expect(first.disabled).toBe(false);
    expect(second.disabled).toBe(false);

    fireEvent.click(first);
    await waitFor(() => expect(first.disabled).toBe(true));
    expect(second.disabled).toBe(true);
    fireEvent.click(second);
    expect(exportSpy).toHaveBeenCalledOnce();

    resolveExport('first.md');
    await waitFor(() => expect(first.disabled).toBe(false));
    expect(second.disabled).toBe(false);
  });
});
