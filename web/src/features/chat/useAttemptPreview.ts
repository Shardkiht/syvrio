import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../../api/client';
import { describeError } from '../../shared/errors';
import { buildAttemptMessage, replaceTurnAttempt, type ChatState, type ReplyMessage } from './chat';

export type SwitchingAttempt = { turnRoot: string; targetId: string } | null;

/** 只读版本翻看（历史中段、更早分页及归档会话），带按轮次中止与防乱序覆盖。 */
export function useAttemptPreview(
  sessionId: string | null,
  archived: boolean,
  updateState: (updater: (prev: ChatState) => ChatState) => void,
) {
  const [switchingAttempt, setSwitchingAttempt] = useState<SwitchingAttempt>(null);
  const [attemptErrors, setAttemptErrors] = useState<Record<string, string>>({});
  const requests = useRef(new Map<string, { token: number; controller: AbortController }>());
  const seq = useRef(0);
  const sessionRef = useRef(sessionId);
  sessionRef.current = sessionId;

  const reset = useCallback(() => {
    for (const entry of requests.current.values()) entry.controller.abort();
    requests.current.clear();
    setSwitchingAttempt(null);
    setAttemptErrors({});
  }, []);

  useEffect(() => {
    reset();
    return reset;
  }, [sessionId, archived, reset]);

  const switchAttempt = useCallback(async (
    targetSessionId: string,
    turnRoot: string,
    attemptId: string,
    _mode: 'select' | 'preview',
    targetArchived = archived,
  ): Promise<boolean> => {
    if (!sessionId || targetSessionId !== sessionId) return false;
    requests.current.get(turnRoot)?.controller.abort();
    const token = ++seq.current;
    const controller = new AbortController();
    requests.current.set(turnRoot, { token, controller });
    setSwitchingAttempt({ turnRoot, targetId: attemptId });
    setAttemptErrors(prev => {
      if (!(turnRoot in prev)) return prev;
      const next = { ...prev };
      delete next[turnRoot];
      return next;
    });
    try {
      const response = await api.readTurnAttempt(
        targetSessionId,
        turnRoot,
        attemptId,
        Boolean(targetArchived),
        controller.signal,
      );
      const active = requests.current.get(turnRoot);
      if (!active || active.token !== token || controller.signal.aborted || sessionRef.current !== targetSessionId) {
        return false;
      }
      updateState(prev => {
        const existing = prev.messages.find(
          (message): message is ReplyMessage =>
            (message.role === 'assistant' || (message.role === 'info' && Boolean(message.retryable)))
            && message.attempt?.turnRoot === turnRoot,
        );
        const replacement = buildAttemptMessage(targetSessionId, response, Boolean(targetArchived), prev.messages);
        const nextAttempt = existing?.attempt && replacement.attempt
          ? {
              ...replacement.attempt,
              activeIndex: existing.attempt.activeIndex,
            }
          : replacement.attempt;
        return replaceTurnAttempt(prev, turnRoot, nextAttempt ? { ...replacement, attempt: nextAttempt } : replacement);
      });
      return true;
    } catch (error) {
      const active = requests.current.get(turnRoot);
      if (!active || active.token !== token || controller.signal.aborted || sessionRef.current !== targetSessionId) {
        return false;
      }
      setAttemptErrors(prev => ({ ...prev, [turnRoot]: describeError(error) }));
      return false;
    } finally {
      if (requests.current.get(turnRoot)?.token === token) {
        requests.current.delete(turnRoot);
        setSwitchingAttempt(prev => (prev?.turnRoot === turnRoot ? null : prev));
      }
    }
  }, [archived, sessionId, updateState]);

  return { switchingAttempt, attemptErrors, switchAttempt };
}
