import { act, fireEvent, render, screen } from '@testing-library/react';
import { useRef } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { MessageRail } from './MessageRail';

type Row = { id: string; text: string };

const ROW_HEIGHT = 100;

/** 用真实的列表结构包住导航：列表尺寸与每行的位置在 ref 回调里就位，早于首次测量。 */
function Harness({ rows, scrollHeight, clientHeight, onJump = vi.fn() }: {
  rows: Row[]; scrollHeight: number; clientHeight: number; onJump?: (id: string) => void;
}) {
  const list = useRef<HTMLDivElement | null>(null);
  const content = useRef<HTMLDivElement | null>(null);
  const measure = useRef<(() => void) | null>(null);
  return (
    <div className="thread">
      <MessageRail listRef={list} contentRef={content} revision={rows} measureRef={measure} onJump={onJump} />
      <div className="messages" data-testid="message-list" ref={node => {
        list.current = node;
        if (!node) return;
        Object.defineProperty(node, 'scrollHeight', { configurable: true, value: scrollHeight });
        Object.defineProperty(node, 'clientHeight', { configurable: true, value: clientHeight });
      }}>
        <div className="messages-content" ref={node => {
          content.current = node;
          node?.querySelectorAll<HTMLElement>('.turn.user').forEach((row, index) => {
            const top = index * ROW_HEIGHT;
            row.getBoundingClientRect = () => ({
              top, bottom: top + 80, left: 0, right: 0, width: 0, height: 80, x: 0, y: top, toJSON: () => ({}),
            }) as DOMRect;
          });
        }}>
          {rows.map(row => (
            <div className="turn user" data-testid="user-message" data-message-id={row.id} key={row.id}>
              <div className="bubble">{row.text}</div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

const rows: Row[] = [
  { id: 'u1', text: 'first question' },
  { id: 'u2', text: 'second question' },
  { id: 'u3', text: 'third question' },
];

const nav = () => screen.getByRole('navigation', { name: 'Message navigation' });
const ticks = () => Array.from(nav().querySelectorAll<HTMLButtonElement>('.message-rail-tick'));
const panel = () => nav().querySelector('.message-rail-panel');
const panelScroll = () => nav().querySelector('.message-rail-panel-scroll');
const panelRows = () => Array.from(nav().querySelectorAll<HTMLButtonElement>('.message-rail-row'));
async function hoverRail() {
  fireEvent.pointerEnter(nav());
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 240)); });
}

describe('message rail', () => {
  it('draws one tick per user message and stays hidden while the list fits', () => {
    const { rerender } = render(<Harness rows={rows} scrollHeight={2400} clientHeight={400} />);
    expect(ticks()).toHaveLength(3);
    expect(ticks().some(tick => tick.hasAttribute('data-thin'))).toBe(false);
    expect(ticks()[0].getAttribute('aria-label')).toBe('Message 1 of 3: first question');
    rerender(<Harness rows={[...rows]} scrollHeight={400} clientHeight={400} />);
    expect(screen.queryByRole('navigation', { name: 'Message navigation' })).toBeNull();
  });

  it('marks the messages inside the viewport and follows the scroll position', async () => {
    render(<Harness rows={rows} scrollHeight={2400} clientHeight={400} />);
    expect(ticks().map(tick => tick.getAttribute('aria-current'))).toEqual(['true', 'true', 'true']);
    const list = screen.getByTestId('message-list');
    list.scrollTop = 150;
    fireEvent.scroll(list);
    await act(async () => { await new Promise(resolve => requestAnimationFrame(resolve)); });
    expect(ticks().map(tick => tick.getAttribute('aria-current'))).toEqual([null, 'true', 'true']);
  });

  it('opens a scrollable message list on hover, pairs rows with ticks and jumps on click', async () => {
    const onJump = vi.fn();
    render(<Harness rows={rows} scrollHeight={2400} clientHeight={400} onJump={onJump} />);
    expect(panel()).toBeNull();
    await hoverRail();
    expect(panelRows().map(row => row.textContent)).toEqual(['first question', 'second question', 'third question']);
    // 每行自带一根小横条，与列表融为一体。
    expect(panelRows().every(row => row.querySelector('.message-rail-row-slot'))).toBe(true);
    fireEvent.pointerEnter(panelRows()[1]);
    expect(panelRows()[1].hasAttribute('data-hover')).toBe(true);
    fireEvent.click(panelRows()[1]);
    expect(onJump).toHaveBeenCalledWith('u2');
    fireEvent.click(ticks()[2]);
    expect(onJump).toHaveBeenCalledWith('u3');
  });

  it('keeps the highlighted row under the pointer while the list scrolls', async () => {
    render(<Harness rows={rows} scrollHeight={2400} clientHeight={400} />);
    await hoverRail();
    fireEvent.pointerMove(nav(), { clientX: 30, clientY: 40 });
    const host = document as unknown as { elementFromPoint?: (x: number, y: number) => Element | null };
    const original = host.elementFromPoint;
    try {
      // 滚轮滚动时指针没动，浏览器不会再派发进入事件，按指针位置重新认一次当前行。
      host.elementFromPoint = () => panelRows()[1];
      fireEvent.scroll(panelScroll()!);
      expect(ticks()[1].hasAttribute('data-hover')).toBe(true);
      host.elementFromPoint = () => panelRows()[2];
      fireEvent.scroll(panelScroll()!);
      expect(ticks()[1].hasAttribute('data-hover')).toBe(false);
      expect(ticks()[2].hasAttribute('data-hover')).toBe(true);
    } finally {
      if (original) host.elementFromPoint = original;
      else delete host.elementFromPoint;
    }
  });

  it('translates the rail ticks onto the matching list rows while the list fades in', async () => {
    render(<Harness rows={rows} scrollHeight={2400} clientHeight={400} />);
    expect(nav().getAttribute('data-phase')).toBe('idle');
    await hoverRail();
    // 展开即进入展开态：横条拿到目标位移，浮窗同步淡入。
    expect(nav().getAttribute('data-phase')).toBe('open');
    await act(async () => { await new Promise(resolve => requestAnimationFrame(resolve)); });
    expect(ticks()[0].style.transform).toContain('translate(');
    expect(panelRows()[0].querySelector('.message-rail-row-slot')).toBeTruthy();
  });

  it('closes the list shortly after the pointer leaves', async () => {
    vi.useFakeTimers();
    try {
      render(<Harness rows={rows} scrollHeight={2400} clientHeight={400} />);
      fireEvent.pointerEnter(nav());
      expect(panel()).toBeNull();
      await act(async () => { vi.advanceTimersByTime(240); });
      expect(panel()).toBeTruthy();
      fireEvent.pointerLeave(nav());
      await act(async () => { vi.advanceTimersByTime(200); });
      // 收起：横条平移回刻度条原位，浮窗淡出。
      expect(nav().getAttribute('data-phase')).toBe('closing');
      expect(ticks()[0].style.transform).toBe('');
      await act(async () => { vi.advanceTimersByTime(520); });
      expect(panel()).toBeNull();
      expect(nav().getAttribute('data-phase')).toBe('idle');
    } finally {
      vi.useRealTimers();
    }
  });

  it('opens the list on focus, moves between ticks with the arrow keys and closes on Escape', () => {
    render(<Harness rows={rows} scrollHeight={2400} clientHeight={400} />);
    act(() => { ticks()[0].focus(); });
    expect(panel()).toBeTruthy();
    fireEvent.keyDown(ticks()[0], { key: 'ArrowDown' });
    expect(document.activeElement).toBe(ticks()[1]);
    fireEvent.keyDown(ticks()[1], { key: 'End' });
    expect(document.activeElement).toBe(ticks()[2]);
    fireEvent.keyDown(ticks()[2], { key: 'ArrowUp' });
    expect(document.activeElement).toBe(ticks()[1]);
    fireEvent.keyDown(ticks()[1], { key: 'Escape' });
    expect(panel()).toBeNull();
  });

  it('thins the ticks while collapsed and lists every message on hover', async () => {
    const many = Array.from({ length: 300 }, (_, index) => ({ id: `u${index}`, text: `question ${index}` }));
    render(<Harness rows={many} scrollHeight={30000} clientHeight={400} />);
    const visible = () => ticks().filter(tick => !tick.hasAttribute('data-thin'));
    expect(nav().getAttribute('data-phase')).toBe('idle');
    expect(visible().length).toBeGreaterThan(0);
    expect(visible().length).toBeLessThanOrEqual(Math.floor(200 / 10));
    expect(ticks()[0].getAttribute('aria-label')).toBe('Message 1 of 300: question 0');
    await hoverRail();
    expect(nav().getAttribute('data-phase')).toBe('open');
    // 刻度条保持抽稀，只做平移；每条消息在浮窗里各有一根行尾横条。
    expect(visible().length).toBeLessThan(300);
    expect(panelRows()).toHaveLength(300);
    expect(panelRows().every(row => row.querySelector('.message-rail-row-slot'))).toBe(true);
  });

  it('aligns ticks onto panel rows under reduced motion and restores focus when Escape closes from a row', async () => {
    const matchMedia = vi.fn().mockReturnValue({ matches: true });
    vi.stubGlobal('matchMedia', matchMedia);
    try {
      render(<Harness rows={rows} scrollHeight={2400} clientHeight={400} />);
      await hoverRail();
      expect(nav().getAttribute('data-phase')).toBe('open');
      expect(ticks()[0].style.transform).toContain('translate(');

      act(() => { panelRows()[1].focus(); });
      expect(document.activeElement).toBe(panelRows()[1]);
      fireEvent.keyDown(panelRows()[1], { key: 'Escape' });
      expect(panel()).toBeNull();
      expect(document.activeElement).toBe(ticks()[1]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('re-aligns newly added ticks while the panel stays open', async () => {
    const { rerender } = render(<Harness rows={rows} scrollHeight={2400} clientHeight={400} />);
    await hoverRail();
    await act(async () => { await new Promise(resolve => requestAnimationFrame(resolve)); });
    expect(ticks()).toHaveLength(3);
    rerender(<Harness rows={[...rows, { id: 'u4', text: 'fourth question' }]} scrollHeight={2800} clientHeight={400} />);
    expect(ticks()).toHaveLength(4);
    expect(ticks()[3].style.transform).toContain('translate(');
  });

  it('centers the active row inside the panel scroll box when opening a long thread', async () => {
    const many = Array.from({ length: 30 }, (_, index) => ({ id: `u${index}`, text: `question ${index}` }));
    render(<Harness rows={many} scrollHeight={3000} clientHeight={400} />);
    const list = screen.getByTestId('message-list');
    list.scrollTop = 2050;
    fireEvent.scroll(list);
    await act(async () => { await new Promise(resolve => requestAnimationFrame(resolve)); });

    const scrollGetter = vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) {
      return this.classList.contains('message-rail-panel-scroll') ? 900 : 3000;
    });
    const clientGetter = vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) {
      return this.classList.contains('message-rail-panel-scroll') ? 200 : 400;
    });
    const offsetTopGetter = vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockImplementation(function (this: HTMLElement) {
      return this.classList.contains('message-rail-row') ? Number(this.dataset.index) * 30 : 0;
    });
    const offsetHeightGetter = vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) {
      return this.classList.contains('message-rail-row') ? 30 : 0;
    });
    try {
      await hoverRail();
      const box = panelScroll() as HTMLElement;
      expect(box.scrollTop).toBeGreaterThan(400);
      // 即便程序定位 scrollTop 未触发 scroll 事件，下一帧也应自动解除忽略标记，不吞掉用户首次滚动。
      await act(async () => { await new Promise(resolve => requestAnimationFrame(resolve)); });
      fireEvent.pointerMove(nav(), { clientX: 20, clientY: 20 });
      const host = document as unknown as { elementFromPoint?: (x: number, y: number) => Element | null };
      const original = host.elementFromPoint;
      try {
        host.elementFromPoint = () => panelRows()[5];
        fireEvent.scroll(box);
        expect(ticks()[5].hasAttribute('data-hover')).toBe(true);
      } finally {
        if (original) host.elementFromPoint = original;
        else delete host.elementFromPoint;
      }
    } finally {
      scrollGetter.mockRestore();
      clientGetter.mockRestore();
      offsetTopGetter.mockRestore();
      offsetHeightGetter.mockRestore();
    }
  });

  it('cancels any active panel animation when unmounted while open', async () => {
    const cancel = vi.fn();
    const originalAnimate = HTMLElement.prototype.animate;
    HTMLElement.prototype.animate = vi.fn(() => ({ cancel } as unknown as Animation));
    try {
      const { unmount } = render(<Harness rows={rows} scrollHeight={2400} clientHeight={400} />);
      await hoverRail();
      expect(cancel).not.toHaveBeenCalled();
      unmount();
      expect(cancel).toHaveBeenCalledOnce();
    } finally {
      HTMLElement.prototype.animate = originalAnimate;
    }
  });
});
