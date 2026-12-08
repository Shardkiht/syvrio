import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import * as markdown from 'react-markdown';
import { api } from '../../api/client';
import { initialChatState, loadHistory, toggleSegment } from './chat';
import type { ChatMessage } from './chat';
import { MessageList } from './MessageList';

vi.mock('react-markdown', async load => {
  const original = await load<typeof import('react-markdown')>();
  return { ...original, default: vi.fn(original.default) };
});

const messages: ChatMessage[] = [
  { id: 'u1', role: 'user', content: 'question' },
  {
    id: 'a1', role: 'assistant', streaming: false, interrupted: false,
    segments: [{ kind: 'text', id: 'c1', content: 'latest answer' }],
  },
];

it('parses only changed Markdown when the last assistant receives a delta', () => {
  const parse = vi.mocked(markdown.default);
  try {
    const onToggle = vi.fn();
    const saved: ChatMessage = { id: 'history', role: 'assistant', streaming: false, interrupted: false,
      segments: [{ id: 'saved', kind: 'text', content: 'saved' }] };
    const view = (text: string) => <MessageList messages={[saved, {
      id: 'live', role: 'assistant', streaming: true, interrupted: false,
      segments: [{ id: 'before-tool', kind: 'text', content: 'earlier segment' }, { id: 'answer', kind: 'text', content: text }],
    }]} sessionId="s" onToggle={onToggle} />;
    const { rerender } = render(view('part'));
    parse.mockClear();
    rerender(view('part two'));
    expect(parse.mock.calls.map(([props]) => props.children)).toEqual(['part two']);
    expect(screen.getByText('part two')).toBeTruthy();
  } finally {
    parse.mockClear();
  }
});

function measureList() {
  const list = screen.getByTestId('message-list');
  Object.defineProperty(list, 'scrollHeight', { configurable: true, value: 2400 });
  Object.defineProperty(list, 'clientHeight', { configurable: true, value: 400 });
  const scrollTo = vi.spyOn(list, 'scrollTo');
  return { list, scrollTo };
}

it.each([false, true])('previews stored images without showing their filename below and keeps download in viewer/fallback (archived=%s)', archived => {
  const attachments = [
    { id: 'i', name: 'photo.jpg', size: 42, media_type: 'image/jpeg' },
    { id: 'p', name: 'notes.pdf', size: 3, media_type: 'application/pdf' },
  ];
  render(<MessageList messages={[{ id: 'local', savedId: 'saved', role: 'user', content: 'Look', attachments }]}
    sessionId="session" archived={archived} onToggle={() => {}} />);
  const thumb = screen.getByRole('button', { name: 'Preview photo.jpg' });
  expect(screen.queryByRole('link', { name: 'photo.jpg' })).toBeNull();
  expect(screen.getByRole('link', { name: 'notes.pdf' })).toBeTruthy();
  const url = '/api/sessions/session/messages/saved/attachments/i';
  const expectedDownload = url + (archived ? '?archived=true' : '');
  const src = url + (archived ? '?archived=true&' : '?') + 'preview=true';
  expect(thumb.querySelector('img')?.getAttribute('src')).toBe(src);
  expect(screen.queryByRole('button', { name: 'Preview notes.pdf' })).toBeNull();
  fireEvent.click(thumb);
  expect(screen.getByRole('img', { name: 'photo.jpg' }).getAttribute('src')).toBe(src);
  expect(screen.getByRole('link', { name: 'Download' }).getAttribute('href')).toBe(expectedDownload);
  fireEvent.click(screen.getByRole('button', { name: 'Close image preview' }));
  fireEvent.error(thumb.querySelector('img')!);
  expect(screen.getByText('Preview unavailable')).toBeTruthy();
  expect(screen.getByRole('link', { name: 'photo.jpg' }).getAttribute('href')).toBe(expectedDownload);
});

