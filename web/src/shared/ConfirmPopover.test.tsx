import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ConfirmPopover } from './ConfirmPopover';

function rect(left: number, top: number, width: number, height: number): DOMRect {
  return {
    x: left, y: top, left, top, width, height,
    right: left + width, bottom: top + height,
    toJSON: () => ({}),
  } as DOMRect;
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('ConfirmPopover', () => {
  it('always marks the dialog as bottom placement and stays inside its DOM subtree', () => {
    render(
      <div data-testid="root">
        <span className="confirm-anchor">
          <button type="button">Trigger</button>
          <ConfirmPopover open onDismiss={() => {}} ariaLabel="Check action">
            <p>Confirm?</p>
            <div className="confirm-popover-actions">
              <button type="button">Cancel</button>
              <button type="button">Confirm</button>
            </div>
          </ConfirmPopover>
        </span>
      </div>,
    );
    const dialog = screen.getByRole('alertdialog', { name: 'Check action' });
    expect(dialog.getAttribute('data-placement')).toBe('bottom');
    expect(dialog.closest('.confirm-anchor')).not.toBeNull();
    expect(screen.getByTestId('root').contains(dialog)).toBe(true);
    // jsdom 没有布局尺寸时仍保持可见，不设置隐藏样式或内联偏移。
    expect(dialog.style.top).toBe('');
    expect(dialog.style.left).toBe('');
    expect(dialog.style.visibility).toBe('');
    expect(dialog.style.opacity).toBe('');
  });

  it('positions below the trigger and clamps inside the viewport instead of flipping above', () => {
    vi.stubGlobal('innerWidth', 1024);
    vi.stubGlobal('innerHeight', 768);
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      if (this.classList.contains('confirm-anchor')) return rect(900, 740, 100, 30);
      return rect(0, 0, 0, 0);
    });
    render(
      <span className="confirm-anchor">
        <button type="button">Trigger</button>
        <ConfirmPopover open onDismiss={() => {}} align="end" ariaLabel="Bottom placed">
          <p>Confirm?</p>
        </ConfirmPopover>
      </span>,
    );
    const dialog = screen.getByRole('alertdialog', { name: 'Bottom placed' });
    expect(dialog.getAttribute('data-placement')).toBe('bottom');
    // 始终从按钮下方开始：anchor.bottom(770) + 8 = 778，不回翻到按钮上方。
    expect(dialog.style.top).toBe('778px');
    // 下方空间不足时用 maxHeight 限制高度并内部滚动，至少保留 120px。
    expect(dialog.style.maxHeight).toBe('120px');
    // left: anchor.right(1000) - fallbackWidth(260) = 740，仍在视口右边界内。
    expect(dialog.style.left).toBe('740px');
  });

  it('clamps a start-aligned popover to the viewport margin', () => {
    vi.stubGlobal('innerWidth', 1024);
    vi.stubGlobal('innerHeight', 768);
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      if (this.classList.contains('confirm-anchor')) return rect(1000, 100, 40, 30);
      return rect(0, 0, 0, 0);
    });
    render(
      <span className="confirm-anchor">
        <button type="button">Trigger</button>
        <ConfirmPopover open onDismiss={() => {}} align="start" ariaLabel="Start placed">
          <p>Confirm?</p>
        </ConfirmPopover>
      </span>,
    );
    const dialog = screen.getByRole('alertdialog', { name: 'Start placed' });
    expect(dialog.style.top).toBe('138px');
    // left 被夹取到 1024 - 260 - 12 = 752。
    expect(dialog.style.left).toBe('752px');
    expect(dialog.style.maxHeight).toBe('618px');
  });

  it('measures layout offsetWidth instead of the scaled entrance bounding rect', () => {
    vi.stubGlobal('innerWidth', 1024);
    vi.stubGlobal('innerHeight', 768);
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      if (this.classList.contains('confirm-anchor')) return rect(900, 700, 100, 30);
      // 模拟入场 scale(.96) 时被缩小的视觉矩形。
      if (this.classList.contains('confirm-popover')) return rect(0, 0, 240, 120);
      return rect(0, 0, 0, 0);
    });
    vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function (this: HTMLElement) {
      return this.classList.contains('confirm-popover') ? 260 : 0;
    });
    render(
      <span className="confirm-anchor">
        <button type="button">Trigger</button>
        <ConfirmPopover open onDismiss={() => {}} align="end" ariaLabel="Layout width">
          <p>Confirm?</p>
        </ConfirmPopover>
      </span>,
    );
    const dialog = screen.getByRole('alertdialog', { name: 'Layout width' });
    expect(dialog.style.top).toBe('738px');
    // 按 offsetWidth(260) 计算：1000 - 260 = 740；若误用缩放后宽度 240 会得到 752。
    expect(dialog.style.left).toBe('740px');
  });

  it('dismisses on outside pointerdown but not on clicks inside the anchor', () => {
    const onDismiss = vi.fn();
    render(
      <div>
        <span className="confirm-anchor">
          <button type="button">Trigger</button>
          <ConfirmPopover open onDismiss={onDismiss} ariaLabel="Dismissable">
            <p>Confirm?</p>
            <div className="confirm-popover-actions">
              <button type="button">Cancel</button>
            </div>
          </ConfirmPopover>
        </span>
        <button type="button">Outside</button>
      </div>,
    );
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Cancel' }));
    expect(onDismiss).not.toHaveBeenCalled();
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Trigger' }));
    expect(onDismiss).not.toHaveBeenCalled();
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Outside' }));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });
});