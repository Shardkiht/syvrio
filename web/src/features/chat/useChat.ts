import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, ApiError, NetworkError, newRequestId, removeQueuedTurn, submitChat, type TurnReceipt } from '../../api/client';
import { useDialogNavigation, type DeleteTarget } from '../commands/useDialogNavigation';
import { useDeliveries } from './useDeliveries';
import { useSessionActivity } from '../sessions/useSessionActivity';
import { useSessionNavigation } from '../sessions/useSessionNavigation';
import { useSelectionHistory } from '../sessions/useSelectionHistory';
import { useTurnStream } from './useTurnStream';
import {
  addInfo,
  initialChatState,
  findLastUserMessage,
  toggleSegment,
  type ChatState,
} from './chat';
import { isCommandLine, panelFor, resultPanelFor, readPanelTitle, panelMatches, type PendingAction, type ReviewPanel, type TopicsPanel } from '../commands/commands';
import { cachedTopics, saveTopics } from '../commands/topicsCache';
import type { CommandInfo, CompactionPhase, ContextUsage, HealthResponse, SessionInfo } from '../../types';

import { readEditFiles, saveEditFiles } from './editFiles';
import { forgetEdit, loadEdits, missingFiles, persistEdit, tabOnly, type EditedDraft, type FailedEdit } from './editRecovery';

type MessageAction = { sessionId: string; messageId: string };

const BUSY_QUEUE_INTERVAL = 1_000;
const IDLE_QUEUE_INTERVAL = 10_000;

