import { testAttachmentPolicy } from '../test/attachmentPolicy';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import { api } from '../api/client';
import { Markdown } from '../shared/Markdown';
import type { CommandInfo, CommandResponse, HistoryResponse, StreamEvent } from '../types';
import { sessionHistory, switchResponse } from '../test/sessionHistory';

const encoder = new TextEncoder();

const HEALTH = {
  status: 'ok', version: '0.4.0.dev0', provider: 'deepseek', model: 'deepseek-flash',
  busy: false, active_turn_id: null, attachment_policy: testAttachmentPolicy, static_ready: true,
};
const SESSIONS = [{
  id: 's-1', title: 'Earlier chat', messages: 1,
  started_at: '', updated_at: '', current: false,
}];

const command = (name: string, patch: Partial<CommandInfo> = {}): CommandInfo => ({
  name, usage: `/${name}`, description: `${name} description`, support: 'server',
  intent: name, confirm: false, note: '', shortcut: '', subcommands: [], ...patch,
});

const CATALOG: CommandInfo[] = [
  command('new'),
  command('sessions', { support: 'client', intent: 'open_sessions' }),
  command('update', { support: 'client', intent: 'open_update' }),
  command('model', {
    usage: '/model [refresh]',
    subcommands: [{ name: 'refresh', description: 'Refresh model list' }],
  }),
  command('undo'),
  command('import', { support: 'client', intent: 'pick_attachments' }),
  command('help', { shortcut: 'Ctrl+Shift+P / Alt+P' }),
  command('status'),
  command('topics'),
  command('dream', {
    usage: '/dream [run|status]',
    description: 'Update your profile and generate hypotheses',
    subcommands: [{ name: 'run', description: 'Run Dream' }, { name: 'status', description: 'Show Dream status' }],
  }),
  command('pending'),
];

const commandResult = (patch: Partial<CommandResponse> = {}): CommandResponse => ({
  status: 'ok', command: 'status', intent: 'status', message: 'ok', data: null,
  session_id: null, refresh_sessions: false, refresh_history: false, ...patch,
});

const frame = (event: StreamEvent) =>
  `id: ${event.seq}\nevent: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`;

const json = (payload: unknown, status = 200): Response => ({
  ok: status >= 200 && status < 300, status, json: async () => payload,
}) as unknown as Response;

function sse(...chunks: string[]): Response {
  let index = 0;
  return {
    ok: true, status: 200,
    body: {
      getReader: () => ({
        read: async () =>
          index < chunks.length
            ? { done: false, value: encoder.encode(chunks[index++]) }
            : { done: true, value: undefined },
        releaseLock: () => {},
      }),
    },
  } as unknown as Response;
}

/** 构造可暂停的 SSE 响应流，用于验证停止、排队、插话、撤销与只读命令并发。 */
function deferredStream(...initial: string[]) {
  const queue = [...initial];
  let release: ((chunk: string) => void) | null = null;
  let closed = false;
  let reads = 0;
  const response = {
    ok: true, status: 200,
    body: {
      getReader: () => ({
        read: async () => {
          reads += 1;
          if (queue.length) return { done: false, value: encoder.encode(queue.shift()!) };
          if (closed) return { done: true, value: undefined };
          const chunk = await new Promise<string>(resolve => { release = resolve; });
          closed = true;
          return { done: false, value: encoder.encode(chunk) };
        },
        releaseLock: () => {},
      }),
    },
  } as unknown as Response;
  return {
    response,
    isWaiting: () => release !== null,
    getReads: () => reads,
    finish: (chunk: string) => { release?.(chunk); },
  };
}

