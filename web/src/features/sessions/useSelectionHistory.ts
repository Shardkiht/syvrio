import { describeError } from '../../shared/errors';
import { useCallback, useRef, useState, type MutableRefObject } from 'react';
import { api, ApiError, NetworkError } from '../../api/client';
import { initialChatState, loadHistory, toggleSegment, type ChatState } from '../chat/chat';
import type { HistoryResponse } from '../../types';

type Snapshot = { chat: ChatState; version?: string };
type Preview = { key: number; draftId: string; chat: ChatState; source?: Snapshot };
const MAX_CACHED_SESSIONS = 8;

export function useSelectionHistory(
  chat: MutableRefObject<ChatState>, version: MutableRefObject<number>,
  history: MutableRefObject<Promise<void> | null>, update: (fn: (prev: ChatState) => ChatState) => void,
  onRefresh: () => void, setRetry: (fn: (() => void) | null) => void,
) {
  const selfRef = useRef<(id: string) => void>(() => {});
  const [preview, setPreview] = useState<Preview | null>(null);
  const [reading, setReading] = useState(false);
  const sequence = useRef(0);
  const refreshSequence = useRef(0);
  const invalidateHistoryRefresh = useCallback(() => { ++refreshSequence.current; }, []);
  const committedKey = useRef(0);
  const committedCacheHit = useRef(false);
  const blankDraftId = useRef('new/0');
  const active = useRef<Preview | null>(null);
  const cache = useRef(new Map<string, Snapshot>());
  const binding = useRef<string | null>(null);
  const remember = useCallback((data: HistoryResponse, version = data.history_version) => {
    const snapshot = { chat: loadHistory(initialChatState, data), version };
    cache.current.delete(data.session_id);
    cache.current.set(data.session_id, snapshot);
    if (cache.current.size > MAX_CACHED_SESSIONS) cache.current.delete(cache.current.keys().next().value!);
    return snapshot.chat;
  }, []);
  const updateCachedSnapshot = useCallback((sessionId: string, nextChat: ChatState, version?: string) => {
    const snapshot: Snapshot = { chat: nextChat, version };
    cache.current.delete(sessionId);
    cache.current.set(sessionId, snapshot);
    if (cache.current.size > MAX_CACHED_SESSIONS) cache.current.delete(cache.current.keys().next().value!);
  }, []);
  /** 用后端历史重建视图，同时从当前状态继承已加载分页与折叠面板展开态，并刷新缓存快照。 */
  const applyHistory = useCallback((data: HistoryResponse, previous: ChatState): ChatState => {
    const next = loadHistory(previous, data);
    const snapshot = { chat: next, version: data.history_version };
    cache.current.delete(data.session_id);
    cache.current.set(data.session_id, snapshot);
    if (cache.current.size > MAX_CACHED_SESSIONS) cache.current.delete(cache.current.keys().next().value!);
    return next;
  }, []);
  const forget = useCallback((id: string) => {
    cache.current.delete(id);
    if (binding.current === id) binding.current = null;
    if (active.current?.chat.sessionId === id) {
      active.current = { ...active.current, chat: { ...initialChatState, sessionId: id }, source: undefined };
      setPreview(active.current);
    }
  }, []);

  const startPreview = useCallback((id: string | null, waiting: boolean) => {
    const key = ++sequence.current;
    const draftId = id ?? (waiting && chat.current.sessionId === null ? `new/${key}` : blankDraftId.current);
    const cached = id === null ? undefined : cache.current.get(id);
    const view = { key, draftId, chat: cached?.chat ?? { ...initialChatState, sessionId: id }, source: cached };
    active.current = view;
    setPreview(view);
  }, [chat]);

  const switchHistory = useCallback(async (id: string) => {
    // 保留实际发出的快照以便比较，即使另一轮刷新在其间完成。
    binding.current = id;
    const intent = active.current?.key;
    const cached = cache.current.get(id);
    const request = cached?.version ? api.switchSession(id, cached.version) : api.switchSession(id);
    const result = await request.catch((error: unknown) => {
      if (error instanceof ApiError && error.status === 404) forget(id);
      throw error;
    });
    if (result.session_id !== id) throw new NetworkError('Could not confirm the requested conversation.');
    if (binding.current !== id) return undefined; // 并发的归档操作已丢弃这份快照。
    if (result.history?.session_id === id) return remember(result.history, result.history_version);
    if (result.history === null && cached?.version && result.history_version === cached.version) {
      if (cache.current.get(id) === cached) {
        cache.current.delete(id);
        cache.current.set(id, cached);
      }
      const visible = active.current;
      return visible?.source === cached && visible.key === intent ? visible.chat : cached.chat;
    }
    // 旧版后端会确认绑定，但不返回快照。
    return undefined;
  }, [forget, remember]);

  const finishPreview = useCallback((commit: boolean) => {
    const current = active.current;
    active.current = null;
    setPreview(null);
    if (commit) {
      committedKey.current = current?.key ?? ++sequence.current;
      committedCacheHit.current = Boolean(current?.source);
      if (current?.chat.sessionId === null) blankDraftId.current = current.draftId;
    }
    return current?.chat;
  }, []);

  const togglePreview = useCallback((segmentId: string) => {
    const view = active.current;
    if (!view) return;
    active.current = { ...view, chat: toggleSegment(view.chat, segmentId) };
    setPreview(active.current);
  }, []);

  const reloadHistory = useCallback(async (id: string | null, reason: 'refresh' | 'stream-ended' = 'refresh'): Promise<boolean> => {
    if (!id || chat.current.sessionId !== id || (chat.current.busy && reason !== 'stream-ended')) return false;
    const request = ++refreshSequence.current;
    const selection = version.current;
    try {
      const data = await api.history(id);
      if (request === refreshSequence.current && selection === version.current && chat.current.sessionId === id && data.session_id === id) {
        update(prev => applyHistory(data, prev));
        onRefresh();
        return true;
      }
      return false;
    } catch {
      // 刷新失败后，当前显示的对话仍可使用。
      return false;
    }
  }, [chat, onRefresh, applyHistory, update, version]);

  const fetchHistorySnapshot = useCallback(async (id: string | null, reason: 'refresh' | 'stream-ended' = 'refresh') => {
    if (!id || chat.current.sessionId !== id || (chat.current.busy && reason !== 'stream-ended')) return null;
    const request = ++refreshSequence.current;
    const selection = version.current;
    try {
      const data = await api.history(id);
      return {
        commit: () => {
          if (request === refreshSequence.current && selection === version.current && chat.current.sessionId === id && data.session_id === id) {
            update(prev => applyHistory(data, prev));
            onRefresh();
            return true;
          }
          return false;
        },
      };
    } catch {
      return null;
    }
  }, [chat, onRefresh, applyHistory, update, version]);

  const loadSelectionHistory = useCallback((id: string) => {
    const revision = version.current;
    const current = () => revision === version.current && chat.current.sessionId === id;
    setReading(true);
    const loading = api.history(id).then(snapshot => {
      if (current() && !chat.current.busy && snapshot.session_id === id) update(prev => applyHistory(snapshot, prev));
    }).catch((error: unknown) => {
      if (current()) {
        setRetry(() => selfRef.current(id));
        update(prev => ({ ...prev, error: describeError(error) }));
      }
    }).finally(() => {
      if (history.current === loading) {
        history.current = null;
        setReading(false);
      }
    });
    history.current = loading;
  }, [chat, history, applyHistory, setRetry, update, version]);
  selfRef.current = loadSelectionHistory;

  return { preview, startPreview, finishPreview, togglePreview, switchHistory, remember, updateCachedSnapshot, forget, loadSelectionHistory, reloadHistory, fetchHistorySnapshot, invalidateHistoryRefresh, committedKey, blankDraftId,
    cachedSelection: preview ? Boolean(preview.source) : committedCacheHit.current,
    loadingHistory: preview ? preview.chat.sessionId !== null && !preview.source : reading && history.current !== null };
}
