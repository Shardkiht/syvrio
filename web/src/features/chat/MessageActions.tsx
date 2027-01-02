import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { attachmentUrl } from '../../api/client';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { useT } from '../../shared/i18n';
import { ImagePreview, isPreviewImage } from './AttachmentImage';
import type { TurnAttemptInfo } from './chat';
import type { EditedDraft, FailedEdit } from './editRecovery';
import { ChevronLeftIcon, ChevronRightIcon, EditIcon, RefreshIcon, UndoIcon } from '../../shared/Icons';

export type MessageActionHandler = (
  sessionId: string, messageId: string, replacement?: EditedDraft,
) => Promise<boolean>;

export type OpenEditor = (sessionId: string, messageId: string) => void;
export type RetryTurnHandler = (sessionId: string, messageId: string) => Promise<boolean>;
export type SwitchTurnAttemptHandler = (
  sessionId: string,
  turnRoot: string,
  attemptId: string,
  mode: 'select' | 'preview',
  archived?: boolean,
) => Promise<boolean>;

export function AttemptSwitcher({
  sessionId,
  attempt,
  canSelect,
  archived = false,
  disabled = false,
  switchingTargetId = null,
  error = null,
  onSwitch,
}: {
  sessionId: string;
  attempt: TurnAttemptInfo;
  canSelect: boolean;
  archived?: boolean;
  disabled?: boolean;
  switchingTargetId?: string | null;
  error?: string | null;
  onSwitch: SwitchTurnAttemptHandler;
}) {
  const t = useT();
  const lastTargetRef = useRef<string | null>(null);
  if (attempt.total <= 1) return null;

  const prevId = attempt.index > 1 ? attempt.ids[attempt.index - 2] : undefined;
  const nextId = attempt.index < attempt.total ? attempt.ids[attempt.index] : undefined;
  const activeId = attempt.ids[attempt.activeIndex - 1];
  const isSwitching = switchingTargetId !== null;
  const mode: 'select' | 'preview' = canSelect ? 'select' : 'preview';
  const retryTargetId = lastTargetRef.current ?? activeId ?? prevId ?? nextId ?? null;

  function trigger(targetId: string) {
    if (disabled || isSwitching) return;
    lastTargetRef.current = targetId;
    void onSwitch(sessionId, attempt.turnRoot, targetId, mode, archived);
  }

  return (
    <div
      className="attempt-switcher"
      data-testid="attempt-switcher"
      role="group"
      aria-label={t('Reply versions')}
      aria-busy={isSwitching || undefined}
    >
      <button
        type="button"
        className="icon-button attempt-nav-btn"
        aria-label={t('Previous version')}
        disabled={disabled || isSwitching || !prevId}
        onClick={() => prevId && trigger(prevId)}
      >
        {isSwitching && switchingTargetId === prevId
          ? <span className="message-draft-spinner attempt-spinner" aria-hidden="true" />
          : <ChevronLeftIcon size={14} />}
      </button>
      <span className="attempt-counter" data-testid="attempt-counter">
        {attempt.index} / {attempt.total}
      </span>
      <button
        type="button"
        className="icon-button attempt-nav-btn"
        aria-label={t('Next version')}
        disabled={disabled || isSwitching || !nextId}
        onClick={() => nextId && trigger(nextId)}
      >
        {isSwitching && switchingTargetId === nextId
          ? <span className="message-draft-spinner attempt-spinner" aria-hidden="true" />
          : <ChevronRightIcon size={14} />}
      </button>
      {!canSelect && attempt.index !== attempt.activeIndex && (
        <span className="attempt-readonly-hint" data-testid="attempt-readonly-hint">
          <span>{t('Historical version (view only)')}</span>
          {activeId && (
            <button
              type="button"
              className="attempt-back-btn"
              disabled={disabled || isSwitching}
              onClick={() => trigger(activeId)}
            >
              {isSwitching && switchingTargetId === activeId && (
                <span className="message-draft-spinner attempt-spinner" aria-hidden="true" />
              )}
              {t('Back to active ({index})', { index: attempt.activeIndex })}
            </button>
          )}
        </span>
      )}
      {error && (
        <span className="attempt-error" role="alert" data-testid="attempt-error">
          <span>{error}</span>
          {retryTargetId && (
            <button
              type="button"
              className="attempt-retry-btn"
              disabled={disabled || isSwitching}
              onClick={() => trigger(retryTargetId)}
            >
              {t('Retry')}
            </button>
          )}
        </span>
      )}
      {isSwitching && <span className="sr-only" role="status">{t('Loading version…')}</span>}
    </div>
  );
}

