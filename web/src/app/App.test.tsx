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

/** 拦截 POST /api/commands，同时保留 GET /api/commands 返回目录。 */
function spyCommands(respond: (body: { line: string; confirmed: boolean }) => CommandResponse) {
  const lines: string[] = [];
  const confirmed: boolean[] = [];
  const overrides: Record<string, (init?: RequestInit) => Response> = {
    '/api/commands': init => {
      if (init?.method !== 'POST') return json({ items: CATALOG });
      const body = JSON.parse(String(init.body ?? '{}')) as { line: string; confirmed: boolean };
      lines.push(body.line);
      confirmed.push(body.confirmed);
      return json(respond(body));
    },
  };
  return { lines, confirmed, overrides };
}

const ready = () => waitFor(() => expect(screen.getByTestId('composer-model-trigger').textContent).toContain('deepseek'));
const send = (text: string) => {
  fireEvent.change(screen.getByTestId('composer-input'), { target: { value: text } });
  fireEvent.click(screen.getByRole('button', { name: 'Send' }));
};

function captureScrolling() {
  const calls: { node: HTMLElement; options?: ScrollIntoViewOptions }[] = [];
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
    configurable: true,
    value(this: HTMLElement, options?: ScrollIntoViewOptions) { calls.push({ node: this, options }); },
  });
  return calls;
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, writable: true, value: () => {} });
  window.localStorage.clear();
  window.sessionStorage.clear();
  document.documentElement.removeAttribute('data-theme');
  Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 1024 });
});

