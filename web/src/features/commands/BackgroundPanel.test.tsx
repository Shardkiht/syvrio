import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type { BackgroundStatus } from '../../types';
import { BackgroundPanel } from './BackgroundPanel';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const baseStatus: BackgroundStatus = {
  dream: {
    state: 'idle',
    can_run: true,
    enabled: true,
    interval_hours: 168,
    next_at: null,
  },
  maintenance: {
    state: 'idle',
    enabled: true,
    interval_hours: 168,
    cursor: 0,
    pending_count: 0,
  },
  distillation: {
    state: 'idle',
    enabled: true,
    queued: 0,
    failed: 0,
    max_failures: 0,
    next_retry_at: null,
    error: null,
  },
};

describe('BackgroundPanel schedule controls', () => {
  it('toggles auto-run and updates intervals for Dream, Maintenance, and Distillation', async () => {
    vi.spyOn(api, 'backgroundStatus').mockResolvedValue(baseStatus);
    const updateSchedule = vi.spyOn(api, 'updateBackgroundSchedule')
      .mockResolvedValueOnce({
        ...baseStatus,
        dream: { ...baseStatus.dream, interval_hours: 24 },
      })
      .mockResolvedValueOnce({
        ...baseStatus,
        dream: { ...baseStatus.dream, enabled: false, interval_hours: 24 },
      })
      .mockResolvedValueOnce({
        ...baseStatus,
        dream: { ...baseStatus.dream, enabled: false, interval_hours: 24 },
        maintenance: { ...baseStatus.maintenance, interval_hours: 72 },
      })
      .mockResolvedValueOnce({
        ...baseStatus,
        dream: { ...baseStatus.dream, enabled: false, interval_hours: 24 },
        maintenance: { ...baseStatus.maintenance, enabled: false, interval_hours: 72 },
      })
      .mockResolvedValueOnce({
        ...baseStatus,
        dream: { ...baseStatus.dream, enabled: false, interval_hours: 24 },
        maintenance: { ...baseStatus.maintenance, enabled: false, interval_hours: 72 },
        distillation: { ...baseStatus.distillation, enabled: false },
      });

    const onChanged = vi.fn();
    render(<BackgroundPanel onClose={vi.fn()} onOpenInbox={vi.fn()} onChanged={onChanged} />);

    const dreamInterval = await screen.findByRole<HTMLButtonElement>('button', { name: 'Dream interval' });
    expect(dreamInterval.textContent).toContain('Every 7 days');
    fireEvent.click(dreamInterval);
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Every day' }));
    await waitFor(() => expect(updateSchedule).toHaveBeenNthCalledWith(1, 'dream', { interval_hours: 24 }));
    expect(dreamInterval.textContent).toContain('Every day');

    const dreamSwitch = screen.getByRole('switch', { name: 'Automatic Dream' });
    fireEvent.click(dreamSwitch);
    await waitFor(() => expect(updateSchedule).toHaveBeenNthCalledWith(2, 'dream', { enabled: false }));
    expect(dreamSwitch.getAttribute('aria-checked')).toBe('false');
    expect(dreamInterval.disabled).toBe(true);

    const maintInterval = screen.getByRole<HTMLButtonElement>('button', { name: 'Maintenance interval' });
    fireEvent.click(maintInterval);
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Every 3 days' }));
    await waitFor(() => expect(updateSchedule).toHaveBeenNthCalledWith(3, 'maintenance', { interval_hours: 72 }));

    const maintSwitch = screen.getByRole('switch', { name: 'Automatic Maintenance' });
    fireEvent.click(maintSwitch);
    await waitFor(() => expect(updateSchedule).toHaveBeenNthCalledWith(4, 'maintenance', { enabled: false }));
    expect(maintSwitch.getAttribute('aria-checked')).toBe('false');
    expect(maintInterval.disabled).toBe(true);

    const distSwitch = screen.getByRole('switch', { name: 'Automatic Distillation' });
    fireEvent.click(distSwitch);
    await waitFor(() => expect(updateSchedule).toHaveBeenNthCalledWith(5, 'distillation', { enabled: false }));
    expect(distSwitch.getAttribute('aria-checked')).toBe('false');
    expect(onChanged).toHaveBeenCalledTimes(5);
  });

  it('explains when a completed maintenance run had nothing new to check', async () => {
    vi.spyOn(api, 'backgroundStatus').mockResolvedValue({
      ...baseStatus,
      maintenance: { ...baseStatus.maintenance, state: 'completed', checked: 0 },
    });
    render(<BackgroundPanel onClose={vi.fn()} onOpenInbox={vi.fn()} />);
    expect(await screen.findByText('No new memories to check since the last run.')).toBeTruthy();
  });

  it('keeps the generic summary when the last maintenance run checked memories', async () => {
    vi.spyOn(api, 'backgroundStatus').mockResolvedValue({
      ...baseStatus,
      maintenance: { ...baseStatus.maintenance, state: 'completed', checked: 3 },
    });
    render(<BackgroundPanel onClose={vi.fn()} onOpenInbox={vi.fn()} />);
    expect(await screen.findByText('The last check finished.')).toBeTruthy();
  });
});
