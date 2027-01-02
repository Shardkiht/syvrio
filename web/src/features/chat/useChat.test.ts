import { testAttachmentPolicy } from '../../test/attachmentPolicy';
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import * as client from '../../api/client';
import { api } from '../../api/client';
import { setLanguage } from '../../shared/i18n';
import type { HistoryResponse, SessionInfo, StreamEvent } from '../../types';
import { useChat } from './useChat';
import { sessionHistory, switchResponse } from '../../test/sessionHistory';

afterEach(() => {
  setLanguage('en');
  vi.restoreAllMocks();
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

it('refreshes a pending title and stops polling once the generated title arrives', async () => {
  vi.useFakeTimers();
  try {
    vi.spyOn(api, 'health').mockResolvedValue({
      status: 'ok', version: 'test', provider: 'test', model: 'test', busy: false,
      active_turn_id: null, attachment_policy: testAttachmentPolicy, static_ready: true,
    });
    vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
    const row = { id: 'a', title: 'Untitled chat', messages: 1, current: false,
      started_at: '', updated_at: '', title_pending: true };
    const list = vi.spyOn(api, 'listSessions').mockResolvedValueOnce({ items: [row] })
      .mockResolvedValue({ items: [{ ...row, title: 'Planning a lighthouse visit', title_pending: false }] });
    const { result, unmount } = renderHook(() => useChat());
    await act(async () => {});
    expect(result.current.sessions[0]?.title).toBe('Untitled chat');
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(result.current.sessions[0]?.title).toBe('Planning a lighthouse visit');
    await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
    expect(list).toHaveBeenCalledTimes(2);
    unmount();
  } finally {
    vi.useRealTimers();
  }
});

it('keeps the receipt queue when an older poll returns last in the same session', async () => {
  vi.useFakeTimers();
  const oldPoll = deferred<Awaited<ReturnType<typeof client.queueState>>>();
  const empty = { session_id: 'a', active: null, waiting: [], paused: false, revision: 1 };
  const receipt = { session_id: 'a', turn_id: 41, text: 'Queued message' };
  const queue = vi.spyOn(client, 'queueState').mockResolvedValue(empty);
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(sessionHistory('a')));
  vi.spyOn(client, 'submitChat').mockResolvedValue(receipt);
  const { result, unmount } = renderHook(() => useChat());
  try {
    await act(async () => { await result.current.selectSession('a'); });
    queue.mockClear().mockReturnValueOnce(oldPoll.promise)
      .mockResolvedValue({ ...empty, waiting: [receipt], paused: true });
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
    expect(queue).toHaveBeenCalledTimes(1);
    await act(async () => { await result.current.send(receipt.text); });
    expect(result.current.queued.map(item => item.text)).toEqual([receipt.text]);
    await act(async () => { oldPoll.resolve(empty); });
    expect(result.current.queued.map(item => item.text)).toEqual([receipt.text]);
    expect(result.current.queuePaused).toBe(true);
  } finally {
    unmount();
    vi.useRealTimers();
  }
});

it.each(['streaming', 'finished'])('keeps a %s turn when an older history refresh arrives', async phase => {
  vi.useFakeTimers();
  const original = sessionHistory('a', 'Earlier question');
  const lateHistory = deferred<HistoryResponse>();
  const history = vi.spyOn(api, 'history').mockReturnValueOnce(lateHistory.promise)
    .mockResolvedValue(sessionHistory('a', 'New question'));
  const empty = { session_id: 'a', active: null, waiting: [], paused: false, revision: 1 };
  const receipt = { session_id: 'a', turn_id: 51, text: 'New question' };
  const queue = vi.spyOn(client, 'queueState').mockResolvedValue(empty);
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(original));
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(client, 'submitChat').mockResolvedValue(receipt);
  const finish = deferred<void>();
  vi.spyOn(client, 'replayTurn').mockImplementation(async (_turn, _after, receive) => {
    await finish.promise;
    receive({ type: 'done', seq: 1, session_id: 'a', turn_id: 51, text: 'Saved reply' });
  });
  const { result, unmount } = renderHook(() => useChat());
  try {
    await act(async () => { await result.current.selectSession('a'); });
    queue.mockResolvedValue({ ...empty, revision: 2 });
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
    expect(history).toHaveBeenCalledOnce();
    queue.mockResolvedValue({ ...empty, revision: 2, active: receipt });
    await act(async () => { await result.current.send(receipt.text); });
    expect(result.current.chat.busy).toBe(true);
    if (phase === 'finished') {
      queue.mockResolvedValue({ ...empty, revision: 2 });
      await act(async () => { finish.resolve(); });
      expect(history).toHaveBeenCalledTimes(2);
    }
    await act(async () => { lateHistory.resolve(original); });
    expect(result.current.chat.messages).toContainEqual(expect.objectContaining({ role: 'user', content: receipt.text }));
    expect(result.current.chat.busy).toBe(phase === 'streaming');
  } finally {
    unmount();
    finish.resolve();
    vi.useRealTimers();
  }
});

it('serializes switches, skips superseded requests, and ignores stale history', async () => {
  vi.spyOn(api, 'health').mockRejectedValue(new Error('probe unavailable'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  const first = deferred<ReturnType<typeof switchResponse>>();
  const switchSession = vi.spyOn(api, 'switchSession')
    .mockImplementation((id) => id === 'a' ? first.promise : Promise.resolve(switchResponse(sessionHistory(id, 'Latest'))));
  const history = vi.spyOn(api, 'history');
  const { result } = renderHook(() => useChat());
  act(() => { void result.current.selectSession('a'); });
  await waitFor(() => expect(switchSession).toHaveBeenCalledWith('a'));
  act(() => {
    void result.current.selectSession('b');
    void result.current.selectSession('c');
  });
  expect(switchSession).toHaveBeenCalledTimes(1);
  expect(result.current.preview?.sessionId).toBe('c');
  await act(async () => first.resolve(switchResponse(sessionHistory('a', 'Old'))));
  await waitFor(() => expect(result.current.chat.sessionId).toBe('c'));
  expect(switchSession.mock.calls).toEqual([['a'], ['c']]);
  expect(result.current.chat.messages[0]).toMatchObject({ content: 'Latest' });
  expect(history).not.toHaveBeenCalled();
});

it.each([
  ['done', 'queue'], ['cancelled', 'queue'], ['failed', 'queue'], ['done', 'post'], ['done', 'queue-error'],
] as const)('keeps a %s turn settled when its %s response arrives late', async (terminal, delayed) => {
  vi.useFakeTimers();
  const empty = { session_id: 'a', active: null, waiting: [], revision: 1, paused: false };
  const turn: client.TurnReceipt = { session_id: 'a', turn_id: 41, message_id: 'm41', text: 'Question' };
  const post = deferred<void>();
  const late = deferred<client.QueueState>();
  const secondReplay = deferred<void>();
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(sessionHistory('a')));
  const transcript = sessionHistory('a', turn.text);
  transcript.items[0].id = 'm41';
  transcript.items.push({ ...transcript.items[0], id: 'assistant', role: 'assistant', content: 'Saved reply' });
  vi.spyOn(api, 'history').mockResolvedValue(transcript);
  const queue = vi.spyOn(client, 'queueState').mockResolvedValue(empty);
  const submit = vi.spyOn(client, 'submitChat').mockImplementation(async body => {
    turn.submission_id = body.submission_id;
    if (delayed === 'post') await post.promise;
    return turn;
  });
  const replay = vi.spyOn(client, 'replayTurn')
    .mockImplementationOnce(async (id, _after, emit) => {
      emit({ type: 'start', seq: 1, turn_id: id, session_id: 'a' });
      emit({ type: terminal, seq: 2, turn_id: id, session_id: 'a', text: 'Saved reply' });
    })
    .mockImplementation(() => secondReplay.promise);
  const { result, unmount } = renderHook(() => useChat());
  try {
    await act(async () => { await result.current.selectSession('a'); });
    queue.mockClear();
    if (delayed !== 'post') queue.mockImplementationOnce(async () => {
      const state = await late.promise;
      if (delayed === 'queue-error') throw new client.NetworkError('Response lost');
      return state;
    });
    queue.mockResolvedValueOnce({ ...empty, active: turn }).mockResolvedValue({ ...empty, revision: 2 });
    await act(async () => { void result.current.send(turn.text); });
    expect(submit).toHaveBeenCalledOnce();
    expect(queue).toHaveBeenCalledTimes(delayed === 'post' ? 0 : 1);
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
    const saved = result.current.chat.messages;
    expect(JSON.stringify(saved)).toContain('Saved reply');
    await act(async () => {
      if (delayed === 'post') post.resolve();
      else late.resolve({ ...empty, waiting: [turn], paused: true });
    });
    expect(replay).toHaveBeenCalledTimes(1);
    expect(result.current.chat.busy).toBe(false);
    expect(result.current.chat.messages).toEqual(saved);
  } finally {
    unmount();
    secondReplay.resolve();
    vi.useRealTimers();
  }
});

it('applies the newer queue revision even when its request started first', async () => {
  vi.useFakeTimers();
  const empty = { session_id: 'a', active: null, waiting: [], revision: 1, paused: false };
  const ongoing = { session_id: 'a', turn_id: 40, text: 'Current' };
  const next = { session_id: 'a', turn_id: 41, text: 'Queued' };
  const earlierPoll = deferred<client.QueueState>();
  const stream = deferred<void>();
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(sessionHistory('a')));
  vi.spyOn(client, 'submitChat').mockResolvedValue(next);
  vi.spyOn(client, 'replayTurn').mockReturnValue(stream.promise);
  const queue = vi.spyOn(client, 'queueState').mockResolvedValue(empty);
  const { result, unmount } = renderHook(() => useChat());
  try {
    await act(async () => { await result.current.selectSession('a'); });
    queue.mockClear().mockReturnValueOnce(earlierPoll.promise)
      .mockResolvedValueOnce({ ...empty, active: ongoing, waiting: [next] });
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
    expect(queue).toHaveBeenCalledTimes(1);
    await act(async () => { await result.current.send(next.text); });
    expect(result.current.queued.map(item => item.text)).toEqual([next.text]);
    await act(async () => { earlierPoll.resolve({ ...empty, revision: 2, active: next }); });
    expect(result.current.queued).toEqual([]);
  } finally {
    unmount();
    stream.resolve();
    vi.useRealTimers();
  }
});

