import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type RefObject } from 'react';
import { api } from '../../api/client';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { ChevronDownIcon } from '../../shared/Icons';
import { PanelCloseButton, PanelRefreshButton } from '../../shared/PanelButtons';
import { SurfacePresence } from '../../shared/SurfacePresence';
import { useHeightTransition } from '../../shared/useHeightTransition';
import type {
  MemoryContext,
  SessionMemoryChange,
  SessionMemoryChangeKind,
  SessionMemoryChangesResponse,
  SessionPendingItem,
} from '../../types';
import { CommandDialog } from '../commands/CommandDialog';
import { MemoryDetail } from '../commands/MemoryDetail';
import { MemoryEditor } from '../commands/MemoryEntries';
import './session-memory-drawer.css';

type OpenSource = (
  sessionId: string,
  messageId: string,
  options?: { archived?: boolean; title?: string },
) => void;

const POPOVER_MAX_WIDTH = 420;
const POPOVER_MAX_HEIGHT = 540;
const POPOVER_EDGE_MARGIN = 12;
const POPOVER_OFFSET = 8;

function computePopoverStyle(anchor: HTMLElement | null | undefined): CSSProperties {
  // 结合 visualViewport：软键盘弹出或页面缩放时，可用区域是可视视口而不是布局视口。
  const viewport = typeof window !== 'undefined' ? window.visualViewport : null;
  const vw = viewport?.width ?? (typeof window !== 'undefined' ? window.innerWidth : 1280);
  const vh = viewport?.height ?? (typeof window !== 'undefined' ? window.innerHeight : 800);
  const offsetX = viewport?.offsetLeft ?? 0;
  const offsetY = viewport?.offsetTop ?? 0;
  // 极窄视口下宽度上限直接收紧到可用宽度，不再强制大于视口的固定最小宽。
  const width = Math.min(POPOVER_MAX_WIDTH, Math.max(0, vw - POPOVER_EDGE_MARGIN * 2));
  const rect = anchor?.getBoundingClientRect();
  const hasRect = Boolean(rect && (rect.width > 0 || rect.height > 0));
  // 极矮视口下给浮窗保留的可视高度不超过实际可用高度，不再强制固定最小高。
  const minVisible = Math.min(120, Math.max(0, vh - POPOVER_EDGE_MARGIN * 2));
  const preferredTop = hasRect && rect ? rect.bottom - offsetY + POPOVER_OFFSET : POPOVER_EDGE_MARGIN;
  const relativeTop = Math.max(
    POPOVER_EDGE_MARGIN,
    Math.min(preferredTop, vh - POPOVER_EDGE_MARGIN - minVisible),
  );
  const top = Math.round(offsetY + relativeTop);
  const preferredLeft = hasRect && rect ? rect.left - offsetX : POPOVER_EDGE_MARGIN;
  const left = Math.round(
    offsetX + Math.max(POPOVER_EDGE_MARGIN, Math.min(preferredLeft, vw - width - POPOVER_EDGE_MARGIN)),
  );
  const visibleBottom = offsetY + vh;
  const maxHeight = Math.max(0, Math.min(POPOVER_MAX_HEIGHT, visibleBottom - top - 16));
  const originX = hasRect && rect
    ? Math.round(Math.max(16, Math.min(width - 16, rect.left + rect.width / 2 - left)))
    : 24;
  return { top, left, width, maxHeight, transformOrigin: `${originX}px top` };
}

function formatContextTags(context: MemoryContext | null | undefined): string[] {
  if (!context) return [];
  const tags: string[] = [];
  if (context.valid_from && context.valid_to) tags.push(`${context.valid_from} – ${context.valid_to}`);
  else if (context.valid_from) tags.push(context.valid_from);
  else if (context.valid_to) tags.push(`~ ${context.valid_to}`);
  if (context.event_time && !tags.includes(context.event_time)) tags.push(context.event_time);
  if (context.location) tags.push(context.location);
  const emotion = context.emotion;
  if (emotion) {
    const parts = [emotion.event, emotion.recollection, emotion.unspecified].filter(Boolean);
    if (parts.length) tags.push(parts.join(' / '));
  }
  return tags;
}

function changeKindLabel(kind: SessionMemoryChangeKind, t: (key: string) => string): string {
  switch (kind) {
    case 'added': return t('Added');
    case 'updated': return t('Updated');
    case 'transitioned': return t('Transitioned');
    case 'deprecated': return t('Deprecated');
  }
}

