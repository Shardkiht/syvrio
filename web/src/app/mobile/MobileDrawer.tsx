import { memo, useEffect, useLayoutEffect, useState, type ReactNode } from 'react';
import { api } from '../../api/client';
import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import type { SessionInfo } from '../../types';
import { ChatSearchField, ChatSearchPanel, useChatSearch } from '../../features/sessions/ChatSearchPanel';
import { groupSessions } from '../../features/sessions/sessionGroups';
import {
  ArchiveIcon,
  BellIcon,
  CloseIcon,
  CommandsIcon,
  DownloadIcon,
  FileIcon,
  InboxIcon,
  MoreIcon,
  PinIcon,
  PlusIcon,
  SettingsIcon,
} from '../../shared/Icons';
import { MobileBottomSheet } from './MobileBottomSheet';

export interface MobileDrawerProps {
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
}

type ActionSheetState = {
  sessionId: string;
  trigger: HTMLButtonElement;
};

// 工作台浮起卡片：左上柔和底色图标徽章、右上状态位、左下文字标签。
function WorkspaceCard({ testId, label, icon, badge, onClick }: {
  testId: string;
  label: string;
  icon: ReactNode;
  badge?: ReactNode;
  onClick: () => void;
}) {
  return (
    <button type="button" className="m-ws-card" data-testid={testId} onClick={onClick}>
      <span className="m-ws-icon">{icon}</span>
      {badge}
      <span className="m-ws-label">{label}</span>
    </button>
  );
}