it('keeps the current turn when the server reports /new is busy', async () => {
  vi.spyOn(api, 'health').mockRejectedValue(new Error('probe unavailable'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(sessionHistory('a')));
  vi.spyOn(api, 'history').mockResolvedValue({
    session_id: 'a', title: 'a', items: [], summary: null, has_earlier: false, current: true,
  });
  vi.spyOn(api, 'runCommand').mockResolvedValue({
    status: 'busy', command: 'new', intent: 'new_session', message: 'A reply is being generated.',
    session_id: 'a', data: null, refresh_history: false, refresh_sessions: false,
  });
  const { result } = renderHook(() => useChat());
  await act(async () => { await result.current.selectSession('a'); });
  await act(async () => { await result.current.runCommand('/new'); });
  expect(result.current.chat.sessionId).toBe('a');
});

it('finishes restoring a tab before a newly selected chat can change its binding', async () => {
  window.sessionStorage.setItem('syvrio.session', 'saved');
  try {
    const restore = deferred<void>();
    let bound: string | null = null;
    const switchSession = vi.spyOn(api, 'switchSession').mockImplementation(async id => {
      if (id === 'saved') await restore.promise;
      bound = id;
      return switchResponse(sessionHistory(id));
    });
    vi.spyOn(api, 'health').mockResolvedValue({ status: 'ok', version: 'test', provider: 'spark', model: 'test',
      busy: false, active_turn_id: null, attachment_policy: testAttachmentPolicy, static_ready: true });
    vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
    vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
    vi.spyOn(api, 'history').mockImplementation(async id => ({ session_id: id, title: id, items: [],
      current: true, summary: null, has_earlier: false }));
    vi.spyOn(client, 'queueState').mockImplementation(async () => ({
      session_id: bound, active: null, waiting: [], revision: 0, paused: false,
    }));
    const { result } = renderHook(() => useChat());
    await waitFor(() => expect(switchSession).toHaveBeenCalledWith('saved'));
    await act(async () => { void result.current.selectSession('clicked'); });
    expect(switchSession.mock.calls).toEqual([['saved']]);
    await act(async () => { restore.resolve(); });
    await waitFor(() => expect(result.current.chat.sessionId).toBe('clicked'));
    expect(bound).toBe('clicked');
    expect(result.current.health?.provider).toBe('spark');
  } finally { window.sessionStorage.removeItem('syvrio.session'); }
});

it.each(['sidebar', 'button', 'command'])('leaves a streaming conversation through %s and resumes its own history and queue', async entry => {
  const a = { turn_id: 11, session_id: 'a', text: 'Current question', message_id: 'u11' };
  const b = { turn_id: 22, session_id: 'b', text: 'B question', message_id: 'u22' };
  const queued = { turn_id: 12, session_id: 'a', text: 'Queued in A' };
  const turns: Record<string, typeof a> = { a, b };
  let selected: string | null = 'a';
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'switchSession').mockImplementation(async sid => {
    selected = sid;
    return switchResponse(transcript(sid));
  });
  vi.spyOn(api, 'createSession').mockImplementation(async () => {
    selected = null; return { session_id: null, title: '' };
  });
  vi.spyOn(api, 'runCommand').mockImplementation(async () => {
    selected = null;
    return { status: 'ok', command: 'new', intent: 'new_session', message: '', data: null,
      session_id: null, refresh_history: true, refresh_sessions: true };
  });
  const transcript = (id: string): HistoryResponse => ({
    ...sessionHistory(id),
    items: ['Earlier in ' + id, turns[id].text].map((content, i) => ({
      id: i ? turns[id].message_id : id+'-earlier', role: 'user', content, at: '',
      attachments: [], reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
    })),
  });
  vi.spyOn(api, 'history').mockImplementation(async id => transcript(id));
  vi.spyOn(client, 'queueState').mockImplementation(async () => ({
    session_id: selected, active: selected ? turns[selected] : null, waiting: selected === 'a' ? [queued] : [],
    revision: 1, paused: false,
  }));
  const listeners: { turn: number; emit: (event: StreamEvent) => void; end: () => void; signal?: AbortSignal }[] = [];
  vi.spyOn(client, 'replayTurn').mockImplementation(async (turn, after, emit, signal) => {
    expect(after).toBe(0);
    const finished = deferred<void>();
    listeners.push({ turn, emit, end: () => finished.resolve(), signal });
    emit({ type: 'start', seq: 1, turn_id: turn, session_id: turn === 11 ? 'a' : 'b' });
    await finished.promise;
  });
  const cancel = vi.spyOn(api, 'cancelTurn').mockResolvedValue({ cancelled: true, turn_id: 22, active_turn_id: 22 });
  const submit = vi.spyOn(client, 'submitChat');
  const { result, unmount } = renderHook(() => useChat());
  await act(async () => { await result.current.selectSession('a'); });
  await waitFor(() => expect(result.current.chat.busy).toBe(true));
  expect(result.current.queued.map(item => item.text)).toEqual([queued.text]);
  const old = listeners[0];
  await act(async () => { await result.current.selectSession('a'); });
  expect(old.signal?.aborted).toBe(false);
  await act(async () => {
    old.emit({ type: 'content_delta', seq: 2, turn_id: 11, session_id: 'a', text: 'buffered A' });
    if (entry === 'button') await result.current.newSession();
    else if (entry === 'command') await result.current.runCommand('/new');
    else await result.current.selectSession('b');
  });
  expect(old.signal?.aborted).toBe(true);
  expect(result.current.queued).toEqual([]);
  expect(cancel).not.toHaveBeenCalled();
  if (entry !== 'sidebar') {
    expect(result.current.chat.sessionId).toBeNull();
    expect(result.current.chat.busy).toBe(false);
    await act(async () => { await result.current.selectSession('b'); });
  }
  await waitFor(() => expect(result.current.chat.turnId).toBe(22));
  await act(async () => {
    old.emit({ type: 'done', seq: 3, turn_id: 11, session_id: 'a', text: 'late A' });
    old.end();
    await result.current.stop();
  });
  expect(cancel.mock.calls).toEqual([[22]]);
  expect(result.current.chat.sessionId).toBe('b');
  expect(JSON.stringify(result.current.chat.messages)).not.toMatch(/buffered A|late A|Earlier in a/);
  await act(async () => { await result.current.selectSession('a'); });
  await waitFor(() => expect(result.current.chat.turnId).toBe(11));
  expect(result.current.queued.map(item => item.text)).toEqual([queued.text]);
  expect(result.current.chat.messages.filter(m => m.role === 'user').map(m => m.content))
    .toEqual(['Earlier in a', 'Current question']);
  expect(submit).not.toHaveBeenCalled();
  unmount();
  listeners.forEach(l => l.end());
});


it('keeps an unacknowledged first send in its original conversation when New chat is clicked', async () => {
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  const admitted = deferred<client.TurnReceipt>();
  const submit = vi.spyOn(client, 'submitChat').mockReturnValue(admitted.promise);
  const create = vi.spyOn(api, 'createSession').mockResolvedValue({ session_id: null, title: '' });
  vi.spyOn(api, 'history').mockResolvedValue({ session_id: 'original', title: '', items: [], current: true, summary: null, has_earlier: false });
  vi.spyOn(client, 'queueState').mockResolvedValue({ session_id: null, waiting: [], active: null, paused: false, revision: 0 });
  const { result } = renderHook(() => useChat());
  act(() => { void result.current.send('First'); });
  await waitFor(() => expect(submit).toHaveBeenCalledTimes(1));
  act(() => { void result.current.newSession(); });
  expect(create).not.toHaveBeenCalled();
  await act(async () => { admitted.resolve({ turn_id: 41, session_id: 'original', text: 'First' }); });
  await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
  expect(result.current.chat.sessionId).toBeNull();
  expect(result.current.chat.messages).toEqual([]);
  expect(submit).toHaveBeenCalledTimes(1);
});

it('shows the uncached destination immediately and reads it once after first-message admission', async () => {
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  const admitted = deferred<client.TurnReceipt>();
  vi.spyOn(client, 'submitChat').mockReturnValue(admitted.promise);
  const bound = deferred<ReturnType<typeof switchResponse>>();
  const select = vi.spyOn(api, 'switchSession').mockReturnValue(bound.promise);
  const queue = deferred<Awaited<ReturnType<typeof client.queueState>>>();
  vi.spyOn(client, 'queueState').mockReturnValue(queue.promise);
  const history = vi.spyOn(api, 'history');
  const { result } = renderHook(() => useChat());
  act(() => { void result.current.send('First'); });
  await waitFor(() => expect(client.submitChat).toHaveBeenCalledOnce());
  act(() => { void result.current.selectSession('b'); });
  expect(result.current.preview?.sessionId).toBe('b');
  expect(result.current.loadingHistory).toBe(true);
  expect(history).not.toHaveBeenCalled();
  expect(select).not.toHaveBeenCalled();
  await act(async () => { admitted.resolve({ turn_id: 41, session_id: 'a', text: 'First' }); });
  await waitFor(() => expect(select).toHaveBeenCalledWith('b'));
  expect(result.current.chat.sessionId).toBe('a');
  expect(result.current.preview?.sessionId).toBe('b');
  await act(async () => { bound.resolve(switchResponse(sessionHistory('b', 'Edited while waiting'))); });
  expect(history).not.toHaveBeenCalled();
  expect(result.current.preview).toBeUndefined();
  expect(result.current.chat.messages[0]).toMatchObject({ content: 'Edited while waiting' });
  await act(async () => { queue.resolve({ session_id: 'a', active: null, waiting: [], paused: false, revision: 1 }); });
  expect(result.current.chat.sessionId).toBe('b');
  expect(client.submitChat).toHaveBeenCalledOnce();
});

