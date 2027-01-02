import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import * as api from '../../api/client';
import { useDeliveries } from './useDeliveries';

afterEach(() => { sessionStorage.clear(); vi.restoreAllMocks(); });

it('publishes two identical sends immediately and binds the second request to the newly assigned session', async () => {
  let session: string | null = null;
  let release!: () => void;
  const gate = new Promise<void>(done => { release = done; });
  const submit = vi.spyOn(api, 'submitChat').mockImplementation(async body => {
    await gate;
    return { turn_id: 7, session_id: 'assigned', text: body.message };
  });
  let serial = Promise.resolve();
  const schedule = (task: () => Promise<void>) => serial = serial.then(task);
  const { result } = renderHook(() => useDeliveries(() => session, r => { session = r.session_id; }));
  act(() => {
    void result.current.send(null, 'same text', [], schedule);
    void result.current.send(null, 'same text', [], schedule);
  });
  expect(result.current.items).toHaveLength(2);
  await waitFor(() => expect(submit).toHaveBeenCalledTimes(1));
  await act(async () => { release(); await serial; });
  const requests = submit.mock.calls.map(([body]) => body);
  expect(requests.map(r => r.session_id)).toEqual([null, 'assigned']);
  expect(new Set(requests.map(r => r.submission_id)).size).toBe(2);
  expect(result.current.items).toHaveLength(0);
});

it.each([false, true])('recovers a lost receipt without duplicating a send (accepted=%s)', async acceptedFirst => {
  const receipt = { turn_id: 12, session_id: 'review', text: 'First message' };
  const accepted = vi.fn().mockResolvedValue(undefined);
  const server = new Set<string>();
  let attempts = 0;
  const submit = vi.spyOn(api, 'submitChat').mockImplementation(async body => {
    attempts++;
    if (attempts > 2 || (attempts === 1 && acceptedFirst)) server.add(body.submission_id!);
    if (attempts <= 2) throw new api.NetworkError('Receipt unavailable');
    return receipt;
  });
  const getSession = () => 'review';
  const first = renderHook(() => useDeliveries(getSession, accepted));
  await act(async () => { await first.result.current.send('review', receipt.text, []); });
  expect(first.result.current.items[0].error).toBe('Network error. Check your connection and retry.');
  first.unmount();
  const second = renderHook(() => useDeliveries(getSession, accepted));
  expect(second.result.current.items[0].text).toBe(receipt.text);
  act(() => { window.dispatchEvent(new Event('online')); });
  await waitFor(() => expect(accepted).toHaveBeenCalledTimes(1));
  expect(new Set(submit.mock.calls.map(([body]) => body.submission_id)).size).toBe(1);
  expect(server.size).toBe(1);
  expect(second.result.current.items).toEqual([]);
});

it('keeps a rejected message and attachment available without retrying a validation error automatically', async () => {
  const submit = vi.spyOn(api, 'submitChat').mockRejectedValue(new api.ApiError('Rejected', 'invalid_upload'));
  const { result } = renderHook(() => useDeliveries(() => null, vi.fn()));
  const file = new File(['source'], 'note.txt', { type: 'text/plain' });
  await act(async () => { await result.current.send(null, 'With file', [file]); });
  expect(submit).toHaveBeenCalledTimes(1);
  expect(result.current.items[0].files).toEqual([file]);
  expect(result.current.items[0].reconnect).toBe(false);
  await act(async () => { await result.current.retry(result.current.items[0]); });
  expect(submit.mock.calls[0]).toEqual(submit.mock.calls[1]);
});