function hasTextSelection(): boolean {
  if (typeof window === 'undefined' || !window.getSelection) return false;
  return Boolean(window.getSelection()?.toString().trim());
}

function handleEditableKeyDown(event: KeyboardEvent<HTMLDivElement>, onActivate: () => void) {
  if (event.key !== 'Enter' && event.key !== ' ') return;
  event.preventDefault();
  onActivate();
}

function PendingRow({
  item,
  editing,
  disabled,
  onStartEdit,
  onCancelEdit,
  onResolved,
}: {
  item: SessionPendingItem;
  editing: boolean;
  disabled: boolean;
  onStartEdit: () => void;
  onCancelEdit: () => void;
  onResolved: () => void;
}) {
  const t = useT();
  const [draft, setDraft] = useState(item.text);
  const [confirmSave, setConfirmSave] = useState(false);
  const [confirmReject, setConfirmReject] = useState(false);
  const [busy, setBusy] = useState<'approve' | 'edit' | 'reject' | null>(null);
  const [error, setError] = useState('');
  const bodyRef = useRef<HTMLDivElement>(null);
  const hadEditingRef = useRef(false);
  if (editing) hadEditingRef.current = true;
  useHeightTransition(bodyRef, editing);
  const tags = formatContextTags(item.context);
  const locked = disabled || busy !== null;

  useEffect(() => {
    if (!editing) {
      setConfirmSave(false);
      setDraft(item.text);
    }
  }, [editing, item.text]);

  function beginEdit() {
    if (locked) return;
    setDraft(item.text);
    setError('');
    setConfirmReject(false);
    onStartEdit();
  }

  async function resolve(action: 'approve' | 'edit' | 'reject') {
    setBusy(action);
    setError('');
    try {
      await api.resolvePending(item.id, action, action === 'edit' ? draft.trim() : undefined);
      setConfirmSave(false);
      setConfirmReject(false);
      onResolved();
    } catch (cause) {
      setError(describeError(cause));
      setConfirmSave(false);
      setConfirmReject(false);
    } finally {
      setBusy(null);
    }
  }

  return (
    <li className="sm-row sm-row-pending" data-testid={`session-pending-${item.id}`}>
      <div className="sm-row-head">
        <div className="sm-row-meta">
          <span className="sm-dot sm-dot-pending" aria-hidden="true" />
          <span className="sm-kind-text sm-kind-pending">{t('Pending review')}</span>
          <span className="sm-sep" aria-hidden="true">·</span>
          <span className="sm-topic">{item.topic}</span>
          {tags.map((tag, idx) => (
            <span key={idx} className="sm-meta-extra">
              <span className="sm-sep" aria-hidden="true">·</span>
              {tag}
            </span>
          ))}
        </div>
      </div>

      <div ref={bodyRef} className="sm-row-body">
        {editing ? (
          <div
            className="sm-pending-editor sm-swap-enter"
            onKeyDown={event => {
              if (event.key !== 'Escape') return;
              event.preventDefault();
              event.stopPropagation();
              if (locked) return;
              if (confirmSave) setConfirmSave(false);
              else {
                setDraft(item.text);
                onCancelEdit();
              }
            }}
          >
            <textarea
              autoFocus
              rows={3}
              value={draft}
              readOnly={confirmSave}
              aria-label={t('Memory text')}
              onChange={event => setDraft(event.target.value)}
            />
            {error && <p className="sm-row-error" role="alert">{error}</p>}
            <div className="sm-pending-actions">
              <button
                type="button"
                className="btn-sm"
                disabled={locked}
                onClick={() => {
                  setDraft(item.text);
                  setConfirmSave(false);
                  setError('');
                  onCancelEdit();
                }}
              >
                {t('Cancel')}
              </button>
              <span className="confirm-anchor">
                <button
                  type="button"
                  className="btn-sm is-primary"
                  disabled={locked || !draft.trim()}
                  aria-expanded={confirmSave}
                  onClick={() => setConfirmSave(open => !open)}
                >
                  {t('Save')}
                </button>
                <ConfirmPopover
                  open={confirmSave}
                  onDismiss={() => setConfirmSave(false)}
                  busy={busy === 'edit'}
                  placement="bottom"
                  align="end"
                  role="group"
                  ariaLabel={t('Confirm save')}
                >
                  <p>{t('Save this edited pending memory?')}</p>
                  <div className="confirm-popover-actions">
                    <button type="button" autoFocus disabled={locked} onClick={() => setConfirmSave(false)}>
                      {t('Back')}
                    </button>
                    <button type="button" className="is-primary" disabled={locked} onClick={() => void resolve('edit')}>
                      {busy === 'edit' ? t('Saving…') : t('Confirm save')}
                    </button>
                  </div>
                </ConfirmPopover>
              </span>
            </div>
          </div>
        ) : (
          <div className={`sm-row-view${hadEditingRef.current ? ' sm-swap-return' : ''}`}>
            {locked ? (
              <p className="sm-row-text">{item.text}</p>
            ) : (
              <div
                role="button"
                tabIndex={0}
                className="sm-row-editable"
                aria-label={t('Edit')}
                onClick={() => {
                  if (!hasTextSelection()) beginEdit();
                }}
                onKeyDown={event => handleEditableKeyDown(event, beginEdit)}
              >
                <p className="sm-row-text">{item.text}</p>
              </div>
            )}
            {item.question && <p className="sm-row-question">{item.question}</p>}
            {error && <p className="sm-row-error" role="alert">{error}</p>}
            <div className="sm-pending-actions">
              {/* 首次通过待审候选属于新增记忆，按规范只需单次点击。 */}
              <button
                type="button"
                className="btn-sm is-primary"
                disabled={locked}
                onClick={() => void resolve('approve')}
              >
                {busy === 'approve' ? t('Approving…') : t('Approve')}
              </button>
              <span className="confirm-anchor">
                <button
                  type="button"
                  className="btn-sm"
                  disabled={locked}
                  aria-expanded={confirmReject}
                  onClick={() => setConfirmReject(open => !open)}
                >
                  {t('Reject')}
                </button>
                <ConfirmPopover
                  open={confirmReject}
                  onDismiss={() => setConfirmReject(false)}
                  busy={busy === 'reject'}
                  placement="bottom"
                  align="end"
                  role="group"
                  ariaLabel={t('Confirm reject')}
                >
                  <p>{t('Reject this pending memory?')}</p>
                  <div className="confirm-popover-actions">
                    <button type="button" autoFocus disabled={locked} onClick={() => setConfirmReject(false)}>
                      {t('Back')}
                    </button>
                    <button type="button" className="is-danger" disabled={locked} onClick={() => void resolve('reject')}>
                      {busy === 'reject' ? t('Rejecting…') : t('Confirm reject')}
                    </button>
                  </div>
                </ConfirmPopover>
              </span>
            </div>
          </div>
        )}
      </div>
    </li>
  );
}

