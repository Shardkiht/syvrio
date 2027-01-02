import { afterEach, describe, expect, it } from 'vitest';
import { setLanguage } from '../../shared/i18n';
import type { HistoryResponse, StreamEvent, TurnAttemptResponse } from '../../types';
import {
  addInfo,
  buildAttemptMessage,
  findLastUserMessage,
  initialChatState,
  loadHistory,
  reduceChat,
  replaceTurnAttempt,
  startTurn,
  toggleSegment,
} from './chat';

afterEach(() => setLanguage('en'));

const event = (type: StreamEvent['type'], fields: Partial<StreamEvent> = {}): StreamEvent => ({
  seq: 1,
  type,
  ...fields,
});

const segmentsOf = (state: ReturnType<typeof reduceChat>) => {
  const message = [...state.messages].reverse().find((item) => item.role === 'assistant');
  return message && message.role === 'assistant' ? message.segments : [];
};

const textOf = (state: ReturnType<typeof reduceChat>) =>
  segmentsOf(state)
    .filter((segment) => segment.kind === 'text')
    .map((segment) => (segment.kind === 'text' ? segment.content : ''))
    .join('');

it('finds the last user message without changing order', () => {
  const first = startTurn(initialChatState, 'first question', null);
  const second = startTurn(first, 'last question', null);
  const withInfo = addInfo(second, 'status');
  const ids = withInfo.messages.map(message => message.id);
  expect(findLastUserMessage(withInfo.messages)?.content).toBe('last question');
  expect(withInfo.messages.map(message => message.id)).toEqual(ids);
  expect(findLastUserMessage([])).toBeUndefined();
});

