import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import * as markdown from 'react-markdown';
import { api } from '../../api/client';
import { initialChatState, loadHistory, toggleSegment } from './chat';
import type { ChatMessage } from './chat';
import { MessageList } from './MessageList';
import { OutgoingMessage } from './OutgoingMessage';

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

const thread: ChatMessage[] = [
  { id: 'u1', savedId: 'm1', role: 'user', content: 'first question' },
  {
    id: 'a1', role: 'assistant', streaming: false, interrupted: false,
    segments: [{ kind: 'text', id: 'c1', content: 'first answer' }],
  },
  { id: 'u2', savedId: 'm2', role: 'user', content: 'second question' },
  {
    id: 'a2', role: 'assistant', streaming: false, interrupted: false,
    segments: [{ kind: 'text', id: 'c2', content: 'second answer' }],
  },
];

function measureList() {
  const list = screen.getByTestId('message-list');
  Object.defineProperty(list, 'scrollHeight', { configurable: true, value: 2400 });
  Object.defineProperty(list, 'clientHeight', { configurable: true, value: 400 });
  const scrollTo = vi.spyOn(list, 'scrollTo');
  return { list, scrollTo };
}

function page(cursor: number | null, id: string, sessionId = 's-locate', archived = false) {
  return {
    session_id: sessionId, title: '', current: !archived, summary: null,
    has_earlier: cursor !== null, earlier_cursor: cursor,
    items: [{
      id, role: 'user' as const, content: id, at: '', tool_calls: [], reasoning: null,
      tool_name: null, tool_ok: null, interrupted: false,
    }],
  };
}

function stubAnimate(impl: () => { currentTime?: number | null; cancel: () => void }) {
  const original = HTMLElement.prototype.animate;
  const mock = vi.fn(impl);
  Object.defineProperty(HTMLElement.prototype, 'animate', {
    configurable: true,
    writable: true,
    value: mock,
  });
  const restore = () => {
    if (original === undefined) {
      delete (HTMLElement.prototype as { animate?: unknown }).animate;
    } else {
      Object.defineProperty(HTMLElement.prototype, 'animate', {
        configurable: true,
        writable: true,
        value: original,
      });
    }
  };
  return { mock, restore };
}

it('parses only changed Markdown when the last assistant receives a delta', () => {
  const parse = vi.mocked(markdown.default);
  try {
    const saved: ChatMessage = {
      id: 'history', role: 'assistant', streaming: false, interrupted: false,
      segments: [{ id: 'saved', kind: 'text', content: 'saved' }],
    };
    const view = (text: string) => <MessageList messages={[saved, {
      id: 'live', role: 'assistant', streaming: true, interrupted: false,
      segments: [{ id: 'before-tool', kind: 'text', content: 'earlier segment' }, { id: 'answer', kind: 'text', content: text }],
    }]} sessionId="s" onToggle={() => {}} />;
    const { rerender } = render(view('part'));
    parse.mockClear();
    rerender(view('part two'));
    expect(parse.mock.calls.map(([props]) => props.children)).toEqual(['part two']);
    expect(screen.getByText('part two')).toBeTruthy();
  } finally {
    parse.mockClear();
  }
});

