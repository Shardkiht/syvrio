import { lazy, Suspense, type ReactNode } from 'react';
import { CommandPalette, CommandResultDialog, ConfirmDialog, SessionCommandDialog } from '../features/commands/CommandUI';
import { ErrorBoundary } from '../shared/ErrorBoundary';
import { SurfacePresence } from '../shared/SurfacePresence';
import { readPanelTitle } from '../features/commands/commands';
import { saveTopics } from '../features/commands/topicsCache';
import { useT } from '../shared/i18n';
import { MobileBottomSheet } from './mobile/MobileBottomSheet';
import { readTopicPanel, type AppController } from './useAppController';

// 这些面板只在用户主动打开时才需要：按需加载，首屏不必下载它们的代码与样式。
// 确认类对话框保持同步加载，敏感操作的二次确认不能等网络。
const SettingsPanel = lazy(() => import('../features/settings/SettingsPanel')
  .then(module => ({ default: module.SettingsPanel })));
const MobileSettings = lazy(() => import('./mobile/MobileSettings')
  .then(module => ({ default: module.MobileSettings })));
const ArchivePanel = lazy(() => import('../features/sessions/ArchivePanel')
  .then(module => ({ default: module.ArchivePanel })));
const TopicBrowser = lazy(() => import('../features/commands/TopicBrowser')
  .then(module => ({ default: module.TopicBrowser })));
const PendingReview = lazy(() => import('../features/commands/PendingReview')
  .then(module => ({ default: module.PendingReview })));
const InboxPanel = lazy(() => import('../features/commands/documentTabs')
  .then(module => ({ default: module.InboxPanel })));
const BackgroundPanel = lazy(() => import('../features/commands/BackgroundPanel')
  .then(module => ({ default: module.BackgroundPanel })));
const DreamPanel = lazy(() => import('../features/commands/DreamPanel')
  .then(module => ({ default: module.DreamPanel })));
const SessionMemoryDrawer = lazy(() => import('../features/chat/SessionMemoryDrawer')
  .then(module => ({ default: module.SessionMemoryDrawer })));

/** 弹层内容渲染失败时只替换这一帧：聊天与输入保持可用，用户可以重试或直接关闭。 */
function DialogBoundary({ children, onDismiss }: { children: ReactNode; onDismiss: () => void }) {
  return <ErrorBoundary label="This panel" onDismiss={onDismiss}>{children}</ErrorBoundary>;
}

/** 面板代码按需加载期间的占位：保留弹层层级与遮罩，点击后立刻有反馈。 */
function PanelLoading() {
  const t = useT();
  return <div className="overlay panel-loading" role="status">{t('Loading…')}</div>;
}

/** 移动端二次确认抽屉：保留桌面端提示与待删除列表，按钮放大便于触控，默认焦点落在取消。 */
function MobileConfirmSheet({
  title, testId, message, confirmLabel, confirmDisabled = false, onConfirm, onCancel, children,
}: {
  title: string;
  testId: string;
  message: string;
  confirmLabel: string;
  confirmDisabled?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  children?: ReactNode;
}) {
  const t = useT();
  return (
    <MobileBottomSheet open onClose={onCancel} role="alertdialog" title={title} testId={testId}>
      <div className="confirm-message" data-testid="confirm-message">{message}</div>
      {children}
      <div className="confirm-actions" style={{ marginTop: 'var(--space-5)', gap: 'var(--space-3)' }}>
        <button type="button" autoFocus style={{ minHeight: 48, flex: 1 }} onClick={onCancel}>{t('Cancel')}</button>
        <button
          type="button"
          className="confirm-ok"
          disabled={confirmDisabled}
          style={{ minHeight: 48, flex: 1 }}
          onClick={onConfirm}
        >
          {confirmLabel}
        </button>
      </div>
    </MobileBottomSheet>
  );
}

