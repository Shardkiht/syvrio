import { describeError, describeMessage, ErrorCode } from '../../shared/errors';
import { tNow } from '../../shared/i18n';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, ApiError, NetworkError, newRequestId, promoteQueuedTurn, removeQueuedTurn, resumeQueuedTurns, retryTurn, submitChat, updateQueuedTurn, type TurnReceipt } from '../../api/client';
import { useDialogNavigation, type DeleteTarget } from '../commands/useDialogNavigation';
import { useDeliveries, type Delivery } from './useDeliveries';
import { useSessionActivity } from '../sessions/useSessionActivity';
import { useSessionNavigation } from '../sessions/useSessionNavigation';
import { useSelectionHistory } from '../sessions/useSelectionHistory';
import { useTurnStream } from './useTurnStream';
import {
  addInfo,
  buildAttemptMessage,
  initialChatState,
  findLastUserMessage,
  replaceTurnAttempt,
  toggleSegment,
  type ChatState,
  type ReplyMessage,
} from './chat';
import { isCommandLine, panelFor, resultPanelFor, readPanelTitle, panelMatches, type PendingAction, type ReviewPanel, type TopicsPanel } from '../commands/commands';
import { cachedTopics, saveTopics } from '../commands/topicsCache';
import { cachedReview, saveReview } from '../commands/reviewCache';
import type { CommandInfo, CompactionPhase, ContextUsage, HealthResponse, SessionInfo } from '../../types';

import { readEditFiles, saveEditFiles } from './editFiles';
import { forgetEdit, loadEdits, missingFiles, persistEdit, tabOnly, type EditedDraft, type FailedEdit } from './editRecovery';

type MessageAction = { sessionId: string; messageId: string };
type PendingInsert = {
  id: string;
  sessionId: string | null;
  turnId: number;
  text: string;
  queuedTurnId?: number;
  inFlight: boolean;
  returning?: boolean;
};

const BUSY_QUEUE_INTERVAL = 1_000;
const IDLE_QUEUE_INTERVAL = 10_000;
const SESSIONS_PAGE_SIZE = 100;
const SESSIONS_MAX_LOADED = 500;
// 与 CSS --queue-motion-duration (440ms) 对齐并预留 80ms 缓冲，确保退回气泡完全折叠为 0px 后再卸载。
const RETURN_CLEANUP_MS = 520;