export function useChat(openFiles?: () => void, assignDraft?: (blankId: string, sessionId: string) => void) {
  const [chat, setChat] = useState<ChatState>(initialChatState);
  const chatRef = useRef<ChatState>(chat);
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [usage, setUsage] = useState<{ sessionId: string | null; value: ContextUsage | null }>();
  const [compaction, setCompaction] = useState<CompactionPhase | null>(null);
  const [historyRevision, setHistoryRevision] = useState(0);
  const [online, setOnline] = useState(true);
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
  const serverQueueBusy = useRef(false);
  const accelerateQueuePolling = useRef<() => void>(() => {});
  const [queuePaused, setQueuePaused] = useState(false);
  const [undoDrafts, setUndoDrafts] = useState<Record<string, string>>({});
  const changeQueue = useCallback((items: TurnReceipt[]) => {
    queueRef.current = items;
    setQueued(items);
  }, []);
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
  const commandSequence = useRef(0);
  const commandWaitingForSwitch = useRef<number | null>(null);
  const reviewCache = useRef<Partial<Record<ReviewPanel['kind'], Pick<ReviewPanel, 'rows' | 'count'>>>>({});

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
  const refreshSessionsRef = useRef<() => Promise<void>>(async () => {});
  const catalogStale = useRef(false);
  const setRetry = useCallback((fn: (() => void) | null) => { errorRetry.current = fn; }, []);

  const refreshSessions = useCallback(async () => {
    const version = ++sessionsVersion.current;
    try {
      const result = await api.listSessions();
      if (version === sessionsVersion.current) {
        setSessions(result.items);
        setOnline(true);
      }
    } catch {
      if (version === sessionsVersion.current) {
        setOnline(false);
        errorRetry.current = () => void refreshSessionsRef.current();
        update((prev) => ({ ...prev, error: 'Could not refresh conversations.' }));
      }
    }
  }, [update]);
  refreshSessionsRef.current = refreshSessions;

  const { replyingSessionIds, readQueue } = useSessionActivity(sessions, refreshSessions);

  const renameSession = useCallback(async (id: string, title: string) => {
    await api.renameSession(id, title);
    ++sessionsVersion.current;
    setSessions(rows => rows.map(row => row.id === id ? { ...row, title, title_pending: false } : row));
  }, []);

  const refreshHealth = useCallback(async () => {
    try {
      setHealth(await api.health());
    } catch {
      // 探测失败时保留上次的标签，输入框仍可用。
    }
  }, []);

  useEffect(() => {
    if (!health || compaction === 'running' || compaction === 'failed') return;
    const controller = new AbortController();
    void api.contextUsage(chat.sessionId, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) {
          setUsage({ sessionId: chat.sessionId, value: value.session_id === chat.sessionId ? value : null });
        }
      })
      .catch(() => { if (!controller.signal.aborted) setUsage({ sessionId: chat.sessionId, value: null }); });
    return () => controller.abort();
  }, [chat.sessionId, chat.busy, historyRevision, health, compaction]);

  useEffect(() => {
    if (compaction !== 'done' && compaction !== 'failed') return;
    const timer = setTimeout(() => setCompaction(null), 2200);
    return () => clearTimeout(timer);
  }, [compaction]);

  const toggleChat = useCallback((id: string) => update(prev => toggleSegment(prev, id)), [update]);
  const onHistoryRefresh = useCallback(() => setHistoryRevision(value => value + 1), []);
  const { preview, startPreview, finishPreview, togglePreview, switchHistory, remember, forget, loadSelectionHistory,
    reloadHistory, invalidateHistoryRefresh, committedKey, blankDraftId, loadingHistory, cachedSelection } =
    useSelectionHistory(chatRef, navigationVersion, navigationHistory, update, onHistoryRefresh, setRetry);

  const { stream, detach, observe, trackDelivery } = useTurnStream({
    chat: chatRef, selectionHistory: navigationHistory, syncQueue: syncRef, update,
    refreshSessions, reloadHistory, invalidateHistoryRefresh, setCompaction, setOnline,
  });

  const onRequested = useCallback((id: string | null, waiting: boolean) => {
    startPreview(id, waiting);
    if (window.innerWidth < 768) setSidebarOpen(false);
  }, [startPreview]);

  const currentSession = useCallback(() => chatRef.current.sessionId, []);
  const deliveryFailed = useCallback((error: unknown) => {
    if (error instanceof NetworkError) setOnline(false);
    update(prev => ({ ...prev, error: error instanceof Error ? error.message : '发送失败' }));
  }, [update]);
  const onSelected = useCallback((sessionId: string | null, latest: boolean, confirmed?: ChatState) => {
    // 后端提交当前视图的新绑定后才解除原关联。
    ++navigationVersion.current;
    detach();
    navigationHistory.current = null;
    offlineRecoverySession.current = null;
    revision.current = null;
    changeQueue([]);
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
  }, [changeQueue, detach, finishPreview, loadSelectionHistory, setDialog, update]);
  const onNavigationFailure = useCallback((error: unknown) => {
    finishPreview(false);
    const selected = chatRef.current;
    if (selected.sessionId && !selected.messages.length && !stream.current && !navigationHistory.current) {
      loadSelectionHistory(selected.sessionId);
    }
    update(prev => ({ ...prev, error: error instanceof Error ? error.message : '会话切换失败' }));
  }, [finishPreview, loadSelectionHistory, stream, update]);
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
      rows: [], count: 0, ...reviewCache.current[kind], loading: true,
    };
    setPanel(opening);
    try {
      // 两份列表均属于 Vault，等待切换会话时也可读取。
      const result = await api.runCommand({ line: '/' + kind, session_id: null, confirmed: false });
      const next = panelFor(result);
      if (result.status !== 'ok' || !next || !('rows' in next) || next.kind !== kind) {
        throw new Error(result.message || 'Unable to load the list.');
      }
      if (sequence !== commandSequence.current) return;
      reviewCache.current[kind] = { rows: next.rows, count: next.count };
      setPanel(current => current === opening ? next : current);
    } catch (error) {
      if (sequence !== commandSequence.current) return;
      const loadError = error instanceof Error ? error.message : 'Unable to load the list.';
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
        throw new Error(result.message || 'Unable to load the list.');
      }
      if (sequence !== commandSequence.current) return;
      saveTopics(next.topics);
      setPanel(current => current === opening ? { kind: 'topics', topics: next.topics } : current);
    } catch (error) {
      if (sequence !== commandSequence.current) return;
      const loadError = error instanceof Error ? error.message : 'Unable to load the list.';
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
    if (bare === '/pending' || bare === '/inferences') {
      return openReview(bare === '/pending' ? 'pending' : 'inferences');
    }
    if (bare === '/topics') {
      return openTopics();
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
    if (bare === '/sessions') {
      setPanel({ kind: 'sessions' });
    } else if (readTitle && !(dialog?.kind === 'panel' && panelMatches(dialog.panel, readTitle))) {
      setPanel(bare === '/dream status'
        ? { kind: 'dream', state: 'loading' }
        : { title: readTitle, message: 'Loading…' });
    } else if (!readTitle && !review && !messageAction && (confirmed || !parent)) {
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
        reviewCache.current[commandPanel.kind] = { rows: commandPanel.rows, count: commandPanel.count };
      }
      if (review) {
        if (result.status !== 'ok' || !commandPanel || !('rows' in commandPanel) || commandPanel.kind !== review.kind) {
          throw new Error(result.message || 'Unable to update the candidate.');
        }
        if (canPresent()) setPanel(commandPanel);
        return result;
      }
      if (result.status === 'confirm_required' && !(commandPanel && 'rows' in commandPanel && commandPanel.edit)) {
        if (!canPresent()) return;
        open({ kind: 'confirm', line: requestLine, message: result.message, parent, triggerLabel });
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
        const message = error instanceof Error ? error.message : 'The request failed.';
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

  const syncQueue = useCallback(async (receipt?: TurnReceipt) => {
    if (navigation.current) return;
    const version = navigationVersion.current;
    const response = await readQueue().catch(error => {
      if (!receipt) throw error;
      if (version === navigationVersion.current && !navigation.current) void observe(receipt);
      return null;
    });
    if (!response || (response.stale && !receipt)) return;
    const { state } = response;
    if (version !== navigationVersion.current || navigation.current) return;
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
    if (active) void observe(active);
    else if (!stream.current && revision.current?.session === state.session_id && revision.current.value !== state.revision) {
      revision.current = { session: state.session_id, value: state.revision };
      await reloadHistory(state.session_id);
      return;
    }
    revision.current = { session: state.session_id, value: state.revision };
  }, [changeQueue, forget, navigation, observe, readQueue, reconcileSelection, refreshSessions, reloadHistory, stream, update]);

  syncRef.current = syncQueue;
  const removeQueued = useCallback((index: number) => {
    const item = queueRef.current[index];
    if (item) void removeQueuedTurn(item.turn_id).then(() => syncQueue()).catch(() => undefined);
  }, [syncQueue]);

  const discardFailedEdit = useCallback((sessionId: string, editId?: string) => {
    const saved = failedEditsRef.current[sessionId];
    if (editId && saved?.draft.editId && saved.draft.editId !== editId) return;
    forgetEdit(sessionId, editId ?? saved?.draft.editId);
    const next = { ...failedEditsRef.current };
    delete next[sessionId];
    failedEditsRef.current = next;
    setFailedEdits(next);
  }, []);

  const openMessageEditor = useCallback((
    sessionId: string, messageId: string, draft: EditedDraft, warning?: string,
  ) => {
    const state = chatRef.current;
    if (state.sessionId !== sessionId || findLastUserMessage(state.messages)?.savedId !== messageId
        || failedEditsRef.current[sessionId]) return;
    showFailedEdit({ sessionId, messageId, draft, mode: 'compose', dirty: false, error: '', warning });
  }, [showFailedEdit]);

  const reviseFailedEdit = useCallback((sessionId: string, draft: EditedDraft) => {
    const saved = failedEditsRef.current[sessionId];
    if (!saved || saved.mode === 'retry') return;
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
      const result = await runCommand('/undo', false, undefined, { sessionId, messageId });
      return result?.status === 'ok' && typeof result.data?.restored === 'string';
    }
    if (editing.current || navigation.current || chatRef.current.sessionId !== sessionId
      || (checkingSelection && offlineRecoverySession.current !== sessionId)) return false;
    const finishEdit = beginEdit();
    const editId = replacement.editId ?? newRequestId();
    let draft: EditedDraft = { ...replacement, editId };
    const previous = failedEditsRef.current[sessionId];
    const pending = 'Delivery could not be confirmed. Retry this edit to check its receipt.';
    let warning = persistEdit(previous?.mode === 'retry' ? previous : {
      sessionId, messageId, draft, mode: 'edit', error: 'This edit was interrupted before it was submitted.',
    }).warning;
    try {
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
      if (!navigation.current && chatRef.current.sessionId === sessionId) setSendRevision(value => value + 1);
      await submitChat({ session_id: sessionId, message: draft.text }, files, messageId, editId);
      discardFailedEdit(sessionId, editId);
    } catch (error) {
      const code = error instanceof ApiError ? error.code : undefined;
      if (draft.files && !code) draft = { ...draft, receiptUnknown: true };
      if (code === 'edit_not_sent') draft = { ...draft, receiptUnknown: false };
      const rejected = ['edit_not_sent', 'invalid_upload', 'empty_message', 'command_required', 'upload_too_large'].includes(code ?? '');
      const stale = ['edit_conflict', 'session_mismatch', 'session_not_found'].includes(code ?? '');
      const mode = stale ? 'stale' : !draft.receiptUnknown && (!draft.files || rejected) ? 'edit' : 'retry';
      const message = error instanceof ApiError ? error.message : draft.files ? pending
        : error instanceof Error ? error.message : 'Could not read the original attachments.';
      showFailedEdit(persistEdit({ sessionId, messageId, draft, error: message, mode, warning }));
    } finally {
      finishEdit();
      if (chatRef.current.sessionId === sessionId) {
        if (!stream.current) void reloadHistory(sessionId).then(() => syncQueue()).catch(() => undefined);
        else void syncQueue().catch(() => undefined);
      }
    }
    // 将失败的草稿保存在原消息行之外，因为其他客户端或本端已受理的请求可能已移除该行。
    return true;
  }, [beginEdit, checkingSelection, discardFailedEdit, editing, navigation, reloadHistory, runCommand, showFailedEdit, stream, syncQueue]);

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
  }, []);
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
    setSendRevision(value => value + 1);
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
    if (!trimmed) return Promise.resolve();
    if (isCommandLine(trimmed)) return runCommand(trimmed).then(() => {});
    return sendDelivery(chatRef.current.sessionId, trimmed, files, queueSubmission);
  }, [queueSubmission, runCommand, sendDelivery]);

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
    if (!suspended) void refresh();
    return () => {
      stopped = true;
      clearTimeout(timer);
      accelerateQueuePolling.current = () => {};
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('focus', onFocus);
    };
  }, [chat.sessionId, checkingSelection, sidebarOpen, syncQueue]);

  const insert = useCallback(async (text: string) => {
    if (navigation.current || checkingSelection) return false;
    const version = navigationVersion.current;
    const turnId = stream.current?.turnId ?? chatRef.current.turnId;
    if (!chatRef.current.busy || turnId == null || editing.current) {
      update((prev) => ({ ...prev, error: 'Cannot insert now. Enter queues the message while a reply is running.' }));
      return false;
    }
    try {
      await api.insertMessage(turnId, chatRef.current.sessionId, text);
      if (version === navigationVersion.current) setSendRevision(value => value + 1);
      return true;
    } catch (error) {
      if (version === navigationVersion.current) {
        update((prev) => ({ ...prev, error: error instanceof Error ? error.message : 'The message was not inserted.' }));
      }
      return false;
    }
  }, [checkingSelection, editing, navigation, stream, update]);

  // 停止请求的在途状态：受理后按钮禁用，直到回合结束或请求失败。
  const [stopping, setStopping] = useState(false);
  const stoppingRef = useRef(false);
  const stop = useCallback(async () => {
    if (navigation.current || checkingSelection || stoppingRef.current) return;
    const version = navigationVersion.current;
    const turnId = stream.current?.turnId ?? chatRef.current.turnId;
    if (turnId == null) return;
    stoppingRef.current = true;
    setStopping(true);
    try {
      await api.cancelTurn(turnId);
    } catch {
      // 请求失败时立即恢复停止按钮，用户可以直接重试。
      stoppingRef.current = false;
      setStopping(false);
      if (version === navigationVersion.current) update((prev) => ({ ...prev, error: '停止请求失败，回复仍可能在生成' }));
    }
  }, [checkingSelection, navigation, stream, update]);

  // 取消请求受理成功后保持 Stopping 态，直到该回合结束（busy 清除）。
  useEffect(() => {
    if (!chat.busy && stoppingRef.current) {
      stoppingRef.current = false;
      setStopping(false);
    }
  }, [chat.busy]);

  const newSession = useCallback(() => navigate(null), [navigate]);
  const selectSession = useCallback((sessionId: string) => {
    if (!navigation.current && !checkingSelection && chatRef.current.sessionId === sessionId && offlineRecoverySession.current !== sessionId) {
      if (window.innerWidth < 768) setSidebarOpen(false);
      return Promise.resolve(true);
    }
    return navigate(sessionId);
  }, [checkingSelection, navigate, navigation]);

  const archiveSession = useCallback(async (session: SessionInfo) => {
    try {
      await api.archiveSession(session.id);
      forget(session.id);
      if (chatRef.current.sessionId === session.id) {
        update(() => addInfo(initialChatState, 'This conversation was moved to Archive.'));
        changeQueue([]);
        setQueuePaused(false);
      }
      await refreshSessions();
    } catch (error) {
      update(prev => ({ ...prev, error: error instanceof Error ? error.message : 'Archiving failed.' }));
    }
  }, [changeQueue, forget, refreshSessions, update]);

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
        ? { kind: 'delete', target: { ...target, notice: error instanceof Error ? error.message : 'Could not load related pending items.' } }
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
      if (error instanceof ApiError && error.code === 'pending_changed') {
        requestDeleteSession(target, error.message, deleting);
        return;
      }
      setDialog(current => current?.kind === 'delete' && current.target === deleting
        ? { kind: 'delete', target: { ...target, notice: error instanceof Error ? error.message : 'Deletion failed.' } }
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
        if (saved) await navigate(saved);
        if (!alive) return;
        const [info, listing] = await Promise.all([api.health(), api.listSessions()]);
        if (!alive) return;
        setHealth(info);
        if (version === navigationVersion.current && sessionListVersion === sessionsVersion.current) {
          setSessions(listing.items);
        }
        void loadCatalog();
        setOnline(true);
        if (!info.static_ready) {
          update((prev) => ({ ...prev, error: 'Web 静态资源未构建，请运行 scripts/build_web.py' }));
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
      } catch {
        if (alive) {
          setOnline(false);
          errorRetry.current = () => {
            void refreshSessions();
            void refreshHealth();
            void loadCatalog();
          };
          update((prev) => ({ ...prev, error: 'Could not reach the backend.' }));
        }
      }
    })();
    const goOnline = () => setOnline(true);
    const goOffline = () => setOnline(false);
    const onPageHide = (event: PageTransitionEvent) => {
      if (!event.persisted) void api.disconnect().catch(() => undefined);
    };
    window.addEventListener('pagehide', onPageHide);
    window.addEventListener('online', goOnline);
    window.addEventListener('offline', goOffline);
    return () => {
      alive = false;
      window.removeEventListener('online', goOnline);
      window.removeEventListener('offline', goOffline);
      window.removeEventListener('pagehide', onPageHide);
      detach();
    };
  }, [detach, loadCatalog, loadSelectionHistory, navigate, observe, readQueue, refreshHealth, refreshSessions, remember, update]);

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
  }, [runCommand]);

  return {
    chat,
    sendRevision, preview: preview?.chat, loadingHistory, cachedSelection, selectionVersion: preview?.key ?? committedKey.current, sendAfterSelection,
    composerDraftId: preview?.draftId ?? chat.sessionId ?? blankDraftId.current,
    checkingSelection,
    deliveries: { items: outgoing, retry: deliveries.retry, discard },
    contextUsage: usage?.sessionId === chat.sessionId ? usage.value : undefined,
    compaction,
    sessions,
    replyingSessionIds,
    health,
    online,
    sidebarOpen,
    setSidebarOpen,
    toggleSidebar,
    refreshSessions,
    renameSession,
    send,
    insert,
    queued: queued.map(item => item.text),
    queuePaused,
    removeQueued,
    undoing,
    actOnLastMessage,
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
      update((prev) => ({ ...prev, error: null }));
    },
    retryError: () => {
      const fn = errorRetry.current;
      errorRetry.current = null;
      update((prev) => ({ ...prev, error: null }));
      fn?.();
    },
  };
}