it('submits earlier failed deliveries together with a new send in one batch in the same session', async () => {
  vi.useFakeTimers();
  try {
    let session: string | null = 's-1';
    let offline = true;
    const batches: { sessionId: string | null; items: { message: string; submission_id: string }[] }[] = [];
    vi.spyOn(api, 'submitChat').mockImplementation(async body => {
      if (body.message === 'bad upload') throw new api.ApiError('Rejected', 'invalid_upload');
      if (offline) throw new api.NetworkError('Offline');
      return { turn_id: 1, session_id: body.session_id ?? 's-1', text: body.message, submission_id: body.submission_id };
    });
    vi.spyOn(api, 'submitChatBatch').mockImplementation(async (sid, items) => {
      if (offline) throw new api.NetworkError('Offline');
      batches.push({
        sessionId: sid,
        items: items.map(entry => ({ message: entry.message, submission_id: entry.submission_id })),
      });
      const resolved = sid ?? 's-1';
      const receipts = items.map((entry, index) => ({
        turn_id: 10 + index,
        session_id: resolved,
        text: entry.message,
        submission_id: entry.submission_id,
        status: 'started',
      }));
      const active = {
        ...receipts[0],
        merged: receipts.slice(1).map(r => ({ turn_id: r.turn_id, text: r.text, submission_id: r.submission_id })),
      };
      return { status: 'started', session_id: resolved, active, receipts };
    });
    const accepted = vi.fn().mockResolvedValue(undefined);
    const { result } = renderHook(() => useDeliveries(() => session, accepted));

    const failSend = async (sid: string, text: string) => {
      const task = result.current.send(sid, text, []);
      await vi.runAllTimersAsync();
      await task;
    };
    await act(async () => {
      await failSend('s-1', 'bad upload');
      await failSend('s-1', 'first failed');
      await failSend('s-1', 'second failed');
      session = 's-2';
      await failSend('s-2', 'other session');
      session = 's-1';
    });

    const firstId = result.current.items.find(item => item.text === 'first failed')?.id;
    const secondId = result.current.items.find(item => item.text === 'second failed')?.id;
    expect(firstId).toBeTruthy();
    expect(secondId).toBeTruthy();

    offline = false;
    await act(async () => {
      const task = result.current.send('s-1', 'new message', []);
      await vi.runAllTimersAsync();
      await task;
    });

    expect(batches).toHaveLength(1);
    expect(batches[0].sessionId).toBe('s-1');
    expect(batches[0].items.map(entry => entry.message)).toEqual(['first failed', 'second failed', 'new message']);
    expect(batches[0].items[0].submission_id).toBe(firstId);
    expect(batches[0].items[1].submission_id).toBe(secondId);
    expect(accepted).toHaveBeenCalledTimes(1);
    expect(accepted.mock.calls[0][0].merged?.map((m: { text: string }) => m.text)).toEqual(['second failed', 'new message']);
    expect(result.current.items.map(item => item.text)).toEqual(['bad upload', 'other session']);
  } finally {
    vi.useRealTimers();
  }
});

it('submits multiple retried blank-chat deliveries and new send in one batch creating one session', async () => {
  vi.useFakeTimers();
  try {
    let session: string | null = null;
    vi.spyOn(api, 'submitChat').mockRejectedValue(new api.NetworkError('Offline'));
    let offline = true;
    const batches: { sessionId: string | null; messages: string[] }[] = [];
    vi.spyOn(api, 'submitChatBatch').mockImplementation(async (sid, items) => {
      if (offline) throw new api.NetworkError('Offline');
      batches.push({ sessionId: sid, messages: items.map(entry => entry.message) });
      const receipts = items.map((entry, index) => ({
        turn_id: 20 + index,
        session_id: 's-new',
        text: entry.message,
        submission_id: entry.submission_id,
        status: 'started',
      }));
      return {
        status: 'started',
        session_id: 's-new',
        active: {
          ...receipts[0],
          merged: receipts.slice(1).map(r => ({ turn_id: r.turn_id, text: r.text, submission_id: r.submission_id })),
        },
        receipts,
      };
    });
    const { result } = renderHook(() => useDeliveries(() => session, receipt => { session = receipt.session_id; }));

    await act(async () => {
      const t1 = result.current.send(null, 'first', []);
      await vi.runAllTimersAsync();
      await t1;
      const t2 = result.current.send(null, 'second', []);
      await vi.runAllTimersAsync();
      await t2;
    });

    offline = false;
    await act(async () => {
      const t3 = result.current.send(null, 'third', []);
      await vi.runAllTimersAsync();
      await t3;
    });

    expect(batches).toEqual([{ sessionId: null, messages: ['first', 'second', 'third'] }]);
    expect(session).toBe('s-new');
    expect(result.current.items).toEqual([]);
  } finally {
    vi.useRealTimers();
  }
});

