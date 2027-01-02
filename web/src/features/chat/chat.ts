import type { HistoryItem, HistoryResponse, StreamEvent, TurnAttemptResponse } from '../../types';
import { tNow } from '../../shared/i18n';
import { describeMessage } from '../../shared/errors';

export interface TurnAttemptInfo {
  turnRoot: string;
  attemptId: string;
  index: number;
  activeIndex: number;
  total: number;
  ids: string[];
}

/** 有序片段保留思考、工具、结果、再次思考及回答的顺序。 */
export type Segment =
  | { kind: 'text'; id: string; content: string }
  | {
      kind: 'thinking';
      id: string;
      phase: number;
      text: string;
      done: boolean;
      collapsed: boolean;
      expanded: boolean;
      seconds: number | null;
    }
  | {
      kind: 'tool';
      id: string;
      name: string;
      done: boolean;
      display: string;
      detail?: { sessionId: string; recordId: string; length: number; archived: boolean };
      /** 调用仍在运行或后端未发送状态时为 null。 */
      ok: boolean | null;
      expanded: boolean;
    }
  | { kind: 'event'; id: string; text: string };

export type ChatMessage =
  | { id: string; savedId?: string; submissionId?: string; role: 'user'; content: string; at?: string; attachments?: HistoryItem['attachments'] }
  | {
      id: string;
      /** 同一回合多步助手记录合并展示时保留全部原消息 ID，供侧栏搜索定位跳转。 */
      mergedIds?: string[];
      role: 'assistant';
      segments: Segment[];
      streaming: boolean;
      interrupted: boolean;
      at?: string;
      attempt?: TurnAttemptInfo;
    }
  | {
      id: string;
      role: 'info';
      content: string;
      at?: string;
      earlierCursor?: number;
      folded?: boolean;
      title?: string;
      retryable?: boolean;
      attempt?: TurnAttemptInfo;
    };

export function findLastUserMessage(messages: readonly ChatMessage[]) {
  for (let i = messages.length - 1; i >= 0; i--) {
    const message = messages[i];
    if (message.role === 'user') return message;
  }
  return undefined;
}

export interface ChatState {
  messages: ChatMessage[];
  busy: boolean;
  turnId: number | null;
  sessionId: string | null;
  error: string | null;
}

let counter = 0;
const nextId = (prefix: string) => `${prefix}-${++counter}`;

export const initialChatState: ChatState = {
  messages: [],
  busy: false,
  turnId: null,
  sessionId: null,
  error: null,
};

export function startTurn(
  state: ChatState,
  text: string,
  sessionId: string | null,
  savedId?: string,
  submissionId?: string,
  attachments?: HistoryItem['attachments'],
  merged?: readonly { text: string; message_id?: string | null; submission_id?: string }[],
): ChatState {
  const now = new Date().toISOString();
  const extras: ChatMessage[] = (merged ?? []).map(item => ({
    id: nextId('u'),
    role: 'user',
    content: item.text,
    savedId: item.message_id ?? undefined,
    submissionId: item.submission_id,
    at: now,
  }));
  return {
    ...state,
    messages: [
      ...state.messages,
      {
        id: nextId('u'),
        role: 'user',
        content: text,
        savedId,
        submissionId,
        at: now,
        ...(attachments?.length ? { attachments } : {}),
      },
      ...extras,
      { id: nextId('a'), role: 'assistant', segments: [], streaming: true, interrupted: false },
    ],
    busy: true,
    turnId: null,
    sessionId,
    error: null,
  };
}

/** 流式回复期间可能插入命令结果，当前助手回合未必在列表末尾。
 *  从末尾向前查找，避免将后续增量拆成第二个助手气泡。
 *   */
function liveIndex(messages: ChatMessage[]): number {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message.role === 'assistant' && message.streaming) return index;
  }
  return -1;
}

/** 定位当前回合正在生成的助手消息，若缺失则创建。 */
function withLive(state: ChatState): { messages: ChatMessage[]; index: number } {
  const messages = [...state.messages];
  const index = liveIndex(messages);
  if (index >= 0) return { messages, index };
  messages.push({
    id: nextId('a'),
    role: 'assistant',
    segments: [],
    streaming: true,
    interrupted: false,
  });
  return { messages, index: messages.length - 1 };
}

