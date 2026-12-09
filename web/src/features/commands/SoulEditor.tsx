import { useState } from 'react';
import { api } from '../../api/client';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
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
        <div className="soul-actions">
          <span className="confirm-anchor">
            <button type="button" disabled={busy || isDefault} aria-expanded={confirm === 'reset'}
              onClick={() => setConfirm(current => (current === 'reset' ? null : 'reset'))}>
              Reset to default
            </button>
            <ConfirmPopover
              open={confirm === 'reset'}
              onDismiss={() => setConfirm(null)}
              busy={busy}
              placement="top"
              align="start"
              role="group"
              ariaLabel="Confirm reset"
            >
              <p>Reset SOUL.md to the default persona? This will replace the saved file.</p>
              <div className="confirm-popover-actions">
                <button type="button" autoFocus disabled={busy} onClick={() => setConfirm(null)}>Back</button>
                <button type="button" className="is-danger" disabled={busy} onClick={() => void commit('reset')}>
                  {busy ? 'Saving…' : 'Confirm reset'}
                </button>
              </div>
            </ConfirmPopover>
          </span>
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
            <span className="confirm-anchor">
              <button type="button" disabled={busy || !dirty} aria-expanded={confirm === 'save'}
                onClick={() => setConfirm(current => (current === 'save' ? null : 'save'))}>
                Save
              </button>
              <ConfirmPopover
                open={confirm === 'save'}
                onDismiss={() => setConfirm(null)}
                busy={busy}
                placement="top"
                align="end"
                role="group"
                ariaLabel="Confirm save"
              >
                <p>
                  {empty
                    ? 'Save empty SOUL.md? Chat prompts will fall back to the default persona.'
                    : 'Save changes to SOUL.md? Changes take effect on the next turn.'}
                </p>
                <div className="confirm-popover-actions">
                  <button type="button" autoFocus disabled={busy} onClick={() => setConfirm(null)}>Back</button>
                  <button type="button" className="is-primary" disabled={busy} onClick={() => void commit('save')}>
                    {busy ? 'Saving…' : 'Confirm save'}
                  </button>
                </div>
              </ConfirmPopover>
            </span>
          </div>
        </div>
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
