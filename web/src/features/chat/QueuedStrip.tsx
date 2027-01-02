import { useEffect, useRef, useState } from 'react';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { isComposing } from '../../shared/shortcuts';
import { SurfacePresence } from '../../shared/SurfacePresence';

export interface QueuedMessage {
  turnId: number;
  /** 稳定键：乐观排队项与服务器确认项共用同一提交 ID，避免入场动画重播。 */
  clientKey?: string;
  /** 已提交但服务器尚未分配 turnId 的乐观排队项，操作暂时锁定。 */
  pending?: boolean;
  text: string;
  hasAttachments?: boolean;
}

function keyOf(item: QueuedMessage): string {
  return item.clientKey ?? String(item.turnId);
}

interface QueuedStripProps {
  items: QueuedMessage[];
  paused?: boolean;
  busy?: boolean;
  disabled?: boolean;
  onEdit?: (turnId: number, text: string) => Promise<void>;
  onInsert?: (turnId: number) => Promise<void>;
  onRemove?: (turnId: number) => Promise<void>;
  onResume?: () => Promise<void>;
}

/** 输入框上方的排队消息轻量卡片条：支持就地编辑、一键安全边界插队与撤回。 */
export function QueuedStrip({
  items,
  paused = false,
  busy = false,
  disabled = false,
  onEdit,
  onInsert,
  onRemove,
  onResume,
}: QueuedStripProps) {
  const t = useT();
  const [editingId, setEditingId] = useState<number | null>(null);
  const [draft, setDraft] = useState('');
  const [pending, setPending] = useState<{ id: number; action: 'save' | 'insert' | 'remove' } | null>(null);
  const [resuming, setResuming] = useState(false);
  const [error, setError] = useState<{ id: number; message: string } | null>(null);
  const [resumeError, setResumeError] = useState<string | null>(null);
  const [confirmRemoveId, setConfirmRemoveId] = useState<number | null>(null);
  const editorRef = useRef<HTMLTextAreaElement>(null);
  const removeCancelRef = useRef<HTMLButtonElement>(null);
  const removeTriggerRef = useRef<HTMLButtonElement | null>(null);
  // 仅在队列已展开后追加的新项才播放单行撑开动画；0→N 首次展开由外层统一过渡，避免双重挤压。
  const seenIdsRef = useRef<Set<string>>(new Set());
  const wasOpenRef = useRef(false);
  const enteringIds = new Set<string>();
  if (wasOpenRef.current) {
    for (const item of items) {
      const itemKey = keyOf(item);
      if (!seenIdsRef.current.has(itemKey)) enteringIds.add(itemKey);
    }
  }
  useEffect(() => {
    wasOpenRef.current = items.length > 0;
    seenIdsRef.current = new Set(items.map(keyOf));
  }, [items]);

  useEffect(() => {
    if (editingId !== null && !items.some((item) => item.turnId === editingId)) {
      setEditingId(null);
      setDraft('');
    }
  }, [editingId, items]);

  useEffect(() => {
    if (confirmRemoveId !== null && !items.some((item) => item.turnId === confirmRemoveId)) {
      setConfirmRemoveId(null);
    }
  }, [confirmRemoveId, items]);

  useEffect(() => {
    if (!paused || !items.length) setResumeError(null);
  }, [paused, items.length]);

  useEffect(() => {
    if (confirmRemoveId !== null) removeCancelRef.current?.focus({ preventScroll: true });
  }, [confirmRemoveId]);

  const dismissRemoveConfirm = (restoreFocus = false) => {
    setConfirmRemoveId(null);
    if (restoreFocus) removeTriggerRef.current?.focus({ preventScroll: true });
  };

  useEffect(() => {
    if (editingId !== null) {
      const el = editorRef.current;
      if (el) {
        el.focus({ preventScroll: true });
        el.setSelectionRange(el.value.length, el.value.length);
      }
    }
  }, [editingId]);

  const beginEdit = (item: QueuedMessage) => {
    setError(null);
    setResumeError(null);
    setEditingId(item.turnId);
    setDraft(item.text);
  };

  const cancelEdit = () => {
    setEditingId(null);
    setDraft('');
    setError(null);
    setResumeError(null);
  };

  const saveEdit = async (item: QueuedMessage) => {
    const trimmed = draft.trim();
    if (!trimmed || trimmed.startsWith('/')) {
      setError({ id: item.turnId, message: t('Enter non-empty plain text.') });
      return;
    }
    if (trimmed === item.text) {
      cancelEdit();
      return;
    }
    if (!onEdit) return;
    setError(null);
    setResumeError(null);
    setPending({ id: item.turnId, action: 'save' });
    try {
      await onEdit(item.turnId, trimmed);
      setEditingId(null);
      setDraft('');
    } catch (failure) {
      setError({ id: item.turnId, message: describeError(failure) });
    } finally {
      setPending((current) => (current?.id === item.turnId ? null : current));
    }
  };

  const triggerInsert = async (item: QueuedMessage) => {
    if (!onInsert) return;
    setError(null);
    setResumeError(null);
    setPending({ id: item.turnId, action: 'insert' });
    try {
      await onInsert(item.turnId);
      if (editingId === item.turnId) cancelEdit();
    } catch (failure) {
      setError({ id: item.turnId, message: describeError(failure) });
    } finally {
      setPending((current) => (current?.id === item.turnId ? null : current));
    }
  };

  const triggerRemove = async (item: QueuedMessage) => {
    if (!onRemove) return;
    setError(null);
    setResumeError(null);
    setPending({ id: item.turnId, action: 'remove' });
    try {
      await onRemove(item.turnId);
      if (editingId === item.turnId) cancelEdit();
    } catch (failure) {
      setError({ id: item.turnId, message: describeError(failure) });
    } finally {
      setPending((current) => (current?.id === item.turnId ? null : current));
    }
  };

  const triggerResume = async () => {
    if (!onResume || resuming) return;
    setResuming(true);
    setResumeError(null);
    try {
      await onResume();
      setResumeError(null);
    } catch (failure) {
      setResumeError(describeError(failure));
    } finally {
      setResuming(false);
    }
  };

  return (
    <SurfacePresence>
      {items.length > 0 ? (
        <section key="send-queue" className="web-send-queue" aria-label={t('Send queue')}>
          <div className="web-send-queue-clip">
            <div className="web-send-queue-body">
              <div className="web-send-queue-head">
                <span role="status">
                  {paused
                    ? t('{count} queued · paused until you send again', { count: items.length })
                    : t('{count} queued', { count: items.length })}
                </span>
                {paused && !busy && onResume && (
                  <button
                    type="button"
                    className="queued-resume"
                    disabled={disabled || resuming}
                    onClick={() => void triggerResume()}
                  >
                    {resuming ? t('Sending…') : t('Send queued')}
                  </button>
                )}
              </div>
              {resumeError && <div className="queued-error" role="alert">{resumeError}</div>}
              <ol>
                {items.map((item, index) => {
                  const itemKey = keyOf(item);
                  const isEditing = editingId === item.turnId;
                  const itemPending = pending?.id === item.turnId ? pending.action : null;
                  const locked = disabled || resuming || itemPending !== null || Boolean(item.pending);
                  const itemError = error?.id === item.turnId ? error.message : null;
                  const canPromote = (!busy || !item.hasAttachments) && !locked && Boolean(onInsert);
                  const promoteTitle = busy && item.hasAttachments
                    ? t('Queued messages with attachments cannot be inserted mid-turn')
                    : undefined;
                  const promoteLabel = busy
                    ? (itemPending === 'insert' ? t('Inserting…') : t('Insert now'))
                    : (itemPending === 'insert' ? t('Sending…') : t('Send now'));
                  const promoteAria = busy
                    ? t('Insert queued message {index} now', { index: index + 1 })
                    : t('Send queued message {index} now', { index: index + 1 });
                  return (
                    <li
                      key={itemKey}
                      className="queued-slot"
                      data-entering={enteringIds.has(itemKey) ? 'true' : undefined}
                      data-pending={item.pending ? 'true' : undefined}
                      data-testid={`queued-item-${index + 1}`}
                    >
                      <div className="queued-slot-clip">
                        <div className="queued-slot-pad">
                          <div className={`queued-card${isEditing ? ' is-editing' : ''}`}>
                            <span className="queued-index" aria-hidden="true">{index + 1}</span>
                            <div className="queued-body">
                              {isEditing ? (
                                <div className="queued-editor">
                                  <textarea
                                    ref={editorRef}
                                    rows={2}
                                    value={draft}
                                    disabled={locked}
                                    aria-label={t('Edit queued message {index}', { index: index + 1 })}
                                    onChange={(event) => setDraft(event.target.value)}
                                    onKeyDown={(event) => {
                                      if (event.key === 'Escape') {
                                        event.preventDefault();
                                        cancelEdit();
                                      } else if (event.key === 'Enter' && !event.shiftKey && !isComposing(event)) {
                                        event.preventDefault();
                                        void saveEdit(item);
                                      }
                                    }}
                                  />
                                  <div className="queued-editor-actions">
                                    <button type="button" className="queued-save" disabled={locked || !draft.trim()}
                                      onClick={() => void saveEdit(item)}>
                                      {itemPending === 'save' ? t('Saving…') : t('Save')}
                                    </button>
                                    <button type="button" disabled={locked} onClick={cancelEdit}>{t('Cancel')}</button>
                                  </div>
                                </div>
                              ) : (
                                <span className="queued-text">
                                  {item.text || (item.hasAttachments ? t('Attachment') : '')}
                                </span>
                              )}
                              {itemError && <div className="queued-error" role="alert">{itemError}</div>}
                            </div>
                            {!isEditing && (
                              <div className="queued-actions">
                                {onInsert && (
                                  <button
                                    type="button"
                                    className="queued-action queued-insert"
                                    disabled={!canPromote}
                                    title={promoteTitle}
                                    aria-label={promoteAria}
                                    onClick={() => void triggerInsert(item)}
                                  >
                                    {promoteLabel}
                                  </button>
                                )}
                                {onEdit && (
                                  <button
                                    type="button"
                                    className="queued-action"
                                    disabled={locked}
                                    aria-label={t('Edit queued message {index}', { index: index + 1 })}
                                    onClick={() => beginEdit(item)}
                                  >
                                    {t('Edit')}
                                  </button>
                                )}
                                <span className="confirm-anchor">
                                  <button
                                    type="button"
                                    className="queued-action queued-remove"
                                    disabled={locked}
                                    aria-label={t('Remove queued message {index}', { index: index + 1 })}
                                    aria-expanded={confirmRemoveId === item.turnId}
                                    aria-haspopup="dialog"
                                    onClick={(event) => {
                                      removeTriggerRef.current = event.currentTarget;
                                      setConfirmRemoveId((current) => (current === item.turnId ? null : item.turnId));
                                    }}
                                  >
                                    {itemPending === 'remove' ? '…' : '×'}
                                  </button>
                                  <ConfirmPopover
                                    open={confirmRemoveId === item.turnId}
                                    onDismiss={() => dismissRemoveConfirm(true)}
                                    busy={locked}
                                    placement="bottom"
                                    align="end"
                                    ariaLabel={t('Confirm remove queued message')}
                                  >
                                    <p>{t('Remove this queued message? The text will be lost.')}</p>
                                    <div className="confirm-popover-actions">
                                      <button ref={removeCancelRef} type="button" disabled={locked}
                                        onClick={() => dismissRemoveConfirm(true)}>{t('Cancel')}</button>
                                      <button type="button" className="is-danger" disabled={locked} onClick={() => {
                                        setConfirmRemoveId(null);
                                        void triggerRemove(item);
                                      }}>{itemPending === 'remove' ? t('Working…') : t('Remove')}</button>
                                    </div>
                                  </ConfirmPopover>
                                </span>
                              </div>
                            )}
                          </div>
                        </div>
                      </div>
                    </li>
                  );
                })}
              </ol>
            </div>
          </div>
        </section>
      ) : null}
    </SurfacePresence>
  );
}