it.each([true, false])('recovers the actual selection when the switch was accepted but its response was lost (online=%s)', async (online) => {
  window.sessionStorage.removeItem('syvrio.session');
  vi.spyOn(api, 'health').mockRejectedValue(new Error('offline at startup'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  const request = vi.spyOn(api, 'switchSession').mockRejectedValue(new client.NetworkError('Reply lost'));
  let reachable = online;
  vi.spyOn(client, 'queueState').mockImplementation(async () => {
    if (!reachable) throw new client.NetworkError('Offline');
    return { session_id: 'target', active: null, waiting: [], revision: 0, paused: false };
  });
  const history = vi.spyOn(api, 'history').mockResolvedValue(sessionHistory('target', 'Recovered target'));
  const { result } = renderHook(() => useChat());
  await act(async () => { await result.current.selectSession('target'); });
  if (!online) {
    expect(result.current.checkingSelection).toBe(true);
    reachable = true;
  }
  await waitFor(() => expect(result.current.chat.sessionId).toBe('target'), { timeout: 2500 });
  expect(result.current.checkingSelection).toBe(false);
  expect(request).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(result.current.chat.messages[0]).toMatchObject({ content: 'Recovered target' }));
  expect(history.mock.calls).toEqual([['target']]);
  expect(result.current.chat.error).toBeNull();
});

it('detaches the server view as well as the transcript on /exit', async () => {
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(sessionHistory('previous')));
  vi.spyOn(api, 'history').mockResolvedValue({ session_id: 'previous', title: '', items: [], current: true, summary: null, has_earlier: false });
  vi.spyOn(api, 'runCommand').mockResolvedValue({ status: 'client', command: 'exit', intent: 'leave', message: 'Leave',
    data: null, session_id: 'previous', refresh_history: false, refresh_sessions: false });
  vi.spyOn(client, 'queueState').mockResolvedValue({ session_id: null, waiting: [], active: null, paused: false, revision: 0 });
  const create = vi.spyOn(api, 'createSession').mockResolvedValue({ session_id: null, title: '' });
  const { result } = renderHook(() => useChat());
  await act(async () => { await result.current.selectSession('previous'); });
  await act(async () => { await result.current.runCommand('/exit'); });
  expect(create).toHaveBeenCalledTimes(1);
  expect(result.current.chat.sessionId).toBeNull();
});

it.each(['after-turn', null])('uses only the version attached to refreshed history (header=%s)', async version => {
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  const earlier = sessionHistory('a', 'Original history');
  const later = sessionHistory('a', 'Saved answer');
  const reread = vi.spyOn(globalThis, 'fetch').mockImplementation(async path => {
    expect(String(path)).toBe('/api/sessions/a?include_version=true');
    return new Response(JSON.stringify(later), {
      headers: version ? { 'X-Syvrio-History-Version': version } : {},
    });
  });
  const select = vi.spyOn(api, 'switchSession')
    .mockResolvedValueOnce(switchResponse(earlier, 'before-turn'))
    .mockResolvedValueOnce(switchResponse(sessionHistory('b'), 'b1'))
    .mockResolvedValueOnce({ ...switchResponse(later, version ?? 'current'), history: version ? null : later });
  const ended = deferred<void>();
  const turn = { turn_id: 22, session_id: 'a', text: 'In progress' };
  const queue = vi.spyOn(client, 'queueState').mockResolvedValue({
    session_id: 'a', active: turn, waiting: [], revision: 0, paused: false,
  });
  const replay = vi.spyOn(client, 'replayTurn').mockImplementation(async (_id, _seq, emit) => {
    await ended.promise;
    emit({ type: 'done', turn_id: 22, seq: 1, text: 'Saved answer' });
  });
  const { result } = renderHook(() => useChat());
  await act(async () => { await result.current.selectSession('a'); });
  await waitFor(() => expect(replay).toHaveBeenCalledOnce());
  queue.mockResolvedValue({ session_id: 'a', active: null, waiting: [], revision: 1, paused: false });
  await act(async () => { ended.resolve(); });
  await waitFor(() => expect(result.current.chat.messages[0]).toMatchObject({ content: 'Saved answer' }));
  await act(async () => { await result.current.selectSession('b'); });
  await act(async () => { await result.current.selectSession('a'); });
  expect(select.mock.calls.at(-1)).toEqual(version ? ['a', version] : ['a']);
  expect(result.current.chat.messages[0]).toMatchObject({ content: 'Saved answer' });
  expect(reread).toHaveBeenCalled();
});

