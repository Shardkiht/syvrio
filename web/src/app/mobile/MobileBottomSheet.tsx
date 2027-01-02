import { useEffect, useRef, type KeyboardEvent, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { PanelCloseButton } from '../../shared/PanelButtons';
import { SurfacePresence } from '../../shared/SurfacePresence';
import { useT } from '../../shared/i18n';
import { isComposing } from '../../shared/shortcuts';
import './sheets.css';

export interface MobileBottomSheetProps {
  open: boolean;
  onClose: () => void;
  title?: string;
  ariaLabel?: string;
  ariaDescribedBy?: string;
  testId?: string;
  role?: 'dialog' | 'alertdialog' | 'menu';
  busy?: boolean;
  className?: string;
  onSubmit?: () => void;
  children: ReactNode;
}

type SheetSurfaceProps = Omit<MobileBottomSheetProps, 'open'>;

/** 底部抽屉的实体层：只在打开时挂载，退场期间由外层 SurfacePresence 保留并播放退出动效。 */
function BottomSheetSurface({
  onClose, title, ariaLabel, ariaDescribedBy, testId, role = 'dialog', busy = false,
  className, onSubmit, children,
}: SheetSurfaceProps) {
  const t = useT();
  const sheet = useRef<HTMLDivElement>(null);
  const form = useRef<HTMLFormElement>(null);

  // 打开时把焦点移入抽屉，若焦点已在内部（如子控件 autoFocus）则保持不动。
  useEffect(() => {
    const node = form.current ?? sheet.current;
    if (node && !node.contains(document.activeElement)) node.focus({ preventScroll: true });
  }, []);

  const handleKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (isComposing(event) || busy || event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    onClose();
  };

  const sharedProps = {
    className: `m-sheet${className ? ` ${className}` : ''}`,
    role,
    'aria-modal': true as const,
    'aria-label': ariaLabel ?? title,
    'aria-describedby': ariaDescribedBy,
    'data-testid': testId,
    tabIndex: -1,
    onKeyDown: handleKeyDown,
  };

  const content = (
    <>
      <div className="m-sheet-handle" aria-hidden="true" />
      {title ? (
        <div className="m-sheet-head">
          <h2 className="m-sheet-title">{title}</h2>
          <PanelCloseButton aria-label={t('Close')} disabled={busy} onClick={onClose} />
        </div>
      ) : null}
      <div className="m-sheet-body">{children}</div>
    </>
  );

  return (
    <div
      className="m-sheet-backdrop"
      onClick={(event) => {
        if (event.target === event.currentTarget && !busy) onClose();
      }}
    >
      {onSubmit ? (
        <form
          {...sharedProps}
          ref={form}
          onSubmit={(event) => {
            event.preventDefault();
            onSubmit();
          }}
        >
          {content}
        </form>
      ) : (
        <div {...sharedProps} ref={sheet}>{content}</div>
      )}
    </div>
  );
}

export function MobileBottomSheet(props: MobileBottomSheetProps): JSX.Element {
  const { open, ...surfaceProps } = props;
  const content = (
    <SurfacePresence>
      {open ? <BottomSheetSurface key="mobile-bottom-sheet" {...surfaceProps} /> : null}
    </SurfacePresence>
  );
  // 挂载到 document.body，避开局部层叠上下文，确保遮罩完整覆盖顶栏与侧栏。
  if (typeof document !== 'undefined' && document.body) {
    return createPortal(content, document.body);
  }
  return content;
}