// 移动端会话抽屉：顶部搜索与主行动点，主体分工作台卡片与会话分组两大视觉分区。
export const MobileDrawer = memo(function MobileDrawer({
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
}: MobileDrawerProps) {
  const t = useT();
  const search = useChatSearch();
  const { expanded, setDraft, toggle } = search;

  const [actionSheet, setActionSheet] = useState<ActionSheetState | null>(null);
  const [exportingId, setExportingId] = useState<string | null>(null);
  const [exportError, setExportError] = useState<{ id: string; message: string } | null>(null);
  const [retryingSessions, setRetryingSessions] = useState(false);

  const actionSession = actionSheet ? sessions.find(item => item.id === actionSheet.sessionId) ?? null : null;
  const actionTrigger = actionSheet?.trigger ?? null;

  // 抽屉打开时展开搜索框；仅在 open 变化时触发，避免用户主动收起后被再次抢回焦点。
  useEffect(() => {
    if (open) setDraft(current => (current === null ? '' : current));
  }, [open, setDraft]);
  // 打开抽屉时搜索框保持展开，但不自动弹出软键盘，等用户点按输入框后再聚焦。
  useLayoutEffect(() => {
    if (open && expanded) search.input.current?.blur();
  }, [open, expanded, search.input]);
  useEffect(() => {
    if (!open && expanded) toggle();
  }, [open, expanded, toggle]);

  useEffect(() => {
    if (actionSheet && !actionSession) setActionSheet(null);
  }, [actionSheet, actionSession]);
  useEffect(() => {
    if (!open) setActionSheet(null);
  }, [open]);

  async function handleExport(session: SessionInfo) {
    if (exportingId !== null) return;
    setExportingId(session.id);
    setExportError(null);
    try {
      await api.exportSessionMarkdown(session.id);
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

  // 打开全屏页面统一先收起抽屉，避免返回时抽屉仍停留在打开状态。
  function openWorkspacePage(callback: () => void) {
    onClose();
    callback();
  }

  function renderSessionsError() {
    if (!sessionsError) return null;
    return (
      <div className="session-export-error m-drawer-error" role="alert">
        <span>{sessionsError}</span>
        {onRetrySessions && (
          <button type="button" disabled={retryingSessions} onClick={() => void handleRetrySessions()}>
            {retryingSessions ? t('Refreshing…') : t('Retry')}
          </button>
        )}
      </div>
    );
  }

  function renderConversations() {
    return (
      <>
        {exportError && (
          <div className="session-export-error m-drawer-error" role="alert">
            <span>{exportError.message}</span>
            {(() => {
              const target = sessions.find(item => item.id === exportError.id);
              return target ? (
                <button type="button" aria-label={t('Retry')} onClick={() => void handleExport(target)}>
                  {t('Retry')}
                </button>
              ) : null;
            })()}
            <button type="button" aria-label={t('Dismiss')} onClick={() => setExportError(null)}>×</button>
          </div>
        )}
        {exportingId && (
          <div className="m-drawer-status" role="status"
            style={{ padding: 'var(--space-2) var(--space-3)', color: 'var(--muted)', fontSize: 'var(--text-sm)' }}>
            {t('Exporting…')}
          </div>
        )}
        {sessionsLoading && sessions.length === 0 ? (
          <div className="empty m-drawer-empty" role="status">{t('Loading…')}</div>
        ) : sessionsError && sessions.length === 0 ? (
          renderSessionsError()
        ) : (
          <>
            {sessionsError && renderSessionsError()}
            {sessions.length === 0 && <div className="empty m-drawer-empty">{t('No conversations yet')}</div>}
            {groupSessions(sessions).map(group => (
              <section className="session-group m-session-group" key={group.key} aria-label={t(group.label)}>
                <div className="sidebar-section m-session-group-title">{t(group.label)}</div>
                <div className="m-session-card">
                  {group.rows.map(session => {
                    const sheetOpen = actionSheet?.sessionId === session.id;
                    return (
                      <div
                        key={session.id}
                        className={`m-session-row${session.id === currentId ? ' active' : ''}${sheetOpen ? ' is-menu-open' : ''}`}
                      >
                        <button
                          type="button"
                          className="session m-session-main"
                          style={{ position: 'relative' }}
                          data-testid={`session-${session.id}`}
                          aria-current={session.id === currentId ? 'page' : undefined}
                          onClick={() => {
                            setActionSheet(null);
                            onSelect(session.id);
                            onClose();
                          }}
                        >
                          {session.id !== currentId && replyingSessionIds.has(session.id) && (
                            <span
                              className="session-reply-dot m-session-reply-dot"
                              role="img"
                              aria-label={t('Generating a reply')}
                              title={t('Generating a reply')}
                            />
                          )}
                          {session.pinned_at && <PinIcon size={14} filled className="m-session-pin" />}
                          <span className="session-title m-session-title">{previewTitle(session)}</span>
                        </button>
                        <button
                          type="button"
                          className="icon-button m-session-more"
                          style={{ width: 44, height: 44, flex: 'none' }}
                          aria-haspopup="dialog"
                          aria-expanded={sheetOpen}
                          aria-label={t('More actions for {title}', { title: session.title })}
                          data-testid={`session-more-${session.id}`}
                          onClick={event => {
                            const trigger = event.currentTarget;
                            setActionSheet(prev => (
                              prev?.sessionId === session.id ? null : { sessionId: session.id, trigger }
                            ));
                          }}
                        >
                          <MoreIcon size={18} />
                        </button>
                      </div>
                    );
                  })}
                </div>
              </section>
            ))}
            {sessionsHasMore && (
              <div
                className="session-list-more m-drawer-more"
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: 'var(--space-3)',
                  padding: 'var(--space-3)',
                  color: 'var(--muted)',
                  fontSize: 'var(--text-sm)',
                }}
              >
                {loadingMore ? (
                  <span role="status">{t('Loading more…')}</span>
                ) : loadMoreError ? (
                  <>
                    <span role="alert">{loadMoreError}</span>
                    {onLoadMore && <button type="button" onClick={onLoadMore}>{t('Retry')}</button>}
                  </>
                ) : onLoadMore ? (
                  <button type="button" onClick={onLoadMore}>{t('Load more')}</button>
                ) : null}
              </div>
            )}
          </>
        )}
      </>
    );
  }

  return (
    <>
      <div
        className={`m-drawer-scrim${open ? ' is-open' : ''}`}
        aria-hidden="true"
        data-testid="mobile-drawer-scrim"
        onClick={open ? onClose : undefined}
      />
      <aside
        id="session-sidebar"
        className={`m-drawer${open ? ' is-open' : ''}`}
        aria-hidden={!open || undefined}
        data-testid="mobile-drawer"
        ref={node => { node?.toggleAttribute('inert', !open); }}
      >
        <div className="m-drawer-top" data-search-open={search.expanded} onKeyDown={search.onKeyDown}>
          <div className="m-drawer-head">
            <div className="m-drawer-search" style={{ flex: 1, minWidth: 0 }}>
              <ChatSearchField search={search} />
            </div>
            <button
              type="button"
              className="icon-button m-drawer-close"
              style={{ width: 40, height: 40, flex: 'none' }}
              aria-label={t('Close sessions')}
              onClick={onClose}
            >
              <CloseIcon size={20} />
            </button>
          </div>
          <button
            type="button"
            className="new-chat m-drawer-new"
            style={{ height: 46, width: '100%' }}
            onClick={() => {
              onNew();
              onClose();
            }}
          >
            <PlusIcon size={20} className="new-chat-icon" />
            <span className="new-chat-label">{t('New chat')}</span>
          </button>
        </div>

        <div className="m-drawer-scroll">
          {/* 命中正文时把消息 id 一并交给调用方，用于打开会话后定位到那一条；命中后收起抽屉。 */}
          <ChatSearchPanel
            search={search}
            onOpen={hit => {
              if (hit.role === 'title' || !hit.message_id) onSelect(hit.session_id);
              else onSelect(hit.session_id, hit.message_id, search.resultQuery || search.keyword);
              onClose();
            }}
          >
            <section className="m-drawer-section m-drawer-workspace" aria-label={t('Workspace')}>
              <div className="m-drawer-section-label">{t('Workspace')}</div>
              <div className="m-ws-grid">
                {onOpenPending && (
                  <WorkspaceCard
                    testId="sidebar-pending"
                    label={t('Inbox')}
                    icon={<InboxIcon size={20} />}
                    badge={pendingCount > 0 ? (
                      <span className="m-ws-badge sidebar-action-badge" aria-hidden="true">
                        {pendingCount > 99 ? '99+' : pendingCount}
                      </span>
                    ) : undefined}
                    onClick={() => openWorkspacePage(() => onOpenPending())}
                  />
                )}
                {onOpenDocuments && (
                  <WorkspaceCard
                    testId="sidebar-documents"
                    label={t('Documents')}
                    icon={<FileIcon size={20} />}
                    onClick={() => openWorkspacePage(() => onOpenDocuments())}
                  />
                )}
                {onOpenBackground && (
                  <WorkspaceCard
                    testId="sidebar-background"
                    label={t('Background tasks')}
                    icon={<BellIcon size={20} />}
                    badge={backgroundTone === 'attention' ? (
                      <span className="m-ws-alert m-nav-alert is-attention" aria-hidden="true">!</span>
                    ) : backgroundTone ? (
                      <span className={`m-ws-dot sidebar-action-dot is-${backgroundTone}`} aria-hidden="true" />
                    ) : undefined}
                    onClick={() => openWorkspacePage(() => onOpenBackground())}
                  />
                )}
                {onOpenCommands && (
                  <WorkspaceCard
                    testId="sidebar-commands"
                    label={t('Commands')}
                    icon={<CommandsIcon size={20} />}
                    onClick={() => openWorkspacePage(() => onOpenCommands())}
                  />
                )}
                {onOpenSettings && (
                  <WorkspaceCard
                    testId="sidebar-settings"
                    label={t('Settings')}
                    icon={<SettingsIcon size={20} />}
                    onClick={() => openWorkspacePage(() => onOpenSettings())}
                  />
                )}
                <WorkspaceCard
                  testId="sidebar-archive"
                  label={t('Archive')}
                  icon={<ArchiveIcon size={20} />}
                  onClick={() => openWorkspacePage(onOpenArchive)}
                />
              </div>
            </section>

            <section className="m-drawer-section m-drawer-conversations" aria-label={t('Conversations')}>
              <div className="m-drawer-section-label">{t('Conversations')}</div>
              {renderConversations()}
            </section>
          </ChatSearchPanel>
        </div>
      </aside>

      <MobileBottomSheet
        open={actionSession !== null}
        onClose={() => setActionSheet(null)}
        title={actionSession ? previewTitle(actionSession) : ''}
        testId="mobile-session-actions"
      >
        {actionSession && (
          <>
            {onPin && (
              <button
                type="button"
                className={`session-menu-item m-sheet-action${actionSession.pinned_at ? ' is-pinned' : ''}`}
                style={{ minHeight: 48 }}
                aria-pressed={Boolean(actionSession.pinned_at)}
                data-testid={`pin-${actionSession.id}`}
                onClick={() => {
                  setActionSheet(null);
                  onPin?.(actionSession);
                }}
              >
                <PinIcon size={18} filled={Boolean(actionSession.pinned_at)} />
                <span>{actionSession.pinned_at ? t('Unpin') : t('Pin to top')}</span>
              </button>
            )}
            <button
              type="button"
              className="session-menu-item m-sheet-action"
              style={{ minHeight: 48 }}
              disabled={exportingId !== null}
              data-testid={`export-${actionSession.id}`}
              onClick={() => {
                setActionSheet(null);
                void handleExport(actionSession);
              }}
            >
              <DownloadIcon size={18} />
              <span>{exportingId === actionSession.id ? t('Exporting…') : t('Export Markdown')}</span>
            </button>
            <button
              type="button"
              className="session-menu-item m-sheet-action is-danger"
              style={{ minHeight: 48 }}
              data-testid={`archive-${actionSession.id}`}
              onClick={() => {
                if (!actionTrigger) return;
                setActionSheet(null);
                onArchive(actionSession, actionTrigger);
              }}
            >
              <ArchiveIcon size={18} />
              <span>{t('Move to Archive')}</span>
            </button>
          </>
        )}
      </MobileBottomSheet>
    </>
  );
});