it('reattaches to the active turn when the page opens and then reloads saved history', async () => {
  const turn = { turn_id: 42, session_id: 'new-session', text: 'original', message_id: 'current' };
  const state = { session_id: turn.session_id, active: turn, waiting: [], revision: 0, paused: false };
  const finished = deferred<void>();
  vi.spyOn(api, 'health').mockResolvedValue({
    status: 'ok', version: 'test', provider: 'test', model: 'test', busy: true,
    active_turn_id: 42, attachment_policy: testAttachmentPolicy, static_ready: true,
  });
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  const queue = vi.spyOn(client, 'queueState').mockResolvedValue(state);
  const replay = vi.spyOn(client, 'replayTurn').mockImplementation(async (_id, _after, emit) => {
    emit({ type: 'start', seq: 1, turn_id: 42, session_id: turn.session_id });
    await finished.promise;
    emit({ type: 'done', seq: 2, turn_id: 42, text: 'Completed in background' });
  });
  const history = vi.spyOn(api, 'history').mockResolvedValueOnce({
    session_id: turn.session_id, title: 'Test', items: [
      { id: 'previous', role: 'user', content: 'Earlier question', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
      { id: 'current', role: 'user', content: 'original', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
    ], summary: null, has_earlier: false, current: true,
  }).mockResolvedValue({
    session_id: turn.session_id, title: 'Test', items: [
      { id: 'reply', role: 'assistant', content: 'Completed in background', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
    ], summary: null, has_earlier: false, current: true,
  });
  const { result } = renderHook(() => useChat());
  await waitFor(() => expect(result.current.chat.turnId).toBe(42));
  expect(history).toHaveBeenCalledWith(turn.session_id);
  expect(result.current.chat.messages.filter(m => m.role === 'user').map(m => m.content))
    .toEqual(['Earlier question', 'original']);
  queue.mockResolvedValue({ ...state, active: null, revision: 1 });
  await act(async () => finished.resolve());
  await waitFor(() => expect(result.current.chat.busy).toBe(false));
  expect(replay).toHaveBeenCalledTimes(1);
  expect(JSON.stringify(result.current.chat.messages)).toContain('Completed in background');
});

it('loads saved history if the active reply finishes between the health and queue requests', async () => {
  vi.spyOn(api, 'health').mockResolvedValue({
    status: 'ok', version: 'test', provider: 'test', model: 'test', busy: true,
    active_turn_id: 42, attachment_policy: testAttachmentPolicy, static_ready: true,
  });
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(client, 'queueState').mockResolvedValue({ session_id: 'finished', active: null, waiting: [], revision: 1, paused: false });
  const replay = vi.spyOn(client, 'replayTurn');
  vi.spyOn(api, 'history').mockResolvedValue({
    session_id: 'finished', title: 'Test', items: [
      { id: 'reason', role: 'error', content: 'Synthetic timeout', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
    ], summary: null, has_earlier: false, current: true,
  });
  const { result } = renderHook(() => useChat());
  await waitFor(() => expect(result.current.chat.sessionId).toBe('finished'));
  expect(result.current.chat.messages).toEqual([expect.objectContaining({
    role: 'info', content: 'Reply failed: Synthetic timeout',
  })]);
  expect(result.current.chat.busy).toBe(false);
  expect(replay).not.toHaveBeenCalled();
});

it('replays a dropped stream after its last event without resubmitting the message', async () => {
  const turn = { turn_id: 42, session_id: 'original', text: 'Synthetic question' };
  vi.spyOn(api, 'health').mockRejectedValue(new Error('not needed'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  const submit = vi.spyOn(client, 'submitChat').mockResolvedValue(turn);
  const state = { session_id: turn.session_id, active: turn, waiting: [], revision: 0, paused: false };
  const queue = vi.spyOn(client, 'queueState').mockResolvedValue(state);
  const replay = vi.spyOn(client, 'replayTurn').mockImplementation(async (_id, after, emit) => {
    if (after === 0) {
      emit({ type: 'start', seq: 1, turn_id: 42, session_id: turn.session_id });
      throw new Error('Connection dropped');
    }
    expect(after).toBe(1);
    queue.mockResolvedValue({ ...state, active: null, revision: 1 });
    emit({ type: 'done', seq: 2, turn_id: 42, text: 'Saved on server' });
  });
  vi.spyOn(api, 'history').mockRejectedValue(new Error('display the replayed reply'));
  const { result } = renderHook(() => useChat());
  await act(async () => { await result.current.send(turn.text); });
  await waitFor(() => expect(JSON.stringify(result.current.chat.messages)).toContain('Saved on server'), { timeout: 2500 });
  expect(replay).toHaveBeenCalledTimes(2);
  expect(submit).toHaveBeenCalledTimes(1);
});

it('refreshes the queue immediately when the window regains focus', async () => {
  vi.useFakeTimers();
  try {
    vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
    vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
    vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
    const empty = { session_id: 'a', active: null, waiting: [], paused: false, revision: 1 };
    const queue = vi.spyOn(client, 'queueState').mockResolvedValue(empty);
    const { result, unmount } = renderHook(() => useChat());
    await act(async () => { await result.current.selectSession('a'); });
    queue.mockClear();
    await act(async () => { window.dispatchEvent(new Event('focus')); });
    expect(queue).toHaveBeenCalledTimes(1);
    unmount();
  } finally {
    vi.useRealTimers();
  }
});

it('keeps the stop control in a stopping state until the turn settles', async () => {
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(client, 'submitChat').mockResolvedValue({ turn_id: 7, session_id: 's', text: 'hi' });
  let release!: () => void;
  const gate = new Promise<void>((done) => { release = done; });
  vi.spyOn(client, 'replayTurn').mockImplementation(async (_id, _after, emit) => {
    emit({ type: 'start', seq: 1, turn_id: 7, session_id: 's' });
    await gate;
    emit({ type: 'done', seq: 2, turn_id: 7, text: 'Finished' });
  });
  vi.spyOn(api, 'history').mockRejectedValue(new Error('unused'));
  const cancel = vi.spyOn(api, 'cancelTurn').mockResolvedValue({ cancelled: true, turn_id: 7, active_turn_id: 7 });
  const { result } = renderHook(() => useChat());
  await act(async () => { await result.current.send('hi'); });
  await waitFor(() => expect(result.current.chat.busy).toBe(true));
  expect(result.current.stopping).toBe(false);
  await act(async () => { await result.current.stop(); });
  expect(cancel).toHaveBeenCalledOnce();
  expect(result.current.stopping).toBe(true);
  await act(async () => { release(); });
  await waitFor(() => expect(result.current.stopping).toBe(false));
  expect(result.current.chat.busy).toBe(false);
});

it('coalesces concurrent health probes while one request is in flight', async () => {
  const health = vi.spyOn(api, 'health')
    .mockResolvedValue({
      status: 'ok', version: 'test', provider: 'test', model: 'test', busy: false,
      active_turn_id: null, attachment_policy: testAttachmentPolicy, static_ready: true,
    })
    .mockReturnValueOnce(new Promise(() => {}));
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'runCommand').mockResolvedValue({
    status: 'ok', command: '/model', intent: 'model', message: '', data: { model_changed: true },
    session_id: null, refresh_history: false, refresh_sessions: false,
  });
  const { result, unmount } = renderHook(() => useChat());
  await act(async () => {});
  const before = health.mock.calls.length;
  await act(async () => {
    await Promise.all([result.current.runCommand('/think high'), result.current.runCommand('/think high')]);
  });
  expect(health.mock.calls.length - before).toBe(1);
  unmount();
});

it('restores the saved session after retrying an offline startup', async () => {
  window.sessionStorage.setItem('syvrio.session', 'saved');
  vi.spyOn(api, 'health').mockRejectedValueOnce(new Error('offline')).mockResolvedValue({
    status: 'ok', version: 'test', provider: 'test', model: 'test', busy: false,
    active_turn_id: null, attachment_policy: testAttachmentPolicy, static_ready: true,
  });
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  const list = vi.spyOn(api, 'listSessions')
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValue({ items: [] });
  const sw = vi.spyOn(api, 'switchSession')
    .mockRejectedValueOnce(new client.NetworkError('offline'))
    .mockResolvedValue(switchResponse(sessionHistory('saved', 'Recovered saved session')));
  vi.spyOn(client, 'queueState').mockRejectedValue(new client.NetworkError('offline'));
  const { result, unmount } = renderHook(() => useChat());
  await act(async () => {});
  expect(sw).toHaveBeenCalledWith('saved');
  expect(result.current.chat.error).toBe('Could not reach the backend.');
  await act(async () => { result.current.retryError(); });
  await waitFor(() => expect(result.current.chat.sessionId).toBe('saved'));
  expect(result.current.chat.messages[0]).toMatchObject({ content: 'Recovered saved session' });
  expect(list.mock.calls.length).toBeGreaterThanOrEqual(2);
  unmount();
  window.sessionStorage.removeItem('syvrio.session');
});

it('offers a retry for a failed backend connection and clears the banner once it succeeds', async () => {
  vi.spyOn(api, 'health').mockRejectedValue(new Error('down'));
  const list = vi.spyOn(api, 'listSessions').mockRejectedValueOnce(new Error('down'))
    .mockResolvedValue({ items: [] });
  vi.spyOn(api, 'commands').mockRejectedValueOnce(new Error('down')).mockResolvedValue({ items: [] });
  const { result, unmount } = renderHook(() => useChat());
  await act(async () => {});
  expect(result.current.chat.error).toBe('Could not reach the backend.');
  await act(async () => { result.current.retryError(); });
  await act(async () => {});
  expect(list).toHaveBeenCalledTimes(2);
  expect(result.current.chat.error).toBeNull();
  expect(result.current.online).toBe(true);
  unmount();
});

it('refetches the command catalog when the palette opens after a failed load', async () => {
  vi.spyOn(api, 'health').mockResolvedValue({
    status: 'ok', version: 'test', provider: 'test', model: 'test', busy: false,
    active_turn_id: null, attachment_policy: testAttachmentPolicy, static_ready: true,
  });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  const commands = vi.spyOn(api, 'commands').mockRejectedValueOnce(new Error('down'))
    .mockResolvedValue({ items: [] });
  const { result, unmount } = renderHook(() => useChat());
  await act(async () => {});
  expect(commands).toHaveBeenCalledTimes(1);
  await act(async () => { result.current.openDialog({ kind: 'palette' }); });
  expect(commands).toHaveBeenCalledTimes(2);
  unmount();
});

it('restores the stop control when the cancel request fails', async () => {
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(client, 'submitChat').mockResolvedValue({ turn_id: 8, session_id: 't', text: 'hi' });
  let release!: () => void;
  const gate = new Promise<void>((done) => { release = done; });
  vi.spyOn(client, 'replayTurn').mockImplementation(async (_id, _after, emit) => {
    emit({ type: 'start', seq: 1, turn_id: 8, session_id: 't' });
    await gate;
    emit({ type: 'done', seq: 2, turn_id: 8, text: 'Finished' });
  });
  vi.spyOn(api, 'history').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'cancelTurn').mockRejectedValue(new Error('offline'));
  const { result } = renderHook(() => useChat());
  await act(async () => { await result.current.send('hi'); });
  await waitFor(() => expect(result.current.chat.busy).toBe(true));
  await act(async () => { await result.current.stop(); });
  expect(result.current.stopping).toBe(false);
  expect(result.current.chat.error).toBe('Stopping failed; the reply may still be generating.');
  await act(async () => { release(); });
  await waitFor(() => expect(result.current.chat.busy).toBe(false));
});

it('serializes rapid pin and unpin toggles without letting stale refreshes bounce the order', async () => {
  const older = {
    id: 'older', title: 'Older', messages: 1,
    started_at: '2026-12-01T00:00:00+00:00', updated_at: '2026-12-01T00:00:00+00:00',
    last_message_at: '2026-12-01T00:00:00+00:00', pinned_at: '', current: false,
  };
  const newer = {
    id: 'newer', title: 'Newer', messages: 1,
    started_at: '2026-12-02T00:00:00+00:00', updated_at: '2026-12-02T00:00:00+00:00',
    last_message_at: '2026-12-02T00:00:00+00:00', pinned_at: '', current: false,
  };
  vi.spyOn(api, 'health').mockResolvedValue({
    status: 'ok', version: 'test', provider: 'test', model: 'test', busy: false,
    active_turn_id: null, attachment_policy: testAttachmentPolicy, static_ready: true,
  });
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  const list = vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [newer, older] });
  let resolvePin!: () => void;
  const pinGate = new Promise<void>((done) => { resolvePin = done; });
  const calls: string[] = [];
  vi.spyOn(api, 'pinSession').mockImplementation(async (id) => {
    calls.push(`pin:${id}`);
    await pinGate;
    return { session_id: id, pinned: true, pinned_at: '2026-12-10T00:00:00+00:00' };
  });
  vi.spyOn(api, 'unpinSession').mockImplementation(async (id) => {
    calls.push(`unpin:${id}`);
    return { session_id: id, pinned: false, pinned_at: '' };
  });

  const { result } = renderHook(() => useChat());
  await waitFor(() => expect(result.current.sessions.map(s => s.id)).toEqual(['newer', 'older']));
  list.mockClear();

  // 第一次点击置顶（请求挂起），随后再点一次取消置顶。
  let firstPromise!: Promise<void>;
  await act(async () => {
    firstPromise = result.current.pinSession(result.current.sessions[1]);
    await Promise.resolve();
  });
  expect(result.current.sessions.map(s => s.id)).toEqual(['older', 'newer']);
  expect(result.current.sessions[0].pinned_at).toMatch(/\+00:00$/);
  expect(calls).toEqual(['pin:older']);

  let secondPromise!: Promise<void>;
  await act(async () => {
    secondPromise = result.current.pinSession(result.current.sessions[0]);
    await Promise.resolve();
  });
  // 取消置顶立即生效，且第二次网络请求需等待第一次完成后再发出。
  expect(result.current.sessions.map(s => s.id)).toEqual(['newer', 'older']);
  expect(calls).toEqual(['pin:older']);

  await act(async () => {
    resolvePin();
    await Promise.all([firstPromise, secondPromise]);
  });
  expect(calls).toEqual(['pin:older', 'unpin:older']);
  expect(list).toHaveBeenCalledTimes(1);
});

it('releases busy and surfaces the stream error when history reload fails after a failed turn', async () => {
  vi.spyOn(api, 'health').mockResolvedValue({
    status: 'ok', version: 'test', provider: 'test', model: 'test', busy: false,
    active_turn_id: null, attachment_policy: testAttachmentPolicy, static_ready: true,
  });
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(client, 'submitChat').mockResolvedValue({
    session_id: 's-fail', turn_id: 9, text: 'hello', message_id: 'm-1', submission_id: 'sub-1',
  });
  vi.spyOn(client, 'queueState').mockResolvedValue({
    session_id: 's-fail', active: null, waiting: [], paused: false, revision: 1,
  });
  vi.spyOn(client, 'replayTurn').mockImplementation(async (_turnId, _afterSeq, onEvent) => {
    onEvent({ type: 'start', seq: 1, session_id: 's-fail', turn_id: 9 });
    onEvent({ type: 'failed', seq: 2, session_id: 's-fail', message: 'Rate limit exceeded' });
  });
  vi.spyOn(api, 'history').mockRejectedValue(new client.NetworkError('offline'));

  const { result } = renderHook(() => useChat());
  await act(async () => { await result.current.send('hello'); });

  await waitFor(() => expect(result.current.chat.busy).toBe(false));
  expect(result.current.chat.error).toBe(
    'The model provider rate-limited the request. Wait a moment and try again.',
  );
});

it('localizes SSE failed event code and params when history reload fails', async () => {
  setLanguage('zh');
  vi.spyOn(api, 'health').mockResolvedValue(HEALTH_OK);
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(client, 'submitChat').mockResolvedValue({
    session_id: 's-code', turn_id: 10, text: 'hello', message_id: 'm-10', submission_id: 'sub-10',
  });
  vi.spyOn(client, 'queueState').mockResolvedValue({
    session_id: 's-code', active: null, waiting: [], paused: false, revision: 1,
  });
  vi.spyOn(client, 'replayTurn').mockImplementation(async (_turnId, _afterSeq, onEvent) => {
    onEvent({ type: 'start', seq: 1, session_id: 's-code', turn_id: 10 });
    onEvent({
      type: 'failed',
      seq: 2,
      session_id: 's-code',
      message: 'raw timeout',
      code: 'llm_timeout',
    });
  });
  vi.spyOn(api, 'history').mockRejectedValue(new client.NetworkError('offline'));

  const { result } = renderHook(() => useChat());
  await act(async () => { await result.current.send('hello'); });

  await waitFor(() => expect(result.current.chat.busy).toBe(false));
  expect(result.current.chat.error).toBe('模型未在规定时间内响应，请检查连接后重试。');
});

it('stops replaying after repeated eventless EOFs and releases busy once reconciled', async () => {
  vi.useFakeTimers();
  const empty = { session_id: 'a', active: null, waiting: [], paused: false, revision: 1 };
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(sessionHistory('a', 'Question')));
  vi.spyOn(api, 'history').mockResolvedValue(sessionHistory('a', 'Question'));
  vi.spyOn(client, 'queueState').mockResolvedValue(empty);
  vi.spyOn(client, 'submitChat').mockResolvedValue({ session_id: 'a', turn_id: 71, text: 'Question' });
  const replay = vi.spyOn(client, 'replayTurn').mockResolvedValue();
  const { result, unmount } = renderHook(() => useChat());
  try {
    await act(async () => { await result.current.selectSession('a'); });
    await act(async () => { await result.current.send('Question'); });
    expect(result.current.chat.busy).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(2500); });
    expect(replay).toHaveBeenCalledTimes(3);
    expect(result.current.chat.busy).toBe(false);
  } finally {
    unmount();
    vi.useRealTimers();
  }
});

