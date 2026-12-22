/** 集中管理网页快捷键及与浏览器快捷键冲突时的替代键位。
 *
 * 键位与 TUI 的实际绑定核对，见 clients/tui/resident.py。
 *   Ctrl+P 在模型选项中管理供应商
 *   Ctrl+B 展开或收起侧栏
 *   Ctrl+Q 退出
 *   Escape 关闭浮层或取消生成
 * Ctrl+P 和 Ctrl+Q 留给浏览器打印页面和退出，网页端另设下列替代键位。
 * 用户自定义键位只保存覆盖项（settings.shortcuts.web），默认值始终在本文件维护。
 */

export type CustomShortcutAction = 'palette' | 'newChat' | 'model' | 'settings' | 'sidebar';
export type ShortcutAction = CustomShortcutAction | 'escape';
export type ShortcutOverrides = Partial<Record<CustomShortcutAction, string>>;

export interface ShortcutSettingsResponse {
  overrides: ShortcutOverrides;
}

export interface KeyBinding {
  action: ShortcutAction | 'escape';
  key: string;
  ctrl?: boolean; // 匹配 Ctrl 键，macOS 上也匹配 Command 键。
  shift?: boolean;
  alt?: boolean;
  label: string;
}

/** 按顺序匹配，更具体的键位必须排在前面。 */
export const KEY_BINDINGS: KeyBinding[] = [
  { action: 'palette', key: 'p', ctrl: true, shift: true, label: 'Ctrl+Shift+P' },
  { action: 'palette', key: 'p', alt: true, label: 'Alt+P' },
  { action: 'newChat', key: 'n', alt: true, label: 'Alt+N' },
  { action: 'model', key: 'm', alt: true, label: 'Alt+M' },
  { action: 'settings', key: 's', alt: true, label: 'Alt+S' },
  { action: 'sidebar', key: 'b', ctrl: true, label: 'Ctrl+B' },
  { action: 'sidebar', key: 'b', alt: true, label: 'Alt+B' },
  { action: 'escape', key: 'escape', label: 'Esc' },
];

export const CUSTOMIZABLE_ACTIONS: CustomShortcutAction[] = ['palette', 'newChat', 'model', 'settings', 'sidebar'];

export const DEFAULT_SHORTCUTS: Record<CustomShortcutAction, string[]> = {
  palette: ['Ctrl+Shift+P', 'Alt+P'],
  newChat: ['Alt+N'],
  model: ['Alt+M'],
  settings: ['Alt+S'],
  sidebar: ['Ctrl+B', 'Alt+B'],
};

export const RESERVED_COMBOS = ['Ctrl+P', 'Ctrl+Q'];

export interface ShortcutHelp {
  action?: CustomShortcutAction;
  keys: string;
  description: string;
  note?: string;
}

/** 网页端留给浏览器自行处理的按键。 */
export const RESERVED_KEYS: ShortcutHelp[] = [
  {
    keys: 'Ctrl+P',
    description: 'Not hijacked: browser Print',
    note: 'Use Alt+P for commands or Alt+S for providers from model choices.',
  },
  {
    keys: 'Ctrl+Q (TUI: quit)',
    description: 'Not hijacked: browser quit',
    note: 'Use /exit to return to the entry view; it never stops the Web server.',
  },
];

export const SHORTCUT_HELP: ShortcutHelp[] = [
  {
    action: 'palette',
    keys: 'Ctrl+Shift+P / Alt+P',
    description: 'Open the command palette',
    note: 'Firefox reserves Ctrl+Shift+P for a private window; Alt+P works everywhere.',
  },
  { action: 'sidebar', keys: 'Ctrl+B / Alt+B', description: 'Toggle the session sidebar (TUI: Ctrl+B)' },
  {
    action: 'newChat',
    keys: 'Alt+N',
    description: 'Start a new chat',
    note: 'Also available via /new or the New chat button.',
  },
  {
    action: 'model',
    keys: 'Alt+M',
    description: 'Open model choices',
    note: 'Also available via /model or the model button in the header.',
  },
  {
    action: 'settings',
    keys: 'Alt+S',
    description: 'Open the settings panel',
    note: 'From model choices, opens Providers directly. Also available via /setup or the Settings button.',
  },
  { keys: 'C / R / E', description: 'Approve or confirm, reject, or edit in memory review' },
  { keys: 'Ctrl+S / ⌘S', description: 'Save an edit in its dialog' },
  { keys: 'Page Up / Page Down', description: 'Scroll the selected review item' },
  { keys: 'Esc', description: 'Close overlays or stop generation' },
  { keys: '↑ / ↓', description: 'Move through command suggestions' },
  { keys: 'Tab', description: 'Complete the highlighted command' },
  { keys: 'Enter', description: 'Send, or run the highlighted command' },
  { keys: 'Shift+Enter', description: 'New line in the composer' },
  ...RESERVED_KEYS,
];

