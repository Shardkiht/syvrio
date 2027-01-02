import { describe, expect, it } from 'vitest';
import {
  KEY_BINDINGS,
  SHORTCUT_HELP,
  comboFromEvent,
  isComposing,
  matchShortcut,
  normalizeCombo,
  shortcutConflict,
  type ShortcutKeyEvent,
} from './shortcuts';

const key = (patch: Partial<ShortcutKeyEvent> = {}): ShortcutKeyEvent => ({
  key: 'a',
  ctrlKey: false,
  metaKey: false,
  shiftKey: false,
  altKey: false,
  ...patch,
});

describe('browser-safe shortcut mapping', () => {
  it('never hijacks browser-reserved Ctrl+P or Ctrl+Q', () => {
    expect(matchShortcut(key({ key: 'p', ctrlKey: true }))).toBeNull();
    expect(matchShortcut(key({ key: 'q', ctrlKey: true }))).toBeNull();
    expect(normalizeCombo('Ctrl+P')).toBeNull();
    expect(normalizeCombo('Ctrl+Q')).toBeNull();
  });

  it('offers clear alternatives for the TUI Ctrl+P command palette', () => {
    expect(matchShortcut(key({ key: 'p', ctrlKey: true, shiftKey: true }))).toBe('palette');
    expect(matchShortcut(key({ key: 'p', altKey: true }))).toBe('palette');
    expect(matchShortcut(key({ key: 'P', altKey: true }))).toBe('palette');
    expect(SHORTCUT_HELP[0].keys).toContain('Alt+P');
  });

  it('keeps the TUI Ctrl+B sidebar binding with an Alt fallback', () => {
    expect(matchShortcut(key({ key: 'b', ctrlKey: true }))).toBe('sidebar');
    expect(matchShortcut(key({ key: 'b', altKey: true }))).toBe('sidebar');
  });

  it('maps model choices to Alt+M, new chat to Alt+N, and Escape to the shared handler', () => {
    expect(matchShortcut(key({ key: 'm', altKey: true }))).toBe('model');
    expect(matchShortcut(key({ key: 'n', altKey: true }))).toBe('newChat');
    expect(matchShortcut(key({ key: 'N', altKey: true }))).toBe('newChat');
    expect(matchShortcut(key({ key: 'n', ctrlKey: true }))).toBeNull();
    expect(matchShortcut(key({ key: 'Escape' }))).toBe('escape');
    expect(matchShortcut(key({ key: 'escape', shiftKey: true }))).toBeNull();
  });

  it('treats metaKey as Ctrl on macOS and keeps bindings ordered', () => {
    expect(matchShortcut(key({ key: 'b', metaKey: true }))).toBe('sidebar');
    expect(KEY_BINDINGS[0].action).toBe('palette');
    expect(KEY_BINDINGS[0].shift).toBe(true);
  });

  it('falls back to physical key codes for macOS Option combinations', () => {
    expect(matchShortcut(key({ key: 'π', code: 'KeyP', altKey: true }))).toBe('palette');
    expect(comboFromEvent(key({ key: 'π', code: 'KeyP', altKey: true }))).toBe('Alt+P');
    expect(matchShortcut(
      key({ key: '∫', code: 'KeyB', altKey: true, shiftKey: true }),
      { sidebar: 'Alt+Shift+B' },
    )).toBe('sidebar');
    expect(comboFromEvent(key({ key: '∫', code: 'KeyB', altKey: true, shiftKey: true }))).toBe('Alt+Shift+B');
    expect(comboFromEvent(key({ key: 'º', code: 'Digit0', altKey: true }))).toBe('Alt+0');
    expect(matchShortcut(key({ key: 'π', code: 'KeyP', altKey: false }))).toBeNull();
    expect(matchShortcut(key({ key: 'π', code: 'KeyP', altKey: true, keyCode: 229 }))).toBeNull();
    expect(matchShortcut(key({ key: 'π', altKey: true }))).toBeNull();
    expect(comboFromEvent(key({ key: 'π', code: 'KeyP' }))).toBeNull();
  });
});

describe('custom shortcut overrides', () => {
  it('normalizes printable combos and rejects reserved or modifier-only values', () => {
    expect(normalizeCombo('alt + shift + b')).toBe('Alt+Shift+B');
    expect(normalizeCombo('Cmd+K')).toBe('Ctrl+K');
    expect(normalizeCombo('Shift+B')).toBeNull();
    expect(normalizeCombo('Ctrl+P')).toBeNull();
    expect(normalizeCombo('Ctrl+Q')).toBeNull();
    expect(normalizeCombo('Alt+F13')).toBeNull();
  });

  it('replaces all defaults for an overridden action and matches the new combo', () => {
    const overrides = { sidebar: 'Alt+Shift+B' };
    expect(matchShortcut(key({ key: 'B', altKey: true, shiftKey: true }), overrides)).toBe('sidebar');
    expect(matchShortcut(key({ key: 'b', ctrlKey: true }), overrides)).toBeNull();
    expect(matchShortcut(key({ key: 'b', altKey: true }), overrides)).toBeNull();
    expect(matchShortcut(key({ key: 'n', altKey: true }), overrides)).toBe('newChat');
  });

  it('records keyboard events and detects conflicts with other actions', () => {
    const combo = comboFromEvent(key({ key: 'k', ctrlKey: true, altKey: true }));
    expect(combo).toBe('Ctrl+Alt+K');
    expect(comboFromEvent(key({ key: 'k' }))).toBeNull();
    expect(comboFromEvent(key({ key: 'Escape' }))).toBeNull();
    expect(shortcutConflict({}, 'newChat', 'Alt+M')).toBe('model');
    expect(shortcutConflict({ sidebar: 'Alt+X' }, 'newChat', 'Alt+B')).toBeNull();
  });
});

describe('IME composition guard', () => {
  it('blocks shortcuts and Enter during Chinese composition', () => {
    expect(isComposing({ key: 'Enter', keyCode: 229 })).toBe(true);
    expect(isComposing({ key: 'Process' })).toBe(true);
    expect(isComposing({ key: 'Unidentified' })).toBe(true);
    expect(isComposing({ key: 'Enter', isComposing: true })).toBe(true);
    expect(isComposing({ key: 'Enter', nativeEvent: { isComposing: true } })).toBe(true);
    expect(isComposing({ key: 'Enter', keyCode: 13 })).toBe(false);
    expect(matchShortcut(key({ key: 'p', ctrlKey: true, shiftKey: true, keyCode: 229 }))).toBeNull();
    expect(matchShortcut(key({ key: 'Escape', isComposing: true }))).toBeNull();
  });
});
