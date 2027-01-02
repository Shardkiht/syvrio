import { afterEach, describe, expect, it, vi } from 'vitest';
import type { StreamEvent } from '../types';
import {
  DEFAULT_REQUEST_TIMEOUT_MS,
  NetworkError,
  api,
  fetchChecked,
  replayTurn,
  submitChat,
} from './client';

const encoder = new TextEncoder();

const frame = (event: StreamEvent) =>
  `id: ${event.seq}\nevent: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`;

function join(...parts: Uint8Array[]) {
  const total = parts.reduce((size, part) => size + part.length, 0);
  const merged = new Uint8Array(total);
  let offset = 0;
  for (const part of parts) {
    merged.set(part, offset);
    offset += part.length;
  }
  return merged;
}

function sseResponse(...chunks: (string | Uint8Array)[]) {
  let index = 0;
  return {
    ok: true,
    status: 200,
    body: {
      getReader: () => ({
        read: async () => {
          if (index >= chunks.length) return { done: true, value: undefined };
          const chunk = chunks[index++];
          return {
            done: false,
            value: typeof chunk === 'string' ? encoder.encode(chunk) : chunk,
          };
        },
        releaseLock: () => {},
      }),
    },
  } as unknown as Response;
}

function jsonResponse(payload: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => payload,
  } as unknown as Response;
}

afterEach(() => vi.unstubAllGlobals());

