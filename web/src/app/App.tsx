import { lazy, Suspense } from 'react';
import { ModelCatalogCacheProvider } from '../features/settings/modelCatalogCache';
import { DeviceProvider, useIsMobile } from '../shared/device';
import { useT } from '../shared/i18n';
import { DesktopShell } from './desktop/DesktopShell';
import { useAppController } from './useAppController';

// 移动端壳层及独立样式按需加载：桌面端首屏不下载移动端专属代码。
const MobileShell = lazy(() => import('./mobile/MobileShell'));

function MobileLoading() {
  const t = useT();
  return <div className="overlay panel-loading" role="status">{t('Loading…')}</div>;
}

function AppShell() {
  const isMobile = useIsMobile();
  const controller = useAppController();
  if (isMobile) {
    return (
      <Suspense fallback={<MobileLoading />}>
        <MobileShell controller={controller} />
      </Suspense>
    );
  }
  return <DesktopShell controller={controller} />;
}

export default function App() {
  return (
    <DeviceProvider>
      <ModelCatalogCacheProvider>
        <AppShell />
      </ModelCatalogCacheProvider>
    </DeviceProvider>
  );
}
