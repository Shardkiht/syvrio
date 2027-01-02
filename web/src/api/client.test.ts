import { afterEach, describe, expect, it, vi } from 'vitest';
import type { StreamEvent } from '../types';
import {
  DEFAULT_REQUEST_TIMEOUT_MS,
  LONG_REQUEST_TIMEOUT_MS,
  NetworkError,
  api,
  fetchChecked,
  replayTurn,
  submitChat,
  submitChatBatch,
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

  it('posts a message and returns the receipt for replay', async () => {
    const receipt = { session_id: 'chat', turn_id: 7, text: 'hi' };
    const fetch = vi.fn().mockResolvedValue(jsonResponse(receipt));
    vi.stubGlobal('fetch', fetch);
    const body = { message: 'hi', session_id: 'chat', submission_id: 'submission' };
    await expect(submitChat(body)).resolves.toEqual(receipt);
    expect(fetch).toHaveBeenCalledWith('/api/chat?receipt=1', expect.objectContaining({
      method: 'POST', body: JSON.stringify(body),
    }));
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

  it('times out while reading a hanging response body', async () => {
    vi.useFakeTimers();
    try {
      vi.stubGlobal('fetch', async (_url: string, init?: RequestInit) => ({
        ok: true,
        status: 200,
        json: async () => new Promise((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
        }),
      }) as unknown as Response);
      const pending = api.health();
      const expectation = expect(pending).rejects.toBeInstanceOf(NetworkError);
      await vi.advanceTimersByTimeAsync(DEFAULT_REQUEST_TIMEOUT_MS);
      await expectation;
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

  it('lets long-running requests outlive the default timeout', async () => {
    vi.useFakeTimers();
    try {
      vi.stubGlobal('fetch', vi.fn((_url: string, init?: RequestInit) => new Promise((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          reject(new DOMException('Aborted', 'AbortError'));
        });
      })));
      const pending = api.updateStatus(new AbortController().signal);
      let settled = false;
      const timeoutExpectation = expect(pending)
        .rejects.toMatchObject({ message: `Request timed out after ${LONG_REQUEST_TIMEOUT_MS} ms.` });
      void pending.catch(() => { settled = true; });
      await vi.advanceTimersByTimeAsync(DEFAULT_REQUEST_TIMEOUT_MS);
      expect(settled).toBe(false);
      await vi.advanceTimersByTimeAsync(LONG_REQUEST_TIMEOUT_MS - DEFAULT_REQUEST_TIMEOUT_MS);
      await timeoutExpectation;
      expect(settled).toBe(true);
      expect(vi.getTimerCount()).toBe(0);

      const upload = submitChat(
        { message: 'hi', session_id: null },
        [new File(['hello'], 'note.txt', { type: 'text/plain' })],
      );
      let uploadSettled = false;
      const uploadExpectation = expect(upload)
        .rejects.toMatchObject({ message: `Request timed out after ${LONG_REQUEST_TIMEOUT_MS} ms.` });
      void upload.catch(() => { uploadSettled = true; });
      await vi.advanceTimersByTimeAsync(DEFAULT_REQUEST_TIMEOUT_MS);
      expect(uploadSettled).toBe(false);
      await vi.advanceTimersByTimeAsync(LONG_REQUEST_TIMEOUT_MS - DEFAULT_REQUEST_TIMEOUT_MS);
      await uploadExpectation;

      const batch = submitChatBatch(null, [{
        message: 'hi',
        submission_id: 'sub',
        files: [new File(['hello'], 'batch.txt', { type: 'text/plain' })],
      }]);
      let batchSettled = false;
      const batchExpectation = expect(batch)
        .rejects.toMatchObject({ message: `Request timed out after ${LONG_REQUEST_TIMEOUT_MS} ms.` });
      void batch.catch(() => { batchSettled = true; });
      await vi.advanceTimersByTimeAsync(DEFAULT_REQUEST_TIMEOUT_MS);
      expect(batchSettled).toBe(false);
      await vi.advanceTimersByTimeAsync(LONG_REQUEST_TIMEOUT_MS - DEFAULT_REQUEST_TIMEOUT_MS);
      await batchExpectation;
    } finally {
      vi.useRealTimers();
    }
  });

  it('posts the turn id when cancelling', async () => {
    let body = '';
    vi.stubGlobal('fetch', async (_url: string, init?: RequestInit) => {
      body = String(init?.body || '');
      return jsonResponse({ cancelled: true, turn_id: 7, active_turn_id: 7 });
    });
    const result = await api.cancelTurn(7);
    expect(body).toContain('"turn_id":7');
    expect(result.cancelled).toBe(true);
  });
});

describe('memory client', () => {
  it('sends confirmed context patches and deprecations, and scopes searches', async () => {
    const fetch = vi.fn(async () => jsonResponse({ id: 'mem-1', revision: 2 }));
    vi.stubGlobal('fetch', fetch);
    await api.editMemoryContext('mem-1', { location: null }, 1);
    expect(fetch).toHaveBeenLastCalledWith('/api/memories/mem-1/context', expect.objectContaining({
      method: 'PUT',
      body: JSON.stringify({ context: { location: null }, expected_revision: 1, confirmed: true }),
    }));
    await api.deprecateMemory('mem-1', 2);
    expect(fetch).toHaveBeenLastCalledWith('/api/memories/mem-1/deprecate', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ expected_revision: 2, confirmed: true }),
    }));
    const { signal } = new AbortController();
    await api.searchMemories('a b', 'notes', signal);
    expect(fetch).toHaveBeenLastCalledWith(
      '/api/memories/search?q=a+b&topic=notes&limit=20',
      expect.objectContaining({ signal }),
    );
  });

  it('exports session and document markdown using RFC 5987 filenames and triggers download', async () => {
    const createObjectURL = vi.fn(() => 'blob:mock-md');
    const revokeObjectURL = vi.fn();
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL, revokeObjectURL }));
    const clicked: Array<{ download: string; href: string }> = [];
    const origClick = HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click = function click(this: HTMLAnchorElement) {
      clicked.push({ download: this.download, href: this.href });
    };
    const fetch = vi.fn(async (url: string) => ({
      ok: true,
      status: 200,
      headers: new Headers({
        'Content-Disposition': url.includes('/sessions/')
          ? `attachment; filename="fallback.md"; filename*=UTF-8''%E4%BC%9A%E8%AF%9D.md`
          : `attachment; filename="docs-export.md"`,
      }),
      blob: async () => new Blob(['# Hello'], { type: 'text/markdown' }),
    }) as unknown as Response);
    vi.stubGlobal('fetch', fetch);

    try {
      const sessionFile = await api.exportSessionMarkdown('chat/1', true);
      expect(sessionFile).toBe('会话.md');
      expect(fetch).toHaveBeenNthCalledWith(
        1,
        '/api/sessions/chat%2F1/export.md?archived=true',
        expect.objectContaining({ cache: 'no-store' }),
      );

      const docsFile = await api.exportDocumentsMarkdown('memories', 'library/reading');
      expect(docsFile).toBe('docs-export.md');
      expect(fetch).toHaveBeenNthCalledWith(
        2,
        '/api/documents/export.md?scope=memories&topic=library%2Freading',
        expect.objectContaining({ cache: 'no-store' }),
      );

      expect(clicked).toEqual([
        { download: '会话.md', href: 'blob:mock-md' },
        { download: 'docs-export.md', href: 'blob:mock-md' },
      ]);
      expect(createObjectURL).toHaveBeenCalledTimes(2);
      expect(revokeObjectURL).toHaveBeenCalledTimes(2);
    } finally {
      HTMLAnchorElement.prototype.click = origClick;
    }
  });
});

describe('sessions client', () => {
  it('requests the default first page of sessions without an offset', async () => {
    const fetch = vi.fn(async () => jsonResponse({ items: [], has_more: true }));
    vi.stubGlobal('fetch', fetch);
    await api.listSessions();
    expect(fetch).toHaveBeenLastCalledWith('/api/sessions?limit=100', expect.objectContaining({}));
  });

  it('passes offset and limit when paging sessions', async () => {
    const fetch = vi.fn(async () => jsonResponse({ items: [], has_more: false }));
    vi.stubGlobal('fetch', fetch);
    await api.listSessions(100, 50);
    expect(fetch).toHaveBeenLastCalledWith('/api/sessions?limit=50&offset=100', expect.objectContaining({}));
  });
});
