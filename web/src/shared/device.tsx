import {
  createContext,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';

/** 移动端布局断点，与 App.tsx / Composer.tsx 原有判定保持一致。 */
export const MOBILE_MEDIA_QUERY = '(max-width: 767px)';

export type DeviceLayout = 'desktop' | 'mobile';

/** 安全读取当前是否为移动端；无 window 或无 matchMedia（如 jsdom）时按桌面端处理。 */
export function readIsMobile(): boolean {
  return typeof window !== 'undefined' && Boolean(window.matchMedia?.(MOBILE_MEDIA_QUERY)?.matches);
}

/** SSR 环境没有 useLayoutEffect，降级为 useEffect 避免告警。 */
const useIsomorphicLayoutEffect = typeof window !== 'undefined' ? useLayoutEffect : useEffect;

/** 订阅移动端媒体查询变化，兼容 addEventListener 与旧版 addListener。 */
function subscribeMobileQuery(onChange: (matches: boolean) => void): () => void {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return () => {};
  const media = window.matchMedia(MOBILE_MEDIA_QUERY);
  const handleChange = () => onChange(media.matches);
  if (typeof media.addEventListener === 'function') {
    media.addEventListener('change', handleChange);
  } else if (typeof media.addListener === 'function') {
    media.addListener(handleChange);
  }
  handleChange();
  return () => {
    if (typeof media.addEventListener === 'function') {
      media.removeEventListener('change', handleChange);
    } else if (typeof media.addListener === 'function') {
      media.removeListener(handleChange);
    }
  };
}

/** null 表示当前不在 DeviceProvider 内，此时回退到独立订阅。 */
const DeviceContext = createContext<boolean | null>(null);

export function DeviceProvider({ children }: { children: ReactNode }) {
  const [isMobile, setIsMobile] = useState<boolean>(readIsMobile);

  useEffect(() => subscribeMobileQuery(setIsMobile), []);

  // 将布局写入根节点，供样式按桌面/移动端解耦。
  useIsomorphicLayoutEffect(() => {
    if (typeof document === 'undefined') return;
    document.documentElement.dataset.layout = isMobile ? 'mobile' : 'desktop';
  }, [isMobile]);

  return <DeviceContext.Provider value={isMobile}>{children}</DeviceContext.Provider>;
}

/** Provider 外（如单测单独渲染组件）使用的独立订阅，绝不抛错。 */
function useStandaloneIsMobile(enabled: boolean): boolean {
  const [isMobile, setIsMobile] = useState<boolean>(() => (enabled ? readIsMobile() : false));
  useEffect(() => {
    if (!enabled) return;
    return subscribeMobileQuery(setIsMobile);
  }, [enabled]);
  return isMobile;
}

export function useIsMobile(): boolean {
  const context = useContext(DeviceContext);
  const fallback = useStandaloneIsMobile(context === null);
  return context ?? fallback;
}

export function useDevice(): { isMobile: boolean; layout: DeviceLayout } {
  const isMobile = useIsMobile();
  return useMemo(
    () => ({ isMobile, layout: isMobile ? 'mobile' : 'desktop' }),
    [isMobile],
  );
}
