import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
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
  const t = useT();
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
  const notified = useRef(false);
  const hidden = usePageHidden();
  useEffect(() => { changed.current = onChanged; }, [onChanged]);

  const watchUpdate = useCallback(() => {
    notified.current = false;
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
      else if (!result.available) setMessage(t('You’re up to date.'));
      else if (result.managed) setMessage(t('Syvrio {version} is available.', { version: result.latest }));
      else setMessage(t('Syvrio {version} is available. Update with your package manager.', { version: result.latest }));
    } catch (error) {
      if (!signal?.aborted) setMessage(describeError(error));
    } finally {
      if (!signal?.aborted) setBusy(null);
    }
  }, [t, watchUpdate]);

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
          setMessage(t('Reconnecting to the update service…'));
          timer = window.setTimeout(poll, POLL_INTERVAL);
        } else {
          setProgress(null);
          setRunning(false);
          if (code === 401 || code === 403) setMessage(t('Access denied. Sign in again to check the update.'));
          else if (tracking && retryable) setMessage(t('Could not reconnect. Reopen About to check the update.'));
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
        setMessage(status.progress?.message || status.message || t('Installing the update…'));
        timer = window.setTimeout(poll, POLL_INTERVAL);
      } else if (checkOnOpen && !tracking) {
        await check(controller.signal);
      } else if (status.state !== 'idle' || tracking) {
        // 后端保留上次更新结果，只有本次面板跟进的成功才需要再次提示。
        if (status.state !== 'completed' || tracking) {
          setMessage(status.message || t('No active update. Check again for the installed version.'));
        }
        setRelease(null);
        if ((tracking || status.state === 'completed') && !notified.current) {
          notified.current = true;
          changed.current();
        }
        setRunning(false);
      }
    };
    void poll();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [watch, checkOnOpen, check, hidden, t]);

  const install = async () => {
    if (!release || !confirm) return;
    setConfirm(false);
    setBusy('install');
    setMessage(t('Requesting installation…'));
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
        setMessage(t('Checking whether the update started…'));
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
      <span>{installedVersion ?? t('unknown')}</span>
      <button type="button" className="setting-choice" disabled={!!busy || running} onClick={() => void check()}>
        {busy === 'check' ? t('Checking…') : t('Check for updates')}
      </button>
      {release?.available && release.managed && !running && (
        <button ref={trigger} type="button" className="setting-choice" disabled={!!busy} onClick={() => setConfirm(true)}>
          {t('Install {version}', { version: release.latest })}
        </button>
      )}
      {canReload && !active && (
        <button type="button" className="setting-choice" onClick={() => onReload()}>
          {t('Reload updated interface')}
        </button>
      )}
    </div>
    {(message || active) && (
      <div className="update-detail" data-active={active || undefined}>
        {active ? (
          <div className="update-progress">
            <div className="update-progress-head">
              <ol className="update-steps" aria-label={t('Update stages')}>
                {updateSteps.map((label, index) => (
                  <li key={label} data-state={index < step ? 'done' : index === step ? 'current' : 'pending'}
                    aria-current={index === step ? 'step' : undefined}>{t(label)}</li>
                ))}
              </ol>
              {downloaded != null ? (
                <>
                  {message && <span role="status" className="sr-only">{message}</span>}
                  <small className="update-bytes">{downloadSize(downloaded)}
                    {percent != null && total != null && ` / ${downloadSize(total)} · ${Math.floor(percent)}%`}</small>
                </>
              ) : (
                message && <p role="status" className="settings-hint update-result">{message}</p>
              )}
            </div>
            <div className="update-track" role="progressbar" aria-label={message || t('Updating Syvrio')}
              aria-valuenow={percent != null ? Math.floor(percent) : undefined}
              data-measured={percent != null}>
              <span className="update-fill" style={{ width: `${percent ?? 0}%` }} aria-hidden="true" />
              <span className="update-sweep" aria-hidden="true" />
            </div>
          </div>
        ) : (
          message && <p role="status" className="settings-hint update-result">{message}</p>
        )}
      </div>
    )}
    {createPortal(<SurfacePresence modal>
      {confirm && release && <ConfirmDialog title={t('Install software update?')} confirmLabel={t('Install and restart')} focusCancel
        message={t('Update Syvrio from {current} to {latest}? The service will restart and connected clients will briefly disconnect.', {
          current: release.current,
          latest: release.latest,
        })}
        onCancel={() => { setConfirm(false); trigger.current?.focus(); }}
        onConfirm={() => void install()} />}
    </SurfacePresence>, document.body)}
  </>;
}
