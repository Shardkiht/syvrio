import { useLayoutEffect, useRef } from 'react';

/**
 * 统一驱动刷新图标的整圈旋转动画（配合 base.css `.refresh-spin`）。
 * 数据到达后立即展示结果，同时图标至少转完一整圈再平滑停回起始角度；
 * 若上一圈尚未转完再次触发，从当前角度继续至少转完一整圈。
 */
export function useRefreshSpin(refreshing: boolean, resetKey?: unknown) {
  const controlRef = useRef<HTMLButtonElement>(null);
  const earliestStop = useRef(1);

  useLayoutEffect(() => {
    const animations = controlRef.current?.querySelector('svg')?.getAnimations?.() ?? [];
    // 按钮 hover 或切色可能附带 CSSTransition，优先锁定 syvrio-spin 关键帧动画。
    const spin = animations.find(
      (anim) => 'animationName' in anim && (anim as CSSAnimation).animationName === 'syvrio-spin',
    ) ?? animations[0];
    if (!spin?.effect) return;
    if (refreshing && spin.playState === 'finished') spin.currentTime = 0;
    const duration = Number(spin.effect.getTiming().duration) || 850;
    const turns = Number(spin.currentTime || 0) / duration;
    if (refreshing) {
      // 在上一圈尚未转完时重试，从当前角度继续至少转完一整圈。
      earliestStop.current = Math.ceil(turns) + 1;
      spin.effect.updateTiming({ iterations: Infinity });
      spin.play();
    } else if (spin.playState === 'running') {
      spin.effect.updateTiming({ iterations: Math.max(earliestStop.current, Math.ceil(turns)) });
    }
  }, [refreshing, resetKey]);

  return controlRef;
}
