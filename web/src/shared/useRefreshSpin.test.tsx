import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { RefreshIcon } from './Icons';
import { useRefreshSpin } from './useRefreshSpin';

afterEach(cleanup);

function Harness({ refreshing, resetKey }: { refreshing: boolean; resetKey?: string }) {
  const ref = useRefreshSpin(refreshing, resetKey);
  return (
    <button ref={ref} type="button" className="refresh-spin" aria-label="Refresh" aria-busy={refreshing}>
      <RefreshIcon size={18} />
    </button>
  );
}

function attachSpin(button: HTMLElement, extraAnimations: unknown[] = []) {
  const updateTiming = vi.fn();
  const spin = {
    animationName: 'syvrio-spin',
    currentTime: 0,
    playState: 'paused' as AnimationPlayState,
    effect: { getTiming: () => ({ duration: 850 }), updateTiming },
    play: vi.fn(() => { spin.playState = 'running'; }),
  };
  const svg = button.querySelector('svg')!;
  Object.defineProperty(svg, 'getAnimations', {
    configurable: true,
    value: () => [...extraAnimations, spin],
  });
  return spin;
}

describe('useRefreshSpin', () => {
  it('completes at least one full turn, restarts cleanly after finish, and extends on mid-turn retry', () => {
    const { rerender } = render(<Harness refreshing={false} />);
    const button = screen.getByRole('button', { name: 'Refresh' });
    const colorTransition = {
      transitionProperty: 'color',
      currentTime: 50,
      playState: 'running',
      effect: { getTiming: () => ({ duration: 150 }), updateTiming: vi.fn() },
      play: vi.fn(),
    };
    const spin = attachSpin(button, [colorTransition]);

    // 1. 极短请求：依然完整转满 1 圈再停在起始角度，且不受无关 CSSTransition 干扰。
    rerender(<Harness refreshing />);
    expect(spin.play).toHaveBeenCalledTimes(1);
    expect(spin.effect.updateTiming).toHaveBeenLastCalledWith({ iterations: Infinity });
    expect(colorTransition.effect.updateTiming).not.toHaveBeenCalled();

    spin.currentTime = 120;
    rerender(<Harness refreshing={false} />);
    expect(spin.effect.updateTiming).toHaveBeenLastCalledWith({ iterations: 1 });

    // 2. 上一圈尚未转完时再次触发：从当前角度续转至少一整圈。
    spin.currentTime = 350;
    rerender(<Harness refreshing />);
    expect(spin.currentTime).toBe(350);
    expect(spin.effect.updateTiming).toHaveBeenLastCalledWith({ iterations: Infinity });
    rerender(<Harness refreshing={false} />);
    expect(spin.effect.updateTiming).toHaveBeenLastCalledWith({ iterations: 2 });

    // 3. 停稳后再触发：从 0 重新起转。
    spin.currentTime = 1700;
    spin.playState = 'finished';
    rerender(<Harness refreshing />);
    expect(spin.currentTime).toBe(0);
    spin.currentTime = 1900;
    rerender(<Harness refreshing={false} />);
    expect(spin.effect.updateTiming).toHaveBeenLastCalledWith({ iterations: 3 });
  });
});