function installFetch(overrides: Record<string, (init?: RequestInit) => Response | Promise<Response>> = {}) {
  const calls: string[] = [];
  type Receipt = {
    turn_id: number;
    session_id: string;
    text: string;
    submission_id?: string;
    status?: string;
    merged?: { turn_id: number; text: string; submission_id?: string }[];
  };
  type Job = { receipt: Receipt; start: () => Response; stream?: Response };
  const jobs = new Map<number, Job>();
  const waiting: Job[] = [];
  let active: Job | undefined;
  let paused = false;
  let session: string | null = null;
  let revision = 0;
  const advance = () => {
    active = paused ? undefined : waiting.shift();
    if (active) active.stream = active.start();
  };
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    calls.push(`${method} ${url}`);
    const key = url.split('?')[0];
    if ((url !== key || key === '/api/chat/queue') && overrides[`${method} ${url}`]) {
      return overrides[`${method} ${url}`](init);
    }
    if (key === '/api/chat/batch' && method === 'POST') {
      if (overrides[key]) return overrides[key](init);
      const body = JSON.parse(String(init?.body)) as {
        session_id: string | null;
        items: { message: string; submission_id: string }[];
      };
      session = body.session_id ?? 's-1';
      const batchReceipts: Receipt[] = body.items.map(item => ({
        turn_id: jobs.size + 1 + body.items.indexOf(item),
        session_id: session as string,
        text: item.message,
        submission_id: item.submission_id,
      }));
      if (!active) {
        paused = false;
        const primary: Receipt = {
          ...batchReceipts[0],
          status: 'started',
          ...(batchReceipts.length > 1 ? {
            merged: batchReceipts.slice(1).map(r => ({
              turn_id: r.turn_id,
              text: r.text,
              submission_id: r.submission_id,
            })),
          } : {}),
        };
        const streamFn = overrides['/api/chat']
          ? () => overrides['/api/chat'](init) as Response
          : () => sse(frame({ seq: 1, type: 'done', session_id: session as string, text: 'Batch reply' }));
        const job: Job = { receipt: primary, start: streamFn };
        jobs.set(primary.turn_id, job);
        job.stream = job.start();
        if (!job.stream.ok) return job.stream;
        active = job;
        return json({
          status: 'started',
          session_id: session,
          active: primary,
          receipts: batchReceipts.map(r => ({ ...r, status: 'started' })),
        }, 202);
      }
      for (const receipt of batchReceipts) {
        const queuedReceipt = { ...receipt, status: 'queued' };
        const job: Job = {
          receipt: queuedReceipt,
          start: () => overrides['/api/chat']
            ? (overrides['/api/chat']({ ...init, body: JSON.stringify({ message: receipt.text, session_id: session, submission_id: receipt.submission_id }) }) as Response)
            : sse(frame({ seq: 1, type: 'done', session_id: session as string, text: `Reply to ${receipt.text}` })),
        };
        jobs.set(queuedReceipt.turn_id, job);
        waiting.push(job);
      }
      return json({
        status: 'queued',
        session_id: session,
        active: null,
        receipts: batchReceipts.map(r => ({ ...r, status: 'queued' })),
      }, 202);
    }
    if (key === '/api/chat' && new URLSearchParams(url.split('?')[1]).get('receipt') === '1' && overrides[key]) {
      const body = JSON.parse(String(init?.body));
      session = body.session_id ?? 's-1';
      const receipt: Receipt = {
        turn_id: jobs.size + 1, session_id: session as string, text: body.message,
        ...(body.submission_id ? { submission_id: body.submission_id as string } : {}),
      };
      const job: Job = { receipt, start: () => overrides[key](init) as Response };
      jobs.set(receipt.turn_id, job);
      if (!active) {
        paused = false;
        job.stream = job.start();
        if (!job.stream.ok) return job.stream;
        active = job;
      } else {
        waiting.push(job);
      }
      return json(receipt, 202);
    }
    if (key === '/api/chat/queue') {
      if (overrides[key]) return overrides[key]!();
      return json({ active: active?.receipt ?? null, waiting: waiting.map(j => j.receipt), paused, revision, session_id: session });
    }
    if (method === 'POST' && /^\/api\/chat\/queue\/\d+\/insert$/.test(key)) {
      const response = overrides[`${method} ${key}`]
        ? await overrides[`${method} ${key}`](init)
        : json(null, 204);
      if (response.ok) {
        const id = Number(key.split('/')[4]);
        const idx = waiting.findIndex(j => j.receipt.turn_id === id);
        if (idx >= 0) { waiting.splice(idx, 1); revision++; }
      }
      return response;
    }
    if (key.startsWith('/api/chat/turns/')) {
      const job = jobs.get(Number(key.split('/').pop()));
      if (!job?.stream?.body) return json({}, 404);
      const raw = job.stream.body.getReader();
      return {
        ok: true,
        body: {
          getReader: () => ({
            read: async () => {
              const chunk = await raw.read();
              if (chunk.done && active === job) { revision++; advance(); }
              return chunk;
            },
            releaseLock: () => raw.releaseLock(),
          }),
        },
      } as Response;
    }
    if (key === '/api/commands' && method === 'POST' && JSON.parse(String(init?.body)).line === '/undo') {
      paused = waiting.length > 0;
    }
    if (overrides[`${method} ${key}`]) return overrides[`${method} ${key}`](init);
    if (overrides[key]) return overrides[key](init);
    if (key === '/api/health') return json(HEALTH);
    if (key === '/api/inbox/counts') return json({ facts: 0, inferences: 0, suggestions: 0, total: 0 });
    if (key === '/api/documents/counts') return json({ confirmed_inferences: 0, deprecated_inferences: 0, inferences: 0 });
    if (key === '/api/pending') return json({ items: [], total: 0, next: null });
    if (key === '/api/inferences') return json({ items: [], total: 0, next: null });
    if (key === '/api/sessions') return json({ items: SESSIONS });
    if (key === '/api/settings/models') return json({ items: [], unavailable_providers: [] });
    if (key === '/api/memories/session') return json({ session_id: session ?? '', memories: [], pending: [], total: 0 });
    if (key.endsWith('/deletion-preview')) return json({ pending: [], revision: '' });
    if (key === '/api/commands') return method === 'POST' ? json(commandResult()) : json({ items: CATALOG });
    return json({ error: { code: 'not_found', message: 'Not found' } }, 404);
  });
  return calls;
}

