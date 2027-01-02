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

it('keeps the cached value in place while a manual retry refreshes it', async () => {
  let resolveFirst!: (value: string) => void;
  const first = new Promise<string>(resolve => { resolveFirst = resolve; });
  let resolveSecond!: (value: string) => void;
  const second = new Promise<string>(resolve => { resolveSecond = resolve; });
  const read = vi.fn().mockReturnValueOnce(first).mockReturnValueOnce(second);
  const { result } = renderHook(() => usePanelRead<string>(undefined, () => read(), true, 'k'));
  await act(async () => { resolveFirst('cached'); await first; });
  expect(result.current.value).toBe('cached');
  act(() => result.current.retry());
  // 刷新在途期间旧数据继续展示，不清空成加载态。
  expect(result.current.value).toBe('cached');
  await act(async () => { resolveSecond('fresh'); await second; });
  expect(result.current.value).toBe('fresh');
  expect(read).toHaveBeenCalledTimes(2);
});

it('keeps the cached value and shows the error in place when the refresh fails', async () => {
  const read = vi.fn()
    .mockResolvedValueOnce('cached')
    .mockRejectedValueOnce(new Error('refresh failed'));
  const { result } = renderHook(() => usePanelRead<string>(undefined, () => read(), true, 'k'));
  await waitFor(() => expect(result.current.value).toBe('cached'));
  act(() => result.current.retry());
  await waitFor(() => expect(result.current.error).toContain('refresh failed'));
  expect(result.current.value).toBe('cached');
});

it('drops stale loaded data when key changes while disabled or supplied with initial data', async () => {
  const read = vi.fn((target: string) => Promise.resolve(`loaded-${target}`));
  const { result, rerender } = renderHook(
    ({ initial, enabled, target }: { initial?: string; enabled: boolean; target: string }) =>
      usePanelRead<string>(initial, () => read(target), enabled, target),
    { initialProps: { initial: undefined as string | undefined, enabled: true, target: 'a' } },
  );
  await waitFor(() => expect(result.current.value).toBe('loaded-a'));

  // 停用期间切换 key，旧目标的 loaded 必须立即清空而不是继续泄露。
  rerender({ initial: undefined, enabled: false, target: 'b' });
  expect(result.current.value).toBeUndefined();

  // 传入新 key 的 initial 后再清空 initial，也不应残留旧 key 数据。
  rerender({ initial: 'initial-c', enabled: true, target: 'c' });
  expect(result.current.value).toBe('initial-c');
});
