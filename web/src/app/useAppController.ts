import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from 'react';
import { api } from '../api/client';
import { panelFor } from '../features/commands/commands';
import { isMemoryWriteCommit } from '../features/chat/chat';
import type { MeterReading } from '../features/chat/ContextMeter';
import { flushDrafts, loadDrafts } from '../features/chat/drafts';
import { useChat } from '../features/chat/useChat';
import { sessionPreviewTitle, useSessionTitleEdits } from '../features/sessions/SessionTitle';
import { tNow, useT } from '../shared/i18n';
import { installPreloadErrorListener } from '../shared/preloadError';
import { isComposing, matchShortcut, type ShortcutOverrides } from '../shared/shortcuts';
import { applyTheme, readTheme, watchSystemTheme, type ThemeMode } from '../shared/theme';
import type { SessionInfo, SessionMemoryChangesResponse } from '../types';

export async function readTopicPanel(line: string, session: string | null) {
  const response = await api.runCommand({ line, session_id: session, confirmed: false });
  const panel = panelFor(response);
  if (panel && 'kind' in panel && panel.kind === 'topics') return panel;
  throw new Error(response.message || tNow('Could not read topics.'));
}

// Move only the composer when crossing between home and a chat, without reflowing messages.
export function useComposerTransition(home: boolean, selectionVersion: number) {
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

export function focusComposerSilently(input: HTMLTextAreaElement) {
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

export function useVisualViewport(enabled = true) {
  // Android Chrome/Edge 弹起与收起软键盘时，键盘占位变化往往比 52px 底部工具栏显隐早 1 帧（约 14–17ms）：
  // - 弹起时先出现“键盘已占位 + 工具栏尚未隐藏”的过矮帧（如 651 -> 334），14ms 后回弹至 386；
  // - 收起时先出现“键盘已撤离 + 工具栏尚未回显”的过高帧（如 386 -> 703），16ms 后回落至 651（导致首页 logo 先冲低再往上弹回）。
  // 检测到任意方向的视口骤变（|Δ| > 100px）且无顶部偏移时，先暂锁旧高度等待工具栏同步（最多 65ms），跳过中间过冲帧；
  // 布局视口与可视视口一致时清空 --app-height 交给 100% 原生同步，仅 iOS WebKit 等脱节环境写入像素高度。
  useEffect(() => {
    if (!enabled) return;
    const viewport = window.visualViewport;
    if (!viewport) return;
    const root = document.documentElement;
    let lastWidth = Math.round(viewport.width);
    let lastHeight = Math.round(viewport.height);
    let settling: {
      mode: 'shrink' | 'expand';
      extremeHeight: number;
      timer: number;
    } | null = null;
    let kbMotions: Animation[] = [];
    const clearKbMotions = () => {
      for (const anim of kbMotions) anim.cancel();
      kbMotions = [];
    };
    const clearSettling = () => {
      if (!settling) return;
      window.clearTimeout(settling.timer);
      settling = null;
    };
    const commit = (height: number, offsetTop: number) => {
      clearSettling();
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
          '.main:not(.is-empty) .composer-lane, .main:not(.is-empty) .m-composer-dock, .main:not(.is-empty) .messages-content',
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
      const width = Math.round(viewport.width);
      const height = Math.round(viewport.height);
      const offsetTop = Math.max(0, Math.round(viewport.offsetTop));
      // 横竖屏切换改变视口宽度时直接落位，不按键盘过冲暂锁。
      if (Math.abs(width - lastWidth) > 20) {
        lastWidth = width;
        commit(height, offsetTop);
        return;
      }
      if (settling) {
        if (settling.mode === 'shrink') {
          if (height > settling.extremeHeight + 8) {
            commit(height, offsetTop);
            return;
          }
          settling.extremeHeight = Math.min(settling.extremeHeight, height);
          return;
        }
        // expand 模式：等待底部工具栏回显使视口从过冲高点回落（如 703 -> 651）后立即一次落位。
        if (height < settling.extremeHeight - 8) {
          commit(height, offsetTop);
          return;
        }
        settling.extremeHeight = Math.max(settling.extremeHeight, height);
        return;
      }
      const delta = height - lastHeight;
      if (Math.abs(delta) > 100 && offsetTop === 0) {
        root.style.setProperty('--app-height', `${lastHeight}px`);
        const timer = window.setTimeout(() => {
          commit(Math.round(viewport.height), Math.max(0, Math.round(viewport.offsetTop)));
        }, 65);
        settling = {
          mode: delta < 0 ? 'shrink' : 'expand',
          extremeHeight: height,
          timer,
        };
        return;
      }
      commit(height, offsetTop);
    };
    apply();
    window.addEventListener('resize', apply);
    viewport.addEventListener('resize', apply);
    return () => {
      clearSettling();
      clearKbMotions();
      window.removeEventListener('resize', apply);
      viewport.removeEventListener('resize', apply);
      root.style.removeProperty('--app-height');
    };
  }, [enabled]);
}

type ShortcutDialog = { kind: 'palette' } | { kind: 'settings'; section: 'model' };

interface DesktopShortcutOptions {
  shortcutOverrides: ShortcutOverrides;
  modalOpen: boolean;
  handleEscape: () => boolean;
  openDialog: (dialog: ShortcutDialog) => void;
  runCommand: (line: string) => unknown;
  startNewSession: () => void;
  toggleSidebar: () => void;
}

// 只注册一个全局监听器，快捷键绑定集中在 shared/shortcuts.ts；仅桌面壳层调用。
export function useDesktopShortcuts({
  shortcutOverrides,
  modalOpen,
  handleEscape,
  openDialog,
  runCommand,
  startNewSession,
  toggleSidebar,
}: DesktopShortcutOptions) {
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
  }, [handleEscape, modalOpen, openDialog, runCommand, shortcutOverrides, startNewSession, toggleSidebar]);
}