function finishLive(
  state: ChatState,
  patch: (live: Extract<ChatMessage, { role: 'assistant' }>) => Extract<ChatMessage, { role: 'assistant' }>,
): ChatState {
  const messages = [...state.messages];
  const index = liveIndex(messages);
  if (index >= 0) {
    const live = messages[index];
    if (live.role === 'assistant') messages[index] = patch(live);
  }
  return { ...state, messages, busy: false, turnId: null };
}

function patchLive(
  state: ChatState,
  update: (segments: Segment[]) => Segment[],
): ChatState {
  const { messages, index } = withLive(state);
  const live = messages[index];
  if (live.role !== 'assistant') return state;
  // 复制各片段，避免状态更新函数修改与先前状态共用的对象。
  messages[index] = { ...live, segments: update(live.segments.map((segment) => ({ ...segment }))) };
  return { ...state, messages, sessionId: state.sessionId };
}

function activeThinking(segments: Segment[], phase: number): Segment | undefined {
  return [...segments].reverse().find(
    (segment) => segment.kind === 'thinking' && segment.phase === phase && !segment.done,
  ) as Segment | undefined;
}

export const MEMORY_WRITE_TOOLS = new Set([
  'memorize',
  'correct',
  'transition',
  'deprecate',
  'create_pending',
]);

/**
 * 判断一条工具调用是否属于已落盘的记忆写入（排除核验态与失败态）。
 * 此类调用沿用药丸样式，但默认展开并独立展示以便直接看到写入与前后改动。
 */
export function isMemoryWriteCommit(name: string, display: string, ok: boolean | null): boolean {
  if (!MEMORY_WRITE_TOOLS.has(name) || ok === false) return false;
  const trimmed = display.trim();
  if (!trimmed.startsWith('{')) return false;
  try {
    const parsed: unknown = JSON.parse(trimmed);
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) return false;
    const record = parsed as Record<string, unknown>;
    if (record.status === 'review_required' || typeof record.error === 'string') return false;
    return (
      (typeof record.memory === 'object' && record.memory !== null && !Array.isArray(record.memory))
      || (typeof record.pending === 'object' && record.pending !== null && !Array.isArray(record.pending))
    );
  } catch {
    return (
      /"(?:memory|pending)"\s*:/.test(trimmed)
      && !/"status"\s*:\s*"review_required"/.test(trimmed)
      && !/"error"\s*:/.test(trimmed)
    );
  }
}

