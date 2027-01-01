import { act, renderHook, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { usePanelRead } from './usePanelRead';

it('reloads and clears an old error when the target key changes without looping', async () => {
  let resolveSecond!: (value: string) => void;
  const second = new Promise<string>(resolve => { resolveSecond = resolve; });
  const read = vi.fn((target: string) => {
    if (target === 'a') return Promise.reject(new Error('old target failed'));
    return second;
  });
  const { result, rerender } = renderHook(
    ({ target }) => usePanelRead<string>(undefined, () => read(target), true, target),
    { initialProps: { target: 'a' } },
  );
  await waitFor(() => expect(result.current.error).toContain('old target failed'));
  rerender({ target: 'b' });
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
  expect(result.current.error).toBeNull();
  await act(async () => { resolveSecond('fresh value'); await second; });
  await waitFor(() => expect(result.current.value).toBe('fresh value'));
  expect(read).toHaveBeenCalledTimes(2);
});