export function useDesktopComposerFocus(
  composerInput: RefObject<HTMLTextAreaElement | null>,
  modalOpen: boolean,
  selectionVersion: number,
) {
  const lastFocusedSelection = useRef(0);

  // 新建或切换会话时，桌面端在首帧绘制前把焦点直接落到新输入框且不触发外圈阴影过渡。
  // 放在 useChat() 之后的 useLayoutEffect 中，晚于弹窗关闭恢复旧焦点与移除 inert，早于绘制。
  useLayoutEffect(() => {
    if (selectionVersion === lastFocusedSelection.current) return;
    lastFocusedSelection.current = selectionVersion;
    if (modalOpen) return;
    if (!window.matchMedia('(pointer: fine)').matches) return;
    if (composerInput.current) focusComposerSilently(composerInput.current);
  }, [composerInput, modalOpen, selectionVersion]);
}

export function useAppController() {
  const t = useT();
  const picker = useRef<HTMLInputElement>(null);
  const sessionMemoryPillRef = useRef<HTMLButtonElement>(null);
  const drafts = useRef(loadDrafts());
  const meterReading = useRef<MeterReading | null>(null);
  const composerInput = useRef<HTMLTextAreaElement | null>(null);
  const initialFocusHandled = useRef(false);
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
  const outgoing = preview ? [] : deliveries.items.filter(item => (item.displaySessionId ?? item.sessionId) === chat.sessionId);
  const home = chat.sessionId === null && chat.messages.length === 0 && !loadingHistory && !outgoing.length;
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
  const [completedJob, setCompletedJob] = useState<'dream' | 'maintenance' | null>(null);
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
  const openMoreModels = useCallback(
    () => openDialog({ kind: 'settings', section: { section: 'model', direct: true } }),
    [openDialog],
  );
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

  const pendingCount = health?.pending_count ?? 0;
  const dreamState = health?.dream_state ?? 'idle';
  const maintenanceState = health?.maintenance_state ?? 'idle';
  const distillationState = health?.distillation_state ?? 'idle';
  const backupState = health?.backup_state ?? 'idle';
  const prevJobs = useRef({ dream: dreamState, maintenance: maintenanceState });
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

  return {
    t,
    picker,
    sessionMemoryPillRef,
    drafts,
    meterReading,
    composerInput,
    onComposerMount,
    preloadStale,
    setPreloadStale,
    openFiles,
    chat,
    preview,
    messageEdit,
    outgoing,
    home,
    currentSession,
    activeSessionId,
    title,
    sessionMemorySummary,
    setSessionMemorySummary,
    titleEditor,
    shortcutOverrides,
    setShortcutOverrides,
    locate,
    previewTitle,
    startNewSession,
    pickSession,
    openMemorySource,
    togglePin,
    requestArchive,
    openArchive,
    openBackground,
    openDocuments,
    openCommands,
    openPending,
    openSettings,
    openInbox,
    closeSidebar,
    sendMessage,
    stopReply,
    openMoreModels,
    settingsChanged,
    undoDraftApplied,
    theme,
    setTheme,
    pendingCount,
    jobPill,
    completedJob,
    setCompletedJob,
    modalOpen,
    panel,
    deleteTarget,
    loadingHistory,
    sendAfterSelection,
    composerDraftId,
    selectionVersion,
    cachedSelection,
    sendRevision,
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
    dialog,
    openDialog,
    closeDialog,
    confirmCommand,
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
  };
}

export type AppController = ReturnType<typeof useAppController>;