import { useState } from 'react';
import { api } from '../../api/client';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { describeError } from '../../shared/errors';
import { Markdown } from '../../shared/Markdown';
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
  const [editing, setEditing] = useState(false);
  const [confirm, setConfirm] = useState<ConfirmAction>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  const dirty = draft !== saved.text;
  const isDefault = draft === saved.default_text && saved.text === saved.default_text;
  const tokens = dirty ? estimateTokens(draft) : saved.tokens;
  const truncated = dirty ? tokens > saved.max_tokens : saved.truncated;
  const empty = !(editing ? draft : saved.text).trim();

  function startEditing() {
    setDraft(saved.text);
    setEditing(true);
    setConfirm(null);
    setNotice('');
    setError('');
  }

  function cancelEditing() {
    setDraft(saved.text);
    setEditing(false);
    setConfirm(null);
    setError('');
  }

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
      setEditing(false);
      setNotice(
        action === 'reset'
          ? 'Soul reset to default. Changes take effect on the next turn.'
          : 'Soul saved. Changes take effect on the next turn.',
      );
    } catch (err) {
      setError(describeError(err));
      setConfirm(null);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="topics-scroll topics-reader-body" role="region" aria-label="Soul editor">
      <div className="memory-editor soul-editor">
        <div className="soul-meta">
          <div className="soul-meta-info">
            <span className={truncated ? 'soul-tokens soul-tokens-over' : 'soul-tokens'}>
              {dirty ? `~${tokens}` : tokens} / {saved.max_tokens} tokens
            </span>
            {!saved.exists && !dirty && <span className="soul-hint">Not created yet (using default persona)</span>}
          </div>
          {!editing && (
            <button type="button" className="soul-edit-button" disabled={busy} onClick={startEditing}>
              Edit
            </button>
          )}
        </div>
        {truncated && (
          <p className="soul-warning" role="status">
            Exceeds {saved.max_tokens} tokens; extra content will be truncated in chat prompts.
          </p>
        )}
        {empty && (
          <p className="soul-hint">Empty content falls back to the default persona.</p>
        )}
        {editing ? (
          <label>
            <span>Persona instructions (Soul)</span>
            <textarea
              aria-label="Soul content"
              rows={14}
              autoFocus
              value={draft}
              readOnly={confirm !== null || busy}
              onChange={(event) => {
                setDraft(event.target.value);
                setNotice('');
                setError('');
              }}
            />
          </label>
        ) : (
          <article
            className={empty ? 'result-article soul-preview soul-preview-default' : 'result-article soul-preview'}
            aria-label="Soul preview"
          >
            <Markdown text={empty ? saved.default_text : saved.text} reading />
          </article>
        )}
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
              <p>Reset Soul to the default persona? This will replace the saved persona.</p>
              <div className="confirm-popover-actions">
                <button type="button" autoFocus disabled={busy} onClick={() => setConfirm(null)}>Back</button>
                <button type="button" className="is-danger" disabled={busy} onClick={() => void commit('reset')}>
                  {busy ? 'Saving…' : 'Confirm reset'}
                </button>
              </div>
            </ConfirmPopover>
          </span>
          {editing && (
            <div className="soul-actions-right">
              <button type="button" disabled={busy} onClick={cancelEditing}>
                Cancel
              </button>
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
                      ? 'Save empty Soul? Chat prompts will fall back to the default persona.'
                      : 'Save changes to Soul? Changes take effect on the next turn.'}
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
          )}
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
          <p role="alert">Couldn’t load Soul. {error}</p>
          <button type="button" onClick={retry}>Retry</button>
        </div>
      </div>
    );
  }
  if (!value) {
    return (
      <div className="topics-scroll topics-reader-body">
        <p className="topics-notice" role="status">Loading Soul…</p>
      </div>
    );
  }
  return <SoulForm initial={value} />;
}
