import { useCallback, useEffect, useRef, type Dispatch, type MutableRefObject, type SetStateAction } from 'react';
import { ApiError, replayTurn, type TurnReceipt } from '../../api/client';
import { describeMessage } from '../../shared/errors';
import { reduceChat, startTurn, type ChatState } from './chat';
import type { CompactionPhase, StreamEvent } from '../../types';

type Options = {
  chat: MutableRefObject<ChatState>;
  selectionHistory: MutableRefObject<Promise<void> | null>;
  syncQueue: MutableRefObject<() => Promise<void>>;
  update: (fn: (state: ChatState) => ChatState) => void;
  reloadHistory: (id: string, reason: 'stream-ended') => Promise<boolean | void>;
  invalidateHistoryRefresh: () => void;
  refreshSessions: () => Promise<void>;
  setCompaction: Dispatch<SetStateAction<CompactionPhase | null>>;
  setOnline: (online: boolean) => void;
  onContextRefresh?: () => void;
  onMessageInserted?: (sessionId: string | null, text: string) => string | undefined;
  onCancelledSettled?: (sessionId: string) => Promise<{ reloaded: boolean; queueSynced: boolean }>;
};

const terminal = new Set(['done', 'cancelled', 'failed']);
// 连续无新事件推进的异常 EOF 重放达到上限后停止空转，改由历史与队列对账收敛状态。
const MAX_STALL_REPLAYS = 3;

