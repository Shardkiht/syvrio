import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { CommandDialog } from './CommandDialog';

describe('CommandDialog overlay dismissal', () => {
  it('closes only when primary button presses and releases directly on the overlay', () => {
    const onClose = vi.fn();
    render(
      <CommandDialog title="Test dialog" className="command-panel" testId="dialog-overlay" onClose={onClose}>
        <button
          type="button"
          onMouseDown={(event) => event.stopPropagation()}
          onPointerDown={(event) => event.stopPropagation()}
        >
          Inside action
        </button>
      </CommandDialog>,
    );

    const overlay = screen.getByTestId('dialog-overlay');
    const inside = screen.getByRole('button', { name: 'Inside action' });

    // 右键按下遮罩不触发关闭。
    fireEvent.mouseDown(overlay, { button: 2 });
    fireEvent.mouseUp(overlay, { button: 2 });
    fireEvent.click(overlay);
    expect(onClose).not.toHaveBeenCalled();

    // 在遮罩按下主按键，拖入内部松开不应关闭。
    fireEvent.pointerDown(overlay, { button: 0 });
    fireEvent.mouseDown(overlay, { button: 0 });
    fireEvent.pointerUp(inside, { button: 0 });
    fireEvent.mouseUp(inside, { button: 0 });
    fireEvent.click(overlay);
    expect(onClose).not.toHaveBeenCalled();

    // 先在遮罩按下（未点击），随后在调用 stopPropagation 的子控件上按下：捕获阶段必须清零状态。
    fireEvent.mouseDown(overlay, { button: 0 });
    fireEvent.mouseDown(inside, { button: 0 });
    fireEvent.click(overlay);
    expect(onClose).not.toHaveBeenCalled();

    // 主按键在遮罩本体按下并松开时才关闭。
    fireEvent.pointerDown(overlay, { button: 0 });
    fireEvent.mouseDown(overlay, { button: 0 });
    fireEvent.pointerUp(overlay, { button: 0 });
    fireEvent.mouseUp(overlay, { button: 0 });
    fireEvent.click(overlay);
    expect(onClose).toHaveBeenCalledOnce();
  });
});