it.each([false, true])('previews stored images without filename below and keeps download in viewer/fallback (archived=%s)', archived => {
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
  let state = loadHistory(initialChatState, {
    session_id: 's1', title: '', current: true, summary: null, has_earlier: false,
    items: [{
      id: 'record-1', at: '', role: 'tool', tool_name: 'read_file', tool_calls: [],
      tool_ok: true, content: 'Preview', tool_content_truncated: true, tool_content_length: 900,
      reasoning: null, interrupted: false,
    }],
  }, archived);
  const view = () => <MessageList messages={state.messages} sessionId="s1" onToggle={id => {
    state = toggleSegment(state, id);
    rerender(view());
  }} />;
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
  const read = vi.spyOn(api, 'earlierHistory')
    .mockRejectedValueOnce(new Error('Try again'))
    .mockResolvedValueOnce(page(100, 'middle page', 's-paged', archived))
    .mockResolvedValueOnce(page(null, 'first page', 's-paged', archived));
  const state = loadHistory(initialChatState, page(200, 'last page', 's-paged', archived), archived);
  render(<MessageList archived={archived} sessionId="s-paged" messages={state.messages} onToggle={() => {}} />);
  fireEvent.click(screen.getByRole('button', { name: 'Load earlier messages' }));
  expect((await screen.findByRole('alert')).textContent).toBe('Try again');
  fireEvent.click(screen.getByRole('button', { name: 'Load earlier messages' }));
  await screen.findByText('middle page');
  fireEvent.click(screen.getByRole('button', { name: 'Load earlier messages' }));
  await screen.findByText('first page');
  expect(read.mock.calls.map(args => args.slice(0, 3))).toEqual([
    ['s-paged', 200, archived], ['s-paged', 200, archived], ['s-paged', 100, archived],
  ]);
  expect(screen.getAllByTestId('user-message').map(node => node.textContent)).toEqual(['first page', 'middle page', 'last page']);
  expect(screen.queryByRole('button', { name: 'Load earlier messages' })).toBeNull();
  read.mockRestore();
});