it('resets the stall counter whenever a replay makes sequence progress', async () => {
  vi.useFakeTimers();
  const empty = { session_id: 'a', active: null, waiting: [], paused: false, revision: 1 };
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(sessionHistory('a', 'Question')));
  vi.spyOn(api, 'history').mockResolvedValue(sessionHistory('a', 'Question'));
  vi.spyOn(client, 'queueState').mockResolvedValue(empty);
  vi.spyOn(client, 'submitChat').mockResolvedValue({ session_id: 'a', turn_id: 72, text: 'Question' });
  const replay = vi.spyOn(client, 'replayTurn').mockImplementation(async (turnId, _after, emit) => {
    if (replay.mock.calls.length === 1) {
      emit({ type: 'start', seq: 1, turn_id: turnId, session_id: 'a' });
    } else if (replay.mock.calls.length === 4) {
      emit({ type: 'content_delta', seq: 2, turn_id: turnId, session_id: 'a', text: 'ok' });
    } else if (replay.mock.calls.length === 7) {
      emit({ type: 'done', seq: 3, turn_id: turnId, session_id: 'a', text: 'ok' });
    }
  });
  const { result, unmount } = renderHook(() => useChat());
  try {
    await act(async () => { await result.current.selectSession('a'); });
    await act(async () => { await result.current.send('Question'); });
    for (let i = 0; i < 7; i += 1) {
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    }
    expect(replay).toHaveBeenCalledTimes(7);
    expect(result.current.chat.busy).toBe(false);
  } finally {
    unmount();
    vi.useRealTimers();
  }
});

it('clears stopping when another busy turn becomes active in a newly selected session', async () => {
  const a = { turn_id: 11, session_id: 'a', text: 'Question A' };
  const b = { turn_id: 22, session_id: 'b', text: 'Question B' };
  const turns: Record<string, typeof a> = { a, b };
  let selected = 'a';
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'switchSession').mockImplementation(async id => {
    selected = id;
    return switchResponse(sessionHistory(id, turns[id].text));
  });
  vi.spyOn(api, 'history').mockImplementation(async id => sessionHistory(id, turns[id].text));
  vi.spyOn(client, 'queueState').mockImplementation(async () => ({
    session_id: selected, active: turns[selected], waiting: [], paused: false, revision: 1,
  }));
  const gates: Array<() => void> = [];
  vi.spyOn(client, 'replayTurn').mockImplementation(async (turnId, _after, emit) => {
    const finished = deferred<void>();
    gates.push(() => finished.resolve());
    emit({ type: 'start', seq: 1, turn_id: turnId, session_id: turnId === 11 ? 'a' : 'b' });
    await finished.promise;
  });
  const cancel = vi.spyOn(api, 'cancelTurn').mockResolvedValue({ cancelled: true, turn_id: 11, active_turn_id: 11 });
  const { result, unmount } = renderHook(() => useChat());
  try {
    await act(async () => { await result.current.selectSession('a'); });
    await waitFor(() => expect(result.current.chat.turnId).toBe(11));
    await act(async () => { await result.current.stop(); });
    expect(cancel).toHaveBeenCalledWith(11);
    expect(result.current.stopping).toBe(true);
    await act(async () => { await result.current.selectSession('b'); });
    await waitFor(() => expect(result.current.chat.turnId).toBe(22));
    expect(result.current.chat.busy).toBe(true);
    expect(result.current.stopping).toBe(false);
  } finally {
    unmount();
    gates.forEach(finish => finish());
  }
});

const HEALTH_OK = {
  status: 'ok', version: 'test', provider: 'test', model: 'test', busy: false,
  active_turn_id: null, attachment_policy: testAttachmentPolicy, static_ready: true,
};

function sessionRow(id: string, overrides: Partial<SessionInfo> = {}): SessionInfo {
  return { id, title: id, messages: 1, started_at: '', updated_at: '', current: false, ...overrides };
}

it('surfaces the sessions list failure and clears it when refresh succeeds', async () => {
  vi.spyOn(api, 'health').mockRejectedValue(new Error('probe unavailable'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  const list = vi.spyOn(api, 'listSessions')
    .mockRejectedValueOnce(new client.NetworkError('offline'))
    .mockResolvedValue({ items: [] });
  const { result, unmount } = renderHook(() => useChat());
  await act(async () => {});
  expect(result.current.sessionsLoading).toBe(false);
  expect(result.current.sessionsError).toBeTruthy();
  await act(async () => { await result.current.refreshSessions(); });
  expect(list).toHaveBeenCalledTimes(2);
  expect(result.current.sessionsError).toBeNull();
  unmount();
});

it('appends the next sessions page and tracks has_more', async () => {
  vi.spyOn(api, 'health').mockResolvedValue(HEALTH_OK);
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions')
    .mockResolvedValueOnce({ items: [sessionRow('s1')], has_more: true })
    .mockResolvedValueOnce({ items: [sessionRow('s2')], has_more: false });
  const { result, unmount } = renderHook(() => useChat());
  await waitFor(() => expect(result.current.sessions.map(row => row.id)).toEqual(['s1']));
  expect(result.current.sessionsHasMore).toBe(true);
  await act(async () => { await result.current.loadMoreSessions(); });
  expect(result.current.sessions.map(row => row.id)).toEqual(['s1', 's2']);
  expect(result.current.sessionsHasMore).toBe(false);
  expect(api.listSessions).toHaveBeenNthCalledWith(2, 1, 100);
  unmount();
});

it('keeps the load-more error inline and retries the same page', async () => {
  vi.spyOn(api, 'health').mockResolvedValue(HEALTH_OK);
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions')
    .mockResolvedValueOnce({ items: [sessionRow('s1')], has_more: true })
    .mockRejectedValueOnce(new client.NetworkError('offline'))
    .mockResolvedValue({ items: [sessionRow('s2')], has_more: false });
  const { result, unmount } = renderHook(() => useChat());
  await waitFor(() => expect(result.current.sessions).toHaveLength(1));
  await act(async () => { await result.current.loadMoreSessions(); });
  expect(result.current.loadMoreError).toBeTruthy();
  await act(async () => { await result.current.loadMoreSessions(); });
  expect(result.current.loadMoreError).toBeNull();
  expect(result.current.sessions.map(row => row.id)).toEqual(['s1', 's2']);
  unmount();
});

it('records the resume failure and rethrows so the queued strip can show it', async () => {
  vi.spyOn(api, 'health').mockResolvedValue(HEALTH_OK);
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(client, 'queueState').mockResolvedValue({
    session_id: null, active: null, waiting: [], paused: false, revision: 1,
  });
  vi.spyOn(client, 'resumeQueuedTurns').mockRejectedValue(new Error('offline'));
  const { result, unmount } = renderHook(() => useChat());
  await act(async () => {});
  await act(async () => {
    await expect(result.current.resumeQueued()).rejects.toThrow('offline');
  });
  expect(result.current.chat.error).toBeTruthy();
  unmount();
});

it('rolls back the optimistic pin and restores the sorted order when the pin request fails', async () => {
  vi.spyOn(api, 'health').mockResolvedValue(HEALTH_OK);
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  const newer = sessionRow('newer', {
    updated_at: '2026-12-02T00:00:00+00:00',
    last_message_at: '2026-12-02T00:00:00+00:00',
  });
  const older = sessionRow('older', {
    updated_at: '2026-12-01T00:00:00+00:00',
    last_message_at: '2026-12-01T00:00:00+00:00',
  });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [newer, older] });
  vi.spyOn(api, 'pinSession').mockRejectedValue(new Error('offline'));
  const { result, unmount } = renderHook(() => useChat());
  await waitFor(() => expect(result.current.sessions.map(item => item.id)).toEqual(['newer', 'older']));
  await act(async () => { await result.current.pinSession(older); });
  expect(result.current.sessions.map(item => item.id)).toEqual(['newer', 'older']);
  expect(result.current.sessions[1].pinned_at ?? '').toBe('');
  expect(result.current.chat.error).toBeTruthy();
  unmount();
});

