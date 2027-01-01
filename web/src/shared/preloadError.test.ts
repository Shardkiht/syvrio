import { afterEach, describe, expect, it, vi } from 'vitest';
import { installPreloadErrorListener } from './preloadError';

afterEach(() => vi.restoreAllMocks());

describe('installPreloadErrorListener', () => {
  it('calls the handler and prevents default on vite:preloadError, then stops after uninstall', () => {
    const handler = vi.fn();
    const unsubscribe = installPreloadErrorListener(handler);

    const event = new Event('vite:preloadError', { cancelable: true });
    window.dispatchEvent(event);
    expect(handler).toHaveBeenCalledTimes(1);
    expect(event.defaultPrevented).toBe(true);

    unsubscribe();
    window.dispatchEvent(new Event('vite:preloadError'));
    expect(handler).toHaveBeenCalledTimes(1);
  });
});
