import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from 'react';
import { createPortal } from 'react-dom';
import './tooltip.css';

const TOOLTIP_ID = 'app-tooltip';
/** 提示框与目标之间的间距，以及贴边时保留的安全距离。 */
const EDGE = 8;
/** 上方空间不足时改到下方，避免被视口顶部裁掉。 */
const MIN_ABOVE = 56;

type Tip = { text: string; top: number; left: number; above: boolean };

/**
 * 全站统一的悬浮提示：接管元素上的 title，在悬停或聚焦的当下用同一套样式显示。
 * 原生提示由系统绘制、各处样式不一且有延迟，这里换成应用内提示框，滚动或离开即收起。
 */
export function TooltipLayer() {
  const [tip, setTip] = useState<Tip | null>(null);
  const [shift, setShift] = useState(0);
  const node = useRef<HTMLDivElement>(null);
  const current = useRef<HTMLElement | null>(null);

  useEffect(() => {
    let pointerActive = false;
    const hide = () => {
      current.current?.removeAttribute('aria-describedby');
      current.current = null;
      setTip(null);
    };
    const show = (target: HTMLElement) => {
      const hasTitle = target.hasAttribute('title');
      // 优先读取原生 title：组件动态更新 title 后可覆盖之前缓存的 data-tooltip。
      const text = (hasTitle ? target.getAttribute('title') : target.getAttribute('data-tooltip')) ?? '';
      if (!text) {
        if (hasTitle) {
          target.removeAttribute('title');
          target.removeAttribute('data-tooltip');
        }
        hide();
        return;
      }
      if (hasTitle) {
        // 去掉原生提示后仍要留住可读名称：没有其他名称来源（或上次由这里代补）时同步 aria-label。
        const prevTooltip = target.getAttribute('data-tooltip');
        target.setAttribute('data-tooltip', text);
        target.removeAttribute('title');
        const existingLabel = target.getAttribute('aria-label');
        if ((!existingLabel || existingLabel === prevTooltip)
          && !target.hasAttribute('aria-labelledby')
          && !target.textContent?.trim()) {
          target.setAttribute('aria-label', text);
        }
      }
      const rect = target.getBoundingClientRect();
      const preferBottom = target.getAttribute('data-tooltip-placement') === 'bottom';
      const above = preferBottom ? window.innerHeight - rect.bottom < MIN_ABOVE : rect.top > MIN_ABOVE;
      current.current?.removeAttribute('aria-describedby');
      current.current = target;
      target.setAttribute('aria-describedby', TOOLTIP_ID);
      setTip({ text, above, top: above ? rect.top - EDGE : rect.bottom + EDGE, left: rect.left + rect.width / 2 });
    };
    const pick = (event: Event) => {
      const target = (event.target as Element | null)?.closest?.<HTMLElement>('[title], [data-tooltip]');
      if (event.type === 'focusin' && (pointerActive || target?.hasAttribute('data-suppress-tooltip'))) {
        hide();
        return;
      }
      if (target) {
        // 指针在同一个目标的子元素（如图标与角标）间移动时，不必重复触发定位。
        if (target === current.current && !target.hasAttribute('title')) return;
        show(target);
      } else {
        hide();
      }
    };
    const leave = (event: PointerEvent | FocusEvent) => {
      // 指针或焦点还在同一个提示目标内部时不算离开。
      const next = event.relatedTarget as Node | null;
      if (current.current && next && current.current.contains(next)) return;
      hide();
    };
    const onPointerDown = () => {
      pointerActive = true;
      hide();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      pointerActive = false;
      if (event.key === 'Escape') hide();
    };

    document.addEventListener('pointerover', pick);
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('focusin', pick);
    document.addEventListener('pointerout', leave);
    document.addEventListener('focusout', leave);
    document.addEventListener('keydown', onKeyDown, true);
    // 滚动会让提示与目标错位，直接收起。
    window.addEventListener('scroll', hide, true);
    window.addEventListener('resize', hide);
    return () => {
      document.removeEventListener('pointerover', pick);
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('focusin', pick);
      document.removeEventListener('pointerout', leave);
      document.removeEventListener('focusout', leave);
      document.removeEventListener('keydown', onKeyDown, true);
      window.removeEventListener('scroll', hide, true);
      window.removeEventListener('resize', hide);
    };
  }, []);

  // 提示框以目标中心对齐，按未平移的原始边界计算偏移，避免重复计算时在 0 与偏移值间来回跳动。
  useLayoutEffect(() => {
    const element = node.current;
    if (!tip || !element) return;
    const half = element.offsetWidth / 2;
    const rawLeft = tip.left - half;
    const rawRight = tip.left + half;
    if (rawLeft < EDGE) setShift(EDGE - rawLeft);
    else if (rawRight > window.innerWidth - EDGE) setShift(window.innerWidth - EDGE - rawRight);
    else setShift(0);
  }, [tip]);

  if (!tip) return null;
  return createPortal(
    <div
      ref={node}
      id={TOOLTIP_ID}
      role="tooltip"
      className="app-tooltip"
      data-above={tip.above ? '' : undefined}
      style={{ top: `${tip.top}px`, left: `${tip.left}px`, '--tooltip-shift': `${shift}px` } as CSSProperties}
    >
      {tip.text}
    </div>,
    document.body,
  );
}