describe('chat client', () => {
  it('parses multiple frames and keeps UTF-8 characters split across chunks', async () => {
    const first = frame({ seq: 1, type: 'start', turn_id: 7 });
    const second = frame({ seq: 2, type: 'content_delta', text: '你好' });
    const third = frame({ seq: 3, type: 'done', text: '你好' });
    const bytes = encoder.encode(second);
    // 从最后一个多字节字符中间切分，验证 stream:true 能将其完整还原。
    const split = encoder.encode(second.slice(0, second.indexOf('好'))).length + 1;
    const fetch = vi.fn(async () => sseResponse(
      first,
      bytes.slice(0, split),
      join(bytes.slice(split), encoder.encode(third)),
    ));
    vi.stubGlobal('fetch', fetch);
    const { signal } = new AbortController();
    const events: StreamEvent[] = [];
    await replayTurn(7, 0, (event) => events.push(event), signal);
    expect(fetch).toHaveBeenCalledWith('/api/chat/turns/7?after=0', expect.objectContaining({ signal }));
    expect(events.map((item) => item.type)).toEqual(['start', 'content_delta', 'done']);
    expect(events[1].text).toBe('你好');
  });

  it('ignores keep-alive comments and malformed frames', async () => {
    vi.stubGlobal('fetch', async () => sseResponse(
      ': keep-alive\n\n' + frame({ seq: 1, type: 'start', turn_id: 1 }),
      'data: {not-json}\n\n' + frame({ seq: 2, type: 'done', text: 'ok' }),
    ));
    const events: StreamEvent[] = [];
    await replayTurn(1, 0, (event) => events.push(event));
    expect(events.map((item) => item.seq)).toEqual([1, 2]);
  });

  it('surfaces structured API errors', async () => {
    vi.stubGlobal('fetch', async () => jsonResponse(
      { error: { code: 'busy', message: 'A reply is still generating' } }, 409,
    ));
    await expect(submitChat({ message: 'hi', session_id: null }))
      .rejects.toMatchObject({ code: 'busy', status: 409, message: 'A reply is still generating' });
    await expect(replayTurn(7, 0, () => {}))
      .rejects.toMatchObject({ code: 'busy', status: 409, message: 'A reply is still generating' });
  });

  it('reports a readable gateway error for non-JSON upstream error pages', async () => {
    vi.stubGlobal('fetch', async () => ({
      ok: false,
      status: 502,
      headers: new Headers(),
      json: async () => { throw new SyntaxError('Unexpected token <'); },
    }) as unknown as Response);
    await expect(api.health()).rejects.toMatchObject({
      code: 'upstream_error_page',
      status: 502,
      message: 'The gateway returned a non-JSON error response.',
    });
  });

  it('enforces a single total timeout budget across headers and body read', async () => {
    vi.useFakeTimers();
    try {
      vi.stubGlobal('fetch', vi.fn((_url: string, init?: RequestInit) => new Promise((resolve) => {
        setTimeout(() => {
          resolve({
            ok: true,
            status: 200,
            json: () => new Promise((_res, reject) => {
              init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
            }),
          } as unknown as Response);
        }, 20_000);
      })));
      const pending = api.health();
      let settled = false;
      const expectation = expect(pending).rejects.toBeInstanceOf(NetworkError);
      void pending.catch(() => { settled = true; });
      await vi.advanceTimersByTimeAsync(20_000);
      expect(settled).toBe(false);
      await vi.advanceTimersByTimeAsync(9_999);
      expect(settled).toBe(false);
      // 总计时到 30_000ms（剩余 10_000ms）即超时，而非再等完整的 30_000ms。
      await vi.advanceTimersByTimeAsync(1);
      await expectation;
      expect(settled).toBe(true);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('wraps body transport drops as NetworkError while preserving external AbortError', async () => {
    vi.stubGlobal('fetch', async () => ({
      ok: true,
      status: 200,
      json: async () => { throw new TypeError('terminated'); },
    }) as unknown as Response);
    await expect(api.health()).rejects.toBeInstanceOf(NetworkError);

    const controller = new AbortController();
    vi.stubGlobal('fetch', async (_url: string, init?: RequestInit) => ({
      ok: true,
      status: 200,
      json: () => new Promise((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
      }),
    }) as unknown as Response);
    const aborted = api.backgroundStatus(controller.signal);
    await Promise.resolve();
    controller.abort();
    const error = await aborted.catch((err: unknown) => err);
    expect(error).not.toBeInstanceOf(NetworkError);
    expect((error as { name?: string }).name).toBe('AbortError');
  });

  it('rethrows timeout, transport drop, and external abort from readError instead of upstream_error_page', async () => {
    vi.useFakeTimers();
    try {
      vi.stubGlobal('fetch', async (_url: string, init?: RequestInit) => ({
        ok: false,
        status: 500,
        json: () => new Promise((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
        }),
      }) as unknown as Response);
      const timedOut = api.health();
      const timeoutExpectation = expect(timedOut).rejects.toBeInstanceOf(NetworkError);
      await vi.advanceTimersByTimeAsync(DEFAULT_REQUEST_TIMEOUT_MS);
      await timeoutExpectation;
    } finally {
      vi.useRealTimers();
    }

    vi.stubGlobal('fetch', async () => ({
      ok: false,
      status: 500,
      json: async () => { throw new TypeError('socket hang up'); },
    }) as unknown as Response);
    await expect(api.health()).rejects.toBeInstanceOf(NetworkError);

    const controller = new AbortController();
    vi.stubGlobal('fetch', async (_url: string, init?: RequestInit) => ({
      ok: false,
      status: 500,
      json: () => new Promise((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
      }),
    }) as unknown as Response);
    const aborted = api.backgroundStatus(controller.signal);
    await Promise.resolve();
    controller.abort();
    const error = await aborted.catch((err: unknown) => err);
    expect(error).not.toBeInstanceOf(NetworkError);
    expect((error as { name?: string }).name).toBe('AbortError');
  });

  it('applies fallback timeout when reading an error body from an unbound SSE response', async () => {
    vi.useFakeTimers();
    try {
      const cancel = vi.fn(async () => {});
      vi.stubGlobal('fetch', async () => ({
        ok: false,
        status: 503,
        body: { cancel },
        json: () => new Promise(() => {}),
      }) as unknown as Response);
      const pending = replayTurn(7, 0, () => {});
      const expectation = expect(pending).rejects.toBeInstanceOf(NetworkError);
      await vi.advanceTimersByTimeAsync(DEFAULT_REQUEST_TIMEOUT_MS);
      await expectation;
      expect(cancel).toHaveBeenCalledOnce();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('cancels an idle stream and rejects after the idle timeout', async () => {
    const cancel = vi.fn(async () => {});
    let reads = 0;
    vi.stubGlobal('fetch', async () => ({
      ok: true,
      status: 200,
      body: {
        getReader: () => ({
          read: () => {
            reads += 1;
            if (reads === 1) return Promise.resolve({ done: false, value: encoder.encode(': keep-alive\n\n') });
            return new Promise(() => {});
          },
          cancel,
          releaseLock: () => {},
        }),
      },
    }) as unknown as Response);
    await expect(replayTurn(7, 0, () => {}, undefined, 20)).rejects.toThrow(/timed out/i);
    expect(cancel).toHaveBeenCalledTimes(1);
  });

  it('clears the idle timer and cancels the reader when aborted', async () => {
    vi.useFakeTimers();
    try {
      const cancel = vi.fn(async () => {});
      vi.stubGlobal('fetch', async () => ({
        ok: true,
        status: 200,
        body: {
          getReader: () => ({
            read: () => new Promise(() => {}),
            cancel,
            releaseLock: () => {},
          }),
        },
      }) as unknown as Response);
      const controller = new AbortController();
      const pending = replayTurn(7, 0, () => {}, controller.signal, 45_000);
      const expectation = expect(pending).rejects.toMatchObject({ name: 'AbortError' });
      await vi.advanceTimersByTimeAsync(0);
      controller.abort();
      await expectation;
      expect(cancel).toHaveBeenCalledTimes(1);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('times out ordinary fetches and clears the timer on abort', async () => {
    vi.useFakeTimers();
    try {
      vi.stubGlobal('fetch', vi.fn((_url: string, init?: RequestInit) => new Promise((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          reject(new DOMException('Aborted', 'AbortError'));
        });
      })));
      const timedOut = fetchChecked('/api/health');
      const timeoutExpectation = expect(timedOut).rejects.toBeInstanceOf(NetworkError);
      await vi.advanceTimersByTimeAsync(DEFAULT_REQUEST_TIMEOUT_MS);
      await timeoutExpectation;
      expect(vi.getTimerCount()).toBe(0);

      const controller = new AbortController();
      const aborted = fetchChecked('/api/health', { signal: controller.signal });
      const abortExpectation = expect(aborted).rejects.toBeInstanceOf(NetworkError);
      controller.abort();
      await abortExpectation;
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

});
