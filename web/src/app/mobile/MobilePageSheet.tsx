import { useEffect, useRef, type KeyboardEvent, type ReactNode } from 'react';
import { ChevronLeftIcon } from '../../shared/Icons';
import { PanelCloseButton } from '../../shared/PanelButtons';
import { useT } from '../../shared/i18n';
import { isComposing } from '../../shared/shortcuts';
import './sheets.css';

export interface MobilePageSheetProps {
  title: string;
  onClose: () => void;
  onBack?: () => void;
  backLabel?: string;
  headerActions?: ReactNode;
  testId?: string;
  role?: 'dialog' | 'alertdialog';
  className?: string;
  bodyClassName?: string;
  titleKey?: string;
  navDirection?: 'push' | 'pop';
  onKeyDown?: (event: KeyboardEvent<HTMLDivElement>) => void;
  children: ReactNode;
}

export function MobilePageSheet({
  title, onClose, onBack, backLabel, headerActions, testId, role = 'dialog', className, bodyClassName, titleKey, navDirection, onKeyDown, children,
}: MobilePageSheetProps): JSX.Element {
  const t = useT();
  const sheet = useRef<HTMLDivElement>(null);

  // 挂载时把焦点移入页面容器，若焦点已在内部则保持不动。
  useEffect(() => {
    const node = sheet.current;
    if (node && !node.contains(document.activeElement)) node.focus({ preventScroll: true });
  }, []);

  return (
    <div
      ref={sheet}
      className={`m-page-sheet${className ? ` ${className}` : ''}`}
      role={role}
      aria-modal="true"
      aria-label={title}
      data-testid={testId}
      tabIndex={-1}
      onKeyDown={(event) => {
        if (isComposing(event)) return;
        onKeyDown?.(event);
        if (event.defaultPrevented || event.key !== 'Escape') return;
        event.preventDefault();
        event.stopPropagation();
        (onBack ?? onClose)();
      }}
    >
      <header className="m-page-header">
        {onBack ? (
          <button
            type="button"
            className="m-page-back"
            aria-label={backLabel || t('Back')}
            onClick={onBack}
          >
            <ChevronLeftIcon size={24} />
          </button>
        ) : null}
        <h1 key={titleKey} className="m-page-title" data-nav={navDirection}>{title}</h1>
        <div className="m-page-actions">
          {headerActions}
          <PanelCloseButton aria-label={t('Close')} onClick={onClose} />
        </div>
      </header>
      <div className={bodyClassName ? `m-page-body ${bodyClassName}` : 'm-page-body'}>{children}</div>
    </div>
  );
}
