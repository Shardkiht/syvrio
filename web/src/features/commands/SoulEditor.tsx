import { useState } from 'react';
import { api } from '../../api/client';
import { describeError } from '../../shared/errors';
import type { SoulDocument } from '../../types';
import { usePanelRead } from './usePanelRead';

const CJK_RE = /[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]/g;

function estimateTokens(text: string): number {
  const trimmed = text.trim();
  if (!trimmed) return 0;
  const cjk = trimmed.match(CJK_RE)?.length ?? 0;
  return Math.floor(cjk + (trimmed.length - cjk) / 4) + 1;
}

type ConfirmAction = 'save' | 'reset' | null;

function SoulForm({ initial }: { initial: SoulDocument }) {
  const [saved, setSaved] = useState<SoulDocument>(initial);
  const [draft, setDraft] = useState(initial.text);
  const [confirm, setConfirm] = useState<ConfirmAction>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  const dirty = draft !== saved.text;
  const isDefault = draft === saved.default_text && saved.text === saved.default_text;
  const tokens = dirty ? estimateTokens(draft) : saved.tokens;
  const truncated = dirty ? tokens > saved.max_tokens : saved.truncated;
  const empty = !draft.trim();

  async function commit(action: Exclude<ConfirmAction, null>) {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const nextText = action === 'reset' ? saved.default_text : draft;
      const updated = await api.saveSoul(nextText);
      setSaved(updated);
      setDraft(updated.text);
      setConfirm(null);
      setNotice(
        action === 'reset'
          ? 'SOUL.md reset to default. Changes take effect on the next turn.'
          : 'SOUL.md saved. Changes take effect on the next turn.',
      );
    } catch (err) {
      setError(describeError(err));
      setConfirm(null);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="topics-scroll topics-reader-body" role="region" aria-label="SOUL.md editor">
      <div className="memory-editor soul-editor">
        <div className="soul-meta">
          <span className={truncated ? 'soul-tokens soul-tokens-over' : 'soul-tokens'}>
            {dirty ? `~${tokens}` : tokens} / {saved.max_tokens} tokens
          </span>
          {!saved.exists && !dirty && <span className="soul-hint">Not created yet (using default persona)</span>}
        </div>
        {truncated && (
          <p className="soul-warning" role="status">
            Exceeds {saved.max_tokens} tokens; extra content will be truncated in chat prompts.
          </p>
        )}
        {empty && (
          <p className="soul-hint">Empty content falls back to the default persona.</p>
        )}
        <label>
          <span>Persona instructions (SOUL.md)</span>
          <textarea
            aria-label="SOUL.md content"
            rows={12}
            value={draft}
            readOnly={confirm !== null || busy}
            onChange={(event) => {
              setDraft(event.target.value);
              setNotice('');
              setError('');
            }}
          />
        </label>
        {notice && <p className="memory-notice soul-notice" role="status">{notice}</p>}
        {error && <p role="alert">{error}</p>}
        {confirm ? (
          <div role="group" aria-label={confirm === 'reset' ? 'Confirm reset' : 'Confirm save'}>
            <p>
              {confirm === 'reset'
                ? 'Reset SOUL.md to the default persona? This will replace the saved file.'
                : empty
                  ? 'Save empty SOUL.md? Chat prompts will fall back to the default persona.'
                  : 'Save changes to SOUL.md? Changes take effect on the next turn.'}
            </p>
            <button type="button" autoFocus disabled={busy} onClick={() => setConfirm(null)}>Back</button>
            <button type="button" disabled={busy} onClick={() => void commit(confirm)}>
              {busy
                ? 'Saving…'
                : confirm === 'reset' ? 'Confirm reset' : 'Confirm save'}
            </button>
          </div>
        ) : (
          <div className="soul-actions">
            <button type="button" disabled={busy || isDefault} onClick={() => setConfirm('reset')}>
              Reset to default
            </button>
            <div className="soul-actions-right">
              {dirty && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => {
                    setDraft(saved.text);
                    setError('');
                    setNotice('');
                  }}
                >
                  Revert
                </button>
              )}
              <button type="button" disabled={busy || !dirty} onClick={() => setConfirm('save')}>
                Save
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

export function SoulEditor() {
  const { value, error, retry } = usePanelRead(undefined, api.soul);
  if (error !== null) {
    return (
      <div className="topics-scroll topics-reader-body">
        <div className="topics-error">
          <p role="alert">Couldn’t load SOUL.md. {error}</p>
          <button type="button" onClick={retry}>Retry</button>
        </div>
      </div>
    );
  }
  if (!value) {
    return (
      <div className="topics-scroll topics-reader-body">
        <p className="topics-notice" role="status">Loading SOUL.md…</p>
      </div>
    );
  }
  return <SoulForm initial={value} />;
}
