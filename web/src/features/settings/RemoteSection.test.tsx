import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { setLanguage } from '../../shared/i18n';
import type { NgrokRouteRuntime, RemoteSettingsResponse } from '../../types';
import { RemoteSection } from './RemoteSection';

function remoteData(patch: Partial<RemoteSettingsResponse> = {}): RemoteSettingsResponse {
  return {
    configured: true,
    domain: 'tunnel.example.test',
    ngrok_installed: true,
    ngrok_token_configured: true,
    share_active: false,
    auto_route: false,
    preferred_route: '',
    candidates: [
      { key: 'ap', url: 'https://ap.example.test' },
      { key: 'jp', url: 'https://jp.example.test' },
      { key: 'au', url: 'https://au.example.test' },
    ],
    scores: [],
    scores_at: null,
    runtime: null,
    ...patch,
  };
}

function runtimeData(patch: Partial<NgrokRouteRuntime> = {}): NgrokRouteRuntime {
  return {
    state: 'pending_idle',
    current_key: 'ap',
    current_url: 'https://ap.example.test',
    pending_target_key: 'jp',
    pooling_supported: true,
    active_streams: 2,
    in_flight: 1,
    last_health: { ok: true, probes: 3, failures: 0, p50_s: 0.18, p90_s: 0.42, checked_at: '2026-01-01T00:00:00+00:00' },
    last_scores_at: '2026-01-01T00:00:00+00:00',
    last_switch_at: '2026-01-01T00:05:00+00:00',
    cooldown_remaining_s: 12,
    last_error: '',
    switch_candidate: 'jp',
    auto_rule: { check_interval_s: 900, improve_ratio: 0.15, improve_min_ms: 40 },
    ...patch,
  };
}

const PROBED_SCORES: RemoteSettingsResponse['scores'] = [
  {
    key: 'ap', url: 'https://ap.example.test', reachable: true,
    p50_ms: 30, p90_ms: 80, effective_ms: 42.4, failure_rate: 0.02, stall_rate: 0.04,
  },
  {
    key: 'jp', url: 'https://jp.example.test', reachable: true,
    p50_ms: 20, p90_ms: 45, effective_ms: 28, failure_rate: 0, stall_rate: 0,
  },
  {
    key: 'au', url: 'https://au.example.test', reachable: false,
    p50_ms: null, p90_ms: null, effective_ms: null, failure_rate: 1, stall_rate: 0,
    error: 'timeout',
  },
];

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  setLanguage('en');
  localStorage.removeItem('syvrio.language');
});

describe('remote section', () => {
  it('polls runtime state while switching and stops polling after leaving the tab', async () => {
    vi.useFakeTimers();
    const shared = remoteData({
      share_active: true,
      runtime: runtimeData({ state: 'pending_idle' }),
    });
    const read = vi.spyOn(api, 'remoteSettings').mockResolvedValue(shared);
    const { rerender } = render(<RemoteSection active />);
    await act(async () => { await Promise.resolve(); });
    expect(screen.getByTestId('remote-state').textContent).toBe('Waiting for idle');
    expect(read).toHaveBeenCalledTimes(1);

    await act(async () => {
      vi.advanceTimersByTime(2000);
      await Promise.resolve();
    });
    expect(read).toHaveBeenCalledTimes(2);

    rerender(<RemoteSection active={false} />);
    await act(async () => {
      vi.advanceTimersByTime(6000);
      await Promise.resolve();
    });
    expect(read).toHaveBeenCalledTimes(2);
  });
});


it('skips overlapping polling reads while a request is still in flight', async () => {
  vi.useFakeTimers();
  try {
    const shared = remoteData({ share_active: true, runtime: runtimeData({ state: 'pending_idle' }) });
    let resolvePending!: (value: RemoteSettingsResponse) => void;
    const pending = new Promise<RemoteSettingsResponse>(resolve => { resolvePending = resolve; });
    const read = vi.spyOn(api, 'remoteSettings')
      .mockResolvedValueOnce(shared)
      .mockReturnValueOnce(pending)
      .mockResolvedValue(shared);
    render(<RemoteSection active />);
    await act(async () => { await Promise.resolve(); });
    expect(read).toHaveBeenCalledTimes(1);

    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(read).toHaveBeenCalledTimes(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
    expect(read).toHaveBeenCalledTimes(2);

    await act(async () => { resolvePending(shared); await pending; });
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(read).toHaveBeenCalledTimes(3);
  } finally {
    vi.useRealTimers();
  }
});

it('drops a stale poll response after an action returns newer state', async () => {
  vi.useFakeTimers();
  try {
    const shared = remoteData({ share_active: true, runtime: runtimeData({ state: 'pending_idle' }) });
    const fresh = remoteData({
      share_active: true,
      scores: PROBED_SCORES,
      scores_at: '2026-01-02T00:00:00+00:00',
      runtime: runtimeData({
        state: 'idle', current_key: 'jp', current_url: 'https://jp.example.test',
        pending_target_key: '', switch_candidate: '', cooldown_remaining_s: 0,
      }),
    });
    let resolvePoll!: (value: RemoteSettingsResponse) => void;
    const poll = new Promise<RemoteSettingsResponse>(resolve => { resolvePoll = resolve; });
    const read = vi.spyOn(api, 'remoteSettings')
      .mockResolvedValueOnce(shared)
      .mockReturnValueOnce(poll);
    const probe = vi.spyOn(api, 'probeRemoteRoutes').mockResolvedValue(fresh);
    render(<RemoteSection active />);
    await act(async () => { await Promise.resolve(); });
    expect(read).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('remote-state').textContent).toBe('Waiting for idle');

    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(read).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByTestId('remote-probe'));
    await act(async () => { await Promise.resolve(); });
    expect(probe).toHaveBeenCalledWith(false);
    expect(screen.getByTestId('remote-state').getAttribute('data-state')).toBe('idle');

    await act(async () => { resolvePoll(shared); await poll; });
    expect(screen.getByTestId('remote-state').getAttribute('data-state')).toBe('idle');
    expect(screen.getByTestId('remote-state').textContent).toBe('Idle');
  } finally {
    vi.useRealTimers();
  }
});
