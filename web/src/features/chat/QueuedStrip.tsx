import { useEffect, useRef, useState } from 'react';
import { describeError } from '../../shared/errors';
import { SurfacePresence } from '../../shared/SurfacePresence';

export interface QueuedMessage {
  turnId: number;
  text: string;
  hasAttachments?: boolean;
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
  const [editingId, setEditingId] = useState<number | null>(null);
  const [draft, setDraft] = useState('');
  const [pending, setPending] = useState<{ id: number; action: 'save' | 'insert' | 'remove' } | null>(null);
  const [resuming, setResuming] = useState(false);
  const [error, setError] = useState<{ id: number; message: string } | null>(null);
  const editorRef = useRef<HTMLTextAreaElement>(null);
  // 仅在队列已展开后追加的新项才播放单行撑开动画；0→N 首次展开由外层统一过渡，避免双重挤压。
  const seenIdsRef = useRef<Set<number>>(new Set());
  const wasOpenRef = useRef(false);
  const enteringIds = new Set<number>();
  if (wasOpenRef.current) {
    for (const item of items) {
      if (!seenIdsRef.current.has(item.turnId)) enteringIds.add(item.turnId);
    }
  }
  useEffect(() => {
    wasOpenRef.current = items.length > 0;
    seenIdsRef.current = new Set(items.map((item) => item.turnId));
  }, [items]);

  useEffect(() => {
    if (editingId !== null && !items.some((item) => item.turnId === editingId)) {
      setEditingId(null);
      setDraft('');
    }
  }, [editingId, items]);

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
    setEditingId(item.turnId);
    setDraft(item.text);
  };

  const cancelEdit = () => {
    setEditingId(null);
    setDraft('');
    setError(null);
  };

  const saveEdit = async (item: QueuedMessage) => {
    const trimmed = draft.trim();
    if (!trimmed || trimmed.startsWith('/')) {
      setError({ id: item.turnId, message: 'Enter non-empty plain text.' });
      return;
    }
    if (trimmed === item.text) {
      cancelEdit();
      return;
    }
    if (!onEdit) return;
    setError(null);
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
    try {
      await onResume();
    } finally {
      setResuming(false);
    }
  };

  return (
    <SurfacePresence>
      {items.length > 0 ? (
        <section key="send-queue" className="web-send-queue" aria-label="Send queue">
          <div className="web-send-queue-clip">
            <div className="web-send-queue-body">
              <div className="web-send-queue-head">
                <span role="status">
                  {items.length} queued{paused ? ' · paused until you send again' : ''}
                </span>
                {paused && !busy && onResume && (
                  <button
                    type="button"
                    className="queued-resume"
                    disabled={disabled || resuming}
                    onClick={() => void triggerResume()}
                  >
                    {resuming ? 'Sending…' : 'Send queued'}
                  </button>
                )}
              </div>
              <ol>
                {items.map((item, index) => {
                  const isEditing = editingId === item.turnId;
                  const itemPending = pending?.id === item.turnId ? pending.action : null;
                  const locked = disabled || resuming || itemPending !== null;
                  const itemError = error?.id === item.turnId ? error.message : null;
                  const canPromote = (!busy || !item.hasAttachments) && !locked && Boolean(onInsert);
                  const promoteTitle = busy
                    ? (item.hasAttachments
                      ? 'Queued messages with attachments cannot be inserted mid-turn'
                      : 'Insert at the next safe boundary (like Ctrl+Enter)')
                    : 'Send this queued message now';
                  const promoteLabel = busy
                    ? (itemPending === 'insert' ? 'Inserting…' : 'Insert now')
                    : (itemPending === 'insert' ? 'Sending…' : 'Send now');
                  const promoteAria = busy
                    ? `Insert queued message ${index + 1} now`
                    : `Send queued message ${index + 1} now`;
                  return (
                    <li
                      key={item.turnId}
                      className="queued-slot"
                      data-entering={enteringIds.has(item.turnId) ? 'true' : undefined}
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
                                    aria-label={`Edit queued message ${index + 1}`}
                                    onChange={(event) => setDraft(event.target.value)}
                                    onKeyDown={(event) => {
                                      if (event.key === 'Escape') {
                                        event.preventDefault();
                                        cancelEdit();
                                      } else if (event.key === 'Enter' && !event.shiftKey) {
                                        event.preventDefault();
                                        void saveEdit(item);
                                      }
                                    }}
                                  />
                                  <div className="queued-editor-actions">
                                    <button type="button" className="queued-save" disabled={locked || !draft.trim()}
                                      onClick={() => void saveEdit(item)}>
                                      {itemPending === 'save' ? 'Saving…' : 'Save'}
                                    </button>
                                    <button type="button" disabled={locked} onClick={cancelEdit}>Cancel</button>
                                  </div>
                                </div>
                              ) : (
                                <span className="queued-text" title={item.text || (item.hasAttachments ? 'Attachment' : '')}>
                                  {item.text || (item.hasAttachments ? 'Attachment' : '')}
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
                                    aria-label={`Edit queued message ${index + 1}`}
                                    onClick={() => beginEdit(item)}
                                  >
                                    Edit
                                  </button>
                                )}
                                <button
                                  type="button"
                                  className="queued-action queued-remove"
                                  disabled={locked}
                                  aria-label={`Remove queued message ${index + 1}`}
                                  title="Remove from queue"
                                  onClick={() => void triggerRemove(item)}
                                >
                                  {itemPending === 'remove' ? '…' : '×'}
                                </button>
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
