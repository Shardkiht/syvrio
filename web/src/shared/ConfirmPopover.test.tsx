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
      if (this.classList.contains('confirm-popover')) return rect(0, 0, 300, 120);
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
    // top: min(770 + 8, max(8, 768 - 120 - 8)) = 640，始终在触发按钮下方或视口内，不回翻到按钮上方。
    expect(dialog.style.top).toBe('640px');
    // left: min(max(12, 1000 - 300 = 700), max(12, 1024 - 300 - 12 = 712)) = 700。
    expect(dialog.style.left).toBe('700px');
  });

  it('clamps a start-aligned popover to the viewport margin', () => {
    vi.stubGlobal('innerWidth', 1024);
    vi.stubGlobal('innerHeight', 768);
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      if (this.classList.contains('confirm-anchor')) return rect(1000, 100, 40, 30);
      if (this.classList.contains('confirm-popover')) return rect(0, 0, 300, 100);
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
    expect(dialog.style.left).toBe('712px');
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