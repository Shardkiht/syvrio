import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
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
        maintenance: { ...baseStatus.maintenance, interval_hours: 720 },
      })
      .mockResolvedValueOnce({
        ...baseStatus,
        dream: { ...baseStatus.dream, enabled: false, interval_hours: 24 },
        maintenance: { ...baseStatus.maintenance, enabled: false, interval_hours: 720 },
      })
      .mockResolvedValueOnce({
        ...baseStatus,
        dream: { ...baseStatus.dream, enabled: false, interval_hours: 24 },
        maintenance: { ...baseStatus.maintenance, enabled: false, interval_hours: 720 },
        distillation: { ...baseStatus.distillation, enabled: false },
      });

    const onChanged = vi.fn();
    render(<BackgroundPanel onClose={vi.fn()} onChanged={onChanged} />);

    const dreamInterval = await screen.findByRole<HTMLButtonElement>('button', { name: 'Dream interval' });
    expect(dreamInterval.textContent).toContain('Every week');
    fireEvent.click(dreamInterval);
    expect(screen.getAllByRole('menuitemradio').map(item => item.textContent)).toEqual([
      'Every day',
      'Every week',
      'Every month',
    ]);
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
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Every month' }));
    await waitFor(() => expect(updateSchedule).toHaveBeenNthCalledWith(3, 'maintenance', { interval_hours: 720 }));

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
    render(<BackgroundPanel onClose={vi.fn()} />);
    expect(await screen.findByText('No new memories to check since the last run.')).toBeTruthy();
  });

  it('keeps the generic summary when the last maintenance run checked memories', async () => {
    vi.spyOn(api, 'backgroundStatus').mockResolvedValue({
      ...baseStatus,
      maintenance: { ...baseStatus.maintenance, state: 'completed', checked: 3 },
    });
    render(<BackgroundPanel onClose={vi.fn()} />);
    expect(await screen.findByText('The last check finished.')).toBeTruthy();
  });

  it('supports custom day/week/month intervals and configurable next start date', async () => {
    const initialNextAt = Math.floor(new Date(2028, 0, 10, 0, 0, 0, 0).getTime() / 1000);
    const chosenNextAt = Math.floor(new Date(2028, 0, 20, 0, 0, 0, 0).getTime() / 1000);
    const statusWithDate: BackgroundStatus = {
      ...baseStatus,
      dream: { ...baseStatus.dream, next_at: initialNextAt, requests: 3 },
      maintenance: { ...baseStatus.maintenance, next_at: initialNextAt },
    };
    vi.spyOn(api, 'backgroundStatus').mockResolvedValue(statusWithDate);
    const updateSchedule = vi.spyOn(api, 'updateBackgroundSchedule')
      .mockResolvedValueOnce({
        ...statusWithDate,
        dream: { ...statusWithDate.dream, interval_hours: 120 },
      })
      .mockResolvedValueOnce({
        ...statusWithDate,
        dream: { ...statusWithDate.dream, interval_hours: 120, next_at: chosenNextAt },
      })
      .mockResolvedValueOnce({
        ...statusWithDate,
        dream: { ...statusWithDate.dream, interval_hours: 120, next_at: chosenNextAt },
        maintenance: { ...statusWithDate.maintenance, interval_hours: 1440 },
      });

    render(<BackgroundPanel onClose={vi.fn()} />);

    // 自定义 Dream 间隔为 5 天（120 小时）
    const dreamInterval = await screen.findByRole<HTMLButtonElement>('button', { name: 'Dream interval' });
    fireEvent.click(dreamInterval);
    fireEvent.change(screen.getByRole('spinbutton', { name: 'Interval value' }), { target: { value: '5' } });
    fireEvent.click(screen.getByRole('radio', { name: 'days' }));
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    const intervalDialog = screen.getByRole('alertdialog', { name: 'Set interval to Every 5 days?' });
    expect(updateSchedule).not.toHaveBeenCalled();
    fireEvent.click(within(intervalDialog).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(updateSchedule).toHaveBeenNthCalledWith(1, 'dream', { interval_hours: 120 }));
    expect(dreamInterval.textContent).toContain('Every 5 days');

    // 配置 Dream 下一次开始执行日期（本地 00:00）
    const dreamDate = screen.getByRole<HTMLButtonElement>('button', { name: 'Dream next start date' });
    expect(dreamDate.textContent).toContain('2028-01-10');
    fireEvent.click(dreamDate);
    const calendar = screen.getByRole('dialog', { name: 'Choose date' });
    expect(within(calendar).getByText('January 2028')).toBeTruthy();
    fireEvent.click(within(calendar).getByRole('button', { name: '20' }));
    expect(updateSchedule).toHaveBeenCalledTimes(1);
    expect(within(calendar).getByText('2028-01-20')).toBeTruthy();
    fireEvent.click(within(calendar).getByRole('button', { name: 'Save' }));
    expect(screen.getByText('Set next start date to 2028-01-20?')).toBeTruthy();
    expect(updateSchedule).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(updateSchedule).toHaveBeenNthCalledWith(2, 'dream', { next_at: chosenNextAt }));
    await waitFor(() => expect(dreamDate.textContent).toContain('2028-01-20'));
    expect(screen.queryByText('Set next start date to 2028-01-20?')).toBeNull();

    const dreamStats = screen.getByTestId('bg-card-dream').querySelector('.bg-stats');
    expect(dreamStats?.textContent).toContain('Requests');
    expect(Array.from(dreamStats?.querySelectorAll('dt') ?? []).map(node => node.textContent)).not.toContain('Schedule');
    const maintenanceStats = screen.getByTestId('bg-card-maintenance').querySelector('.bg-stats');
    expect(Array.from(maintenanceStats?.querySelectorAll('dt') ?? []).map(node => node.textContent)).not.toContain('Schedule');

    // 自定义 Maintenance 间隔为 2 个月（1440 小时）
    const maintInterval = screen.getByRole<HTMLButtonElement>('button', { name: 'Maintenance interval' });
    fireEvent.click(maintInterval);
    fireEvent.change(screen.getByRole('spinbutton', { name: 'Interval value' }), { target: { value: '2' } });
    fireEvent.click(screen.getByRole('radio', { name: 'months' }));
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    const monthDialog = screen.getByRole('alertdialog', { name: 'Set interval to Every 2 months?' });
    fireEvent.click(within(monthDialog).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(updateSchedule).toHaveBeenNthCalledWith(3, 'maintenance', { interval_hours: 1440 }));
    expect(maintInterval.textContent).toContain('Every 2 months');
  });

  it('surfaces the dream run failure receipt instead of swallowing it', async () => {
    vi.spyOn(api, 'backgroundStatus').mockResolvedValue(baseStatus);
    vi.spyOn(api, 'runCommand').mockResolvedValue({
      status: 'error', command: 'dream', intent: 'dream',
      message: 'Dream refused: budget disabled.', data: null, session_id: null,
      refresh_sessions: false, refresh_history: false,
    });
    render(<BackgroundPanel onClose={vi.fn()} />);

    fireEvent.click(await screen.findByRole('button', { name: 'Run Dream' }));
    const confirm = screen.getByRole('alertdialog', { name: 'Confirm Run Dream' });
    fireEvent.click(within(confirm).getByRole('button', { name: 'Confirm' }));

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Dream refused: budget disabled.');
  });

  it('keeps the operation error when a later status read fails', async () => {
    vi.spyOn(api, 'runCommand').mockResolvedValue({
      status: 'error', command: 'dream', intent: 'dream',
      message: 'Dream refused: budget disabled.', data: null, session_id: null,
      refresh_sessions: false, refresh_history: false,
    });
    const statusSpy = vi.spyOn(api, 'backgroundStatus')
      .mockResolvedValueOnce(baseStatus)
      .mockRejectedValueOnce(new Error('Backend unavailable.'));
    render(<BackgroundPanel onClose={vi.fn()} />);

    fireEvent.click(await screen.findByRole('button', { name: 'Run Dream' }));
    const confirm = screen.getByRole('alertdialog', { name: 'Confirm Run Dream' });
    fireEvent.click(within(confirm).getByRole('button', { name: 'Confirm' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Dream refused: budget disabled.');

    fireEvent.click(screen.getByRole('button', { name: 'Refresh background tasks' }));
    await waitFor(() => expect(statusSpy).toHaveBeenCalledTimes(2));
    expect(screen.getByRole('alert').textContent).toContain('Dream refused: budget disabled.');
  });

  it('omits the redundant Schedule stat and hides an empty Dream stats bar', async () => {
    vi.spyOn(api, 'backgroundStatus').mockResolvedValue(baseStatus);
    render(<BackgroundPanel onClose={vi.fn()} />);

    const dreamCard = await screen.findByTestId('bg-card-dream');
    expect(dreamCard.querySelector('.bg-stats')).toBeNull();
    const maintenanceStats = screen.getByTestId('bg-card-maintenance').querySelector('.bg-stats');
    expect(maintenanceStats).toBeTruthy();
    expect(Array.from(maintenanceStats?.querySelectorAll('dt') ?? []).map(node => node.textContent)).not.toContain('Schedule');
  });

  it('drops a stale status read that started before a schedule update', async () => {
    let resolveSlow!: (value: BackgroundStatus) => void;
    const slow = new Promise<BackgroundStatus>(resolve => { resolveSlow = resolve; });
    const read = vi.spyOn(api, 'backgroundStatus')
      .mockResolvedValueOnce(baseStatus)
      .mockReturnValueOnce(slow);
    const updated: BackgroundStatus = { ...baseStatus, dream: { ...baseStatus.dream, enabled: false } };
    const updateSchedule = vi.spyOn(api, 'updateBackgroundSchedule').mockResolvedValue(updated);
    render(<BackgroundPanel onClose={vi.fn()} />);
    const dreamSwitch = await screen.findByRole('switch', { name: 'Automatic Dream' });
    expect(dreamSwitch.getAttribute('aria-checked')).toBe('true');

    fireEvent.click(screen.getByRole('button', { name: 'Refresh background tasks' }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    fireEvent.click(dreamSwitch);
    await waitFor(() => expect(updateSchedule).toHaveBeenCalledWith('dream', { enabled: false }));
    await waitFor(() => expect(dreamSwitch.getAttribute('aria-checked')).toBe('false'));

    await act(async () => {
      resolveSlow(baseStatus);
      await slow;
    });
    expect(dreamSwitch.getAttribute('aria-checked')).toBe('false');
  });
});
