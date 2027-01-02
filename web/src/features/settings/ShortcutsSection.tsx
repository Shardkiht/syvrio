import { useState, type KeyboardEvent } from 'react';
import { api } from '../../api/client';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import {
  SHORTCUT_HELP,
  comboFromEvent,
  shortcutConflict,
  type CustomShortcutAction,
  type ShortcutOverrides,
} from '../../shared/shortcuts';

const ACTION_NAMES: Record<CustomShortcutAction, string> = {
  palette: 'the command palette',
  newChat: 'new chat',
  model: 'model choices',
  settings: 'the settings panel',
  sidebar: 'the session sidebar',
};

interface ShortcutStatus {
  kind: 'pending' | 'success' | 'error';
  text: string;
  action?: CustomShortcutAction;
}

/** 快捷键设置列表：默认键位只读展示，用户可逐个录制覆盖键位或恢复默认。 */
export function ShortcutsSection({
  overrides,
  onChange,
}: {
  overrides: ShortcutOverrides;
  onChange: (overrides: ShortcutOverrides) => void;
}) {
  const t = useT();
  const [recording, setRecording] = useState<CustomShortcutAction | null>(null);
  const [pendingKey, setPendingKey] = useState<{ action: CustomShortcutAction; combo: string } | null>(null);
  const [confirmReset, setConfirmReset] = useState<CustomShortcutAction | null>(null);
  const [confirmResetAll, setConfirmResetAll] = useState(false);
  const [status, setStatus] = useState<ShortcutStatus | null>(null);
  const [busy, setBusy] = useState(false);

  async function save(next: ShortcutOverrides, action?: CustomShortcutAction) {
    setRecording(null);
    setBusy(true);
    setStatus({ kind: 'pending', text: t('Saving shortcuts…'), action });
    try {
      const result = await api.updateShortcutSettings(next);
      onChange(result.overrides ?? {});
      setStatus({ kind: 'success', text: t('Shortcuts saved.'), action });
    } catch (failure) {
      setStatus({ kind: 'error', text: describeError(failure), action });
    } finally {
      setBusy(false);
    }
  }

  function record(event: KeyboardEvent<HTMLButtonElement>, action: CustomShortcutAction) {
    event.preventDefault();
    event.stopPropagation();
    if (event.key === 'Escape') {
      setRecording(null);
      setStatus(null);
      return;
    }
    if (['Control', 'Alt', 'Shift', 'Meta'].includes(event.key)) return;
    const combo = comboFromEvent({
      key: event.key,
      code: event.code,
      ctrlKey: event.ctrlKey,
      metaKey: event.metaKey,
      shiftKey: event.shiftKey,
      altKey: event.altKey,
      isComposing: event.nativeEvent.isComposing,
      keyCode: event.keyCode,
    });
    if (!combo) {
      setStatus({ kind: 'error', text: t('Use Ctrl or Alt with a letter, digit, or F1–F12.'), action });
      return;
    }
    const conflict = shortcutConflict(overrides, action, combo);
    if (conflict) {
      setStatus({
        kind: 'error',
        text: t('{combo} is already used by {action}.', { combo, action: t(ACTION_NAMES[conflict]) }),
        action,
      });
      return;
    }
    setRecording(null);
    setStatus(null);
    setPendingKey({ action, combo });
  }

  function resetAction(action: CustomShortcutAction) {
    const next = { ...overrides };
    delete next[action];
    void save(next, action);
  }

  const customized = Object.keys(overrides).length > 0;

  return (
    <section className="settings-section" aria-label={t('Keyboard shortcuts')} data-testid="settings-shortcuts">
      <div className="settings-section-title">{t('Shortcuts')}</div>
      <div className="shortcut-toolbar">
        <p className="settings-hint">{t('Choose Change, then press Ctrl or Alt with a letter, digit, or F1–F12.')}</p>
        {customized && (
          <span className="confirm-anchor">
            <button type="button" className="shortcut-button" disabled={busy} aria-expanded={confirmResetAll}
              onClick={() => { setStatus(null); setConfirmResetAll(open => !open); }}>
              {t('Reset all')}
            </button>
            <ConfirmPopover
              open={confirmResetAll}
              onDismiss={() => setConfirmResetAll(false)}
              busy={busy}
              placement="bottom"
              align="end"
              ariaLabel={t('Reset all custom keyboard shortcuts to defaults?')}
              testId="shortcut-reset-all-confirm"
            >
              <p>{t('Reset all custom keyboard shortcuts to defaults?')}</p>
              <div className="confirm-popover-actions">
                <button type="button" autoFocus disabled={busy} onClick={() => setConfirmResetAll(false)}>
                  {t('Cancel')}
                </button>
                <button type="button" className="is-danger" disabled={busy}
                  onClick={() => { setConfirmResetAll(false); void save({}); }}>
                  {t('Confirm')}
                </button>
              </div>
            </ConfirmPopover>
          </span>
        )}
      </div>
      <dl className="settings-keys">
        {SHORTCUT_HELP.map(({ action, keys, description }) => {
          const custom = action ? overrides[action] : undefined;
          const isRecording = recording === action;
          const rowStatus = status?.action === action ? status : null;
          const awaitingConfirm = pendingKey !== null && pendingKey.action === action;
          return (
            <div key={keys} className="settings-key-row">
              <dt>
                <kbd>{isRecording ? t('Press keys…') : custom ?? keys}</kbd>
                {custom && <small>{t('Default: {keys}', { keys })}</small>}
              </dt>
              <dd>
                <div className="shortcut-description">
                  <span>{t(description)}</span>
                  {action && (
                    <span className="shortcut-controls">
                      {isRecording ? (
                        <button
                          type="button"
                          className="shortcut-capture"
                          autoFocus
                          aria-label={t('Press a shortcut for {description}', { description: t(description) })}
                          onKeyDown={event => record(event, action)}
                          onBlur={() => setRecording(current => current === action ? null : current)}
                        >
                          {t('Press a shortcut… (Esc to cancel)')}
                        </button>
                      ) : (
                        <>
                          <span className="confirm-anchor">
                            <button type="button" className="shortcut-button" disabled={busy}
                              aria-expanded={awaitingConfirm}
                              onClick={() => {
                                setStatus(null);
                                setPendingKey(null);
                                setConfirmReset(null);
                                setRecording(action);
                              }}>
                              {t('Change')}
                            </button>
                            <ConfirmPopover
                              open={awaitingConfirm}
                              onDismiss={() => setPendingKey(null)}
                              busy={busy}
                              placement="bottom"
                              align="end"
                              ariaLabel={t('Set shortcut for {description} to {keys}?', {
                                description: t(description),
                                keys: pendingKey?.combo ?? '',
                              })}
                              testId="shortcut-change-confirm"
                            >
                              <p>{t('Set shortcut for {description} to {keys}?', {
                                description: t(description),
                                keys: pendingKey?.combo ?? '',
                              })}</p>
                              <div className="confirm-popover-actions">
                                <button type="button" autoFocus disabled={busy} onClick={() => setPendingKey(null)}>
                                  {t('Cancel')}
                                </button>
                                <button type="button" className="is-primary" disabled={busy || !pendingKey}
                                  onClick={() => {
                                    if (!pendingKey) return;
                                    const next = { ...overrides, [action]: pendingKey.combo };
                                    setPendingKey(null);
                                    void save(next, action);
                                  }}>
                                  {t('Confirm')}
                                </button>
                              </div>
                            </ConfirmPopover>
                          </span>
                          {custom && (
                            <span className="confirm-anchor">
                              <button type="button" className="shortcut-button" disabled={busy}
                                aria-expanded={confirmReset === action}
                                onClick={() => {
                                  setStatus(null);
                                  setPendingKey(null);
                                  setConfirmReset(current => current === action ? null : action);
                                }}>
                                {t('Reset')}
                              </button>
                              <ConfirmPopover
                                open={confirmReset === action}
                                onDismiss={() => setConfirmReset(null)}
                                busy={busy}
                                placement="bottom"
                                align="end"
                                ariaLabel={t('Reset shortcut for {description} to default?', { description: t(description) })}
                                testId="shortcut-reset-confirm"
                              >
                                <p>{t('Reset shortcut for {description} to default?', { description: t(description) })}</p>
                                <div className="confirm-popover-actions">
                                  <button type="button" autoFocus disabled={busy} onClick={() => setConfirmReset(null)}>
                                    {t('Cancel')}
                                  </button>
                                  <button type="button" className="is-danger" disabled={busy}
                                    onClick={() => { setConfirmReset(null); resetAction(action); }}>
                                    {t('Confirm')}
                                  </button>
                                </div>
                              </ConfirmPopover>
                            </span>
                          )}
                        </>
                      )}
                    </span>
                  )}
                </div>
                {rowStatus && (
                  <span
                    className="shortcut-status"
                    data-kind={rowStatus.kind}
                    role={rowStatus.kind === 'error' ? 'alert' : 'status'}
                  >
                    {rowStatus.text}
                  </span>
                )}
              </dd>
            </div>
          );
        })}
      </dl>
      {status && !status.action && (
        <div
          className="shortcut-status"
          data-kind={status.kind}
          role={status.kind === 'error' ? 'alert' : 'status'}
        >
          {status.text}
        </div>
      )}
    </section>
  );
}