describe('chat reducer', () => {
  it('keeps one live turn when a command result is inserted mid-stream', () => {
    let state = startTurn(initialChatState, 'long answer', null);
    state = reduceChat(state, event('content_delta', { text: 'partial ' }));
    state = addInfo(state, '/status\nGenerating: yes');
    state = reduceChat(state, event('content_delta', { text: 'rest' }));
    state = reduceChat(state, event('done', { text: 'partial rest' }));
    expect(state.messages.filter((item) => item.role === 'assistant')).toHaveLength(1);
    expect(textOf(state)).toBe('partial rest');
    expect(state.busy).toBe(false);
    expect(state.messages.some((item) => item.role === 'info')).toBe(true);
  });

  it('avoids empty assistant rows when multiple inserted messages arrive back-to-back', () => {
    let state = startTurn(initialChatState, 'original', 's-1');
    state = reduceChat(state, event('content_delta', { text: 'first step' }));
    state = reduceChat(state, event('message_inserted', { session_id: 's-1', message_id: 'm-1', text: 'first extra', submission_id: 'insert-1' }));
    state = reduceChat(state, event('message_inserted', { session_id: 's-1', message_id: 'm-2', text: 'second extra', submission_id: 'insert-2' }));
    state = reduceChat(state, event('done', { session_id: 's-1', text: 'combined reply' }));
    expect(state.messages.map((item) => item.role)).toEqual(['user', 'assistant', 'user', 'user', 'assistant']);
    expect(state.messages[2]).toMatchObject({ role: 'user', content: 'first extra', savedId: 'm-1', submissionId: 'insert-1' });
    expect(state.messages[3]).toMatchObject({ role: 'user', content: 'second extra', savedId: 'm-2', submissionId: 'insert-2' });
    expect(textOf(state)).toBe('combined reply');
  });

  it('starts a turn with a user bubble and a live assistant message', () => {
    const state = startTurn(initialChatState, 'hello', null);
    expect(state.busy).toBe(true);
    expect(state.messages).toHaveLength(2);
    expect(state.messages[0]).toMatchObject({ role: 'user', content: 'hello' });
  });

  it('merges a replayed question with its history entry when the saved ID arrives late', () => {
    const row = { role: 'user' as const, content: 'same question', at: '', reasoning: null,
      tool_calls: [], tool_name: null, tool_ok: null, interrupted: false };
    const history = loadHistory(initialChatState, {
      session_id: 's-1', title: '', has_earlier: false, summary: null, current: true,
      items: [{ ...row, id: 'earlier' }, { ...row, id: 'live' }],
    });
    const replay = startTurn(history, row.content, 's-1');
    const state = reduceChat(replay, event('message_saved', { message_id: 'live' }));
    expect(state.messages.map(m => m.role === 'user' ? m.savedId : m.role)).toEqual(['earlier', 'live', 'assistant']);
  });

  it('adds saved attachments to the live message before the reply finishes', () => {
    const attachments = [{ id: 'photo', name: 'picture.png', size: 12, media_type: 'image/png' }];
    const state = reduceChat(startTurn(initialChatState, 'Look', 's-1'),
      event('message_saved', { message_id: 'saved', attachments }));
    expect(state.busy).toBe(true);
    expect(state.messages[0]).toMatchObject({ role: 'user', savedId: 'saved', attachments });
  });

  it('streams content deltas in order and folds thinking when the answer starts', () => {
    let state = startTurn(initialChatState, 'hi', 's-1');
    state = reduceChat(state, event('reasoning_delta', { text: 'line one\n', phase: 1 }));
    state = reduceChat(state, event('reasoning_delta', { text: 'line two\n', phase: 1 }));
    state = reduceChat(state, event('reasoning_end', { text: 'line one\nline two\n', phase: 1, seconds: 1.5 }));
    state = reduceChat(state, event('content_delta', { text: 'Hello ' }));
    state = reduceChat(state, event('content_delta', { text: 'world' }));
    state = reduceChat(state, event('done', { text: 'Hello world' }));
    expect(textOf(state)).toBe('Hello world');
    expect(state.busy).toBe(false);
    const thinking = segmentsOf(state).find((segment) => segment.kind === 'thinking');
    expect(thinking).toMatchObject({ collapsed: true, done: true, seconds: 1.5 });
  });

  it('keeps reasoning from different tool rounds in separate phases', () => {
    let state = startTurn(initialChatState, 'check', null);
    state = reduceChat(state, event('progress', { text: 'Waiting for model' }));
    state = reduceChat(state, event('reasoning_delta', { text: 'first thought', phase: 1 }));
    state = reduceChat(state, event('tool_start', { name: 'recall' }));
    state = reduceChat(state, event('tool_end', { name: 'recall', text: '1 fact' }));
    state = reduceChat(state, event('reasoning_delta', { text: 'second thought', phase: 2 }));
    state = reduceChat(state, event('content_delta', { text: 'answer' }));
    state = reduceChat(state, event('done', { text: 'answer' }));

    const segments = segmentsOf(state);
    expect(segments.map((segment) => segment.kind)).toEqual(['thinking', 'tool', 'thinking', 'text']);
    const [first, tool, second] = segments;
    expect(first).toMatchObject({ kind: 'thinking', phase: 1, text: 'first thought' });
    expect(tool).toMatchObject({ kind: 'tool', name: 'recall', done: true, display: '1 fact' });
    expect(second).toMatchObject({ kind: 'thinking', phase: 2, text: 'second thought' });
  });

  it('pairs parallel tool starts with results in call order', () => {
    let state = startTurn(initialChatState, 'search', null);
    state = reduceChat(state, event('tool_start', { name: 'search' }));
    state = reduceChat(state, event('tool_start', { name: 'search' }));
    state = reduceChat(state, event('tool_end', { name: 'search', text: 'first result' }));
    state = reduceChat(state, event('tool_end', { name: 'search', text: 'second result' }));
    const tools = segmentsOf(state).filter((segment) => segment.kind === 'tool');
    expect(tools).toHaveLength(2);
    expect(tools[0]).toMatchObject({ done: true, display: 'first result' });
    expect(tools[1]).toMatchObject({ done: true, display: 'second result' });
  });

  it('keeps live thinking folded while it streams', () => {
    let state = startTurn(initialChatState, 'hi', null);
    state = reduceChat(state, event('reasoning_delta', { text: 'thinking', phase: 1 }));
    expect(segmentsOf(state)[0]).toMatchObject({ collapsed: true, expanded: false });
    state = reduceChat(state, event('content_delta', { text: 'answer' }));
    expect(segmentsOf(state)[0]).toMatchObject({ collapsed: true });
  });

  it('toggles a thinking segment open and closed', () => {
    let state = startTurn(initialChatState, 'hi', null);
    state = reduceChat(state, event('reasoning_end', { text: 'full text', phase: 1 }));
    const id = segmentsOf(state)[0].id;
    state = toggleSegment(state, id);
    expect(segmentsOf(state)[0]).toMatchObject({ expanded: true });
    state = toggleSegment(state, id);
    expect(segmentsOf(state)[0]).toMatchObject({ expanded: false });
  });

  it('labels a failed tool call from the stream', () => {
    let state = startTurn(initialChatState, 'hi', null);
    state = reduceChat(state, event('tool_start', { name: 'fetch_web' }));
    state = reduceChat(state, event('tool_end', { name: 'fetch_web', text: 'timeout', ok: false }));
    const [tool] = segmentsOf(state);
    expect(tool).toMatchObject({
      kind: 'tool',
      done: true,
      ok: false,
      display: 'timeout',
      expanded: false,
    });
    // 工具行与思考区共用折叠逻辑。
    state = toggleSegment(state, tool.id);
    expect(segmentsOf(state)[0]).toMatchObject({ expanded: true });
  });

  it('marks cancelled and failed turns without losing partial output', () => {
    let cancelled = startTurn(initialChatState, 'hi', null);
    cancelled = reduceChat(cancelled, event('content_delta', { text: 'half' }));
    cancelled = reduceChat(cancelled, event('cancelled'));
    expect(cancelled.busy).toBe(false);
    expect(textOf(cancelled)).toBe('half');
    expect(cancelled.messages[cancelled.messages.length - 1]).toMatchObject({ interrupted: true });

    let failed = startTurn(initialChatState, 'hi', null);
    failed = reduceChat(failed, event('content_delta', { text: 'partial' }));
    failed = reduceChat(failed, event('failed', { message: 'provider error' }));
    expect(failed.busy).toBe(false);
    expect(failed.error).toBe('provider error');
    expect(textOf(failed)).toBe('partial');
  });

  it('restores history with reasoning collapsed by default', () => {
    const history: HistoryResponse = {
      session_id: 's-1',
      title: 'Earlier',
      has_earlier: false,
      summary: null,
      current: true,
      items: [
        { id: 'u1', role: 'user', content: 'question', at: '', reasoning: null,
          tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
        { id: 'a1', role: 'assistant', content: 'answer', at: '',
          reasoning: { text: 'old thought', seconds: 2 }, tool_calls: [{ id: 'c1', name: 'recall' }],
          tool_name: null, tool_ok: null, interrupted: false },
      ],
    };
    const state = loadHistory(initialChatState, history);
    expect(state.sessionId).toBe('s-1');
    expect(state.messages).toHaveLength(2);
    const assistant = state.messages[1];
    expect(assistant.role).toBe('assistant');
    if (assistant.role === 'assistant') {
      expect(assistant.segments[0]).toMatchObject({ kind: 'thinking', collapsed: true, done: true });
      expect(assistant.segments[1]).toMatchObject({ kind: 'tool', name: 'recall', done: true });
      expect(assistant.segments[2]).toMatchObject({ kind: 'text', content: 'answer' });
    }
  });

  it('attaches a tool result to its call instead of a duplicate row', () => {
    const state = loadHistory(initialChatState, {
      session_id: 's-3',
      title: 'Tools',
      has_earlier: false,
      summary: null,
      current: true,
      items: [
        { id: 'a1', role: 'assistant', content: 'answer', at: '', reasoning: null,
          tool_calls: [{ id: 'c1', name: 'fetch_web' }], tool_name: null, tool_ok: null,
          interrupted: false },
        { id: 't1', role: 'tool', content: 'page text', at: '', reasoning: null,
          tool_calls: [], tool_name: 'fetch_web', tool_ok: true, interrupted: false },
      ],
    });
    expect(state.messages).toHaveLength(1);
    const assistant = state.messages[0];
    expect(assistant.role).toBe('assistant');
    if (assistant.role === 'assistant') {
      expect(assistant.segments[0]).toMatchObject({
        kind: 'tool',
        name: 'fetch_web',
        display: 'page text',
        ok: true,
      });
      expect(assistant.segments[1]).toMatchObject({ kind: 'text', content: 'answer' });
    }
  });

  it('matches tool results by name when the journal order differs', () => {
    const state = loadHistory(initialChatState, {
      session_id: 's-4',
      title: 'Tools',
      has_earlier: false,
      summary: null,
      current: true,
      items: [
        { id: 'a1', role: 'assistant', content: 'answer', at: '', reasoning: null,
          tool_calls: [{ id: 'c1', name: 'search' }, { id: 'c2', name: 'fetch_web' }],
          tool_name: null, tool_ok: null, interrupted: false },
        { id: 't1', role: 'tool', content: 'page text', at: '', reasoning: null,
          tool_calls: [], tool_name: 'fetch_web', tool_ok: true, interrupted: false },
        { id: 't2', role: 'tool', content: 'hits', at: '', reasoning: null,
          tool_calls: [], tool_name: 'search', tool_ok: false, interrupted: false },
      ],
    });
    const assistant = state.messages[0];
    if (assistant.role !== 'assistant') throw new Error('expected an assistant turn');
    expect(assistant.segments.filter((segment) => segment.kind === 'tool')).toMatchObject([
      { name: 'search', display: 'hits', ok: false },
      { name: 'fetch_web', display: 'page text', ok: true },
    ]);
  });

  it('merges consecutive assistant tool steps in one turn into a single reply with one timestamp', () => {
    const state = loadHistory(initialChatState, {
      session_id: 's-multi',
      title: 'Multi-step',
      has_earlier: false,
      summary: null,
      current: true,
      items: [
        { id: 'u1', role: 'user', content: 'question', at: '2026-12-14T08:09:03Z', reasoning: null,
          tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
        { id: 'a1', role: 'assistant', content: 'first part', at: '2026-12-14T08:09:11Z', reasoning: null,
          tool_calls: [{ id: 'c1', name: 'correct' }], tool_name: null, tool_ok: null, interrupted: false },
        { id: 't1', role: 'tool', content: 'updated', at: '2026-12-14T08:09:11Z', reasoning: null,
          tool_calls: [], tool_call_id: 'c1', tool_name: 'correct', tool_ok: true, interrupted: false },
        { id: 'a2', role: 'assistant', content: 'saved confirmation', at: '2026-12-14T08:09:12Z', reasoning: null,
          tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
      ],
    });
    expect(state.messages).toHaveLength(2);
    const assistant = state.messages[1];
    if (assistant.role !== 'assistant') throw new Error('expected one merged assistant reply');
    expect(assistant.id).toBe('a2');
    expect(assistant.mergedIds).toEqual(['a1', 'a2']);
    expect(assistant.at).toBe('2026-12-14T08:09:12Z');
    expect(assistant.segments).toMatchObject([
      { kind: 'text', content: 'first part' },
      { kind: 'tool', name: 'correct', display: 'updated', ok: true },
      { kind: 'text', content: 'saved confirmation' },
    ]);
  });

  it('marks a compacted summary as folded so it stays collapsed', () => {
    const state = loadHistory(initialChatState, {
      session_id: 's-2',
      title: 'Long chat',
      has_earlier: true,
      summary: 'user asked about tea; assistant explained oxidation',
      current: true,
      items: [],
    });
    const folded = state.messages.filter(
      (message) => message.role === 'info' && message.folded,
    );
    expect(folded).toHaveLength(1);
    expect(folded[0]).toMatchObject({
      role: 'info',
      folded: true,
      title: 'Summarized context',
      content: 'user asked about tea; assistant explained oxidation',
    });
  });

  it('never mutates segment objects shared with a previous state', () => {
    const first = reduceChat(startTurn(initialChatState, 'hi', null), event('content_delta', { text: 'a' }));
    const snapshot = segmentsOf(first).map((segment) => ({ ...segment }));
    const second = reduceChat(first, event('content_delta', { text: 'b' }));
    expect(textOf(second)).toBe('ab');
    expect(textOf(first)).toBe('a');
    expect(segmentsOf(first).map((segment) => ({ ...segment }))).toEqual(snapshot);
  });

  it('marks a transport-interrupted failed turn as interrupted', () => {
    let state = startTurn(initialChatState, 'hi', null);
    state = reduceChat(state, event('content_delta', { text: 'half' }));
    state = reduceChat(state, event('failed', { message: '连接中断', interrupted: true }));
    expect(state.busy).toBe(false);
    expect(textOf(state)).toBe('half');
    expect(state.messages[state.messages.length - 1]).toMatchObject({ interrupted: true });

    let provider = startTurn(initialChatState, 'hi', null);
    provider = reduceChat(provider, event('failed', { message: 'provider error' }));
    expect(provider.messages[provider.messages.length - 1]).toMatchObject({ interrupted: false });
  });

  it('localizes failed stream events using code and params', () => {
    setLanguage('zh');
    let timedOut = startTurn(initialChatState, 'hi', 's-1');
    timedOut = reduceChat(timedOut, event('failed', { message: 'raw timeout', code: 'llm_timeout' }));
    expect(timedOut.error).toBe('模型未在规定时间内响应，请检查连接后重试。');

    let withParams = startTurn(initialChatState, 'hi', 's-1');
    withParams = reduceChat(withParams, event('failed', {
      message: 'raw',
      code: 'context_too_small',
      params: { min: '2,500' },
    }));
    expect(withParams.error).toBe('上下文窗口至少为 2,500 tokens。');
  });

  it('auto-expands committed memory writes from streaming content and history while keeping review_required collapsed', () => {
    const review = JSON.stringify({ status: 'review_required', related: [{ id: 'm-1', text: 'old' }] });
    const commit = JSON.stringify({
      previous: { id: 'm-1', status: 'active', topic: 'food', text: 'old' },
      memory: { id: 'm-1', status: 'active', topic: 'food', text: 'new' },
    });
    let live = startTurn(initialChatState, 'update', 's-mem');
    live = reduceChat(live, event('tool_start', { name: 'correct' }));
    live = reduceChat(live, event('tool_end', { name: 'correct', text: 'correct: review recalled evidence', content: review, ok: true }));
    live = reduceChat(live, event('tool_start', { name: 'correct' }));
    live = reduceChat(live, event('tool_end', { name: 'correct', text: 'correct', content: commit, ok: true }));
    live = reduceChat(live, event('tool_start', { name: 'memorize' }));
    live = reduceChat(live, event('tool_end', { name: 'memorize', text: 'memorize failed: bad', content: JSON.stringify({ error: 'bad' }), ok: false }));

    const liveTools = segmentsOf(live).filter(segment => segment.kind === 'tool');
    expect(liveTools).toMatchObject([
      { name: 'correct', display: review, ok: true, expanded: false },
      { name: 'correct', display: commit, ok: true, expanded: false },
      { name: 'memorize', ok: false, expanded: false },
    ]);

    const hist = loadHistory(initialChatState, {
      session_id: 's-mem',
      title: 'Memory',
      has_earlier: false,
      summary: null,
      current: true,
      items: [
        {
          id: 'a1', role: 'assistant', content: 'done', at: '', reasoning: null,
          tool_calls: [{ id: 'c1', name: 'correct' }, { id: 'c2', name: 'correct' }],
          tool_name: null, tool_ok: null, interrupted: false,
        },
        {
          id: 't1', role: 'tool', content: review, at: '', reasoning: null,
          tool_calls: [], tool_call_id: 'c1', tool_name: 'correct', tool_ok: true, interrupted: false,
        },
        {
          id: 't2', role: 'tool', content: commit, at: '', reasoning: null,
          tool_calls: [], tool_call_id: 'c2', tool_name: 'correct', tool_ok: true, interrupted: false,
        },
      ],
    });
    const histTools = segmentsOf(hist).filter(segment => segment.kind === 'tool');
    expect(histTools).toMatchObject([
      { name: 'correct', expanded: false },
      { name: 'correct', expanded: false },
    ]);
  });
});

describe('history reload', () => {
  const reloadFixture: HistoryResponse = {
    session_id: 's-reload',
    title: 'Reload',
    has_earlier: true,
    summary: null,
    current: true,
    earlier_cursor: 42,
    items: [
      { id: 'u1', role: 'user', content: 'question', at: '', reasoning: null,
        tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
      { id: 'a1', role: 'assistant', content: 'answer', at: '',
        reasoning: { text: 'old thought', seconds: 2 }, tool_calls: [{ id: 'c1', name: 'recall' }],
        tool_name: null, tool_ok: null, interrupted: false },
      { id: 't1', role: 'tool', content: 'hit', at: '', reasoning: null,
        tool_calls: [], tool_call_id: 'c1', tool_name: 'recall', tool_ok: true, interrupted: false },
    ],
  };

  it('keeps stable message and segment ids across reloads', () => {
    const first = loadHistory(initialChatState, reloadFixture);
    const second = loadHistory(initialChatState, reloadFixture);
    expect(second.messages.map(message => message.id)).toEqual(first.messages.map(message => message.id));
    const firstAssistant = first.messages.find(message => message.role === 'assistant');
    const secondAssistant = second.messages.find(message => message.role === 'assistant');
    if (!firstAssistant || firstAssistant.role !== 'assistant') throw new Error('expected assistant turn');
    if (!secondAssistant || secondAssistant.role !== 'assistant') throw new Error('expected assistant turn');
    expect(secondAssistant.segments.map(segment => segment.id))
      .toEqual(firstAssistant.segments.map(segment => segment.id));
  });

  it('inherits thinking and tool expanded state on reload', () => {
    let state = loadHistory(initialChatState, reloadFixture);
    let assistant = state.messages.find(message => message.role === 'assistant');
    if (!assistant || assistant.role !== 'assistant') throw new Error('expected assistant turn');
    const thinking = assistant.segments.find(segment => segment.kind === 'thinking');
    const tool = assistant.segments.find(segment => segment.kind === 'tool');
    if (!thinking || !tool) throw new Error('expected thinking and tool segments');

    state = toggleSegment(state, thinking.id);
    const afterThinkingReload = loadHistory(state, reloadFixture);
    assistant = afterThinkingReload.messages.find(message => message.role === 'assistant');
    if (!assistant || assistant.role !== 'assistant') throw new Error('expected assistant turn');
    expect(assistant.segments.find(segment => segment.kind === 'thinking'))
      .toMatchObject({ expanded: true });

    state = toggleSegment(afterThinkingReload, tool.id);
    const afterToolReload = loadHistory(state, reloadFixture);
    assistant = afterToolReload.messages.find(message => message.role === 'assistant');
    if (!assistant || assistant.role !== 'assistant') throw new Error('expected assistant turn');
    expect(assistant.segments.find(segment => segment.kind === 'tool'))
      .toMatchObject({ expanded: true });
    // 思考展开态在第二次重载后仍然保留。
    expect(assistant.segments.find(segment => segment.kind === 'thinking'))
      .toMatchObject({ expanded: true });
  });

  it('keeps a stable earlier-history anchor row so loaded pages survive a reload', () => {
    const first = loadHistory(initialChatState, reloadFixture);
    const second = loadHistory(initialChatState, reloadFixture);
    expect(first.messages[0].id).toBe(second.messages[0].id);
    expect(second.messages[0]).toMatchObject({ role: 'info', earlierCursor: 42 });
  });

  it('maps persisted history errors through the localized error catalog', () => {
    const response: HistoryResponse = {
      session_id: 's-err',
      title: 'Err',
      has_earlier: false,
      summary: null,
      current: true,
      items: [
        { id: 'e1', role: 'error', content: 'Backend unavailable.', code: 'backend_unavailable',
          at: '', reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
        { id: 'e2', role: 'error', content: 'litellm.RateLimitError: slow down',
          at: '', reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
        { id: 'e3', role: 'error', content: 'Some other failure.',
          at: '', reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
      ],
    };
    const state = loadHistory(initialChatState, response);
    const info = state.messages.filter((item) => item.role === 'info');
    expect(info.map((item) => item.content)).toEqual([
      'Reply failed: Could not reach the backend.',
      'Reply failed: The provider rate-limited the last request.',
      'Reply failed: Some other failure.',
    ]);
    expect(info.every((item) => item.retryable === true)).toBe(true);
  });

  it('generates unique segment keys for id-less duplicate tool calls and fallback ids for id-less error items', () => {
    const response: HistoryResponse = {
      session_id: 's-idless',
      title: 'ID-less',
      has_earlier: false,
      summary: null,
      current: true,
      items: [
        {
          id: 'a1',
          role: 'assistant',
          content: 'done',
          at: '',
          reasoning: null,
          tool_calls: [{ id: '', name: 'search' }, { id: '', name: 'search' }],
          tool_name: null,
          tool_ok: null,
          interrupted: false,
        },
        {
          id: '',
          role: 'error',
          content: 'First failure',
          at: '',
          reasoning: null,
          tool_calls: [],
          tool_name: null,
          tool_ok: null,
          interrupted: false,
        },
        {
          id: '',
          role: 'error',
          content: 'Second failure',
          at: '',
          reasoning: null,
          tool_calls: [],
          tool_name: null,
          tool_ok: null,
          interrupted: false,
        },
      ],
    };
    const state = loadHistory(initialChatState, response);
    const assistant = state.messages[0];
    if (assistant.role !== 'assistant') throw new Error('expected assistant message');
    const tools = assistant.segments.filter((segment) => segment.kind === 'tool');
    expect(tools).toHaveLength(2);
    expect(tools[0].id).not.toBe(tools[1].id);
    const toggled = toggleSegment(state, tools[0].id);
    const toggledAssistant = toggled.messages[0];
    if (toggledAssistant.role !== 'assistant') throw new Error('expected assistant message');
    const toggledTools = toggledAssistant.segments.filter((segment) => segment.kind === 'tool');
    expect(toggledTools[0]).toMatchObject({ expanded: true });
    expect(toggledTools[1]).toMatchObject({ expanded: false });

    const errors = state.messages.filter((item) => item.role === 'info');
    expect(errors).toHaveLength(2);
    expect(errors[0].id).toBeTruthy();
    expect(errors[1].id).toBeTruthy();
    expect(errors[0].id).not.toBe(errors[1].id);
  });
});

describe('turn attempts', () => {
  it('populates attempt metadata on merged assistant replies and errors only when attempt_count > 1', () => {
    const state = loadHistory(initialChatState, {
      session_id: 's-att',
      title: 'Attempts',
      has_earlier: false,
      summary: null,
      current: true,
      items: [
        {
          id: 'u1', role: 'user', content: 'q1', at: '', reasoning: null,
          tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        },
        {
          id: 'a1-step1', role: 'assistant', content: 'checking', at: '2026-12-20T01:00:00Z',
          reasoning: { text: 'think 1', seconds: 1 },
          tool_calls: [{ id: 'c1', name: 'recall' }], tool_name: null, tool_ok: null, interrupted: false,
          turn_root: 'u1', attempt_id: 'att-2', attempt_index: 2, attempt_active_index: 2,
          attempt_count: 3, attempt_ids: ['att-1', 'att-2', 'att-3'],
        },
        {
          id: 't1', role: 'tool', content: 'hit', at: '2026-12-20T01:00:01Z',
          reasoning: null, tool_calls: [], tool_call_id: 'c1', tool_name: 'recall', tool_ok: true, interrupted: false,
        },
        {
          id: 'a1-step2', role: 'assistant', content: 'final v2', at: '2026-12-20T01:00:02Z',
          reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
          turn_root: 'u1', attempt_id: 'att-2', attempt_index: 2, attempt_active_index: 2,
          attempt_count: 3, attempt_ids: ['att-1', 'att-2', 'att-3'],
        },
        {
          id: 'u2', role: 'user', content: 'q2', at: '', reasoning: null,
          tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        },
        {
          id: 'a2', role: 'assistant', content: 'single reply', at: '',
          reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
          turn_root: 'u2', attempt_id: 'single-1', attempt_index: 1, attempt_active_index: 1,
          attempt_count: 1, attempt_ids: ['single-1'],
        },
        {
          id: 'u3', role: 'user', content: 'q3', at: '', reasoning: null,
          tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        },
        {
          id: 'e3', role: 'error', content: 'timeout', code: 'llm_timeout', at: '2026-12-20T02:00:00Z',
          reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
          turn_root: 'u3', attempt_id: 'err-2', attempt_index: 2, attempt_active_index: 2,
          attempt_count: 2, attempt_ids: ['ok-1', 'err-2'],
        },
      ],
    });

    const firstReply = state.messages[1];
    expect(firstReply).toMatchObject({
      role: 'assistant',
      id: 'a1-step2',
      attempt: {
        turnRoot: 'u1',
        attemptId: 'att-2',
        index: 2,
        activeIndex: 2,
        total: 3,
        ids: ['att-1', 'att-2', 'att-3'],
      },
    });
    const singleReply = state.messages[3];
    expect(singleReply.role === 'assistant' ? singleReply.attempt : undefined).toBeUndefined();
    const errorReply = state.messages[5];
    expect(errorReply).toMatchObject({
      role: 'info',
      retryable: true,
      attempt: {
        turnRoot: 'u3',
        attemptId: 'err-2',
        index: 2,
        activeIndex: 2,
        total: 2,
        ids: ['ok-1', 'err-2'],
      },
    });
  });

  it('builds attempt messages identically to loadHistory and replaces matching turnRoot in place', () => {
    const base = loadHistory(initialChatState, {
      session_id: 's-rep',
      title: 'Replace',
      has_earlier: false,
      summary: null,
      current: true,
      items: [
        {
          id: 'u1', role: 'user', content: 'first', at: '', reasoning: null,
          tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        },
        {
          id: 'a1-v2', role: 'assistant', content: 'reply v2', at: '2026-12-20T01:00:00Z',
          reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
          turn_root: 'u1', attempt_id: 'a1-v2', attempt_index: 2, attempt_active_index: 2,
          attempt_count: 2, attempt_ids: ['a1-v1', 'a1-v2'],
        },
        {
          id: 'u2', role: 'user', content: 'second', at: '', reasoning: null,
          tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        },
        {
          id: 'a2', role: 'assistant', content: 'later reply', at: '',
          reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        },
      ],
    });

    const toolAttempt: TurnAttemptResponse = {
      session_id: 's-rep',
      turn_root: 'u1',
      attempt_id: 'a1-v1',
      attempt_index: 1,
      attempt_active_index: 2,
      attempt_count: 2,
      attempt_ids: ['a1-v1', 'a1-v2'],
      items: [
        {
          id: 'a1-v1-msg', role: 'assistant', content: 'reply v1', at: '2026-12-20T00:59:00Z',
          reasoning: { text: 'old thought', seconds: 1.5 },
          tool_calls: [{ id: 'c1', name: 'recall' }], tool_name: null, tool_ok: null, interrupted: true,
        },
        {
          id: 't1-v1', role: 'tool', content: 'mem', at: '2026-12-20T00:59:00Z',
          reasoning: null, tool_calls: [], tool_call_id: 'c1', tool_name: 'recall', tool_ok: true, interrupted: false,
        },
      ],
    };

    const replacement = buildAttemptMessage('s-rep', toolAttempt, false, base.messages);
    expect(replacement).toMatchObject({
      role: 'assistant',
      id: 'a1-v1-msg',
      interrupted: true,
      attempt: { turnRoot: 'u1', attemptId: 'a1-v1', index: 1, activeIndex: 2, total: 2 },
      segments: [
        { kind: 'thinking', text: 'old thought', seconds: 1.5, collapsed: true },
        { kind: 'tool', name: 'recall', display: 'mem', ok: true },
        { kind: 'text', content: 'reply v1' },
      ],
    });

    const replaced = replaceTurnAttempt(base, 'u1', replacement);
    expect(replaced.messages).toHaveLength(4);
    expect(replaced.messages[0]).toBe(base.messages[0]);
    expect(replaced.messages[1]).toBe(replacement);
    expect(replaced.messages[2]).toBe(base.messages[2]);
    expect(replaced.messages[3]).toBe(base.messages[3]);

    const errorReplacement = buildAttemptMessage('s-rep', {
      ...toolAttempt,
      attempt_id: 'e1-v1',
      items: [{
        id: 'e1-v1', role: 'error', content: 'raw', code: 'llm_rate_limit', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
      }],
    });
    const replacedWithError = replaceTurnAttempt(replaced, 'u1', errorReplacement);
    expect(replacedWithError.messages[1]).toMatchObject({
      role: 'info',
      retryable: true,
      content: 'Reply failed: The model provider rate-limited the request. Wait a moment and try again.',
      attempt: { turnRoot: 'u1', attemptId: 'e1-v1', index: 1, activeIndex: 2, total: 2 },
    });

    expect(replaceTurnAttempt(base, 'missing', errorReplacement)).toBe(base);
  });

  it('removes every remaining reply and retryable failure row for a heavily retried turn', () => {
    const base = loadHistory(initialChatState, {
      session_id: 's-orphan',
      title: 'Orphan',
      has_earlier: false,
      summary: null,
      current: true,
      items: [
        { id: 'u1', role: 'user', content: 'q1', at: '', reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
        {
          id: 'a1-v2', role: 'assistant', content: 'reply v2', at: '',
          reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
          turn_root: 'u1', attempt_id: 'a1-v2', attempt_index: 2, attempt_active_index: 2,
          attempt_count: 2, attempt_ids: ['a1-v1', 'a1-v2'],
        },
        {
          id: 'e1-orphan', role: 'error', content: 'raw', code: 'llm_timeout', at: '',
          reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
          turn_root: 'u1', attempt_id: 'a1-v2', attempt_index: 1, attempt_active_index: 2,
          attempt_count: 2, attempt_ids: ['a1-v1', 'a1-v2'],
        },
        { id: 'u2', role: 'user', content: 'q2', at: '', reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
        { id: 'a2', role: 'assistant', content: 'other', at: '', reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
      ],
    });
    expect(base.messages).toHaveLength(5);
    const replacement = buildAttemptMessage('s-orphan', {
      session_id: 's-orphan', turn_root: 'u1', attempt_id: 'a1-v1', attempt_index: 1, attempt_active_index: 2,
      attempt_count: 2, attempt_ids: ['a1-v1', 'a1-v2'],
      items: [{
        id: 'a1-v1', role: 'assistant', content: 'reply v1', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
      }],
    });
    const next = replaceTurnAttempt(base, 'u1', replacement);
    expect(next.messages).toHaveLength(4);
    expect(next.messages[0]).toBe(base.messages[0]);
    expect(next.messages[1]).toBe(replacement);
    expect(next.messages[2]).toBe(base.messages[3]);
    expect(next.messages[3]).toBe(base.messages[4]);
  });

  it('keeps the first assistant id when a merged attempt also contains a retryable failure row', () => {
    const merged = buildAttemptMessage('s-merge-err', {
      session_id: 's-merge-err', turn_root: 'u1', attempt_id: 'att-1', attempt_index: 1, attempt_active_index: 1,
      attempt_count: 1, attempt_ids: ['att-1'],
      items: [
        {
          id: 'assistant-first', role: 'assistant', content: 'partial answer', at: '2026-12-20T01:00:00Z',
          reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        },
        {
          id: 'failure-tail', role: 'error', content: 'raw', code: 'llm_timeout', at: '2026-12-20T01:00:02Z',
          reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        },
      ],
    });
    expect(merged).toMatchObject({
      id: 'assistant-first',
      role: 'assistant',
      segments: [
        { kind: 'text', content: 'partial answer' },
        { kind: 'event', id: 'failure-tail' },
      ],
    });
  });
});
