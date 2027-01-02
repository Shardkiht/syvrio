import './mobile.css';
import { AppDialogs } from '../AppDialogs';
import { useComposerTransition, useVisualViewport, type AppController } from '../useAppController';
import { RecoveredEdit } from '../../features/chat/MessageActions';
import { MessageList } from '../../features/chat/MessageList';
import { OutgoingMessage } from '../../features/chat/OutgoingMessage';
import { SessionTitle } from '../../features/sessions/SessionTitle';
import { ErrorBoundary } from '../../shared/ErrorBoundary';
import { MemoryIcon, PanelIcon, PlusIcon } from '../../shared/Icons';
import { MobileComposer } from './MobileComposer';
import { MobileDrawer } from './MobileDrawer';

// 移动端主壳层：只保留手机原生的顶栏、消息流与输入区，不挂载桌面侧栏、提示浮层和快捷键。
export function MobileShell({ controller }: { controller: AppController }) {
  const { t, chat, messageEdit, outgoing, home, currentSession, activeSessionId, title } = controller;
  const memoryCount = controller.sessionMemorySummary?.total ?? 0;
  const memoryLabel = memoryCount > 0
    ? t('Session memories ({count})', { count: memoryCount })
    : t('Session memories');

  useVisualViewport(true);
  const thread = useComposerTransition(home, controller.selectionVersion);

  const editor = messageEdit && (
    <RecoveredEdit
      edit={messageEdit}
      busy={controller.undoing}
      onChange={draft => controller.reviseFailedEdit(messageEdit.sessionId, draft)}
      onRetry={() => void controller.actOnLastMessage(messageEdit.sessionId, messageEdit.messageId, messageEdit.draft)}
      onDiscard={() => controller.discardFailedEdit(messageEdit.sessionId)}
    />
  );

  return (
    <>
      <div
        ref={(node) => { node?.toggleAttribute('inert', controller.modalOpen); }}
        className="m-app"
        data-testid="mobile-shell"
      >
        <ErrorBoundary label="Sessions">
          <MobileDrawer
            sessions={controller.sessions}
            previewTitle={controller.previewTitle}
            replyingSessionIds={controller.replyingSessionIds}
            currentId={chat.sessionId}
            open={controller.sidebarOpen}
            onNew={controller.startNewSession}
            onSelect={controller.pickSession}
            onPin={controller.togglePin}
            onArchive={controller.requestArchive}
            onOpenArchive={controller.openArchive}
            onOpenBackground={controller.openBackground}
            onOpenDocuments={controller.openDocuments}
            onOpenCommands={controller.openCommands}
            onOpenPending={controller.openPending}
            onOpenSettings={controller.openSettings}
            backgroundTone={controller.jobPill?.tone}
            pendingCount={controller.pendingCount}
            onClose={controller.closeSidebar}
            sessionsLoading={controller.sessionsLoading}
            sessionsError={controller.sessionsError}
            onRetrySessions={controller.refreshSessions}
            sessionsHasMore={controller.sessionsHasMore}
            loadingMore={controller.loadingMore}
            loadMoreError={controller.loadMoreError}
            onLoadMore={controller.loadMoreSessions}
          />
        </ErrorBoundary>

        <main className={`m-main main${home ? ' is-empty' : ''}`}>
          <header className="m-topbar">
            <button
              type="button"
              className="icon-button m-topbar-button m-topbar-sessions"
              aria-label={t('Open sessions')}
              aria-controls="session-sidebar"
              aria-expanded={controller.sidebarOpen}
              onClick={() => controller.setSidebarOpen(true)}
            >
              <PanelIcon size={20} />
              {(controller.pendingCount > 0 || controller.jobPill?.tone === 'attention') && (
                <span className="m-topbar-dot" aria-hidden="true" />
              )}
            </button>

            <div className="m-topbar-identity">
              {currentSession
                ? <SessionTitle key={currentSession.id} session={currentSession} editor={controller.titleEditor} />
                : <div className="m-topbar-title">{title}</div>}
              {activeSessionId && (
                <button
                  ref={controller.sessionMemoryPillRef}
                  type="button"
                  className={`session-memory-pill m-topbar-memory${memoryCount > 0 ? ' has-items' : ''}${(controller.sessionMemorySummary?.pending?.length ?? 0) > 0 ? ' has-pending' : ''}`}
                  data-testid="session-memory-pill"
                  aria-haspopup="dialog"
                  aria-expanded={controller.dialog?.kind === 'session-memories'}
                  aria-label={memoryLabel}
                  title={memoryLabel}
                  onClick={event => controller.openDialog({ kind: 'session-memories' }, event.currentTarget)}
                >
                  <MemoryIcon size={20} />
                  {memoryCount > 0 && (
                    <span className="session-memory-count" data-testid="session-memory-count">
                      {memoryCount > 99 ? '99+' : memoryCount}
                    </span>
                  )}
                </button>
              )}
            </div>

            <button
              type="button"
              className="icon-button m-topbar-button m-topbar-new"
              data-testid="topbar-new-chat"
              aria-label={t('Start new chat')}
              onClick={controller.startNewSession}
            >
              <PlusIcon size={22} />
            </button>
          </header>

          {(chat.error || !controller.online || controller.preloadStale) && (
            <div className="topbar-banners m-banners" data-testid="topbar-banners">
              {chat.error && (
                <div className="error-banner" role="alert" data-testid="error-banner">
                  <span>{t(chat.error)}</span>
                  <span className="error-banner-actions">
                    {controller.errorRetryable && <button type="button" onClick={controller.retryError}>{t('Retry')}</button>}
                    <button type="button" onClick={controller.dismissError}>{t('Dismiss')}</button>
                  </span>
                </div>
              )}
              {!controller.online && (
                <div className="connection-banner" role="status" data-testid="connection-banner">
                  {t('Connection interrupted. Reconnecting…')}
                </div>
              )}
              {controller.preloadStale && (
                <div className="error-banner" role="alert" data-testid="preload-stale-banner">
                  <span>{t('The interface may have been updated since this page was opened. Reload to load the latest version.')}</span>
                  <span className="error-banner-actions">
                    <button type="button" onClick={() => window.location.reload()}>{t('Reload page')}</button>
                    <button type="button" onClick={() => controller.setPreloadStale(false)}>{t('Dismiss')}</button>
                  </span>
                </div>
              )}
            </div>
          )}

          <div className="m-thread thread" ref={thread}>
            <ErrorBoundary label="Messages">
              {home ? (
                <div className="m-home-hero">
                  <picture>
                    <source media="(prefers-reduced-motion: reduce)" srcSet="/syvrio-wordmark.svg#still" />
                    <img src="/syvrio-wordmark.svg" alt="Syvrio" width="224" height="66" />
                  </picture>
                  <div className="m-home-model-slot">
                    {controller.health?.model && (
                      <button
                        type="button"
                        className="m-home-model-pill"
                        aria-label={t('Model: {model}', { model: `${controller.health.provider}/${controller.health.model}` })}
                        onClick={() => controller.openMoreModels()}
                      >
                        {controller.health.model}
                      </button>
                    )}
                  </div>
                </div>
              ) : (
                <MessageList
                  sendRevision={controller.sendRevision}
                  messages={chat.messages}
                  sessionId={chat.sessionId}
                  selectionVersion={controller.selectionVersion}
                  cachedSelection={controller.cachedSelection}
                  onToggle={controller.toggle}
                  loading={controller.loadingHistory}
                  compaction={controller.preview ? null : controller.compaction}
                  outgoing={outgoing.map(item => (
                    <OutgoingMessage key={item.id} item={item} retry={controller.deliveries.retry} discard={controller.deliveries.discard} />
                  ))}
                  undoing={controller.checkingSelection || controller.undoing || Boolean(messageEdit)}
                  onMessageAction={controller.actOnLastMessage}
                  onEdit={controller.openMessageEditor}
                  onRetry={controller.retryLastTurn}
                  busy={chat.busy}
                  onSwitchAttempt={controller.preview ? undefined : controller.switchTurnAttempt}
                  switchingAttempt={controller.preview ? null : controller.switchingAttempt}
                  attemptErrors={controller.preview ? undefined : controller.attemptErrors}
                  inlineEditor={messageEdit?.mode === 'compose' ? { messageId: messageEdit.messageId, content: editor } : undefined}
                  locate={controller.locate}
                />
              )}
            </ErrorBoundary>
            {messageEdit?.mode !== 'compose' && editor}
            <ErrorBoundary label="Composer">
              <MobileComposer
                key={controller.selectionVersion}
                sessionId={controller.composerDraftId}
                drafts={controller.drafts.current}
                checkingSelection={controller.checkingSelection}
                onSendAfterSelection={controller.sendAfterSelection}
                pickerRef={controller.picker}
                attachmentPolicy={controller.health?.attachment_policy}
                openFiles={controller.openFiles}
                busy={chat.busy}
                stopping={controller.stopping}
                newChat={chat.sessionId === null}
                contextUsage={controller.preview ? undefined : controller.contextUsage}
                meterReading={controller.meterReading}
                compaction={controller.preview ? null : controller.compaction}
                onSend={controller.sendMessage}
                onInsert={controller.insert}
                queued={controller.preview ? [] : controller.queued}
                queuePaused={!controller.preview && controller.queuePaused}
                onRemoveQueued={controller.removeQueued}
                onEditQueued={controller.editQueued}
                onPromoteQueued={controller.promoteQueued}
                onResumeQueued={controller.resumeQueued}
                undoDraft={controller.preview ? undefined : controller.undoDraft}
                onUndoDraftApplied={controller.undoDraftApplied}
                onStop={controller.stopReply}
                catalog={controller.catalog}
                focusSignal={controller.focusSignal}
                onInputMount={controller.onComposerMount}
                health={controller.health}
                onOpenMoreModels={controller.openMoreModels}
                onSettingsChanged={controller.settingsChanged}
                onOpenCommands={controller.openCommands}
              />
            </ErrorBoundary>
          </div>
        </main>
      </div>

      <AppDialogs controller={controller} mobile />
    </>
  );
}

export default MobileShell;
