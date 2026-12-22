import { afterEach, describe, expect, it, vi } from 'vitest';
import { detectBrowserLanguage, setLanguage, translate } from './i18n';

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
    expect(translate('zh', 'Min {count} tokens', { count: 2500 })).toBe('最小 2500 tokens');

    setLanguage('en');
    expect(document.documentElement.lang).toBe('en');
    expect(translate('en', 'Language')).toBe('Language');
    expect(translate('en', 'Not translated')).toBe('Not translated');
  });
});