export function useChat(openFiles?: () => void, assignDraft?: (blankId: string, sessionId: string) => void) {
  const [chat, setChat] = useState<ChatState>(initialChatState);
  const chatRef = useRef<ChatState>(chat);
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const sessionsRef = useRef<SessionInfo[]>([]);
  const [sessionsLoading, setSessionsLoading] = useState(true);
  const [sessionsError, setSessionsError] = useState<string | null>(null);
  const [sessionsHasMore, setSessionsHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadMoreError, setLoadMoreError] = useState<string | null>(null);
  const sessionsLimitRef = useRef(SESSIONS_PAGE_SIZE);
  const sessionsRequestVersion = useRef(0);
  const loadingMoreRef = useRef(false);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [usage, setUsage] = useState<{ sessionId: string | null; value: ContextUsage | null }>();
  const [compaction, setCompaction] = useState<CompactionPhase | null>(null);
  const [historyRevision, setHistoryRevision] = useState(0);
  const [online, setOnlineState] = useState(true);
  const onlineRef = useRef(true);
  const needsForegroundRefresh = useRef(false);
  const setOnline = useCallback((value: boolean) => {
    onlineRef.current = value;
    setOnlineState(value);
  }, []);
  const [sidebarOpen, setSidebarOpen] = useState(() => {
    // 桌面端沿用上次选择，移动端抽屉初始总是关闭。
    if (window.innerWidth < 768) return false;
    try {
      const stored = window.localStorage.getItem('syvrio.sidebar');
      if (stored === 'open') return true;
      if (stored === 'closed') return false;
    } catch {
      // 本地存储不可用时，按默认宽度处理。
    }
    return true;
  });
  useEffect(() => {
    if (window.innerWidth < 768) return;
    try {
      window.localStorage.setItem('syvrio.sidebar', sidebarOpen ? 'open' : 'closed');
    } catch {
      // 存储不可用时仍保留当前界面状态。
    }
  }, [sidebarOpen]);
  const [catalog, setCatalog] = useState<CommandInfo[]>([]);
  const { dialog, open, close, setPanel, setDialog } = useDialogNavigation();
  const confirm = dialog?.kind === 'confirm' ? dialog : null;
  const deleteTarget = dialog?.kind === 'delete' ? dialog.target : null;
  const [sendRevision, setSendRevision] = useState(0);
  const [focusSignal, setFocusSignal] = useState(0);
  const [queued, setQueued] = useState<TurnReceipt[]>([]);
  const queueRef = useRef<TurnReceipt[]>([]);
  const changeQueue = useCallback((items: TurnReceipt[]) => {
    queueRef.current = items;
    setQueued(items);
  }, []);
  const [pendingInserts, setPendingInserts] = useState<PendingInsert[]>([]);
  const pendingInsertsRef = useRef<PendingInsert[]>([]);
  const insertSeq = useRef(0);
  const requeueSyncs = useRef<Map<number, Promise<void>>>(new Map());
  const returnTimers = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());
  useEffect(() => {
    const timers = returnTimers.current;
    return () => {
      for (const timer of timers) clearTimeout(timer);
      timers.clear();
    };
  }, []);
  const updatePendingInserts = useCallback((fn: (prev: PendingInsert[]) => PendingInsert[]) => {
    const next = fn(pendingInsertsRef.current);
    pendingInsertsRef.current = next;
    setPendingInserts(next);
  }, []);
  const addPendingInsert = useCallback((entry: Omit<PendingInsert, 'id' | 'inFlight'>) => {
    const id = `insert-${++insertSeq.current}`;
    updatePendingInserts(prev => [...prev, { ...entry, id, inFlight: true }]);
    return id;
  }, [updatePendingInserts]);
  const settlePendingInsert = useCallback((id: string) => {
    updatePendingInserts(prev => prev.map(item => (item.id === id ? { ...item, inFlight: false } : item)));
  }, [updatePendingInserts]);
  const removePendingInsert = useCallback((id: string) => {
    updatePendingInserts(prev => (prev.some(item => item.id === id) ? prev.filter(item => item.id !== id) : prev));
  }, [updatePendingInserts]);
  const clearPendingInserts = useCallback(() => {
    for (const timer of returnTimers.current) clearTimeout(timer);
    returnTimers.current.clear();
    requeueSyncs.current.clear();
    if (!pendingInsertsRef.current.length) return;
    pendingInsertsRef.current = [];
    setPendingInserts([]);
  }, []);
  const markPendingReturning = useCallback((matcher: (item: PendingInsert) => boolean) => {
    const targets = pendingInsertsRef.current
      .filter(item => !item.returning && matcher(item))
      .map(item => item.id);
    if (!targets.length) return;
    const targetSet = new Set(targets);
    const animateReturn = Boolean(window.matchMedia?.('(prefers-reduced-motion: no-preference)').matches);
    if (!animateReturn) {
      updatePendingInserts(prev => prev.filter(item => !targetSet.has(item.id)));
      return;
    }
    updatePendingInserts(prev => prev.map(item => (
      targetSet.has(item.id) ? { ...item, inFlight: false, returning: true } : item
    )));
    const timer = setTimeout(() => {
      returnTimers.current.delete(timer);
      updatePendingInserts(prev => prev.filter(item => !targetSet.has(item.id)));
    }, RETURN_CLEANUP_MS);
    returnTimers.current.add(timer);
  }, [updatePendingInserts]);
  const streamSettledRef = useRef<() => Promise<void> | undefined>(() => undefined);
  const finishRequeuedTurn = useCallback(async (turnId: number, version: number) => {
    // 同一被停止回合的多条待插队请求共享一次收尾：先等取消流并行拉完历史与队列并同帧提交，
    // 避免队列条与历史刷新分帧抵达造成抽动；若流未在途则直接同步队列并同帧启动回落。
    let sync = requeueSyncs.current.get(turnId);
    if (!sync) {
      sync = (async () => {
        const settling = streamSettledRef.current();
        if (settling) {
          await Promise.race([settling, new Promise<void>(resolve => setTimeout(resolve, 180))]);
        }
        const stillPending = () => pendingInsertsRef.current.some(item => item.turnId === turnId && !item.returning);
        if (stillPending() && version === navigationVersion.current) {
          await syncRef.current().catch(() => undefined);
        }
        if (stillPending()) {
          markPendingReturning(item => item.turnId === turnId);
        }
      })().finally(() => {
        if (requeueSyncs.current.get(turnId) === sync) {
          requeueSyncs.current.delete(turnId);
        }
      });
      requeueSyncs.current.set(turnId, sync);
    }
    await sync;
  }, [markPendingReturning]);
  const consumePendingInsert = useCallback((sessionId: string | null, text: string) => {
    const items = pendingInsertsRef.current;
    if (!items.length) return undefined;
    const trimmed = text.trim();
    let index = items.findIndex(item => !item.returning && item.sessionId === sessionId && item.text.trim() === trimmed);
    if (index < 0) index = items.findIndex(item => !item.returning && item.sessionId === sessionId);
    if (index < 0) return undefined;
    const matched = items[index];
    updatePendingInserts(prev => prev.filter(item => item.id !== matched.id));
    if (matched.queuedTurnId != null) {
      changeQueue(queueRef.current.filter(entry => entry.turn_id !== matched.queuedTurnId));
    }
    return matched.id;
  }, [changeQueue, updatePendingInserts]);
  const serverQueueBusy = useRef(false);
  const accelerateQueuePolling = useRef<() => void>(() => {});
  const [queuePaused, setQueuePaused] = useState(false);
  const [undoDrafts, setUndoDrafts] = useState<Record<string, string>>({});
  const acknowledgeDraft = useCallback((sessionId: string) => {
    setUndoDrafts((drafts) => {
      const next = { ...drafts };
      delete next[sessionId];
      return next;
    });
  }, []);
  const [failedEdits, setFailedEdits] = useState(loadEdits);
  const failedEditsRef = useRef(failedEdits);
  const offlineRecoverySession = useRef<string | null>(null);
  const startupSessionRef = useRef<string | null>(null);
  const healthInFlight = useRef<Promise<void> | null>(null);
  const showFailedEdit = useCallback((edit: FailedEdit) => {
    failedEditsRef.current = { ...failedEditsRef.current, [edit.sessionId]: edit };
    setFailedEdits(failedEditsRef.current);
  }, []);
  const failedEdit = chat.sessionId ? failedEdits[chat.sessionId] : undefined;
  const savedDraft = failedEdit?.draft;
  useEffect(() => {
    if (!failedEdit || !savedDraft?.editId || savedDraft.files || !savedDraft.filesStored) return;
    let current = true;
    void readEditFiles(savedDraft.editId, savedDraft.attachments).then(files => {
      if (current && failedEditsRef.current[failedEdit.sessionId] === failedEdit) {
        showFailedEdit({ ...failedEdit, draft: { ...savedDraft, files } });
      }
    }).catch(() => {
      if (current && failedEditsRef.current[failedEdit.sessionId] === failedEdit) {
        showFailedEdit({ ...failedEdit, draft: { ...savedDraft, filesStored: false }, warning: missingFiles });
      }
    });
    return () => { current = false; };
  }, [failedEdit, savedDraft, showFailedEdit]);
  const syncRef = useRef<() => Promise<void>>(async () => {});
  const revision = useRef<{ session: string | null; value: number } | null>(null);
  const navigationVersion = useRef(0);
  const navigationHistory = useRef<Promise<void> | null>(null);
  const sessionsVersion = useRef(0);
  const pinQueue = useRef(new Map<string, { version: number; tail: Promise<void> }>());
  const commandSequence = useRef(0);
  const commandWaitingForSwitch = useRef<number | null>(null);

  // 跨入移动端宽度时收起抽屉，避免桌面窗口缩窄后遮罩仍覆盖对话。
  useEffect(() => {
    let wide = window.innerWidth >= 768;
    const onResize = () => {
      const nextWide = window.innerWidth >= 768;
      if (nextWide !== wide) {
        wide = nextWide;
        setSidebarOpen(nextWide);
      }
    };
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  const update = useCallback((fn: (prev: ChatState) => ChatState) => {
    const next = fn(chatRef.current);
    if (next.sessionId !== chatRef.current.sessionId) {
      try {
        if (next.sessionId) window.sessionStorage.setItem('syvrio.session', next.sessionId);
        else window.sessionStorage.removeItem('syvrio.session');
      } catch { /* 本地存储不可用时仍可浏览。 */ }
    }
    chatRef.current = next;
    setChat(next);
  }, []);

  // 顶部错误条的可重试动作：登记失败操作的恢复入口，Retry 点击后执行。
  const errorRetry = useRef<(() => void) | null>(null);
  const [errorRetryable, setErrorRetryable] = useState(false);
  const refreshSessionsRef = useRef<() => Promise<void>>(async () => {});
  const stopRef = useRef<() => void>(() => {});
  const pinSessionRef = useRef<(session: SessionInfo) => void>(() => {});
  const archiveSessionRef = useRef<(session: SessionInfo) => void>(() => {});
  const catalogStale = useRef(false);
  const setRetry = useCallback((fn: (() => void) | null) => {
    errorRetry.current = fn;
    setErrorRetryable(fn !== null);
  }, []);
  const setErrorState = useCallback((message: string, retry: (() => void) | null = null) => {
    errorRetry.current = retry;
    setErrorRetryable(retry !== null);
    update(prev => ({ ...prev, error: message }));
  }, [update]);
  const clearErrorState = useCallback(() => {
    errorRetry.current = null;
    setErrorRetryable(false);
    update(prev => (prev.error ? { ...prev, error: null } : prev));
  }, [update]);

  const refreshSessions = useCallback(async () => {
    const version = ++sessionsVersion.current;
    const limit = Math.min(sessionsLimitRef.current, SESSIONS_MAX_LOADED);
    try {
      const result = await api.listSessions(0, limit);
      if (version !== sessionsVersion.current) return;
      sessionsRef.current = result.items;
      setSessions(result.items);
      setSessionsHasMore(Boolean(result.has_more));
      setSessionsError(null);
      setSessionsLoading(false);
      setOnline(true);
      if (chatRef.current.error === 'Could not refresh conversations.' || chatRef.current.error === 'Could not reach the backend.') {
        clearErrorState();
      }
    } catch (error) {
      if (version !== sessionsVersion.current) return;
      if (document.visibilityState === 'hidden') {
        needsForegroundRefresh.current = true;
        return;
      }
      setOnline(false);
      setSessionsError(describeError(error));
      setErrorState('Could not refresh conversations.', () => void refreshSessionsRef.current());
    }
  }, [clearErrorState, setErrorState, setOnline]);
  refreshSessionsRef.current = refreshSessions;

  const loadMoreSessions = useCallback(async () => {
    if (loadingMoreRef.current) return;
    if (!sessionsHasMore) return;
    const version = ++sessionsRequestVersion.current;
    loadingMoreRef.current = true;
    setLoadingMore(true);
    setLoadMoreError(null);
    try {
      const offset = sessionsRef.current.length;
      const result = await api.listSessions(offset, SESSIONS_PAGE_SIZE);
      if (version !== sessionsRequestVersion.current) return;
      setSessions(rows => {
        const known = new Set(rows.map(row => row.id));
        const fresh = result.items.filter(item => !known.has(item.id));
        const next = [...rows, ...fresh];
        sessionsRef.current = next;
        return next;
      });
      sessionsLimitRef.current = Math.min(offset + SESSIONS_PAGE_SIZE, SESSIONS_MAX_LOADED);
      setSessionsHasMore(Boolean(result.has_more));
    } catch (error) {
      if (version !== sessionsRequestVersion.current) return;
      setLoadMoreError(describeError(error));
    } finally {
      if (version === sessionsRequestVersion.current) {
        loadingMoreRef.current = false;
        setLoadingMore(false);
      }
    }
  }, [sessionsHasMore]);

  const { replyingSessionIds, readQueue } = useSessionActivity(sessions, refreshSessions);

  const renameSession = useCallback(async (id: string, title: string) => {
    await api.renameSession(id, title);
    ++sessionsVersion.current;
    setSessions(rows => {
      const next = rows.map(row => row.id === id ? { ...row, title, title_pending: false } : row);
      sessionsRef.current = next;
      return next;
    });
  }, []);

  const refreshHealth = useCallback(() => {
    if (healthInFlight.current) return healthInFlight.current;
    const task = (async () => {
      try {
        const next = await api.health();
        setHealth(prev => (prev && JSON.stringify(prev) === JSON.stringify(next) ? prev : next));
        setOnline(true);
        if (chatRef.current.error === 'Could not reach the backend.') clearErrorState();
      } catch {
        // 探测失败时保留上次的标签，输入框仍可用。
      }
    })();
    healthInFlight.current = task;
    void task.finally(() => {
      if (healthInFlight.current === task) healthInFlight.current = null;
    });
    return task;
  }, [clearErrorState, setOnline]);

  const [usageRevision, setUsageRevision] = useState(0);
  const onContextRefresh = useCallback(() => setUsageRevision(value => value + 1), []);

  useEffect(() => {
    if (!health || compaction === 'failed') return;
    const controller = new AbortController();
    void api.contextUsage(chat.sessionId, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) {
          setUsage({ sessionId: chat.sessionId, value: value.session_id === chat.sessionId ? value : null });
        }
      })
      .catch(() => { if (!controller.signal.aborted) setUsage({ sessionId: chat.sessionId, value: null }); });
    return () => controller.abort();
  }, [chat.sessionId, chat.busy, historyRevision, usageRevision, health, compaction]);

  useEffect(() => {
    if (compaction !== 'done' && compaction !== 'failed') return;
    const timer = setTimeout(() => setCompaction(null), 2200);
    return () => clearTimeout(timer);
  }, [compaction]);

  const toggleChat = useCallback((id: string) => update(prev => toggleSegment(prev, id)), [update]);
  const onHistoryRefresh = useCallback(() => setHistoryRevision(value => value + 1), []);
  const { preview, startPreview, finishPreview, togglePreview, switchHistory, remember, updateCachedSnapshot, forget, loadSelectionHistory,
    reloadHistory, fetchHistorySnapshot, invalidateHistoryRefresh, committedKey, blankDraftId, loadingHistory, cachedSelection } =
    useSelectionHistory(chatRef, navigationVersion, navigationHistory, update, onHistoryRefresh, setRetry);

  const [switchingAttempt, setSwitchingAttempt] = useState<{ turnRoot: string; targetId: string } | null>(null);
  const [attemptErrors, setAttemptErrors] = useState<Record<string, string>>({});
  const attemptRequests = useRef(new Map<string, { token: number; controller: AbortController }>());
  const attemptSeq = useRef(0);
  const clearAttemptState = useCallback(() => {
    for (const entry of attemptRequests.current.values()) entry.controller.abort();
    attemptRequests.current.clear();
    setSwitchingAttempt(null);
    setAttemptErrors({});
  }, []);
  useEffect(() => clearAttemptState, [clearAttemptState]);

  const settleCancelledRef = useRef<(sessionId: string) => Promise<{ reloaded: boolean; queueSynced: boolean }>>(
    async () => ({ reloaded: false, queueSynced: false }),
  );
  const onCancelledSettled = useCallback((sessionId: string) => settleCancelledRef.current(sessionId), []);

  const { stream, detach, observe, trackDelivery } = useTurnStream({
    chat: chatRef, selectionHistory: navigationHistory, syncQueue: syncRef, update,
    refreshSessions, reloadHistory, invalidateHistoryRefresh, setCompaction, setOnline,
    onContextRefresh,
    onMessageInserted: consumePendingInsert,
    onCancelledSettled,
  });
  streamSettledRef.current = () => stream.current?.settled;

  const onRequested = useCallback((id: string | null, waiting: boolean) => {
    startPreview(id, waiting);
    if (window.innerWidth < 768) setSidebarOpen(false);
  }, [startPreview]);

  const currentSession = useCallback(() => chatRef.current.sessionId, []);
  const deliveryFailed = useCallback((error: unknown) => {
    if (error instanceof NetworkError) setOnline(false);
    setErrorState(describeError(error), null);
  }, [setOnline, setErrorState]);
  const onSelected = useCallback((sessionId: string | null, latest: boolean, confirmed?: ChatState) => {
    // 后端提交当前视图的新绑定后才解除原关联。
    ++navigationVersion.current;
    detach();
    navigationHistory.current = null;
    offlineRecoverySession.current = null;
    revision.current = null;
    changeQueue([]);
    clearPendingInserts();
    clearAttemptState();
    setQueuePaused(false);
    const keepWaitingPanel = commandWaitingForSwitch.current === commandSequence.current;
    setDialog(current => {
      if (current?.kind === 'confirm') return null;
      if (current?.kind !== 'panel') return current;
      const p = current.panel;
      return keepWaitingPanel || 'rows' in p || ('kind' in p && p.kind === 'topics') ? current : null;
    });
    setCompaction(null);
    const prior = latest ? finishPreview(true) : undefined;
    const snapshot = confirmed ?? prior;
    update(() => snapshot?.sessionId === sessionId ? snapshot : { ...initialChatState, sessionId });
    if (sessionId !== null && latest && !confirmed) loadSelectionHistory(sessionId);
  }, [changeQueue, clearAttemptState, clearPendingInserts, detach, finishPreview, loadSelectionHistory, setDialog, update]);
  const onNavigationFailure = useCallback((error: unknown) => {
    finishPreview(false);
    const selected = chatRef.current;
    if (selected.sessionId && !selected.messages.length && !stream.current && !navigationHistory.current) {
      loadSelectionHistory(selected.sessionId);
    }
    setErrorState(describeError(error), null);
  }, [finishPreview, loadSelectionHistory, setErrorState, stream]);
  const onNavigationSettled = useCallback(() => {
    void refreshSessions();
    void syncRef.current().catch(() => undefined);
  }, [refreshSessions]);
  const { navigation, navigate, queueSubmission, submitWhenSelected, editing, beginEdit, undoing, checkingSelection, reconcileSelection } = useSessionNavigation({
    currentSession, onRequested, switchHistory, onSelected, onFailure: onNavigationFailure, onSettled: onNavigationSettled, onDeliveryError: deliveryFailed,
  });

  const openReview = useCallback(async (kind: ReviewPanel['kind']) => {
    const sequence = ++commandSequence.current;
    const opening: ReviewPanel = {
      kind, title: kind === 'pending' ? 'Pending review' : 'Inference review',
      rows: [], count: 0, ...cachedReview(kind), loading: true,
    };
    setPanel(opening);
    try {
      // 两份列表均属于 Vault，等待切换会话时也可读取。
      const result = await api.runCommand({ line: '/' + kind, session_id: null, confirmed: false });
      const next = panelFor(result);
      if (result.status !== 'ok' || !next || !('rows' in next) || next.kind !== kind) {
        throw new Error(describeMessage(result.message, result.code, result.params) || 'Unable to load the list.');
      }
      if (sequence !== commandSequence.current) return;
      saveReview(kind, { rows: next.rows, count: next.count });
      setPanel(current => current === opening ? next : current);
    } catch (error) {
      if (sequence !== commandSequence.current) return;
      const loadError = describeError(error);
      setPanel(current => current === opening ? { ...opening, loading: false, loadError } : current);
    }
  }, [setPanel]);

  // 与 openReview 同构：缓存列表先行显示，后台重新拉取并覆盖，保证新内容及时刷新。
  const openTopics = useCallback(async () => {
    const sequence = ++commandSequence.current;
    const cached = cachedTopics();
    const opening: TopicsPanel = { kind: 'topics', topics: cached, loading: true };
    setPanel(opening);
    try {
      // 列表属于 Vault，等待切换会话时也可读取。
      const result = await api.runCommand({ line: '/topics', session_id: null, confirmed: false });
      const next = panelFor(result);
      if (result.status !== 'ok' || !next || !('topics' in next) || next.kind !== 'topics' || !next.topics) {
        throw new Error(describeMessage(result.message, result.code, result.params) || 'Unable to load the list.');
      }
      if (sequence !== commandSequence.current) return;
      saveTopics(next.topics);
      setPanel(current => current === opening ? { kind: 'topics', topics: next.topics } : current);
    } catch (error) {
      if (sequence !== commandSequence.current) return;
      const loadError = describeError(error);
      setPanel(current => current === opening ? { kind: 'topics', topics: cached, loading: false, loadError } : current);
    }
  }, [setPanel]);

  const runCommand = useCallback(async (
    line: string,
    confirmed = false,
    review?: { kind: ReviewPanel['kind']; text?: string },
    messageAction?: MessageAction,
  ) => {
    const requestLine = line.trim();
    if (!requestLine) return;
    const bare = requestLine.toLowerCase();
    if (bare === '/pending') {
      return openReview('pending');
    }
    if (bare === '/topics') {
      return openTopics();
    }
    // Documents 打开期间，Profile 与 Inferences 在窗口内切换页签，不再另开弹窗。
    const documentTab = bare === '/profile' ? 'profile' : bare === '/inferences' ? 'inferences' : null;
    if (documentTab && dialog?.kind === 'panel' && 'kind' in dialog.panel && dialog.panel.kind === 'topics') {
      setPanel(current => current && 'kind' in current && current.kind === 'topics'
        ? { ...current, view: documentTab } : current);
      return;
    }
    if (bare === '/inferences' || bare === '/profile') {
      // 独立命令直达 Documents 对应页签，目录列表随窗口加载。
      setPanel({ kind: 'topics', view: bare === '/profile' ? 'profile' : 'inferences' });
      return;
    }
    // 原生文件选择器必须在键盘或指针事件触发时打开。
    const native = catalog.find((entry) => entry.support === 'client' && entry.intent === 'pick_attachments'
      && requestLine.toLowerCase() === '/' + entry.name);
    if (native && openFiles) {
      openFiles();
      return;
    }
    if (bare === '/new') {
      await navigate(null, requestLine);
      return;
    }
    const sequence = ++commandSequence.current;
    const settingsSections = { '/model': 'model', '/think': 'thinking', '/context': 'context' } as const;
    if (bare === '/model' || bare === '/think' || bare === '/context') {
      open({ kind: 'settings', section: settingsSections[bare] });
      return;
    }
    if (/^\/topics(?:\s|$)/i.test(requestLine)) {
      // 立即打开浏览面板，由面板载入共享命令结果并处理重试。
      setPanel({ kind: 'topics', topic: requestLine.slice('/topics'.length).trim() || undefined });
      return;
    }
    const readTitle = readPanelTitle(bare);
    const trigger = document.activeElement;
    const parent = dialog?.kind === 'panel' ? dialog.panel : undefined;
    const triggerLabel = trigger?.closest('[role="dialog"]') && trigger instanceof HTMLButtonElement
      ? trigger.getAttribute('aria-label') || trigger.textContent?.trim() : undefined;
    const inDreamPanel = Boolean(parent && 'kind' in parent && parent.kind === 'dream' && (bare === '/dream' || bare === '/dream run'));
    if (bare === '/sessions') {
      setPanel({ kind: 'sessions' });
    } else if (readTitle && !(dialog?.kind === 'panel' && panelMatches(dialog.panel, readTitle))) {
      setPanel(bare === '/dream status'
        ? { kind: 'dream', state: 'loading' }
        : { title: readTitle, message: 'Loading…' });
    } else if (!readTitle && !review && !messageAction && !inDreamPanel
      && !(bare === '/undo' && !confirmed) && (confirmed || !parent)) {
      setPanel({ title: requestLine.split(/\s+/, 1)[0], message: 'Submitting…' });
    }
    const target = navigation.current;
    if (target && readTitle) commandWaitingForSwitch.current = sequence;
    const selected = target ? await target && (!navigation.current || navigation.current === target) : !checkingSelection;
    if (commandWaitingForSwitch.current === sequence) commandWaitingForSwitch.current = null;
    if (!selected) {
      if (!review && !messageAction && sequence === commandSequence.current) {
        setPanel({ title: readTitle ?? 'Command not sent', message: 'The conversation changed. Try again.', feedback: 'error',
          actions: readTitle ? [{ label: 'Retry', line: requestLine }] : undefined });
      }
      return;
    }
    if (sequence !== commandSequence.current) return;
    const version = navigationVersion.current;
    const sessionId = chatRef.current.sessionId;
    if (messageAction && sessionId !== messageAction.sessionId) return;
    const isCompact = bare === '/compact';
    const isUndo = bare === '/undo';
    if (isUndo && editing.current) return;
    if (isUndo && !confirmed && !messageAction) {
      open({
        kind: 'confirm',
        line: requestLine,
        message: tNow('Undo the last turn and restore your message to the input?'),
        parent,
        triggerLabel,
      });
      return;
    }
    const finishEdit = isUndo ? beginEdit() : undefined;
    if (isCompact) setCompaction('running');
    if (review) {
      setPanel(current => current && 'rows' in current && current.kind === review.kind && current.loading
        ? { ...current, loading: false } : current);
    }
    const canPresent = () => sequence === commandSequence.current && version === navigationVersion.current;
    try {
      const result = await api.runCommand({
        line: requestLine,
        expected_message_id: messageAction?.messageId,
        pending_text: review?.kind === 'pending' ? review.text : undefined,
        inference_text: review?.kind === 'inferences' ? review.text : undefined,
        session_id: sessionId,
        confirmed,
      });
      if (version !== navigationVersion.current) return;
      if (isCompact) {
        setCompaction(result.status !== 'ok' ? 'failed' : result.data?.compacted === true ? 'done' : null);
      }
      const commandPanel = panelFor(result);
      if (result.status === 'ok' && commandPanel && 'rows' in commandPanel && canPresent()) {
        saveReview(commandPanel.kind, { rows: commandPanel.rows, count: commandPanel.count });
      }
      if (review) {
        if (result.status !== 'ok' || !commandPanel || !('rows' in commandPanel) || commandPanel.kind !== review.kind) {
          throw new Error(describeMessage(result.message, result.code, result.params) || 'Unable to update the candidate.');
        }
        if (canPresent()) setPanel(commandPanel);
        return result;
      }
      if (result.status === 'confirm_required' && !(commandPanel && 'rows' in commandPanel && commandPanel.edit)) {
        if (!canPresent()) return;
        open({ kind: 'confirm', line: requestLine, message: describeMessage(result.message, result.code, result.params), parent, triggerLabel });
        return;
      }

      if (result.status === 'client') {
        if (!canPresent()) return;
        if (result.intent === 'pick_attachments') {
          openFiles?.();
        } else if (result.intent === 'open_sessions') {
          setPanel({ kind: 'sessions' });
        } else if (result.intent === 'open_settings' || result.intent === 'open_update') {
          open({ kind: 'settings', section: result.intent === 'open_update' ? 'about' : 'providers' });
        } else if (result.intent === 'leave') {
          if (await navigate(null)) setPanel(resultPanelFor(result));
        } else {
          setPanel(resultPanelFor(result));
        }
        return;
      }
      if (result.status === 'ok' && result.intent === 'help') {
        if (!canPresent()) return;
        open({ kind: 'palette' });
        return;
      }
      if (result.status === 'ok' && result.intent === 'model' && Array.isArray(result.data?.options)) {
        if (canPresent()) {
          open({ kind: 'settings', section: { section: 'model', notice: String(result.data?.refresh_message || 'Model catalog checked.') } });
        }
        return;
      }
      if (commandPanel && canPresent()) setPanel(commandPanel);
      // /model、/think 和 /context 都可能改变当前模型，需同步刷新顶栏标签，无需重新加载页面。
      if (result.data?.model_changed === true) void refreshHealth();
      if (result.refresh_sessions) void refreshSessions();
      if (result.refresh_history && !chatRef.current.busy) {
        await reloadHistory(result.session_id ?? chatRef.current.sessionId);
      }
      if (isUndo && result.status === 'ok' && typeof result.data?.restored === 'string') {
        const target = result.session_id ?? chatRef.current.sessionId;
        if (target !== null) {
          const text = result.data.restored;
          setUndoDrafts((drafts) => ({ ...drafts, [target]: text }));
          setQueuePaused(true);
        }
        if (canPresent()) setPanel(null);
        setFocusSignal((value) => value + 1);
        return result;
      }
      if (!commandPanel && canPresent()) {
        const output = resultPanelFor(result);
        if (result.status === 'ok' && result.intent === 'rename' && requestLine.toLowerCase() === '/rename') {
          setPanel({ ...output, title: 'Rename session', message: '', rename: true });
        } else if (result.intent === 'rename' && result.status === 'error' && bare.startsWith('/rename ')) {
          setPanel({ ...output, title: 'Rename session', rename: true, draft: requestLine.slice(7).trim() });
        } else {
          setPanel(output);
        }
      }
    } catch (error) {
      if (review) throw error;
      if (isCompact && version === navigationVersion.current) setCompaction('failed');
      if (version === navigationVersion.current && sequence === commandSequence.current) {
        const message = describeError(error);
        setPanel(bare.startsWith('/rename ') ? {
          title: 'Rename session', rename: true, draft: requestLine.slice(7).trim(), message, feedback: 'error',
        } : {
          title: readTitle ?? 'Command failed',
          actions: readTitle ? [{ label: 'Retry', line: requestLine }] : undefined,
          feedback: 'error',
          message,
        });
      }
    } finally {
      finishEdit?.();
    }
  }, [beginEdit, catalog, dialog, editing, navigation, open, setPanel, checkingSelection, navigate, openFiles, openReview, openTopics, refreshHealth, refreshSessions, reloadHistory]);

  const applyQueueState = useCallback((
    state: Awaited<ReturnType<typeof readQueue>>['state'],
    receipt?: TurnReceipt,
    skipHistoryReload = false,
  ) => {
    const wasBusy = serverQueueBusy.current;
    serverQueueBusy.current = Boolean(state.active || state.waiting.length || state.replying_session_ids?.length);
    if (!wasBusy && (serverQueueBusy.current || receipt)) accelerateQueuePolling.current();
    reconcileSelection(state.session_id);
    if (state.archived_session_id && state.archived_session_id === chatRef.current.sessionId) {
      forget(state.archived_session_id);
      update(() => addInfo(initialChatState, 'This conversation was moved to Archive.'));
      changeQueue([]);
      setQueuePaused(false);
      void refreshSessions();
      return;
    }
    if (state.session_id === null || state.session_id !== chatRef.current.sessionId) return;
    changeQueue(state.waiting);
    setQueuePaused(state.paused);
    const active = state.active ?? (receipt?.session_id === state.session_id &&
      !state.waiting.some(item => item.turn_id === receipt.turn_id) ? receipt : null);
    if (!active) {
      // 回合已结束（如停止退回队列）：与队列条展开同帧启动待插队气泡折叠动画，避免先顶再落抽动。
      markPendingReturning(item => item.sessionId === state.session_id);
    }
    if (active) void observe(active);
    else if (!skipHistoryReload && !stream.current && revision.current?.session === state.session_id && revision.current.value !== state.revision) {
      revision.current = { session: state.session_id, value: state.revision };
      void reloadHistory(state.session_id);
      return;
    }
    revision.current = { session: state.session_id, value: state.revision };
  }, [changeQueue, forget, markPendingReturning, observe, reconcileSelection, refreshSessions, reloadHistory, stream, update]);

  const syncQueue = useCallback(async (receipt?: TurnReceipt) => {
    if (navigation.current) return;
    const version = navigationVersion.current;
    const response = await readQueue().catch(error => {
      if (!receipt) {
        setOnline(false);
        throw error;
      }
      if (version === navigationVersion.current && !navigation.current) void observe(receipt);
      return null;
    });
    if (!response || (response.stale && !receipt)) return;
    setOnline(true);
    if (version !== navigationVersion.current || navigation.current) return;
    applyQueueState(response.state, receipt);
  }, [applyQueueState, navigation, observe, readQueue, setOnline]);

  settleCancelledRef.current = async (sessionId: string) => {
    const version = navigationVersion.current;
    const [snapshot, queueResponse] = await Promise.all([
      fetchHistorySnapshot(sessionId, 'stream-ended'),
      readQueue().catch(() => null),
    ]);
    if (version !== navigationVersion.current || navigation.current) {
      return { reloaded: false, queueSynced: false };
    }
    // 将最终历史、暂停队列条与待插队气泡回落动画在同一 React 提交中同步落地，彻底消除分帧抽动。
    const reloaded = snapshot ? snapshot.commit() : false;
    let queueSynced = false;
    if (queueResponse && !queueResponse.stale) {
      setOnline(true);
      applyQueueState(queueResponse.state, undefined, true);
      queueSynced = true;
    } else if (reloaded) {
      markPendingReturning(item => item.sessionId === sessionId);
    }
    return { reloaded, queueSynced };
  };

  syncRef.current = syncQueue;
  const removeQueued = useCallback(async (turnId: number) => {
    const version = navigationVersion.current;
    const previous = queueRef.current;
    changeQueue(previous.filter(entry => entry.turn_id !== turnId));
    try {
      await removeQueuedTurn(turnId);
    } catch (error) {
      try {
        await syncQueue();
      } catch {
        if (version === navigationVersion.current) changeQueue(previous);
      }
      throw error;
    }
    await syncQueue().catch(() => undefined);
  }, [changeQueue, syncQueue]);

  const editQueued = useCallback(async (turnId: number, message: string) => {
    const updated = await updateQueuedTurn(turnId, message);
    changeQueue(queueRef.current.map(entry => (entry.turn_id === turnId ? { ...entry, text: updated.text } : entry)));
    void syncQueue().catch(() => undefined);
  }, [changeQueue, syncQueue]);

  const promoteQueued = useCallback(async (turnId: number) => {
    const version = navigationVersion.current;
    const target = queueRef.current.find(entry => entry.turn_id === turnId);
    const activeTurnId = stream.current?.turnId ?? chatRef.current.turnId;
    const sessionId = chatRef.current.sessionId;
    const pendingId = target && chatRef.current.busy && activeTurnId != null
      ? addPendingInsert({ sessionId, turnId: activeTurnId, text: target.text, queuedTurnId: turnId })
      : null;
    if (pendingId) setSendRevision(value => value + 1);
    try {
      const outcome = await promoteQueuedTurn(turnId);
      if (version === navigationVersion.current) {
        if (outcome === 'queued') {
          if (activeTurnId != null) await finishRequeuedTurn(activeTurnId, version);
          else {
            await syncQueue().catch(() => undefined);
            if (pendingId) removePendingInsert(pendingId);
          }
          return;
        }
        if (pendingId) settlePendingInsert(pendingId);
        changeQueue(queueRef.current.filter(entry => entry.turn_id !== turnId));
        if (!pendingId) {
          setSendRevision(value => value + 1);
          await syncQueue().catch(() => undefined);
        } else {
          void syncQueue().catch(() => undefined);
        }
      }
    } catch (error) {
      if (pendingId) removePendingInsert(pendingId);
      if (version === navigationVersion.current) {
        setErrorState(describeError(error), null);
        void syncQueue().catch(() => undefined);
      }
      throw error;
    }
  }, [addPendingInsert, changeQueue, finishRequeuedTurn, removePendingInsert, setErrorState, settlePendingInsert, stream, syncQueue]);

  const resumeQueued = useCallback(async () => {
    try {
      await resumeQueuedTurns();
    } catch (error) {
      // 错误条留一条可见记录，同时把拒绝抛回 QueuedStrip 在排队条内就地展示原因。
      setErrorState(describeError(error), null);
      throw error;
    }
    setSendRevision(value => value + 1);
    await syncQueue().catch(() => undefined);
  }, [setErrorState, syncQueue]);

  const draftHydration = useRef<Record<string, {
    token: number;
    messageId: string;
    removedIds: Set<string>;
    promise: Promise<{ draft: EditedDraft; warning?: string } | null>;
  }>>({});
  const draftHydrationSeq = useRef(0);

  const discardFailedEdit = useCallback((sessionId: string, editId?: string) => {
    const saved = failedEditsRef.current[sessionId];
    if (editId && saved?.draft.editId && saved.draft.editId !== editId) return;
    delete draftHydration.current[sessionId];
    forgetEdit(sessionId, editId ?? saved?.draft.editId);
    const next = { ...failedEditsRef.current };
    delete next[sessionId];
    failedEditsRef.current = next;
    setFailedEdits(next);
  }, []);

  const openMessageEditor = useCallback((sessionId: string, messageId: string) => {
    const state = chatRef.current;
    const latest = findLastUserMessage(state.messages);
    if (state.sessionId !== sessionId || latest?.savedId !== messageId
        || failedEditsRef.current[sessionId]) return;
    const initialDraft: EditedDraft = {
      text: latest.content,
      attachments: (latest.attachments ?? []).map(item => ({ ...item, message_id: messageId })),
    };
    showFailedEdit({ sessionId, messageId, draft: initialDraft, mode: 'compose', dirty: false, error: '' });

    const token = ++draftHydrationSeq.current;
    const removedIds = new Set<string>();
    const promise = (async () => {
      try {
        const draft = await api.editDraft(sessionId, messageId);
        let files: File[] | undefined;
        let warning: string | undefined;
        if (draft.attachments.length) {
          try {
            files = await Promise.all(draft.attachments.map(item => api.readUpload(sessionId, item)));
          } catch (reason) {
            warning = describeError(reason);
          }
        }
        const hydrated: EditedDraft = files ? { ...draft, files } : draft;
        const current = failedEditsRef.current[sessionId];
        if (draftHydration.current[sessionId]?.token === token
            && current?.messageId === messageId && current.mode === 'compose') {
          const kept = draft.attachments
            .map((item, idx) => ({ item, file: files?.[idx] }))
            .filter(({ item }) => !removedIds.has(item.id));
          showFailedEdit({
            ...current,
            draft: {
              ...current.draft,
              text: current.dirty ? current.draft.text : draft.text,
              attachments: kept.map(entry => entry.item),
              files: files ? kept.map(entry => entry.file!).filter(Boolean) : current.draft.files,
            },
            warning: warning ?? current.warning,
          });
        }
        return { draft: hydrated, warning };
      } catch (reason) {
        const current = failedEditsRef.current[sessionId];
        if (draftHydration.current[sessionId]?.token === token
            && current?.messageId === messageId && current.mode === 'compose') {
          const stale = reason instanceof ApiError
            && (reason.code === ErrorCode.STALE_MESSAGE || reason.code === ErrorCode.SESSION_MISMATCH
              || reason.code === ErrorCode.SESSION_NOT_FOUND);
          showFailedEdit({
            ...current,
            mode: stale ? 'stale' : current.mode,
            error: describeError(reason),
          });
        }
        return null;
      } finally {
        if (draftHydration.current[sessionId]?.token === token) {
          delete draftHydration.current[sessionId];
        }
      }
    })();
    draftHydration.current[sessionId] = { token, messageId, removedIds, promise };
  }, [showFailedEdit]);

  const reviseFailedEdit = useCallback((sessionId: string, draft: EditedDraft) => {
    const saved = failedEditsRef.current[sessionId];
    if (!saved || saved.mode === 'retry') return;
    const hydration = draftHydration.current[sessionId];
    if (hydration && hydration.messageId === saved.messageId) {
      const remaining = new Set(draft.attachments.map(item => item.id));
      for (const item of saved.draft.attachments) {
        if (!remaining.has(item.id)) hydration.removedIds.add(item.id);
      }
    }
    const next = { ...saved, draft, dirty: true };
    showFailedEdit(saved.mode !== 'compose' && draft.editId ? persistEdit(next) : next);
  }, [showFailedEdit]);

  const latestUser = findLastUserMessage(chat.messages);
  useEffect(() => {
    if (failedEdit?.mode !== 'compose' || !latestUser?.savedId || latestUser.savedId === failedEdit.messageId || undoing) return;
    if (!failedEdit.dirty) {
      discardFailedEdit(failedEdit.sessionId);
    } else {
      showFailedEdit({ ...failedEdit, mode: 'stale', error: 'A newer message is now the last turn. You can still copy your edit.' });
    }
  }, [discardFailedEdit, failedEdit, latestUser?.savedId, showFailedEdit, undoing]);

  const actOnLastMessage = useCallback(async (
    sessionId: string, messageId: string, replacement?: EditedDraft,
  ) => {
    if (!replacement) {
      // 消息操作条已通过 ConfirmPopover 确认，这里直接携带确认标记提交撤销。
      const result = await runCommand('/undo', true, undefined, { sessionId, messageId });
      return result?.status === 'ok' && typeof result.data?.restored === 'string';
    }
    if (editing.current || navigation.current || chatRef.current.sessionId !== sessionId
      || (checkingSelection && offlineRecoverySession.current !== sessionId)) return false;
    const finishEdit = beginEdit();
    const editId = replacement.editId ?? newRequestId();
    let draft: EditedDraft = { ...replacement, editId };
    const previous = failedEditsRef.current[sessionId];
    const pendingHydration = draftHydration.current[sessionId]?.messageId === messageId
      ? draftHydration.current[sessionId] : undefined;
    const pending = 'Delivery could not be confirmed. Retry this edit to check its receipt.';
    let warning: string | undefined;
    let submittedReceipt: TurnReceipt | undefined;
    try {
      if (pendingHydration) {
        const hydrated = await pendingHydration.promise;
        if (!hydrated) {
          return true;
        }
        const kept = hydrated.draft.attachments
          .map((item, idx) => ({ item, file: hydrated.draft.files?.[idx] }))
          .filter(({ item }) => !pendingHydration.removedIds.has(item.id));
        draft = {
          ...draft,
          text: previous?.dirty ? draft.text : hydrated.draft.text,
          attachments: kept.map(entry => entry.item),
          files: hydrated.draft.files ? kept.map(entry => entry.file!).filter(Boolean) : draft.files,
        };
      }
      warning = persistEdit(previous?.mode === 'retry' ? previous : {
        sessionId, messageId, draft, mode: 'edit', error: 'This edit was interrupted before it was submitted.',
      }).warning;
      // 替换成功可能使原下载链接失效，应提前保存可恢复的原文件，
      // 也要覆盖标签页在 POST 期间重载的情况。
      if (offlineRecoverySession.current === sessionId) {
        await api.switchSession(sessionId);
        offlineRecoverySession.current = null;
      }
      let files = draft.files;
      if (!files && draft.filesStored) files = await readEditFiles(editId, draft.attachments).catch(() => undefined);
      files ??= await Promise.all(draft.attachments.map(item => api.readUpload(sessionId, item)));
      draft = { ...draft, files };
      if (files.length && !draft.filesStored && warning !== tabOnly) {
        try {
          await saveEditFiles(editId, draft.attachments.map(item => item.id), files);
          draft = { ...draft, filesStored: true };
          warning = undefined;
        } catch {
          warning = missingFiles;
        }
      }
      warning = persistEdit({
        sessionId, messageId, draft: { ...draft, receiptUnknown: true }, mode: 'retry', error: pending, warning,
      }).warning;
      if (!navigation.current && chatRef.current.sessionId === sessionId) {
        setSendRevision(value => value + 1);
      }
      submittedReceipt = await submitChat({ session_id: sessionId, message: draft.text }, files, messageId, editId);
      discardFailedEdit(sessionId, editId);
    } catch (error) {
      const code = error instanceof ApiError ? error.code : undefined;
      if (draft.files && !code) draft = { ...draft, receiptUnknown: true };
      if (code === ErrorCode.EDIT_NOT_SENT) draft = { ...draft, receiptUnknown: false };
      const rejectedCodes: readonly string[] = [ErrorCode.EDIT_NOT_SENT, ErrorCode.INVALID_UPLOAD, ErrorCode.EMPTY_MESSAGE,
        ErrorCode.COMMAND_REQUIRED, ErrorCode.UPLOAD_TOO_LARGE];
      const staleCodes: readonly string[] = [ErrorCode.EDIT_CONFLICT, ErrorCode.SESSION_MISMATCH, ErrorCode.SESSION_NOT_FOUND];
      const rejected = rejectedCodes.includes(code ?? '');
      const stale = staleCodes.includes(code ?? '');
      const mode = stale ? 'stale' : !draft.receiptUnknown && (!draft.files || rejected) ? 'edit' : 'retry';
      const message = error instanceof ApiError ? describeError(error) : draft.files ? pending
        : describeError(error);
      showFailedEdit(persistEdit({ sessionId, messageId, draft, error: message, mode, warning }));
    } finally {
      finishEdit();
      if (chatRef.current.sessionId === sessionId) {
        if (!stream.current) {
          void reloadHistory(sessionId).then(() => syncQueue(submittedReceipt)).catch(() => undefined);
        } else {
          void syncQueue(submittedReceipt).catch(() => undefined);
        }
      }
    }
    // 将失败的草稿保存在原消息行之外，因为其他客户端或本端已受理的请求可能已移除该行。
    return true;
  }, [beginEdit, checkingSelection, discardFailedEdit, editing, navigation, reloadHistory, runCommand, showFailedEdit, stream, syncQueue]);

  const retryLastTurnRef = useRef<(targetSessionId?: string, targetMessageId?: string) => Promise<boolean>>(async () => false);
  const retryInFlight = useRef(false);
  /** 手动重试最后一轮：走专用 retry 接口保留原用户消息与附件，仅将旧回复替换为流式占位。 */
  const retryLastTurn = useCallback(async (targetSessionId?: string, targetMessageId?: string) => {
    const current = chatRef.current;
    if (current.busy || retryInFlight.current || !current.sessionId) return false;
    if (targetSessionId && targetSessionId !== current.sessionId) return false;
    const latest = findLastUserMessage(current.messages);
    if (!latest?.savedId) return false;
    if (targetMessageId && targetMessageId !== latest.savedId) return false;
    const sessionId = current.sessionId;
    const messageId = latest.savedId;
    const version = navigationVersion.current;
    errorRetry.current = null;
    setErrorRetryable(false);
    update(prev => (prev.error ? { ...prev, error: null } : prev));
    retryInFlight.current = true;
    try {
      if (offlineRecoverySession.current === sessionId) {
        await api.switchSession(sessionId);
        offlineRecoverySession.current = null;
      }
      const stateBeforeRetry = chatRef.current;
      const receipt = await retryTurn(sessionId, messageId);
      if (version !== navigationVersion.current || chatRef.current.sessionId !== sessionId) {
        return false;
      }
      clearAttemptState();
      if (receipt.history_only) {
        await reloadHistory(sessionId);
        return true;
      }
      invalidateHistoryRefresh();
      const placeholderId = `retry-${receipt.turn_id}`;
      const streamAlreadyObserved = stream.current?.turnId === receipt.turn_id;
      const stateAlreadyAdvanced = chatRef.current !== stateBeforeRetry
        || chatRef.current.turnId === receipt.turn_id
        || chatRef.current.messages.some(message => message.id === placeholderId);
      if (!streamAlreadyObserved && !stateAlreadyAdvanced) {
        update(prev => {
          const saved = prev.messages.findIndex(
            m => m.role === 'user' && (
              (receipt.retry_turn_root && m.savedId === receipt.retry_turn_root) ||
              (receipt.message_id && m.savedId === receipt.message_id) ||
              m.savedId === messageId
            ),
          );
          if (saved < 0) return prev;
          let keptEnd = saved;
          while (keptEnd + 1 < prev.messages.length && prev.messages[keptEnd + 1].role === 'user') {
            keptEnd += 1;
          }
          return {
            ...prev,
            busy: true,
            turnId: null,
            sessionId: receipt.session_id || sessionId,
            error: null,
            messages: [
              ...prev.messages.slice(0, keptEnd + 1),
              { id: placeholderId, role: 'assistant', segments: [], streaming: true, interrupted: false },
            ],
          };
        });
      }
      if (!stream.current) {
        void syncQueue(receipt).then(() => {
          if (!stream.current && chatRef.current.sessionId === sessionId && chatRef.current.busy) {
            return reloadHistory(sessionId, 'stream-ended');
          }
          return undefined;
        }).catch(() => {
          if (!stream.current && chatRef.current.sessionId === sessionId && chatRef.current.busy) {
            void reloadHistory(sessionId, 'stream-ended');
          }
        });
      } else {
        void syncQueue(receipt).catch(() => undefined);
      }
      return true;
    } catch (error) {
      if (version === navigationVersion.current && chatRef.current.sessionId === sessionId) {
        if (error instanceof NetworkError) setOnline(false);
        setErrorState(describeError(error), () => {
          void retryLastTurnRef.current(sessionId, messageId);
        });
      }
      return false;
    } finally {
      retryInFlight.current = false;
    }
  }, [clearAttemptState, invalidateHistoryRefresh, reloadHistory, setErrorState, setOnline, stream, syncQueue, update]);
  retryLastTurnRef.current = retryLastTurn;

  const switchTurnAttempt = useCallback(async (
    sessionId: string,
    turnRoot: string,
    attemptId: string,
    mode: 'select' | 'preview',
    archived = false,
  ): Promise<boolean> => {
    if (mode === 'select' && chatRef.current.busy) return false;
    if (!archived && chatRef.current.sessionId !== sessionId) return false;
    const version = navigationVersion.current;
    attemptRequests.current.get(turnRoot)?.controller.abort();
    const token = ++attemptSeq.current;
    const controller = new AbortController();
    attemptRequests.current.set(turnRoot, { token, controller });
    setSwitchingAttempt({ turnRoot, targetId: attemptId });
    setAttemptErrors(prev => {
      if (!(turnRoot in prev)) return prev;
      const next = { ...prev };
      delete next[turnRoot];
      return next;
    });
    try {
      if (mode === 'select' && offlineRecoverySession.current === sessionId) {
        await api.switchSession(sessionId);
        offlineRecoverySession.current = null;
      }
      const response = mode === 'select'
        ? await api.selectTurnAttempt(sessionId, turnRoot, attemptId)
        : await api.readTurnAttempt(sessionId, turnRoot, attemptId, Boolean(archived), controller.signal);
      const active = attemptRequests.current.get(turnRoot);
      if (!active || active.token !== token || controller.signal.aborted) return false;
      if (!archived && (version !== navigationVersion.current || chatRef.current.sessionId !== sessionId)) {
        return false;
      }
      if (mode === 'select' && chatRef.current.busy) return false;

      if (mode === 'select') {
        invalidateHistoryRefresh();
        if (typeof response.queue_revision === 'number' && revision.current?.session === sessionId) {
          revision.current = { session: sessionId, value: response.queue_revision };
        }
        const replacement = buildAttemptMessage(sessionId, response, false, chatRef.current.messages);
        const next = replaceTurnAttempt(chatRef.current, turnRoot, replacement);
        update(() => next);
        const hasPreviewTurn = next.messages.some((message) => {
          if (message.role !== 'assistant' && !(message.role === 'info' && Boolean(message.retryable))) return false;
          const attempt = message.attempt;
          return Boolean(attempt && attempt.turnRoot !== turnRoot && attempt.index !== attempt.activeIndex);
        });
        if (hasPreviewTurn) forget(sessionId);
        else updateCachedSnapshot(sessionId, next, response.history_version);
        onContextRefresh();
      } else {
        update(prev => {
          const existing = prev.messages.find(
            (message): message is ReplyMessage =>
              (message.role === 'assistant' || (message.role === 'info' && Boolean(message.retryable)))
              && message.attempt?.turnRoot === turnRoot,
          );
          const replacement = buildAttemptMessage(sessionId, response, Boolean(archived), prev.messages);
          const nextAttempt = existing?.attempt && replacement.attempt
            ? {
                ...replacement.attempt,
                activeIndex: existing.attempt.activeIndex,
              }
            : replacement.attempt;
          return replaceTurnAttempt(prev, turnRoot, nextAttempt ? { ...replacement, attempt: nextAttempt } : replacement);
        });
      }
      return true;
    } catch (error) {
      const active = attemptRequests.current.get(turnRoot);
      if (!active || active.token !== token || controller.signal.aborted) return false;
      if (!archived && (version !== navigationVersion.current || chatRef.current.sessionId !== sessionId)) {
        return false;
      }
      setAttemptErrors(prev => ({ ...prev, [turnRoot]: describeError(error) }));
      return false;
    } finally {
      if (attemptRequests.current.get(turnRoot)?.token === token) {
        attemptRequests.current.delete(turnRoot);
        setSwitchingAttempt(prev => (prev?.turnRoot === turnRoot ? null : prev));
      }
    }
  }, [forget, invalidateHistoryRefresh, onContextRefresh, update, updateCachedSnapshot]);

  const showReceipt = useCallback(async (receipt: TurnReceipt) => {
    if (!chatRef.current.sessionId) {
      assignDraft?.(blankDraftId.current, receipt.session_id);
      update(prev => ({ ...prev, sessionId: receipt.session_id }));
    }
    if (navigation.current) return; // 目标会话会自行同步队列。
    if (receipt.history_only) {
      await reloadHistory(receipt.session_id);
      return;
    }
    const version = navigationVersion.current;
    await navigationHistory.current;
    if (version === navigationVersion.current && chatRef.current.sessionId === receipt.session_id) await syncQueue(receipt);
  }, [assignDraft, blankDraftId, navigation, reloadHistory, syncQueue, update]);
  const onSendFailure = useCallback((error: unknown) => {
    if (error instanceof NetworkError) setOnline(false);
  }, [setOnline]);
  const deliveries = useDeliveries(currentSession, showReceipt, onSendFailure, queueSubmission, trackDelivery);
  // 队列轮询可能先于 POST 回执返回。按提交 ID 交接，同文的不同消息各自保留。
  const { items: outbox, discard } = deliveries;
  const represented = useMemo(() => outbox.filter(item =>
    queued.some(r => r.submission_id === item.id) ||
    chat.messages.some(m => m.role === 'user' && (m.submissionId === item.id ||
      (item.receipt?.message_id && m.savedId === item.receipt.message_id)))),
  [outbox, queued, chat.messages]);
  const outgoing = outbox.filter(item => !represented.includes(item));
  useEffect(() => {
    for (const item of represented) discard(item.id);
  }, [represented, discard]);
  const deliver = deliveries.send;
  const sendDelivery = useCallback((...args: Parameters<typeof deliver>) => {
    // 乐观排队项直接进入排队条，不触发展开中气泡的滚动跳动。
    if (!args[4]?.optimisticQueue) setSendRevision(value => value + 1);
    return deliver(...args);
  }, [deliver]);
  const sendAfterSelection = preview?.chat.sessionId ? (text: string, files: readonly File[], handedOff: () => void) => {
    const id = preview.chat.sessionId!;
    return submitWhenSelected(() => committedKey.current === preview.key && currentSession() === id, async () => {
      const delivery = sendDelivery(id, text, files);
      handedOff();
      await delivery;
    });
  } : undefined;
  const send = useCallback((text: string, files: readonly File[] = []): Promise<void> => {
    const trimmed = text.trim();
    if (!trimmed && !files.length) return Promise.resolve();
    if (isCommandLine(trimmed)) return runCommand(trimmed).then(() => {});
    const current = chatRef.current;
    // 与后端调度规则一致：仅当回合进行中或存在未暂停排队项时才进入队列；空闲或已暂停时直接启动。
    const willQueue = current.sessionId !== null && (current.busy || (queueRef.current.length > 0 && !queuePaused));
    return sendDelivery(current.sessionId, trimmed, files, queueSubmission, { optimisticQueue: willQueue });
  }, [queuePaused, queueSubmission, runCommand, sendDelivery]);

  useEffect(() => {
    if (!sidebarOpen && !chat.sessionId && !checkingSelection) return;
    let stopped = false;
    let reading = false;
    let suspended = document.visibilityState === 'hidden';
    let timer: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      if (stopped || reading || suspended) return;
      clearTimeout(timer);
      reading = true;
      try { await syncQueue(); } catch { /* 按当前频率重试。 */ }
      finally { reading = false; }
      if (!stopped && !suspended) {
        const busy = checkingSelection || serverQueueBusy.current || chatRef.current.busy || queueRef.current.length > 0;
        timer = setTimeout(refresh, busy ? BUSY_QUEUE_INTERVAL : IDLE_QUEUE_INTERVAL);
      }
    };
    // 页面不可见时完全暂停轮询（省外网隧道按请求计费的流量），回前台立即补拉并恢复周期。
    const resume = () => {
      if (document.visibilityState === 'hidden') return;
      suspended = false;
      void refresh();
    };
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') {
        suspended = true;
        clearTimeout(timer);
        return;
      }
      resume();
    };
    // 部分浏览器从后台返回不触发 visibilitychange，focus 一起监听；
    // reading 标记保证与轮询及可见性刷新互斥，不会重复请求。
    const onFocus = () => resume();
    accelerateQueuePolling.current = () => {
      if (stopped || reading || suspended) return;
      clearTimeout(timer);
      timer = setTimeout(refresh, BUSY_QUEUE_INTERVAL);
    };
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('focus', onFocus);
    window.addEventListener('pageshow', onFocus);
    if (!suspended) void refresh();
    return () => {
      stopped = true;
      clearTimeout(timer);
      accelerateQueuePolling.current = () => {};
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('focus', onFocus);
      window.removeEventListener('pageshow', onFocus);
    };
  }, [chat.sessionId, checkingSelection, sidebarOpen, syncQueue]);

  const insert = useCallback(async (text: string) => {
    if (navigation.current || checkingSelection) return false;
    const version = navigationVersion.current;
    const turnId = stream.current?.turnId ?? chatRef.current.turnId;
    if (!chatRef.current.busy || turnId == null || editing.current) {
      setErrorState('Cannot insert now. Enter queues the message while a reply is running.', null);
      return false;
    }
    const sessionId = chatRef.current.sessionId;
    const pendingId = addPendingInsert({ sessionId, turnId, text });
    setSendRevision(value => value + 1);
    try {
      const outcome = await api.insertMessage(turnId, sessionId, text);
      if (outcome === 'queued') {
        await finishRequeuedTurn(turnId, version);
        return true;
      }
      settlePendingInsert(pendingId);
      return true;
    } catch (error) {
      removePendingInsert(pendingId);
      if (version === navigationVersion.current) {
        setErrorState(describeError(error), null);
      }
      return false;
    }
  }, [addPendingInsert, checkingSelection, editing, finishRequeuedTurn, navigation, removePendingInsert, setErrorState, settlePendingInsert, stream]);

  // 回合结束后只清理请求已结束且不在回落动画中的占位；
  // 仍在等待取消退回队列（inFlight=true）或正在平滑回落（returning=true）的占位交由回落计时器统一卸载。
  useEffect(() => {
    if (!chat.busy && pendingInsertsRef.current.some(item => !item.inFlight && !item.returning)) {
      updatePendingInserts(prev => prev.filter(item => item.inFlight || item.returning));
    }
  }, [chat.busy, updatePendingInserts]);

  // 停止请求的在途状态绑定到目标回合：受理后按钮禁用，回合结束、请求失败或活跃回合切换后恢复。
  const [stopping, setStopping] = useState(false);
  const stoppingTurn = useRef<{ sessionId: string | null; turnId: number } | null>(null);
  const stop = useCallback(async () => {
    if (navigation.current || checkingSelection || stoppingTurn.current) return;
    const version = navigationVersion.current;
    const turnId = stream.current?.turnId ?? chatRef.current.turnId;
    if (turnId == null) return;
    const target = { sessionId: chatRef.current.sessionId, turnId };
    stoppingTurn.current = target;
    setStopping(true);
    try {
      await api.cancelTurn(turnId);
    } catch {
      // 请求失败时立即恢复停止按钮，用户可以直接重试；若已切换到新目标则不覆盖新状态。
      if (stoppingTurn.current === target) {
        stoppingTurn.current = null;
        setStopping(false);
      }
      if (version === navigationVersion.current) {
        setErrorState(tNow('Stopping failed; the reply may still be generating.'), () => stopRef.current());
      }
    }
  }, [checkingSelection, navigation, setErrorState, stream]);
  stopRef.current = stop;

  // 取消请求受理成功后保持 Stopping 态，直到该回合结束或当前会话/回合切换到别的回合。
  useEffect(() => {
    const target = stoppingTurn.current;
    if (!target) return;
    const activeTurnId = chat.turnId ?? stream.current?.turnId ?? null;
    const switched = chat.sessionId !== target.sessionId
      || (activeTurnId != null && activeTurnId !== target.turnId);
    if (!chat.busy || switched) {
      stoppingTurn.current = null;
      setStopping(false);
    }
  }, [chat.busy, chat.sessionId, chat.turnId, stream]);

  const newSession = useCallback(() => navigate(null), [navigate]);
  const selectSession = useCallback((sessionId: string) => {
    if (!navigation.current && !checkingSelection && chatRef.current.sessionId === sessionId && offlineRecoverySession.current !== sessionId) {
      if (window.innerWidth < 768) setSidebarOpen(false);
      return Promise.resolve(true);
    }
    return navigate(sessionId);
  }, [checkingSelection, navigate, navigation]);

  const pinSession = useCallback(async (session: SessionInfo) => {
    const compareText = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);
    const sortSessions = (rows: SessionInfo[]) => [...rows].sort((a, b) => {
      const pinDiff = compareText(b.pinned_at || '', a.pinned_at || '');
      if (pinDiff !== 0) return pinDiff;
      const timeDiff = compareText(b.last_message_at || b.updated_at || '', a.last_message_at || a.updated_at || '');
      if (timeDiff !== 0) return timeDiff;
      return compareText(a.id, b.id);
    });
    const entry = pinQueue.current.get(session.id) ?? { version: 0, tail: Promise.resolve() };
    const version = entry.version + 1;
    const nextPinned = !session.pinned_at;
    const previousPinnedAt = session.pinned_at ?? '';
    // 与后端 UTC ISO 8601（+00:00）格式及 SQLite 字典序保持一致，避免乐观排序抖动。
    const optimisticPinnedAt = nextPinned ? new Date().toISOString().replace(/Z$/, '+00:00') : '';
    ++sessionsVersion.current;
    setSessions((rows) => {
      const next = sortSessions(
        rows.map(row => (row.id === session.id ? { ...row, pinned_at: optimisticPinnedAt } : row)),
      );
      sessionsRef.current = next;
      return next;
    });
    const run = entry.tail.then(async () => {
      // 同一会话连续点击时按顺序执行，并跳过已被更新意图覆盖的中间请求。
      if (pinQueue.current.get(session.id)?.version !== version) return;
      try {
        if (nextPinned) await api.pinSession(session.id);
        else await api.unpinSession(session.id);
        if (pinQueue.current.get(session.id)?.version === version) {
          void refreshSessions();
        }
      } catch (error) {
        if (pinQueue.current.get(session.id)?.version === version) {
          // 按版本号回滚乐观置顶值并按同一排序规则恢复原位置；期间已有更新的置顶意图时不覆盖旧状态。
          setSessions(rows => {
            const next = sortSessions(
              rows.map(row => (row.id === session.id ? { ...row, pinned_at: previousPinnedAt } : row)),
            );
            sessionsRef.current = next;
            return next;
          });
          setErrorState(describeError(error), () => pinSessionRef.current(session));
        }
      }
    });
    const settled = run.finally(() => {
      if (pinQueue.current.get(session.id)?.version === version) {
        pinQueue.current.delete(session.id);
      }
    });
    pinQueue.current.set(session.id, { version, tail: settled });
    await settled;
  }, [refreshSessions, setErrorState]);
  pinSessionRef.current = pinSession;

  const archiveSession = useCallback(async (session: SessionInfo) => {
    const wasCurrent = chatRef.current.sessionId === session.id;
    const hasActiveWork = wasCurrent && (
      chatRef.current.busy
      || Boolean(stream.current)
      || queueRef.current.length > 0
      || pendingInsertsRef.current.some(item => item.sessionId === session.id)
    );
    const previousChat = wasCurrent ? chatRef.current : null;
    const previousQueue = wasCurrent ? queueRef.current : null;
    const previousPaused = wasCurrent ? queuePaused : false;
    const previousRows = sessionsRef.current;
    const previousIndex = previousRows.findIndex(row => row.id === session.id);
    if (!hasActiveWork) {
      ++sessionsVersion.current;
      setSessions(rows => {
        const next = rows.filter(row => row.id !== session.id);
        sessionsRef.current = next;
        return next;
      });
      forget(session.id);
      if (wasCurrent) {
        update(() => addInfo(initialChatState, 'This conversation was moved to Archive.'));
        changeQueue([]);
        setQueuePaused(false);
      }
    }
    try {
      await api.archiveSession(session.id);
      if (hasActiveWork) {
        ++sessionsVersion.current;
        setSessions(rows => {
          const next = rows.filter(row => row.id !== session.id);
          sessionsRef.current = next;
          return next;
        });
        forget(session.id);
        if (chatRef.current.sessionId === session.id) {
          detach();
          update(() => addInfo(initialChatState, 'This conversation was moved to Archive.'));
          changeQueue([]);
          clearPendingInserts();
          setQueuePaused(false);
        }
      }
      void refreshSessions();
    } catch (error) {
      if (!hasActiveWork) {
        // 失败时把会话行按快照位置恢复；期间已有其他刷新写入时不覆盖已存在的条目。
        setSessions(rows => {
          if (rows.some(row => row.id === session.id)) {
            sessionsRef.current = rows;
            return rows;
          }
          const next = [...rows];
          next.splice(Math.min(Math.max(previousIndex, 0), next.length), 0, session);
          sessionsRef.current = next;
          return next;
        });
        if (wasCurrent && previousChat && chatRef.current.sessionId === null) {
          update(() => previousChat);
          if (previousQueue) changeQueue(previousQueue);
          setQueuePaused(previousPaused);
        }
      }
      if (wasCurrent && chatRef.current.sessionId === session.id) {
        void syncQueue().then(() => {
          if (!stream.current && !chatRef.current.busy && chatRef.current.sessionId === session.id) {
            return reloadHistory(session.id);
          }
          return undefined;
        }).catch(() => undefined);
      }
      setErrorState(describeError(error), () => archiveSessionRef.current(session));
      void refreshSessions();
    }
  }, [changeQueue, clearPendingInserts, detach, forget, queuePaused, refreshSessions, reloadHistory, setErrorState, stream, syncQueue, update]);
  archiveSessionRef.current = archiveSession;

  const requestDeleteSession = useCallback((session: SessionInfo, notice = '', previous?: DeleteTarget) => {
    const target: DeleteTarget = { ...session, preview: null, notice };
    if (previous) {
      setDialog(current => current?.kind === 'delete' && current.target === previous ? { kind: 'delete', target } : current);
    } else {
      open({ kind: 'delete', target });
    }
    void api.deletionPreview(session.id).then(
      preview => setDialog(current => current?.kind === 'delete' && current.target === target
        ? { kind: 'delete', target: { ...target, preview } } : current),
      error => setDialog(current => current?.kind === 'delete' && current.target === target
        ? { kind: 'delete', target: { ...target, notice: describeError(error) } }
        : current),
    );
  }, [open, setDialog]);

  const confirmDeleteSession = useCallback(async () => {
    const target = deleteTarget;
    if (!target?.preview) return;
    const deleting = { ...target, preview: null, notice: 'Deleting…' };
    open({ kind: 'delete', target: deleting });
    try {
      await api.deleteSession(target.id, target.preview.revision);
      forget(target.id);
      setDialog(current => current?.kind === 'delete' && current.target === deleting ? { kind: 'archive' } : current);
      discardFailedEdit(target.id);
      await refreshSessions();
    } catch (error) {
      if (error instanceof ApiError && error.code === ErrorCode.PENDING_CHANGED) {
        requestDeleteSession(target, error.message, deleting);
        return;
      }
      setDialog(current => current?.kind === 'delete' && current.target === deleting
        ? { kind: 'delete', target: { ...target, notice: describeError(error) } }
        : current);
    }
  }, [deleteTarget, discardFailedEdit, forget, open, refreshSessions, requestDeleteSession, setDialog]);

  const loadCatalog = useCallback(async () => {
    try {
      const commands = await api.commands();
      catalogStale.current = false;
      setCatalog(commands.items);
    } catch {
      // 目录加载失败不缓存空结果，下次打开命令面板时重新拉取。
      catalogStale.current = true;
    }
  }, []);

  useEffect(() => {
    if (dialog?.kind === 'palette' && catalogStale.current) void loadCatalog();
  }, [dialog, loadCatalog]);

  useEffect(() => {
    let alive = true;
    const version = navigationVersion.current;
    const sessionListVersion = sessionsVersion.current;
    void (async () => {
      try {
        let saved: string | null = null;
        try { saved = window.sessionStorage.getItem('syvrio.session'); } catch { /* 此项可选。 */ }
        if (saved && failedEditsRef.current[saved] && version === navigationVersion.current) {
          // 网关恢复连接前，用户也能阅读本地恢复的编辑内容。
          offlineRecoverySession.current = saved;
          update(prev => ({ ...prev, sessionId: saved }));
        }
        // 健康探针与会话列表先于会话切换并行发起，避免等待历史加载完成后才探测后端。
        const healthPromise = api.health();
        const listingPromise = api.listSessions(0, SESSIONS_PAGE_SIZE);
        if (saved) {
          startupSessionRef.current = saved;
          if (await navigate(saved)) startupSessionRef.current = null;
        }
        if (!alive) return;
        const [info, listing] = await Promise.all([healthPromise, listingPromise]);
        if (!alive) return;
        setHealth(info);
        if (version === navigationVersion.current && sessionListVersion === sessionsVersion.current) {
          sessionsRef.current = listing.items;
          setSessions(listing.items);
          setSessionsHasMore(Boolean(listing.has_more));
          setSessionsError(null);
          setSessionsLoading(false);
        }
        void loadCatalog();
        setOnline(true);
        if (!info.static_ready) {
          setErrorState(tNow('Web static assets are not built. Run scripts/build_web.py.'), null);
        }
        let historyId = listing.items.find((item) => item.current)?.id;
        if (info.active_turn_id != null && version === navigationVersion.current) {
          const { state } = await readQueue();
          if (!alive || version !== navigationVersion.current) return;
          if (state.active) {
            update(prev => ({ ...prev, sessionId: state.session_id }));
            if (state.session_id) loadSelectionHistory(state.session_id);
            void observe(state.active);
            return;
          }
          historyId = state.session_id ?? historyId;
        }
        if (historyId && version === navigationVersion.current && !chatRef.current.busy) {
          const history = await api.history(historyId);
          if (alive && version === navigationVersion.current && !chatRef.current.busy && history.session_id === historyId) {
            update(() => remember(history));
          }
        }
      } catch (error) {
        if (alive) {
          setOnline(false);
          setSessionsError(describeError(error));
          setSessionsLoading(false);
          setErrorState('Could not reach the backend.', () => {
            void (async () => {
              await refreshSessionsRef.current();
              void refreshHealth();
              void loadCatalog();
              const target = startupSessionRef.current;
              if (!alive || !onlineRef.current || !target || chatRef.current.sessionId !== null) return;
              if (await navigate(target)) startupSessionRef.current = null;
            })();
          });
        }
      }
    })();
    const isHidden = () => document.visibilityState === 'hidden';
    const recoverOnForeground = async () => {
      try {
        setHealth(await api.health());
        setOnline(true);
      } catch (error) {
        if (error instanceof NetworkError && !isHidden()) {
          await new Promise(resolve => setTimeout(resolve, 250));
          if (!alive || isHidden()) return;
          try {
            setHealth(await api.health());
            setOnline(true);
          } catch {
            return;
          }
        } else {
          return;
        }
      }
      if (!alive) return;
      if (chatRef.current.error === 'Could not reach the backend.') clearErrorState();
      void refreshSessions();
      if (catalogStale.current) void loadCatalog();
    };
    const onForeground = (event: Event) => {
      if (document.visibilityState === 'hidden') return;
      if (!onlineRef.current || needsForegroundRefresh.current || event.type === 'pageshow' || event.type === 'online') {
        needsForegroundRefresh.current = false;
        void recoverOnForeground();
      }
    };
    const goOffline = () => {
      if (document.visibilityState === 'hidden') {
        needsForegroundRefresh.current = true;
        return;
      }
      setOnline(false);
    };
    const onPageHide = (event: PageTransitionEvent) => {
      if (!event.persisted) void api.disconnect().catch(() => undefined);
    };
    window.addEventListener('pagehide', onPageHide);
    window.addEventListener('pageshow', onForeground);
    window.addEventListener('online', onForeground);
    window.addEventListener('offline', goOffline);
    document.addEventListener('visibilitychange', onForeground);
    return () => {
      alive = false;
      window.removeEventListener('online', onForeground);
      window.removeEventListener('offline', goOffline);
      window.removeEventListener('pagehide', onPageHide);
      window.removeEventListener('pageshow', onForeground);
      document.removeEventListener('visibilitychange', onForeground);
      detach();
    };
  }, [clearErrorState, detach, loadCatalog, loadSelectionHistory, navigate, observe, readQueue, refreshHealth, refreshSessions, remember, setErrorState, setOnline, update]);

  const toggleSidebar = useCallback(() => setSidebarOpen((open) => !open), []);
  const openDialog = useCallback((next: Parameters<typeof open>[0], trigger?: HTMLElement) => {
    ++commandSequence.current;
    open(next, trigger);
  }, [open]);
  const focusComposer = useCallback(() => setFocusSignal((value) => value + 1), []);
  const closeDialog = useCallback(() => {
    ++commandSequence.current;
    close();
  }, [close]);
  const handleEscape = useCallback(() => {
    if (dialog) { closeDialog(); return true; }
    if (!navigation.current && chatRef.current.busy) { void stop(); return true; }
    return false;
  }, [dialog, closeDialog, navigation, stop]);

  const confirmCommand = useCallback(async () => {
    if (!confirm) return;
    const { line } = confirm;
    setDialog(null);
    await runCommand(line, true);
  }, [confirm, runCommand, setDialog]);

  const reviewMemory = useCallback(async (
    kind: ReviewPanel['kind'], action: PendingAction, id: string, text?: string,
  ) => {
    const inferenceAction = { approve: 'confirm', reject: 'reject', edit: 'correct' };
    const verb = kind === 'pending' ? action : inferenceAction[action];
    const result = await runCommand(`/${kind} ${verb} ${id}`, true, { kind, text });
    if (!result) throw new Error('The current session changed. Reopen the review.');
    void refreshHealth();
  }, [refreshHealth, runCommand]);

  // 生成中或队列暂停时发出的消息先在排队条占位，不在聊天线程里闪现用户气泡。
  const optimisticQueued = useMemo(() => outgoing.filter(item =>
    item.optimisticQueue && !item.error && item.receipt?.status !== 'started'
    && (item.displaySessionId ?? item.sessionId) === chat.sessionId),
  [outgoing, chat.sessionId]);
  const bubbleOutgoing = useMemo(() => outgoing.filter(item => !optimisticQueued.includes(item)),
    [outgoing, optimisticQueued]);

  const visibleOutgoing = useMemo<Delivery[]>(() => [
    ...bubbleOutgoing,
    ...pendingInserts.map((item): Delivery => ({
      id: item.id,
      sessionId: item.sessionId,
      text: item.text,
      attachments: [],
      inserting: true,
      returning: item.returning,
    })),
  ], [bubbleOutgoing, pendingInserts]);

  const visibleQueued = useMemo(() => {
    const promotingIds = new Set(
      pendingInserts
        .filter(item => !item.returning && item.sessionId === chat.sessionId && item.queuedTurnId != null)
        .map(item => item.queuedTurnId!),
    );
    const waiting = queued.filter(item => !promotingIds.has(item.turn_id));
    const confirmedIds = new Set(
      waiting.map(item => item.submission_id).filter((id): id is string => Boolean(id)),
    );
    return [
      ...waiting.map(item => ({
        turnId: item.turn_id,
        clientKey: item.submission_id || String(item.turn_id),
        text: item.text,
        hasAttachments: item.has_attachments,
      })),
      ...optimisticQueued
        .filter(item => (item.displaySessionId ?? item.sessionId) === chat.sessionId && !confirmedIds.has(item.id))
        .map((item, index) => ({
          turnId: -(index + 1),
          clientKey: item.id,
          text: item.text,
          hasAttachments: item.attachments.length > 0,
          pending: true,
        })),
    ];
  }, [queued, pendingInserts, chat.sessionId, optimisticQueued]);

  const retryDelivery = useCallback((item: Delivery) => {
    const current = chatRef.current;
    const willQueue = current.sessionId !== null && (current.busy || (queueRef.current.length > 0 && !queuePaused));
    return deliveries.retry(item, { optimisticQueue: willQueue });
  }, [deliveries, queuePaused]);

  return {
    chat,
    sendRevision, preview: preview?.chat, loadingHistory, cachedSelection, selectionVersion: preview?.key ?? committedKey.current, sendAfterSelection,
    composerDraftId: preview?.draftId ?? chat.sessionId ?? blankDraftId.current,
    checkingSelection,
    deliveries: { items: visibleOutgoing, retry: retryDelivery, discard },
    contextUsage: usage?.sessionId === chat.sessionId ? usage.value : undefined,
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
    errorRetryable,
    sidebarOpen,
    setSidebarOpen,
    toggleSidebar,
    refreshSessions,
    renameSession,
    send,
    insert,
    queued: visibleQueued,
    queuePaused,
    removeQueued,
    editQueued,
    promoteQueued,
    resumeQueued,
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
    undoDraft: chat.sessionId === null ? undefined : undoDrafts[chat.sessionId],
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
    confirmDeleteSession,
    refreshHealth,
    reviewMemory,
    runCommand,
    handleEscape,
    focusSignal,
    focusComposer,
    toggle: preview ? togglePreview : toggleChat,
    dismissError: () => {
      errorRetry.current = null;
      setErrorRetryable(false);
      update((prev) => ({ ...prev, error: null }));
    },
    retryError: () => {
      const fn = errorRetry.current;
      if (!fn) return;
      errorRetry.current = null;
      setErrorRetryable(false);
      update((prev) => ({ ...prev, error: null }));
      fn();
    },
  };
}
