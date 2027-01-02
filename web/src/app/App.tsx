import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { CommandPalette, CommandResultDialog, ConfirmDialog, SessionCommandDialog } from '../features/commands/CommandUI';
import { ErrorBoundary } from '../shared/ErrorBoundary';
import { Composer } from '../features/chat/Composer';
import { isMemoryWriteCommit } from '../features/chat/chat';
import { flushDrafts, loadDrafts } from '../features/chat/drafts';
import type { MeterReading } from '../features/chat/ContextMeter';
import { BellIcon, CommandsIcon, FileIcon, InboxIcon, MemoryIcon, PanelIcon, PlusIcon, SettingsIcon } from '../shared/Icons';
import { RecoveredEdit } from '../features/chat/MessageActions';
import { MessageList } from '../features/chat/MessageList';
import { OutgoingMessage } from '../features/chat/OutgoingMessage';
import { ModelCatalogCacheProvider } from '../features/settings/modelCatalogCache';
import { SurfacePresence } from '../shared/SurfacePresence';
import { TooltipLayer } from '../shared/TooltipLayer';
import { Sidebar } from '../features/sessions/Sidebar';
import { SessionTitle, sessionPreviewTitle, useSessionTitleEdits } from '../features/sessions/SessionTitle';
import { saveTopics } from '../features/commands/topicsCache';
import { api } from '../api/client';
import { installPreloadErrorListener } from '../shared/preloadError';
import type { SessionInfo, SessionMemoryChangesResponse } from '../types';
import { panelFor, readPanelTitle } from '../features/commands/commands';
import { useChat } from '../features/chat/useChat';
import { isComposing, matchShortcut, type ShortcutOverrides } from '../shared/shortcuts';
import { tNow, useT } from '../shared/i18n';
import { applyTheme, readTheme, watchSystemTheme, type ThemeMode } from '../shared/theme';

// 这些面板只在用户主动打开时才需要：按需加载，首屏不必下载它们的代码与样式。
// 确认类对话框保持同步加载，敏感操作的二次确认不能等网络。
const SettingsPanel = lazy(() => import('../features/settings/SettingsPanel')
  .then(module => ({ default: module.SettingsPanel })));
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

async function readTopicPanel(line: string, session: string | null) {
  const response = await api.runCommand({ line, session_id: session, confirmed: false });
  const panel = panelFor(response);
  if (panel && 'kind' in panel && panel.kind === 'topics') return panel;
  throw new Error(response.message || tNow('Could not read topics.'));
}

// Move only the composer when crossing between home and a chat, without reflowing messages.
function useComposerTransition(home: boolean, selectionVersion: number) {
  const thread = useRef<HTMLDivElement>(null);
  const previous = useRef<{ home: boolean; top: number } | null>(null);

  useLayoutEffect(() => {
    const container = thread.current;
    const composer = container?.querySelector<HTMLElement>('.composer');
    const lane = composer?.querySelector<HTMLElement>('.composer-lane');
    if (!container || !composer || !lane) return;
    const start = previous.current;
    // Measuring through the parent excludes any transform still animating on the lane.
    const layoutTop = () => composer.getBoundingClientRect().top + lane.offsetTop;
    const top = layoutTop();
    previous.current = { home, top };
    const offset = start ? start.top - top : 0;
    const motion = start && start.home !== home && Math.abs(offset) > 1
      && window.matchMedia('(prefers-reduced-motion: no-preference)').matches
      ? lane.animate?.(
        [{ transform: `translateY(${offset}px)` }, { transform: 'translateY(0)' }],
        { duration: 240, easing: 'cubic-bezier(.2, .75, .3, 1)' },
      )
      : undefined;

    const observer = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(() => { previous.current = { home, top: layoutTop() }; });
    observer?.observe(container);
    for (const child of container.children) observer?.observe(child);
    observer?.observe(lane);
    return () => {
      observer?.disconnect();
      motion?.cancel();
    };
  }, [home, selectionVersion]);

  return thread;
}

function focusComposerSilently(input: HTMLTextAreaElement) {
  // 程序主动把焦点放进输入框（首次进入、新建或切换会话）时直接落到聚焦样式，
  // 不播放外圈阴影过渡，避免新建/切换会话时边框闪一下；外侧手动移入仍保留过渡。
  const card = input.closest<HTMLElement>('.composer-card');
  if (card) card.dataset.instantFocus = '';
  input.focus({ preventScroll: true });
  if (card) {
    void card.offsetWidth;
    delete card.dataset.instantFocus;
  }
}

