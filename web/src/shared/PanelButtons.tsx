import type { ButtonHTMLAttributes } from 'react';
import { CloseIcon, RefreshIcon } from './Icons';
import { useRefreshSpin } from './useRefreshSpin';

function joinClasses(...names: Array<string | undefined>) {
  return names.filter(Boolean).join(' ');
}

/** 全站弹窗与面板公用的关闭按钮，尺寸统一由 base.css + buttons.css 控制；保留 aria-label，不弹多余悬浮提示。 */
export function PanelCloseButton({
  className,
  ...props
}: Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'type' | 'children' | 'title'>) {
  return (
    <button
      {...props}
      type="button"
      className={joinClasses('icon-button panel-action panel-close', className)}
    >
      <CloseIcon size={24} />
    </button>
  );
}

/** 全站弹窗与面板公用的图标刷新按钮，统一尺寸、整圈旋转停位动画，不弹多余悬浮提示。 */
export function PanelRefreshButton({
  refreshing,
  resetKey,
  className,
  ...props
}: Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'type' | 'children' | 'title' | 'aria-busy'> & {
  refreshing: boolean;
  resetKey?: unknown;
}) {
  const controlRef = useRefreshSpin(refreshing, resetKey);
  return (
    <button
      {...props}
      ref={controlRef}
      type="button"
      className={joinClasses('icon-button panel-action panel-refresh refresh-spin', className)}
      aria-busy={refreshing}
    >
      <RefreshIcon size={24} />
    </button>
  );
}
