import { act, fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import type { DreamPanelState } from './commands';
import { formatLocalTimestamp } from '../../shared/time';
import { DreamPanel } from './DreamPanel';

const idle: DreamPanelState = {
  kind: 'dream', state: 'idle',
};

it('explains Dream and submits the offered command once while awaiting its receipt', async () => {
  let accept!: () => void;
  const receipt = new Promise<void>(resolve => { accept = resolve; });
  const pick = vi.fn(() => receipt);
  render(<DreamPanel panel={idle} onPick={pick} onClose={vi.fn()} />);

  const dialog = screen.getByRole('dialog', { name: 'Dream' });
  expect(dialog.textContent).toMatch(/update your profile and suggest inferences for review/i);
  const run = screen.getByRole<HTMLButtonElement>('button', { name: 'Run Dream' });
  expect(document.activeElement).toBe(run);
  fireEvent.click(run);
  expect(pick).not.toHaveBeenCalled();
  const confirm = screen.getByRole<HTMLButtonElement>('button', { name: 'Confirm' });
  fireEvent.click(confirm);
  expect(screen.getByRole('status').textContent).toBe('Submitting…');
  expect(confirm.disabled).toBe(true);
  fireEvent.click(confirm);
  expect(pick.mock.calls).toEqual([['/dream run', true]]);
  await act(async () => { accept(); await receipt; });
  expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Run Dream' }).disabled).toBe(false);
});

it('offers run and status, and allows retrying a failed status request', async () => {
  const pick = vi.fn().mockRejectedValueOnce(new Error('Connection lost. Reconnect and retry.'))
    .mockResolvedValue(undefined);
  const close = vi.fn();
  const { rerender } = render(<DreamPanel panel={{ ...idle, state: 'queued' }} onPick={pick} onClose={close} />);

  expect(screen.getByText(/queued to run/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Run Dream' })).toBeNull();
  const refresh = screen.getByRole<HTMLButtonElement>('button', { name: 'Refresh Dream status' });
  fireEvent.click(refresh);
  expect((await screen.findByRole('alert')).textContent).toMatch(/Reconnect and retry/);
  expect(refresh.disabled).toBe(false);
  await act(async () => { fireEvent.click(refresh); });
  expect(screen.queryByRole('alert')).toBeNull();
  expect(pick.mock.calls).toEqual([['/dream status'], ['/dream status']]);
  rerender(<DreamPanel panel={{ ...idle, state: 'running' }} onPick={pick} onClose={close} />);
  expect(screen.getByText('Dream is running in the background.')).toBeTruthy();
  fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
  expect(close).toHaveBeenCalledOnce();
});

it('explains delayed retries and terminal failures without exposing model output', () => {
  const retryAt = Date.UTC(2100, 1, 3, 4, 5) / 1000;
  const delayed = { ...idle, state: 'queued', errorKind: 'ValidationError', failures: 2, retryAt };
  const pick = vi.fn();
  const close = vi.fn();
  const { rerender } = render(<DreamPanel panel={delayed} onPick={pick} onClose={close} />);
  const localTime = formatLocalTimestamp(new Date(retryAt * 1000).toISOString());
  expect(screen.getByText(`The last model response failed validation. Next retry at ${localTime}.`)).toBeTruthy();

  rerender(<DreamPanel panel={{ ...delayed, retryAt: 1, errorKind: 'TimeoutError' }} onPick={pick} onClose={close} />);
  expect(screen.getByText('The last attempt timed out. A retry is pending.')).toBeTruthy();

  rerender(<DreamPanel panel={{ ...delayed, state: 'failed', failures: 3 }} onPick={pick} onClose={close} />);
  expect(screen.getByText('Dream stopped after 3 failed attempts. The last model response failed validation.')).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Retry now' })).toBeTruthy();
  expect(screen.queryByText(/next retry/i)).toBeNull();
  rerender(<DreamPanel panel={{ ...delayed, state: 'paused', canRun: false, runHint: 'Set a positive budget.' }}
    onPick={pick} onClose={close} />);
  expect(screen.getByText('Set a positive budget.')).toBeTruthy();
  expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Resume Dream' }).disabled).toBe(true);
  rerender(<DreamPanel panel={{ ...delayed, state: 'paused', canRun: true, runHint: 'The model reached its output limit. Retry this batch.' }}
    onPick={pick} onClose={close} />);
  expect(screen.getByText(/model reached its output limit.*retry this batch/i)).toBeTruthy();
  expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Resume Dream' }).disabled).toBe(false);
  rerender(<DreamPanel panel={{ ...delayed, errorKind: 'unexpected-private-text' }} onPick={pick} onClose={close} />);
  expect(screen.queryByText(/unexpected-private-text/)).toBeNull();
});

it('shows phase progress and polls status automatically while running', async () => {
  vi.useFakeTimers();
  try {
    const pick = vi.fn().mockResolvedValue(undefined);
    const { rerender } = render(
      <DreamPanel
        panel={{ ...idle, state: 'running', phase: 'hypotheses', itemsDone: 50, itemsTotal: 70, requests: 2, proposed: 4 }}
        onPick={pick}
        onClose={vi.fn()}
      />,
    );
    const bar = screen.getByRole('progressbar', { name: 'Dream progress' });
    expect(bar.getAttribute('aria-valuenow')).toBe('71');
    expect(screen.getByTestId('dream-progress-pct').textContent).toBe('71%');
    expect(screen.getByTestId('dream-progress-meta').textContent).toBe('50 / 70 items · 2 requests · 4 proposals');

    await act(async () => { vi.advanceTimersByTime(3100); });
    expect(pick).toHaveBeenCalledWith('/dream status');

    pick.mockClear();
    rerender(<DreamPanel panel={{ ...idle, state: 'completed', itemsDone: 70, itemsTotal: 70, requests: 3, proposed: 5 }} onPick={pick} onClose={vi.fn()} />);
    expect(screen.getByRole('progressbar', { name: 'Dream progress' }).getAttribute('aria-valuenow')).toBe('100');
    expect(screen.getByTestId('dream-progress-pct').textContent).toBe('100%');
    expect(screen.getByTestId('dream-progress-meta').textContent).toBe('70 / 70 items · 3 requests · 5 proposals');
    await act(async () => { vi.advanceTimersByTime(3500); });
    expect(pick).not.toHaveBeenCalled();
  } finally {
    vi.useRealTimers();
  }
});


it('resumes status polling when a waiting retry reaches its retryAt', async () => {
  vi.useFakeTimers();
  try {
    const now = Date.now();
    const retryAt = Math.ceil((now + 5000) / 1000);
    const pick = vi.fn().mockResolvedValue(undefined);
    render(
      <DreamPanel
        panel={{ ...idle, state: 'queued', errorKind: 'TimeoutError', failures: 1, retryAt }}
        onPick={pick}
        onClose={vi.fn()}
      />,
    );
    await act(async () => { vi.advanceTimersByTime(4000); });
    expect(pick).not.toHaveBeenCalled();
    await act(async () => { vi.advanceTimersByTime(2100); });
    expect(pick).toHaveBeenCalledWith('/dream status');
    pick.mockClear();
    await act(async () => { vi.advanceTimersByTime(3100); });
    expect(pick).toHaveBeenCalledWith('/dream status');
  } finally {
    vi.useRealTimers();
  }
});


it('still resumes polling after retryAt when a manual refresh is submitting', async () => {
  vi.useFakeTimers();
  try {
    const now = Date.now();
    const retryAt = Math.ceil((now + 5000) / 1000);
    let accept!: () => void;
    const pending = new Promise<void>(resolve => { accept = resolve; });
    const pick = vi.fn(() => pending);
    render(
      <DreamPanel
        panel={{ ...idle, state: 'queued', errorKind: 'TimeoutError', failures: 1, retryAt }}
        onPick={pick}
        onClose={vi.fn()}
      />,
    );
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Refresh Dream status' }));
    });
    expect(pick).toHaveBeenCalledTimes(1);
    await act(async () => { vi.advanceTimersByTimeAsync(6000); });
    expect(pick).toHaveBeenCalledTimes(1);
    await act(async () => { accept(); await pending; });
    await act(async () => { vi.advanceTimersByTimeAsync(3100); });
    expect(pick.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(pick).toHaveBeenLastCalledWith('/dream status');
  } finally {
    vi.useRealTimers();
  }
});

it('surfaces polling failures as a non-blocking alert and clears it after recovery', async () => {
  vi.useFakeTimers();
  try {
    const pick = vi.fn()
      .mockRejectedValueOnce(new Error('Backend unavailable.'))
      .mockResolvedValue(undefined);
    render(<DreamPanel panel={{ ...idle, state: 'running' }} onPick={pick} onClose={vi.fn()} />);
    expect(screen.queryByRole('alert')).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
    expect(screen.getByRole('alert').textContent).toContain('Backend unavailable.');
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Refresh Dream status' }).disabled).toBe(false);
    await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
    expect(screen.queryByRole('alert')).toBeNull();
    expect(pick).toHaveBeenLastCalledWith('/dream status');
  } finally {
    vi.useRealTimers();
  }
});