describe('conversation entry motion', () => {
  const select = (version: number, session: string | null, entries: ChatMessage[], loading = false, cached = false) => (
    <MessageList selectionVersion={version} cachedSelection={cached} sessionId={session} messages={entries}
      loading={loading} onToggle={() => {}} />
  );

  function recordEntrances() {
    const content = screen.getByTestId('message-list').firstElementChild!;
    const animate = vi.fn(() => ({ cancel: vi.fn() }));
    Object.defineProperty(content, 'animate', { configurable: true, writable: true, value: animate });
    return animate;
  }

  it('shows cached content immediately and cancels its entrance when a newer selection starts', () => {
    const { rerender } = render(select(0, 'a', messages));
    const animate = recordEntrances();
    rerender(select(1, 'cached', messages, false, true));
    expect(animate).toHaveBeenCalledOnce();
    const entrance = animate.mock.results[0].value;
    rerender(select(1, 'cached', [...messages], false, true));
    expect(entrance.cancel).not.toHaveBeenCalled();

    rerender(select(2, 'cold', [], true));
    expect(entrance.cancel).toHaveBeenCalledOnce();
    rerender(select(3, 'latest', [], true));
    expect(animate).toHaveBeenCalledTimes(1);
    rerender(select(3, 'latest', messages));
    expect(animate).toHaveBeenCalledTimes(2);
    // 同一冷会话后续增量更新不再重复触发切页动画。
    rerender(select(3, 'latest', [...messages]));
    expect(animate).toHaveBeenCalledTimes(2);
  });

  it('skips the loading hint on fast reads and times it from the latest selection', () => {
    vi.useFakeTimers();
    try {
      const hint = () => screen.queryByText('Loading conversation…');
      const tick = (ms: number) => act(() => { vi.advanceTimersByTime(ms); });
      const { rerender } = render(select(1, 'a', [], true));
      tick(40);
      expect(hint()).toBeNull();
      rerender(select(1, 'a', messages));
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

  it('skips entrance motion for new conversations and when reduced motion is requested', () => {
    const { rerender } = render(select(0, 'a', messages));
    const animate = recordEntrances();
    rerender(select(1, null, []));
    rerender(select(1, 'new-id', messages.slice(0, 1)));
    rerender(select(1, 'new-id', messages));
    expect(animate).not.toHaveBeenCalled();

    const media = window.matchMedia('(prefers-reduced-motion: reduce)');
    const preference = vi.spyOn(window, 'matchMedia').mockReturnValue({ ...media, matches: true });
    try {
      rerender(select(2, 'b', messages, false, true));
      expect(screen.getByText('latest answer')).toBeTruthy();
      expect(animate).not.toHaveBeenCalled();
    } finally {
      preference.mockRestore();
    }
  });
});

describe('message list scrolling', () => {
  it('returns to the bottom on send while preserving focus', () => {
    const view = (revision: number) => <><textarea aria-label="Draft" /><MessageList messages={messages}
      sessionId="s" sendRevision={revision} onToggle={() => {}} /></>;
    const { rerender } = render(view(0));
    const { list, scrollTo } = measureList();
    list.scrollTop = 800;
    fireEvent.scroll(list);
    const input = screen.getByRole('textbox');
    input.focus();
    const media = window.matchMedia('(prefers-reduced-motion: no-preference)');
    const motion = vi.spyOn(window, 'matchMedia').mockReturnValue({ ...media, matches: true });
    let frame!: FrameRequestCallback;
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
      act(() => frame(550));
      expect(scrollTo).toHaveBeenLastCalledWith({ top: 3000, behavior: 'instant' });
      expect(screen.getByText('At latest message')).toBeTruthy();
    } finally {
      raf.mockRestore();
      clock.mockRestore();
      motion.mockRestore();
    }
  });

  it('offers a jump only beyond half a viewport and resumes following on click', () => {
    const { rerender } = render(<MessageList messages={messages} sessionId="s" onToggle={() => {}} />);
    const { list, scrollTo } = measureList();
    const button = () => screen.queryByRole('button', { name: 'Scroll to bottom' });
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

  it('follows growth, pauses on scroll-up, resumes at bottom, and jumps on session switch', () => {
    const { rerender } = render(<MessageList messages={messages} sessionId="s-1" onToggle={() => {}} />);
    const { list, scrollTo } = measureList();
    list.scrollTop = 2000;
    fireEvent.scroll(list);

    // 高度更新后的延迟 scroll 事件不应误判为用户上滚。
    Object.defineProperty(list, 'scrollHeight', { value: 3000 });
    fireEvent.scroll(list);
    scrollTo.mockClear();
    rerender(<MessageList messages={[...messages]} sessionId="s-1" onToggle={() => {}} />);
    expect(scrollTo).toHaveBeenLastCalledWith({ top: 3000, behavior: 'instant' });

    // 用户上滚暂停跟随。
    list.scrollTop = 1200;
    scrollTo.mockClear();
    rerender(<MessageList messages={[...messages]} sessionId="s-1" onToggle={() => {}} />);
    expect(scrollTo).not.toHaveBeenCalled();

    // 回到底部恢复跟随。
    list.scrollTop = 2600;
    fireEvent.scroll(list);
    Object.defineProperty(list, 'scrollHeight', { value: 3400 });
    rerender(<MessageList messages={[...messages]} sessionId="s-1" onToggle={() => {}} />);
    expect(scrollTo).toHaveBeenLastCalledWith({ top: 3400, behavior: 'instant' });

    // 切换会话直接跳底。
    rerender(<MessageList messages={messages} sessionId="s-2" onToggle={() => {}} />);
    expect(scrollTo).toHaveBeenLastCalledWith({ top: 3400, behavior: 'instant' });
  });

  it('stays at the end on layout changes and yields smooth follow to wheel input', () => {
    const observe = vi.fn();
    const disconnect = vi.fn();
    let resize = () => {};
    vi.stubGlobal('ResizeObserver', class {
      observe = observe;
      disconnect = disconnect;
      constructor(callback: () => void) { resize = callback; }
    });
    const media = window.matchMedia('(prefers-reduced-motion: no-preference)');
    const motion = vi.spyOn(window, 'matchMedia').mockReturnValue({ ...media, matches: true });
    let frame: FrameRequestCallback | null = null;
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => { frame = cb; return 7; });
    const caf = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => { frame = null; });
    const clock = vi.spyOn(performance, 'now').mockReturnValue(0);
    try {
      const { rerender, unmount } = render(<MessageList messages={messages} sessionId="s-1" onToggle={() => {}} />);
      const { list, scrollTo } = measureList();
      expect(observe).toHaveBeenCalledWith(list);
      list.scrollTop = 2000;
      fireEvent.scroll(list);
      scrollTo.mockClear();

      Object.defineProperty(list, 'clientHeight', { value: 310 });
      Object.defineProperty(list, 'offsetWidth', { value: 720 });
      Object.defineProperty(list, 'clientWidth', { configurable: true, value: 705 });
      resize();
      expect(list.parentElement?.style.getPropertyValue('--message-scrollbar-width')).toBe('15px');
      expect(scrollTo).toHaveBeenLastCalledWith({ top: 2400, behavior: 'instant' });

      Object.defineProperty(list, 'scrollHeight', { value: 2600 });
      rerender(<MessageList messages={[...messages]} sessionId="s-1" onToggle={() => {}} />);
      expect(frame).not.toBeNull();
      fireEvent.wheel(list);
      expect(caf).toHaveBeenCalledWith(7);
      expect(frame).toBeNull();

      unmount();
      expect(disconnect).toHaveBeenCalledOnce();
    } finally {
      raf.mockRestore();
      caf.mockRestore();
      clock.mockRestore();
      motion.mockRestore();
      vi.unstubAllGlobals();
    }
  });
});

describe('message rail and locating', () => {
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

  it('renders Retry under the latest assistant or retryable error line, not plain info notices', () => {
    const onRetry = vi.fn().mockResolvedValue(true);
    const { rerender } = render(
      <MessageList messages={thread} sessionId="s" onToggle={() => {}} onMessageAction={vi.fn()} onRetry={onRetry} />,
    );
    const retry = screen.getByRole('button', { name: 'Retry last turn' });
    expect(screen.getAllByTestId('assistant-message')[1].contains(retry)).toBe(true);
    fireEvent.click(retry);
    expect(onRetry).toHaveBeenCalledWith('s', 'm2');

    rerender(
      <MessageList
        messages={[
          { id: 'u1', savedId: 'm1', role: 'user', content: 'hello' },
          { id: 'err1', role: 'info', content: 'Reply failed: RateLimitError', retryable: true },
        ]}
        sessionId="s" onToggle={() => {}} onMessageAction={vi.fn()} onRetry={onRetry}
      />,
    );
    const errRetry = screen.getByRole('button', { name: 'Retry last turn' });
    expect(screen.getByText(/Reply failed/).closest('.info-line')?.contains(errRetry)).toBe(true);

    rerender(
      <MessageList
        messages={[...thread, { id: 'notice-1', role: 'info', content: 'Context compacted.' }]}
        sessionId="s" onToggle={() => {}} onMessageAction={vi.fn()} onRetry={onRetry}
      />,
    );
    expect(screen.getAllByTestId('assistant-message')[1].contains(screen.getByRole('button', { name: 'Retry last turn' }))).toBe(true);
  });

  it('requires confirmation before undoing, defaults focus to Cancel, and keeps mobile actions open while pending', async () => {
    vi.useFakeTimers();
    let resolveUndo!: (ok: boolean) => void;
    const onAction = vi.fn(() => new Promise<boolean>(done => { resolveUndo = done; }));
    try {
      render(<MessageList messages={thread} sessionId="s" onToggle={() => {}} onMessageAction={onAction} />);
      const users = screen.getAllByTestId('user-message');
      const latestBubble = users[1].querySelector('.bubble')!;

      fireEvent.pointerDown(latestBubble, { button: 0, pointerType: 'touch', clientX: 20, clientY: 20 });
      act(() => { vi.advanceTimersByTime(460); });
      fireEvent.pointerUp(latestBubble);
      expect(users[1].className).toContain('is-actions-open');

      fireEvent.click(screen.getByRole('button', { name: 'Undo last turn' }));
      const dialog = screen.getByRole('alertdialog', { name: 'Confirm undo last turn' });
      expect(document.activeElement).toBe(dialog.querySelector('button:first-of-type'));
      expect(onAction).not.toHaveBeenCalled();

      fireEvent.keyDown(dialog, { key: 'Escape' });
      expect(screen.queryByRole('alertdialog')).toBeNull();
      expect(users[1].className).toContain('is-actions-open');

      fireEvent.click(screen.getByRole('button', { name: 'Undo last turn' }));
      fireEvent.click(screen.getByRole('alertdialog', { name: 'Confirm undo last turn' }).querySelector('button.is-danger')!);
      expect(onAction).toHaveBeenCalledWith('s', 'm2');
      expect(users[1].className).toContain('is-actions-open');

      await act(async () => {
        resolveUndo(true);
        await Promise.resolve();
      });
      expect(users[1].className).not.toContain('is-actions-open');
    } finally {
      vi.useRealTimers();
    }
  });

  it('opens inline edit on touch tap of the latest user bubble without hijacking desktop clicks', () => {
    vi.useFakeTimers();
    const onEdit = vi.fn();
    const pointerDown = (target: Element, pointerType: string, clientX = 0, clientY = 0) => {
      const event = new MouseEvent('pointerdown', { bubbles: true, button: 0, clientX, clientY });
      Object.defineProperty(event, 'pointerType', { value: pointerType });
      fireEvent(target, event);
    };
    try {
      render(<MessageList messages={thread} sessionId="s" onToggle={() => {}} onMessageAction={vi.fn()} onEdit={onEdit} />);
      const users = screen.getAllByTestId('user-message');
      const earlierBubble = users[0].querySelector('.bubble')!;
      const latestBubble = users[1].querySelector('.bubble')!;

      pointerDown(earlierBubble, 'touch');
      fireEvent.pointerUp(earlierBubble);
      fireEvent.click(earlierBubble);
      pointerDown(latestBubble, 'mouse');
      fireEvent.pointerUp(latestBubble);
      fireEvent.click(latestBubble);
      expect(onEdit).not.toHaveBeenCalled();

      pointerDown(latestBubble, 'touch');
      fireEvent.pointerUp(latestBubble);
      fireEvent.click(latestBubble);
      expect(onEdit).toHaveBeenCalledWith('s', 'm2');
      onEdit.mockClear();

      // 长按超过 450ms 打开操作条，点外部收起。
      pointerDown(latestBubble, 'touch', 20, 20);
      act(() => { vi.advanceTimersByTime(460); });
      fireEvent.pointerUp(latestBubble);
      fireEvent.click(latestBubble);
      expect(users[1].className).toContain('is-actions-open');
      expect(onEdit).not.toHaveBeenCalled();
      fireEvent.pointerDown(users[0]);
      expect(users[1].className).not.toContain('is-actions-open');
    } finally {
      vi.useRealTimers();
    }
  });

  it('jumps to the clicked rail tick and locates loaded messages without leaking across sessions', () => {
    stubListMetrics(2400, 400);
    try {
      const { rerender } = render(<MessageList messages={thread} sessionId="s" onToggle={() => {}} />);
      const scrollTo = vi.spyOn(screen.getByTestId('message-list'), 'scrollTo');
      fireEvent.click(screen.getByRole('button', { name: /^Message 1 of 2/ }));
      expect(scrollTo).toHaveBeenCalledWith({ top: 0, behavior: 'instant' });
      expect(screen.getAllByTestId('user-message')[0].className).toContain('is-located');

      rerender(<MessageList messages={thread} sessionId="s" onToggle={() => {}}
        locate={{ sessionId: 's', messageId: 'm2', nonce: 1 }} />);
      expect(screen.getAllByTestId('user-message')[1].className).toContain('is-located');

      rerender(<MessageList messages={thread} sessionId="s" onToggle={() => {}}
        locate={{ sessionId: 'other', messageId: 'm1', nonce: 2 }} />);
      expect(screen.getAllByTestId('user-message')[0].className).not.toContain('is-located');

      rerender(<MessageList messages={thread} sessionId="other" onToggle={() => {}}
        locate={{ sessionId: 's', messageId: 'm2', nonce: 1 }} />);
      screen.getAllByTestId('user-message')[1].classList.remove('is-located');
      rerender(<MessageList messages={thread} sessionId="s" onToggle={() => {}}
        locate={{ sessionId: 's', messageId: 'm2', nonce: 1 }} />);
      expect(screen.getAllByTestId('user-message')[1].className).not.toContain('is-located');
    } finally {
      restoreListMetrics();
    }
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
      expect(entries.get('search-locate')?.[0].toString()).toBe('second');
      vi.advanceTimersByTime(3300);
      expect(entries.has('search-locate')).toBe(false);
    } finally {
      vi.unstubAllGlobals();
      vi.useRealTimers();
    }
  });

  it.each([
    { name: 'finds target', fail: false },
    { name: 'stops on read error', fail: true },
  ])('pages earlier history when locating ($name)', async ({ fail }) => {
    const read = vi.spyOn(api, 'earlierHistory');
    if (fail) read.mockRejectedValue(new Error('Try again.'));
    else read.mockResolvedValue(page(null, 'target'));
    const state = loadHistory(initialChatState, page(200, 'latest'));
    try {
      render(<MessageList sessionId="s-locate" messages={state.messages} onToggle={() => {}}
        locate={{ sessionId: 's-locate', messageId: 'target', nonce: 1 }} />);
      if (fail) {
        expect(await screen.findByRole('alert')).toBeTruthy();
        expect(await screen.findByText("Couldn't find that message in this conversation")).toBeTruthy();
      } else {
        const row = await screen.findByText('target');
        expect(row.closest('.turn')?.className).toContain('is-located');
      }
      expect(read).toHaveBeenCalledOnce();
    } finally {
      read.mockRestore();
    }
  });
});

describe('pill motion states', () => {
  it('marks streaming thinking/tool pills as running and clears running when settled', () => {
    const live: ChatMessage[] = [{
      id: 'a-live', role: 'assistant', streaming: true, interrupted: false,
      segments: [
        { kind: 'thinking', id: 'th-1', phase: 1, text: 'pondering', done: false, collapsed: true, expanded: false, seconds: null },
        { kind: 'tool', id: 'tl-1', name: 'recall', display: '', done: false, ok: null, expanded: false },
      ],
    }];
    const { rerender } = render(<MessageList sessionId="s" messages={live} onToggle={() => {}} />);
    expect(screen.getByTestId('thinking').className).toContain('fold-running');
    expect(screen.getByTestId('tool-event').className).toContain('fold-running');

    rerender(<MessageList sessionId="s" messages={[{
      id: 'a-live', role: 'assistant', streaming: false, interrupted: false,
      segments: [
        { kind: 'thinking', id: 'th-1', phase: 1, text: 'pondering', done: true, collapsed: true, expanded: false, seconds: 1.4 },
        { kind: 'tool', id: 'tl-1', name: 'recall', display: '1 fact', done: true, ok: true, expanded: false },
      ],
    }]} onToggle={() => {}} />);
    expect(screen.getByTestId('thinking').className).not.toContain('fold-running');
    expect(screen.getByTestId('tool-event').className).not.toContain('fold-running');
  });

  it('shows pending and compacting status pills before first token and mid-turn', () => {
    const waiting: ChatMessage[] = [
      { id: 'u-1', role: 'user', content: 'hi' },
      { id: 'a-wait', role: 'assistant', streaming: true, interrupted: false, segments: [] },
    ];
    const { rerender } = render(<MessageList sessionId="s" messages={waiting} onToggle={() => {}} />);
    expect(screen.getByTestId('reply-pending').textContent).toContain('Responding…');

    rerender(<MessageList sessionId="s" messages={waiting} compaction="running" onToggle={() => {}} />);
    expect(screen.getByTestId('reply-pending').textContent).toContain('Compacting context…');

    const midTurn: ChatMessage[] = [
      { id: 'u-1', role: 'user', content: 'hi' },
      {
        id: 'a-wait', role: 'assistant', streaming: true, interrupted: false,
        segments: [{ kind: 'tool', id: 'tool-1', name: 'recall', display: '1 fact', done: true, ok: true, expanded: false }],
      },
    ];
    rerender(<MessageList sessionId="s" messages={midTurn} compaction="running" onToggle={() => {}} />);
    expect(screen.queryByTestId('reply-pending')).toBeNull();
    expect(screen.getByTestId('reply-compacting').textContent).toContain('Compacting context…');

    rerender(<MessageList sessionId="s" messages={midTurn} compaction="done" onToggle={() => {}} />);
    expect(screen.queryByTestId('reply-compacting')).toBeNull();
  });

  it('keeps read/review tools grouped collapsed while displaying committed memory write pills expanded with diff', () => {
    const review = JSON.stringify({ status: 'review_required', related: [{ id: 'm-1', text: '旧记忆' }] });
    const commit = JSON.stringify({
      previous: { id: 'm-1', status: 'active', topic: 'drinks', text: '早饭喝牛奶' },
      memory: { id: 'm-2', status: 'active', topic: 'drinks', text: '早饭喝黑咖啡' },
    });
    let state = loadHistory(initialChatState, {
      session_id: 's-diff',
      title: 'Memory diff',
      has_earlier: false,
      summary: null,
      current: true,
      items: [
        {
          id: 'a1', role: 'assistant', content: '已更新记忆。', at: '', reasoning: null,
          tool_calls: [
            { id: 'c1', name: 'recall' },
            { id: 'c2', name: 'correct' },
            { id: 'c3', name: 'correct' },
          ],
          tool_name: null, tool_ok: null, interrupted: false,
        },
        {
          id: 't1', role: 'tool', content: JSON.stringify({ results: [] }), at: '', reasoning: null,
          tool_calls: [], tool_call_id: 'c1', tool_name: 'recall', tool_ok: true, interrupted: false,
        },
        {
          id: 't2', role: 'tool', content: review, at: '', reasoning: null,
          tool_calls: [], tool_call_id: 'c2', tool_name: 'correct', tool_ok: true, interrupted: false,
        },
        {
          id: 't3', role: 'tool', content: commit, at: '', reasoning: null,
          tool_calls: [], tool_call_id: 'c3', tool_name: 'correct', tool_ok: true, interrupted: false,
        },
      ],
    });
    const onToggle = (id: string) => { state = toggleSegment(state, id); };
    const { rerender } = render(<MessageList sessionId="s-diff" messages={state.messages} onToggle={onToggle} />);

    // 前两条（recall + review_required）仍收纳在折叠的 2 tool calls 组里
    expect(screen.getByTestId('tool-group').textContent).toContain('2 tool calls');
    expect(screen.queryByTestId('tool-group-body')).toBeNull();

    // 已落盘的 correct 独立作为药丸且默认展开，直接展示改动前后内容
    const pill = screen.getByTestId('tool-event');
    expect(pill.textContent).toContain('correct');
    expect(screen.getByTestId('tool-body').textContent).toContain('早饭喝牛奶');
    expect(screen.getByTestId('tool-body').textContent).toContain('早饭喝黑咖啡');

    // 点击药丸仍可手动收起
    fireEvent.click(within(pill).getByRole('button'));
    rerender(<MessageList sessionId="s-diff" messages={state.messages} onToggle={onToggle} />);
    expect(screen.queryByTestId('tool-body')).toBeNull();
  });
});

describe('outgoing send pop motion', () => {
  it('pops a newly sent message, continues fast receipt handoff, and skips slow/history rows', () => {
    const media = window.matchMedia('(prefers-reduced-motion: no-preference)');
    const motion = vi.spyOn(window, 'matchMedia').mockReturnValue({ ...media, matches: true });
    let now = 1000;
    const clock = vi.spyOn(performance, 'now').mockImplementation(() => now);
    const animations: { currentTime?: number | null; cancel: () => void }[] = [];
    const { mock: animate, restore: restoreAnimate } = stubAnimate(() => {
      const handle = { currentTime: 0 as number | null, cancel: vi.fn() };
      animations.push(handle);
      return handle;
    });
    try {
      const item = { id: 'sub-fast', sessionId: null, text: 'hello', attachments: [] };
      const { rerender } = render(
        <MessageList
          sessionId={null}
          messages={[]}
          outgoing={[<OutgoingMessage key={item.id} item={item} retry={async () => {}} discard={() => {}} />]}
          onToggle={() => {}}
        />,
      );
      expect(animate).toHaveBeenCalledTimes(1);
      expect(animations[0].currentTime).toBe(0);

      // 40ms 后回执到达，无缝接续剩余帧。
      now = 1040;
      rerender(
        <MessageList
          sessionId="s-new"
          messages={[{ id: 'u-1', savedId: 'm-1', submissionId: 'sub-fast', role: 'user', content: 'hello' }]}
          outgoing={[]}
          onToggle={() => {}}
        />,
      );
      expect(animate).toHaveBeenCalledTimes(2);
      expect(animations[1].currentTime).toBe(40);

      // 慢回执超过 260ms 不再重播；历史和恢复失败消息不触发。
      now = 2000;
      const slowItem = { id: 'sub-slow', sessionId: 's-new', text: 'later', attachments: [] };
      rerender(
        <MessageList
          sessionId="s-new"
          messages={[{ id: 'u-1', savedId: 'm-1', submissionId: 'sub-fast', role: 'user', content: 'hello' }]}
          outgoing={[<OutgoingMessage key={slowItem.id} item={slowItem} retry={async () => {}} discard={() => {}} />]}
          onToggle={() => {}}
        />,
      );
      expect(animate).toHaveBeenCalledTimes(3);

      now = 2400;
      rerender(
        <MessageList
          sessionId="s-new"
          messages={[
            { id: 'u-1', savedId: 'm-1', submissionId: 'sub-fast', role: 'user', content: 'hello' },
            { id: 'u-2', savedId: 'm-2', submissionId: 'sub-slow', role: 'user', content: 'later' },
          ]}
          outgoing={[]}
          onToggle={() => {}}
        />,
      );
      expect(animate).toHaveBeenCalledTimes(3);

      // 编辑重发（sendRevision 递增）触发弹出动画。
      now = 3000;
      rerender(
        <MessageList
          sessionId="s-new"
          sendRevision={1}
          messages={[{ id: 'u-edited', savedId: 'm-edited', role: 'user', content: 'edited question' }]}
          outgoing={[]}
          onToggle={() => {}}
        />,
      );
      expect(animate).toHaveBeenCalledTimes(4);
      expect(animations[3].currentTime).toBe(0);
    } finally {
      restoreAnimate();
      clock.mockRestore();
      motion.mockRestore();
    }
  });
});

it('omits empty text bubbles for attachment-only user messages and places delivery status at attachment bottom-left', () => {
  const { container } = render(
    <MessageList
      sessionId="s-img"
      messages={[{
        id: 'u-img', savedId: 'm-img', role: 'user', content: '',
        attachments: [{ id: 'a1', name: 'shot.png', size: 120, media_type: 'image/png' }],
      }]}
      outgoing={[
        <OutgoingMessage
          key="out-1"
          item={{ id: 'out-1', sessionId: 's-img', text: '', attachments: [{ id: '0', name: 'shot.png', media_type: 'image/png' }] }}
          retry={async () => {}}
          discard={() => {}}
        />,
        <OutgoingMessage
          key="out-2"
          item={{ id: 'out-2', sessionId: 's-img', text: '看看这张图', attachments: [{ id: '1', name: 'shot2.png', media_type: 'image/png' }] }}
          retry={async () => {}}
          discard={() => {}}
        />,
      ]}
      onToggle={() => {}}
    />,
  );
  expect(container.querySelectorAll('.bubble')).toHaveLength(1);
  expect(container.querySelectorAll('.message-attachments')).toHaveLength(3);

  const imgOnly = container.querySelector('[data-submission-id="out-1"]')!;
  expect(imgOnly.querySelectorAll('.delivery-line')).toHaveLength(1);
  const imgOnlyLine = imgOnly.querySelector('.delivery-line.delivery-line-attachments')!;
  expect(imgOnlyLine.querySelector('.delivery-dots')).toBeTruthy();
  expect(imgOnlyLine.querySelector('.message-attachments')).toBeTruthy();

  const textAndImg = container.querySelector('[data-submission-id="out-2"]')!;
  const lines = textAndImg.querySelectorAll('.delivery-line');
  expect(lines).toHaveLength(2);
  expect(lines[0].querySelector('.delivery-dots')).toBeNull();
  expect(lines[1].classList.contains('delivery-line-attachments')).toBe(true);
  expect(lines[1].querySelector('.delivery-dots')).toBeTruthy();
});
