import { afterEach, describe, expect, it, vi } from 'vitest';
import { detectBrowserLanguage, setLanguage, translate, ZH } from './i18n';

afterEach(() => {
  vi.restoreAllMocks();
  setLanguage('en');
});

describe('interface language', () => {
  it('follows browser language when no preference is stored, falling back to English', () => {
    vi.spyOn(window.navigator, 'languages', 'get').mockReturnValue(['zh-CN', 'en-US']);
    expect(detectBrowserLanguage()).toBe('zh');

    vi.spyOn(window.navigator, 'languages', 'get').mockReturnValue(['ja-JP', 'en-US']);
    expect(detectBrowserLanguage()).toBe('en');
  });

  it('switches translations and document language', () => {
    setLanguage('zh');
    expect(document.documentElement.lang).toBe('zh-CN');
    expect(translate('zh', 'Language')).toBe('语言');
    expect(translate('zh', 'New chat')).toBe('新会话');
    expect(translate('zh', 'Background tasks')).toBe('后台任务');
    expect(translate('zh', 'Min {count} tokens', { count: 2500 })).toBe('最小 2500 tokens');

    setLanguage('en');
    expect(document.documentElement.lang).toBe('en');
    expect(translate('en', 'Language')).toBe('Language');
    expect(translate('en', 'Not translated')).toBe('Not translated');
  });

  it('preserves all interpolation placeholders between English keys and Chinese values', () => {
    const placeholder = /\{(\w+)\}/g;
    const mismatches: string[] = [];
    for (const [en, zh] of Object.entries(ZH)) {
      const enParams = [...en.matchAll(placeholder)].map((m) => m[1]).sort();
      const zhParams = [...zh.matchAll(placeholder)].map((m) => m[1]).sort();
      if (enParams.join(',') !== zhParams.join(',')) {
        mismatches.push(`${en} => ${zh}`);
      }
    }
    expect(mismatches).toEqual([]);
  });
});
