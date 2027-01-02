import { afterEach, expect, it, vi } from 'vitest';
import { removeEditFiles, saveEditFiles } from './editFiles';
import { forgetEdit } from './editRecovery';

afterEach(() => {
  sessionStorage.clear();
  vi.restoreAllMocks();
});

it('removes a corrupt persisted edit entry even when its JSON cannot be parsed', () => {
  const key = 'syvrio.edit.v1.s-corrupt';
  sessionStorage.setItem(key, '{not json');
  expect(() => forgetEdit('s-corrupt', 'f'.repeat(32))).not.toThrow();
  expect(sessionStorage.getItem(key)).toBeNull();
});

it('serializes removeEditFiles after an in-flight saveEditFiles so no saved blob is leaked', async () => {
  const stored = new Map<string, unknown>();
  let releaseSave!: () => void;
  const saveGate = new Promise<void>(resolve => { releaseSave = resolve; });
  let saveStarted!: () => void;
  const started = new Promise<void>(resolve => { saveStarted = resolve; });
  const factory = {
    open: () => {
      const request: {
        result?: unknown;
        onsuccess?: () => void;
        onerror?: () => void;
        onupgradeneeded?: () => void;
      } = {};
      queueMicrotask(() => {
        request.result = {
          close: () => {},
          transaction: () => {
            const tx = {
              error: null as unknown,
              oncomplete: undefined as (() => void) | undefined,
              onabort: undefined as (() => void) | undefined,
              objectStore: () => ({
                index: () => ({ openKeyCursor: () => ({ result: null }) }),
                put: (value: unknown, key: string) => {
                  saveStarted();
                  void saveGate.then(() => {
                    stored.set(key, value);
                    queueMicrotask(() => tx.oncomplete?.());
                  });
                  return { result: key };
                },
                delete: (key: string) => {
                  stored.delete(key);
                  queueMicrotask(() => tx.oncomplete?.());
                  return { result: key };
                },
              }),
            };
            return tx;
          },
        };
        request.onsuccess?.();
      });
      return request;
    },
  };
  const original = Object.getOwnPropertyDescriptor(globalThis, 'indexedDB');
  const originalRange = Object.getOwnPropertyDescriptor(globalThis, 'IDBKeyRange');
  Object.defineProperty(globalThis, 'indexedDB', { configurable: true, value: factory });
  Object.defineProperty(globalThis, 'IDBKeyRange', {
    configurable: true,
    value: { upperBound: () => ({}) },
  });
  try {
    const save = saveEditFiles('edit-1', ['0'], [new File(['payload'], 'a.txt', { type: 'text/plain' })]);
    await started;
    const remove = removeEditFiles('edit-1');
    await Promise.resolve();
    expect(stored.has('edit-1')).toBe(false);
    releaseSave();
    await Promise.all([save, remove]);
    expect(stored.has('edit-1')).toBe(false);
  } finally {
    if (original) Object.defineProperty(globalThis, 'indexedDB', original);
    else Reflect.deleteProperty(globalThis, 'indexedDB');
    if (originalRange) Object.defineProperty(globalThis, 'IDBKeyRange', originalRange);
    else Reflect.deleteProperty(globalThis, 'IDBKeyRange');
  }
});