/** 弹层内容渲染失败时只替换这一帧：聊天与输入保持可用，用户可以重试或直接关闭。 */
function DialogBoundary({ children, onDismiss }: { children: ReactNode; onDismiss: () => void }) {
  return <ErrorBoundary label="This panel" onDismiss={onDismiss}>{children}</ErrorBoundary>;
}

/** 面板代码按需加载期间的占位：保留弹层层级与遮罩，点击后立刻有反馈。 */
function PanelLoading() {
  const t = useT();
  return <div className="overlay panel-loading" role="status">{t('Loading…')}</div>;
}

export default function App() {
  const t = useT();
  const picker = useRef<HTMLInputElement>(null);
  const sessionMemoryPillRef = useRef<HTMLButtonElement>(null);
  const drafts = useRef(loadDrafts());
  const meterReading = useRef<MeterReading | null>(null);
  const composerInput = useRef<HTMLTextAreaElement | null>(null);
  const initialFocusHandled = useRef(false);
  const lastFocusedSelection = useRef(0);
  const onComposerMount = useCallback((input: HTMLTextAreaElement) => {
    composerInput.current = input;
    if (initialFocusHandled.current) return;
    initialFocusHandled.current = true;
    const desktopPointer = window.matchMedia('(pointer: fine)').matches;
    if (desktopPointer && document.activeElement === document.body) {
      focusComposerSilently(input);
    }
  }, []);
  const assignDraft = useCallback((blank: string, id: string) => {
    const draft = drafts.current.get(blank);
    if (draft) { drafts.current.set(id, draft); drafts.current.delete(blank); }
    flushDrafts(drafts.current);
  }, []);
  useEffect(() => {
    // 刷新或关闭标签页时，把还在防抖等待中的草稿立即写入存储。
    const flush = () => flushDrafts(drafts.current);
    window.addEventListener('pagehide', flush);
    return () => window.removeEventListener('pagehide', flush);
  }, []);
  const [preloadStale, setPreloadStale] = useState(false);
  useEffect(() => installPreloadErrorListener(() => setPreloadStale(true)), []);
  const openFiles = useCallback(() => picker.current?.click(), []);
  const {
    chat: boundChat, preview, loadingHistory, sendAfterSelection, composerDraftId,
    selectionVersion, cachedSelection, sendRevision,
    checkingSelection,
    deliveries,
    contextUsage,
    compaction,
    sessions,
    sessionsLoading,
    sessionsError,
    sessionsHasMore,
    loadingMore,
    loadMoreError,
    loadMoreSessions,
    replyingSessionIds,
    health,
    online,
    sidebarOpen,
    setSidebarOpen,
    toggleSidebar,
    send,
    insert,
    queued,
    queuePaused,
    removeQueued,
    editQueued,
    promoteQueued,
    resumeQueued,
    undoDraft,
    undoing,
    actOnLastMessage,
    retryLastTurn,
    switchTurnAttempt,
    switchingAttempt,
    attemptErrors,
    failedEdit,
    discardFailedEdit,
    reviseFailedEdit,
    openMessageEditor,
    acknowledgeDraft,
    stop,
    stopping,
    newSession,
    selectSession,
    catalog,
    dialog, openDialog, closeDialog, confirmCommand,
    requestDeleteSession,
    pinSession,
    archiveSession,
    refreshSessions,
    renameSession,
    confirmDeleteSession,
    refreshHealth,
    reviewMemory,
    runCommand,
    handleEscape,
    focusSignal,
    focusComposer,
    toggle,
    dismissError,
    retryError,
    errorRetryable,
  } = useChat(openFiles, assignDraft);

  const chat = preview ?? boundChat;
  const messageEdit = !preview && failedEdit?.sessionId === chat.sessionId ? failedEdit : null;
  const editor = messageEdit && <RecoveredEdit edit={messageEdit} busy={undoing}
    onChange={draft => reviseFailedEdit(messageEdit.sessionId, draft)}
    onRetry={() => void actOnLastMessage(messageEdit.sessionId, messageEdit.messageId, messageEdit.draft)}
    onDiscard={() => discardFailedEdit(messageEdit.sessionId)} />;
  const outgoing = preview ? [] : deliveries.items.filter(item => (item.displaySessionId ?? item.sessionId) === chat.sessionId);
  const home = chat.sessionId === null && chat.messages.length === 0 && !loadingHistory && !outgoing.length;
  const thread = useComposerTransition(home, selectionVersion);
  const currentSession = sessions.find(session => session.id === chat.sessionId);
  const activeSessionId = chat.sessionId;
  const title = currentSession?.title || t('New chat');
  const committedMemoryWrites = useMemo(() => {
    let count = 0;
    for (const msg of chat.messages) {
      if (msg.role !== 'assistant') continue;
      for (const seg of msg.segments) {
        if (seg.kind === 'tool' && seg.done && isMemoryWriteCommit(seg.name, seg.display, seg.ok)) {
          count += 1;
        }
      }
    }
    return count;
  }, [chat.messages]);
  const [sessionMemorySummary, setSessionMemorySummary] = useState<SessionMemoryChangesResponse | null>(null);
  useEffect(() => {
    if (!activeSessionId) {
      setSessionMemorySummary(null);
      return;
    }
    setSessionMemorySummary(prev => (prev?.session_id === activeSessionId ? prev : null));
    if (loadingHistory) return;
    const controller = new AbortController();
    void api.sessionMemories(activeSessionId, false, controller.signal)
      .then(result => {
        if (
          !controller.signal.aborted
          && result
          && Array.isArray(result.memories)
          && Array.isArray(result.pending)
          && typeof result.total === 'number'
        ) {
          setSessionMemorySummary(result);
        }
      })
      .catch(() => { /* 角标静默降级，打开抽屉后仍可查看状态并重试。 */ });
    return () => controller.abort();
  }, [activeSessionId, loadingHistory, committedMemoryWrites, chat.busy]);
  useEffect(() => {
    if (!activeSessionId && dialog?.kind === 'session-memories') {
      closeDialog();
    }
  }, [activeSessionId, dialog, closeDialog]);
  const titleEditor = useSessionTitleEdits(renameSession);
  const [titlePreviews, setTitlePreviews] = useState<Record<string, string>>({});
  const [shortcutOverrides, setShortcutOverrides] = useState<ShortcutOverrides>({});
  useEffect(() => {
    let active = true;
    void api.shortcutSettings()
      .then(result => { if (active) setShortcutOverrides(result.overrides ?? {}); })
      .catch(() => { /* 读取失败时沿用默认键位，设置面板仍可重新保存。 */ });
    return () => { active = false; };
  }, []);
  // 搜索命中后请求列表定位到具体消息；nonce 让同一条命中重复点击也能再次定位。
  const [locate, setLocate] = useState<{ sessionId: string; messageId: string; query?: string; nonce: number } | null>(null);
  const firstMessage = chat.messages.find(message => message.role === 'user')?.content ?? outgoing[0]?.text;
  useEffect(() => {
    const id = chat.sessionId;
    if (!id || !firstMessage) return;
    setTitlePreviews(current => current[id] === firstMessage ? current : { ...current, [id]: firstMessage });
  }, [chat.sessionId, firstMessage]);

  // 侧栏与输入框用 memo 跳过流式期间的重复渲染，这里把传给它们的回调固定下来。
  const previewTitle = useCallback((session: SessionInfo) => {
    const edit = titleEditor.edits[session.id];
    return (!edit?.error && edit?.value.trim()) || sessionPreviewTitle(session, titlePreviews[session.id]);
  }, [titleEditor.edits, titlePreviews]);
  const startNewSession = useCallback(() => {
    setLocate(null);
    void newSession();
  }, [newSession]);
  const pickSession = useCallback((id: string, messageId?: string, query?: string) => {
    if (!messageId) setLocate(null);
    void selectSession(id).then(ok => {
      if (!ok || !messageId) return;
      setLocate(current => ({ sessionId: id, messageId, query: query || undefined, nonce: (current?.nonce ?? 0) + 1 }));
    });
  }, [selectSession]);
  // 记忆溯源跳转：归档会话不在活跃列表中，先预览来源信息再打开只读 Archive 面板。
  const openMemorySource = useCallback((
    sessionId: string,
    messageId: string,
    options?: { archived?: boolean; title?: string },
  ) => {
    closeDialog();
    const showArchived = (title?: string) => {
      openDialog({
        kind: 'archive',
        focusDelete: false,
        selected: {
          id: sessionId,
          title: title || options?.title || t('Archived conversation'),
          messages: 0,
          started_at: '',
          updated_at: '',
          current: false,
        },
      });
    };
    if (options?.archived === true) {
      showArchived(options.title);
      return;
    }
    if (options?.archived === false || sessions.some(session => session.id === sessionId)) {
      pickSession(sessionId, messageId);
      return;
    }
    void api.messageContext(sessionId, messageId, undefined, true).then(
      context => {
        if (context.archived) showArchived(context.title);
        else pickSession(sessionId, messageId);
      },
      () => pickSession(sessionId, messageId),
    );
  }, [closeDialog, openDialog, pickSession, sessions, t]);
  const togglePin = useCallback((session: SessionInfo) => {
    void pinSession(session);
  }, [pinSession]);
  const requestArchive = useCallback((session: SessionInfo, trigger: HTMLButtonElement) => {
    openDialog({ kind: 'archive-confirm', session }, trigger);
  }, [openDialog]);
  const openArchive = useCallback(() => openDialog({ kind: 'archive' }), [openDialog]);
  const openBackground = useCallback(() => {
    setCompletedJob(null);
    openDialog({ kind: 'background' });
  }, [openDialog]);
  const openDocuments = useCallback(() => { void runCommand('/topics'); }, [runCommand]);
  const openCommands = useCallback(() => openDialog({ kind: 'palette' }), [openDialog]);
  const openPending = useCallback(() => openDialog({ kind: 'inbox', tab: 'facts' }), [openDialog]);
  const openSettings = useCallback(() => openDialog({ kind: 'settings', section: 'model' }), [openDialog]);
  const closeSidebar = useCallback(() => setSidebarOpen(false), [setSidebarOpen]);
  const sendMessage = useCallback((text: string, files?: File[]) => { void send(text, files); }, [send]);
  const stopReply = useCallback(() => { void stop(); }, [stop]);
  const openMoreModels = useCallback(() => openDialog({ kind: 'settings', section: 'model' }), [openDialog]);
  const settingsChanged = useCallback(() => { void refreshHealth(); }, [refreshHealth]);
  const undoDraftApplied = useCallback(() => {
    if (chat.sessionId !== null) acknowledgeDraft(chat.sessionId);
  }, [acknowledgeDraft, chat.sessionId]);

  const [theme, setTheme] = useState<ThemeMode>(readTheme);
  const themeBooted = useRef(false);
  useEffect(() => {
    // 首次加载只恢复已保存的选择，用户主动选择后才写入。
    // 未设置主题的用户不会多出主题键。
    applyTheme(theme, themeBooted.current);
    themeBooted.current = true;
    // 自动模式下，系统主题变更应即时更新界面，无需重载。
    if (theme !== 'auto') return;
    return watchSystemTheme(() => applyTheme('auto', false));
  }, [theme]);

  // Android Chrome/Edge 弹起软键盘时，键盘占位往往比隐藏底部工具栏早 1 帧（约 17ms），
  // 会先出现一帧“键盘 + 工具栏同时占位”的过矮视口，随后立刻回弹，导致输入框先上跳一下再落下。
  // 检测到视口骤然收缩（> 100px）时先暂锁旧高度等待工具栏回弹（最多 60ms），跳过中间过冲帧；
  // 布局视口与可视视口一致时清空 --app-height 交给 100% 原生同步，仅 iOS WebKit 等脱节环境写入像素高度。
  useEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    const root = document.documentElement;
    let lastHeight = Math.round(viewport.height);
    let settling: { minHeight: number; timer: number } | null = null;
    let kbMotions: Animation[] = [];
    const clearKbMotions = () => {
      for (const anim of kbMotions) anim.cancel();
      kbMotions = [];
    };
    const commit = (height: number, offsetTop: number) => {
      if (settling) {
        window.clearTimeout(settling.timer);
        settling = null;
      }
      const delta = height - lastHeight;
      lastHeight = height;
      if (Math.abs(window.innerHeight - height) <= 2 && offsetTop === 0) {
        root.style.removeProperty('--app-height');
      } else {
        root.style.setProperty('--app-height', `${height}px`);
      }
      // 跳过过冲帧后的最终落位，为移动端会话页的输入框与消息区同步补一段轻量减速缓冲，缓解 1 帧硬切感。
      if (
        Math.abs(delta) > 100 &&
        window.matchMedia?.('(max-width: 767px)').matches &&
        window.matchMedia?.('(prefers-reduced-motion: no-preference)').matches
      ) {
        clearKbMotions();
        const shift = delta < 0 ? 28 : -24;
        const targets = document.querySelectorAll<HTMLElement>(
          '.main:not(.is-empty) .composer-lane, .main:not(.is-empty) .messages-content',
        );
        for (const el of targets) {
          const anim = el.animate?.(
            [{ transform: `translateY(${shift}px)` }, { transform: 'translateY(0)' }],
            { duration: 180, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' },
          );
          if (anim) kbMotions.push(anim);
        }
      }
    };
    const apply = () => {
      // 双指缩放也会缩小可视视口，此时保留原布局，让用户能平移查看放大后的内容。
      if (viewport.scale !== 1) return;
      const height = Math.round(viewport.height);
      const offsetTop = Math.max(0, Math.round(viewport.offsetTop));
      if (settling) {
        if (height > settling.minHeight + 8) {
          commit(height, offsetTop);
          return;
        }
        settling.minHeight = Math.min(settling.minHeight, height);
        return;
      }
      if (lastHeight - height > 100 && offsetTop === 0) {
        root.style.setProperty('--app-height', `${lastHeight}px`);
        const timer = window.setTimeout(() => {
          commit(Math.round(viewport.height), Math.max(0, Math.round(viewport.offsetTop)));
        }, 60);
        settling = { minHeight: height, timer };
        return;
      }
      commit(height, offsetTop);
    };
    apply();
    window.addEventListener('resize', apply);
    viewport.addEventListener('resize', apply);
    return () => {
      if (settling) window.clearTimeout(settling.timer);
      clearKbMotions();
      window.removeEventListener('resize', apply);
      viewport.removeEventListener('resize', apply);
      root.style.removeProperty('--app-height');
    };
  }, []);

  const pendingCount = health?.pending_count ?? 0;
  const dreamState = health?.dream_state ?? 'idle';
  const maintenanceState = health?.maintenance_state ?? 'idle';
  const distillationState = health?.distillation_state ?? 'idle';
  const backupState = health?.backup_state ?? 'idle';
  const prevJobs = useRef({ dream: dreamState, maintenance: maintenanceState });
  const [completedJob, setCompletedJob] = useState<'dream' | 'maintenance' | null>(null);
  const openInbox = useCallback((tab: 'facts' | 'inferences' | 'suggestions' = 'facts') => {
    openDialog({ kind: 'inbox', tab });
  }, [openDialog]);

  useEffect(() => {
    const prev = prevJobs.current;
    const wasActive = (state: string) => state === 'running' || state === 'queued';
    const isFinished = (state: string) => state === 'idle' || state === 'completed';
    if (wasActive(prev.dream) && isFinished(dreamState)) setCompletedJob('dream');
    else if (wasActive(prev.maintenance) && isFinished(maintenanceState)) setCompletedJob('maintenance');
    prevJobs.current = { dream: dreamState, maintenance: maintenanceState };
  }, [dreamState, maintenanceState]);

  useEffect(() => {
    const activeJob = dreamState === 'running' || dreamState === 'queued'
      || maintenanceState === 'running' || maintenanceState === 'queued';
    const intervalMs = activeJob ? 4000 : 30000;
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void refreshHealth();
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [dreamState, maintenanceState, refreshHealth]);

  const jobPill = (() => {
    if (backupState === 'failed') {
      return { label: t('Backup attention'), tone: 'attention' as const, target: 'backup' as const };
    }
    if (dreamState === 'failed' || dreamState === 'paused') {
      return { label: dreamState === 'paused' ? t('Dream paused') : t('Dream attention'), tone: 'attention' as const, target: 'dream' as const };
    }
    if (maintenanceState === 'failed') {
      return { label: t('Maintenance attention'), tone: 'attention' as const, target: 'maintenance' as const };
    }
    if (distillationState === 'failed') {
      return { label: t('Distillation attention'), tone: 'attention' as const, target: 'distillation' as const };
    }
    if (dreamState === 'running' || dreamState === 'queued') {
      return { label: t('Dreaming…'), tone: 'running' as const, target: 'dream' as const };
    }
    if (maintenanceState === 'running' || maintenanceState === 'queued') {
      return { label: t('Maintaining…'), tone: 'running' as const, target: 'maintenance' as const };
    }
    if (completedJob === 'dream') {
      return { label: t('Dream done'), tone: 'done' as const, target: 'dream' as const };
    }
    if (completedJob === 'maintenance') {
      return { label: t('Maintenance done'), tone: 'done' as const, target: 'maintenance' as const };
    }
    return null;
  })();

  const modalOpen = dialog !== null;
  const panel = dialog?.kind === 'panel' ? dialog.panel : null;
  const deleteTarget = dialog?.kind === 'delete' ? dialog.target : null;

  // 新建或切换会话时，桌面端在首帧绘制前把焦点直接落到新输入框且不触发外圈阴影过渡。
  // 放在 useChat() 之后的 useLayoutEffect 中，晚于弹窗关闭恢复旧焦点与移除 inert，早于绘制。
  useLayoutEffect(() => {
    if (selectionVersion === lastFocusedSelection.current) return;
    lastFocusedSelection.current = selectionVersion;
    if (modalOpen) return;
    if (!window.matchMedia('(pointer: fine)').matches) return;
    if (composerInput.current) focusComposerSilently(composerInput.current);
  }, [modalOpen, selectionVersion]);

  // 只注册一个全局监听器，快捷键绑定集中在 state/shortcuts.ts。
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || isComposing(event)) return;
      const action = matchShortcut(event, shortcutOverrides);
      if (!action) return;
      if (action === 'escape') {
        if (handleEscape()) {
          event.preventDefault();
        }
        return;
      }
      if (modalOpen) return;
      event.preventDefault();
      if (action === 'palette') {
        openDialog({ kind: 'palette' });
      } else if (action === 'newChat') {
        startNewSession();
      } else if (action === 'sidebar') {
        toggleSidebar();
      } else if (action === 'model') {
        void runCommand('/model');
      } else if (action === 'settings') {
        openDialog({ kind: 'settings', section: 'model' });
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [chat.busy, handleEscape, modalOpen, openDialog, runCommand, shortcutOverrides, startNewSession, stop, toggleSidebar]);

  return (
    <ModelCatalogCacheProvider>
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
      <SurfacePresence modal>
        {dialog?.kind === 'archive-confirm' && (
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
        )}
        {dialog?.kind === 'palette' && (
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
        )}
        {dialog?.kind === 'confirm' && (
          <DialogBoundary key="command-confirm" onDismiss={closeDialog}>
            <ConfirmDialog
              message={dialog.message}
              onConfirm={() => void confirmCommand()}
              onCancel={closeDialog}
            />
          </DialogBoundary>
        )}
        {dialog?.kind === 'archive' && (
          <DialogBoundary key="archive" onDismiss={closeDialog}>
            <Suspense fallback={<PanelLoading />}>
              <ArchivePanel initialSelected={dialog.selected} focusDelete={dialog.focusDelete !== false} onClose={closeDialog}
                onRestore={refreshSessions} onDelete={requestDeleteSession} />
            </Suspense>
          </DialogBoundary>
        )}
        {deleteTarget && (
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
        )}
        {dialog?.kind === 'settings' && (
          <DialogBoundary key="settings" onDismiss={closeDialog}>
            <Suspense fallback={<PanelLoading />}>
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
            </Suspense>
          </DialogBoundary>
        )}
        {dialog?.kind === 'inbox' && (
          <DialogBoundary key="inbox" onDismiss={closeDialog}>
            <Suspense fallback={<PanelLoading />}>
              <InboxPanel
                initialTab={dialog.tab}
                onClose={closeDialog}
                onChanged={() => { void refreshHealth(); }}
              />
            </Suspense>
          </DialogBoundary>
        )}
        {dialog?.kind === 'background' && (
          <DialogBoundary key="background" onDismiss={closeDialog}>
            <Suspense fallback={<PanelLoading />}>
              <BackgroundPanel
                onClose={closeDialog}
                onChanged={() => { void refreshHealth(); }}
              />
            </Suspense>
          </DialogBoundary>
        )}
        {dialog?.kind === 'session-memories' && activeSessionId && (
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
        )}
        {panel && ('rows' in panel ? (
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
        ))}
      </SurfacePresence>
    </ModelCatalogCacheProvider>
  );
}