it.each([false, true])('loads the full persisted tool result only when expanded (archived=%s)', async archived => {
  const read = vi.spyOn(api, 'toolResult').mockRejectedValueOnce(new Error('Try again.'))
    .mockResolvedValue({ content: 'Full persisted result and tail' });
  const history = loadHistory(initialChatState, {
    session_id: 's1', title: '', current: true, summary: null, has_earlier: false,
    items: [{ id: 'record-1', at: '', role: 'tool', tool_name: 'read_file', tool_calls: [],
      tool_ok: true, content: 'Preview', tool_content_truncated: true, tool_content_length: 900,
      reasoning: null, interrupted: false }],
  }, archived);
  let state = history;
  function view() {
    return <MessageList messages={state.messages} sessionId="s1" onToggle={id => {
      state = toggleSegment(state, id);
      rerender(view());
    }} />;
  }
  const { rerender } = render(view());
  expect(read).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: /read_file/ }));
  expect(await screen.findByRole('alert')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
  expect(await screen.findByText('Full persisted result and tail')).toBeTruthy();
  expect(read).toHaveBeenCalledWith('s1', 'record-1', archived, expect.any(AbortSignal));
  read.mockRestore();
});

it.each([false, true])('loads earlier pages in order after a retry (archived=%s)', async archived => {
  const history = (cursor: number | null, id: string) => ({
    session_id: 's-paged', title: '', current: !archived, summary: null,
    has_earlier: cursor !== null, earlier_cursor: cursor,
    items: [{ id, role: 'user' as const, content: id, at: '', tool_calls: [], reasoning: null, tool_name: null, tool_ok: null, interrupted: false }],
  });
  const oldest = 'first page';
  const latest = 'last page';
  const read = vi.spyOn(api, 'earlierHistory')
    .mockRejectedValueOnce(new Error('Try again'))
    .mockResolvedValueOnce(history(100, 'middle page'))
    .mockResolvedValueOnce(history(null, oldest));
  const state = loadHistory(initialChatState, history(200, latest), archived);
  render(<MessageList archived={archived} sessionId="s-paged" messages={state.messages} onToggle={() => {}} />);
  fireEvent.click(screen.getByRole('button', { name: 'Load earlier messages' }));
  expect((await screen.findByRole('alert')).textContent).toBe('Try again');
  fireEvent.click(screen.getByRole('button', { name: 'Load earlier messages' }));
  await screen.findByText('middle page');
  fireEvent.click(screen.getByRole('button', { name: 'Load earlier messages' }));
  await screen.findByText(oldest);
  expect(read.mock.calls.map(args => args.slice(0, 3))).toEqual([
    ['s-paged', 200, archived], ['s-paged', 200, archived], ['s-paged', 100, archived],
  ]);
  expect(screen.getAllByTestId('user-message').map(node => node.textContent)).toEqual([oldest, 'middle page', latest]);
  expect(screen.queryByRole('button', { name: 'Load earlier messages' })).toBeNull();
  read.mockRestore();
});

