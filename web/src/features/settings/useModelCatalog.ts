import { describeError } from '../../shared/errors';
import { tNow } from '../../shared/i18n';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, NetworkError } from '../../api/client';
import type { ActionFeedback } from '../../shared/ActionFeedback';
import type { HealthResponse, ModelSearchResponse, ModelType } from '../../types';
import { catalogCacheKey, syncActiveModel, useModelCatalogCache } from './modelCatalogCache';

export function useModelCatalog(visible: boolean, query: string, health: HealthResponse | null, showAll: boolean, modelType: ModelType | '') {
  const cache = useModelCatalogCache();
  const key = catalogCacheKey(showAll, modelType);
  const [catalog, setCatalog] = useState<ModelSearchResponse | null>(() => cache.get(key) ?? null);
  const [loading, setLoading] = useState(() => !cache.has(key));
  const [error, setError] = useState('');
  const [feedback, setFeedback] = useState<ActionFeedback | null>(null);
  const [generation, setGeneration] = useState(0);
  const active = useRef<AbortController | null>(null);
  const refreshActive = useRef(false);

  const invalidate = useCallback(() => {
    active.current?.abort();
    active.current = null;
    refreshActive.current = false;
    cache.clear();
    setGeneration(value => value + 1);
    setCatalog(null);
    setLoading(true);
    setError('');
    setFeedback(null);
  }, [cache]);

  const load = useCallback(async (refresh: boolean) => {
    if (active.current && (!refresh || refreshActive.current)) return;
    active.current?.abort();
    const request = new AbortController();
    active.current = request;
    refreshActive.current = refresh;
    setError('');
    if (refresh) setFeedback({ kind: 'pending', message: tNow('Refreshing model list…') });
    try {
      const fetchCatalog = () => (showAll || modelType
        ? api.searchModels('', refresh, request.signal, showAll, modelType)
        : api.searchModels('', refresh, request.signal));
      let result: ModelSearchResponse;
      try {
        result = await fetchCatalog();
      } catch (failure) {
        if (request.signal.aborted || !(failure instanceof NetworkError)) throw failure;
        await new Promise(resolve => setTimeout(resolve, 250));
        if (request.signal.aborted) return;
        result = await fetchCatalog();
      }
      if (request.signal.aborted) return;
      cache.set(key, result);
      setCatalog(result);
      if (refresh) {
        const unavailable = result.unavailable_providers;
        setFeedback(unavailable.length
          ? { kind: 'warning', message: tNow('Catalog unavailable for {providers}. Try refreshing again.', { providers: unavailable.join(', ') }) }
          : { kind: 'success', message: tNow('Model list refreshed.') });
      }
    } catch (failure) {
      if (request.signal.aborted) return;
      const message = describeError(failure);
      if (refresh) setFeedback({ kind: 'error', message: tNow('Could not refresh the model list. {detail}', { detail: message }) });
      else setError(message);
    } finally {
      if (!request.signal.aborted) {
        active.current = null;
        refreshActive.current = false;
        setLoading(false);
      }
    }
  }, [cache, key, showAll, modelType]);

  useEffect(() => {
    active.current?.abort();
    active.current = null;
    refreshActive.current = false;
    const cached = cache.get(key) ?? null;
    setCatalog(cached);
    setLoading(cached === null);
    setError('');
    setFeedback(null);
    return () => { active.current?.abort(); };
  }, [cache, key]);

  useEffect(() => {
    if (visible && loading && !active.current) void load(false);
  }, [visible, loading, generation, load]);

  const activeProvider = health?.provider;
  const activeModel = health?.model;
  // 切换模型时只把新的 recent 顺序静默写入共享缓存（供下次打开面板或输入框快捷列表使用），
  // 当前打开的设置面板原地更新选中态，避免列表瞬间重排闪烁。
  useEffect(() => {
    if (!activeProvider || !activeModel) return;
    const cached = cache.get(key);
    if (!cached) return;
    const head = cached.items[0];
    if (head?.current && head.provider === activeProvider && head.model === activeModel) return;
    const next = syncActiveModel(cached, { provider: activeProvider, model: activeModel }, true);
    if (next) cache.set(key, next);
  }, [activeProvider, activeModel, cache, key]);

  const synced = useMemo(
    () => syncActiveModel(catalog, activeProvider && activeModel ? { provider: activeProvider, model: activeModel } : null, false),
    [catalog, activeProvider, activeModel],
  );

  const results = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!synced || !needle) return synced;
    return { ...synced, items: synced.items.filter(item =>
      `${item.provider}/${item.model}`.toLowerCase().includes(needle) || item.label.toLowerCase().includes(needle)) };
  }, [synced, query]);

  return { results, loading, error, feedback, invalidate, refresh: () => load(true) };
}
