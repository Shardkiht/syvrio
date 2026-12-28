import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { SurfacePresence } from './SurfacePresence';
import './confirm-popover.css';

export type PopoverPlacement = 'bottom';
export type PopoverAlign = 'start' | 'end';

const POPOVER_GAP = 8;
const VIEWPORT_MARGIN = 12;
const FALLBACK_WIDTH = 240;

function anchorOf(element: HTMLElement | null): HTMLElement | null {
  if (!element) return null;
  const anchor = element.closest<HTMLElement>('.confirm-anchor');
  if (anchor) return anchor;
  // SurfacePresence 把弹层包在 display: contents 的 .surface-frame 中；
  // 未包 .confirm-anchor 时以它前面的触发元素作为锚点。
  const frame = element.parentElement;
  const sibling = frame?.previousElementSibling;
  return sibling instanceof HTMLElement ? sibling : frame;
}

function fixedOriginOf(element: HTMLElement): { top: number; left: number } {
  let cur = element.parentElement;
  while (cur && cur !== document.documentElement) {
    const s = window.getComputedStyle(cur);
    const hasTransform = s.transform !== 'none' || s.perspective !== 'none';
    const hasFilter = s.filter !== 'none' || (Boolean(s.backdropFilter) && s.backdropFilter !== 'none');
    const hasContain = /\b(paint|layout|strict|content)\b/.test(s.contain || '');
    const hasWillChange = /\b(transform|perspective|filter|backdrop-filter)\b/.test(s.willChange || '');
    if (hasTransform || hasFilter || hasContain || hasWillChange) {
      const rect = cur.getBoundingClientRect();
      return { top: rect.top, left: rect.left };
    }
    cur = cur.parentElement;
  }
  return { top: 0, left: 0 };
}

/** 锚定在触发按钮下方的二次确认浮层：始终向下展开，按视口边界夹取位置。 */
export function ConfirmPopover({
  open,
  onDismiss,
  onSubmit,
  busy = false,
  align = 'end',
  role = 'alertdialog',
  ariaLabel,
  ariaDescribedBy,
  testId,
  className,
  children,
}: {
  open: boolean;
  onDismiss: () => void;
  onSubmit?: () => void;
  busy?: boolean;
  placement?: PopoverPlacement;
  align?: PopoverAlign;
  role?: 'alertdialog' | 'group' | 'dialog';
  ariaLabel?: string;
  ariaDescribedBy?: string;
  testId?: string;
  className?: string;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement & HTMLFormElement>(null);
  const [position, setPosition] = useState<{ top: number; left: number } | null>(null);

  useLayoutEffect(() => {
    if (!open) {
      setPosition(null);
      return;
    }
    function updatePosition() {
      const pop = ref.current;
      if (!pop) return;
      const anchor = anchorOf(pop);
      if (!anchor) return;
      const anchorRect = anchor.getBoundingClientRect();
      // jsdom 没有布局尺寸：保持弹层可见，由 CSS 的 fixed 定位自然展示。
      if (!anchorRect.width && !anchorRect.height) {
        setPosition(null);
        return;
      }
      const popRect = pop.getBoundingClientRect();
      const popWidth = popRect.width || pop.offsetWidth || FALLBACK_WIDTH;
      const popHeight = popRect.height || pop.offsetHeight;
      const origin = fixedOriginOf(pop);
      const top = Math.min(
        anchorRect.bottom + POPOVER_GAP,
        Math.max(POPOVER_GAP, window.innerHeight - popHeight - POPOVER_GAP),
      ) - origin.top;
      const rawLeft = align === 'end' ? anchorRect.right - popWidth : anchorRect.left;
      const maxLeft = Math.max(VIEWPORT_MARGIN, window.innerWidth - popWidth - VIEWPORT_MARGIN);
      const left = Math.min(Math.max(VIEWPORT_MARGIN, rawLeft), maxLeft) - origin.left;
      setPosition({ top, left });
    }
    updatePosition();
    window.addEventListener('resize', updatePosition);
    window.addEventListener('scroll', updatePosition, true);
    return () => {
      window.removeEventListener('resize', updatePosition);
      window.removeEventListener('scroll', updatePosition, true);
    };
  }, [open, align, children]);

  // 点击外部自动收起，Escape 只关闭确认框而不关闭外层弹窗。
  useEffect(() => {
    if (!open) return;
    function onPointerDown(event: PointerEvent) {
      if (busy) return;
      const target = event.target as Node | null;
      const anchor = anchorOf(ref.current);
      if (target && (ref.current?.contains(target) || anchor?.contains(target))) return;
      onDismiss();
    }
    document.addEventListener('pointerdown', onPointerDown, true);
    return () => document.removeEventListener('pointerdown', onPointerDown, true);
  }, [open, busy, onDismiss]);

  const sharedProps = {
    role,
    'aria-label': ariaLabel,
    'aria-describedby': ariaDescribedBy,
    'data-testid': testId,
    'data-placement': 'bottom',
    'data-align': align,
    style: position ? { top: position.top, left: position.left } : undefined,
    className: className ? `confirm-popover ${className}` : 'confirm-popover',
    onKeyDown: (event: KeyboardEvent<HTMLElement>) => {
      if (event.key !== 'Escape' || event.nativeEvent.isComposing) return;
      event.preventDefault();
      event.stopPropagation();
      if (!busy) onDismiss();
    },
  };

  const surface = !open ? null : onSubmit ? (
    <form
      key="confirm-popover"
      ref={ref}
      {...sharedProps}
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit();
      }}
    >
      {children}
    </form>
  ) : (
    <div key="confirm-popover" ref={ref} {...sharedProps}>
      {children}
    </div>
  );

  return <SurfacePresence>{surface}</SurfacePresence>;
}