export function RetryAction({ sessionId, messageId, undoing, onRetry }: {
  sessionId: string;
  messageId: string;
  undoing: boolean;
  onRetry: RetryTurnHandler;
}) {
  const t = useT();
  const [retryPending, setRetryPending] = useState(false);
  const disabled = undoing || retryPending;

  async function retry() {
    setRetryPending(true);
    try {
      await onRetry(sessionId, messageId);
    } finally {
      setRetryPending(false);
    }
  }

  return <>
    <button
      type="button"
      className="icon-button assistant-retry"
      aria-label={t('Retry last turn')}
      disabled={disabled}
      aria-busy={retryPending}
      onClick={() => void retry()}
    >
      {retryPending ? <span className="message-draft-spinner" aria-hidden="true" /> : <RefreshIcon size={16} />}
    </button>
    {retryPending && <div className="sr-only" role="status">{t('Retrying last turn…')}</div>}
  </>;
}

export function MessageActions({ sessionId, messageId, undoing, onAction, onEdit, onAfterAction }: {
  sessionId: string;
  messageId: string;
  undoing: boolean;
  onAction: MessageActionHandler;
  onEdit?: OpenEditor;
  onAfterAction?: () => void;
}) {
  const t = useT();
  const [undoPending, setUndoPending] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const undoButtonRef = useRef<HTMLButtonElement>(null);
  const disabled = undoing || undoPending;

  useEffect(() => {
    if (!confirmOpen) return;
    cancelRef.current?.focus({ preventScroll: true });
  }, [confirmOpen]);

  function dismissConfirm(restoreFocus = false) {
    setConfirmOpen(false);
    if (restoreFocus) undoButtonRef.current?.focus({ preventScroll: true });
  }

  async function undo() {
    setConfirmOpen(false);
    setUndoPending(true);
    try {
      await onAction(sessionId, messageId);
    } finally {
      setUndoPending(false);
      onAfterAction?.();
    }
  }

  return <>
    <div className="message-actions" role="group" aria-label={t('Last message actions')}>
      <button type="button" className="icon-button" aria-label={t('Edit and resend last message')}
        disabled={disabled} onClick={() => {
          setConfirmOpen(false);
          onAfterAction?.();
          onEdit?.(sessionId, messageId);
        }}>
        <EditIcon size={16} />
        <span className="message-action-label" aria-hidden="true">{t('Edit')}</span>
      </button>
      <span className="confirm-anchor">
        <button
          ref={undoButtonRef}
          type="button"
          className="icon-button"
          aria-label={t('Undo last turn')}
          aria-expanded={confirmOpen}
          aria-haspopup="dialog"
          disabled={disabled}
          aria-busy={undoPending}
          onClick={() => setConfirmOpen(open => !open)}
        >
          {undoPending ? <span className="message-draft-spinner" aria-hidden="true" /> : <UndoIcon size={16} />}
          <span className="message-action-label" aria-hidden="true">{undoPending ? t('Undoing…') : t('Undo')}</span>
        </button>
        <ConfirmPopover
          open={confirmOpen}
          onDismiss={() => dismissConfirm(true)}
          busy={disabled}
          placement="bottom"
          align="end"
          ariaLabel={t('Confirm undo last turn')}
        >
          <p>{t('Undo the last turn and restore your message to the input?')}</p>
          <div className="confirm-popover-actions">
            <button ref={cancelRef} type="button" disabled={disabled} onClick={() => dismissConfirm(true)}>{t('Cancel')}</button>
            <button type="button" className="is-danger" disabled={disabled} onClick={() => void undo()}>{t('Undo')}</button>
          </div>
        </ConfirmPopover>
      </span>
    </div>
    {undoPending && <div className="sr-only" role="status">{t('Undoing last turn…')}</div>}
  </>;
}

function DownloadEditFile({ file }: { file: File }) {
  const [url, setUrl] = useState('');
  useEffect(() => {
    const link = URL.createObjectURL(file);
    setUrl(link);
    return () => URL.revokeObjectURL(link);
  }, [file]);
  return <a href={url} download={file.name}>{file.name}</a>;
}

