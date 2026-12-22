import { act, fireEvent, render, screen } from '@testing-library/react';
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
    expect(animate).toHaveBeenCalledWith(
      [{ opacity: 0.25, transform: 'translateY(6px)' }, { opacity: 1, transform: 'translateY(0)' }],
      { duration: 210, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' },
    );
    const entrance = animate.mock.results[0].value;
    rerender(select(1, 'cached', [...messages], false, true));
    expect(entrance.cancel).not.toHaveBeenCalled();

    rerender(select(2, 'cold', [], true));
    expect(entrance.cancel).toHaveBeenCalledOnce();
    expect(screen.queryByText('Loading conversation…')).toBeNull();
    rerender(select(3, 'latest', [], true));
    expect(animate).toHaveBeenCalledTimes(1);
    rerender(select(3, 'latest', messages));
    expect(animate).toHaveBeenCalledTimes(2);
    // 同一冷会话后续增量更新不再重复触发切页动画。
    rerender(select(3, 'latest', [...messages]));
    expect(animate).toHaveBeenCalledTimes(2);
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

  it('glides smoothly as streaming content grows and yields immediately to user wheel input', () => {
    const { rerender } = render(<MessageList messages={messages} sessionId="s-glide" onToggle={() => {}} />);
    const { list, scrollTo } = measureList();
    list.scrollTop = 2000;
    fireEvent.scroll(list);

    const media = window.matchMedia('(prefers-reduced-motion: no-preference)');
    const motion = vi.spyOn(window, 'matchMedia').mockReturnValue({ ...media, matches: true });
    let frame: FrameRequestCallback | null = null;
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(callback => { frame = callback; return 7; });
    const caf = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => { frame = null; });
    const clock = vi.spyOn(performance, 'now').mockReturnValue(0);
    scrollTo.mockImplementation(options => { list.scrollTop = (options as ScrollToOptions).top!; });
    try {
      Object.defineProperty(list, 'scrollHeight', { value: 2600 });
      rerender(<MessageList messages={[...messages]} sessionId="s-glide" onToggle={() => {}} />);
      expect(frame).not.toBeNull();
      // 第一帧按阻尼平滑推进，不会瞬间跳到 2200。
      act(() => frame!(16));
      expect(list.scrollTop).toBeGreaterThan(2000);
      expect(list.scrollTop).toBeLessThan(2200);

      // 用户滚动滚轮立即取消自动平滑追底。
      fireEvent.wheel(list);
      expect(caf).toHaveBeenCalledWith(7);
      expect(frame).toBeNull();

      // 切换到冷会话（先空列表 loading，再到达历史）应直接瞬时贴底，不触发平滑滚动。
      scrollTo.mockClear();
      raf.mockClear();
      rerender(<MessageList messages={[]} sessionId="s-cold" loading onToggle={() => {}} />);
      list.scrollTop = 0;
      Object.defineProperty(list, 'scrollHeight', { value: 3000 });
      rerender(<MessageList messages={messages} sessionId="s-cold" loading={false} onToggle={() => {}} />);
      expect(raf).not.toHaveBeenCalled();
      expect(scrollTo).toHaveBeenLastCalledWith({ top: 3000, behavior: 'instant' });
    } finally {
      raf.mockRestore();
      caf.mockRestore();
      clock.mockRestore();
      motion.mockRestore();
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

  it('renders the Retry action under the latest assistant reply and invokes onRetry', () => {
    const onAction = vi.fn().mockResolvedValue(true);
    const onRetry = vi.fn().mockResolvedValue(true);
    render(<MessageList messages={thread} sessionId="s" onToggle={() => {}} onMessageAction={onAction} onRetry={onRetry} />);
    const retry = screen.getByRole('button', { name: 'Retry last turn' });
    const assistants = screen.getAllByTestId('assistant-message');
    expect(assistants[1].contains(retry)).toBe(true);
    expect(screen.getAllByTestId('user-message')[1].contains(retry)).toBe(false);
    fireEvent.click(retry);
    expect(onRetry).toHaveBeenCalledWith('s', 'm2');
  });

  it('renders the Retry action under a retryable Reply failed info line and ignores plain info notices', () => {
    const onAction = vi.fn().mockResolvedValue(true);
    const onRetry = vi.fn().mockResolvedValue(true);
    const failedThread: ChatMessage[] = [
      { id: 'u1', savedId: 'm1', role: 'user', content: 'hello' },
      { id: 'err1', role: 'info', content: 'Reply failed: LLM call failed: RateLimitError', retryable: true },
    ];
    const { rerender } = render(
      <MessageList messages={failedThread} sessionId="s" onToggle={() => {}} onMessageAction={onAction} onRetry={onRetry} />,
    );
    const retry = screen.getByRole('button', { name: 'Retry last turn' });
    expect(screen.getByText(/Reply failed/).closest('.info-line')?.contains(retry)).toBe(true);
    fireEvent.click(retry);
    expect(onRetry).toHaveBeenCalledWith('s', 'm1');

    // 助手回复之后跟一条普通 info 提示（如命令输出）时，重试按钮仍归属助手回复，不能被 info 行抢走。
    const withNotice: ChatMessage[] = [
      ...thread,
      { id: 'notice-1', role: 'info', content: 'Context compacted.' },
    ];
    rerender(<MessageList messages={withNotice} sessionId="s" onToggle={() => {}} onMessageAction={onAction} onRetry={onRetry} />);
    const nextRetry = screen.getByRole('button', { name: 'Retry last turn' });
    const assistants = screen.getAllByTestId('assistant-message');
    expect(assistants[1].contains(nextRetry)).toBe(true);
    expect(screen.getByText('Context compacted.').contains(nextRetry)).toBe(false);
  });

  it('requires confirmation before undoing, defaults focus to Cancel, and keeps mobile actions open while pending', async () => {
    vi.useFakeTimers();
    let resolveUndo!: (ok: boolean) => void;
    const onAction = vi.fn(() => new Promise<boolean>(done => { resolveUndo = done; }));
    try {
      render(<MessageList messages={thread} sessionId="s" onToggle={() => {}} onMessageAction={onAction} />);
      const users = screen.getAllByTestId('user-message');
      const latestBubble = users[1].querySelector('.bubble')!;

      // 长按打开触屏操作条，点 Undo 弹出二次确认且默认聚焦 Cancel。
      fireEvent.pointerDown(latestBubble, { button: 0, pointerType: 'touch', clientX: 20, clientY: 20 });
      act(() => { vi.advanceTimersByTime(460); });
      fireEvent.pointerUp(latestBubble);
      expect(users[1].className).toContain('is-actions-open');

      fireEvent.click(screen.getByRole('button', { name: 'Undo last turn' }));
      const dialog = screen.getByRole('alertdialog', { name: 'Confirm undo last turn' });
      const cancel = dialog.querySelector<HTMLButtonElement>('button:first-of-type')!;
      expect(document.activeElement).toBe(cancel);
      expect(onAction).not.toHaveBeenCalled();

      // Escape 关闭确认浮层时，不连带收起外层操作条。
      fireEvent.keyDown(dialog, { key: 'Escape' });
      expect(screen.queryByRole('alertdialog')).toBeNull();
      expect(users[1].className).toContain('is-actions-open');

      fireEvent.click(screen.getByRole('button', { name: 'Undo last turn' }));
      const confirmUndo = screen.getByRole('alertdialog', { name: 'Confirm undo last turn' })
        .querySelector<HTMLButtonElement>('button.is-danger')!;
      fireEvent.click(confirmUndo);
      expect(onAction).toHaveBeenCalledWith('s', 'm2');
      // 慢响应期间保持操作条打开，确保移动端能看到 Undoing… 进行态。
      expect(users[1].className).toContain('is-actions-open');
      expect(screen.getByRole('button', { name: 'Undo last turn' }).getAttribute('aria-busy')).toBe('true');

      await act(async () => {
        resolveUndo(true);
        await Promise.resolve();
      });
      expect(users[1].className).not.toContain('is-actions-open');
    } finally {
      vi.useRealTimers();
    }
  });

  it('opens inline edit on touch tap of the latest user bubble without hijacking desktop mouse clicks', () => {
    vi.useFakeTimers();
    const onAction = vi.fn().mockResolvedValue(true);
    const onEdit = vi.fn();
    const pointerDown = (target: Element, init: { pointerType: string; clientX?: number; clientY?: number }) => {
      const event = new MouseEvent('pointerdown', {
        bubbles: true, button: 0, clientX: init.clientX ?? 0, clientY: init.clientY ?? 0,
      });
      Object.defineProperty(event, 'pointerType', { value: init.pointerType });
      fireEvent(target, event);
    };
    try {
      render(<MessageList messages={thread} sessionId="s" onToggle={() => {}} onMessageAction={onAction} onEdit={onEdit} />);
      const users = screen.getAllByTestId('user-message');
      const earlierBubble = users[0].querySelector('.bubble')!;
      const latestBubble = users[1].querySelector('.bubble')!;

      // 更早的历史用户气泡触屏点击不进入编辑。
      pointerDown(earlierBubble, { pointerType: 'touch' });
      fireEvent.pointerUp(earlierBubble);
      fireEvent.click(earlierBubble);
      expect(onEdit).not.toHaveBeenCalled();

      // 桌面鼠标点击（包括双击选词首击）不抢占进入编辑，避免打断划词复制。
      pointerDown(latestBubble, { pointerType: 'mouse' });
      fireEvent.pointerUp(latestBubble);
      fireEvent.click(latestBubble);
      expect(onEdit).not.toHaveBeenCalled();

      // 触屏轻点最新已发送气泡直接进入编辑。
      pointerDown(latestBubble, { pointerType: 'touch' });
      fireEvent.pointerUp(latestBubble);
      fireEvent.click(latestBubble);
      expect(onEdit).toHaveBeenCalledWith('s', 'm2');
      onEdit.mockClear();

      // 长按超过 450ms 打开操作条，松手点击不误触编辑，点外部后收起。
      pointerDown(latestBubble, { pointerType: 'touch', clientX: 20, clientY: 20 });
      act(() => { vi.advanceTimersByTime(460); });
      fireEvent.pointerUp(latestBubble);
      fireEvent.click(latestBubble);
      expect(users[1].className).toContain('is-actions-open');
      expect(onEdit).not.toHaveBeenCalled();

      fireEvent.pointerDown(users[0]);
      expect(users[1].className).not.toContain('is-actions-open');

      // 长按期间大幅滑动取消触发。
      pointerDown(latestBubble, { pointerType: 'touch', clientX: 20, clientY: 20 });
      fireEvent(latestBubble, new MouseEvent('pointermove', { bubbles: true, clientX: 20, clientY: 45 }));
      act(() => { vi.advanceTimersByTime(500); });
      fireEvent.pointerUp(latestBubble);
      expect(users[1].className).not.toContain('is-actions-open');
    } finally {
      vi.useRealTimers();
    }
  });

  it('clears retained retry min-height when the reply target changes before streaming ends', () => {
    const initial: ChatMessage[] = [
      { id: 'u1', savedId: 'm1', role: 'user', content: 'hello' },
      { id: 'a1', role: 'assistant', streaming: false, interrupted: false,
        segments: [{ kind: 'text', id: 'c1', content: 'long reply' }] },
    ];
    const { rerender } = render(<MessageList messages={initial} sessionId="s" onToggle={() => {}} />);
    const settled = screen.getByTestId('assistant-message');
    Object.defineProperty(settled, 'offsetHeight', { configurable: true, value: 180 });
    rerender(<MessageList messages={[...initial]} sessionId="s" onToggle={() => {}} />);

    // 切换到重试等待态：新助手占位保留 180px 最小高度。
    const retrying: ChatMessage[] = [
      initial[0],
      { id: 'retry-1', role: 'assistant', streaming: true, interrupted: false, segments: [] },
    ];
    rerender(<MessageList messages={retrying} sessionId="s" onToggle={() => {}} />);
    const pendingEl = screen.getByTestId('assistant-message');
    expect(pendingEl.style.minHeight).toBe('180px');

    // 流式尚未结束时追加一条新用户消息（例如中途插话），原占位行必须清掉残留 minHeight。
    rerender(
      <MessageList
        messages={[...retrying, { id: 'u2', savedId: 'm2', role: 'user', content: 'follow up' }]}
        sessionId="s"
        onToggle={() => {}}
      />,
    );
    expect(pendingEl.style.minHeight).toBe('');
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

describe('pill motion states', () => {
  it('marks streaming thinking and tool pills as live and running, and clears running when done', () => {
    const liveMessages: ChatMessage[] = [
      {
        id: 'a-live',
        role: 'assistant',
        streaming: true,
        interrupted: false,
        segments: [
          { kind: 'thinking', id: 'th-1', phase: 1, text: 'pondering', done: false, collapsed: true, expanded: false, seconds: null },
          { kind: 'tool', id: 'tl-1', name: 'recall', display: '', done: false, ok: null, expanded: false },
        ],
      },
      {
        id: 'a-group',
        role: 'assistant',
        streaming: true,
        interrupted: false,
        segments: [
          { kind: 'tool', id: 'g-1', name: 'recall', display: 'hit 1', done: true, ok: true, expanded: true },
          { kind: 'tool', id: 'g-2', name: 'search', display: '', done: false, ok: null, expanded: true },
        ],
      },
    ];
    const { rerender } = render(<MessageList sessionId="s" messages={liveMessages} onToggle={() => {}} />);

    const thinking = screen.getByTestId('thinking');
    expect(thinking.className).toContain('fold-live');
    expect(thinking.className).toContain('fold-running');
    expect(thinking.querySelector('.fold-pulse')).toBeTruthy();

    const singleTool = screen.getByTestId('tool-event');
    expect(singleTool.className).toContain('fold-live');
    expect(singleTool.className).toContain('fold-running');
    expect(singleTool.querySelector('.fold-pulse')).toBeTruthy();

    const group = screen.getByTestId('tool-group');
    expect(group.className).toContain('fold-live');
    expect(group.className).toContain('fold-running');
    expect(group.querySelector('.fold-summary .fold-pulse')).toBeTruthy();
    expect(group.querySelector('.tool-item-running .fold-pulse')).toBeTruthy();

    // 历史消息（非流式且已完成）不带 fold-live 和 fold-running，加载历史不触发入场和脉冲。
    const settledMessages: ChatMessage[] = [
      {
        id: 'a-live',
        role: 'assistant',
        streaming: false,
        interrupted: false,
        segments: [
          { kind: 'thinking', id: 'th-1', phase: 1, text: 'pondering', done: true, collapsed: true, expanded: false, seconds: 1.4 },
          { kind: 'tool', id: 'tl-1', name: 'recall', display: '1 fact', done: true, ok: true, expanded: false },
        ],
      },
    ];
    rerender(<MessageList sessionId="s" messages={settledMessages} onToggle={() => {}} />);

    const settledThinking = screen.getByTestId('thinking');
    expect(settledThinking.className).not.toContain('fold-live');
    expect(settledThinking.className).not.toContain('fold-running');
    expect(settledThinking.querySelector('.fold-pulse')).toBeNull();

    const settledTool = screen.getByTestId('tool-event');
    expect(settledTool.className).not.toContain('fold-live');
    expect(settledTool.className).not.toContain('fold-running');
    expect(settledTool.querySelector('.fold-pulse')).toBeNull();
  });

  it('shows a pending pill while waiting for the first streaming segment and replaces it once content arrives', () => {
    const waiting: ChatMessage[] = [
      { id: 'u-1', role: 'user', content: 'hi' },
      { id: 'a-wait', role: 'assistant', streaming: true, interrupted: false, segments: [] },
    ];
    const { rerender } = render(<MessageList sessionId="s" messages={waiting} onToggle={() => {}} />);

    const pending = screen.getByTestId('reply-pending');
    expect(pending.textContent).toContain('Responding…');
    expect(pending.className).toContain('fold-live');
    expect(pending.className).toContain('fold-running');
    expect(pending.querySelector('.fold-pulse')).toBeTruthy();

    rerender(
      <MessageList
        sessionId="s"
        messages={[
          { id: 'u-1', role: 'user', content: 'hi' },
          {
            id: 'a-wait',
            role: 'assistant',
            streaming: true,
            interrupted: false,
            segments: [{ kind: 'text', id: 'c-1', content: 'hello' }],
          },
        ]}
        onToggle={() => {}}
      />,
    );
    expect(screen.queryByTestId('reply-pending')).toBeNull();
    expect(screen.getByText('hello')).toBeTruthy();
  });

  it('shows Compacting context status in the live pill both before first token and mid-turn', () => {
    const waiting: ChatMessage[] = [
      { id: 'u-1', role: 'user', content: 'hi' },
      { id: 'a-wait', role: 'assistant', streaming: true, interrupted: false, segments: [] },
    ];
    const { rerender } = render(
      <MessageList sessionId="s" messages={waiting} compaction="running" onToggle={() => {}} />,
    );

    expect(screen.getByTestId('reply-pending').textContent).toContain('Compacting context…');

    rerender(
      <MessageList sessionId="s" messages={waiting} compaction="done" onToggle={() => {}} />,
    );
    expect(screen.getByTestId('reply-pending').textContent).toContain('Responding…');

    // 工具调用中途触发压缩时，在已有片段下方显示压缩药丸，结束后消失。
    const midTurn: ChatMessage[] = [
      { id: 'u-1', role: 'user', content: 'hi' },
      {
        id: 'a-wait',
        role: 'assistant',
        streaming: true,
        interrupted: false,
        segments: [{ kind: 'tool', id: 'tool-1', name: 'recall', display: '1 fact', done: true, ok: true, expanded: false }],
      },
    ];
    rerender(
      <MessageList sessionId="s" messages={midTurn} compaction="running" onToggle={() => {}} />,
    );
    expect(screen.queryByTestId('reply-pending')).toBeNull();
    expect(screen.getByTestId('reply-compacting').textContent).toContain('Compacting context…');

    rerender(
      <MessageList sessionId="s" messages={midTurn} compaction="done" onToggle={() => {}} />,
    );
    expect(screen.queryByTestId('reply-compacting')).toBeNull();
  });
});

describe('outgoing send pop motion', () => {
  it('pops a newly sent message and seamlessly continues the remaining frames on fast receipt handoff', () => {
    const media = window.matchMedia('(prefers-reduced-motion: no-preference)');
    const motion = vi.spyOn(window, 'matchMedia').mockReturnValue({ ...media, matches: true });
    let now = 1000;
    const clock = vi.spyOn(performance, 'now').mockImplementation(() => now);
    const animations: { currentTime: number | null }[] = [];
    const animate = vi.fn(() => {
      const handle = { currentTime: 0 as number | null, cancel: vi.fn() };
      animations.push(handle);
      return handle;
    });
    const originalAnimate = HTMLElement.prototype.animate;
    Object.defineProperty(HTMLElement.prototype, 'animate', { configurable: true, value: animate });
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

      // 40ms 后回执到达，新会话拿到 sessionId 并切换为正式 UserRow，按 40ms 进度无缝接续。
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

      // 慢回执（超过 260ms）交接时不再重播动画。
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

      // 刷新恢复的失败消息与历史用户消息不触发弹出动画。
      const recovered = { id: 'sub-err', sessionId: 's-new', text: 'failed', attachments: [], error: 'Retry' };
      rerender(
        <MessageList
          sessionId="s-new"
          messages={[
            { id: 'u-hist', savedId: 'm-0', submissionId: 'sub-hist', role: 'user', content: 'old' },
          ]}
          outgoing={[<OutgoingMessage key={recovered.id} item={recovered} retry={async () => {}} discard={() => {}} />]}
          onToggle={() => {}}
        />,
      );
      expect(animate).toHaveBeenCalledTimes(3);

      // 编辑消息重发：sendRevision 递增后替换落位的新 UserRow 气泡也会平滑弹出，且作用在 .bubble 上。
      now = 3000;
      rerender(
        <MessageList
          sessionId="s-new"
          sendRevision={1}
          messages={[
            { id: 'u-edited', savedId: 'm-edited', role: 'user', content: 'edited question' },
          ]}
          outgoing={[]}
          onToggle={() => {}}
        />,
      );
      expect(animate).toHaveBeenCalledTimes(4);
      expect(animations[3].currentTime).toBe(0);
    } finally {
      Object.defineProperty(HTMLElement.prototype, 'animate', { configurable: true, value: originalAnimate });
      clock.mockRestore();
      motion.mockRestore();
    }
  });
});

it('omits empty text bubbles for attachment-only user messages', () => {
  const { container } = render(
    <MessageList
      sessionId="s-img"
      messages={[
        {
          id: 'u-img',
          savedId: 'm-img',
          role: 'user',
          content: '',
          attachments: [{ id: 'a1', name: 'shot.png', size: 120, media_type: 'image/png' }],
        },
      ]}
      outgoing={[
        <OutgoingMessage
          key="out-1"
          item={{
            id: 'out-1',
            sessionId: 's-img',
            text: '',
            attachments: [{ id: '0', name: 'shot.png', media_type: 'image/png' }],
          }}
          retry={async () => {}}
          discard={() => {}}
        />,
      ]}
      onToggle={() => {}}
    />,
  );
  expect(container.querySelectorAll('.bubble')).toHaveLength(0);
  expect(container.querySelectorAll('.message-attachments')).toHaveLength(2);
});
