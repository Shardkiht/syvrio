import { describeError } from '../../shared/errors';
import { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { api, ApiError } from '../../api/client';
import { usePageHidden } from '../../shared/usePageHidden';
import type { UpdateCheck, UpdateStatus } from '../../types';
import { ConfirmDialog } from '../commands/CommandUI';
import { SurfacePresence } from '../../shared/SurfacePresence';

const POLL_INTERVAL = 2000;
const RECONNECT_TIMEOUT = 120_000;
const INTERFACE_RELOAD_KEY = 'syvrio.update.interface-reload';
const reloadPage = () => window.location.reload();

const updateSteps = ['Download', 'Install', 'Restart'];
function stepFor(stage?: string) {
  switch (stage) {
    case 'prepare':
    case 'download': return 0;
    case 'venv':
    case 'install':
    case 'verify': return 1;
    case 'pre_restart':
    case 'stop':
    case 'switch':
    case 'start':
    case 'health':
    case 'rollback': return 2;
    default: return -1;
  }
}

function downloadSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}

export function SoftwareUpdate({ version, onChanged, checkOnOpen = false, staticReady = false, onReload = reloadPage }: {
  version?: string; onChanged: () => void; checkOnOpen?: boolean; staticReady?: boolean; onReload?: () => void;
}) {
  const [release, setRelease] = useState<UpdateCheck | null>(null);
  const [busy, setBusy] = useState<'status' | 'check' | 'install' | null>('status');
  const [running, setRunning] = useState(false);
  const [watch, setWatch] = useState(0);
  const [completed, setCompleted] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [message, setMessage] = useState('');
  const [progress, setProgress] = useState<UpdateStatus['progress']>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const changed = useRef(onChanged);
  const hidden = usePageHidden();
  useEffect(() => { changed.current = onChanged; }, [onChanged]);

  const watchUpdate = useCallback(() => {
    setRunning(true);
    setWatch(sequence => sequence + 1);
  }, []);

  const check = useCallback(async (signal?: AbortSignal) => {
    setBusy('check');
    setRelease(null);
    setMessage('');
    setProgress(null);
    try {
      const result = await api.checkUpdate(signal);
      if (signal?.aborted) return;
      setRelease(result);
      setCompleted(result.state === 'completed');
      if (result.state === 'running') {
        setMessage(result.progress?.message || result.message);
        setProgress(result.progress);
        watchUpdate();
      }
      else if (!result.available) setMessage('You’re up to date.');
      else if (result.managed) setMessage(`Syvrio ${result.latest} is available.`);
      else setMessage(`Syvrio ${result.latest} is available. Update with your package manager.`);
    } catch (error) {
      if (!signal?.aborted) setMessage(describeError(error));
    } finally {
      if (!signal?.aborted) setBusy(null);
    }
  }, [watchUpdate]);

  // 先恢复进行中的任务，用户主动打开“关于”时只读取本地状态。
  useEffect(() => {
    // 后台标签页暂停状态轮询，回前台立即补拉一次并恢复周期。
    if (hidden) return;
    const controller = new AbortController();
    let timer: number;
    let tracking = watch > 0;
    let disconnectedAt: number | undefined;
    const poll = async () => {
      let status: UpdateStatus;
      try {
        status = await api.updateStatus(controller.signal);
      } catch (error) {
        if (controller.signal.aborted) return;
        setBusy(null);
        const code = error instanceof ApiError ? error.status : undefined;
        const retryable = !code || code === 404 || code >= 500;
        disconnectedAt ??= Date.now();
        if (tracking && retryable && Date.now() - disconnectedAt < RECONNECT_TIMEOUT) {
          setMessage('Reconnecting to the update service…');
          timer = window.setTimeout(poll, POLL_INTERVAL);
        } else {
          setProgress(null);
          setRunning(false);
          if (code === 401 || code === 403) setMessage('Access denied. Sign in again to check the update.');
          else if (tracking && retryable) setMessage('Could not reconnect. Reopen About to check the update.');
          else setMessage(describeError(error));
        }
        return;
      }
      if (controller.signal.aborted) return;
      setBusy(null);
      disconnectedAt = undefined;
      setCompleted(status.state === 'completed');
      setProgress(status.state === 'running' ? status.progress : null);
      if (status.state === 'running') {
        tracking = true;
        setRunning(true);
        setMessage(status.progress?.message || status.message || 'Installing the update…');
        timer = window.setTimeout(poll, POLL_INTERVAL);
      } else if (checkOnOpen && !tracking) {
        await check(controller.signal);
      } else if (status.state !== 'idle' || tracking) {
        // 后端保留上次更新结果，只有本次面板跟进的成功才需要再次提示。
        if (status.state !== 'completed' || tracking) {
          setMessage(status.message || 'No active update. Check again for the installed version.');
        }
        setRelease(null);
        if (tracking || status.state === 'completed') changed.current();
        setRunning(false);
      }
    };
    void poll();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [watch, checkOnOpen, check, hidden]);

  const install = async () => {
    if (!release || !confirm) return;
    setConfirm(false);
    setBusy('install');
    setMessage('Requesting installation…');
    setProgress(null);
    setRelease(null);
    try {
      const accepted = await api.installUpdate(release.latest);
      setMessage(accepted.progress?.message || accepted.message);
      setProgress(accepted.progress);
      watchUpdate();
    } catch (error) {
      if (error instanceof ApiError && error.status && error.status < 500) {
        setMessage(error.message);
      } else {
        // 网关重启可能中断回执，此时查询任务状态，避免重复提交 POST。
        setMessage('Checking whether the update started…');
        watchUpdate();
      }
    } finally {
      setBusy(null);
    }
  };

  const active = running || busy === 'install';
  const installedVersion = release?.current ?? version;
  const loadedVersion: string = import.meta.env.VITE_SYVRIO_VERSION;
  const canReload = completed && installedVersion && installedVersion !== loadedVersion;
  useEffect(() => {
    if (!canReload || active || !staticReady || import.meta.env.DEV) return;
    const transition = `${loadedVersion}:${installedVersion}`;
    // 旧静态文件仍被代理缓存时，本标签页只自动重载一次，避免刷新循环。
    try {
      if (window.sessionStorage.getItem(INTERFACE_RELOAD_KEY) === transition) return;
      window.sessionStorage.setItem(INTERFACE_RELOAD_KEY, transition);
    } catch {
      return;
    }
    onReload();
  }, [active, canReload, installedVersion, loadedVersion, onReload, staticReady]);
  const step = stepFor(progress?.stage);
  const downloaded = progress?.stage === 'download' ? progress.downloaded : null;
  const total = progress?.total;
  const percent = downloaded != null && total != null && total > 0
    ? Math.min(100, Math.max(0, downloaded * 100 / total))
    : undefined;
  return <>
    <div className="software-update">
      <span>{installedVersion ?? 'unknown'}</span>
      <button type="button" className="setting-choice" disabled={!!busy || running} onClick={() => void check()}>
        {busy === 'check' ? 'Checking…' : 'Check for updates'}
      </button>
      {release?.available && release.managed && !running && (
        <button ref={trigger} type="button" className="setting-choice" disabled={!!busy} onClick={() => setConfirm(true)}>
          Install {release.latest}
        </button>
      )}
      {canReload && !active && (
        <button type="button" className="setting-choice" onClick={() => window.location.reload()}>
          Reload updated interface
        </button>
      )}
    </div>
    {message && <p role="status" className="settings-hint update-result">
      {message}
    </p>}
    {active && <div className="update-progress">
      <ol className="update-steps" aria-label="Update stages">
        {updateSteps.map((label, index) => (
          <li key={label} data-state={index < step ? 'done' : index === step ? 'current' : 'pending'}
            aria-current={index === step ? 'step' : undefined}>{label}</li>
        ))}
      </ol>
      <div className="update-track" role="progressbar" aria-label={message || 'Updating Syvrio'}
        aria-valuenow={percent != null ? Math.floor(percent) : undefined}
        data-measured={percent != null}>
        <span className="update-fill" style={{ width: `${percent ?? 0}%` }} aria-hidden="true" />
        <span className="update-sweep" aria-hidden="true" />
      </div>
      {downloaded != null && <small>{downloadSize(downloaded)}
        {percent != null && total != null && ` / ${downloadSize(total)} · ${Math.floor(percent)}%`}</small>}
    </div>}
    {createPortal(<SurfacePresence modal>
      {confirm && release && <ConfirmDialog title="Install software update?" confirmLabel="Install and restart" focusCancel
        message={`Update Syvrio from ${release.current} to ${release.latest}? The service will restart and connected clients will briefly disconnect.`}
        onCancel={() => { setConfirm(false); trigger.current?.focus(); }}
        onConfirm={() => void install()} />}
    </SurfacePresence>, document.body)}
  </>;
}