function EditImagePreview({ file, fallbackSrc, fallbackDownload, name, compact }: {
  file?: File;
  fallbackSrc: string;
  fallbackDownload: string;
  name: string;
  compact: boolean;
}) {
  const [blobUrl, setBlobUrl] = useState('');
  useEffect(() => {
    if (!file || typeof URL.createObjectURL !== 'function') {
      setBlobUrl('');
      return;
    }
    const url = URL.createObjectURL(file);
    setBlobUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);
  return (
    <ImagePreview
      draft={compact}
      name={name}
      src={blobUrl || fallbackSrc}
      downloadHref={blobUrl || fallbackDownload}
    />
  );
}

export function RecoveredEdit({ edit, busy, onChange, onRetry, onDiscard }: {
  edit: FailedEdit;
  busy: boolean;
  onChange: (value: FailedEdit['draft']) => void;
  onRetry: () => void;
  onDiscard: () => void;
}) {
  const t = useT();
  const { draft, mode } = edit;
  const composing = mode === 'compose';
  const text = draft.text.trim();
  const [copyStatus, setCopyStatus] = useState<'idle' | 'copied' | 'failed'>('idle');
  useEffect(() => setCopyStatus('idle'), [draft]);
  useEffect(() => {
    if (copyStatus === 'idle') return;
    const timer = window.setTimeout(() => setCopyStatus('idle'), 1500);
    return () => window.clearTimeout(timer);
  }, [copyStatus]);

  async function copyDraft() {
    try {
      await navigator.clipboard.writeText(draft.text);
      setCopyStatus('copied');
    } catch {
      setCopyStatus('failed');
    }
  }
  const inputRef = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const field = inputRef.current;
    if (!composing || !field) return;
    field.focus({ preventScroll: true });
    const end = field.value.length;
    field.setSelectionRange(end, end);
  }, [composing]);
  const input = <textarea ref={inputRef} aria-label={composing ? t('Edit last message') : t('Saved edit text')}
      onKeyDown={event => {
        if (composing && event.key === 'Escape' && !busy && !event.nativeEvent.isComposing) {
          event.stopPropagation();
          onDiscard();
        }
      }}
      readOnly={mode === 'retry'} rows={composing ? 1 : 2} maxLength={100000}
      disabled={busy} value={draft.text} onChange={event => onChange({ ...draft, text: event.target.value })} />;
  return <section className={composing ? 'message-editor-inline' : 'message-editor'}
    aria-label={composing ? t('Edit last message') : t('Saved message edit')}>
    {composing && <div className="bubble bubble-editing">
      {/* 用实际文字撑出气泡大小，透明输入层负责光标、换行与输入法。 */}
      <span className="bubble-edit-measure" aria-hidden="true">{draft.text || '\u00a0'}{draft.text.endsWith('\n') && '\u200b'}</span>
      {input}
    </div>}
    {edit.error && <div role="alert">{t(edit.error)}</div>}
    {edit.warning && <div role="status">{t(edit.warning)}</div>}
    {!composing && input}
    {draft.attachments.length > 0 && (
      <div className="message-editor-attachments">
        {draft.attachments.map((file, index) => {
          const isImage = isPreviewImage(file.media_type);
          const removeButton = mode !== 'retry' && (
            <button type="button" className="attachment-remove" disabled={busy} aria-label={t('Remove {name}', { name: file.name })}
              onClick={() => onChange({ ...draft, attachments: draft.attachments.filter((_, i) => i !== index),
                files: draft.files?.filter((_, i) => i !== index) })}>
              <span aria-hidden="true">×</span>
            </button>
          );
          if (isImage) {
            return (
              <span key={file.id} className="attachment-chip attachment-chip-image" title={file.name}>
                <EditImagePreview
                  file={draft.files?.[index]}
                  name={file.name}
                  compact={!composing}
                  fallbackSrc={attachmentUrl(edit.sessionId, file.message_id, file.id, false, true)}
                  fallbackDownload={attachmentUrl(edit.sessionId, file.message_id, file.id, false)}
                />
                {removeButton}
              </span>
            );
          }
          return (
            <span key={file.id} className="attachment-chip">
              <span className="attachment-chip-name">
                {draft.files?.[index] ? <DownloadEditFile file={draft.files[index]} /> : file.name}
              </span>
              {removeButton}
            </span>
          );
        })}
      </div>
    )}
    <div className="message-editor-buttons">
      <button type="button" disabled={busy} onClick={onDiscard}>{composing ? t('Cancel') : t('Discard edit')}</button>
      {!composing && navigator.clipboard && <button type="button"
        aria-label={copyStatus === 'copied' ? t('Copied') : copyStatus === 'failed' ? t('Copy failed') : t('Copy text')}
        onClick={() => void copyDraft()}>
        {copyStatus === 'copied' ? t('Copied') : copyStatus === 'failed' ? t('Copy failed') : t('Copy text')}
      </button>}
      {copyStatus === 'failed' && <div className="sr-only" role="alert">{t('Copy failed')}</div>}
      {mode !== 'stale' && (
        <button
          type="button"
          className="message-editor-primary"
          disabled={busy || (!text && !draft.attachments.length) || text.startsWith('/')}
          aria-busy={busy}
          onClick={onRetry}
        >
          {busy && <span className="message-draft-spinner" aria-hidden="true" />}
          {composing ? (busy ? t('Resending…') : t('Resend')) : (busy ? t('Retrying…') : t('Retry edit'))}
        </button>
      )}
    </div>
  </section>;
}