it('restores the removed row when the archive request fails', async () => {
  vi.spyOn(api, 'health').mockResolvedValue(HEALTH_OK);
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  const row = sessionRow('archive-me');
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [row] });
  vi.spyOn(api, 'archiveSession').mockRejectedValue(new Error('offline'));
  const { result, unmount } = renderHook(() => useChat());
  await waitFor(() => expect(result.current.sessions).toHaveLength(1));
  await act(async () => { await result.current.archiveSession(row); });
  expect(result.current.sessions.map(item => item.id)).toEqual(['archive-me']);
  expect(result.current.chat.error).toBeTruthy();
  unmount();
});

it('rolls back an optimistically removed queued item when both remove and queue sync fail offline', async () => {
  vi.spyOn(api, 'health').mockResolvedValue(HEALTH_OK);
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(sessionHistory('a')));
  const waitingItem = { turn_id: 61, session_id: 'a', text: 'Stay queued' };
  const queue = vi.spyOn(client, 'queueState').mockResolvedValue({
    session_id: 'a', active: null, waiting: [waitingItem], paused: true, revision: 1,
  });
  vi.spyOn(client, 'removeQueuedTurn').mockRejectedValue(new client.NetworkError('offline'));

  const { result, unmount } = renderHook(() => useChat());
  await act(async () => { await result.current.selectSession('a'); });
  await waitFor(() => expect(result.current.queued.map(item => item.turnId)).toEqual([61]));

  queue.mockRejectedValue(new client.NetworkError('offline'));
  await act(async () => {
    await expect(result.current.removeQueued(61)).rejects.toBeInstanceOf(client.NetworkError);
  });
  expect(result.current.queued.map(item => item.turnId)).toEqual([61]);
  unmount();
});

it('does not clear or sever SSE when archiving a busy current session fails', async () => {
  vi.spyOn(api, 'health').mockResolvedValue(HEALTH_OK);
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  const row = sessionRow('busy-chat', { current: true });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [row] });
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(sessionHistory('busy-chat', 'Hi')));
  const turn = { turn_id: 88, session_id: 'busy-chat', text: 'Hi' };
  const queue = vi.spyOn(client, 'queueState').mockResolvedValue({
    session_id: 'busy-chat', active: turn, waiting: [], paused: false, revision: 1,
  });
  let emitStream!: (event: StreamEvent) => void;
  let endStream!: () => void;
  let aborted = false;
  vi.spyOn(client, 'replayTurn').mockImplementation(async (_id, _after, emit, signal) => {
    emitStream = emit;
    signal?.addEventListener('abort', () => { aborted = true; });
    emit({ type: 'start', seq: 1, turn_id: 88, session_id: 'busy-chat' });
    await new Promise<void>(resolve => { endStream = resolve; });
  });
  let rejectArchive!: (err: unknown) => void;
  vi.spyOn(api, 'archiveSession').mockImplementation(() => new Promise((_res, rej) => {
    rejectArchive = rej;
  }));
  vi.spyOn(api, 'history').mockResolvedValue(sessionHistory('busy-chat', 'Hi'));

  const { result, unmount } = renderHook(() => useChat());
  await act(async () => { await result.current.selectSession('busy-chat'); });
  await waitFor(() => expect(result.current.chat.busy).toBe(true));

  let archivePromise!: Promise<void>;
  act(() => { archivePromise = result.current.archiveSession(row); });
  // 请求在途期间不得提前清屏，SSE 流仍绑定原会话且不被中断。
  expect(result.current.chat.sessionId).toBe('busy-chat');
  expect(aborted).toBe(false);
  act(() => {
    emitStream({ type: 'content_delta', seq: 2, turn_id: 88, session_id: 'busy-chat', text: 'still streaming' });
  });

  await act(async () => {
    rejectArchive(new client.ApiError('Session is generating.', 'session_generating', 409));
    await archivePromise;
  });
  expect(aborted).toBe(false);
  expect(result.current.chat.sessionId).toBe('busy-chat');
  expect(result.current.chat.busy).toBe(true);
  expect(result.current.chat.error).toBe('Session is generating or has queued tasks; try again later.');

  queue.mockResolvedValue({
    session_id: 'busy-chat', active: null, waiting: [], paused: false, revision: 2,
  });
  await act(async () => {
    emitStream({ type: 'done', seq: 3, turn_id: 88, session_id: 'busy-chat', text: 'still streaming' });
    endStream();
  });
  await waitFor(() => expect(result.current.chat.busy).toBe(false));
  unmount();
});

it('reconciles queue and history when rolling back an idle current-session archive failure', async () => {
  vi.spyOn(api, 'health').mockResolvedValue(HEALTH_OK);
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  const row = sessionRow('idle-chat', { current: true });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [row] });
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(sessionHistory('idle-chat', 'Original')));
  const queue = vi.spyOn(client, 'queueState').mockResolvedValue({
    session_id: 'idle-chat', active: null, waiting: [], paused: false, revision: 1,
  });
  const history = vi.spyOn(api, 'history').mockResolvedValue(sessionHistory('idle-chat', 'Reconciled'));
  vi.spyOn(api, 'archiveSession').mockRejectedValue(new client.ApiError('Busy elsewhere', 'session_generating', 409));

  const { result, unmount } = renderHook(() => useChat());
  await act(async () => { await result.current.selectSession('idle-chat'); });
  queue.mockClear();
  history.mockClear();

  await act(async () => { await result.current.archiveSession(row); });
  await waitFor(() => expect(queue).toHaveBeenCalled());
  await waitFor(() => expect(result.current.chat.sessionId).toBe('idle-chat'));
  await waitFor(() => expect(history).toHaveBeenCalledWith('idle-chat'));
  unmount();
});

it('retries the last turn through retryTurn while preserving the user bubble, attachments, and inserted message', async () => {
  const attachments = [{ id: 'f1', name: 'doc.txt', size: 10, media_type: 'text/plain' }];
  const initialHistory: HistoryResponse = {
    session_id: 's-retry',
    title: 'Retry',
    has_earlier: false,
    summary: null,
    current: true,
    items: [
      {
        id: 'u1', role: 'user', content: 'original question', at: '2026-12-20T01:00:00Z',
        attachments, reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
      },
      {
        id: 'u1-ins', role: 'user', content: 'follow-up insert', at: '2026-12-20T01:00:01Z',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
      },
      {
        id: 'a1-v1', role: 'assistant', content: 'old reply', at: '2026-12-20T01:00:02Z',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        turn_root: 'u1', attempt_id: 'a1-v1', attempt_index: 1, attempt_active_index: 1,
        attempt_count: 1, attempt_ids: ['a1-v1'],
      },
    ],
  };
  const finalHistory: HistoryResponse = {
    ...initialHistory,
    items: [
      initialHistory.items[0],
      initialHistory.items[1],
      {
        id: 'a1-v2', role: 'assistant', content: 'new reply', at: '2026-12-20T01:00:10Z',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        turn_root: 'u1', attempt_id: 'a1-v2', attempt_index: 2, attempt_active_index: 2,
        attempt_count: 2, attempt_ids: ['a1-v1', 'a1-v2'],
      },
    ],
  };
  vi.spyOn(api, 'health').mockResolvedValue(HEALTH_OK);
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(initialHistory));
  vi.spyOn(api, 'history').mockResolvedValue(finalHistory);
  const submitSpy = vi.spyOn(client, 'submitChat');
  const retrySpy = vi.spyOn(client, 'retryTurn').mockResolvedValue({
    session_id: 's-retry',
    turn_id: 99,
    text: 'original question',
    message_id: 'u1',
    retry_turn_root: 'u1',
  });
  const queue = vi.spyOn(client, 'queueState').mockResolvedValue({
    session_id: 's-retry', active: null, waiting: [], paused: false, revision: 1,
  });
  const finish = deferred<void>();
  vi.spyOn(client, 'replayTurn').mockImplementation(async (turnId, _after, emit) => {
    emit({ type: 'start', seq: 1, turn_id: turnId, session_id: 's-retry' });
    await finish.promise;
    emit({ type: 'done', seq: 2, turn_id: turnId, session_id: 's-retry', text: 'new reply' });
  });

  const { result, unmount } = renderHook(() => useChat());
  await act(async () => { await result.current.selectSession('s-retry'); });
  const originalUser = result.current.chat.messages[0];
  const originalInsert = result.current.chat.messages[1];

  queue.mockResolvedValue({
    session_id: 's-retry',
    active: { session_id: 's-retry', turn_id: 99, text: 'original question', message_id: 'u1', retry_turn_root: 'u1' },
    waiting: [],
    paused: false,
    revision: 2,
  });

  await act(async () => {
    const ok = await result.current.retryLastTurn('s-retry', 'u1-ins');
    expect(ok).toBe(true);
  });

  expect(retrySpy).toHaveBeenCalledWith('s-retry', 'u1-ins');
  expect(submitSpy).not.toHaveBeenCalled();
  expect(result.current.chat.busy).toBe(true);
  expect(result.current.chat.messages[0]).toBe(originalUser);
  expect(result.current.chat.messages[0]).toMatchObject({ attachments });
  expect(result.current.chat.messages[1]).toBe(originalInsert);
  expect(result.current.chat.messages[2]).toMatchObject({ role: 'assistant', streaming: true, segments: [] });

  queue.mockResolvedValue({ session_id: 's-retry', active: null, waiting: [], paused: false, revision: 3 });
  await act(async () => { finish.resolve(); });
  await waitFor(() => expect(result.current.chat.busy).toBe(false));
  expect(result.current.chat.messages[2]).toMatchObject({
    id: 'a1-v2',
    attempt: { turnRoot: 'u1', index: 2, activeIndex: 2, total: 2 },
  });
  unmount();
});

