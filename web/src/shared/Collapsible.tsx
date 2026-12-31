import { useId, useRef, type ReactNode, type Ref } from 'react';
import { useT } from './i18n';
import { SurfacePresence } from './SurfacePresence';

/**
 * 可折叠内容占一行，由胶囊状摘要和可选正文组成。
 * 思考、工具调用及压缩提示默认折叠，让读者能直接阅读对话正文。
 */
export function Collapsible({
  label,
  meta,
  running = false,
  expanded,
  onToggle,
  children,
  className,
  testId,
  bodyTestId,
  bodyRef,
}: {
  label: ReactNode;
  meta?: ReactNode;
  /** 进行中状态（思考中、工具调用中）显示脉冲指示点与运行态动效。 */
  running?: boolean;
  expanded: boolean;
  onToggle: () => void;
  children: ReactNode;
  className?: string;
  testId?: string;
  bodyTestId?: string;
  /** 返回设有高度上限的滚动区域，供调用方跟随流式内容。 */
  bodyRef?: Ref<HTMLDivElement>;
}) {
  const t = useT();
  const root = ['fold', expanded ? 'fold-open' : '', running ? 'fold-running' : '', className ?? '']
    .filter(Boolean)
    .join(' ');
  const bodyId = useId();
  // 只有从收起切到展开时播放展开动画；切换会话挂载已展开的面板时直接到位，避免整页上下抽动。
  const prevExpanded = useRef(expanded);
  const animateOpen = useRef(false);
  if (expanded !== prevExpanded.current) {
    animateOpen.current = expanded;
    prevExpanded.current = expanded;
  }
  return (
    <div className={root} data-testid={testId}>
      <button
        type="button"
        className="fold-summary"
        onClick={onToggle}
        aria-expanded={expanded}
        aria-controls={expanded ? bodyId : undefined}
      >
        {running && <span className="fold-pulse" aria-hidden="true" />}
        <span className="fold-label">{label}</span>
        {meta != null && <span className="fold-meta">{meta}</span>}
        <span className="fold-hint">{expanded ? t('Collapse') : t('Expand')}</span>
        <svg
          className="fold-chevron"
          width="13"
          height="13"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2.2"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
          focusable="false"
        >
          <path d="M9 5l7 7-7 7" />
        </svg>
      </button>
      <SurfacePresence>
        {expanded ? (
          <div
            key="fold-panel"
            className="fold-panel"
            data-animate-open={animateOpen.current ? 'true' : undefined}
          >
            <div className="fold-panel-clip">
              <div className="fold-body" id={bodyId} data-testid={bodyTestId} ref={bodyRef}>
                {children}
              </div>
            </div>
          </div>
        ) : null}
      </SurfacePresence>
    </div>
  );
}
