/**
 * 监听 Vite 按需加载 chunk 失败（旧页面缓存的模块在部署新版后已被替换）。
 * 事件订阅与卸载由这里负责；接到通知后的提示/刷新动作由 App 层接线。
 */
export function installPreloadErrorListener(handler: () => void): () => void {
  const onPreloadError = (event: Event) => {
    const maybeEvent = event as Event & { preventDefault?: () => void };
    if (typeof maybeEvent.preventDefault === 'function') maybeEvent.preventDefault();
    handler();
  };
  window.addEventListener('vite:preloadError', onPreloadError);
  return () => window.removeEventListener('vite:preloadError', onPreloadError);
}