describe('Web client interactions', () => {
  it('focuses the composer on desktop load/switch without stealing focus, and skips autofocus on touch', async () => {
    installFetch({ '/api/sessions/s-1/switch': () => json(switchResponse(sessionHistory('s-1'))) });
    const { unmount } = render(<App />);
    expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Message' }));
    await ready();
    fireEvent.click(screen.getByRole('button', { name: 'Open commands' }));
    const palette = await screen.findByPlaceholderText('Search commands');
    expect(document.activeElement).toBe(palette);
    fireEvent.keyDown(palette, { key: 'Escape' });

    fireEvent.click(await screen.findByTestId('session-s-1'));
    const titleInput = await screen.findByRole('textbox', { name: 'Conversation title' });
    expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Message' }));
    titleInput.focus();
    expect(document.activeElement).toBe(titleInput);
    unmount();

    const media = window.matchMedia;
    vi.spyOn(window, 'matchMedia').mockImplementation(query => ({
      ...media(query), matches: query === '(pointer: fine)' ? false : media(query).matches,
    }));
    render(<App />);
    expect(document.activeElement).toBe(document.body);
    await ready();
  });

  it('edits the selected title inline, previews it in the sidebar and saves to that session only', async () => {
    const titles: string[] = [];
    const calls = installFetch({
      '/api/sessions/s-1/switch': () => json(switchResponse(sessionHistory('s-1'))),
      'PUT /api/sessions/s-1/title': init => {
        titles.push(JSON.parse(String(init?.body)).title);
        return new Response(null, { status: 204 });
      },
    });
    render(<App />);
    await ready();
    const row = await screen.findByTestId('session-s-1');
    fireEvent.click(row);
    const input = await screen.findByRole<HTMLInputElement>('textbox', { name: 'Conversation title' });
    input.focus();
    fireEvent.change(input, { target: { value: 'Draft' } });
    expect(row.textContent).toBe('Draft');
    fireEvent.keyDown(input, { key: 'Escape' });
    expect(row.textContent).toBe('Earlier chat');
    input.focus();
    const full = '星'.repeat(79) + '🌙';
    fireEvent.change(input, { target: { value: full } });
    fireEvent.keyDown(input, { key: 'Enter' });
    const dialog = await screen.findByRole('alertdialog', { name: 'Rename session' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(input.readOnly).toBe(false));
    expect(titles).toEqual([full]);
    fireEvent.change(input, { target: { value: '   ' } });
    fireEvent.blur(input);
    expect(input.value).toBe(full);
    expect(calls.filter(call => call.startsWith('PUT '))).toHaveLength(1);
  });

  it('retains a failed title draft for retry and keeps late saves scoped when switching chats', async () => {
    const other = { ...SESSIONS[0], id: 's-2', title: 'Another chat' };
    let savedTitle = SESSIONS[0].title;
    installFetch({
      'GET /api/sessions': () => json({ items: [{ ...SESSIONS[0], title: savedTitle }, other] }),
      '/api/sessions/s-1/switch': () => json(switchResponse(sessionHistory('s-1'))),
      '/api/sessions/s-2/switch': () => json(switchResponse(sessionHistory('s-2'))),
    });
    let done!: () => void;
    const save = vi.spyOn(api, 'renameSession').mockRejectedValueOnce(new Error('Offline'))
      .mockImplementationOnce((_id, title) => new Promise(resolve => { done = () => { savedTitle = title; resolve(); }; }));
    try {
      render(<App />);
      await ready();
      fireEvent.click(await screen.findByTestId('session-s-1'));
      const input = await screen.findByRole<HTMLInputElement>('textbox', { name: 'Conversation title' });
      fireEvent.change(input, { target: { value: 'Retry this title' } });
      fireEvent.keyDown(input, { key: 'Enter' });
      let dialog = await screen.findByRole('alertdialog', { name: 'Rename session' });
      fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm' }));
      expect(await screen.findByText('Offline', { selector: '[role="alert"]' })).toBeTruthy();
      expect(input.value).toBe('Retry this title');
      input.focus();
      fireEvent.keyDown(input, { key: 'Enter' });
      dialog = await screen.findByRole('alertdialog', { name: 'Rename session' });
      fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm' }));
      fireEvent.click(screen.getByTestId('session-s-2'));
      await act(async () => done());
      expect(screen.getByTestId('session-s-1').textContent).toBe('Retry this title');
      expect(screen.getByRole<HTMLInputElement>('textbox', { name: 'Conversation title' }).value).toBe('Another chat');
      expect(save.mock.calls).toEqual([['s-1', 'Retry this title'], ['s-1', 'Retry this title']]);
    } finally { save.mockRestore(); }
  });

  it('polls queue every 10s when idle, 1s while replying, and suspends while hidden', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    try {
      let replying: string[] = [];
      const calls = installFetch({
        'GET /api/chat/queue': () => json({ session_id: null, active: null, waiting: [], paused: false, revision: 0, replying_session_ids: replying }),
      });
      const reads = () => calls.filter(call => call === 'GET /api/chat/queue').length;
      const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
      const setVisibility = (value: 'visible' | 'hidden') => {
        Object.defineProperty(document, 'visibilityState', { value, configurable: true });
        fireEvent(document, new Event('visibilitychange'));
      };
      render(<App />);
      await advance(0);
      const initial = reads();
      expect(initial).toBeGreaterThan(0);
      await advance(9999);
      expect(reads()).toBe(initial);
      replying = ['s-1'];
      await advance(1);
      expect(reads()).toBe(initial + 1);
      await advance(999);
      expect(reads()).toBe(initial + 1);
      replying = [];
      await advance(1);
      expect(reads()).toBe(initial + 2);

      setVisibility('hidden');
      await advance(30000);
      expect(reads()).toBe(initial + 2);
      setVisibility('visible');
      expect(reads()).toBe(initial + 3);
    } finally {
      Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
      vi.useRealTimers();
    }
  });

  it('marks all replying chats in the sidebar, including a new chat from another view', async () => {
    let replying: string[] = [];
    let rows = SESSIONS;
    let selected: string | null = null;
    const idle = { ...SESSIONS[0], id: 's-idle', title: 'Quiet chat' };
    installFetch({
      'GET /api/sessions': () => json({ items: [...rows, idle] }),
      'GET /api/chat/queue': () => json({ session_id: selected, active: null, waiting: [], paused: false, revision: 0, replying_session_ids: replying }),
      '/api/sessions/s-idle/switch': () => { selected = idle.id; return json(switchResponse(sessionHistory(selected))); },
    });
    render(<App />);
    await ready();
    const dot = (id: string) => within(screen.getByTestId('session-' + id)).queryByRole('img', { name: 'Generating a reply' });
    rows = [...SESSIONS, { ...SESSIONS[0], id: 's-2', title: 'Other chat' }];
    replying = ['s-1', 's-2'];
    fireEvent(document, new Event('visibilitychange'));
    await waitFor(() => { expect(dot('s-1')).toBeTruthy(); expect(dot('s-2')).toBeTruthy(); }, { timeout: 2500 });
    fireEvent.click(screen.getByTestId('session-s-idle'));
    await waitFor(() => expect(screen.getByTestId('session-s-idle').getAttribute('aria-current')).toBe('page'));
    expect(dot('s-idle')).toBeNull();
    replying = [];
    await waitFor(() => expect(dot('s-2')).toBeNull(), { timeout: 2500 });
  });

  it('shows context usage next to Send, keeps level while loading, and resets on New chat', async () => {
    const sessions = [
      { ...SESSIONS[0], id: 's-1', title: 'Earlier chat' },
      { ...SESSIONS[0], id: 's-9', title: 'Nine percent' },
    ];
    let releaseEstimate!: () => void;
    const delayed = new Promise<void>(resolve => { releaseEstimate = resolve; });
    vi.stubGlobal('fetch', async (url: string) => {
      const route = new URL(url, 'http://localhost');
      switch (route.pathname) {
        case '/api/health': return json(HEALTH);
        case '/api/sessions': return json({ items: sessions });
        case '/api/commands': return json({ items: CATALOG });
        case '/api/context-usage': {
          const id = route.searchParams.get('session_id');
          if (id === 's-9') await delayed;
          return json({ session_id: id, used: id === 's-1' ? 2400 : id === 's-9' ? 360 : 0, limit: 4000, compact_threshold: 0.8 });
        }
        case '/api/sessions/s-1/switch': return json(switchResponse(sessionHistory('s-1')));
        case '/api/sessions/s-9/switch': return json(switchResponse(sessionHistory('s-9')));
        default: return json({}, 404);
      }
    });
    render(<App />);
    await screen.findByRole('button', { name: 'Context estimate: 0 / 4,000 tokens (0%)' });
    fireEvent.click(screen.getByTestId('session-s-1'));
    await screen.findByRole('button', { name: 'Context estimate: 2,400 / 4,000 tokens (60%)' });

    fireEvent.click(screen.getByTestId('session-s-9'));
    const loading = await screen.findByRole('button', { name: /Context estimate: Loading estimate/ });
    expect(loading.textContent).toBe('60%');
    await act(async () => releaseEstimate());
    await screen.findByRole('button', { name: 'Context estimate: 360 / 4,000 tokens (9%)' });

    vi.spyOn(api, 'createSession').mockResolvedValue({ session_id: null, title: 'New chat' });
    fireEvent.click(screen.getByRole('button', { name: /^New chat/ }));
    expect(screen.getByRole('button', { name: /Context estimate/ }).textContent).toBe('0%');
  });

  it('sends a message and streams markdown with collapsible thinking and grouped tool calls', async () => {
    installFetch({
      '/api/chat': () => sse(
        frame({ seq: 1, type: 'start', turn_id: 7, session_id: 's-2' }),
        frame({ seq: 2, type: 'reasoning_delta', text: 'line one\nline two', phase: 1 }),
        frame({ seq: 3, type: 'reasoning_end', text: 'line one\nline two', seconds: 1.5, phase: 1 }),
        frame({ seq: 4, type: 'tool_start', name: 'recall' }),
        frame({ seq: 5, type: 'tool_end', name: 'recall', text: 'one fact' }),
        frame({ seq: 6, type: 'tool_start', name: 'search' }),
        frame({ seq: 7, type: 'tool_end', name: 'search', text: 'two hits' }),
        frame({ seq: 8, type: 'content_delta', text: 'Hello **world**' }),
        frame({ seq: 9, type: 'done', text: 'Hello **world**', turn_id: 7, session_id: 's-2' }),
      ),
    });
    render(<App />);
    await ready();
    expect(screen.getByTestId('message-list').closest('.is-empty')).not.toBeNull();
    send('hi');
    await waitFor(() => expect(screen.getByTestId('assistant-message').querySelector('strong')?.textContent).toBe('world'));
    expect(screen.queryByTestId('thinking-body')).toBeNull();
    fireEvent.click(within(screen.getByTestId('thinking')).getByRole('button', { name: /Expand/ }));
    expect(screen.getByTestId('thinking-body').textContent).toContain('line one');
    const group = screen.getByTestId('tool-group');
    expect(group.textContent).toContain('2 tool calls');
    expect(screen.queryByTestId('tool-group-body')).toBeNull();
    fireEvent.click(within(group).getByRole('button'));
    expect(screen.getByTestId('tool-group-body').textContent).toContain('one fact');
    expect(screen.getByTestId('tool-group-body').textContent).toContain('two hits');
  });

  it('moves the saved session to the top while its reply is still running', async () => {
    const old = { ...SESSIONS[0], current: true };
    const recent = { ...SESSIONS[0], id: 's-2', title: 'More recent' };
    let saved = false;
    const stream = deferredStream();
    const wrapped = {
      ok: true,
      body: {
        getReader: () => {
          const inner = stream.response.body!.getReader();
          return {
            read: async () => {
              if (!saved) {
                saved = true;
                return { done: false, value: encoder.encode(frame({ seq: 1, type: 'message_saved', session_id: old.id })) };
              }
              return inner.read();
            },
            releaseLock: () => inner.releaseLock(),
          };
        },
      },
    } as unknown as Response;
    installFetch({
      '/api/sessions': () => json({ items: saved ? [old, recent] : [recent, old] }),
      '/api/sessions/s-1': () => json({ session_id: old.id, items: [], title: old.title, current: true }),
      '/api/chat': () => wrapped,
    });
    render(<App />);
    await ready();
    const sidebar = within(screen.getByTestId('sidebar'));
    await waitFor(() => expect(sidebar.getAllByTestId(/^session-/)[0].dataset.testid).toBe('session-s-2'));
    send('Continue the older chat');
    await waitFor(() => expect(sidebar.getAllByTestId(/^session-/)[0].dataset.testid).toBe('session-s-1'));
    expect(screen.getByRole('button', { name: 'Stop' })).toBeTruthy();
    stream.finish(frame({ seq: 2, type: 'done', text: 'Finished', session_id: old.id }));
    await screen.findByRole('button', { name: 'Send' });
  });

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

  it('shows a queued send immediately in the send queue without flashing a chat bubble', async () => {
    const stream = deferredStream(frame({ seq: 1, type: 'start', turn_id: 81, session_id: 's-1' }));
    installFetch({ '/api/chat': () => stream.response });
    const baseFetch = globalThis.fetch;
    let receiptCalls = 0;
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
      if (url.startsWith('/api/chat?') && init?.method === 'POST') {
        receiptCalls += 1;
        if (receiptCalls >= 2) await gate;
      }
      return baseFetch(url as never, init);
    });
    render(<App />);
    await ready();
    send('original question');
    await waitFor(() => expect(stream.getReads()).toBe(2));

    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: 'queued while busy' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    // POST /api/chat 尚未返回时，消息已经直接出现在排队条里，不会先闪成聊天线程里的用户气泡。
    const item = screen.getByTestId('queued-item-1');
    expect(item.textContent).toContain('queued while busy');
    expect(item.dataset.pending).toBe('true');
    expect(screen.getAllByTestId('user-message').some(el => el.textContent?.includes('queued while busy'))).toBe(false);
    expect(input.value).toBe('');

    release();
    await waitFor(() => expect(item.dataset.pending).toBeUndefined());
    // 服务器确认同一提交 ID 后沿用同一个队列节点，不重播入场动画也不产生重复项。
    expect(screen.getByTestId('queued-item-1')).toBe(item);
    expect(screen.getAllByTestId('queued-item-1')).toHaveLength(1);
    expect(screen.getAllByTestId('user-message').some(el => el.textContent?.includes('queued while busy'))).toBe(false);

    stream.finish(frame({ seq: 2, type: 'done', session_id: 's-1', text: 'First reply' }));
    await waitFor(() => expect(screen.getByTestId('message-list').textContent).toContain('First reply'));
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

  it.each([
    { name: 'API error', handler: () => json({ error: { code: 'model_error', message: 'Model unavailable' } }, 500), expected: 'Model unavailable' },
    { name: 'network error', handler: () => { throw new TypeError('Failed to fetch'); }, expected: 'Network error' },
  ])('surfaces a browser-safe failure on $name', async ({ handler, expected }) => {
    installFetch({ '/api/chat': handler });
    render(<App />);
    await ready();
    send('hi');
    const row = within(screen.getByTestId('user-message'));
    expect(await row.findByRole('button', { name: 'Retry delivery' })).toBeTruthy();
    expect(row.getByRole('status').textContent).toContain(expected);
  });

  it('toggles desktop/mobile sidebar and folds automatically when resizing across phone width', async () => {
    installFetch();
    render(<App />);
    await ready();
    fireEvent.click(screen.getByRole('button', { name: 'Close sessions' }));
    await waitFor(() => expect(window.localStorage.getItem('syvrio.sidebar')).toBe('closed'));
    fireEvent.click(screen.getByRole('button', { name: 'Open sessions' }));
    await waitFor(() => expect(screen.getByTestId('sidebar').className).toContain('open'));

    Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 375 });
    fireEvent(window, new Event('resize'));
    await waitFor(() => expect(screen.getByTestId('sidebar').className).not.toContain('open'));
    fireEvent.click(screen.getByRole('button', { name: 'Open sessions' }));
    expect(screen.getByTestId('sidebar-scrim').dataset.open).toBe('true');
    fireEvent.click(screen.getByTestId('sidebar-scrim'));
    expect(screen.getByTestId('sidebar').hasAttribute('inert')).toBe(true);

    Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 1024 });
    fireEvent(window, new Event('resize'));
    await waitFor(() => expect(screen.getByTestId('sidebar').className).toContain('open'));
  });
});

