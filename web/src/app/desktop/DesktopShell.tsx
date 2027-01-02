import { ErrorBoundary } from '../../shared/ErrorBoundary';
import { BellIcon, CommandsIcon, FileIcon, InboxIcon, MemoryIcon, PanelIcon, PlusIcon, SettingsIcon } from '../../shared/Icons';
import { TooltipLayer } from '../../shared/TooltipLayer';
import { Composer } from '../../features/chat/Composer';
import { RecoveredEdit } from '../../features/chat/MessageActions';
import { MessageList } from '../../features/chat/MessageList';
import { OutgoingMessage } from '../../features/chat/OutgoingMessage';
import { Sidebar } from '../../features/sessions/Sidebar';
import { SessionTitle } from '../../features/sessions/SessionTitle';
import { AppDialogs } from '../AppDialogs';
import {
  useComposerTransition,
  useDesktopComposerFocus,
  useDesktopShortcuts,
  useVisualViewport,
  type AppController,
} from '../useAppController';

/** 桌面端壳层：布局、输入区与桌面快捷键与原 App.tsx 保持一致，弹窗交由 AppDialogs 承载。 */
export function DesktopShell({ controller }: { controller: AppController }) {
  const {
    t, picker, sessionMemoryPillRef, drafts, meterReading, onComposerMount, preloadStale, setPreloadStale,
    openFiles, chat, preview, messageEdit, outgoing, home, currentSession, activeSessionId, title,
    sessionMemorySummary, titleEditor, locate, previewTitle, startNewSession, pickSession, togglePin,
    requestArchive, openArchive, openBackground, openDocuments, openCommands, openPending, openSettings,
    openInbox, closeSidebar, sendMessage, stopReply, openMoreModels, settingsChanged, undoDraftApplied,
    pendingCount, jobPill, setCompletedJob, modalOpen, sidebarOpen, setSidebarOpen,
    loadingHistory, sendAfterSelection, composerDraftId, selectionVersion, cachedSelection, sendRevision,
    checkingSelection, deliveries, contextUsage, compaction, sessions, sessionsLoading, sessionsError,
    sessionsHasMore, loadingMore, loadMoreError, loadMoreSessions, replyingSessionIds, health, online,
    refreshSessions, toggleSidebar, insert, queued, queuePaused, removeQueued, editQueued, promoteQueued,
    resumeQueued, undoDraft, undoing, actOnLastMessage, retryLastTurn, switchTurnAttempt, switchingAttempt,
    attemptErrors, failedEdit, discardFailedEdit, reviseFailedEdit, openMessageEditor, stopping, catalog,
    dialog, openDialog, runCommand, handleEscape, focusSignal, toggle, dismissError, retryError, errorRetryable,
  } = controller;

  const thread = useComposerTransition(home, selectionVersion);
  useDesktopComposerFocus(controller.composerInput, modalOpen, selectionVersion);
  useDesktopShortcuts({
    shortcutOverrides: controller.shortcutOverrides,
    modalOpen,
    handleEscape,
    openDialog,
    runCommand,
    startNewSession,
    toggleSidebar,
  });
  // 桌面端不启用移动端软键盘视口补偿，保留原生布局视口行为。
  useVisualViewport(false);

  const editor = messageEdit && <RecoveredEdit edit={messageEdit} busy={undoing}
    onChange={draft => reviseFailedEdit(messageEdit.sessionId, draft)}
    onRetry={() => void actOnLastMessage(messageEdit.sessionId, messageEdit.messageId, messageEdit.draft)}
    onDiscard={() => discardFailedEdit(messageEdit.sessionId)} />;

  return (
    <>
      <div ref={(node) => { node?.toggleAttribute('inert', modalOpen); }} className={`app${sidebarOpen ? '' : ' sidebar-collapsed'}`}>
        <ErrorBoundary label="Sessions">
          <Sidebar
            sessions={sessions}
            previewTitle={previewTitle}
            replyingSessionIds={replyingSessionIds}
            currentId={chat.sessionId}
            open={sidebarOpen}
            onNew={startNewSession}
            onSelect={pickSession}
            onPin={togglePin}
            onArchive={requestArchive}
            onOpenArchive={openArchive}
            onOpenBackground={openBackground}
            onOpenDocuments={openDocuments}
            onOpenCommands={openCommands}
            onOpenPending={openPending}
            onOpenSettings={openSettings}
            backgroundTone={jobPill?.tone}
            pendingCount={pendingCount}
            onClose={closeSidebar}
            sessionsLoading={sessionsLoading}
            sessionsError={sessionsError}
            onRetrySessions={refreshSessions}
            sessionsHasMore={sessionsHasMore}
            loadingMore={loadingMore}
            loadMoreError={loadMoreError}
            onLoadMore={loadMoreSessions}
          />
        </ErrorBoundary>
        <main className={`main${home ? ' is-empty' : ''}`}>
          <header className="topbar">
            <button
              type="button"
              className="icon-button sessions-toggle"
              onClick={() => setSidebarOpen(true)}
              aria-label={t('Open sessions')}
              aria-controls="session-sidebar"
              aria-expanded={sidebarOpen}
              disabled={sidebarOpen}
            >
              <PanelIcon size={20} />
            </button>
            <div className="topbar-identity">
              {currentSession
                ? <SessionTitle key={currentSession.id} session={currentSession} editor={titleEditor} />
                : <div className="topbar-title">{title}</div>}
              {activeSessionId && (
                <button
                  ref={sessionMemoryPillRef}
                  type="button"
                  className={`session-memory-pill${(sessionMemorySummary?.total ?? 0) > 0 ? ' has-items' : ''}${(sessionMemorySummary?.pending?.length ?? 0) > 0 ? ' has-pending' : ''}`}
                  data-testid="session-memory-pill"
                  aria-haspopup="dialog"
                  aria-expanded={dialog?.kind === 'session-memories'}
                  aria-label={
                    sessionMemorySummary && sessionMemorySummary.total > 0
                      ? t('Session memories ({count})', { count: sessionMemorySummary.total })
                      : t('Session memories')
                  }
                  title={
                    sessionMemorySummary && sessionMemorySummary.total > 0
                      ? t('Session memories ({count})', { count: sessionMemorySummary.total })
                      : t('Session memories')
                  }
                  onClick={event => openDialog({ kind: 'session-memories' }, event.currentTarget)}
                >
                  <MemoryIcon size={22} />
                  {sessionMemorySummary && sessionMemorySummary.total > 0 && (
                    <span className="session-memory-count" data-testid="session-memory-count">
                      {sessionMemorySummary.total > 99 ? '99+' : sessionMemorySummary.total}
                    </span>
                  )}
                </button>
              )}
            </div>
            <div className="topbar-actions">
              <button
                type="button"
                className={`icon-button bg-job-pill${jobPill ? ` is-${jobPill.tone}` : ''}`}
                data-testid="bg-job-pill"
                aria-haspopup="dialog"
                aria-label={jobPill ? jobPill.label : t('Background tasks')}
                title={jobPill ? (jobPill.target === 'backup' ? t(health?.backup_error || jobPill.label) : jobPill.label) : t('Background tasks')}
                onClick={() => {
                  if (jobPill?.tone === 'done') setCompletedJob(null);
                  openDialog({ kind: 'background' });
                }}
              >
                <BellIcon size={22} />
                {jobPill && (jobPill.tone === 'attention'
                  ? <span className="bg-job-dot bg-job-alert" aria-hidden="true">!</span>
                  : <span className="bg-job-dot" aria-hidden="true" />)}
              </button>
              <button type="button" className="icon-button" aria-haspopup="dialog" aria-label={t('Read documents')}
                title={t('Read documents')} onClick={() => void runCommand('/topics')}><FileIcon size={22} /></button>
              <button
                type="button"
                className="icon-button commands-toggle"
                onClick={() => openDialog({ kind: 'palette' })}
                aria-label={t('Open commands')}
                title={t('Commands (Alt+P)')}
                data-testid="commands-toggle"
              >
                <CommandsIcon size={24} />
              </button>
              <button
                type="button"
                className="icon-button commands-toggle"
                onClick={() => openDialog({ kind: 'settings', section: 'model' })}
                aria-label={t('Open settings')}
                title={t('Settings (Alt+S)')}
                data-testid="settings-toggle"
              >
                <SettingsIcon size={24} />
              </button>
              <button type="button" className="icon-button pending-toggle" aria-haspopup="dialog"
                aria-label={pendingCount > 0 ? t('Open pending review ({count} pending)', { count: pendingCount }) : t('Open pending review')}
                title={pendingCount > 0 ? t('Inbox ({count})', { count: pendingCount }) : t('Inbox')}
                onClick={() => openInbox('facts')}>
                <InboxIcon size={22} />
                {pendingCount > 0 && (
                  <span
                    className={`pending-badge${pendingCount >= 5 ? ' is-elevated' : ''}`}
                    data-testid="pending-badge"
                    aria-hidden="true"
                  >
                    {pendingCount > 99 ? '99+' : pendingCount}
                  </span>
                )}
              </button>
            </div>
            <button
              type="button"
              className="icon-button topbar-new-chat"
              data-testid="topbar-new-chat"
              onMouseDown={(event) => {
                if (event.button === 0 && document.activeElement?.closest('.composer-card')) {
                  event.preventDefault();
                }
              }}
              onClick={startNewSession}
              aria-label={t('Start new chat')}
            >
              <PlusIcon size={22} />
            </button>
          </header>
          {(chat.error || !online || preloadStale) && (
            <div className="topbar-banners" data-testid="topbar-banners">
              {chat.error && (
                <div className="error-banner" role="alert" data-testid="error-banner">
                  <span>{t(chat.error)}</span>
                  <span className="error-banner-actions">
                    {errorRetryable && <button type="button" onClick={retryError}>{t('Retry')}</button>}
                    <button type="button" onClick={dismissError}>{t('Dismiss')}</button>
                  </span>
                </div>
              )}
              {!online && (
                <div className="connection-banner" role="status" data-testid="connection-banner">
                  {t('Connection interrupted. Reconnecting…')}
                </div>
              )}
              {preloadStale && (
                <div className="error-banner" role="alert" data-testid="preload-stale-banner">
                  <span>{t('The interface may have been updated since this page was opened. Reload to load the latest version.')}</span>
                  <span className="error-banner-actions">
                    <button type="button" onClick={() => window.location.reload()}>{t('Reload page')}</button>
                    <button type="button" onClick={() => setPreloadStale(false)}>{t('Dismiss')}</button>
                  </span>
                </div>
              )}
            </div>
          )}
          <div className="thread" ref={thread}>
            <ErrorBoundary label="Messages">
              <MessageList sendRevision={sendRevision} messages={chat.messages} sessionId={chat.sessionId} selectionVersion={selectionVersion} cachedSelection={cachedSelection} onToggle={toggle} loading={loadingHistory}
                compaction={preview ? null : compaction}
                outgoing={outgoing.map(item => <OutgoingMessage key={item.id} item={item} retry={deliveries.retry} discard={deliveries.discard} />)}
                undoing={checkingSelection || undoing || Boolean(failedEdit)} onMessageAction={actOnLastMessage} onEdit={openMessageEditor}
                onRetry={retryLastTurn}
                busy={chat.busy}
                onSwitchAttempt={preview ? undefined : switchTurnAttempt}
                switchingAttempt={preview ? null : switchingAttempt}
                attemptErrors={preview ? undefined : attemptErrors}
                inlineEditor={messageEdit?.mode === 'compose' ? { messageId: messageEdit.messageId, content: editor } : undefined} locate={locate} />
            </ErrorBoundary>
            {messageEdit?.mode !== 'compose' && editor}
            <ErrorBoundary label="Composer">
              <Composer
                key={selectionVersion}
                sessionId={composerDraftId}
                drafts={drafts.current}
                checkingSelection={checkingSelection}
                onSendAfterSelection={sendAfterSelection}
                pickerRef={picker}
                attachmentPolicy={health?.attachment_policy}
                openFiles={openFiles}
                busy={chat.busy}
                stopping={stopping}
                newChat={chat.sessionId === null}
                contextUsage={preview ? undefined : contextUsage}
                meterReading={meterReading}
                compaction={preview ? null : compaction}
                onSend={sendMessage}
                onInsert={insert}
                queued={preview ? [] : queued}
                queuePaused={!preview && queuePaused}
                onRemoveQueued={removeQueued}
                onEditQueued={editQueued}
                onPromoteQueued={promoteQueued}
                onResumeQueued={resumeQueued}
                undoDraft={preview ? undefined : undoDraft}
                onUndoDraftApplied={undoDraftApplied}
                onStop={stopReply}
                catalog={catalog}
                focusSignal={focusSignal}
                onInputMount={onComposerMount}
                health={health}
                onOpenMoreModels={openMoreModels}
                onSettingsChanged={settingsChanged}
              />
            </ErrorBoundary>
          </div>
        </main>
      </div>
      <TooltipLayer />
      <AppDialogs controller={controller} mobile={false} />
    </>
  );
}