it('retries the second failed message in a blank conversation before accepted updates the current session', async () => {
  vi.useFakeTimers();
  try {
    let session: string | null = null;
    let online = false;
    const requests: { message: string; session_id: string | null }[] = [];
    vi.spyOn(api, 'submitChat').mockImplementation(async body => {
      requests.push({ message: body.message, session_id: body.session_id ?? null });
      if (!online) throw new api.NetworkError('Offline');
      return {
        turn_id: requests.length,
        session_id: body.session_id ?? 'assigned',
        text: body.message,
        submission_id: body.submission_id,
      };
    });
    let releaseAccepted!: () => void;
    const acceptedGate = new Promise<void>(resolve => { releaseAccepted = resolve; });
    const accepted = vi.fn(async (receipt: { session_id: string }) => {
      await acceptedGate;
      session = receipt.session_id;
    });
    const { result } = renderHook(() => useDeliveries(() => session, accepted));
    await act(async () => {
      const first = result.current.send(null, 'first', []);
      await vi.runAllTimersAsync();
      await first;
      const second = result.current.send(null, 'second', []);
      await vi.runAllTimersAsync();
      await second;
    });
    expect(result.current.items.map(item => item.text)).toEqual(['first', 'second']);
    online = true;
    requests.length = 0;
    await act(async () => {
      window.dispatchEvent(new Event('online'));
      await vi.runAllTimersAsync();
    });
    expect(requests).toEqual([
      { message: 'first', session_id: null },
      { message: 'second', session_id: 'assigned' },
    ]);
    expect(accepted).toHaveBeenCalledWith(expect.objectContaining({ session_id: 'assigned' }));
    await act(async () => {
      releaseAccepted();
      await vi.runAllTimersAsync();
    });
    expect(result.current.items).toEqual([]);
  } finally {
    vi.useRealTimers();
  }
});

it('isolates an old message with missing attachment copies so a new message still submits', async () => {
  vi.useFakeTimers();
  const originalIndexedDB = Object.getOwnPropertyDescriptor(globalThis, 'indexedDB');
  try {
    const accepted = vi.fn().mockResolvedValue(undefined);
    const file = new File(['source'], 'note.txt', { type: 'text/plain' });
    vi.spyOn(api, 'submitChat').mockRejectedValue(new api.NetworkError('Offline'));
    const first = renderHook(() => useDeliveries(() => 's-1', accepted));
    await act(async () => {
      const task = first.result.current.send('s-1', 'old with attachment', [file]);
      await vi.runAllTimersAsync();
      await task;
    });
    expect(first.result.current.items[0]).toMatchObject({ reconnect: true });
    first.unmount();

    // 模拟刷新后 IndexedDB 中的附件副本不可读。
    Object.defineProperty(globalThis, 'indexedDB', { configurable: true, value: undefined });
    const batches: { message: string; submission_id: string }[][] = [];
    vi.spyOn(api, 'submitChatBatch').mockImplementation(async (_sid, items) => {
      batches.push(items.map(entry => ({ message: entry.message, submission_id: entry.submission_id })));
      const receipts = items.map((entry, index) => ({
        turn_id: 10 + index,
        session_id: 's-1',
        text: entry.message,
        submission_id: entry.submission_id,
        status: 'started',
      }));
      return { status: 'started', session_id: 's-1', active: receipts[0], receipts };
    });
    const second = renderHook(() => useDeliveries(() => 's-1', accepted));
    expect(second.result.current.items).toHaveLength(1);
    expect(second.result.current.items[0].files).toBeUndefined();
    await act(async () => {
      const task = second.result.current.send('s-1', 'new message', []);
      await vi.runAllTimersAsync();
      await task;
    });
    expect(batches).toEqual([[{ message: 'new message', submission_id: expect.any(String) }]]);
    expect(second.result.current.items).toHaveLength(1);
    expect(second.result.current.items[0]).toMatchObject({
      text: 'old with attachment',
      reconnect: false,
      error: expect.any(String),
    });
    expect(accepted).toHaveBeenCalledTimes(1);
    second.unmount();
  } finally {
    if (originalIndexedDB) Object.defineProperty(globalThis, 'indexedDB', originalIndexedDB);
    else Reflect.deleteProperty(globalThis, 'indexedDB');
    vi.useRealTimers();
  }
});