export function useTurnStream({ chat, selectionHistory, syncQueue, update, reloadHistory, invalidateHistoryRefresh,
  refreshSessions, setCompaction, setOnline, onContextRefresh, onMessageInserted, onCancelledSettled }: Options) {
  const stream = useRef<{ controller: AbortController; turnId: number; settled: Promise<void> } | null>(null);
  // 只保留从提交到回执处理完毕的窗口。断流或切换会话都不代表生成结束。
  const deliveries = useRef(new Map<string, boolean>());
  const trackDelivery = useCallback((id: string) => {
    deliveries.current.set(id, false);
    return () => { deliveries.current.delete(id); };
  }, []);
  const detach = useCallback(() => {
    stream.current?.controller.abort();
    stream.current = null;
  }, []);
  useEffect(() => detach, [detach]);

  const observe = useCallback(async (receipt: TurnReceipt) => {
    if (stream.current || chat.current.sessionId !== receipt.session_id) return;
    if (receipt.submission_id && deliveries.current.get(receipt.submission_id)) return;
    const controller = new AbortController();
    let resolveSettled!: () => void;
    const settled = new Promise<void>(resolve => { resolveSettled = resolve; });
    const subscription = { controller, turnId: receipt.turn_id, settled };
    stream.current = subscription;
    const current = () => !controller.signal.aborted && chat.current.sessionId === receipt.session_id;
    let seq = 0;
    let ended = false;
    let cancelled = false;
    let failedMessage: string | null = null;
    let stalled = false;
    let stallReplays = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let pending: StreamEvent[] = [];
    const flush = () => {
      clearTimeout(timer);
      timer = undefined;
      const batch = pending;
      pending = [];
      if (current() && batch.length) {
        const enriched = onMessageInserted
          ? batch.map(event => {
              if (event.type !== 'message_inserted') return event;
              if (event.submission_id) return event;
              const sid = event.session_id ?? chat.current.sessionId;
              const submissionId = onMessageInserted(sid, event.text || '');
              return submissionId ? { ...event, submission_id: submissionId } : event;
            })
          : batch;
        update(prev => enriched.reduce(reduceChat, prev));
      }
    };
    const receive = (event: StreamEvent) => {
      if (!current() || event.seq <= seq) return;
      setOnline(true);
      seq = event.seq;
      stallReplays = 0;
      if (event.type === 'start' && event.turn_id != null) subscription.turnId = event.turn_id;
      if (event.type === 'compaction') {
        const phase = event.text;
        if (phase === 'running' || phase === 'done' || phase === 'failed') setCompaction(phase);
        return;
      }
      if (event.type === 'tool_end') {
        onContextRefresh?.();
      }
      if (event.type === 'failed' || event.type === 'cancelled') {
        setCompaction(value => value === 'running' ? 'failed' : value);
      }
      ended = terminal.has(event.type);
      if (event.type === 'failed') {
        failedMessage = describeMessage(
          event.message || 'Request failed',
          event.code ?? undefined,
          event.params ?? undefined,
        );
      }
      if (event.type === 'cancelled') {
        cancelled = true;
      }
      if (ended && receipt.submission_id && deliveries.current.has(receipt.submission_id)) {
        deliveries.current.set(receipt.submission_id, true);
      }
      pending.push(event);
      if (event.type === 'failed' || event.type === 'cancelled') {
        // 失败与取消事件交给 finally 里的原子历史+队列刷新，避免先闪一段临时状态再跳变。
        clearTimeout(timer);
        timer = undefined;
      } else if (event.type === 'message_saved' || event.type === 'message_inserted') {
        flush();
        if (event.type === 'message_saved') void refreshSessions();
      } else if (timer === undefined) {
        timer = setTimeout(flush, 16);
      }
    };
    try {
      // 在所选会话的历史之上重放事件。视图之前切换到别处时，当前用户消息可能已经保存。
      if (selectionHistory.current) await selectionHistory.current;
      if (!current()) return;
      // 同一会话先前发出的历史刷新不能覆盖此回合，即使它在回合结束后才返回。
      invalidateHistoryRefresh();
      update(prev => {
        const saved = prev.messages.findIndex(
          m => m.role === 'user' && (
            (receipt.message_id && m.savedId === receipt.message_id) ||
            (receipt.retry_turn_root && m.savedId === receipt.retry_turn_root) ||
            (receipt.submission_id && m.submissionId === receipt.submission_id)
          ),
        );
        let keptEnd = saved;
        if (saved >= 0) {
          while (keptEnd + 1 < prev.messages.length && prev.messages[keptEnd + 1].role === 'user') {
            keptEnd += 1;
          }
        }
        const existingLive = saved >= 0 ? prev.messages[keptEnd + 1] : undefined;
        if (
          !receipt.merged?.length &&
          saved >= 0 &&
          existingLive?.role === 'assistant' &&
          existingLive.streaming &&
          existingLive.segments.length === 0 &&
          prev.messages.length === keptEnd + 2
        ) {
          return { ...prev, busy: true, turnId: null, sessionId: receipt.session_id, error: null };
        }
        if (
          !receipt.merged?.length &&
          saved >= 0 &&
          (Boolean(receipt.retry_turn_root) || (
            Boolean(receipt.message_id) && prev.messages[saved].role === 'user' && prev.messages[saved].savedId === receipt.message_id
          ))
        ) {
          // 纯重试或已落库用户消息续接时保留原用户消息（含附件）与同轮插话不动，仅将旧回复替换为流式占位。
          return {
            ...prev,
            busy: true,
            turnId: null,
            sessionId: receipt.session_id,
            error: null,
            messages: [
              ...prev.messages.slice(0, keptEnd + 1),
              { id: `retry-${receipt.turn_id}`, role: 'assistant', segments: [], streaming: true, interrupted: false },
            ],
          };
        }
        const baseline = saved < 0 ? prev : { ...prev, messages: prev.messages.slice(0, saved) };
        return startTurn(
          baseline,
          receipt.text,
          receipt.session_id,
          receipt.message_id ?? undefined,
          receipt.submission_id,
          undefined,
          receipt.merged,
        );
      });
      while (current() && !ended) {
        const seqBefore = seq;
        try {
          await replayTurn(receipt.turn_id, seq, receive, controller.signal);
          if (!ended && current()) {
            if (seq === seqBefore) {
              stallReplays += 1;
              if (stallReplays >= MAX_STALL_REPLAYS) {
                stalled = true;
                break;
              }
            } else {
              stallReplays = 0;
            }
            throw new Error('Stream interrupted');
          }
        } catch (error) {
          if (!current() || error instanceof ApiError) break;
          if (document.visibilityState === 'hidden') {
            // 移动端切后台时系统会挂起连接，不误报离线，回前台立即无缝续接。
            await new Promise<void>(resolve => {
              if (document.visibilityState !== 'hidden' || controller.signal.aborted) {
                resolve();
                return;
              }
              const done = () => {
                document.removeEventListener('visibilitychange', onWake);
                window.removeEventListener('pageshow', done);
                controller.signal.removeEventListener('abort', done);
                resolve();
              };
              const onWake = () => {
                if (document.visibilityState !== 'hidden') done();
              };
              document.addEventListener('visibilitychange', onWake);
              window.addEventListener('pageshow', done);
              controller.signal.addEventListener('abort', done, { once: true });
            });
            continue;
          }
          setOnline(false);
          // 流中断后先做一次队列对账探测后端可达性；恢复后由事件把 online 置回 true，
          // 缩短离线等待间隔，避免空等空闲超时才开始重连。
          await syncQueue.current().catch(() => undefined);
          await new Promise(resolve => setTimeout(resolve, 500));
        }
      }
    } finally {
      // 后端落库的 Reply failed / 取消态马上会由历史与队列刷新原子替换进来；
      // 若此时先 flush，会产生中间高度跳动，导致页面抽动。
      // 但若 reloadHistory 失败（返回 false）或刷新后仍处于 busy，必须兜底 flush 以释放 busy 并展示状态。
      let syncedQueue = false;
      if (failedMessage && current()) {
        clearTimeout(timer);
        timer = undefined;
        let reloaded: boolean;
        try {
          reloaded = (await reloadHistory(receipt.session_id, 'stream-ended')) !== false;
        } catch {
          reloaded = false;
        }
        if (!current()) {
          pending = [];
        } else if (reloaded && !chat.current.busy) {
          pending = [];
          void refreshSessions();
          setOnline(true);
        } else {
          flush();
          if (current()) {
            update(prev => ({
              ...prev,
              busy: false,
              turnId: null,
              error: prev.error ?? failedMessage,
            }));
          }
        }
      } else if (cancelled && current()) {
        clearTimeout(timer);
        timer = undefined;
        let reloaded: boolean;
        if (onCancelledSettled) {
          try {
            const outcome = await onCancelledSettled(receipt.session_id);
            reloaded = outcome.reloaded;
            syncedQueue = outcome.queueSynced;
          } catch {
            reloaded = false;
          }
        } else {
          try {
            reloaded = (await reloadHistory(receipt.session_id, 'stream-ended')) !== false;
          } catch {
            reloaded = false;
          }
        }
        if (!current()) {
          pending = [];
        } else if (reloaded && !chat.current.busy) {
          pending = [];
          void refreshSessions();
          setOnline(true);
        } else {
          flush();
          if (current()) {
            void refreshSessions();
            setOnline(true);
          }
        }
      } else if (stalled && current()) {
        flush();
        // 先解除本次失联流的占用，让队列对账在仍有活跃回合时可以重新挂载。
        if (stream.current?.controller === controller) stream.current = null;
        let reloaded: boolean;
        try {
          reloaded = (await reloadHistory(receipt.session_id, 'stream-ended')) !== false;
        } catch {
          reloaded = false;
        }
        let queueSynced = false;
        if (current()) {
          try {
            await syncQueue.current();
            queueSynced = true;
          } catch {
            queueSynced = false;
          }
        }
        // 历史或队列已确认没有进行中回合时释放 busy，避免无限重放并永久卡在忙碌态。
        if (current() && !stream.current && chat.current.busy && (reloaded || queueSynced)) {
          update(prev => ({ ...prev, busy: false, turnId: null }));
        }
        if (queueSynced) syncedQueue = true;
        void refreshSessions();
        if (current()) setOnline(true);
      } else {
        flush();
        if (current()) {
          await reloadHistory(receipt.session_id, 'stream-ended');
          void refreshSessions();
          if (current()) setOnline(true);
        }
      }
      const ownedStream = stream.current?.controller === controller;
      if (ownedStream) stream.current = null;
      if (current() && !syncedQueue && (ownedStream || stalled)) void syncQueue.current().catch(() => undefined);
      resolveSettled();
    }
  }, [chat, selectionHistory, syncQueue, refreshSessions, reloadHistory, invalidateHistoryRefresh, setCompaction, setOnline, update, onContextRefresh, onMessageInserted, onCancelledSettled]);
  return { stream, detach, observe, trackDelivery };
}