describe('Slash commands and shortcuts', () => {
  it('opens pending from the top bar and only saves unchanged text after an explicit choice', async () => {
    const row = { id: 'p-review', topic: 'work', question: 'Keep it?', text: 'Full text\nSecond line' };
    const pending = (rows: typeof row[], extra = {}) => commandResult({
      command: 'pending', intent: 'pending', data: { kind: 'pending', rows, count: rows.length, ...extra },
    });
    const spy = spyCommands(body => body.line === '/pending' ? pending([row])
      : body.confirmed ? pending([]) : pending([row], { edit_id: row.id }));
    installFetch(spy.overrides);
    render(<App />);
    await ready();
    send('/pending edit p-review');
    const dialog = within(await screen.findByRole('dialog', { name: 'Inbox' }));
    expect((dialog.getByRole('textbox', { name: 'Edit candidate' }) as HTMLTextAreaElement).value).toBe(row.text);
    fireEvent.click(dialog.getByRole('button', { name: 'Save and approve' }));
    expect(dialog.getByText('No changes. Save the original text to memory?')).toBeTruthy();
    expect(document.activeElement).toBe(dialog.getByRole('button', { name: 'Back' }));
    fireEvent.click(dialog.getByRole('button', { name: 'Back' }));
    fireEvent.click(dialog.getByRole('button', { name: 'Save and approve' }));
    fireEvent.click(dialog.getByRole('button', { name: 'Save unchanged' }));
    expect(await dialog.findByText('No pending candidates')).toBeTruthy();
    expect(spy.confirmed).toEqual([false, true]);
  });

  it('ignores stale responses across reopened Pending, Dream, and deferred session queries', async () => {
    installFetch();
    const fetchOther = globalThis.fetch;
    const pendingReplies: ((response: Response) => void)[] = [];
    let finishDream!: (response: Response) => void;
    vi.stubGlobal('fetch', (url: string, init?: RequestInit) => {
      if (url.startsWith('/api/pending?')) return new Promise<Response>(resolve => pendingReplies.push(resolve));
      if (url === '/api/commands' && init?.method === 'POST') return new Promise<Response>(resolve => { finishDream = resolve; });
      return fetchOther(url, init);
    });
    render(<App />);
    await ready();

    fireEvent.click(screen.getByRole('button', { name: 'Open pending review' }));
    const first = await screen.findByRole('dialog', { name: 'Inbox' });
    await waitFor(() => expect(pendingReplies).toHaveLength(1));
    fireEvent.keyDown(first, { key: 'Escape' });
    await act(async () => pendingReplies[0](json({ items: [{ id: 'test', topic: 'test', text: 'Stale' }], total: 1, next: null })));
    expect(screen.queryByRole('dialog', { name: 'Inbox' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Open pending review' }));
    const second = await screen.findByRole('dialog', { name: 'Inbox' });
    await waitFor(() => expect(pendingReplies).toHaveLength(2));
    await act(async () => pendingReplies[1](json({ items: [{ id: 'cur', topic: 'test', text: 'Current candidate' }], total: 1, next: null })));
    expect(await within(second).findByText('Current candidate')).toBeTruthy();
    fireEvent.keyDown(second, { key: 'Escape' });

    send('/dream status');
    const dream = await screen.findByRole('dialog', { name: 'Dream' });
    expect(within(dream).getByRole('status').textContent).toBe('Checking status…');
    fireEvent.keyDown(dream, { key: 'Escape' });
    fireEvent.click(screen.getByRole('button', { name: 'Open settings' }));
    await act(async () => finishDream(json(commandResult({ command: 'dream', intent: 'dream', data: { kind: 'dream', state: 'idle', rows: [] } }))));
    expect(await screen.findByRole('dialog', { name: 'Settings' })).toBeTruthy();
    expect(screen.queryByRole('dialog', { name: 'Dream' })).toBeNull();
  });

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

  it('opens inference review before the response, retries in place, and ignores a stale refresh', async () => {
    installFetch();
    const other = globalThis.fetch;
    const replies: ((response: Response) => void)[] = [];
    vi.stubGlobal('fetch', (url: string, init?: RequestInit) =>
      url.startsWith('/api/inferences?') ? new Promise<Response>(resolve => replies.push(resolve)) : other(url, init));
    const reply = (labels: string[]) => json({
      items: labels.map(text => ({ id: text, text, topic: 'test', status: 'confirmed' })), total: labels.length, next: null,
    });
    render(<App />);
    await ready();
    const open = async (requests: number) => {
      send('/inferences');
      const dialog = await screen.findByRole('dialog', { name: 'Documents' });
      await waitFor(() => expect(replies).toHaveLength(requests));
      return dialog;
    };
    const first = await open(1);
    await act(async () => replies[0](json({ error: { code: 'failed', message: 'Read failed' } }, 500)));
    expect(await within(first).findByRole('alert')).toHaveProperty('textContent', 'Read failed');
    fireEvent.click(within(first).getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(replies).toHaveLength(2));
    await act(async () => replies[1](reply(['Loaded inference'])));
    expect(await within(first).findByText('Loaded inference')).toBeTruthy();
    fireEvent.keyDown(first, { key: 'Escape' });
    const second = await open(3);
    fireEvent.keyDown(second, { key: 'Escape' });
    const third = await open(4);
    await act(async () => replies[3](reply([])));
    await act(async () => replies[2](reply(['Late response'])));
    expect(within(third).queryByText('Late response')).toBeNull();
  });

  it('combines inference status and search over the full list', async () => {
    const rows = Array.from({ length: 26 }, (_, i) => ({
      id: `inf-${i}`, topic: 'profile', status: i < 24 ? 'confirmed' : 'deprecated', text: `Synthetic row ${i}`,
    }));
    installFetch();
    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', (url: string, init?: RequestInit) => {
      if (url.startsWith('/api/inferences?')) {
        const params = new URLSearchParams(url.split('?')[1]);
        const status = params.get('status') ?? '';
        const q = (params.get('q') ?? '').trim().toLowerCase();
        const filtered = rows.filter(row => (!status || row.status === status) && (!q || row.id.toLowerCase().includes(q) || row.text.toLowerCase().includes(q)));
        return Promise.resolve(json({ items: filtered, total: filtered.length, next: null }));
      }
      return baseFetch(url, init);
    });
    render(<App />);
    await ready();
    send('/inferences');
    const dialog = within(await screen.findByRole('dialog', { name: 'Documents' }));
    const list = within(await dialog.findByRole('group', { name: 'Inferences' }));
    expect(list.getAllByRole('article')).toHaveLength(24);
    fireEvent.click(dialog.getByRole('button', { name: 'Deprecated' }));
    await waitFor(() => expect(list.getAllByRole('article')).toHaveLength(2));
    fireEvent.change(dialog.getByRole('searchbox', { name: 'Search inferences' }), { target: { value: 'INF-25' } });
    await waitFor(() => expect(list.getAllByRole('article')).toHaveLength(1));
    fireEvent.change(dialog.getByRole('searchbox', { name: 'Search inferences' }), { target: { value: 'missing' } });
    expect(await dialog.findByText('No matches.')).toBeTruthy();
  });

  it('opens a matching conversation in one click and keeps the sidebar search', async () => {
    const hit = { session_id: 's-1', message_id: 'm-2', title: 'Earlier chat', role: 'user', excerpt: 'locker B-417' };
    const history: HistoryResponse = {
      session_id: hit.session_id, title: hit.title, current: true, has_earlier: false, summary: null,
      items: [{ id: hit.message_id, role: 'user', content: 'The blue locker B-417 was reserved.', at: '', reasoning: null, tool_calls: [], tool_name: null, tool_ok: null, interrupted: false }],
    };
    installFetch({
      'GET /api/sessions/search?q=locker': () => json({ results: [hit] }),
      'POST /api/sessions/s-1/switch?include_history=true': () => json(switchResponse(history)),
    });
    render(<App />);
    await ready();
    const panel = within(screen.getByTestId('sidebar'));
    const toggle = panel.getByRole('button', { name: 'Search chats' });
    fireEvent.click(toggle);
    fireEvent.change(panel.getByRole('searchbox'), { target: { value: 'locker' } });
    const result = await panel.findByRole('button', { name: /Earlier chat.*locker.*B-417/ });
    fireEvent.click(result);
    expect(await within(screen.getByTestId('message-list')).findByText('The blue locker B-417 was reserved.')).toBeTruthy();
    expect(panel.getByRole<HTMLInputElement>('searchbox').value).toBe('locker');
    fireEvent.keyDown(result, { key: 'Escape' });
    expect(panel.queryByRole('searchbox')).toBeNull();
    expect(document.activeElement).toBe(toggle);
  });

  it('selects a pending candidate once, views evidence, edits, and refreshes after confirmed writes', async () => {
    const first = { id: 'p-1', text: 'First candidate\nSecond line', topic: 'food', question: 'Check the wording' };
    const second = { id: 'p-2', text: 'Another candidate', topic: 'food', question: '' };
    const requests: { line: string; confirmed: boolean; pending_text?: string }[] = [];
    let fail = true;
    const evidence = vi.fn(() => json({ state: 'found', related: [], source: { title: 'Earlier chat', at: '', archived: false, content: 'Exact source wording.' } }));
    installFetch({
      '/api/pending/p-1/evidence': evidence,
      'POST /api/commands': init => {
        const body = JSON.parse(String(init?.body)) as (typeof requests)[number];
        requests.push(body);
        const pending = (rows: (typeof first)[]) => commandResult({ command: 'pending', intent: 'pending', data: { kind: 'pending', rows, count: rows.length } });
        if (body.line === '/pending') return json(pending([first, second]));
        if (body.line === '/pending edit p-1' && fail) { fail = false; return json(commandResult({ command: 'pending', status: 'error', message: 'Write failed' })); }
        return json(pending(body.line === '/pending edit p-1' ? [second] : []));
      },
    });
    render(<App />);
    await ready();
    send('/pending');
    const dialog = within(await screen.findByRole('dialog', { name: 'Inbox' }));
    const list = within(dialog.getByRole('group', { name: 'Candidates' }));
    // 单列卡片直接展示完整正文；来源默认折叠，展开前不请求。
    const cards = list.getAllByRole('article');
    expect(cards).toHaveLength(2);
    expect(cards[0].querySelector('.pending-text')?.textContent).toBe('First candidate\nSecond line');
    expect(evidence).not.toHaveBeenCalled();
    fireEvent.click(within(list.getAllByRole('article')[0]).getByRole('button', { name: 'View source' }));
    expect(await dialog.findByText('Exact source wording.')).toBeTruthy();
    // 点击正文进入原地编辑，保存走向下二次确认。
    fireEvent.click(within(list.getAllByRole('article')[0]).getByRole('button', { name: 'Edit' }));
    const editor = dialog.getByRole('textbox', { name: 'Edit candidate' }) as HTMLTextAreaElement;
    fireEvent.change(editor, { target: { value: 'Revised preference\nWith a note' } });
    fireEvent.click(dialog.getByRole('button', { name: 'Save and approve' }));
    fireEvent.click(dialog.getByRole('button', { name: 'Confirm' }));
    expect((await dialog.findByRole('alert')).textContent).toBe('Write failed');
    fireEvent.click(dialog.getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(list.getAllByRole('article')).toHaveLength(1));
    expect(requests[2]).toMatchObject({ line: '/pending edit p-1', confirmed: true, pending_text: 'Revised preference\nWith a note' });
    // 剩下的一条直接拒绝：拒绝走向下二次确认。
    fireEvent.click(dialog.getByRole('button', { name: 'Reject' }));
    fireEvent.click(dialog.getByRole('button', { name: 'Confirm' }));
    expect(await dialog.findByText('No pending candidates')).toBeTruthy();
  });

  it('edits an inference with the TUI keys and keeps the response in review', async () => {
    const resolves: { action: string; text?: string; confirmed: boolean }[] = [];
    installFetch({
      'GET /api/inferences': () => json({ items: [{ id: 'inf-example', topic: 'profile', status: 'confirmed', text: 'Original draft.' }], total: 1, next: null }),
      'POST /api/inferences/inf-example/resolve': init => {
        resolves.push(JSON.parse(String(init?.body)));
        return json({ status: 'ok', id: 'inf-updated', status_after: 'confirmed' });
      },
    });
    render(<App />);
    await ready();
    send('/inferences');
    const surface = await screen.findByRole('dialog', { name: 'Documents' });
    const dialog = within(surface);
    await dialog.findByText('Original draft.');
    fireEvent.keyDown(surface, { key: 'ArrowDown' });
    fireEvent.keyDown(document.activeElement!, { key: 'e' });
    const input = dialog.getByRole('textbox', { name: 'Edit inference' }) as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: 'Edited\nwith a second line' } });
    fireEvent.keyDown(input, { key: 's', ctrlKey: true });
    expect(resolves).toHaveLength(0);
    fireEvent.click(dialog.getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(resolves).toEqual([{ action: 'edit', text: 'Edited\nwith a second line', confirmed: true }]));
  });

  it('checks once for /update and requires a separate confirmation to install', async () => {
    const spy = spyCommands(body => body.line === '/update' ? commandResult({ status: 'client', command: 'update', intent: 'open_update' }) : commandResult());
    const calls = installFetch({
      ...spy.overrides,
      '/api/update/status': () => json({ state: 'idle', message: '' }),
      'GET /api/update': () => json({ current: '1.0.0', latest: '1.0.1', available: true, managed: true, state: 'idle', message: '' }),
    });
    render(<App />);
    await ready();
    send('/update');
    const about = await screen.findByTestId('settings-about');
    fireEvent.click(await within(about).findByRole('button', { name: 'Install 1.0.1' }));
    const prompt = within(screen.getByRole('alertdialog'));
    expect(prompt.getByText(/from 1\.0\.0 to 1\.0\.1/)).toBeTruthy();
    fireEvent.click(prompt.getByRole('button', { name: 'Cancel' }));
    expect(calls).not.toContain('POST /api/update');
    expect(calls.filter(call => call === 'GET /api/update')).toHaveLength(1);
  });

  it('opens /sessions (with archive & new chat) and /help in modals', async () => {
    const spy = spyCommands(body => body.line === '/sessions'
      ? commandResult({ status: 'client', command: 'sessions', intent: 'open_sessions' })
      : commandResult({ command: 'help', intent: 'help' }));
    const calls = installFetch(spy.overrides);
    render(<App />);
    await ready();
    send('/sessions');
    const dialog = await screen.findByRole('dialog', { name: 'Sessions' });
    fireEvent.keyDown(dialog, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(within(dialog).getByRole('button', { name: 'Earlier chat' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Browse archive' }));
    const archive = await screen.findByRole('dialog', { name: 'Archive' });
    expect(await within(archive).findByText('Earlier chat')).toBeTruthy();
    fireEvent.keyDown(archive, { key: 'Escape' });

    send('/sessions');
    fireEvent.click(within(await screen.findByRole('dialog', { name: 'Sessions' })).getByRole('button', { name: 'New chat' }));
    await waitFor(() => expect(calls).toContain('POST /api/sessions'));
    send('/help');
    expect(await screen.findByRole('dialog', { name: 'Command palette' })).toBeTruthy();
  });

  it('opens full thinking/context settings and /status → Review pending', async () => {
    const spy = spyCommands(({ line }) => commandResult({
      command: line.slice(1).split(' ')[0],
      data: line === '/think' ? { current: 'auto', options: ['auto', 'high', 'custom'] }
        : line === '/context' ? { current: 60000, options: [60000, 90000], minimum: 50000 }
          : line === '/status' ? { status: { pending_review: 0 } }
            : { kind: 'pending', rows: [], count: 0 },
      message: 'Settings saved.',
    }));
    installFetch(spy.overrides);
    render(<App />);
    await ready();
    send('/think');
    let dialog = await screen.findByRole('dialog', { name: 'Settings' });
    fireEvent.click(await within(dialog).findByRole('button', { name: 'custom' }));
    await waitFor(() => expect(spy.lines).toContain('/think custom'));
    fireEvent.keyDown(dialog, { key: 'Escape' });
    send('/context');
    dialog = await screen.findByRole('dialog', { name: 'Settings' });
    fireEvent.change(within(dialog).getByRole('spinbutton', { name: 'Custom budget' }), { target: { value: '75751' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Apply' }));
    const contextConfirm = within(dialog).getByRole('alertdialog', { name: 'Confirm custom context window' });
    expect(within(contextConfirm).getByText('Set context window to 75,751 tokens?')).toBeTruthy();
    expect(spy.lines).not.toContain('/context 75751');
    fireEvent.click(within(contextConfirm).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(spy.lines).toContain('/context 75751'));
    fireEvent.keyDown(dialog, { key: 'Escape' });

    send('/status');
    fireEvent.click(within(await screen.findByRole('dialog', { name: 'Session status' })).getByRole('button', { name: 'Review pending' }));
    expect(await screen.findByRole('dialog', { name: 'Inbox' })).toBeTruthy();
  });

  it('completes by prefix, Tab and Enter and scrolls palette/suggestions with arrows', async () => {
    const spy = spyCommands(body => commandResult({ command: 'model', intent: 'model', message: `ran ${body.line}` }));
    const calls = installFetch(spy.overrides);
    render(<App />);
    await ready();
    const scrollCalls = captureScrolling();
    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '/mod' } });
    fireEvent.keyDown(input, { key: 'Tab' });
    expect(input.value).toBe('/model');
    fireEvent.change(input, { target: { value: '/model ' } });
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    expect(scrollCalls.length).toBeGreaterThan(0);
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(input.value.trim()).toBe('/model refresh');
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(spy.lines).toEqual(['/model refresh']));
    expect((await screen.findByRole('dialog', { name: 'Model' })).textContent).toContain('ran /model refresh');
    expect(calls.some(entry => entry.split('?')[0] === 'POST /api/chat')).toBe(false);

    fireEvent.click(screen.getByTestId('commands-toggle'));
    const paletteInput = screen.getByTestId('palette-input');
    fireEvent.change(paletteInput, { target: { value: 'e' } });
    const before = scrollCalls.length;
    fireEvent.keyDown(paletteInput, { key: 'ArrowDown' });
    expect(scrollCalls.length).toBeGreaterThan(before);
  });

  it('reveals Dream actions after a space and submits the parent after confirmation', async () => {
    const spy = spyCommands(({ confirmed }) => commandResult({
      command: 'dream', intent: 'dream', status: confirmed ? 'ok' : 'confirm_required',
      message: confirmed ? 'Dream submitted and queued.' : 'Start Dream?',
    }));
    installFetch(spy.overrides);
    render(<App />);
    await ready();
    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '/dr' } });
    fireEvent.click(screen.getByRole('option', { name: /Update your profile/ }));
    expect(input.value).toBe('/dream');
    fireEvent.change(input, { target: { value: '/dream ' } });
    expect(screen.getAllByRole('option')).toHaveLength(2);
    fireEvent.keyDown(input, { key: 'Enter' });
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Confirm' }));
    await screen.findByText('Dream submitted and queued.');
    expect(spy.confirmed).toEqual([false, true]);
  });

  it('opens Documents (Topics, Profile, editable Inferences) in one window', async () => {
    const topic = 'garden/seed-notes';
    const row = { id: 'inf-review', topic: 'general', status: 'confirmed', text: 'Original inference.' };
    const resolved: { action: string; text?: string; confirmed: boolean }[] = [];
    const spy = spyCommands(({ line }) => {
      if (line === '/topics') return commandResult({ command: 'topics', intent: 'topics', data: { topics: [{ topic, title: 'Seed notes', entries: 1 }] } });
      if (line === '/profile') return commandResult({ command: 'profile', intent: 'profile', message: '# Published profile', data: { fact_count: 1 } });
      return commandResult();
    });
    const calls = installFetch({
      ...spy.overrides,
      '/api/memories': () => Response.json({ entries: [{ id: 'mem-seed', topic, revision: 1, text: 'Sow after frost.' }], next: null }),
      'GET /api/inferences': () => json({ items: [row], total: 1, next: null }),
      'POST /api/inferences/inf-review/resolve': init => {
        resolved.push(JSON.parse(String(init?.body)));
        return json({ status: 'ok', id: 'inf-review-2', status_after: 'confirmed' });
      },
    });
    render(<App />);
    await ready();
    fireEvent.click(screen.getByRole('button', { name: 'Read documents' }));
    const dialog = await screen.findByRole('dialog', { name: 'Documents' });
    // 主题卡片默认折叠，展开后按主题懒加载；收起再展开沿用已加载内容，不重复请求。
    const toggle = await within(dialog).findByRole('button', { name: /Seed notes/ });
    fireEvent.click(toggle);
    await within(dialog).findByText('Sow after frost.');
    expect(calls).toContain('GET /api/memories?topic=garden%2Fseed-notes&q=&after=&limit=25');
    fireEvent.click(toggle);
    fireEvent.click(toggle);
    expect(within(dialog).getByText('Sow after frost.')).toBeTruthy();
    expect(calls.filter(entry => entry.startsWith('GET /api/memories?topic='))).toHaveLength(1);

    fireEvent.click(within(dialog).getByRole('tab', { name: 'Profile' }));
    await within(dialog).findByRole('heading', { name: 'Published profile' });
    fireEvent.click(within(dialog).getByRole('tab', { name: 'Inferences' }));
    // 单列卡片直接展示正文，点击正文原地编辑。
    fireEvent.click(await within(dialog).findByRole('button', { name: 'Edit' }));
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Edit inference' }), { target: { value: 'Corrected inference.' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save correction' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(resolved).toEqual([{ action: 'edit', text: 'Corrected inference.', confirmed: true }]));
  });

  it.each(['/', '/ne', '/dream r', '/Dr', '/dream r '])('keeps incomplete command %s in the composer on Enter and Send', async line => {
    const spy = spyCommands(() => commandResult());
    const calls = installFetch(spy.overrides);
    render(<App />);
    await ready();
    const input = screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Message' });
    fireEvent.change(input, { target: { value: line } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(screen.getByText('Complete the command before sending.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    expect(input.value).toBe(line);
    expect(spy.lines).toEqual([]);
    expect(calls).not.toContain('POST /api/chat');
  });

  it.each(['/nope', '/dream 1', '/dream resume', '/dream cancel', '/new extra', '/sessions oops', '/import old-path'])('shows invalid command response for %s', async line => {
    const spy = spyCommands(() => commandResult({ status: 'unknown', command: line.split(' ')[0].slice(1), message: 'Invalid command.' }));
    const calls = installFetch(spy.overrides);
    render(<App />);
    await ready();
    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: line } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(spy.lines).toEqual([line]));
    expect(await screen.findByRole('dialog', { name: 'Invalid command.' })).toBeTruthy();
    expect(calls.some(entry => entry.split('?')[0] === 'POST /api/chat')).toBe(false);
  });

  it('opens the native file picker for /import and rejects old typed server paths', async () => {
    const spy = spyCommands(() => commandResult({ status: 'error', command: 'import', intent: '', message: 'Choose files on this device.' }));
    installFetch(spy.overrides);
    render(<App />);
    await ready();
    const picker = screen.getByLabelText('Select attachments') as HTMLInputElement;
    const click = vi.spyOn(picker, 'click');
    send('/import');
    expect(click).toHaveBeenCalledTimes(1);
    fireEvent.change(picker, { target: { files: [new File(['text'], 'notes.txt'), new File(['image'], 'photo.png')] } });
    expect(screen.getByLabelText('Remove notes.txt')).toBeTruthy();

    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '/import /tmp/private.txt' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(await screen.findByText('Choose files on this device.')).toBeTruthy();
  });

  it('ignores IME composition and handles keyboard shortcuts without hijacking Ctrl+P or Ctrl+N', async () => {
    const spy = spyCommands(() => commandResult({ command: 'model', intent: 'model', data: { options: [{ provider: 'deepseek', model: 'deepseek-flash' }] } }));
    const calls = installFetch({ ...spy.overrides, 'POST /api/sessions': () => json({ session_id: null, title: '', draft: true }) });
    render(<App />);
    await ready();
    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '/help' } });
    fireEvent.keyDown(input, { key: 'Enter', keyCode: 229, isComposing: true });
    expect(spy.lines).toEqual([]);
    fireEvent.keyDown(window, { key: 'p', ctrlKey: true, shiftKey: true, keyCode: 229, isComposing: true });
    expect(screen.queryByTestId('command-palette-overlay')).toBeNull();

    // Ctrl+P / Ctrl+N 留给浏览器，不拦截。
    fireEvent.keyDown(window, { key: 'p', ctrlKey: true });
    fireEvent.keyDown(window, { key: 'n', ctrlKey: true });
    expect(screen.queryByTestId('command-palette-overlay')).toBeNull();
    expect(calls).not.toContain('POST /api/sessions');

    fireEvent.keyDown(window, { key: 'p', ctrlKey: true, shiftKey: true });
    expect(screen.getByRole('dialog', { name: 'Command palette' })).toBeTruthy();
    fireEvent.keyDown(window, { key: 'Escape' });

    fireEvent.keyDown(window, { key: 'm', altKey: true });
    const settings = await screen.findByRole('dialog', { name: 'Settings' });
    expect(within(settings).getByTestId('settings-tab-model').getAttribute('aria-current')).toBe('page');
    fireEvent.keyDown(settings, { key: 's', altKey: true });
    expect(within(settings).getByTestId('settings-tab-providers').getAttribute('aria-current')).toBe('page');
    fireEvent.keyDown(settings, { key: 'Escape' });

    fireEvent.keyDown(window, { key: 'b', ctrlKey: true });
    await waitFor(() => expect(screen.getByTestId('sidebar').className).not.toContain('open'));
    fireEvent.keyDown(window, { key: 'n', altKey: true });
    await waitFor(() => expect(calls).toContain('POST /api/sessions'));
  });

  it('runs /undo from the palette, handles command API failure, and allows read-only commands while streaming', async () => {
    const spy = spyCommands(({ line }) => line === '/undo'
      ? commandResult({ command: 'undo', intent: 'undo', message: 'Nothing to undo.' })
      : commandResult({ command: 'status', message: 'Generating: yes', data: { status: { generating: true } } }));
    const stream = deferredStream(frame({ seq: 1, type: 'start', turn_id: 31 }));
    installFetch({ '/api/chat': () => stream.response, ...spy.overrides });
    render(<App />);
    await ready();
    fireEvent.click(screen.getByTestId('commands-toggle'));
    const paletteInput = screen.getByTestId('palette-input');
    fireEvent.change(paletteInput, { target: { value: 'und' } });
    fireEvent.keyDown(paletteInput, { key: 'Enter' });
    const confirm = await screen.findByRole('alertdialog', { name: 'Confirm' });
    expect(spy.lines).toEqual([]);
    expect(within(confirm).getByText('Undo the last turn and restore your message to the input?')).toBeTruthy();
    fireEvent.click(within(confirm).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(spy.lines).toEqual(['/undo']));
    expect(spy.confirmed).toEqual([true]);

    send('long answer');
    await waitFor(() => expect(stream.isWaiting()).toBe(true));
    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '/status' } });
    fireEvent.keyDown(input, { key: 'Escape' });
    fireEvent.keyDown(input, { key: 'Enter' });
    const status = await screen.findByRole('dialog', { name: 'Session status' });
    expect(within(status).getByText('Generating').nextElementSibling?.textContent).toBe('Yes');
    fireEvent.keyDown(status, { key: 'Escape' });
    stream.finish(frame({ seq: 2, type: 'content_delta', text: 'finished' }) + frame({ seq: 3, type: 'done', text: 'finished' }));
    await waitFor(() => expect(screen.getByTestId('assistant-message').textContent).toContain('finished'));
  });

  it('keeps the composer usable when the command API fails', async () => {
    installFetch({
      '/api/commands': init => init?.method === 'POST'
        ? json({ error: { code: 'internal_error', message: 'boom' } }, 500)
        : json({ items: CATALOG }),
    });
    render(<App />);
    await ready();
    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '/nope' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    const dialog = await screen.findByRole('dialog', { name: 'Command failed' });
    fireEvent.keyDown(dialog, { key: 'Escape' });
    await waitFor(() => expect(document.activeElement).toBe(input));
    fireEvent.change(input, { target: { value: 'still works' } });
    expect(input.value).toBe('still works');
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

  it.each(['Cancel', 'Escape', 'window Escape'])('keeps a conversation when archive is dismissed with %s', async action => {
    const calls = installFetch();
    render(<App />);
    await ready();
    const dialog = await askToArchive('s-1');
    const cancel = within(dialog).getByRole('button', { name: 'Cancel' });
    expect(document.activeElement).toBe(cancel);
    if (action === 'Cancel') fireEvent.click(cancel);
    else fireEvent.keyDown(action === 'window Escape' ? window : cancel, { key: 'Escape' });
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(calls.some(call => call.endsWith('/archive'))).toBe(false);
  });

  it('archives a sidebar row once and restores its history from Archive', async () => {
    let archived = false;
    const other = { ...SESSIONS[0], id: 's-2', title: 'Current conversation' };
    const calls = installFetch({
      ...archiveReads,
      '/api/sessions': () => json({ items: archived ? [other] : [...SESSIONS, other] }),
      '/api/sessions/s-2/switch': () => json(switchResponse(sessionHistory(other.id, 'Keep this conversation open'))),
      'POST /api/sessions/s-1/archive': () => { archived = true; return json({ archived }); },
      'POST /api/sessions/s-1/restore': () => { archived = false; return json({ archived }); },
    });
    render(<App />);
    await ready();
    fireEvent.click(screen.getByTestId('session-s-2'));
    await screen.findByText('Keep this conversation open');
    const confirm = await askToArchive('s-1');
    const archive = within(confirm).getByRole('button', { name: 'Archive' });
    fireEvent.click(archive);
    fireEvent.click(archive);
    await waitFor(() => expect(screen.queryByTestId('session-s-1')).toBeNull());
    expect(calls.filter(call => call.endsWith('/archive'))).toEqual(['POST /api/sessions/s-1/archive']);
    const dialog = await openArchivedChat();
    fireEvent.click(dialog.getByRole('button', { name: 'Restore to chats' }));
    await waitFor(() => expect(screen.getByTestId('session-s-1')).toBeTruthy());
  });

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

  it('keeps unsent text and attachments scoped per conversation', async () => {
    const other = { ...SESSIONS[0], id: 's-2', title: 'Second chat' };
    installFetch({
      '/api/sessions': () => json({ items: [...SESSIONS, other] }),
      ...Object.fromEntries(['s-1', 's-2'].map(id => ['/api/sessions/' + id + '/switch', () => json(switchResponse(sessionHistory(id)))])),
    });
    render(<App />);
    const select = async (id: string) => {
      const button = await screen.findByTestId('session-' + id);
      fireEvent.click(button);
      await waitFor(() => expect(button.getAttribute('aria-current')).toBe('page'));
    };
    const box = () => screen.getByRole('textbox', { name: 'Message' }) as HTMLTextAreaElement;
    await select('s-1');
    fireEvent.change(box(), { target: { value: 'Unsent in first chat' } });
    fireEvent.change(screen.getByLabelText('Select attachments'), { target: { files: [new File(['first'], 'first.txt')] } });
    await select('s-2');
    expect(box().value).toBe('');
    expect(screen.queryByLabelText('Remove first.txt')).toBeNull();
    await select('s-1');
    expect(box().value).toBe('Unsent in first chat');
    expect(screen.getByLabelText('Remove first.txt')).toBeTruthy();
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

  it('starts new chats cleanly, exposes sidebar entry buttons, and caches the model list', async () => {
    let modelFetches = 0;
    const spy = spyCommands(({ line }) => commandResult({
      command: line.slice(1), intent: line.slice(1),
      data: line === '/topics' ? { topics: [] } : { kind: 'pending', rows: [], count: 0 },
    }));
    const calls = installFetch({
      ...spy.overrides,
      'POST /api/sessions': () => json({ session_id: null, title: '', draft: true }),
      'GET /api/settings/models': () => {
        modelFetches++;
        return json({
          items: [
            { provider: 'deepseek', model: 'deepseek-flash', label: 'deepseek/deepseek-flash', current: true, recent: true },
            { provider: 'deepseek', model: 'deepseek-pro', label: 'deepseek/deepseek-pro', current: false, recent: true },
          ],
          unavailable_providers: [],
        });
      },
    });
    render(<App />);
    await ready();
    fireEvent.click(screen.getByTestId('topbar-new-chat'));
    await waitFor(() => expect(calls).toContain('POST /api/sessions'));
    expect(within(screen.getByTestId('message-list')).getByRole('heading', { name: 'Syvrio', level: 1 })).toBeTruthy();

    fireEvent.click(screen.getByTestId('sidebar-settings'));
    expect(await screen.findByTestId('model-deepseek-deepseek-pro')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Close settings' }));
    fireEvent.click(screen.getByTestId('composer-model-trigger'));
    expect(await screen.findByRole('menuitemradio', { name: 'deepseek/deepseek-pro' })).toBeTruthy();
    expect(modelFetches).toBe(1);

    fireEvent.click(screen.getByTestId('sidebar-documents'));
    expect(await screen.findByRole('dialog', { name: 'Documents' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Close documents' }));
    fireEvent.click(screen.getByTestId('sidebar-pending'));
    expect(await screen.findByRole('dialog', { name: 'Inbox' })).toBeTruthy();
  });

});

describe('Background task alert pill', () => {
  it.each([
    { name: 'paused Dream', health: { dream_state: 'paused', maintenance_state: 'running' }, label: 'Dream paused', runningExcluded: true },
    { name: 'failed distillation', health: { distillation_state: 'failed' }, label: 'Distillation attention', runningExcluded: false },
  ])('surfaces $name as an attention badge', async ({ health, label, runningExcluded }) => {
    installFetch({
      '/api/health': () => json({ ...HEALTH, ...health }),
    });
    render(<App />);
    await ready();
    const pill = screen.getByTestId('bg-job-pill');
    await waitFor(() => expect(pill.className).toContain('is-attention'));
    if (runningExcluded) expect(pill.className).not.toContain('is-running');
    expect(pill.getAttribute('aria-label')).toBe(label);
  });

  it('surfaces a failed backup as an attention badge without flagging idle backups', async () => {
    installFetch({
      '/api/health': () => json({ ...HEALTH, backup_state: 'failed', backup_error: 'Snapshot write timed out.' }),
    });
    render(<App />);
    await ready();
    const pill = screen.getByTestId('bg-job-pill');
    await waitFor(() => expect(pill.className).toContain('is-attention'));
    expect(pill.getAttribute('aria-label')).toBe('Backup attention');
    expect(pill.getAttribute('title')).toBe('Snapshot write timed out.');
  });

  it('does not raise a backup alert when the backup is idle or completed', async () => {
    installFetch({
      '/api/health': () => json({ ...HEALTH, backup_state: 'completed' }),
    });
    render(<App />);
    await ready();
    const pill = screen.getByTestId('bg-job-pill');
    expect(pill.className).not.toContain('is-attention');
  });

  it('shows the session memory pill next to the chat title and opens the right-side drawer', async () => {
    const payload = {
      session_id: 's-1',
      total: 2,
      topics: [{ topic: 'drinks', title: 'Drinks', entries: 1 }],
      pending: [],
      memories: [
        {
          id: 'm-1',
          topic: 'drinks',
          topic_title: 'Drinks',
          text: '早饭喝黑咖啡',
          status: 'active',
          revision: 5,
          timestamp: '2026-12-30T01:00:00Z',
          changed_at: '2026-12-30T01:00:00Z',
          change_kind: 'added',
          context: null,
          supersedes: null,
          previous: null,
        },
        {
          id: 'm-2',
          topic: 'drinks',
          topic_title: 'Drinks',
          text: '下午喝岩茶',
          status: 'active',
          revision: 6,
          timestamp: '2026-12-30T01:05:00Z',
          changed_at: '2026-12-30T01:05:00Z',
          change_kind: 'added',
          context: null,
          supersedes: null,
          previous: null,
        },
      ],
    };
    installFetch({
      '/api/sessions/s-1/switch': () => json(switchResponse(sessionHistory('s-1'))),
      '/api/memories/session': () => json(payload),
    });
    render(<App />);
    await screen.findByTestId('session-s-1');
    // 空白新会话不显示会话记忆按钮
    expect(screen.queryByTestId('session-memory-pill')).toBeNull();

    fireEvent.click(screen.getByTestId('session-s-1'));
    const pill = await screen.findByTestId('session-memory-pill');
    await waitFor(() => expect(screen.getByTestId('session-memory-count').textContent).toBe('2'));

    fireEvent.click(pill);
    const drawer = await screen.findByTestId('session-memory-drawer');
    expect(drawer.textContent).toContain('早饭喝黑咖啡');
    expect(drawer.textContent).toContain('下午喝岩茶');
  });

  it('shows a reload banner after a preload failure', async () => {
    installFetch({});
    render(<App />);
    await ready();
    window.dispatchEvent(new Event('vite:preloadError', { cancelable: true }));
    const banner = await screen.findByTestId('preload-stale-banner');
    expect(banner.textContent).toContain('The interface may have been updated');
    expect(within(banner).getByRole('button', { name: 'Reload page' })).toBeTruthy();
    fireEvent.click(within(banner).getByRole('button', { name: 'Dismiss' }));
    await waitFor(() => expect(screen.queryByTestId('preload-stale-banner')).toBeNull());
  });

  it('shows a non-blocking reconnect banner while the connection is down and stacks multiple banners inside one container', async () => {
    installFetch({
      '/api/health': () => json({ error: { code: 'network', message: 'offline' } }, 500),
      '/api/sessions': () => json({ error: { code: 'network', message: 'offline' } }, 500),
      '/api/chat/queue': () => json({ error: { code: 'network', message: 'offline' } }, 500),
    });
    render(<App />);
    await waitFor(() => expect(screen.getByTestId('connection-banner')).toBeTruthy());
    window.dispatchEvent(new Event('vite:preloadError', { cancelable: true }));
    const wrapper = screen.getByTestId('topbar-banners');
    const errorBanner = screen.getByTestId('error-banner');
    const connectionBanner = screen.getByTestId('connection-banner');
    const staleBanner = await screen.findByTestId('preload-stale-banner');
    expect(connectionBanner.getAttribute('role')).toBe('status');
    expect(connectionBanner.style.marginBlockStart).toBe('');
    expect(wrapper.contains(errorBanner)).toBe(true);
    expect(wrapper.contains(connectionBanner)).toBe(true);
    expect(wrapper.contains(staleBanner)).toBe(true);
  });
});

describe('Markdown safety', () => {
  it('does not render raw HTML or javascript links', () => {
    const { container } = render(<Markdown text={'<script>alert(1)</script>\n\n[bad](javascript:alert(1))'} />);
    expect(container.querySelector('script')).toBeNull();
    expect(container.querySelector('a')?.getAttribute('href') || '').not.toContain('javascript:');
  });
});
