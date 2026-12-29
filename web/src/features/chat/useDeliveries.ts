import { describeError, ErrorCode } from '../../shared/errors';
import { tNow } from '../../shared/i18n';
import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, NetworkError, newRequestId, submitChat, submitChatBatch, type BatchTurnReceipt, type TurnReceipt } from '../../api/client';
import { readEditFiles, removeEditFiles, saveEditFiles } from './editFiles';

export type Delivery = {
  id: string;
  sessionId: string | null;
  displaySessionId?: string;
  text: string;
  attachments: { id: string; name: string; media_type: string }[];
  files?: readonly File[];
  error?: string;
  reconnect?: boolean;
  receipt?: TurnReceipt;
  /** 正在等待当前回合安全边界注入的乐观插队消息。 */
  inserting?: boolean;
  /** 停止生成后正在平滑回落到下方排队条的过渡态。 */
  returning?: boolean;
  /** 发送时回合仍忙或队列暂停：先直接显示在排队条，等待服务器确认。 */
  optimisticQueue?: boolean;
};

const key = 'syvrio.outbox.v1';
function recover(): Delivery[] {
  try {
    const items: Delivery[] = JSON.parse(sessionStorage.getItem(key) ?? '[]');
    return items.filter(item => /^[a-f0-9]{32}$/.test(item.id) && typeof item.text === 'string'
      && (item.sessionId === null || typeof item.sessionId === 'string') && Array.isArray(item.attachments))
      .map(item => ({ ...item, error: item.error || 'Delivery unconfirmed. Retry to check.' }));
  } catch { return []; }
}

function transient(error: unknown) {
  return error instanceof NetworkError || (error instanceof ApiError
    && (error.code === ErrorCode.BACKEND_UNAVAILABLE || [502, 503, 504].includes(error.status ?? 0)));
}

type Schedule = (task: () => Promise<void>, onFailure: (error: unknown) => void) => Promise<void>;
const immediately: Schedule = (task, onFailure) => task().catch(onFailure);

