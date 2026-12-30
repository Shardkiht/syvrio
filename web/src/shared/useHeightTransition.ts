import { useEffect, useLayoutEffect, useRef, type RefObject } from 'react';

const EASING = 'cubic-bezier(0.22, 1, 0.36, 1)';

function prefersMotion(): boolean {
  return typeof window !== 'undefined'
    && Boolean(window.matchMedia?.('(prefers-reduced-motion: no-preference)').matches);
}

/**
 * 监听容器在状态切换（如只读 ↔ 编辑、加载中 ↔ 详情展开）前后的自然高度变化，
 * 用 WAAPI 做轻量高度过渡，避免列表与自适应浮窗发生生硬跳变。
 */
export function useHeightTransition(
  ref: RefObject<HTMLElement | null>,
  trigger: unknown,
  options?: { expandMs?: number; collapseMs?: number },
): void {
  const expandMs = options?.expandMs ?? 230;
  const collapseMs = options?.collapseMs ?? 190;
  const lastHeightRef = useRef<number | null>(null);
  const animRef = useRef<Animation | null>(null);
  const animatingRef = useRef(false);
  const mountedRef = useRef(false);

  // 空闲时持续记录最新高度（兼容窗口缩放、拖拽调整 textarea 或异步内容变化）。
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      if (!animatingRef.current && ref.current) {
        lastHeightRef.current = ref.current.getBoundingClientRect().height;
      }
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [ref]);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;

    if (!mountedRef.current) {
      mountedRef.current = true;
      lastHeightRef.current = el.getBoundingClientRect().height;
      return;
    }

    let from = lastHeightRef.current;
    if (animRef.current) {
      // 若上一段动画仍在进行，以当前视觉高度作为新起点，支持快速来回切换不跳帧。
      from = el.getBoundingClientRect().height;
      animRef.current.cancel();
      animRef.current = null;
      animatingRef.current = false;
      el.style.overflow = '';
    }

    const to = el.getBoundingClientRect().height;
    lastHeightRef.current = to;

    if (
      from === null
      || Math.abs(from - to) < 2
      || !prefersMotion()
      || typeof el.animate !== 'function'
    ) {
      return;
    }

    animatingRef.current = true;
    const prevOverflow = el.style.overflow;
    el.style.overflow = 'hidden';

    const animation = el.animate(
      [{ height: `${from}px` }, { height: `${to}px` }],
      { duration: to > from ? expandMs : collapseMs, easing: EASING },
    );
    animRef.current = animation;

    const cleanup = () => {
      if (animRef.current !== animation) return;
      animRef.current = null;
      animatingRef.current = false;
      el.style.overflow = prevOverflow;
      if (ref.current) {
        lastHeightRef.current = ref.current.getBoundingClientRect().height;
      }
    };

    animation.onfinish = cleanup;
    animation.oncancel = cleanup;
  }, [ref, trigger, expandMs, collapseMs]);

  useEffect(() => () => {
    if (animRef.current) {
      animRef.current.cancel();
      animRef.current = null;
      animatingRef.current = false;
    }
  }, []);
}
