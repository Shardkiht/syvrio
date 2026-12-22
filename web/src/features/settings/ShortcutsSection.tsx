import { useState, type KeyboardEvent } from 'react';
import { api } from '../../api/client';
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
      ctrlKey: event.ctrlKey,
      metaKey: event.metaKey,
      shiftKey: event.shiftKey,
      altKey: event.altKey,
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
    void save({ ...overrides, [action]: combo }, action);
  }

  function resetAction(action: CustomShortcutAction) {
    const next = { ...overrides };
    delete next[action];
    void save(next, action);
  }

  const customized = Object.keys(overrides).length > 0;

  return (
    <>
      <div className="shortcut-toolbar">
        <p className="settings-hint">{t('Choose Change, then press Ctrl or Alt with a letter, digit, or F1–F12.')}</p>
        {customized && (
          <button type="button" className="shortcut-button" disabled={busy} onClick={() => void save({})}>
            {t('Reset all')}
          </button>
        )}
      </div>
      <dl className="settings-keys">
        {SHORTCUT_HELP.map(({ action, keys, description, note }) => {
          if (!action) {
            return (
              <div key={keys} className="settings-key-row">
                <dt><kbd>{keys}</kbd></dt>
                <dd>{t(description)}{note && <small>{t(note)}</small>}</dd>
              </div>
            );
          }
          const custom = overrides[action];
          const isRecording = recording === action;
          const rowStatus = status?.action === action ? status : null;
          return (
            <div key={keys} className="settings-key-row">
              <dt>
                <kbd>{isRecording ? t('Press keys…') : custom ?? keys}</kbd>
                {custom && <small>{t('Default: {keys}', { keys })}</small>}
              </dt>
              <dd>
                {t(description)}
                {note && <small>{t(note)}</small>}
                <div className="shortcut-controls">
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
                      <button type="button" className="shortcut-button" disabled={busy} onClick={() => {
                        setStatus(null);
                        setRecording(action);
                      }}>
                        {t('Change')}
                      </button>
                      {custom && (
                        <button type="button" className="shortcut-button" disabled={busy} onClick={() => resetAction(action)}>
                          {t('Reset')}
                        </button>
                      )}
                    </>
                  )}
                  {rowStatus && (
                    <span
                      className="shortcut-status"
                      data-kind={rowStatus.kind}
                      role={rowStatus.kind === 'error' ? 'alert' : 'status'}
                    >
                      {rowStatus.text}
                    </span>
                  )}
                </div>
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
    </>
  );
}