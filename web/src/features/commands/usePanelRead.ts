import { describeError } from '../../shared/errors';
import { useEffect, useRef, useState } from 'react';

/** 以当前展示的条目或查询作为面板的标识。 */
export function usePanelRead<T>(
  initial: T | undefined,
  read: (signal: AbortSignal) => Promise<T>,
  enabled = true,
  key?: unknown,
) {
  const [loaded, setLoaded] = useState<T>();
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const reader = useRef(read);
  const generation = useRef(0);
  const lastKey = useRef<unknown>(key);
  reader.current = read;
  useEffect(() => {
    if (!enabled || initial !== undefined) {
      setError(null);
      return;
    }
    // 切换目标（key 变化）时丢弃旧结果；同一目标重试或后台刷新时保留上一份数据。
    if (lastKey.current !== key) {
      lastKey.current = key;
      setLoaded(undefined);
    }
    const controller = new AbortController();
    const current = ++generation.current;
    setError(null);
    reader.current(controller.signal).then(
      value => {
        if (!controller.signal.aborted && current === generation.current) setLoaded(value);
      },
      reason => {
        if (!controller.signal.aborted && current === generation.current) {
          setError(describeError(reason));
        }
      },
    );
    return () => {
      controller.abort();
      if (generation.current === current) generation.current += 1;
    };
  }, [initial, attempt, enabled, key]);
  function retry() {
    setError(null);
    setAttempt(n => n + 1);
  }
  return { value: initial ?? loaded, error, retry };
}