describe('conversation entry motion', () => {
  function select(version: number, session: string | null, entries: ChatMessage[], loading = false, cached = false) {
    return <MessageList selectionVersion={version} cachedSelection={cached} sessionId={session} messages={entries}
      loading={loading} onToggle={() => {}} />;
  }

  it('offers a still water surface on the home view when reduced motion is requested', () => {
    render(select(0, null, []));
    const heading = screen.getByRole('heading', { name: 'Syvrio', level: 1 });
    const still = heading.querySelector('source[media="(prefers-reduced-motion: reduce)"]');
    expect(still?.getAttribute('srcset')).toBe('/syvrio-wordmark.svg#still');
  });

  function recordEntrances() {
    const content = screen.getByTestId('message-list').firstElementChild!;
    const animate = vi.fn(() => ({ cancel: vi.fn() }));
    Object.defineProperty(content, 'animate', { configurable: true, value: animate });
    return animate;
  }

  it('shows cached content immediately and cancels its entrance when a newer selection starts', () => {
    const { rerender } = render(select(0, 'a', messages));
    const animate = recordEntrances();
    rerender(select(1, 'cached', messages, false, true));
    expect(animate).toHaveBeenCalledOnce();
    expect(animate).toHaveBeenCalledWith([{ opacity: 0.82 }, { opacity: 1 }],
      { duration: 130, easing: 'ease-out' });
    const entrance = animate.mock.results[0].value;
    rerender(select(1, 'cached', [...messages], false, true));
    expect(entrance.cancel).not.toHaveBeenCalled();

    rerender(select(2, 'cold', [], true));
    expect(entrance.cancel).toHaveBeenCalledOnce();
    expect(screen.queryByText('Loading conversation…')).toBeNull();
    rerender(select(3, 'latest', [], true));
    expect(animate).toHaveBeenCalledTimes(1);
    rerender(select(3, 'latest', messages));
    expect(animate).toHaveBeenCalledTimes(1);
  });

  it('skips the hint on fast reads and times it from the latest selection on slow reads', () => {
    vi.useFakeTimers();
    try {
      const hint = () => screen.queryByText('Loading conversation…');
      const tick = (ms: number) => act(() => { vi.advanceTimersByTime(ms); });
      const { rerender } = render(select(1, 'a', [], true));
      tick(40);
      expect(hint()).toBeNull();
      rerender(select(1, 'a', messages));
      expect(screen.getByText('latest answer')).toBeTruthy();
      tick(200);
      expect(hint()).toBeNull();

      rerender(select(2, 'b', [], true));
      tick(150);
      rerender(select(3, 'c', [], true));
      tick(199);
      expect(hint()).toBeNull();
      tick(1);
      expect(screen.getByRole('status').textContent).toBe('Loading conversation…');
      rerender(select(3, 'c', messages));
      expect(hint()).toBeNull();
      expect(screen.getByText('latest answer')).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps a new conversation, its first receipt, and streaming messages steady', () => {
    const { rerender } = render(select(0, 'a', messages));
    const animate = recordEntrances();
    rerender(select(1, null, []));
    rerender(select(1, 'new-id', messages.slice(0, 1)));
    rerender(select(1, 'new-id', messages));
    expect(animate).not.toHaveBeenCalled();
  });

  it('displays the selected transcript immediately with reduced motion', () => {
    const media = window.matchMedia('(prefers-reduced-motion: reduce)');
    const preference = vi.spyOn(window, 'matchMedia').mockReturnValue({ ...media, matches: true });
    try {
      const { rerender } = render(select(0, 'a', []));
      const animate = recordEntrances();
      rerender(select(1, 'b', messages, false, true));
      expect(screen.getByText('latest answer')).toBeTruthy();
      expect(animate).not.toHaveBeenCalled();
    } finally {
      preference.mockRestore();
    }
  });
});

describe('message list scrolling', () => {
  it('returns on send with smooth motion, preserves focus and follows the new bottom', () => {
    const view = (revision: number) => <><textarea aria-label="Draft" /><MessageList messages={messages}
      sessionId="s" sendRevision={revision} onToggle={() => {}} /></>;
    const { rerender } = render(view(0));
    const { list, scrollTo } = measureList();
    list.scrollTop = 2000;
    fireEvent.scroll(list);
    list.scrollTop = 800;
    fireEvent.scroll(list);
    const input = screen.getByRole('textbox');
    input.focus();
    const media = window.matchMedia('(prefers-reduced-motion: no-preference)');
    const motion = vi.spyOn(window, 'matchMedia').mockReturnValue({ ...media, matches: true });
    let frame: FrameRequestCallback;
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(callback => { frame = callback; return 1; });
    const clock = vi.spyOn(performance, 'now').mockReturnValue(0);
    scrollTo.mockImplementation(options => { list.scrollTop = (options as ScrollToOptions).top!; });
    try {
      rerender(view(1));
      act(() => frame(80));
      expect(list.scrollTop).toBeGreaterThan(800);
      expect(list.scrollTop).toBeLessThan(2000);
      expect(document.activeElement).toBe(input);
      Object.defineProperty(list, 'scrollHeight', { value: 3000 });
      act(() => frame(180));
      expect(list.scrollTop).toBeLessThan(2600);
      act(() => frame(550));
      expect(scrollTo).toHaveBeenLastCalledWith({ top: 3000, behavior: 'instant' });
      expect(screen.getByText('At latest message')).toBeTruthy();
    } finally { raf.mockRestore(); clock.mockRestore(); motion.mockRestore(); }
  });

  it('offers a jump only beyond half a viewport and resumes following on click', () => {
    const { rerender } = render(<MessageList messages={messages} sessionId="s" onToggle={() => {}} />);
    const { list, scrollTo } = measureList();
    const button = () => screen.queryByRole('button', { name: 'Scroll to bottom' });
    list.scrollTop = 2000;
    fireEvent.scroll(list);
    list.scrollTop = 1800;
    fireEvent.scroll(list);
    expect(button()).toBeNull();
    list.scrollTop = 1799;
    fireEvent.scroll(list);
    fireEvent.click(button()!);
    expect(scrollTo).toHaveBeenLastCalledWith({ top: 2400, behavior: 'instant' });
    expect(button()).toBeNull();
    Object.defineProperty(list, 'scrollHeight', { value: 3000 });
    rerender(<MessageList messages={[...messages]} sessionId="s" onToggle={() => {}} />);
    expect(scrollTo).toHaveBeenLastCalledWith({ top: 3000, behavior: 'instant' });
  });

  it('jumps straight to the latest message when the session changes', () => {
    const { rerender } = render(
      <MessageList messages={[]} sessionId="s-old" onToggle={() => {}} />,
    );
    const { scrollTo } = measureList();

    rerender(<MessageList messages={messages} sessionId="s-new" onToggle={() => {}} />);

    expect(screen.getByTestId('message-list').textContent).toContain('latest answer');
    expect(scrollTo).toHaveBeenLastCalledWith({ top: 2400, behavior: 'instant' });
  });

  it('keeps following when a scroll event arrives during transcript growth', () => {
    const { rerender } = render(
      <MessageList messages={messages} sessionId="s-1" onToggle={() => {}} />,
    );
    const { list, scrollTo } = measureList();
    list.scrollTop = 2000;
    fireEvent.scroll(list);

    // 前一次滚动的延迟事件可能在高度更新后仍报告旧位置。
    Object.defineProperty(list, 'scrollHeight', { value: 3000 });
    fireEvent.scroll(list);
    scrollTo.mockClear();

    rerender(
      <MessageList messages={[...messages]} sessionId="s-1" onToggle={() => {}} />,
    );

    expect(scrollTo).toHaveBeenLastCalledWith({ top: 3000, behavior: 'instant' });
  });

  it('pauses when the reader scrolls up and resumes after returning to the bottom', () => {
    const { rerender } = render(
      <MessageList messages={messages} sessionId="s-1" onToggle={() => {}} />,
    );
    const { list, scrollTo } = measureList();
    list.scrollTop = 2000;
    fireEvent.scroll(list);
    // 浏览器派发用户滚动事件前，页面可能已经渲染了更新。
    list.scrollTop = 1200;
    scrollTo.mockClear();
    rerender(<MessageList messages={[...messages]} sessionId="s-1" onToggle={() => {}} />);
    expect(scrollTo).not.toHaveBeenCalled();

    list.scrollTop = 2000;
    fireEvent.scroll(list);
    Object.defineProperty(list, 'scrollHeight', { value: 3000 });
    rerender(<MessageList messages={[...messages]} sessionId="s-1" onToggle={() => {}} />);
    expect(scrollTo).toHaveBeenLastCalledWith({ top: 3000, behavior: 'instant' });
  });

  it('stays at the end on layout changes and returns to follow after switching sessions', () => {
    const observe = vi.fn();
    const disconnect = vi.fn();
    let resize = () => {};
    vi.stubGlobal('ResizeObserver', class {
      observe = observe;
      disconnect = disconnect;

      constructor(callback: () => void) {
        resize = callback;
      }
    });
    try {
      const { rerender, unmount } = render(
        <MessageList messages={messages} sessionId="s-1" onToggle={() => {}} />,
      );
      const { list, scrollTo } = measureList();
      expect(observe).toHaveBeenCalledWith(list);
      expect(observe).toHaveBeenCalledWith(list.firstElementChild);
      list.scrollTop = 2000;
      fireEvent.scroll(list);
      scrollTo.mockClear();

      // 输入框变大后，消息数据虽未变，可用视口已经缩小。
      Object.defineProperty(list, 'clientHeight', { value: 310 });
      Object.defineProperty(list, 'offsetWidth', { value: 720 });
      Object.defineProperty(list, 'clientWidth', { configurable: true, value: 705 });
      resize();
      expect(list.parentElement?.style.getPropertyValue('--message-scrollbar-width')).toBe('15px');
      expect(scrollTo).toHaveBeenLastCalledWith({ top: 2400, behavior: 'instant' });

      list.scrollTop = 1000;
      fireEvent.scroll(list);
      scrollTo.mockClear();
      Object.defineProperty(list, 'scrollHeight', { value: 3000 });
      Object.defineProperty(list, 'clientWidth', { value: 720 });
      resize();
      expect(list.parentElement?.style.getPropertyValue('--message-scrollbar-width')).toBe('0px');
      expect(scrollTo).not.toHaveBeenCalled();

      rerender(<MessageList messages={messages} sessionId="s-2" onToggle={() => {}} />);
      expect(scrollTo).toHaveBeenLastCalledWith({ top: 3000, behavior: 'instant' });
      unmount();
      expect(disconnect).toHaveBeenCalledOnce();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('message rail and locating', () => {
  const thread: ChatMessage[] = [
    { id: 'u1', savedId: 'm1', role: 'user', content: 'first question' },
    { id: 'a1', role: 'assistant', streaming: false, interrupted: false,
      segments: [{ kind: 'text', id: 'c1', content: 'first answer' }] },
    { id: 'u2', savedId: 'm2', role: 'user', content: 'second question' },
    { id: 'a2', role: 'assistant', streaming: false, interrupted: false,
      segments: [{ kind: 'text', id: 'c2', content: 'second answer' }] },
  ];

  /** 刻度条在挂载时就测量列表尺寸，这里提前把尺寸挂到原型上。 */
  function stubListMetrics(scrollHeight: number, clientHeight: number) {
    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
      configurable: true,
      get(this: HTMLElement) { return this.classList.contains('messages') ? scrollHeight : 0; },
    });
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
      configurable: true,
      get(this: HTMLElement) { return this.classList.contains('messages') ? clientHeight : 0; },
    });
  }
  function restoreListMetrics() {
    delete (HTMLElement.prototype as unknown as Record<string, unknown>).scrollHeight;
    delete (HTMLElement.prototype as unknown as Record<string, unknown>).clientHeight;
  }

  const page = (cursor: number | null, id: string) => ({
    session_id: 's-locate', title: '', current: true, summary: null,
    has_earlier: cursor !== null, earlier_cursor: cursor,
    items: [{ id, role: 'user' as const, content: id, at: '', tool_calls: [], reasoning: null,
      tool_name: null, tool_ok: null, interrupted: false }],
  });

  it('renders a Retry action on the last user message and invokes onRetry', () => {
    const onAction = vi.fn().mockResolvedValue(true);
    const onRetry = vi.fn().mockResolvedValue(true);
    render(<MessageList messages={thread} sessionId="s" onToggle={() => {}} onMessageAction={onAction} onRetry={onRetry} />);
    fireEvent.click(screen.getByRole('button', { name: 'Retry last turn' }));
    expect(onRetry).toHaveBeenCalledWith('s', 'm2');
  });

  it('jumps to the clicked tick, marks it and keeps the reader there', () => {
    stubListMetrics(2400, 400);
    try {
      const { rerender } = render(<MessageList messages={thread} sessionId="s" onToggle={() => {}} />);
      const list = screen.getByTestId('message-list');
      const scrollTo = vi.spyOn(list, 'scrollTo');
      fireEvent.click(screen.getByRole('button', { name: /^Message 1 of 2/ }));
      expect(scrollTo).toHaveBeenCalledWith({ top: 0, behavior: 'instant' });
      expect(screen.getAllByTestId('user-message')[0].className).toContain('is-located');
      expect(screen.getByText('Jumped to message')).toBeTruthy();

      scrollTo.mockClear();
      rerender(<MessageList messages={[...thread]} sessionId="s" onToggle={() => {}} />);
      expect(scrollTo).not.toHaveBeenCalled();
    } finally {
      restoreListMetrics();
    }
  });

  it('locates a message that is already loaded and ignores another session', () => {
    const { rerender } = render(<MessageList messages={thread} sessionId="s" onToggle={() => {}}
      locate={{ sessionId: 's', messageId: 'm2', nonce: 1 }} />);
    expect(screen.getAllByTestId('user-message')[1].className).toContain('is-located');
    expect(screen.getByText('Jumped to message')).toBeTruthy();

    rerender(<MessageList messages={thread} sessionId="s" onToggle={() => {}}
      locate={{ sessionId: 'other', messageId: 'm1', nonce: 2 }} />);
    expect(screen.getAllByTestId('user-message')[0].className).not.toContain('is-located');

    // 离开会话后再以相同 nonce 切回，不会重复触发旧的定位。
    rerender(<MessageList messages={thread} sessionId="other" onToggle={() => {}}
      locate={{ sessionId: 's', messageId: 'm2', nonce: 1 }} />);
    screen.getAllByTestId('user-message')[1].classList.remove('is-located');
    rerender(<MessageList messages={thread} sessionId="s" onToggle={() => {}}
      locate={{ sessionId: 's', messageId: 'm2', nonce: 1 }} />);
    expect(screen.getAllByTestId('user-message')[1].className).not.toContain('is-located');
  });

  it('temporarily highlights matched search keywords inside the located message', () => {
    vi.useFakeTimers();
    const entries = new Map<string, Range[]>();
    class FakeHighlight {
      ranges: Range[];
      constructor(...ranges: Range[]) { this.ranges = ranges; }
    }
    vi.stubGlobal('CSS', {
      highlights: {
        set: (name: string, value: FakeHighlight) => { entries.set(name, value.ranges); },
        delete: (name: string) => entries.delete(name),
      },
    });
    vi.stubGlobal('Highlight', FakeHighlight);
    try {
      render(<MessageList messages={thread} sessionId="s" onToggle={() => {}}
        locate={{ sessionId: 's', messageId: 'm2', query: 'second', nonce: 1 }} />);
      const ranges = entries.get('search-locate');
      expect(ranges).toHaveLength(1);
      expect(ranges?.[0].toString()).toBe('second');

      vi.advanceTimersByTime(3300);
      expect(entries.has('search-locate')).toBe(false);
    } finally {
      vi.unstubAllGlobals();
      vi.useRealTimers();
    }
  });

  it('pages earlier history until the requested message appears', async () => {
    const read = vi.spyOn(api, 'earlierHistory').mockResolvedValue(page(null, 'target'));
    const state = loadHistory(initialChatState, page(200, 'latest'));
    try {
      render(<MessageList sessionId="s-locate" messages={state.messages} onToggle={() => {}}
        locate={{ sessionId: 's-locate', messageId: 'target', nonce: 1 }} />);
      const row = await screen.findByText('target');
      expect(row.closest('.turn')?.className).toContain('is-located');
      expect(read).toHaveBeenCalledOnce();
    } finally {
      read.mockRestore();
    }
  });

  it('stops paging and says so when the earlier history cannot be read', async () => {
    const read = vi.spyOn(api, 'earlierHistory').mockRejectedValue(new Error('Try again.'));
    const state = loadHistory(initialChatState, page(200, 'latest'));
    try {
      render(<MessageList sessionId="s-locate" messages={state.messages} onToggle={() => {}}
        locate={{ sessionId: 's-locate', messageId: 'target', nonce: 1 }} />);
      expect(await screen.findByRole('alert')).toBeTruthy();
      expect(await screen.findByText("Couldn't find that message in this conversation")).toBeTruthy();
      expect(read).toHaveBeenCalledOnce();
    } finally {
      read.mockRestore();
    }
  });
});
