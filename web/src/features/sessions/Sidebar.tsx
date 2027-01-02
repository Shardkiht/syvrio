import { memo, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api } from '../../api/client';
import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import type { SessionInfo } from '../../types';
import { ResizableSidebar } from './ResizableSidebar';
import { ChatSearchField, ChatSearchPanel, useChatSearch } from './ChatSearchPanel';
import { groupSessions } from './sessionGroups';
import {
  ArchiveIcon,
  BellIcon,
  CommandsIcon,
  DownloadIcon,
  FileIcon,
  InboxIcon,
  MoreIcon,
  PanelIcon,
  PinIcon,
  PlusIcon,
  SearchIcon,
  SettingsIcon,
} from '../../shared/Icons';

/** 移动端长按会话行呼出拓展菜单的按住时长与允许手指抖动位移。 */
const LONG_PRESS_MS = 450;
const LONG_PRESS_MOVE_PX = 10;

type SessionMenuState = {
  sessionId: string;
  anchorX: number;
  anchorY: number;
  alignEnd: boolean;
  trigger: HTMLButtonElement;
};

// 会话列表在流式回复期间不应随聊天状态重绘：App 传入的回调保持稳定后即可整体跳过。
export const Sidebar = memo(function Sidebar({
  sessions,
  previewTitle,
  replyingSessionIds,
  currentId,
  open,
  onNew,
  onSelect,
  onPin,
  onArchive,
  onOpenArchive,
  onOpenBackground,
  onOpenDocuments,
  onOpenCommands,
  onOpenPending,
  onOpenSettings,
  backgroundTone,
  pendingCount = 0,
  onClose,
  sessionsLoading = false,
  sessionsError = null,
  onRetrySessions,
  sessionsHasMore = false,
  loadingMore = false,
  loadMoreError = null,
  onLoadMore,
}: {
  sessions: SessionInfo[];
  previewTitle: (session: SessionInfo) => string;
  replyingSessionIds: ReadonlySet<string>;
  currentId: string | null;
  open: boolean;
  onNew: () => void;
  onSelect: (sessionId: string, messageId?: string, query?: string) => void;
  onPin?: (session: SessionInfo) => void;
  onArchive: (session: SessionInfo, trigger: HTMLButtonElement) => void;
  onOpenArchive: () => void;
  onOpenBackground?: () => void;
  onOpenDocuments?: () => void;
  onOpenCommands?: () => void;
  onOpenPending?: () => void;
  onOpenSettings?: () => void;
  backgroundTone?: 'running' | 'attention' | 'done';
  pendingCount?: number;
  onClose: () => void;
  sessionsLoading?: boolean;
  sessionsError?: string | null;
  onRetrySessions?: () => void | Promise<unknown>;
  sessionsHasMore?: boolean;
  loadingMore?: boolean;
  loadMoreError?: string | null;
  onLoadMore?: () => void;
}) {
  const t = useT();
  const search = useChatSearch();
  const [exportingId, setExportingId] = useState<string | null>(null);
  const [exportError, setExportError] = useState<{ id: string; message: string } | null>(null);
  const [retryingSessions, setRetryingSessions] = useState(false);
  const [menu, setMenu] = useState<SessionMenuState | null>(null);
  const [menuPos, setMenuPos] = useState<{ left: number; top: number } | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const pressTimer = useRef<number | null>(null);
  const pressOrigin = useRef<{ x: number; y: number } | null>(null);
  const longPressedId = useRef<string | null>(null);
  const longPressReset = useRef<number | null>(null);

  const clearPress = useCallback(() => {
    if (pressTimer.current !== null) {
      window.clearTimeout(pressTimer.current);
      pressTimer.current = null;
    }
    pressOrigin.current = null;
  }, []);

  useEffect(() => () => {
    clearPress();
    if (longPressReset.current !== null) window.clearTimeout(longPressReset.current);
  }, [clearPress]);

  const closeMenu = useCallback(() => {
    setMenu(null);
    setMenuPos(null);
  }, []);

  useEffect(() => {
    if (!open) closeMenu();
  }, [open, closeMenu]);

  const activeMenuSession = menu ? sessions.find(item => item.id === menu.sessionId) ?? null : null;

  useEffect(() => {
    if (menu && !activeMenuSession) closeMenu();
  }, [menu, activeMenuSession, closeMenu]);

  useLayoutEffect(() => {
    if (!menu || !menuRef.current) return;
    const rect = menuRef.current.getBoundingClientRect();
    const pad = 8;
    const rawLeft = menu.alignEnd ? menu.anchorX - rect.width : menu.anchorX;
    const left = Math.min(Math.max(pad, rawLeft), Math.max(pad, window.innerWidth - rect.width - pad));
    const fitsBelow = menu.anchorY + rect.height <= window.innerHeight - pad;
    const rawTop = fitsBelow ? menu.anchorY : menu.anchorY - rect.height - 6;
    const top = Math.min(Math.max(pad, rawTop), Math.max(pad, window.innerHeight - rect.height - pad));
    setMenuPos({ left, top });
  }, [menu]);

  useEffect(() => {
    if (!menu) return;
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (menuRef.current && target && menuRef.current.contains(target)) return;
      if (target instanceof Element && target.closest(`[data-testid="session-more-${menu.sessionId}"]`)) return;
      closeMenu();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        const trigger = menu.trigger;
        closeMenu();
        trigger.focus();
      }
    };
    const onViewportChange = () => closeMenu();
    document.addEventListener('pointerdown', onPointerDown, true);
    window.addEventListener('keydown', onKeyDown, true);
    window.addEventListener('resize', onViewportChange);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true);
      window.removeEventListener('keydown', onKeyDown, true);
      window.removeEventListener('resize', onViewportChange);
    };
  }, [menu, closeMenu]);

  const openMenuAt = useCallback((
    sessionId: string,
    anchorX: number,
    anchorY: number,
    alignEnd: boolean,
    trigger: HTMLButtonElement,
  ) => {
    setMenuPos(null);
    setMenu({ sessionId, anchorX, anchorY, alignEnd, trigger });
  }, []);

  const openMenuFromButton = useCallback((sessionId: string, button: HTMLButtonElement) => {
    if (menu?.sessionId === sessionId) {
      closeMenu();
      return;
    }
    const rect = button.getBoundingClientRect();
    openMenuAt(sessionId, rect.right, rect.bottom + 6, true, button);
  }, [menu, closeMenu, openMenuAt]);

  const openMenuFromRow = useCallback((sessionId: string, row: HTMLElement, x: number, y: number, alignEnd = false) => {
    const trigger = row.querySelector<HTMLButtonElement>(`button[data-testid="session-${sessionId}"]`);
    if (!trigger) return;
    openMenuAt(sessionId, x, y, alignEnd, trigger);
  }, [openMenuAt]);

  const keepComposerFocus = (event: React.MouseEvent) => {
    // 焦点已在输入框时，按下切换/新建按钮不先失焦，避免外圈阴影先淡出再闪回。
    if (event.button === 0 && document.activeElement?.closest('.composer-card')) {
      event.preventDefault();
    }
  };
  async function handleExport(session: SessionInfo) {
    if (exportingId !== null) return;
    setExportingId(session.id);
    setExportError(null);
    try {
      await api.exportSessionMarkdown(session.id, false);
    } catch (error) {
      setExportError({ id: session.id, message: describeError(error) });
    } finally {
      setExportingId(null);
    }
  }
  async function handleRetrySessions() {
    if (!onRetrySessions || retryingSessions) return;
    setRetryingSessions(true);
    try {
      await onRetrySessions();
    } finally {
      setRetryingSessions(false);
    }
  }

  return (
    <>
      <div className="sidebar-scrim" data-open={open} aria-hidden="true"
        onClick={onClose} data-testid="sidebar-scrim" />
      <ResizableSidebar open={open}>
        <div className="sidebar-head" data-search-open={search.expanded} onKeyDown={search.onKeyDown}>
          <div className="sidebar-brand-search">
            <img className="brand-mark" src="/syvrio.svg" alt="Syvrio" width={30} height={30} aria-hidden={search.expanded} />
            <ChatSearchField search={search} />
          </div>
          <button type="button" className="icon-button sidebar-search-toggle" ref={search.trigger}
            aria-label={search.expanded ? t('Close search') : t('Search chats')}
            aria-controls="sidebar-chat-search-field" aria-expanded={search.expanded} onClick={search.toggle}>
            <SearchIcon size={20} />
          </button>
          <button
            type="button"
            className="icon-button sidebar-close"
            onClick={onClose}
            aria-label={t('Close sessions')}
          >
            <PanelIcon size={20} />
          </button>
        </div>

        <button type="button" className="new-chat" onMouseDown={keepComposerFocus} onClick={onNew}>
          <PlusIcon size={24} className="new-chat-icon" />
          <span className="new-chat-label">{t('New chat')}</span>
          <span className="new-chat-hint" aria-hidden="true">/new</span>
        </button>

        {/* 命中的是正文时把消息 id 一并交给调用方，用于打开会话后定位到那一条。 */}
        <ChatSearchPanel search={search} onOpen={hit => (hit.role === 'title' || !hit.message_id
          ? onSelect(hit.session_id)
          : onSelect(hit.session_id, hit.message_id, search.resultQuery || search.keyword))}>
          <div className="session-list" onScroll={menu ? closeMenu : undefined}>
            {exportError && (
              <div className="session-export-error" role="alert">
                <span>{exportError.message}</span>
                {(() => {
                  const target = sessions.find(item => item.id === exportError.id);
                  return target ? (
                    <button type="button" className="icon-button" aria-label={t('Retry')}
                      onClick={() => void handleExport(target)}>{t('Retry')}</button>
                  ) : null;
                })()}
                <button type="button" className="icon-button" aria-label={t('Dismiss')} onClick={() => setExportError(null)}>×</button>
              </div>
            )}
            {exportingId && (
              <div className="session-export-status" role="status"
                style={{ padding: 'var(--space-2) var(--space-3)', color: 'var(--muted)', fontSize: 'var(--text-sm)' }}>
                {t('Exporting…')}
              </div>
            )}
            {sessionsLoading && sessions.length === 0 ? (
              <div className="empty" role="status">{t('Loading…')}</div>
            ) : sessionsError && sessions.length === 0 ? (
              <div className="session-export-error" role="alert">
                <span>{sessionsError}</span>
                {onRetrySessions && (
                  <button type="button" disabled={retryingSessions} onClick={() => void handleRetrySessions()}>
                    {retryingSessions ? t('Refreshing…') : t('Retry')}
                  </button>
                )}
              </div>
            ) : (
              <>
                {sessionsError && (
                  <div className="session-export-error" role="alert">
                    <span>{sessionsError}</span>
                    {onRetrySessions && (
                      <button type="button" disabled={retryingSessions} onClick={() => void handleRetrySessions()}>
                        {retryingSessions ? t('Refreshing…') : t('Retry')}
                      </button>
                    )}
                  </div>
                )}
                {sessions.length === 0 && <div className="empty">{t('No conversations yet')}</div>}
                {groupSessions(sessions).map((group) => (
              <section className="session-group" key={group.key} aria-label={t(group.label)}>
                <div className="sidebar-section">{t(group.label)}</div>
                {group.rows.map((session) => {
                  const menuOpen = menu?.sessionId === session.id;
                  return (
                    <div
                      key={session.id}
                      className={`session-row${session.id === currentId ? ' active' : ''}${menuOpen ? ' is-menu-open' : ''}`}
                      onContextMenu={event => {
                        event.preventDefault();
                        clearPress();
                        if (longPressedId.current === session.id) return;
                        const rect = event.currentTarget.getBoundingClientRect();
                        const hasPointerCoords = event.clientX !== 0 || event.clientY !== 0;
                        openMenuFromRow(
                          session.id,
                          event.currentTarget,
                          hasPointerCoords ? event.clientX : rect.right,
                          hasPointerCoords ? event.clientY + 4 : rect.bottom + 4,
                          !hasPointerCoords,
                        );
                      }}
                    >
                      <button
                        type="button"
                        className="session"
                        onMouseDown={keepComposerFocus}
                        onPointerDown={event => {
                          if (event.pointerType !== 'touch' && event.pointerType !== 'pen') return;
                          clearPress();
                          if (longPressReset.current !== null) {
                            window.clearTimeout(longPressReset.current);
                            longPressReset.current = null;
                          }
                          longPressedId.current = null;
                          const row = event.currentTarget.closest<HTMLElement>('.session-row');
                          if (!row) return;
                          pressOrigin.current = { x: event.clientX, y: event.clientY };
                          pressTimer.current = window.setTimeout(() => {
                            pressTimer.current = null;
                            pressOrigin.current = null;
                            longPressedId.current = session.id;
                            const rect = row.getBoundingClientRect();
                            openMenuFromRow(session.id, row, rect.left + 12, rect.bottom + 6, false);
                            navigator.vibrate?.(10);
                          }, LONG_PRESS_MS);
                        }}
                        onPointerMove={event => {
                          const origin = pressOrigin.current;
                          if (!origin) return;
                          if (Math.hypot(event.clientX - origin.x, event.clientY - origin.y) > LONG_PRESS_MOVE_PX) {
                            clearPress();
                          }
                        }}
                        onPointerUp={() => {
                          clearPress();
                          if (longPressedId.current === session.id) {
                            longPressReset.current = window.setTimeout(() => {
                              longPressReset.current = null;
                              if (longPressedId.current === session.id) longPressedId.current = null;
                            }, 350);
                          }
                        }}
                        onPointerCancel={clearPress}
                        onClick={() => {
                          if (longPressedId.current === session.id) {
                            longPressedId.current = null;
                            return;
                          }
                          closeMenu();
                          onSelect(session.id);
                        }}
                        data-testid={`session-${session.id}`}
                        aria-current={session.id === currentId ? 'page' : undefined}
                      >
                        {session.id !== currentId && replyingSessionIds.has(session.id) && (
                          <span className="session-reply-dot" role="img" aria-label={t('Generating a reply')} title={t('Generating a reply')} />
                        )}
                        <span className="session-title">{previewTitle(session)}</span>
                      </button>
                      <button
                        type="button"
                        className="session-more"
                        aria-haspopup="menu"
                        aria-expanded={menuOpen}
                        aria-label={t('More actions for {title}', { title: session.title })}
                        data-testid={`session-more-${session.id}`}
                        onMouseDown={keepComposerFocus}
                        onClick={event => openMenuFromButton(session.id, event.currentTarget)}
                      >
                        <MoreIcon size={16} />
                      </button>
                    </div>
                  );
                })}
              </section>
                ))}
                {sessionsHasMore && (
                  <div className="session-list-more"
                    style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 'var(--space-3)', padding: 'var(--space-3)', color: 'var(--muted)', fontSize: 'var(--text-sm)' }}>
                    {loadingMore ? (
                      <span role="status">{t('Loading more…')}</span>
                    ) : loadMoreError ? (
                      <>
                        <span>{loadMoreError}</span>
                        {onLoadMore && <button type="button" onClick={onLoadMore}>{t('Retry')}</button>}
                      </>
                    ) : onLoadMore ? (
                      <button type="button" onClick={onLoadMore}>{t('Load more')}</button>
                    ) : null}
                  </div>
                )}
              </>
            )}
          </div>
        </ChatSearchPanel>
        <div className="sidebar-footer">
          {(onOpenBackground || onOpenDocuments || onOpenCommands || onOpenSettings || onOpenPending) && (
            <div className="sidebar-mobile-actions">
              {onOpenBackground && (
                <button
                  type="button"
                  className="archive-link"
                  data-testid="sidebar-background"
                  aria-label={t('Background tasks')}
                  onClick={() => {
                    onClose();
                    onOpenBackground();
                  }}
                >
                  <BellIcon size={16} />
                  <span>{t('Tasks')}</span>
                  {backgroundTone && (
                    <span className={`sidebar-action-dot is-${backgroundTone}`} aria-hidden="true" />
                  )}
                </button>
              )}
              {onOpenDocuments && (
                <button
                  type="button"
                  className="archive-link"
                  data-testid="sidebar-documents"
                  aria-label={t('Documents')}
                  onClick={() => {
                    onClose();
                    onOpenDocuments();
                  }}
                >
                  <FileIcon size={16} />
                  <span>{t('Docs')}</span>
                </button>
              )}
              {onOpenCommands && (
                <button
                  type="button"
                  className="archive-link"
                  data-testid="sidebar-commands"
                  aria-label={t('Commands')}
                  onClick={() => {
                    onClose();
                    onOpenCommands();
                  }}
                >
                  <CommandsIcon size={16} />
                  <span>{t('Commands')}</span>
                </button>
              )}
              {onOpenSettings && (
                <button
                  type="button"
                  className="archive-link"
                  data-testid="sidebar-settings"
                  aria-label={t('Settings')}
                  onClick={() => {
                    onClose();
                    onOpenSettings();
                  }}
                >
                  <SettingsIcon size={16} />
                  <span>{t('Settings')}</span>
                </button>
              )}
              {onOpenPending && (
                <button
                  type="button"
                  className="archive-link"
                  data-testid="sidebar-pending"
                  aria-label={t('Inbox')}
                  onClick={() => {
                    onClose();
                    onOpenPending();
                  }}
                >
                  <InboxIcon size={16} />
                  <span>{t('Inbox')}</span>
                  {pendingCount > 0 && (
                    <span className="sidebar-action-badge" aria-hidden="true">
                      {pendingCount > 99 ? '99+' : pendingCount}
                    </span>
                  )}
                </button>
              )}
            </div>
          )}
          <button type="button" className="archive-link" aria-label={t('Archive')} onClick={onOpenArchive}><ArchiveIcon size={16} /><span>{t('Archive')}</span></button>
        </div>
      </ResizableSidebar>
      {menu && activeMenuSession && (
        <div
          ref={menuRef}
          className="session-menu"
          role="menu"
          aria-label={t('More actions for {title}', { title: activeMenuSession.title })}
          data-testid={`session-menu-${activeMenuSession.id}`}
          style={menuPos ? { left: `${menuPos.left}px`, top: `${menuPos.top}px` } : { left: `${menu.anchorX}px`, top: `${menu.anchorY}px`, visibility: 'hidden' }}
        >
          {onPin && (
            <button
              type="button"
              role="menuitem"
              className={`session-menu-item${activeMenuSession.pinned_at ? ' is-pinned' : ''}`}
              aria-pressed={Boolean(activeMenuSession.pinned_at)}
              data-testid={`pin-${activeMenuSession.id}`}
              onMouseDown={keepComposerFocus}
              onClick={() => {
                const target = activeMenuSession;
                closeMenu();
                onPin(target);
              }}
            >
              <PinIcon size={15} filled={Boolean(activeMenuSession.pinned_at)} />
              <span>{activeMenuSession.pinned_at ? t('Unpin') : t('Pin to top')}</span>
            </button>
          )}
          <button
            type="button"
            role="menuitem"
            className="session-menu-item"
            disabled={exportingId !== null}
            data-testid={`export-${activeMenuSession.id}`}
            onMouseDown={keepComposerFocus}
            onClick={() => {
              const target = activeMenuSession;
              closeMenu();
              void handleExport(target);
            }}
          >
            <DownloadIcon size={15} />
            <span>{exportingId === activeMenuSession.id ? t('Exporting…') : t('Export Markdown')}</span>
          </button>
          <button
            type="button"
            role="menuitem"
            className="session-menu-item is-danger"
            aria-haspopup="dialog"
            data-testid={`archive-${activeMenuSession.id}`}
            onClick={() => {
              const target = activeMenuSession;
              const trigger = menu.trigger;
              closeMenu();
              onArchive(target, trigger);
            }}
          >
            <ArchiveIcon size={15} />
            <span>{t('Move to Archive')}</span>
          </button>
        </div>
      )}
    </>
  );
});