export function useDeliveries(
  currentSession: () => string | null,
  accepted: (receipt: TurnReceipt) => Promise<void> | void,
  failed?: (error: unknown) => void,
  scheduleRetry: Schedule = immediately,
  trackDelivery?: (submissionId: string) => () => void,
) {
  const [items, setItems] = useState<Delivery[]>(recover);
  const pending = useRef(items);
  const active = useRef(new Set<string>());
  const publish = useCallback((next: Delivery[]) => {
    pending.current = next;
    setItems(next);
    try {
      const unconfirmed = next.filter(item => !item.receipt);
      if (unconfirmed.length) sessionStorage.setItem(key, JSON.stringify(unconfirmed.map(({ files: _files, ...item }) => item)));
      else sessionStorage.removeItem(key);
    } catch { /* 已打开的标签页仍保留完整消息和文件。 */ }
  }, []);
  const discard = useCallback((id: string) => {
    const item = pending.current.find(row => row.id === id);
    if (!item) return;
    publish(pending.current.filter(item => item.id !== id));
    if (item.attachments.length) void removeEditFiles(id).catch(() => {});
  }, [publish]);

  const deliver = useCallback(async (item: Delivery, fresh: boolean, schedule: Schedule) => {
    if (active.current.has(item.id) || (!fresh && !pending.current.some(row => row.id === item.id && row.error))) return;
    active.current.add(item.id);
    const stopTracking = trackDelivery?.(item.id);
    let presenting = false;
    const update = (value: Delivery) => publish(pending.current.map(row => row.id === item.id ? { ...row, ...value } : row));
    if (fresh) publish([...pending.current, item]);
    else update({ ...item, error: undefined });
    const backup = fresh && item.files?.length
      ? saveEditFiles(item.id, item.attachments.map(file => file.id), item.files).catch(() => {}) : undefined;
    const onFailure = (error: unknown) => {
      if (!pending.current.some(row => row.id === item.id)) return;
      const latest = pending.current.find(row => row.id === item.id) ?? item;
      update({ ...latest, error: describeError(error), reconnect: transient(error) });
      failed?.(error);
    };
    try {
      await schedule(async () => {
        const latest = pending.current.find(row => row.id === item.id);
        if (!latest) return;
        item = latest;
        // 前一条首发取得会话 ID 后，后续新请求才绑定它；同空白会话随新消息一并重试的旧条目也同步绑定。
        if (item.sessionId === null && currentSession() !== null
            && (fresh || item.displaySessionId === currentSession())) {
          item = { ...item, sessionId: currentSession() };
          update(item);
        } else if ((item.displaySessionId ?? item.sessionId) !== currentSession()) {
          throw new Error(tNow('Return to this conversation to retry delivery.'));
        }
        await backup;
        const files = item.files ?? (item.attachments.length ? await readEditFiles(item.id, item.attachments) : []);
        const request = () => submitChat({ message: item.text, session_id: item.sessionId, submission_id: item.id }, files);
        let receipt: TurnReceipt;
        try {
          receipt = await request();
        } catch (error) {
          if (!transient(error)) throw error;
          await new Promise(resolve => setTimeout(resolve, 350));
          if (!pending.current.some(row => row.id === item.id)) return;
          receipt = await request();
        }
        if (!pending.current.some(row => row.id === item.id)) return;
        const sid = currentSession();
        if (sid !== null && sid !== receipt.session_id) { discard(item.id); return; }
        publish(pending.current.map(row => {
          if (row.id === item.id) return { ...row, displaySessionId: receipt.session_id, receipt, error: undefined };
          if (sid === null && row.sessionId === null && !row.displaySessionId) return { ...row, displaySessionId: receipt.session_id };
          return row;
        }));
        // 队列和历史接手之前保留已受理气泡，后续发送无需等待回放。
        presenting = true;
        void Promise.resolve().then(() => accepted(receipt))
          .catch(error => failed?.(error)).finally(() => {
            stopTracking?.();
            discard(item.id);
          });
      }, onFailure);
    } finally {
      if (!presenting) stopTracking?.();
      active.current.delete(item.id);
    }
  }, [accepted, currentSession, discard, failed, publish, trackDelivery]);

  const retry = useCallback(async (item: Delivery, options?: { optimisticQueue?: boolean }) => {
    if ((item.displaySessionId ?? item.sessionId) === currentSession()) {
      const next = options?.optimisticQueue === undefined
        ? item
        : { ...item, optimisticQueue: options.optimisticQueue };
      await deliver(next, false, scheduleRetry);
    }
  }, [currentSession, deliver, scheduleRetry]);

  useEffect(() => {
    const resume = async () => {
      for (const item of pending.current) {
        if (item.error && item.reconnect) await retry(item);
      }
    };
    window.addEventListener('online', resume);
    return () => window.removeEventListener('online', resume);
  }, [currentSession, retry]);

  const deliverBatch = useCallback(async (
    batch: Delivery[],
    freshItem: Delivery,
    schedule: Schedule,
  ) => {
    const ids = batch.map(entry => entry.id);
    const idSet = new Set(ids);
    const stopTrackers = ids.map(id => trackDelivery?.(id));
    for (const id of ids) active.current.add(id);
    let presenting = false;
    const stopAll = () => { for (const stop of stopTrackers) stop?.(); };
    const patchBatch = (updater: (row: Delivery) => Delivery) => {
      publish(pending.current.map(row => (idSet.has(row.id) ? updater(row) : row)));
    };
    const batchById = new Map(batch.map(entry => [entry.id, entry]));
    publish([
      ...pending.current.map(row => {
        const target = batchById.get(row.id);
        return target ? { ...row, ...target, error: undefined } : row;
      }),
      freshItem,
    ]);
    const backup = freshItem.files?.length
      ? saveEditFiles(freshItem.id, freshItem.attachments.map(file => file.id), freshItem.files).catch(() => {})
      : undefined;
    const onFailure = (error: unknown) => {
      const message = describeError(error);
      const canReconnect = transient(error);
      patchBatch(row => ({ ...row, error: message, reconnect: canReconnect }));
      failed?.(error);
    };
    try {
      await schedule(async () => {
        const currentRows = ids
          .map(id => pending.current.find(row => row.id === id))
          .filter((row): row is Delivery => Boolean(row));
        if (!currentRows.length) return;
        const currentSid = currentSession();
        const boundRows = currentRows.map(row => {
          if (row.sessionId === null && currentSid !== null
              && (row.id === freshItem.id || row.displaySessionId === currentSid)) {
            return { ...row, sessionId: currentSid };
          }
          if ((row.displaySessionId ?? row.sessionId) !== currentSid) {
            throw new Error(tNow('Return to this conversation to retry delivery.'));
          }
          return row;
        });
        const targetSession = boundRows[0].sessionId;
        if (boundRows.some((row, index) => row.sessionId !== currentRows[index].sessionId)) {
          const byId = new Map(boundRows.map(row => [row.id, row]));
          patchBatch(row => byId.get(row.id) ?? row);
        }
        await backup;
        const payload = await Promise.all(boundRows.map(async row => ({
          message: row.text,
          submission_id: row.id,
          files: row.files ?? (row.attachments.length ? await readEditFiles(row.id, row.attachments) : []),
        })));
        const request = () => submitChatBatch(targetSession, payload);
        let batchReceipt: BatchTurnReceipt;
        try {
          batchReceipt = await request();
        } catch (error) {
          if (!transient(error)) throw error;
          await new Promise(resolve => setTimeout(resolve, 350));
          if (!ids.some(id => pending.current.some(row => row.id === id))) return;
          batchReceipt = await request();
        }
        const liveIds = ids.filter(id => pending.current.some(row => row.id === id));
        if (!liveIds.length) return;
        const sid = currentSession();
        const resolvedSession = batchReceipt.session_id;
        if (sid !== null && resolvedSession !== null && sid !== resolvedSession) {
          for (const id of liveIds) discard(id);
          return;
        }
        const receiptBySub = new Map(
          batchReceipt.receipts
            .filter(receipt => Boolean(receipt.submission_id))
            .map(receipt => [receipt.submission_id!, receipt]),
        );
        publish(pending.current.map(row => {
          if (idSet.has(row.id)) {
            const receipt = receiptBySub.get(row.id) ?? batchReceipt.active ?? batchReceipt.receipts[0];
            return {
              ...row,
              displaySessionId: resolvedSession ?? row.displaySessionId,
              receipt,
              error: undefined,
            };
          }
          if (sid === null && resolvedSession !== null && row.sessionId === null && !row.displaySessionId) {
            return { ...row, displaySessionId: resolvedSession };
          }
          return row;
        }));
        presenting = true;
        const handoff: TurnReceipt[] = [];
        const historyReceipt = batchReceipt.receipts.find(receipt => receipt.history_only);
        if (historyReceipt) handoff.push(historyReceipt);
        if (batchReceipt.active) handoff.push(batchReceipt.active);
        else if (!historyReceipt && batchReceipt.receipts[0]) handoff.push(batchReceipt.receipts[0]);
        void Promise.resolve().then(async () => {
          for (const receipt of handoff) await accepted(receipt);
        }).catch(error => failed?.(error)).finally(() => {
          stopAll();
          for (const id of liveIds) discard(id);
        });
      }, onFailure);
    } finally {
      if (!presenting) stopAll();
      for (const id of ids) active.current.delete(id);
    }
  }, [accepted, currentSession, discard, failed, publish, trackDelivery]);

  const send = useCallback((sessionId: string | null, text: string, files: readonly File[], schedule = immediately,
    options?: { optimisticQueue?: boolean }) => {
    // 同一会话前面有因网络/服务中断或未确认而失败的消息时，发新消息整批按原顺序一并提交：
    // 空闲态由后端合入同一回合直接回复（不进队列），忙碌态整体排入队列。
    const retryable = pending.current.filter(row =>
      (row.displaySessionId ?? row.sessionId) === sessionId
      && Boolean(row.error)
      && row.reconnect !== false
      && !row.receipt
      && !active.current.has(row.id));
    const id = newRequestId();
    const optimisticQueue = Boolean(options?.optimisticQueue);
    const freshItem: Delivery = {
      id,
      sessionId,
      text,
      files,
      optimisticQueue,
      attachments: files.map((file, i) => ({ id: String(i), name: file.name, media_type: file.type })),
    };
    if (!retryable.length) return deliver(freshItem, true, schedule);
    const batch = [
      ...retryable.map(row => ({ ...row, optimisticQueue })),
      freshItem,
    ];
    return deliverBatch(batch, freshItem, schedule);
  }, [deliver, deliverBatch]);
  return { items, send, retry, discard };
}
