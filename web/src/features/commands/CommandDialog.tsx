import { useEffect, useRef, type CSSProperties, type KeyboardEvent, type MouseEvent, type PointerEvent, type ReactNode } from 'react';
import { useIsMobile } from '../../shared/device';
import { isComposing } from '../../shared/shortcuts';

export function CommandDialog({
  title, className, style, testId, role = 'dialog', overlayClass = '', onClose, onKeyDown, children,
}: {
  title: string;
  className: string;
  style?: CSSProperties;
  testId?: string;
  role?: 'dialog' | 'alertdialog';
  overlayClass?: string;
  onClose: () => void;
  onKeyDown?: (event: KeyboardEvent<HTMLDivElement>) => void;
  children: ReactNode;
}) {
  const isMobile = useIsMobile();
  const dialog = useRef<HTMLDivElement>(null);
  const pressedOnOverlay = useRef(false);
  useEffect(() => {
    const node = dialog.current;
    if (node && !node.contains(document.activeElement)) node.focus();
  }, []);
  const markPress = (event: MouseEvent | PointerEvent) => {
    pressedOnOverlay.current = event.button === 0 && event.target === event.currentTarget;
  };
  const markRelease = (event: MouseEvent | PointerEvent) => {
    if (event.target !== event.currentTarget) {
      pressedOnOverlay.current = false;
    }
  };
  return (
    <div className={`overlay ${overlayClass}${isMobile ? ' m-dialog-overlay' : ''}`} data-testid={testId}
      onPointerDownCapture={markPress}
      onMouseDownCapture={markPress}
      onPointerUpCapture={markRelease}
      onMouseUpCapture={markRelease}
      onClick={(event) => {
        if (event.target === event.currentTarget && pressedOnOverlay.current) onClose();
        pressedOnOverlay.current = false;
      }}>
      <div className={`${className}${isMobile ? ' m-dialog-page' : ''}`} style={style} role={role} aria-label={title} aria-modal="true"
        tabIndex={-1} ref={dialog} onClick={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (isComposing(event)) return;
          onKeyDown?.(event);
          if (event.defaultPrevented) return;
          if (event.key === 'Escape') {
            event.preventDefault();
            event.stopPropagation();
            onClose();
          } else if (event.key === 'Tab') {
            const items = Array.from(event.currentTarget.querySelectorAll<HTMLElement>(
              'button:not([disabled]):not([tabindex="-1"]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), a[href], [tabindex="0"]',
            )).filter((node) => !node.closest('[inert], [aria-hidden="true"], [hidden]'));
            const first = items[0];
            const last = items.at(-1);
            if (!first || event.target === event.currentTarget || event.target === (event.shiftKey ? first : last)) {
              event.preventDefault();
              (event.shiftKey ? last : first)?.focus();
            }
          }
        }}>
        {children}
      </div>
    </div>
  );
}