function MemoryChangeRow({
  item,
  topics,
  editing,
  detailOpen,
  anyEditing,
  onStartEdit,
  onCancelEdit,
  onSaved,
  onToggleDetail,
  onOpenSource,
}: {
  item: SessionMemoryChange;
  topics: SessionMemoryChangesResponse['topics'];
  editing: boolean;
  detailOpen: boolean;
  anyEditing: boolean;
  onStartEdit: () => void;
  onCancelEdit: (refresh: boolean) => void;
  onSaved: () => void;
  onToggleDetail: () => void;
  onOpenSource?: OpenSource;
}) {
  const t = useT();
  const bodyRef = useRef<HTMLDivElement>(null);
  const hadEditingRef = useRef(false);
  if (editing) hadEditingRef.current = true;
  useHeightTransition(bodyRef, editing);
  const deprecated = item.status === 'deprecated';
  const tags = formatContextTags(item.context);
  const prevTags = formatContextTags(item.previous?.context);
  const hasDiff = Boolean(
    item.previous
    && (item.change_kind === 'updated' || item.change_kind === 'transitioned')
    && (
      item.previous.text !== item.text
      || item.previous.topic !== item.topic
      || prevTags.join('|') !== tags.join('|')
    ),
  );
  const detailDomId = `sm-detail-${encodeURIComponent(item.id)}`;
  const canEdit = !deprecated && !anyEditing;
  const content = hasDiff && item.previous ? (
    <div className="sm-diff">
      <div className="sm-diff-row sm-diff-before">
        <span className="sm-diff-label">{t('Before')}</span>
        <p className="sm-row-text">{item.previous.text}</p>
      </div>
      <div className="sm-diff-row sm-diff-after">
        <span className="sm-diff-label">{t('After')}</span>
        <p className="sm-row-text">{item.text}</p>
      </div>
    </div>
  ) : (
    <p className="sm-row-text">{item.text}</p>
  );

  return (
    <li className={`sm-row${deprecated ? ' is-deprecated' : ''}`} data-testid={`session-memory-${item.id}`}>
      <div className="sm-row-head">
        <div className="sm-row-meta">
          <span className={`sm-dot sm-dot-${item.change_kind}`} aria-hidden="true" />
          <span className={`sm-kind-text sm-kind-${item.change_kind}`}>
            {changeKindLabel(item.change_kind, t)}
          </span>
          <span className="sm-sep" aria-hidden="true">·</span>
          <span className="sm-topic">{item.topic_title || item.topic}</span>
          {tags.map((tag, idx) => (
            <span key={idx} className="sm-meta-extra">
              <span className="sm-sep" aria-hidden="true">·</span>
              {tag}
            </span>
          ))}
        </div>

        <div className={`sm-row-actions${editing ? ' is-hidden' : ''}`} aria-hidden={editing || undefined}>
          <button
            type="button"
            className={`sm-icon-btn sm-detail-toggle${detailOpen ? ' is-open' : ''}`}
            aria-label={t('Details')}
            tabIndex={editing ? -1 : undefined}
            disabled={anyEditing || editing}
            aria-expanded={detailOpen}
            aria-controls={detailOpen ? detailDomId : undefined}
            onClick={onToggleDetail}
          >
            <ChevronDownIcon size={16} />
          </button>
        </div>
      </div>

      <div ref={bodyRef} className="sm-row-body">
        {editing ? (
          <div className="sm-swap-enter">
            <MemoryEditor
              entry={item}
              topic={item.topic}
              topics={topics}
              confirmAlign="end"
              onCancel={onCancelEdit}
              onSaved={onSaved}
            />
          </div>
        ) : (
          <div className={`sm-row-view${hadEditingRef.current ? ' sm-swap-return' : ''}`}>
            {canEdit ? (
              <div
                role="button"
                tabIndex={0}
                className="sm-row-editable"
                aria-label={t('Edit')}
                onClick={() => {
                  if (!hasTextSelection()) onStartEdit();
                }}
                onKeyDown={event => handleEditableKeyDown(event, onStartEdit)}
              >
                {content}
              </div>
            ) : (
              content
            )}

            <SurfacePresence>
              {detailOpen ? (
                <div key="detail" className="sm-detail-collapse">
                  <div className="sm-detail-collapse-clip">
                    <MemoryDetail
                      key={item.id}
                      id={item.id}
                      domId={detailDomId}
                      onDeprecated={onSaved}
                      onOpenSource={onOpenSource}
                    />
                  </div>
                </div>
              ) : null}
            </SurfacePresence>
          </div>
        )}
      </div>
    </li>
  );
}