export function reduceChat(state: ChatState, event: StreamEvent): ChatState {
  const sessionId = event.session_id ?? state.sessionId;
  const base: ChatState = { ...state, sessionId };

  switch (event.type) {
    case 'start':
      return { ...base, turnId: event.turn_id ?? null };

    case 'message_saved': {
      if (!event.message_id) return base;
      const reversed = [...base.messages].reverse();
      const user = (event.submission_id
        ? reversed.find((message): message is Extract<ChatMessage, { role: 'user' }> =>
          message.role === 'user' && message.submissionId === event.submission_id)
        : undefined)
        ?? reversed.find((message): message is Extract<ChatMessage, { role: 'user' }> => message.role === 'user');
      if (!user) return base;
      // 历史记录可能已含新消息，但回执尚未带回其持久化 ID。
      const saved = base.messages.findIndex(m => m !== user && m.role === 'user' && m.savedId === event.message_id);
      const messages = saved < 0 ? base.messages : [
        ...base.messages.slice(0, saved), ...base.messages.slice(base.messages.indexOf(user)),
      ];
      return { ...base, messages: messages.map((message) =>
        message === user ? { ...user, savedId: event.message_id, attachments: event.attachments ?? user.attachments } : message) };
    }

    case 'message_inserted': {
      // 同一回合批量启动时，合并进本轮的后续用户气泡已在 startTurn 就位；收到服务端落库事件后原地补齐 savedId 与附件，避免重复气泡。
      const existing = base.messages.find(
        message => message.role === 'user' && (
          (event.submission_id && message.submissionId === event.submission_id) ||
          (event.message_id && message.savedId === event.message_id)
        ),
      );
      if (existing && existing.role === 'user') {
        return {
          ...base,
          messages: base.messages.map(message => (
            message === existing
              ? {
                ...existing,
                savedId: event.message_id ?? existing.savedId,
                attachments: event.attachments ?? existing.attachments,
              }
              : message
          )),
        };
      }
      // 同一安全边界连续插入多条消息时，前一条刚创建的空流式占位尚无任何内容；
      // 移除空占位避免在连续两条用户气泡之间留下空白助手行。
      const index = liveIndex(base.messages);
      let completed: ChatState;
      if (index >= 0) {
        const live = base.messages[index];
        if (live.role === 'assistant' && live.segments.length === 0) {
          const messages = [...base.messages];
          messages.splice(index, 1);
          completed = { ...base, messages, busy: false, turnId: null };
        } else {
          completed = finishLive(base, (item) => ({ ...item, streaming: false }));
        }
      } else {
        completed = { ...base, busy: false, turnId: null };
      }
      return {
        ...startTurn(
          completed,
          event.text || '',
          sessionId,
          event.message_id,
          event.submission_id,
          event.attachments ?? undefined,
        ),
        turnId: base.turnId,
      };
    }

    case 'progress':
      return sessionId === state.sessionId ? state : base;

    case 'reasoning_delta': {
      const phase = event.phase ?? 0;
      return patchLive(base, (segments) => {
        let found = activeThinking(segments, phase);
        if (!found) {
          const created: Segment = {
            kind: 'thinking',
            id: nextId('t'),
            phase,
            text: '',
            done: false,
            // 思考流默认只更新摘要行，用户主动展开后才会看到正文。
            collapsed: true,
            expanded: false,
            seconds: null,
          };
          segments.push(created);
          found = created;
        }
        const target = found as Extract<Segment, { kind: 'thinking' }>;
        target.text += event.text || '';
        return segments;
      });
    }

    case 'reasoning_end': {
      const phase = event.phase ?? 0;
      return patchLive(base, (segments) => {
        const existing = activeThinking(segments, phase);
        if (existing) {
          const target = existing as Extract<Segment, { kind: 'thinking' }>;
          target.text = event.text || target.text;
          target.done = true;
          target.collapsed = true;
          target.seconds = event.seconds ?? null;
        } else {
          segments.push({
            kind: 'thinking',
            id: nextId('t'),
            phase,
            text: event.text || '',
            done: true,
            collapsed: true,
            expanded: false,
            seconds: event.seconds ?? null,
          });
        }
        return segments;
      });
    }

    case 'content_delta': {
      return patchLive(base, (segments) => {
        for (const segment of segments) {
          if (segment.kind === 'thinking' && !segment.collapsed) segment.collapsed = true;
        }
        const last = segments[segments.length - 1];
        if (last && last.kind === 'text') last.content += event.text || '';
        else segments.push({ kind: 'text', id: nextId('c'), content: event.text || '' });
        return segments;
      });
    }

    case 'tool_start':
      return patchLive(base, (segments) => [
        ...segments,
        {
          kind: 'tool',
          id: nextId('tool'),
          name: event.name || 'tool',
          done: false,
          display: '',
          ok: null,
          expanded: false,
        },
      ]);

    case 'tool_end':
      return patchLive(base, (segments) => {
        const index = segments.findIndex(
          (segment) => segment.kind === 'tool' && !segment.done && segment.name === (event.name || ''),
        );
        const fallback = segments.findIndex((segment) => segment.kind === 'tool' && !segment.done);
        const target = index >= 0 ? index : fallback;
        if (target >= 0) {
          const current = segments[target] as Extract<Segment, { kind: 'tool' }>;
          const display = event.content || event.text || '';
          const ok = event.ok ?? null;
          segments[target] = {
            ...current,
            done: true,
            display,
            // 事件流携带调用结果，客户端可立即显示失败，无需等待重载历史。
            ok,
            expanded: current.expanded,
          };
        }
        return segments;
      });

    case 'event':
      return patchLive(base, (segments) => [
        ...segments,
        { kind: 'event', id: nextId('e'), text: event.text || '' },
      ]);

    case 'done': {
      const next = patchLive(base, (segments) => {
        const lastText = [...segments].reverse().find((segment) => segment.kind === 'text');
        if (lastText && lastText.kind === 'text') lastText.content = event.text || lastText.content;
        else if (event.text) segments.push({ kind: 'text', id: nextId('c'), content: event.text });
        for (const segment of segments) {
          if (segment.kind === 'thinking') segment.collapsed = true;
        }
        return segments;
      });
      return finishLive(next, (live) => ({ ...live, streaming: false, at: live.at ?? new Date().toISOString() }));
    }

    case 'cancelled': {
      const next = patchLive(base, (segments) => segments);
      return finishLive(next, (live) => ({ ...live, streaming: false, interrupted: true, at: live.at ?? new Date().toISOString() }));
    }

    case 'failed': {
      const next = patchLive(base, (segments) => segments);
      return {
        ...finishLive(next, (live) => ({ ...live, streaming: false, interrupted: Boolean(event.interrupted) })),
        error: describeMessage(
          event.message || 'Request failed',
          event.code ?? undefined,
          event.params ?? undefined,
        ),
      };
    }

    default:
      return base;
  }
}

