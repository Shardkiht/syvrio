import { useCallback, useLayoutEffect, useRef, useState, type SetStateAction } from 'react';
import type { CommandPanel } from './commands';
import type { SessionDeletionPreview, SessionInfo } from '../../types';

export type DeleteTarget = SessionInfo & { preview: SessionDeletionPreview | null; notice: string };
type Settings =
  | 'model'
  | 'thinking'
  | 'context'
  | 'providers'
  | 'about'
  | { section: 'model'; notice?: string; direct?: boolean };
type Dialog =
  | { kind: 'panel'; panel: CommandPanel }
  | { kind: 'inbox'; tab: 'facts' | 'inferences' | 'suggestions' }
  | { kind: 'background' }
  | { kind: 'session-memories' }
  | { kind: 'palette' }
  | { kind: 'settings'; section: Settings }
  | { kind: 'confirm'; line: string; message: string; parent?: CommandPanel; triggerLabel?: string }
  | { kind: 'archive'; selected?: SessionInfo; focusDelete?: boolean }
  | { kind: 'archive-confirm'; session: SessionInfo }
  | { kind: 'delete'; target: DeleteTarget };

function focusWithoutTooltip(target: HTMLElement | null | undefined) {
  if (!target) return;
  // 关闭或切回弹窗归还焦点时抑制悬浮提示，避免原触发按钮处闪现浮窗。
  target.setAttribute('data-suppress-tooltip', '');
  try {
    target.focus();
  } finally {
    target.removeAttribute('data-suppress-tooltip');
  }
}

export function useDialogNavigation() {
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const origin = useRef<HTMLElement | null>(null);
  const restoreButton = useRef<string>();
  const open = useCallback((next: Dialog, trigger?: HTMLElement) => {
    const active = trigger ?? document.activeElement;
    if (active instanceof HTMLElement && active.closest('.app')) origin.current = active;
    setDialog(next);
  }, []);
  const close = useCallback(() => {
    if (dialog?.kind === 'delete') setDialog({ kind: 'archive', selected: dialog.target });
    else if (dialog?.kind === 'confirm' && dialog.parent) {
      restoreButton.current = dialog.triggerLabel;
      setDialog({ kind: 'panel', panel: dialog.parent });
    } else setDialog(null);
  }, [dialog]);
  const wasOpen = useRef(false);
  useLayoutEffect(() => {
    if (dialog?.kind === 'panel' && restoreButton.current) {
      const buttons = document.querySelectorAll<HTMLButtonElement>('.surface-frame:not([data-closing]) [role="dialog"] button');
      focusWithoutTooltip(
        Array.from(buttons).find(button => (button.getAttribute('aria-label') || button.textContent?.trim()) === restoreButton.current),
      );
      restoreButton.current = undefined;
    }
    if (!dialog && wasOpen.current) {
      const target = origin.current;
      origin.current = null;
      const focusTarget = target?.isConnected
        ? target
        : document.querySelector<HTMLElement>('textarea[aria-label="Message"]');
      focusWithoutTooltip(focusTarget);
    }
    wasOpen.current = !!dialog;
  }, [dialog]);
  const setPanel = useCallback((value: SetStateAction<CommandPanel | null>) => {
    if (value && typeof value !== 'function') {
      open({ kind: 'panel', panel: value });
      return;
    }
    setDialog(current => {
      if (current?.kind !== 'panel') return current;
      const next = typeof value === 'function' ? value(current.panel) : value;
      return next ? { kind: 'panel', panel: next } : null;
    });
  }, [open]);
  return { dialog, open, close, setPanel, setDialog };
}