export function SessionMemoryDrawer({
  sessionId,
  anchorRef,
  initialData,
  onClose,
  onChanged,
  onOpenSource,
}: {
  sessionId: string;
  anchorRef?: RefObject<HTMLElement | null>;
  initialData: SessionMemoryChangesResponse | null;
  onClose: () => void;
  onChanged: (next?: SessionMemoryChangesResponse) => void;
  onOpenSource?: OpenSource;
}) {
  const t = useT();
  const [data, setData] = useState<SessionMemoryChangesResponse | null>(
    initialData && initialData.session_id === sessionId ? initialData : null,
  );
  const [popoverStyle, setPopoverStyle] = useState<CSSProperties>(() => computePopoverStyle(anchorRef?.current));
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [detailId, setDetailId] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const onChangedRef = useRef(onChanged);
  onChangedRef.current = onChanged;

  useLayoutEffect(() => {
    const updatePosition = () => setPopoverStyle(computePopoverStyle(anchorRef?.current));
    updatePosition();
    const viewport = window.visualViewport;
    window.addEventListener('resize', updatePosition);
    viewport?.addEventListener('resize', updatePosition);
    viewport?.addEventListener('scroll', updatePosition);
    return () => {
      window.removeEventListener('resize', updatePosition);
      viewport?.removeEventListener('resize', updatePosition);
      viewport?.removeEventListener('scroll', updatePosition);
    };
  }, [anchorRef, sessionId]);

  useEffect(() => {
    setEditingKey(null);
    setDetailId(null);
    setError('');
    setData(prev => (prev && prev.session_id === sessionId ? prev : null));
  }, [sessionId]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    api.sessionMemories(sessionId, true, controller.signal)
      .then(result => {
        if (controller.signal.aborted) return;
        setData(result);
        setEditingKey(current => {
          if (!current) return current;
          if (current.startsWith('pending:')) {
            const id = current.slice('pending:'.length);
            return result.pending.some(item => item.id === id) ? current : null;
          }
          if (current.startsWith('memory:')) {
            const id = current.slice('memory:'.length);
            return result.memories.some(item => item.id === id) ? current : null;
          }
          return null;
        });
        onChangedRef.current(result);
      })
      .catch(cause => {
        if (controller.signal.aborted) return;
        setError(describeError(cause));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [sessionId, version]);

  const reload = useCallback(() => {
    setEditingKey(null);
    setDetailId(null);
    setVersion(v => v + 1);
  }, []);

  const handleRefresh = () => {
    setVersion(v => v + 1);
  };

  const memories = data?.memories ?? [];
  const pending = data?.pending ?? [];
  const total = data?.total ?? 0;
  const showSectionHeads = pending.length > 0 && memories.length > 0;

  return (
    <CommandDialog
      title={t('Session memories')}
      className="command-panel session-memory-popover"
      style={popoverStyle}
      overlayClass="floating-popover-overlay"
      testId="session-memory-drawer"
      onClose={onClose}
    >
      <header className="sm-drawer-header">
        <div className="sm-drawer-title">
          <h2 className="confirm-title">{t('Session memories')}</h2>
          {total > 0 && <span className="sm-drawer-count">{total}</span>}
        </div>
        <div className="sm-drawer-actions">
          <PanelRefreshButton
            aria-label={t('Refresh session memories')}
            refreshing={loading}
            resetKey={sessionId}
            disabled={loading}
            onClick={handleRefresh}
          />
          <PanelCloseButton aria-label={t('Close session memories')} onClick={onClose} />
        </div>
      </header>

      <div className="sm-drawer-body">
        {error && (
          <div className="sm-drawer-alert" role="alert">
            <span>{error}</span>
            <button type="button" className="btn-sm" onClick={handleRefresh}>{t('Retry')}</button>
          </div>
        )}

        {loading && !data ? (
          <p className="sm-drawer-empty" role="status">{t('Loading…')}</p>
        ) : !error && pending.length === 0 && memories.length === 0 ? (
          <p className="sm-drawer-empty">{t('No memory changes in this conversation yet.')}</p>
        ) : (
          <>
            {pending.length > 0 && (
              <section className="sm-section" aria-label={t('Pending review')}>
                {showSectionHeads && (
                  <div className="sm-section-head">
                    <h3>{t('Pending review')}</h3>
                    <span className="sm-section-count">{pending.length}</span>
                  </div>
                )}
                <ul className="sm-row-list">
                  {pending.map(item => {
                    const rowKey = `pending:${item.id}`;
                    return (
                      <PendingRow
                        key={item.id}
                        item={item}
                        editing={editingKey === rowKey}
                        disabled={editingKey !== null && editingKey !== rowKey}
                        onStartEdit={() => {
                          setDetailId(null);
                          setEditingKey(rowKey);
                        }}
                        onCancelEdit={() => setEditingKey(null)}
                        onResolved={reload}
                      />
                    );
                  })}
                </ul>
              </section>
            )}

            {memories.length > 0 && (
              <section className="sm-section" aria-label={t('Memory changes')}>
                {showSectionHeads && (
                  <div className="sm-section-head">
                    <h3>{t('Memory changes')}</h3>
                    <span className="sm-section-count">{memories.length}</span>
                  </div>
                )}
                <ul className="sm-row-list">
                  {memories.map(item => {
                    const rowKey = `memory:${item.id}`;
                    return (
                      <MemoryChangeRow
                        key={item.id}
                        item={item}
                        topics={data?.topics}
                        editing={editingKey === rowKey}
                        detailOpen={detailId === item.id}
                        anyEditing={editingKey !== null && editingKey !== rowKey}
                        onStartEdit={() => {
                          setDetailId(null);
                          setEditingKey(rowKey);
                        }}
                        onCancelEdit={refresh => {
                          setEditingKey(null);
                          if (refresh) setVersion(v => v + 1);
                        }}
                        onSaved={reload}
                        onToggleDetail={() => setDetailId(current => (current === item.id ? null : item.id))}
                        onOpenSource={onOpenSource}
                      />
                    );
                  })}
                </ul>
              </section>
            )}
          </>
        )}
      </div>
    </CommandDialog>
  );
}