const ready = () => waitFor(() => expect(screen.getByTestId('composer-model-trigger').textContent).toContain('deepseek'));
const send = (text: string) => {
  fireEvent.change(screen.getByTestId('composer-input'), { target: { value: text } });
  fireEvent.click(screen.getByRole('button', { name: 'Send' }));
};

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  window.localStorage.clear();
  window.sessionStorage.clear();
  document.documentElement.removeAttribute('data-theme');
  Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 1024 });
});

describe('Web client interactions', () => {

  it('stops generation by cancelling the active turn', async () => {
    const stream = deferredStream(frame({ seq: 1, type: 'start', turn_id: 11 }));
    let cancelCalls = 0;
    const calls = installFetch({
      '/api/chat': () => stream.response,
      '/api/chat/cancel': () => {
        cancelCalls += 1;
        stream.finish(frame({ seq: 2, type: 'cancelled', turn_id: 11 }));
        return json({ cancelled: true, turn_id: 11, active_turn_id: 11 });
      },
    });
    render(<App />);
    await ready();
    send('long answer');
    await waitFor(() => expect(stream.isWaiting()).toBe(true));
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    await waitFor(() => expect(calls.some(url => url.includes('/api/chat/cancel'))).toBe(true));
    expect(cancelCalls).toBe(1);
    await waitFor(() => expect(screen.getByTestId('assistant-message').textContent).toContain('Stopped'));
  });

  it('queues ordinary sends in order and sends Ctrl+Enter to the running turn', async () => {
    const sent: string[] = [];
    const inserted: unknown[] = [];
    const first = deferredStream(frame({ seq: 1, type: 'start', turn_id: 71, session_id: 's-1' }));
    installFetch({
      '/api/chat': init => {
        sent.push(JSON.parse(String(init?.body)).message);
        return sent.length === 1 ? first.response : sse(frame({ seq: 1, type: 'done', text: 'Queued reply' }));
      },
      '/api/chat/insert': init => {
        inserted.push(JSON.parse(String(init?.body)));
        return json(null, 204);
      },
    });
    render(<App />);
    await ready();
    send('original');
    await waitFor(() => expect(first.getReads()).toBe(2));
    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    for (const text of ['first queued', 'second queued']) {
      fireEvent.change(input, { target: { value: text } });
      fireEvent.keyDown(input, { key: 'Enter' });
    }
    expect(sent).toEqual(['original']);
    await waitFor(() => expect(screen.getByRole('region', { name: 'Send queue' }).textContent).toContain('2 queued'));

    fireEvent.change(input, { target: { value: 'new instruction' } });
    fireEvent.keyDown(input, { key: 'Enter', ctrlKey: true });
    // 插队后立刻在消息列表中展示带加载点的气泡并清空输入框，不打断正在生成的回复。
    expect(input.value).toBe('');
    expect(screen.getByRole('status', { name: 'Inserting message' })).toBeTruthy();
    expect(screen.getAllByTestId('user-message').some(el => el.textContent?.includes('new instruction'))).toBe(true);
    await waitFor(() => expect(inserted).toEqual([{ turn_id: 71, session_id: 's-1', message: 'new instruction' }]));
    first.finish(frame({ seq: 2, type: 'content_delta', text: 'Original response' })
      + frame({ seq: 3, type: 'message_inserted', session_id: 's-1', text: 'new instruction' })
      + frame({ seq: 4, type: 'done', session_id: 's-1', text: 'Supplement response' }));
    await waitFor(() => expect(sent).toEqual(['original', 'first queued', 'second queued']));
    expect(screen.queryByRole('status', { name: 'Inserting message' })).toBeNull();
    expect(screen.getAllByTestId('user-message').filter(el => el.textContent?.includes('new instruction'))).toHaveLength(1);
    expect(screen.getByTestId('message-list').textContent).toContain('Supplement response');
  });

  it('merges earlier network-failed messages with a new send into one turn when idle without queueing', async () => {
    let offline = true;
    const batchPayloads: string[][] = [];
    const mergedStream = deferredStream(frame({ seq: 1, type: 'start', turn_id: 91, session_id: 's-1' }));
    installFetch({
      '/api/chat': () => {
        if (offline) throw new TypeError('Failed to fetch');
        return mergedStream.response;
      },
    });
    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
      if (url === '/api/chat/batch' && init?.method === 'POST' && !offline) {
        const body = JSON.parse(String(init.body ?? '{}')) as { items: { message: string }[] };
        batchPayloads.push(body.items.map(item => item.message));
      }
      return baseFetch(url as never, init);
    });
    render(<App />);
    await ready();

    send('failed first');
    expect(await screen.findByRole('button', { name: 'Retry delivery' })).toBeTruthy();

    offline = false;
    send('follow-up message');

    await waitFor(() => expect(batchPayloads).toEqual([['failed first', 'follow-up message']]));
    expect(screen.queryByRole('button', { name: 'Retry delivery' })).toBeNull();
    // 空闲态整批直接进入当前回合，不拆入下方队列，且两条消息各自展示为独立用户气泡。
    expect(screen.queryByTestId('queued-item-1')).toBeNull();
    const userBubbles = screen.getAllByTestId('user-message').map(el => el.textContent);
    expect(userBubbles.some(text => text?.includes('failed first'))).toBe(true);
    expect(userBubbles.some(text => text?.includes('follow-up message'))).toBe(true);

    mergedStream.finish(frame({ seq: 2, type: 'done', session_id: 's-1', text: 'Combined turn reply' }));
    await waitFor(() => expect(screen.getByTestId('message-list').textContent).toContain('Combined turn reply'));
    expect(screen.queryByTestId('queued-item-1')).toBeNull();
  });

  it('queues earlier network-failed messages together with a new send when a reply is running', async () => {
    let offline = false;
    const runningStream = deferredStream(frame({ seq: 1, type: 'start', turn_id: 95, session_id: 's-1' }));
    installFetch({
      '/api/chat': (init) => {
        const body = JSON.parse(String(init?.body ?? '{}')) as { message?: string };
        if (body.message === 'active turn') return runningStream.response;
        return sse(frame({ seq: 1, type: 'done', session_id: 's-1', text: 'Queued batch reply' }));
      },
    });
    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
      if (offline && url.startsWith('/api/chat') && init?.method === 'POST') {
        throw new TypeError('Failed to fetch');
      }
      return baseFetch(url as never, init);
    });
    render(<App />);
    await ready();

    send('active turn');
    await waitFor(() => expect(runningStream.getReads()).toBe(2));

    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    offline = true;
    fireEvent.change(input, { target: { value: 'failed while busy' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(await screen.findByRole('button', { name: 'Retry delivery' })).toBeTruthy();

    offline = false;
    fireEvent.change(input, { target: { value: 'new while busy' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    await waitFor(() => expect(screen.queryByRole('button', { name: 'Retry delivery' })).toBeNull());
    expect((await screen.findByTestId('queued-item-1')).textContent).toContain('failed while busy');
    expect((await screen.findByTestId('queued-item-2')).textContent).toContain('new while busy');

    runningStream.finish(frame({ seq: 2, type: 'done', session_id: 's-1', text: 'Active done' }));
    await waitFor(() => expect(screen.getByTestId('message-list').textContent).toContain('Active done'));
  });

  it('reverts optimistic insert bubble and restores draft when backend rejects mid-turn insertion', async () => {
    const first = deferredStream(frame({ seq: 1, type: 'start', turn_id: 73, session_id: 's-1' }));
    let rejectInsert!: () => void;
    installFetch({
      '/api/chat': () => first.response,
      '/api/chat/insert': () => new Promise<Response>(resolve => {
        rejectInsert = () => resolve(json({ error: { code: 'insertion_unavailable', message: 'The message was not inserted.' } }, 409));
      }),
    });
    render(<App />);
    await ready();
    send('original');
    await waitFor(() => expect(first.getReads()).toBe(2));

    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: 'late supplement' } });
    fireEvent.keyDown(input, { key: 'Enter', ctrlKey: true });

    expect(input.value).toBe('');
    expect(screen.getByRole('status', { name: 'Inserting message' })).toBeTruthy();
    expect(screen.getAllByTestId('user-message').some(el => el.textContent?.includes('late supplement'))).toBe(true);

    rejectInsert();
    await waitFor(() => expect(screen.queryByRole('status', { name: 'Inserting message' })).toBeNull());
    expect(screen.getAllByTestId('user-message').some(el => el.textContent?.includes('late supplement'))).toBe(false);
    expect(input.value).toBe('late supplement');
    expect(screen.getByTestId('error-banner').textContent).toContain('The message was not inserted.');
    first.finish(frame({ seq: 2, type: 'done', session_id: 's-1', text: 'Done' }));
  });

  it('shows promoted queued message immediately with loading indicator without interrupting active reply', async () => {
    const first = deferredStream(frame({ seq: 1, type: 'start', turn_id: 74, session_id: 's-1' }));
    let resolvePromote!: () => void;
    installFetch({
      '/api/chat': () => first.response,
      'POST /api/chat/queue/2/insert': () => new Promise<Response>(resolve => {
        resolvePromote = () => resolve(json(null, 204));
      }),
    });
    render(<App />);
    await ready();
    send('original');
    await waitFor(() => expect(first.getReads()).toBe(2));

    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: 'queued urgent' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(screen.getByRole('region', { name: 'Send queue' }).textContent).toContain('queued urgent'));
    await waitFor(() => expect((screen.getByLabelText('Insert queued message 1 now') as HTMLButtonElement).disabled).toBe(false));

    fireEvent.click(screen.getByLabelText('Insert queued message 1 now'));
    expect(screen.queryByRole('region', { name: 'Send queue' })).toBeNull();
    expect(screen.getByRole('status', { name: 'Inserting message' })).toBeTruthy();
    expect(screen.getAllByTestId('user-message').some(el => el.textContent?.includes('queued urgent'))).toBe(true);

    resolvePromote();
    first.finish(frame({ seq: 2, type: 'content_delta', text: 'Still running' })
      + frame({ seq: 3, type: 'message_inserted', session_id: 's-1', text: 'queued urgent' })
      + frame({ seq: 4, type: 'done', session_id: 's-1', text: 'Merged answer' }));
    await waitFor(() => expect(screen.getByTestId('message-list').textContent).toContain('Merged answer'));
    expect(screen.queryByRole('status', { name: 'Inserting message' })).toBeNull();
    expect(screen.getAllByTestId('user-message').filter(el => el.textContent?.includes('queued urgent'))).toHaveLength(1);
  });

  it('supports consecutive mid-turn inserts without blocking or creating empty assistant rows', async () => {
    const first = deferredStream(frame({ seq: 1, type: 'start', turn_id: 75, session_id: 's-1' }));
    const resolvers: Array<() => void> = [];
    const inserted: string[] = [];
    installFetch({
      '/api/chat': () => first.response,
      '/api/chat/insert': init => {
        inserted.push(JSON.parse(String(init?.body)).message);
        return new Promise<Response>(resolve => {
          resolvers.push(() => resolve(json(null, 204)));
        });
      },
    });
    render(<App />);
    await ready();
    send('original');
    await waitFor(() => expect(first.getReads()).toBe(2));

    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: 'first insert' } });
    fireEvent.keyDown(input, { key: 'Enter', ctrlKey: true });
    fireEvent.change(input, { target: { value: 'second insert' } });
    fireEvent.keyDown(input, { key: 'Enter', ctrlKey: true });

    expect(input.value).toBe('');
    expect(screen.getAllByRole('status', { name: 'Inserting message' })).toHaveLength(2);
    await waitFor(() => expect(inserted).toEqual(['first insert', 'second insert']));

    resolvers.forEach(done => done());
    first.finish(frame({ seq: 2, type: 'content_delta', text: 'Initial work' })
      + frame({ seq: 3, type: 'message_inserted', session_id: 's-1', message_id: 'ins-1', text: 'first insert' })
      + frame({ seq: 4, type: 'message_inserted', session_id: 's-1', message_id: 'ins-2', text: 'second insert' })
      + frame({ seq: 5, type: 'done', session_id: 's-1', text: 'Combined reply' }));
    await waitFor(() => expect(screen.getByTestId('message-list').textContent).toContain('Combined reply'));
    expect(screen.queryByRole('status', { name: 'Inserting message' })).toBeNull();
    expect(screen.getAllByTestId('user-message').map(el => el.textContent)).toEqual([
      expect.stringContaining('original'),
      expect.stringContaining('first insert'),
      expect.stringContaining('second insert'),
    ]);
    expect(screen.getAllByTestId('assistant-message')).toHaveLength(2);
  });

  it('moves pending inserts back into paused queue on cancel without error and supports Send queued', async () => {
    const first = deferredStream(frame({ seq: 1, type: 'start', turn_id: 76, session_id: 's-1' }));
    let requeued = false;
    let resumed = false;
    const resolvers: Array<() => void> = [];
    installFetch({
      '/api/chat': () => first.response,
      '/api/chat/insert': () => new Promise<Response>(resolve => {
        resolvers.push(() => resolve(json({ status: 'queued' }, 202)));
      }),
      'GET /api/chat/queue': () => json({
        active: null,
        waiting: requeued && !resumed ? [
          { turn_id: 81, session_id: 's-1', text: 'pending one' },
          { turn_id: 82, session_id: 's-1', text: 'pending two' },
        ] : [],
        paused: requeued && !resumed,
        revision: requeued ? 2 : 1,
        session_id: 's-1',
      }),
      'POST /api/chat/queue/resume': () => {
        resumed = true;
        return json({ active: null, waiting: [], paused: false, revision: 3, session_id: 's-1' });
      },
    });
    render(<App />);
    await ready();
    send('original');
    await waitFor(() => expect(first.getReads()).toBe(2));

    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: 'pending one' } });
    fireEvent.keyDown(input, { key: 'Enter', ctrlKey: true });
    fireEvent.change(input, { target: { value: 'pending two' } });
    fireEvent.keyDown(input, { key: 'Enter', ctrlKey: true });
    expect(screen.getAllByRole('status', { name: 'Inserting message' })).toHaveLength(2);

    requeued = true;
    first.finish(frame({ seq: 2, type: 'cancelled', session_id: 's-1' }));
    resolvers.forEach(done => done());

    await waitFor(() => expect(screen.getByRole('region', { name: 'Send queue' }).textContent).toContain('2 queued · paused'));
    expect(screen.queryByRole('status', { name: 'Inserting message' })).toBeNull();
    expect(screen.queryByTestId('error-banner')).toBeNull();
    expect(screen.getByRole('region', { name: 'Send queue' }).textContent).toContain('pending one');
    expect(screen.getByRole('region', { name: 'Send queue' }).textContent).toContain('pending two');

    fireEvent.click(screen.getByRole('button', { name: 'Send queued' }));
    await waitFor(() => expect(resumed).toBe(true));
  });

  it('restores the undone draft and pauses queued messages until the next explicit send', async () => {
    const sent: string[] = [];
    let undoConfirmed: boolean | undefined;
    const first = deferredStream(
      frame({ seq: 1, type: 'start', turn_id: 72, session_id: 's-1' })
      + frame({ seq: 2, type: 'message_saved', session_id: 's-1', message_id: 'm-original' }),
    );
    installFetch({
      '/api/chat': init => {
        sent.push(JSON.parse(String(init?.body)).message);
        return sent.length === 1 ? first.response : sse(frame({ seq: 1, type: 'done', text: 'Reply' }));
      },
      'POST /api/commands': init => {
        undoConfirmed = JSON.parse(String(init?.body)).confirmed;
        first.finish(frame({ seq: 3, type: 'cancelled', session_id: 's-1' }));
        return json(commandResult({ command: 'undo', intent: 'undo', session_id: 's-1', data: { restored: 'original question' }, refresh_history: true }));
      },
      '/api/sessions/s-1': () => json({ session_id: 's-1', title: 'Session', current: true, has_earlier: false, summary: null, items: [] }),
    });
    render(<App />);
    await ready();
    send('original question');
    await waitFor(() => expect(first.getReads()).toBe(2));
    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: 'queued question' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(screen.getByRole('region', { name: 'Send queue' }).textContent).toContain('queued question'));
    fireEvent.click(screen.getByRole('button', { name: 'Undo last turn' }));
    const undoConfirm = screen.getByRole('alertdialog', { name: 'Confirm undo last turn' });
    expect(document.activeElement).toBe(within(undoConfirm).getByRole('button', { name: 'Cancel' }));
    fireEvent.click(within(undoConfirm).getByRole('button', { name: 'Undo' }));
    await waitFor(() => expect(input.value).toBe('original question'));
    expect(undoConfirmed).toBe(true);
    expect(screen.getByRole('region', { name: 'Send queue' }).textContent).toContain('paused');
    fireEvent.change(input, { target: { value: 'edited question' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(sent).toEqual(['original question', 'edited question', 'queued question']));
  });

  it('targets only the saved latest message, keeps cancelled edits, and replaces it in one request', async () => {
    let sends = 0;
    const history = {
      session_id: 's-1', title: 'Repeated messages', current: true, has_earlier: false, summary: null,
      items: ['m-first', 'm-latest'].map(id => ({ id, role: 'user', content: 'old', at: '' })),
    };
    const calls = installFetch({
      '/api/sessions/s-1/switch': () => json({ session_id: history.session_id, title: history.title, history_version: 'v1', history }),
      '/api/sessions/s-1': () => json({
        ...history,
        items: sends ? [history.items[0], { ...history.items[1], id: 'm-new', content: 'revised' }, { ...history.items[1], id: 'a-new', role: 'assistant', content: 'answer', tool_calls: [] }] : history.items,
      }),
      '/api/sessions/s-1/messages/m-latest/draft': () => json({ text: 'old', attachments: [] }),
      '/api/chat': init => {
        expect(JSON.parse(String(init?.body)).message).toBe('revised');
        sends++;
        return sse(frame({ seq: 1, type: 'message_saved', message_id: 'm-new', session_id: 's-1' }) + frame({ seq: 2, type: 'done', text: 'answer' }));
      },
    });
    render(<App />);
    await ready();
    fireEvent.click(screen.getByTestId('session-s-1'));
    const edit = await screen.findByRole('button', { name: 'Edit and resend last message' });
    expect(screen.getAllByTestId('user-message')[1].contains(edit)).toBe(true);
    fireEvent.click(edit);
    fireEvent.change(await screen.findByRole('textbox', { name: 'Edit last message' }), { target: { value: 'cancelled' } });
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(sends).toBe(0);
    fireEvent.click(screen.getByRole('button', { name: 'Edit and resend last message' }));
    fireEvent.change(await screen.findByRole('textbox', { name: 'Edit last message' }), { target: { value: 'revised' } });
    fireEvent.click(screen.getByRole('button', { name: 'Resend' }));
    await waitFor(() => expect(sends).toBe(1));
    expect(calls).toContain('POST /api/chat?receipt=1&replace=m-latest');
    await screen.findByText('answer');
  });

  it('restores an existing session from the sidebar and hands off optimistic send bubbles', async () => {
    const history: HistoryResponse = {
      session_id: 's-1', title: 'Earlier chat', current: true, has_earlier: false, summary: null,
      items: [
        { id: 'u1', role: 'user', content: 'earlier question', at: '', reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
        { id: 'a1', role: 'assistant', content: 'earlier answer', at: '', reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false },
      ],
    };
    const calls = installFetch({
      'POST /api/sessions/s-1/switch?include_history=true': () => json(switchResponse(history)),
    });
    const baseFetch = window.fetch;
    let admit!: (r: Response) => void;
    let queue!: (r: Response) => void;
    let requestId = '';
    vi.stubGlobal('fetch', (url: string, init?: RequestInit) => {
      if (url === '/api/chat?receipt=1') {
        requestId = JSON.parse(String(init?.body)).submission_id;
        return new Promise<Response>(done => { admit = done; });
      }
      if (url === '/api/chat/queue' && requestId) return new Promise<Response>(done => { queue = done; });
      if (url.startsWith('/api/chat/turns/')) return new Promise<Response>(() => {});
      return baseFetch(url, init);
    });
    render(<App />);
    await ready();
    fireEvent.click(screen.getByTestId('session-s-1'));
    await waitFor(() => expect(screen.getByTestId('message-list').textContent).toContain('earlier answer'));
    expect(calls.filter(call => call.includes('/api/sessions/s-1'))).toEqual(['POST /api/sessions/s-1/switch?include_history=true']);

    send('Synthetic delayed delivery');
    const list = within(screen.getByTestId('message-list'));
    expect(list.getAllByText('Synthetic delayed delivery')).toHaveLength(1);
    expect(list.getByRole('status', { name: 'Sending message' })).toBeTruthy();
    await waitFor(() => expect(requestId).toBeTruthy());
    const receipt = { session_id: 's-1', turn_id: 7, submission_id: requestId, text: 'Synthetic delayed delivery' };
    await act(async () => admit(json(receipt, 202)));
    await act(async () => queue(json({ session_id: 's-1', active: receipt, waiting: [], paused: false, revision: 1 })));
    await waitFor(() => expect(list.getAllByTestId('assistant-message').length).toBeGreaterThanOrEqual(2));
  });

});

