import { useEffect, useState } from 'react';

/**
 * 页面是否处于后台标签页。轮询据此暂停、回前台立即恢复，
 * 避免后台标签页继续消耗外网隧道按请求计费的流量。
 */
export function usePageHidden(): boolean {
  const [hidden, setHidden] = useState(() => document.visibilityState === 'hidden');
  useEffect(() => {
    const sync = () => setHidden(document.visibilityState === 'hidden');
    document.addEventListener('visibilitychange', sync);
    // 部分浏览器从后台返回不触发 visibilitychange，pageshow 一起监听。
    window.addEventListener('pageshow', sync);
    sync();
    return () => {
      document.removeEventListener('visibilitychange', sync);
      window.removeEventListener('pageshow', sync);
    };
  }, []);
  return hidden;
}
