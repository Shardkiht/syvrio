import { Component, type ErrorInfo, type ReactNode } from 'react';
import { describeError } from './errors';
import { useT } from './i18n';

type Props = {
  children: ReactNode;
  /** 兜底提示里指明是哪一块界面失败，例如“Settings”。 */
  label?: string;
  /** 提供时兜底里多一个退出按钮：弹层内用于退回聊天，根节点用于整页重载。 */
  onDismiss?: () => void;
  dismissLabel?: string;
};

type State = { error: Error | null };

function ErrorFallback({
  error,
  label,
  onRetry,
  onDismiss,
  dismissLabel,
}: {
  error: Error;
  label?: string;
  onRetry: () => void;
  onDismiss?: () => void;
  dismissLabel: string;
}) {
  const t = useT();
  return (
    <div className="panel-error" role="alert">
      <p>{label ? t('{label} could not be shown.', { label: t(label) }) : t('This part of the interface could not be shown.')}</p>
      <p className="panel-error-detail">{describeError(error)}</p>
      <p>{t('The interface may have been updated since this page was opened. Reload to load the latest version.')}</p>
      <div className="panel-error-actions">
        <button type="button" onClick={onRetry}>{t('Retry')}</button>
        <button type="button" onClick={() => window.location.reload()}>{t('Reload page')}</button>
        {onDismiss && <button type="button" onClick={onDismiss}>{t(dismissLabel)}</button>}
      </div>
    </div>
  );
}

/**
 * 渲染期出错时把影响限制在当前区域：其余界面继续可用，用户可以只重试这一块，
 * 而不是整棵组件树卸载成白屏后被迫刷新（未发送的输入也会随之丢失）。
 */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // 后端日志看不到前端渲染栈，这里保留一条便于定位是哪一块界面抛错。
    console.error('Interface render failed', error, info.componentStack);
  }

  retry = () => { this.setState({ error: null }); };

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    const { label, onDismiss, dismissLabel = 'Close' } = this.props;
    return (
      <ErrorFallback
        error={error}
        label={label}
        onRetry={this.retry}
        onDismiss={onDismiss}
        dismissLabel={dismissLabel}
      />
    );
  }
}
