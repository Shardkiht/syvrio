import { memo, useState } from 'react';
import { api } from '../../api/client';
import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import type { SessionInfo } from '../../types';
import { ResizableSidebar } from './ResizableSidebar';
import { ChatSearchField, ChatSearchPanel, useChatSearch } from './ChatSearchPanel';
import { groupSessions } from './sessionGroups';
import { ArchiveIcon, BellIcon, CommandsIcon, DownloadIcon, FileIcon, InboxIcon, PanelIcon, PinIcon, PlusIcon, SearchIcon, SettingsIcon } from '../../shared/Icons';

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
}) {
  const t = useT();
  const search = useChatSearch();
  const [exportingId, setExportingId] = useState<string | null>(null);
  const [exportError, setExportError] = useState('');
  const keepComposerFocus = (event: React.MouseEvent) => {
    // 焦点已在输入框时，按下切换/新建按钮不先失焦，避免外圈阴影先淡出再闪回。
    if (event.button === 0 && document.activeElement?.closest('.composer-card')) {
      event.preventDefault();
    }
  };
  async function handleExport(session: SessionInfo) {
    if (exportingId !== null) return;
    setExportingId(session.id);
    setExportError('');
    try {
      await api.exportSessionMarkdown(session.id, false);
    } catch (error) {
      setExportError(describeError(error));
    } finally {
      setExportingId(null);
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
            aria-label={t('Search chats')} title={search.expanded ? t('Close search') : t('Search chats')}
            aria-controls="sidebar-chat-search-field" aria-expanded={search.expanded} onClick={search.toggle}>
            <SearchIcon size={20} />
          </button>
          <button
            type="button"
            className="icon-button sidebar-close"
            onClick={onClose}
            aria-label={t('Close sessions')}
            title={t('Hide sidebar (Ctrl+B)')}
          >
            <PanelIcon size={20} />
          </button>
        </div>

        <button type="button" className="new-chat" onMouseDown={keepComposerFocus} onClick={onNew} title={t('New chat (Alt+N)')}>
          <PlusIcon size={24} className="new-chat-icon" />
          <span className="new-chat-label">{t('New chat')}</span>
          <span className="new-chat-hint" aria-hidden="true">/new</span>
        </button>

        {/* 命中的是正文时把消息 id 一并交给调用方，用于打开会话后定位到那一条。 */}
        <ChatSearchPanel search={search} onOpen={hit => (hit.role === 'title' || !hit.message_id
          ? onSelect(hit.session_id)
          : onSelect(hit.session_id, hit.message_id, search.resultQuery || search.keyword))}>
          <div className="session-list">
            {exportError && (
              <div className="session-export-error" role="alert">
                <span>{exportError}</span>
                <button type="button" className="icon-button" aria-label={t('Dismiss')} onClick={() => setExportError('')}>×</button>
              </div>
            )}
            {sessions.length === 0 && <div className="empty">{t('No conversations yet')}</div>}
            {groupSessions(sessions).map((group) => (
              <section className="session-group" key={group.key} aria-label={t(group.label)}>
                <div className="sidebar-section">{t(group.label)}</div>
                {group.rows.map((session) => (
                  <div
                    key={session.id}
                    className={`session-row${session.id === currentId ? ' active' : ''}`}
                  >
                    <button
                      type="button"
                      className="session"
                      onMouseDown={keepComposerFocus}
                      onClick={() => onSelect(session.id)}
                      data-testid={`session-${session.id}`}
                      aria-current={session.id === currentId ? 'page' : undefined}
                      title={t('{title} · {count} messages', { title: previewTitle(session), count: session.messages })}
                    >
                      {session.id !== currentId && replyingSessionIds.has(session.id) && (
                        <span className="session-reply-dot" role="img" aria-label={t('Generating a reply')} title={t('Generating a reply')} />
                      )}
                      <span className="session-title">{previewTitle(session)}</span>
                    </button>
                    <div className="session-actions">
                      {onPin && (
                        <button
                          type="button"
                          className={`session-pin${session.pinned_at ? ' is-pinned' : ''}`}
                          onMouseDown={keepComposerFocus}
                          onClick={() => onPin(session)}
                          aria-label={session.pinned_at ? t('Unpin {title}', { title: session.title }) : t('Pin {title}', { title: session.title })}
                          aria-pressed={Boolean(session.pinned_at)}
                          title={session.pinned_at ? t('Unpin') : t('Pin to top')}
                          data-testid={`pin-${session.id}`}
                        >
                          <PinIcon size={14} filled={Boolean(session.pinned_at)} />
                        </button>
                      )}
                      <button
                        type="button"
                        className="session-export"
                        disabled={exportingId !== null}
                        onMouseDown={keepComposerFocus}
                        onClick={() => void handleExport(session)}
                        aria-label={`${t('Export Markdown')} ${session.title}`}
                        title={exportingId === session.id ? t('Exporting…') : t('Export Markdown')}
                        data-testid={`export-${session.id}`}
                      >
                        <DownloadIcon size={14} />
                      </button>
                      <button
                        type="button"
                        className="session-delete"
                        aria-haspopup="dialog"
                        onClick={event => onArchive(session, event.currentTarget)}
                        aria-label={t('Archive {title}', { title: session.title })}
                        title={t('Move to Archive')}
                        data-testid={`archive-${session.id}`}
                      >
                        <ArchiveIcon size={15} />
                      </button>
                    </div>
                  </div>
                ))}
              </section>
            ))}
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
    </>
  );
});
