import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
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
  it('disables route controls until ngrok sharing is configured locally while keeping probe available', async () => {
    vi.spyOn(api, 'remoteSettings').mockResolvedValue(remoteData({
      configured: false,
      domain: '',
      ngrok_installed: false,
      ngrok_token_configured: false,
    }));
    const update = vi.spyOn(api, 'updateRemoteSettings');

    render(<RemoteSection active />);
    const readiness = await screen.findByTestId('remote-readiness');
    expect(within(readiness).getByText('Not installed')).toBeTruthy();
    expect(within(readiness).getByText('Missing')).toBeTruthy();
    expect(within(readiness).getByText('Not configured')).toBeTruthy();
    expect(within(readiness).getByText('Stopped')).toBeTruthy();
    expect(screen.getByText('ngrok not configured')).toBeTruthy();

    const autoSwitch = screen.getByRole('switch', { name: 'Automatic route selection' }) as HTMLButtonElement;
    expect(autoSwitch.disabled).toBe(true);
    for (const radio of screen.getAllByRole('radio') as HTMLButtonElement[]) {
      expect(radio.disabled).toBe(true);
    }
    fireEvent.click(autoSwitch);
    expect(update).not.toHaveBeenCalled();

    // 未配置分享时仍允许先测三区延迟。
    const probeButton = screen.getByTestId('remote-probe') as HTMLButtonElement;
    expect(probeButton.disabled).toBe(false);
  });

  it('shows local mode guidance and saves automatic and preferred route changes', async () => {
    const initial = remoteData();
    vi.spyOn(api, 'remoteSettings').mockResolvedValue(initial);
    const update = vi.spyOn(api, 'updateRemoteSettings')
      .mockResolvedValueOnce({ ...initial, auto_route: true })
      .mockResolvedValueOnce({ ...initial, auto_route: true, preferred_route: 'jp' });

    render(<RemoteSection active />);
    const status = await screen.findByTestId('remote-status');
    expect(within(status).getByText('Local mode')).toBeTruthy();
    expect(within(status).getByText(/Running in local mode/)).toBeTruthy();
    expect(within(status).getByText('tunnel.example.test')).toBeTruthy();
    expect(screen.getByText('Click Test routes to check latency for each region.')).toBeTruthy();

    const choices = screen.getAllByRole('radio');
    expect(choices).toHaveLength(4);
    expect(choices.every(choice => choice.querySelector('svg.choice-check'))).toBe(true);
    expect(choices.filter(choice => !choice.querySelector('.choice-check-idle'))).toHaveLength(1);

    const autoSwitch = screen.getByRole('switch', { name: 'Automatic route selection' });
    expect(autoSwitch.getAttribute('aria-checked')).toBe('false');
    fireEvent.click(autoSwitch);
    await waitFor(() => expect(update).toHaveBeenCalledWith({ auto_route: true }));
    await waitFor(() => expect(autoSwitch.getAttribute('aria-checked')).toBe('true'));
    expect(await screen.findByText('Remote settings saved.')).toBeTruthy();

    fireEvent.click(screen.getByTestId('remote-pref-jp'));
    await waitFor(() => expect(update).toHaveBeenLastCalledWith({ preferred_route: 'jp' }));
    await waitFor(() => expect(screen.getByTestId('remote-pref-jp').getAttribute('aria-checked')).toBe('true'));
    expect(screen.getByTestId('remote-pref-jp').querySelector('.choice-check-idle')).toBeNull();
    expect(screen.getByTestId('remote-pref-auto').querySelector('.choice-check-idle')).toBeTruthy();
  });

  it('probes routes and renders latency tags and metrics', async () => {
    const initial = remoteData();
    vi.spyOn(api, 'remoteSettings').mockResolvedValue(initial);
    const probe = vi.spyOn(api, 'probeRemoteRoutes').mockResolvedValue(remoteData({
      scores: PROBED_SCORES,
      scores_at: '2026-01-01T00:00:00+00:00',
    }));

    render(<RemoteSection active />);
    await screen.findByTestId('remote-scores');
    expect(within(screen.getByTestId('remote-score-jp')).getAllByText('—').length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole('button', { name: 'Test routes' }));
    await waitFor(() => expect(probe).toHaveBeenCalledWith(false));
    expect(await screen.findByText('28 ms')).toBeTruthy();
    expect(within(screen.getByTestId('remote-score-ap')).getByText('42.4 ms')).toBeTruthy();
    expect(within(screen.getByTestId('remote-score-ap')).getByText('2% / 4%')).toBeTruthy();
    expect(within(screen.getByTestId('remote-score-jp')).getByText('Fastest')).toBeTruthy();
    expect(within(screen.getByTestId('remote-score-au')).getByText('Unreachable')).toBeTruthy();
    expect(within(screen.getByTestId('remote-score-au')).getByText('timeout')).toBeTruthy();
    expect(screen.getByTestId('remote-summary').textContent).toContain('Last probe');
  });

  it('shows shared runtime state, pooling badge, and switches to the fastest route', async () => {
    const shared = remoteData({
      share_active: true,
      preferred_route: 'ap',
      scores: PROBED_SCORES,
      scores_at: '2026-01-01T00:00:00+00:00',
      runtime: runtimeData(),
    });
    vi.spyOn(api, 'remoteSettings').mockResolvedValue(shared);
    const probe = vi.spyOn(api, 'probeRemoteRoutes').mockResolvedValue(remoteData({
      ...shared,
      runtime: runtimeData({ state: 'cooldown', current_key: 'jp', pending_target_key: '', switch_candidate: '' }),
      probe_outcome: { outcome: 'switched', target_key: 'jp', reason: '', error: '' },
    }));

    render(<RemoteSection active />);
    const status = await screen.findByTestId('remote-status');
    expect(within(status).getByText('Current domain')).toBeTruthy();
    expect(within(status).getByText('Zero-downtime pooling')).toBeTruthy();
    expect(within(status).getByText('Waiting for idle')).toBeTruthy();
    expect(within(status).getByText('2')).toBeTruthy();
    expect(screen.getByTestId('remote-state').getAttribute('data-state')).toBe('pending_idle');
    expect(within(screen.getByTestId('remote-score-ap')).getByText('Current')).toBeTruthy();
    expect(screen.getByTestId('remote-summary').textContent).toContain('Cooldown remaining');
    expect(screen.getByTestId('remote-summary').textContent).toContain('Healthy');
    // 自动门槛的说明文字取自后端字段，和实际判定保持一致。
    expect(screen.getByText(/re-checked every 15 min .* at least 15% and 40 ms faster/)).toBeTruthy();

    const fastest = screen.getByTestId('remote-switch-fastest') as HTMLButtonElement;
    expect(fastest.disabled).toBe(false);
    expect(fastest.textContent).toBe('Switch to fastest · Tokyo (jp)');
    fireEvent.click(fastest);
    await waitFor(() => expect(probe).toHaveBeenCalledWith(true));
    await waitFor(() => expect(screen.getByTestId('remote-state').textContent).toBe('Cooldown'));
    expect((screen.getByTestId('remote-switch-fastest') as HTMLButtonElement).disabled).toBe(true);
    expect(await screen.findByText('Switched to Tokyo (jp). Effective latency 42.4 ms → 28 ms.')).toBeTruthy();
  });

  it('disables fastest switching when the current route is already best and reports fallback mode', async () => {
    vi.spyOn(api, 'remoteSettings').mockResolvedValue(remoteData({
      share_active: true,
      preferred_route: 'jp',
      scores: PROBED_SCORES,
      runtime: runtimeData({ state: 'idle', current_key: 'jp', pending_target_key: '', switch_candidate: '', pooling_supported: false, last_error: 'Tunnel restart failed.' }),
    }));

    render(<RemoteSection active />);
    const status = await screen.findByTestId('remote-status');
    expect(within(status).getByText('Fast fallback')).toBeTruthy();
    expect(within(status).getByText('Tunnel restart failed.')).toBeTruthy();
    const fastest = screen.getByTestId('remote-switch-fastest') as HTMLButtonElement;
    expect(fastest.disabled).toBe(true);
    expect(fastest.title).toBe('Current route is already the fastest or no other route is usable');
  });

  it('reports kept and failed switch outcomes instead of always claiming success', async () => {
    const shared = remoteData({ share_active: true, scores: PROBED_SCORES, runtime: runtimeData({ state: 'idle', pending_target_key: '' }) });
    vi.spyOn(api, 'remoteSettings').mockResolvedValue(shared);
    vi.spyOn(api, 'probeRemoteRoutes')
      .mockResolvedValueOnce({ ...shared, probe_outcome: { outcome: 'kept', target_key: '', reason: 'already_best', error: '' } })
      .mockResolvedValueOnce({ ...shared, probe_outcome: { outcome: 'failed', target_key: 'jp', reason: 'switch_failed', error: 'ngrok 启动失败' } });

    render(<RemoteSection active />);
    fireEvent.click(await screen.findByTestId('remote-switch-fastest'));
    expect(await screen.findByText('The current route is already the fastest.')).toBeTruthy();
    await waitFor(() => expect((screen.getByTestId('remote-switch-fastest') as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByTestId('remote-switch-fastest'));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Switch to Tokyo (jp) failed: ngrok 启动失败');
  });

  it('shows load failure with retry and recovers on the next read', async () => {
    const read = vi.spyOn(api, 'remoteSettings')
      .mockRejectedValueOnce(new Error('Backend unavailable.'))
      .mockResolvedValueOnce(remoteData());

    render(<RemoteSection active />);
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Backend unavailable.');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByTestId('remote-scores')).toBeTruthy();
    expect(read).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('alert')).toBeNull();
  });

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
