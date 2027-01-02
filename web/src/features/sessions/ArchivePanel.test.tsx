import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { ArchivePanel } from './ArchivePanel';

const archivedSession = {
  id: 's2',
  title: 'Archived later',
  messages: 3,
  started_at: '2026-12-01T00:00:00+08:00',
  updated_at: '2026-12-02T00:00:00+08:00',
  current: false,
};

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe('ArchivePanel', () => {
  it('shows a readable error and retries the archived list without flashing empty state', async () => {
    let resolveRetry!: (value: { items: (typeof archivedSession)[] }) => void;
    const retryPromise = new Promise<{ items: (typeof archivedSession)[] }>((resolve) => {
      resolveRetry = resolve;
    });
    vi.spyOn(api, 'listArchive')
      .mockRejectedValueOnce(new Error('Session not found.'))
      .mockReturnValueOnce(retryPromise);
    render(<ArchivePanel onClose={vi.fn()} onRestore={vi.fn()} onDelete={vi.fn()} />);

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Session not found.');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    // 重试在途期间不得闪现空态，且按钮保持挂载并切为禁用加载态。
    expect(screen.queryByText('No archived conversations.')).toBeNull();
    const loadingBtn = screen.getByRole<HTMLButtonElement>('button', { name: 'Loading…' });
    expect(loadingBtn.disabled).toBe(true);

    await act(async () => {
      resolveRetry({ items: [archivedSession] });
      await retryPromise;
    });
    await waitFor(() => expect(api.listArchive).toHaveBeenCalledTimes(2));
    expect(await screen.findByRole('button', { name: 'Archived later' })).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
