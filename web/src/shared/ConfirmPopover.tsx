import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { SurfacePresence } from './SurfacePresence';
import './confirm-popover.css';

export type PopoverPlacement = 'top' | 'bottom';
export type PopoverAlign = 'start' | 'end';

/** 锚定在触发按钮原地的二次确认浮层：不移动触发按钮、不引起周围布局跳动。 */
export function ConfirmPopover({
  open,
  onDismiss,
  onSubmit,
  busy = false,
  placement = 'top',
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
  const [resolvedPlacement, setResolvedPlacement] = useState<PopoverPlacement>(placement);

  useEffect(() => {
    setResolvedPlacement(placement);
  }, [placement, open]);

  // 检测是否会被外层弹窗裁切，空间不足时自动翻转上下方向。
  useLayoutEffect(() => {
    if (!open || !ref.current) return;
    const pop = ref.current;
    const anchor = pop.closest<HTMLElement>('.confirm-anchor') ?? pop.parentElement;
    if (!anchor) return;
    const anchorRect = anchor.getBoundingClientRect();
    const popRect = pop.getBoundingClientRect();
    if (!anchorRect.width && !anchorRect.height) return;
    const boundary = anchor.closest<HTMLElement>('[role="dialog"], .command-panel, .settings-dialog');
    const bounds = boundary
      ? boundary.getBoundingClientRect()
      : { top: 8, bottom: window.innerHeight - 8 };
    const needed = popRect.height + 12;
    const spaceAbove = anchorRect.top - bounds.top;
    const spaceBelow = bounds.bottom - anchorRect.bottom;
    if (placement === 'top' && spaceAbove < needed && spaceBelow > spaceAbove) {
      setResolvedPlacement('bottom');
    } else if (placement === 'bottom' && spaceBelow < needed && spaceAbove > spaceBelow) {
      setResolvedPlacement('top');
    } else {
      setResolvedPlacement(placement);
    }
  }, [open, placement]);

  // 点击外部自动收起，Escape 只关闭确认框而不关闭外层弹窗。
  useEffect(() => {
    if (!open) return;
    function onPointerDown(event: PointerEvent) {
      if (busy) return;
      const target = event.target as Node | null;
      const anchor = ref.current?.closest<HTMLElement>('.confirm-anchor') ?? ref.current?.parentElement;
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
    'data-placement': resolvedPlacement,
    'data-align': align,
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