/** 解析组合键并返回规范形式；非法、无 Ctrl/Alt 修饰或浏览器保留键返回 null。 */
export function normalizeCombo(value: string): string | null {
  const parts = value.trim().split('+').map(part => part.trim());
  if (parts.length < 2 || parts.some(part => !part)) return null;
  let ctrl = false;
  let alt = false;
  let shift = false;
  for (const part of parts.slice(0, -1)) {
    const token = part.toLowerCase();
    if (token === 'ctrl' || token === 'control' || token === 'meta' || token === 'cmd' || token === 'command') ctrl = true;
    else if (token === 'alt' || token === 'option') alt = true;
    else if (token === 'shift') shift = true;
    else return null;
  }
  let key = parts[parts.length - 1];
  if (/^[a-z0-9]$/i.test(key) || /^f([1-9]|1[0-2])$/i.test(key)) key = key.toUpperCase();
  else return null;
  if (!ctrl && !alt) return null;
  const modifiers: string[] = [];
  if (ctrl) modifiers.push('Ctrl');
  if (alt) modifiers.push('Alt');
  if (shift) modifiers.push('Shift');
  modifiers.push(key);
  const combo = modifiers.join('+');
  return RESERVED_COMBOS.includes(combo) ? null : combo;
}

function bindingFromCombo(action: CustomShortcutAction, combo: string): KeyBinding | null {
  const normalized = normalizeCombo(combo);
  if (!normalized) return null;
  const parts = normalized.split('+');
  const key = parts[parts.length - 1].toLowerCase();
  return {
    action,
    key,
    label: normalized,
    ctrl: parts.includes('Ctrl') || undefined,
    alt: parts.includes('Alt') || undefined,
    shift: parts.includes('Shift') || undefined,
  };
}

/** 当前生效的键位：覆盖项替换该 action 的全部默认键位，其他 action 保持不变。 */
export function effectiveBindings(overrides: ShortcutOverrides = {}): KeyBinding[] {
  const bindings: KeyBinding[] = [];
  for (const action of CUSTOMIZABLE_ACTIONS) {
    const raw = overrides[action];
    const normalized = raw ? normalizeCombo(raw) : null;
    if (normalized && !DEFAULT_SHORTCUTS[action].includes(normalized)) {
      const binding = bindingFromCombo(action, normalized);
      if (binding) {
        bindings.push(binding);
        continue;
      }
    }
    bindings.push(...KEY_BINDINGS.filter(binding => binding.action === action));
  }
  bindings.push(...KEY_BINDINGS.filter(binding => binding.action === 'escape'));
  return bindings;
}

/** 返回与指定组合键冲突的其他 action；无冲突返回 null。 */
export function shortcutConflict(overrides: ShortcutOverrides, action: CustomShortcutAction, combo: string): CustomShortcutAction | null {
  const normalized = normalizeCombo(combo);
  if (!normalized) return null;
  for (const other of CUSTOMIZABLE_ACTIONS) {
    if (other === action) continue;
    const raw = overrides[other];
    const otherNormalized = raw ? normalizeCombo(raw) : null;
    const active = otherNormalized && !DEFAULT_SHORTCUTS[other].includes(otherNormalized)
      ? [otherNormalized]
      : DEFAULT_SHORTCUTS[other];
    if (active.includes(normalized)) return other;
  }
  return null;
}

/** 把键盘事件转换成规范组合键；只按修饰键或不支持的键返回 null。 */
export function comboFromEvent(event: ShortcutKeyEvent): string | null {
  if (isComposing(event)) return null;
  if (['control', 'alt', 'shift', 'meta', 'escape'].includes(event.key.toLowerCase())) return null;
  const ctrl = event.ctrlKey || event.metaKey;
  const alt = event.altKey;
  if (!ctrl && !alt) return null;
  let key = event.key;
  if (/^[a-z0-9]$/i.test(key) || /^f([1-9]|1[0-2])$/i.test(key)) key = key.toUpperCase();
  else return null;
  const modifiers: string[] = [];
  if (ctrl) modifiers.push('Ctrl');
  if (alt) modifiers.push('Alt');
  if (event.shiftKey) modifiers.push('Shift');
  modifiers.push(key);
  return normalizeCombo(modifiers.join('+'));
}

export interface ShortcutKeyEvent {
  key: string;
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
  altKey: boolean;
  keyCode?: number;
  isComposing?: boolean;
}

type ComposableEvent = {
  key: string;
  keyCode?: number;
  isComposing?: boolean;
  nativeEvent?: { isComposing?: boolean };
};

/** 输入法组词期间不能触发 Enter、Tab 或其他快捷键。 */
export function isComposing(event: ComposableEvent): boolean {
  return Boolean(event.isComposing || event.nativeEvent?.isComposing)
    || event.keyCode === 229
    || event.key === 'Process'
    || event.key === 'Unidentified';
}

export function matchShortcut(event: ShortcutKeyEvent, overrides: ShortcutOverrides = {}): ShortcutAction | null {
  if (isComposing(event)) return null;
  const key = event.key.toLowerCase();
  const ctrl = event.ctrlKey || event.metaKey;
  for (const binding of effectiveBindings(overrides)) {
    if (binding.key !== key) continue;
    if (Boolean(binding.ctrl) !== ctrl) continue;
    if (Boolean(binding.shift) !== event.shiftKey) continue;
    if (Boolean(binding.alt) !== event.altKey) continue;
    return binding.action === 'escape' ? 'escape' : binding.action;
  }
  return null;
}