/** 将折叠状态保存在片段上，使工具行和思考区共用同一套逻辑。 */
export function toggleSegment(state: ChatState, segmentId: string): ChatState {
  return {
    ...state,
    messages: state.messages.map((message) => {
      if (message.role !== 'assistant' || !message.segments.some(segment => segment.id === segmentId)) return message;
      return {
        ...message,
        segments: message.segments.map((segment) => {
          if (segment.id !== segmentId) return segment;
          if (segment.kind === 'thinking') return { ...segment, expanded: !segment.expanded };
          if (segment.kind === 'tool') return { ...segment, expanded: !segment.expanded };
          return segment;
        }),
      };
    }),
  };
}

/** 命令结果按提示消息展示，不创建助手回合。 */
export function addInfo(state: ChatState, content: string): ChatState {
  return {
    ...state,
    messages: [...state.messages, { id: nextId('i'), role: 'info', content }],
  };
}

function attemptFromItem(item?: HistoryItem): TurnAttemptInfo | undefined {
  if (!item?.attempt_count || item.attempt_count <= 1 || !item.turn_root || !item.attempt_id) {
    return undefined;
  }
  const index = item.attempt_index ?? item.attempt_active_index ?? 1;
  const activeIndex = item.attempt_active_index ?? index;
  const ids = item.attempt_ids?.length ? item.attempt_ids : [item.attempt_id];
  return {
    turnRoot: item.turn_root,
    attemptId: item.attempt_id,
    index,
    activeIndex,
    total: item.attempt_count,
    ids,
  };
}

