import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { usePageHidden } from './usePageHidden';

function setVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  document.dispatchEvent(new Event('visibilitychange'));
}

afterEach(() => { setVisibility('visible'); });

describe('usePageHidden', () => {
  it('reports the initial visibility state', () => {
    setVisibility('hidden');
    expect(renderHook(() => usePageHidden()).result.current).toBe(true);
  });

  it('follows visibility changes in both directions', () => {
    const { result } = renderHook(() => usePageHidden());
    expect(result.current).toBe(false);
    act(() => setVisibility('hidden'));
    expect(result.current).toBe(true);
    act(() => setVisibility('visible'));
    expect(result.current).toBe(false);
  });
});