describe('Slash commands and shortcuts', () => {

  it('opens a session query while switching and reads the newly bound session only', async () => {
    installFetch();
    let finish!: () => void;
    const gate = new Promise<void>(resolve => { finish = resolve; });
    vi.spyOn(api, 'switchSession').mockImplementation(async id => { await gate; return switchResponse(sessionHistory(id)); });
    const run = vi.spyOn(api, 'runCommand').mockResolvedValue(commandResult({
      command: 'summary', intent: 'summary', message: 'Summary of the selected conversation',
    }));
    render(<App />);
    await ready();
    fireEvent.click(await screen.findByTestId('session-s-1'));
    send('/summary');
    expect(within(screen.getByRole('dialog', { name: 'Session summary' })).getByRole('status').textContent).toBe('Loading…');
    expect(run).not.toHaveBeenCalled();
    await act(async () => finish());
    expect(await screen.findByText('Summary of the selected conversation')).toBeTruthy();
    expect(run).toHaveBeenCalledWith(expect.objectContaining({ line: '/summary', session_id: 's-1' }));
  });

});

describe('Session archive', () => {
  const archiveList = 'GET /api/sessions?archived=true&limit=500';
  const archivedHistory = { session_id: 's-1', title: 'Earlier chat', items: [], current: false, has_earlier: false, summary: null };
  const archiveReads = {
    [archiveList]: () => json({ items: SESSIONS }),
    'GET /api/sessions/s-1?archived=true': () => json(archivedHistory),
  };
  async function askToArchive(id: string) {
    fireEvent.click(await screen.findByTestId('session-more-' + id));
    fireEvent.click(await screen.findByTestId('archive-' + id));
    return within(await screen.findByTestId('archive-confirm-overlay')).getByRole('alertdialog', { name: 'Archive conversation?' });
  }
  async function openArchivedChat() {
    fireEvent.click(screen.getByRole('button', { name: 'Archive' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Archive' }));
    fireEvent.click(await dialog.findByRole('button', { name: 'Earlier chat' }));
    return dialog;
  }
  async function openPurge() {
    const dialog = await openArchivedChat();
    fireEvent.click(dialog.getByRole('button', { name: 'Delete permanently…' }));
    await waitFor(() => expect((screen.getByRole('button', { name: 'Delete permanently' }) as HTMLButtonElement).disabled).toBe(false));
  }

  it('requires confirmation to permanently delete and retries when pending changes', async () => {
    let previews = 0;
    let deletions = 0;
    const calls = installFetch({
      ...archiveReads,
      '/api/sessions/s-1/deletion-preview': () => {
        previews++;
        return json({ pending: [{ id: 'p1', text: previews === 1 ? 'First draft' : 'Updated draft' }], revision: 'r' + previews });
      },
      'DELETE /api/sessions/s-1': () => ++deletions === 1
        ? json({ error: { code: 'pending_changed', message: 'Review the updated list.' } }, 409)
        : json({ session_id: 's-1', deleted: true }),
    });
    render(<App />);
    await ready();
    await openPurge();
    await screen.findByText('First draft');
    expect(document.activeElement).toBe(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByRole('button', { name: 'Delete permanently' }));
    await screen.findByText('Updated draft');
    fireEvent.click(screen.getByRole('button', { name: 'Delete permanently' }));
    await waitFor(() => expect(calls).toContain('DELETE /api/sessions/s-1?permanent=true&confirmed=true&pending_revision=r2'));
  });

  it('preserves local draft on external archive and reports active writer 409 errors', async () => {
    let moved = false;
    installFetch({
      'GET /api/chat/queue': () => json({ active: null, waiting: [], paused: false, revision: 0, session_id: moved ? null : 's-1', archived_session_id: moved ? 's-1' : undefined }),
      '/api/sessions': () => json({ items: moved ? [] : [{ ...SESSIONS[0], current: true }] }),
      'GET /api/sessions/s-1': () => json({ ...archivedHistory, current: true }),
      'POST /api/sessions/s-1/archive': () => json({ error: { code: 'session_protected', message: 'A background title task is running.' } }, 409),
    });
    render(<App />);
    await ready();
    await waitFor(() => expect(screen.getByTestId('session-s-1').getAttribute('aria-current')).toBeTruthy());
    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: 'Keep my unfinished message' } });
    fireEvent.click(within(await askToArchive('s-1')).getByRole('button', { name: 'Archive' }));
    await screen.findByText('A background title task is running.');
    expect(input.disabled).toBe(false);

    moved = true;
    fireEvent(document, new Event('visibilitychange'));
    await screen.findByText('This conversation was moved to Archive.', {}, { timeout: 5500 });
    expect(input.value).toBe('Keep my unfinished message');
  });

});

describe('Markdown safety', () => {
  it('does not render raw HTML or javascript links', () => {
    const { container } = render(<Markdown text={'<script>alert(1)</script>\n\n[bad](javascript:alert(1))'} />);
    expect(container.querySelector('script')).toBeNull();
    expect(container.querySelector('a')?.getAttribute('href') || '').not.toContain('javascript:');
  });
});