function parseHistoryItems(
  sessionId: string,
  items: readonly HistoryItem[],
  archived = false,
  previousMessages: readonly ChatMessage[] = [],
): ChatMessage[] {
  /** 重载历史时按消息 id + 片段 id 继承已有展开态，避免用户展开过的面板被全部收起。 */
  const inheritedExpanded = (messageId: string, segmentId: string): boolean => {
    const old = previousMessages.find(item => item.id === messageId);
    if (!old || old.role !== 'assistant') return false;
    const segment = old.segments.find(item => item.id === segmentId);
    if (!segment || (segment.kind !== 'thinking' && segment.kind !== 'tool')) return false;
    return segment.expanded;
  };
  const toolSegment = (key: string, name: string, messageId: string, row?: HistoryItem): Extract<Segment, { kind: 'tool' }> => {
    const display = row?.content ?? '';
    const ok = row ? Boolean(row.tool_ok) : null;
    return {
      kind: 'tool', id: key, name, done: true,
      display, ok,
      expanded: inheritedExpanded(messageId, key),
      detail: row?.tool_content_truncated && row.id && row.tool_content_length
        ? { sessionId, recordId: row.id, length: row.tool_content_length, archived }
        : undefined,
    };
  };
  const messages: ChatMessage[] = [];
  for (let index = 0; index < items.length; index += 1) {
    const item = items[index];
    if (item.role === 'user') {
      messages.push({ id: item.id || nextId('u'), savedId: item.id, role: 'user', content: item.content, at: item.at, attachments: item.attachments });
    } else if (item.role === 'assistant') {
      // 同一回合内多步工具调用会落成多条连续 assistant(+tool) 记录。
      // 合并为同一条助手消息，与流式生成时的单气泡展示一致，避免同回合出现多个时间戳。
      const steps: Array<{ assistant: HistoryItem; tools: HistoryItem[] }> = [];
      let cursor = index;
      while (cursor < items.length && items[cursor].role === 'assistant') {
        const assistant = items[cursor];
        const results: HistoryItem[] = [];
        let look = cursor + 1;
        while (look < items.length && items[look].role === 'tool') {
          results.push(items[look]);
          look += 1;
        }
        steps.push({ assistant, tools: results });
        cursor = look;
      }
      index = cursor - 1;

      const segments: Segment[] = [];
      const mergedIds: string[] = [];
      let lastAt = '';
      let interrupted = false;
      const lastStep = steps[steps.length - 1].assistant;
      const messageId = lastStep.id || item.id || nextId('a');
      let attempt = attemptFromItem(lastStep);
      steps.forEach((step, stepIndex) => {
        const { assistant, tools: results } = step;
        if (!attempt) {
          attempt = attemptFromItem(assistant) ?? results.map(attemptFromItem).find(Boolean);
        }
        if (assistant.id) mergedIds.push(assistant.id);
        if (assistant.at) lastAt = assistant.at;
        interrupted = assistant.interrupted;

        if (assistant.reasoning?.text) {
          const key = `think:${assistant.id || messageId}:${stepIndex}`;
          segments.push({
            kind: 'thinking',
            id: key,
            phase: stepIndex,
            text: assistant.reasoning.text,
            done: true,
            collapsed: true,
            expanded: inheritedExpanded(messageId, key),
            seconds: assistant.reasoning.seconds,
          });
        }
        const remaining = [...results];
        const toolSegments: Segment[] = [];
        assistant.tool_calls.forEach((call, callIndex) => {
          let match = remaining.findIndex(row => row.tool_call_id && row.tool_call_id === call.id);
          // 缺少调用 ID 的历史记录先按名称、再按记录顺序配对。
          if (match < 0) match = remaining.findIndex(row => !row.tool_call_id && row.tool_name === call.name);
          if (match < 0) match = remaining.findIndex(row => !row.tool_call_id);
          const result = match >= 0 ? remaining.splice(match, 1)[0] : undefined;
          const key = result?.id
            ? `tool:${result.id}`
            : call.id
              ? `tool:${call.id}`
              : `tool:${messageId}:${stepIndex}:${callIndex}:${call.name}`;
          toolSegments.push(toolSegment(key, call.name, messageId, result));
        });
        remaining.forEach((row, leftoverIndex) => {
          const key = row.id || `tool:${messageId}:${stepIndex}:leftover:${leftoverIndex}:${row.tool_name || 'tool'}`;
          toolSegments.push(toolSegment(key, row.tool_name || 'tool', messageId, row));
        });

        // 中间步若同时输出正文并调用工具，模型是先输出正文再执行工具，按实际时序排列；
        // 单步或最后一步保持工具在前、正文在后的既有展示顺序。
        const hasFollowUp = stepIndex < steps.length - 1;
        const textKey = `text:${assistant.id || messageId}:${stepIndex}`;
        if (hasFollowUp) {
          if (assistant.content) {
            segments.push({ kind: 'text', id: textKey, content: assistant.content });
          }
          segments.push(...toolSegments);
        } else {
          segments.push(...toolSegments);
          if (assistant.content) {
            segments.push({ kind: 'text', id: textKey, content: assistant.content });
          }
        }
      });

      messages.push({
        id: messageId,
        ...(mergedIds.length > 1 ? { mergedIds } : {}),
        role: 'assistant',
        segments,
        streaming: false,
        interrupted,
        at: lastAt || lastStep.at || item.at,
        ...(attempt ? { attempt } : {}),
      });
    } else if (item.role === 'error') {
      const reason = describeMessage(item.content, item.code, item.params);
      const attempt = attemptFromItem(item);
      messages.push({
        id: item.id || nextId('e'),
        role: 'info',
        content: tNow('Reply failed: {error}', { error: reason }),
        retryable: true,
        at: item.at,
        ...(attempt ? { attempt } : {}),
      });
    } else if (item.role === 'tool') {
      const messageId = item.id || nextId('a');
      const attempt = attemptFromItem(item);
      messages.push({
        id: messageId,
        role: 'assistant',
        segments: [toolSegment(item.id || `tool:${messageId}`, item.tool_name || 'tool', messageId, item)],
        streaming: false,
        interrupted: false,
        at: item.at,
        ...(attempt ? { attempt } : {}),
      });
    } else {
      messages.push({
        id: item.id || nextId('i'),
        role: 'info',
        content: item.content,
        folded: true,
        title: 'Summarized context',
        at: item.at,
      });
    }
  }
  return messages;
}