it('switches latest attempt via selectTurnAttempt, updates history_version cache, and refreshes context usage', async () => {
  const initial: HistoryResponse = {
    session_id: 's-att',
    title: 'Attempts',
    has_earlier: false,
    summary: null,
    current: true,
    history_version: 'v1',
    items: [
      {
        id: 'u1', role: 'user', content: 'q1', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
      },
      {
        id: 'a1-v2', role: 'assistant', content: 'answer v2', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        turn_root: 'u1', attempt_id: 'a1-v2', attempt_index: 2, attempt_active_index: 2,
        attempt_count: 2, attempt_ids: ['a1-v1', 'a1-v2'],
      },
    ],
  };
  const usageSpy = vi.spyOn(api, 'contextUsage').mockResolvedValue({
    session_id: 's-att', used: 100, limit: 1000, compact_threshold: 800,
  });
  vi.spyOn(api, 'health').mockResolvedValue(HEALTH_OK);
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  const swSpy = vi.spyOn(api, 'switchSession')
    .mockResolvedValueOnce(switchResponse(initial, 'v1'))
    .mockResolvedValueOnce(switchResponse(sessionHistory('other'), 'o1'))
    .mockResolvedValueOnce({ session_id: 's-att', title: 'Attempts', history_version: 'v2', history: null });
  vi.spyOn(client, 'queueState').mockResolvedValue({
    session_id: 's-att', active: null, waiting: [], paused: false, revision: 1,
  });
  const pendingSelect = deferred<Awaited<ReturnType<typeof api.selectTurnAttempt>>>();
  const selectSpy = vi.spyOn(api, 'selectTurnAttempt').mockReturnValue(pendingSelect.promise);

  const { result, unmount } = renderHook(() => useChat());
  await act(async () => { await result.current.selectSession('s-att'); });
  await waitFor(() => expect(usageSpy).toHaveBeenCalled());
  const usageCallsBefore = usageSpy.mock.calls.length;

  let switchPromise!: Promise<boolean>;
  act(() => {
    switchPromise = result.current.switchTurnAttempt('s-att', 'u1', 'a1-v1', 'select');
  });
  expect(result.current.switchingAttempt).toEqual({ turnRoot: 'u1', targetId: 'a1-v1' });
  expect(selectSpy).toHaveBeenCalledWith('s-att', 'u1', 'a1-v1');

  await act(async () => {
    pendingSelect.resolve({
      session_id: 's-att',
      turn_root: 'u1',
      attempt_id: 'a1-v1',
      attempt_index: 1,
      attempt_active_index: 1,
      attempt_count: 2,
      attempt_ids: ['a1-v1', 'a1-v2'],
      history_version: 'v2',
      items: [{
        id: 'a1-v1', role: 'assistant', content: 'answer v1', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
      }],
    });
    expect(await switchPromise).toBe(true);
  });

  expect(result.current.switchingAttempt).toBeNull();
  expect(result.current.chat.messages[1]).toMatchObject({
    id: 'a1-v1',
    segments: [{ kind: 'text', content: 'answer v1' }],
    attempt: { turnRoot: 'u1', attemptId: 'a1-v1', index: 1, activeIndex: 1, total: 2 },
  });
  await waitFor(() => expect(usageSpy.mock.calls.length).toBeGreaterThan(usageCallsBefore));

  await act(async () => { await result.current.selectSession('other'); });
  await act(async () => { await result.current.selectSession('s-att'); });
  expect(swSpy).toHaveBeenLastCalledWith('s-att', 'v2');
  unmount();
});

it('previews historical attempts read-only, recovers from failures, and discards stale rapid clicks', async () => {
  const initial: HistoryResponse = {
    session_id: 's-prev',
    title: 'Preview',
    has_earlier: false,
    summary: null,
    current: true,
    history_version: 'v1',
    items: [
      {
        id: 'u1', role: 'user', content: 'old q', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
      },
      {
        id: 'a1-v3', role: 'assistant', content: 'old v3', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        turn_root: 'u1', attempt_id: 'a1-v3', attempt_index: 3, attempt_active_index: 3,
        attempt_count: 3, attempt_ids: ['a1-v1', 'a1-v2', 'a1-v3'],
      },
      {
        id: 'u2', role: 'user', content: 'latest q', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
      },
      {
        id: 'a2', role: 'assistant', content: 'latest a', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
      },
    ],
  };
  const usageSpy = vi.spyOn(api, 'contextUsage').mockResolvedValue({
    session_id: 's-prev', used: 100, limit: 1000, compact_threshold: 800,
  });
  vi.spyOn(api, 'health').mockResolvedValue(HEALTH_OK);
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(initial, 'v1'));
  vi.spyOn(client, 'queueState').mockResolvedValue({
    session_id: 's-prev', active: null, waiting: [], paused: false, revision: 1,
  });

  const slowV2 = deferred<Awaited<ReturnType<typeof api.readTurnAttempt>>>();
  const fastV1 = deferred<Awaited<ReturnType<typeof api.readTurnAttempt>>>();
  const readSpy = vi.spyOn(api, 'readTurnAttempt')
    .mockRejectedValueOnce(new client.NetworkError('offline'))
    .mockReturnValueOnce(slowV2.promise)
    .mockReturnValueOnce(fastV1.promise);

  const { result, unmount } = renderHook(() => useChat());
  await act(async () => { await result.current.selectSession('s-prev'); });
  await waitFor(() => expect(usageSpy).toHaveBeenCalled());
  const usageBefore = usageSpy.mock.calls.length;

  await act(async () => {
    expect(await result.current.switchTurnAttempt('s-prev', 'u1', 'a1-v2', 'preview', false)).toBe(false);
  });
  expect(result.current.attemptErrors.u1).toBeTruthy();
  expect(result.current.chat.messages[1]).toMatchObject({ id: 'a1-v3' });

  let reqV2!: Promise<boolean>;
  let reqV1!: Promise<boolean>;
  act(() => {
    reqV2 = result.current.switchTurnAttempt('s-prev', 'u1', 'a1-v2', 'preview', false);
  });
  expect(result.current.attemptErrors.u1).toBeUndefined();
  expect(result.current.switchingAttempt).toEqual({ turnRoot: 'u1', targetId: 'a1-v2' });

  act(() => {
    reqV1 = result.current.switchTurnAttempt('s-prev', 'u1', 'a1-v1', 'preview', false);
  });
  expect(result.current.switchingAttempt).toEqual({ turnRoot: 'u1', targetId: 'a1-v1' });
  const firstSignal = readSpy.mock.calls[1]?.[4];
  expect(firstSignal?.aborted).toBe(true);

  await act(async () => {
    fastV1.resolve({
      session_id: 's-prev', turn_root: 'u1', attempt_id: 'a1-v1',
      attempt_index: 1, attempt_active_index: 3, attempt_count: 3,
      attempt_ids: ['a1-v1', 'a1-v2', 'a1-v3'],
      items: [{
        id: 'a1-v1', role: 'assistant', content: 'old v1', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
      }],
    });
    expect(await reqV1).toBe(true);
  });

  await act(async () => {
    slowV2.resolve({
      session_id: 's-prev', turn_root: 'u1', attempt_id: 'a1-v2',
      attempt_index: 2, attempt_active_index: 3, attempt_count: 3,
      attempt_ids: ['a1-v1', 'a1-v2', 'a1-v3'],
      items: [{
        id: 'a1-v2', role: 'assistant', content: 'stale v2', at: '',
        reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
      }],
    });
    expect(await reqV2).toBe(false);
  });

  expect(result.current.chat.messages[1]).toMatchObject({
    id: 'a1-v1',
    segments: [{ kind: 'text', content: 'old v1' }],
    attempt: { turnRoot: 'u1', attemptId: 'a1-v1', index: 1, activeIndex: 3, total: 3 },
  });
  expect(usageSpy.mock.calls.length).toBe(usageBefore);
  unmount();
});

it('keeps streamed retry output when syncQueue observes the turn before retryTurn returns', async () => {
  vi.useFakeTimers();
  try {
    const sessionId = 's-retry-stream';
    const initial: HistoryResponse = {
      session_id: sessionId, title: 'Retry stream', has_earlier: false, summary: null, current: true,
      items: [
        { id: 'u1', role: 'user', content: 'question', at: '', reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
        {
          id: 'a1-v1', role: 'assistant', content: 'old reply', at: '', reasoning: null,
          tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        },
      ],
    };
    vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
    vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
    vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
    vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(initial));
    vi.spyOn(api, 'history').mockResolvedValue(initial);
    const empty = { session_id: sessionId, active: null, waiting: [], paused: false, revision: 1 };
    const queue = vi.spyOn(client, 'queueState').mockResolvedValue(empty);
    const receipt = deferred<Awaited<ReturnType<typeof client.retryTurn>>>();
    const retrySpy = vi.spyOn(client, 'retryTurn').mockReturnValue(receipt.promise);
    const finish = deferred<void>();
    vi.spyOn(client, 'replayTurn').mockImplementation(async (turnId, _after, emit) => {
      emit({ type: 'start', seq: 1, turn_id: turnId, session_id: sessionId });
      emit({ type: 'content_delta', seq: 2, turn_id: turnId, session_id: sessionId, text: 'partial from stream' });
      await finish.promise;
      emit({ type: 'done', seq: 3, turn_id: turnId, session_id: sessionId, text: 'partial from stream' });
    });
    const { result, unmount } = renderHook(() => useChat());
    await act(async () => { await result.current.selectSession(sessionId); });
    queue.mockResolvedValue({
      ...empty,
      revision: 2,
      active: { session_id: sessionId, turn_id: 99, text: 'question', message_id: 'u1', retry_turn_root: 'u1' },
    });
    let retried!: Promise<boolean>;
    act(() => { retried = result.current.retryLastTurn(sessionId, 'u1'); });
    await act(async () => { await Promise.resolve(); });
    expect(retrySpy).toHaveBeenCalledWith(sessionId, 'u1');
    await act(async () => {
      window.dispatchEvent(new Event('focus'));
      await vi.advanceTimersByTimeAsync(20);
    });
    expect(JSON.stringify(result.current.chat.messages)).toContain('partial from stream');
    await act(async () => {
      receipt.resolve({ session_id: sessionId, turn_id: 99, text: 'question', message_id: 'u1', retry_turn_root: 'u1' });
      await retried;
    });
    expect(result.current.chat.busy).toBe(true);
    expect(result.current.chat.messages.at(-1)).toMatchObject({
      id: 'retry-99',
      role: 'assistant',
      streaming: true,
      segments: [expect.objectContaining({ kind: 'text', content: 'partial from stream' })],
    });
    queue.mockResolvedValue({ ...empty, revision: 3 });
    await act(async () => {
      finish.resolve();
      await vi.advanceTimersByTimeAsync(20);
    });
    unmount();
  } finally {
    vi.useRealTimers();
  }
});

