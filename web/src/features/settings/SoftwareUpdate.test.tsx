import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, ApiError, NetworkError } from '../../api/client';
import { setLanguage } from '../../shared/i18n';
import { SoftwareUpdate } from './SoftwareUpdate';

const current: string = import.meta.env.VITE_SYVRIO_VERSION;
const latest = current.replace(/\d+$/, patch => String(Number(patch) + 1));
const release = {
  current, latest, available: true, managed: true, state: 'idle' as const, message: '',
};

afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllEnvs(); sessionStorage.clear(); setLanguage('en'); localStorage.removeItem('syvrio.language'); });

describe('software update', () => {
  it('keeps the restart stage visible during a temporary disconnect', async () => {
    vi.useFakeTimers();
    vi.spyOn(api, 'updateStatus')
      .mockResolvedValueOnce({ state: 'running', message: 'Stopping old service',
        progress: { stage: 'stop', message: 'Stopping old service' } })
      .mockRejectedValueOnce(new NetworkError('Disconnected'))
      .mockResolvedValue({ state: 'completed', message: 'Update installed.' });
    const changed = vi.fn();
    render(<SoftwareUpdate version={current} onChanged={changed} />);
    await act(() => vi.advanceTimersByTimeAsync(0));
    const stages = within(screen.getByRole('list', { name: 'Update stages' }));
    expect(stages.getByText('Restart').getAttribute('aria-current')).toBe('step');
    await act(() => vi.advanceTimersByTimeAsync(2000));
    expect(stages.getByText('Restart').getAttribute('aria-current')).toBe('step');
    expect(screen.getByRole('progressbar', { name: 'Reconnecting to the update service…' }).hasAttribute('aria-valuenow')).toBe(false);
    await act(() => vi.advanceTimersByTimeAsync(2000));
    expect(screen.queryByRole('progressbar')).toBeNull();
    expect(changed).toHaveBeenCalledTimes(1);
  });

  it('checks explicitly and reconciles a lost confirmation receipt without resending', async () => {
    const status = vi.spyOn(api, 'updateStatus').mockResolvedValue({ state: 'idle', message: '' });
    const check = vi.spyOn(api, 'checkUpdate').mockResolvedValue(release);
    const install = vi.spyOn(api, 'installUpdate').mockRejectedValue(new NetworkError('Disconnected'));
    const changed = vi.fn();
    const about = render(<SoftwareUpdate version={release.current} onChanged={changed} />);
    const checkButton = screen.getByRole<HTMLButtonElement>('button', { name: 'Check for updates' });
    await waitFor(() => expect(checkButton.disabled).toBe(false));
    expect(check).not.toHaveBeenCalled();
    fireEvent.click(checkButton);
    const button = await screen.findByRole('button', { name: `Install ${latest}` });
    fireEvent.click(button);
    const dialog = within(screen.getByRole('alertdialog'));
    expect(dialog.getByText(text => text.includes(`from ${current} to ${latest}`))).toBeTruthy();
    expect(document.activeElement).toBe(dialog.getByRole('button', { name: 'Cancel' }));
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
    expect(document.activeElement).toBe(button);
    expect(install).not.toHaveBeenCalled();
    status.mockRejectedValueOnce(new ApiError('Endpoint offline', undefined, 404))
      .mockResolvedValue({ state: 'completed', message: `Updated to ${latest}.` });
    fireEvent.click(button);
    fireEvent.click(screen.getByRole('button', { name: 'Install and restart' }));
    expect(await screen.findByText('Reconnecting to the update service…')).toBeTruthy();
    expect(await screen.findByText(`Updated to ${latest}.`, {}, { timeout: 3500 })).toBeTruthy();
    expect(install.mock.calls).toEqual([[latest]]);
    expect(changed).toHaveBeenCalledTimes(1);
    about.rerender(<SoftwareUpdate version={latest} onChanged={changed} />);
    expect(screen.getByRole('button', { name: 'Reload updated interface' })).toBeTruthy();
  });

  it('automatically reloads once when the installed version and its Web assets are ready', async () => {
    vi.stubEnv('DEV', false);
    vi.spyOn(api, 'updateStatus').mockResolvedValue({ state: 'completed', message: 'Update installed.' });
    const onChanged = vi.fn();
    const onReload = vi.fn();
    const about = render(<SoftwareUpdate version={release.current} staticReady={false} onChanged={onChanged} onReload={onReload} />);
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(onReload).not.toHaveBeenCalled();
    about.rerender(<SoftwareUpdate version={latest} staticReady={false} onChanged={onChanged} onReload={onReload} />);
    expect(onReload).not.toHaveBeenCalled();
    about.rerender(<SoftwareUpdate version={latest} staticReady onChanged={onChanged} onReload={onReload} />);
    await waitFor(() => expect(onReload).toHaveBeenCalledTimes(1));
    about.unmount();
    render(<SoftwareUpdate version={latest} staticReady onChanged={onChanged} onReload={onReload} />);
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(2));
    expect(onReload).toHaveBeenCalledTimes(1);
  });

  it('does not automatically reload an incomplete or failed upgrade', async () => {
    vi.stubEnv('DEV', false);
    vi.useFakeTimers();
    vi.spyOn(api, 'updateStatus')
      .mockResolvedValueOnce({ state: 'running', message: 'Installing…' })
      .mockResolvedValue({ state: 'failed', message: 'The previous version is running again.' });
    const onReload = vi.fn();
    render(<SoftwareUpdate version={latest} staticReady onChanged={vi.fn()} onReload={onReload} />);
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(onReload).not.toHaveBeenCalled();
    await act(() => vi.advanceTimersByTimeAsync(2000));
    expect(screen.getByRole('status').textContent).toContain('previous version');
    expect(onReload).not.toHaveBeenCalled();
  });

  it('restores a completed update after About was closed during installation', async () => {
    const status = vi.spyOn(api, 'updateStatus').mockResolvedValue({ state: 'running', message: 'Installing…' });
    const changed = vi.fn();
    const about = render(<SoftwareUpdate version={release.current} onChanged={changed} />);
    await screen.findByText('Installing…');
    about.unmount();
    status.mockResolvedValue({ state: 'completed', message: 'Update installed.' });
    render(<SoftwareUpdate version={latest} onChanged={changed} />);
    await waitFor(() => expect(changed).toHaveBeenCalledTimes(1));
    expect(screen.getByRole('button', { name: 'Reload updated interface' })).toBeTruthy();
    expect(screen.queryByText('Update installed.')).toBeNull();

    vi.spyOn(api, 'checkUpdate').mockResolvedValue({ ...release, current: latest, available: false, state: 'completed' });
    fireEvent.click(screen.getByRole('button', { name: 'Check for updates' }));
    await screen.findByText('You’re up to date.');
    expect(screen.getByRole('button', { name: 'Reload updated interface' })).toBeTruthy();
  });

  it('does not replay a past success or ask to reload the current interface', async () => {
    vi.spyOn(api, 'updateStatus').mockResolvedValue({ state: 'completed', message: 'Update installed.' });
    const check = vi.spyOn(api, 'checkUpdate');
    render(<SoftwareUpdate version={current} onChanged={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Check for updates' }).disabled).toBe(false));
    expect(screen.queryByText('Update installed.')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Reload updated interface' })).toBeNull();
    expect(check).not.toHaveBeenCalled();
  });

  it.each([403, 404])('finishes checking an inaccessible status endpoint (HTTP %i)', async code => {
    vi.useFakeTimers();
    const status = vi.spyOn(api, 'updateStatus')
      .mockResolvedValueOnce({ state: 'running', message: 'Installing…' })
      .mockRejectedValue(new ApiError('Unavailable', undefined, code));
    render(<SoftwareUpdate version={release.current} onChanged={vi.fn()} />);
    await act(() => vi.advanceTimersByTimeAsync(140_000));
    expect(screen.getByRole('status').textContent).toContain(code === 403 ? 'Sign in again' : 'Reopen About');
    const calls = status.mock.calls.length;
    if (code === 403) expect(calls).toBe(2);
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(status).toHaveBeenCalledTimes(calls);
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Check for updates' }).disabled).toBe(false);
  });

  it('notifies onChanged only once for a completed update when the effect reruns', async () => {
    const status = vi.spyOn(api, 'updateStatus').mockResolvedValue({ state: 'completed', message: 'Update installed.' });
    const changed = vi.fn();
    render(<SoftwareUpdate version={release.current} onChanged={changed} />);
    await waitFor(() => expect(changed).toHaveBeenCalledTimes(1));
    act(() => { setLanguage('zh'); });
    await waitFor(() => expect(status).toHaveBeenCalledTimes(2));
    expect(screen.getByRole('button', { name: '检查更新' })).toBeTruthy();
    expect(changed).toHaveBeenCalledTimes(1);
  });
});