export type ReplyMessage = Extract<ChatMessage, { role: 'assistant' | 'info' }>;

export function buildAttemptMessage(
  sessionId: string,
  response: TurnAttemptResponse,
  archived = false,
  previousMessages: readonly ChatMessage[] = [],
): ReplyMessage {
  const attempt: TurnAttemptInfo = {
    turnRoot: response.turn_root,
    attemptId: response.attempt_id,
    index: response.attempt_index,
    activeIndex: response.attempt_active_index,
    total: response.attempt_count,
    ids: response.attempt_ids?.length ? response.attempt_ids : [response.attempt_id],
  };
  const parsed = parseHistoryItems(sessionId, response.items, archived, previousMessages)
    .filter((message): message is Extract<ChatMessage, { role: 'assistant' }> | Extract<ChatMessage, { role: 'info' }> =>
      message.role === 'assistant' || (message.role === 'info' && Boolean(message.retryable)));

  if (parsed.length === 1) {
    return { ...parsed[0], attempt };
  }
  if (parsed.length > 1) {
    const firstAssistant = parsed.find((item): item is Extract<ChatMessage, { role: 'assistant' }> => item.role === 'assistant');
    if (firstAssistant) {
      const segments: Segment[] = [];
      const mergedIds: string[] = [];
      let lastAt = firstAssistant.at;
      let interrupted = firstAssistant.interrupted;
      for (const part of parsed) {
        if (part.role === 'assistant') {
          segments.push(...part.segments);
          if (part.mergedIds?.length) mergedIds.push(...part.mergedIds);
          else if (part.id) mergedIds.push(part.id);
          if (part.at) lastAt = part.at;
          interrupted = part.interrupted;
        } else {
          segments.push({ kind: 'event', id: part.id, text: part.content });
          if (part.at) lastAt = part.at;
        }
      }
      return {
        id: firstAssistant.id,
        ...(mergedIds.length > 1 ? { mergedIds } : {}),
        role: 'assistant',
        segments,
        streaming: false,
        interrupted,
        at: lastAt,
        attempt,
      };
    }
    return { ...parsed[parsed.length - 1], attempt };
  }
  return {
    id: response.attempt_id || nextId('a'),
    role: 'assistant',
    segments: [],
    streaming: false,
    interrupted: false,
    attempt,
  };
}

export function replaceTurnAttempt(
  state: ChatState,
  turnRoot: string,
  replacement: ChatMessage,
): ChatState {
  let replaced = false;
  const messages: ChatMessage[] = [];
  for (const message of state.messages) {
    if (
      (message.role === 'assistant' || (message.role === 'info' && Boolean(message.retryable)))
      && message.attempt?.turnRoot === turnRoot
    ) {
      if (!replaced) {
        replaced = true;
        messages.push(replacement);
      }
      continue;
    }
    messages.push(message);
  }
  if (!replaced) return state;
  return { ...state, messages };
}

export function loadHistory(state: ChatState, history: HistoryResponse, archived = false): ChatState {
  const messages: ChatMessage[] = [];
  if (history.earlier_cursor != null) {
    messages.push({ id: `info:earlier:${history.session_id}`, role: 'info', content: '', earlierCursor: history.earlier_cursor });
  }
  if (history.summary) {
    messages.push({
      id: `summary:${history.session_id}`,
      role: 'info',
      content: history.summary,
      folded: true,
      title: 'Summarized context',
    });
  }
  messages.push(...parseHistoryItems(history.session_id, history.items, archived, state.messages));
  return {
    ...state,
    messages,
    busy: false,
    turnId: null,
    sessionId: history.session_id,
    error: null,
  };
}
