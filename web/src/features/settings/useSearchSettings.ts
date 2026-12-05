import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../../api/client';
import { describeError } from '../../shared/errors';
import type { SearchProviderInfo, SearchSettings, SearchSettingsUpdate } from '../../types';

/** 写操作成功后，服务端会返回最新视图；面板用它替换本地状态，不再额外读取。 */
export function toSettings(update: SearchSettingsUpdate): SearchSettings {
  const { warm_daemon: _hint, ...settings } = update;
  return settings;
}

/**
 * 联网搜索设置的数据源：首次进入面板时读取一次，之后只在保存或凭据操作成功后
 * 用服务端返回值替换。读取设置绝不触发上游额度查询。
 */
export function useSearchSettings(active: boolean) {
  const [settings, setSettings] = useState<SearchSettings | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState('');
  const request = useRef<AbortController | null>(null);
  const started = useRef(false);

  const load = useCallback(async () => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    try {
      const result = await api.searchSettings(controller.signal);
      if (!controller.signal.aborted) {
        setSettings(result);
        setLoadError('');
      }
    } catch (failure) {
      if (!controller.signal.aborted) setLoadError(describeError(failure));
    } finally {
      if (!controller.signal.aborted) setLoaded(true);
    }
  }, []);

  useEffect(() => {
    if (!active || started.current) return;
    started.current = true;
    void load();
    return () => request.current?.abort();
  }, [active, load]);

  const accept = useCallback((update: SearchSettingsUpdate) => {
    setSettings(toSettings(update));
  }, []);

  /** 只替换一家供应商的视图，用于额度刷新这类不改路由的操作。 */
  const patch = useCallback((provider: SearchProviderInfo) => {
    setSettings(current => current
      ? { ...current, providers: current.providers.map(item => item.id === provider.id ? provider : item) }
      : current);
  }, []);

  /** 丢弃本地草稿并重新读取，用于服务端拒绝保存之后与后端对齐。 */
  const reload = useCallback(async () => {
    setSettings(null);
    await load();
  }, [load]);

  return { settings, loaded, loadError, accept, patch, reload };
}
