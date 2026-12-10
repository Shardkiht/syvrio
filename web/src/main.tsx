import '@fontsource-variable/inter';
import { createRoot } from 'react-dom/client';
import App from './app/App';
import { ErrorBoundary } from './shared/ErrorBoundary';
import { applyTheme, readTheme } from './shared/theme';
import './app/styles.css';

// 首次绘制前应用已保存的偏好，避免重载时闪现其他主题。恢复偏好时无需写入存储。
applyTheme(readTheme(), false);

const root = document.getElementById('root');
if (root) {
  // 兜底边界：连 App 本身都渲染失败时也要留下可操作的重载入口，而不是白屏。
  createRoot(root).render(
    <ErrorBoundary onDismiss={() => window.location.reload()} dismissLabel="Reload">
      <App />
    </ErrorBoundary>,
  );
}