export function AppDialogs({ controller, mobile = false }: { controller: AppController; mobile?: boolean }) {
  const {
    t, dialog, closeDialog, archiveSession, focusComposer, catalog, runCommand,
    confirmCommand, requestDeleteSession, refreshSessions, confirmDeleteSession,
    health, theme, setTheme, shortcutOverrides, setShortcutOverrides, refreshHealth,
    activeSessionId, sessionMemorySummary, setSessionMemorySummary, sessionMemoryPillRef,
    openMemorySource, sessions, chat, newSession, openDialog, selectSession, title,
    panel, deleteTarget, reviewMemory,
  } = controller;

  const archiveConfirm = dialog?.kind === 'archive-confirm' && (
    mobile ? (
      <MobileConfirmSheet
        key="archive-confirm"
        title={t('Archive conversation?')}
        testId="archive-confirm-overlay"
        message={t('Move “{title}” to Archive? You can restore it later.', { title: dialog.session.title })}
        confirmLabel={t('Archive')}
        onCancel={closeDialog}
        onConfirm={() => {
          closeDialog();
          void archiveSession(dialog.session);
          focusComposer();
        }}
      />
    ) : (
      <DialogBoundary key="archive-confirm" onDismiss={closeDialog}>
        <ConfirmDialog
          title={t('Archive conversation?')}
          testId="archive-confirm-overlay"
          message={t('Move “{title}” to Archive? You can restore it later.', { title: dialog.session.title })}
          focusCancel
          confirmLabel={t('Archive')}
          onCancel={closeDialog}
          onConfirm={() => {
            closeDialog();
            void archiveSession(dialog.session);
            focusComposer();
          }}
        />
      </DialogBoundary>
    )
  );

  const paletteDialog = dialog?.kind === 'palette' && (
    <DialogBoundary key="palette" onDismiss={closeDialog}>
      <CommandPalette
        catalog={catalog}
        onRun={(line) => {
          closeDialog();
          void runCommand(line);
        }}
        onClose={closeDialog}
      />
    </DialogBoundary>
  );

  const confirmDialog = dialog?.kind === 'confirm' && (
    mobile ? (
      <MobileConfirmSheet
        key="command-confirm"
        title={t('Confirm')}
        testId="confirm-overlay"
        message={dialog.message}
        confirmLabel={t('Confirm')}
        onCancel={closeDialog}
        onConfirm={() => void confirmCommand()}
      />
    ) : (
      <DialogBoundary key="command-confirm" onDismiss={closeDialog}>
        <ConfirmDialog
          message={dialog.message}
          onConfirm={() => void confirmCommand()}
          onCancel={closeDialog}
        />
      </DialogBoundary>
    )
  );

  const archiveDialog = dialog?.kind === 'archive' && (
    <DialogBoundary key="archive" onDismiss={closeDialog}>
      <Suspense fallback={<PanelLoading />}>
        <ArchivePanel initialSelected={dialog.selected} focusDelete={dialog.focusDelete !== false} onClose={closeDialog}
          onRestore={refreshSessions} onDelete={requestDeleteSession} />
      </Suspense>
    </DialogBoundary>
  );

  const deleteDialog = deleteTarget && (
    mobile ? (
      <MobileConfirmSheet
        key="delete"
        title={t('Delete session')}
        testId="delete-overlay"
        message={t('Permanently delete "{title}" and its uploaded files from Archive? This cannot be undone.', { title: deleteTarget.title })}
        confirmLabel={t('Delete permanently')}
        confirmDisabled={!deleteTarget.preview}
        onConfirm={() => { void confirmDeleteSession(); }}
        onCancel={closeDialog}
      >
        {deleteTarget.notice && <div role="status">{t(deleteTarget.notice)}</div>}
        {!deleteTarget.preview && !deleteTarget.notice && <div role="status">{t('Reading related pending items…')}</div>}
        {deleteTarget.preview && deleteTarget.preview.pending.length > 0 && (
          <div className="deletion-pending" tabIndex={0}>
            <strong>{t('Pending items that will also be deleted ({count})', { count: deleteTarget.preview.pending.length })}</strong>
            <ul>{deleteTarget.preview.pending.map(item => <li key={item.id}>{item.text}</li>)}</ul>
          </div>
        )}
      </MobileConfirmSheet>
    ) : (
      <DialogBoundary key="delete" onDismiss={closeDialog}>
        <ConfirmDialog
          title={t('Delete session')}
          testId="delete-overlay"
          focusCancel
          confirmLabel={t('Delete permanently')}
          confirmDisabled={!deleteTarget.preview}
          message={t('Permanently delete "{title}" and its uploaded files from Archive? This cannot be undone.', { title: deleteTarget.title })}
          onConfirm={() => { void confirmDeleteSession(); }}
          onCancel={closeDialog}
        >
          {deleteTarget.notice && <div role="status">{t(deleteTarget.notice)}</div>}
          {!deleteTarget.preview && !deleteTarget.notice && <div role="status">{t('Reading related pending items…')}</div>}
          {deleteTarget.preview && deleteTarget.preview.pending.length > 0 && (
            <div className="deletion-pending" tabIndex={0}>
              <strong>{t('Pending items that will also be deleted ({count})', { count: deleteTarget.preview.pending.length })}</strong>
              <ul>{deleteTarget.preview.pending.map(item => <li key={item.id}>{item.text}</li>)}</ul>
            </div>
          )}
        </ConfirmDialog>
      </DialogBoundary>
    )
  );

  const settingsDialog = dialog?.kind === 'settings' && (
    <DialogBoundary key="settings" onDismiss={closeDialog}>
      <Suspense fallback={<PanelLoading />}>
        {mobile ? (
          <MobileSettings
            health={health}
            initialSection={typeof dialog.section === 'object' ? dialog.section.section : dialog.section}
            initialNotice={typeof dialog.section === 'object' ? dialog.section.notice : undefined}
            direct={typeof dialog.section === 'object' ? Boolean(dialog.section.direct) : false}
            theme={theme}
            onTheme={setTheme}
            shortcutOverrides={shortcutOverrides}
            onShortcutsChange={setShortcutOverrides}
            onClose={closeDialog}
            onChanged={() => { void refreshHealth(); }}
          />
        ) : (
          <SettingsPanel
            health={health}
            initialSection={typeof dialog.section === 'object' ? dialog.section.section : dialog.section}
            initialNotice={typeof dialog.section === 'object' ? dialog.section.notice : undefined}
            theme={theme}
            onTheme={setTheme}
            shortcutOverrides={shortcutOverrides}
            onShortcutsChange={setShortcutOverrides}
            onClose={closeDialog}
            onChanged={() => { void refreshHealth(); }}
          />
        )}
      </Suspense>
    </DialogBoundary>
  );

  const inboxDialog = dialog?.kind === 'inbox' && (
    <DialogBoundary key="inbox" onDismiss={closeDialog}>
      <Suspense fallback={<PanelLoading />}>
        <InboxPanel
          initialTab={dialog.tab}
          onClose={closeDialog}
          onChanged={() => { void refreshHealth(); }}
        />
      </Suspense>
    </DialogBoundary>
  );

  const backgroundDialog = dialog?.kind === 'background' && (
    <DialogBoundary key="background" onDismiss={closeDialog}>
      <Suspense fallback={<PanelLoading />}>
        <BackgroundPanel
          onClose={closeDialog}
          onChanged={() => { void refreshHealth(); }}
        />
      </Suspense>
    </DialogBoundary>
  );

  const sessionMemoriesDialog = dialog?.kind === 'session-memories' && activeSessionId && (
    <DialogBoundary key="session-memories" onDismiss={closeDialog}>
      <Suspense fallback={null}>
        <SessionMemoryDrawer
          sessionId={activeSessionId}
          anchorRef={sessionMemoryPillRef}
          initialData={sessionMemorySummary}
          onClose={closeDialog}
          onChanged={next => {
            if (next && next.session_id === activeSessionId) {
              setSessionMemorySummary(next);
            }
            void refreshHealth();
          }}
          onOpenSource={openMemorySource}
        />
      </Suspense>
    </DialogBoundary>
  );

  const panelDialog = panel && ('rows' in panel ? (
    <DialogBoundary key={panel.kind} onDismiss={closeDialog}>
      <Suspense fallback={<PanelLoading />}>
        <PendingReview panel={panel}
          onRetry={() => void runCommand('/' + panel.kind)}
          onResolve={(action, id, text) => reviewMemory(panel.kind, action, id, text)}
          onBack={panel.kind === 'inferences' ? () => void runCommand('/topics') : undefined}
          onClose={closeDialog} />
      </Suspense>
    </DialogBoundary>
  ) : 'kind' in panel && panel.kind === 'topics' ? (
    <DialogBoundary key={panel.topic ?? 'topics'} onDismiss={closeDialog}>
      <Suspense fallback={<PanelLoading />}>
        <TopicBrowser initialTopics={panel.topics} initialTopic={panel.topic ?? panel.document?.topic}
          initialView={panel.view}
          loading={panel.loading} loadError={panel.loadError} onRetryTopics={() => void runCommand('/topics')}
          readTopics={async () => {
            const list = await readTopicPanel('/topics', null);
            if (!list.topics) throw new Error(t('The topic list is unavailable.'));
            saveTopics(list.topics);
            return list.topics;
          }}
          onRun={runCommand}
          onOpenSource={openMemorySource}
          onClose={closeDialog} />
      </Suspense>
    </DialogBoundary>
  ) : 'kind' in panel && panel.kind === 'dream' ? (
    <DialogBoundary key="dream" onDismiss={closeDialog}>
      <Suspense fallback={<PanelLoading />}>
        <DreamPanel panel={panel} onPick={runCommand} onClose={closeDialog} />
      </Suspense>
    </DialogBoundary>
  ) : 'kind' in panel ? (
    <DialogBoundary key="sessions" onDismiss={closeDialog}>
      <SessionCommandDialog sessions={sessions} currentId={chat.sessionId}
        onNew={() => { closeDialog(); void newSession(); }}
        onArchive={() => { openDialog({ kind: 'archive' }); }}
        onSelect={(id) => { closeDialog(); void selectSession(id); }} onClose={closeDialog} />
    </DialogBoundary>
  ) : (
    <DialogBoundary key={panel.title} onDismiss={closeDialog}>
      <CommandResultDialog panel={panel} title={title}
        onRun={runCommand} onClose={closeDialog}
        onBack={panel.title === readPanelTitle('/profile') ? () => void runCommand('/topics') : undefined} />
    </DialogBoundary>
  ));

  return (
    <SurfacePresence modal>
      {archiveConfirm}
      {paletteDialog}
      {confirmDialog}
      {archiveDialog}
      {deleteDialog}
      {settingsDialog}
      {inboxDialog}
      {backgroundDialog}
      {sessionMemoriesDialog}
      {panelDialog}
    </SurfacePresence>
  );
}