it('does not revert a retry that finished before retryTurn resolved back to an empty busy placeholder', async () => {
  vi.useFakeTimers();
  try {
    const sessionId = 's-retry-fast';
    const initial: HistoryResponse = {
      session_id: sessionId, title: 'Retry fast', has_earlier: false, summary: null, current: true,
      items: [
        { id: 'u1', role: 'user', content: 'question', at: '', reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
        {
          id: 'a1-v1', role: 'assistant', content: 'old reply', at: '', reasoning: null,
          tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        },
      ],
    };
    const finalHistory: HistoryResponse = {
      ...initial,
      items: [
        initial.items[0],
        {
          id: 'a1-v2', role: 'assistant', content: 'finished reply', at: '', reasoning: null,
          tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
          turn_root: 'u1', attempt_id: 'a1-v2', attempt_index: 2, attempt_active_index: 2,
          attempt_count: 2, attempt_ids: ['a1-v1', 'a1-v2'],
        },
      ],
    };
    vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
    vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
    vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
    vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(initial));
    vi.spyOn(api, 'history').mockResolvedValue(finalHistory);
    const empty = { session_id: sessionId, active: null, waiting: [], paused: false, revision: 1 };
    const queue = vi.spyOn(client, 'queueState').mockResolvedValue(empty);
    const receipt = deferred<Awaited<ReturnType<typeof client.retryTurn>>>();
    const retrySpy = vi.spyOn(client, 'retryTurn').mockReturnValue(receipt.promise);
    vi.spyOn(client, 'replayTurn').mockImplementation(async (turnId, _after, emit) => {
      queue.mockResolvedValue({ ...empty, revision: 3 });
      emit({ type: 'start', seq: 1, turn_id: turnId, session_id: sessionId });
      emit({ type: 'done', seq: 2, turn_id: turnId, session_id: sessionId, text: 'finished reply' });
    });
    const { result, unmount } = renderHook(() => useChat());
    await act(async () => { await result.current.selectSession(sessionId); });
    queue.mockResolvedValue({
      ...empty,
      revision: 2,
      active: { session_id: sessionId, turn_id: 99, text: 'question', message_id: 'u1', retry_turn_root: 'u1' },
    });
    let retried!: Promise<boolean>;
    act(() => { retried = result.current.retryLastTurn(sessionId, 'u1'); });
    await act(async () => { await Promise.resolve(); });
    expect(retrySpy).toHaveBeenCalledWith(sessionId, 'u1');
    await act(async () => {
      window.dispatchEvent(new Event('focus'));
      await vi.advanceTimersByTimeAsync(30);
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(result.current.chat.busy).toBe(false);
    expect(JSON.stringify(result.current.chat.messages)).toContain('finished reply');
    await act(async () => {
      receipt.resolve({ session_id: sessionId, turn_id: 99, text: 'question', message_id: 'u1', retry_turn_root: 'u1' });
      await retried;
    });
    expect(result.current.chat.busy).toBe(false);
    expect(result.current.chat.messages.some(message => message.id === 'retry-99')).toBe(false);
    expect(JSON.stringify(result.current.chat.messages)).toContain('finished reply');
    unmount();
  } finally {
    vi.useRealTimers();
  }
});

it('applies queue_revision from a selected attempt so the next poll does not reload over it', async () => {
  const sessionId = 's-select-rev';
  const initial: HistoryResponse = {
    session_id: sessionId, title: 'Select revision', has_earlier: false, summary: null, current: true,
    history_version: 'v1',
    items: [
      { id: 'u1', role: 'user', content: 'q1', at: '', reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
      {
        id: 'a1-v2', role: 'assistant', content: 'answer v2', at: '', reasoning: null,
        tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        turn_root: 'u1', attempt_id: 'a1-v2', attempt_index: 2, attempt_active_index: 2,
        attempt_count: 2, attempt_ids: ['a1-v1', 'a1-v2'],
      },
    ],
  };
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'switchSession').mockResolvedValue(switchResponse(initial, 'v1'));
  const historySpy = vi.spyOn(api, 'history').mockResolvedValue(initial);
  const empty = { session_id: sessionId, active: null, waiting: [], paused: false, revision: 1 };
  const queue = vi.spyOn(client, 'queueState').mockResolvedValue(empty);
  vi.spyOn(api, 'contextUsage').mockResolvedValue({ session_id: sessionId, used: 1, limit: 10, compact_threshold: 8 });
  vi.spyOn(api, 'selectTurnAttempt').mockResolvedValue({
    session_id: sessionId, turn_root: 'u1', attempt_id: 'a1-v1', attempt_index: 1, attempt_active_index: 1,
    attempt_count: 2, attempt_ids: ['a1-v1', 'a1-v2'], history_version: 'v2', queue_revision: 7,
    items: [{
      id: 'a1-v1', role: 'assistant', content: 'answer v1', at: '', reasoning: null,
      tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
    }],
  });
  const { result, unmount } = renderHook(() => useChat());
  await act(async () => { await result.current.selectSession(sessionId); });
  await act(async () => { await Promise.resolve(); });
  await act(async () => {
    expect(await result.current.switchTurnAttempt(sessionId, 'u1', 'a1-v1', 'select')).toBe(true);
  });
  expect(result.current.chat.messages[1]).toMatchObject({ id: 'a1-v1' });
  queue.mockResolvedValue({ ...empty, revision: 7 });
  historySpy.mockClear();
  await act(async () => { window.dispatchEvent(new Event('focus')); });
  expect(historySpy).not.toHaveBeenCalled();
  expect(result.current.chat.messages[1]).toMatchObject({ id: 'a1-v1' });
  unmount();
});

it('invalidates the session cache when selecting an attempt while another turn is previewed', async () => {
  const sessionId = 's-cache-preview';
  const initial: HistoryResponse = {
    session_id: sessionId, title: 'Cache preview', has_earlier: false, summary: null, current: true,
    history_version: 'v1',
    items: [
      { id: 'u1', role: 'user', content: 'q1', at: '', reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
      {
        id: 'a1-v2', role: 'assistant', content: 'answer 1 v2', at: '', reasoning: null,
        tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        turn_root: 'u1', attempt_id: 'a1-v2', attempt_index: 2, attempt_active_index: 2,
        attempt_count: 2, attempt_ids: ['a1-v1', 'a1-v2'],
      },
      { id: 'u2', role: 'user', content: 'q2', at: '', reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
      {
        id: 'a2-v2', role: 'assistant', content: 'answer 2 v2', at: '', reasoning: null,
        tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
        turn_root: 'u2', attempt_id: 'a2-v2', attempt_index: 2, attempt_active_index: 2,
        attempt_count: 2, attempt_ids: ['a2-v1', 'a2-v2'],
      },
    ],
  };
  vi.spyOn(api, 'health').mockRejectedValue(new Error('unused'));
  vi.spyOn(api, 'commands').mockResolvedValue({ items: [] });
  vi.spyOn(api, 'listSessions').mockResolvedValue({ items: [] });
  const switchSpy = vi.spyOn(api, 'switchSession')
    .mockResolvedValueOnce(switchResponse(initial, 'v1'))
    .mockResolvedValueOnce(switchResponse(sessionHistory('other'), 'o1'))
    .mockResolvedValueOnce(switchResponse(initial, 'v3'));
  vi.spyOn(api, 'history').mockResolvedValue(initial);
  vi.spyOn(client, 'queueState').mockResolvedValue({
    session_id: sessionId, active: null, waiting: [], paused: false, revision: 1,
  });
  vi.spyOn(api, 'readTurnAttempt').mockResolvedValue({
    session_id: sessionId, turn_root: 'u1', attempt_id: 'a1-v1', attempt_index: 1, attempt_active_index: 2,
    attempt_count: 2, attempt_ids: ['a1-v1', 'a1-v2'],
    items: [{
      id: 'a1-v1', role: 'assistant', content: 'answer 1 v1', at: '', reasoning: null,
      tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
    }],
  });
  vi.spyOn(api, 'selectTurnAttempt').mockResolvedValue({
    session_id: sessionId, turn_root: 'u2', attempt_id: 'a2-v1', attempt_index: 1, attempt_active_index: 1,
    attempt_count: 2, attempt_ids: ['a2-v1', 'a2-v2'], history_version: 'v2',
    items: [{
      id: 'a2-v1', role: 'assistant', content: 'answer 2 v1', at: '', reasoning: null,
      tool_calls: [], tool_name: null, tool_ok: null, interrupted: false,
    }],
  });
  vi.spyOn(api, 'contextUsage').mockResolvedValue({ session_id: sessionId, used: 1, limit: 10, compact_threshold: 8 });
  const { result, unmount } = renderHook(() => useChat());
  await act(async () => { await result.current.selectSession(sessionId); });
  await act(async () => {
    expect(await result.current.switchTurnAttempt(sessionId, 'u1', 'a1-v1', 'preview', false)).toBe(true);
  });
  await act(async () => {
    expect(await result.current.switchTurnAttempt(sessionId, 'u2', 'a2-v1', 'select')).toBe(true);
  });
  expect(result.current.chat.messages[1]).toMatchObject({ id: 'a1-v1' });
  expect(result.current.chat.messages[3]).toMatchObject({ id: 'a2-v1' });
  await act(async () => { await result.current.selectSession('other'); });
  await act(async () => { await result.current.selectSession(sessionId); });
  expect(switchSpy).toHaveBeenLastCalledWith(sessionId);
  expect(result.current.chat.messages[1]).toMatchObject({ id: 'a1-v2' });
  unmount();
});
