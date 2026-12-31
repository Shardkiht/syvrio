import { useLayoutEffect, useRef, useState, type DragEvent } from 'react';
import { useT } from '../../shared/i18n';
import { ArrowDownIcon, ArrowUpIcon, GripIcon } from '../../shared/Icons';
import type { SearchProviderInfo } from '../../types';

/** 行滑到新位置所用的时间与曲线，与 composer 弹层的位移动效一致。 */
const MOVE_MS = 260;
const MOVE_EASING = 'cubic-bezier(.2, .8, .2, 1)';

/** 未就绪的本地服务为什么不能启用；简短单行展示，避免撑高列表行。 */
const SETUP_HINTS: Record<string, string> = {
  instance_url: 'Set search.searxng_base_url in search.toml',
  daemon: 'Start the daemon or install Node.js',
};

/** 列表里的轻量状态标签；未配置的本地服务优先于它的类型，暂停优先于 Key 状态。 */
export function searchStatusTag(provider: SearchProviderInfo): string {
  if (!provider.configured) return 'Not configured';
  if (provider.kind === 'local') return 'Local daemon';
  if (provider.kind === 'self_hosted') return 'Self-hosted';
  if (provider.paused) return 'Paused';
  if (provider.has_key) return 'Key set';
  return provider.key_required ? 'Key required' : 'Anonymous';
}

function tagKind(provider: SearchProviderInfo): string {
  if (!provider.configured) return 'missing';
  if (provider.kind !== 'cloud') return provider.kind;
  if (provider.paused) return 'paused';
  if (provider.has_key) return 'key';
  return provider.key_required ? 'missing' : 'anonymous';
}

/**
 * 让行从原位置滑到新位置（FLIP）。记录每一行相对列表容器的 offsetTop，
 * 无论通过行内按钮、拖动还是外部的 Discard / Restore defaults 改变顺序，
 * 都会平滑过渡而不闪现，且不受滚动位置影响。
 */
function useRouteFlip(order: string[], active: boolean) {
  const list = useRef<HTMLDivElement | null>(null);
  const previous = useRef<Map<string, number>>(new Map());
  const orderKey = order.join(',');

  useLayoutEffect(() => {
    const container = list.current;
    if (!container) return;
    if (!active || container.closest('[hidden]')) {
      previous.current = new Map();
      return;
    }
    const rows = Array.from(container.querySelectorAll<HTMLElement>('[data-row]'));
    // 隐藏态或尚未完成布局时所有行 offsetTop 均为 0，跳过记录以避免首次重排时整表从顶部飞入。
    const hasLayout = rows.length <= 1 || rows.some((row) => row.offsetTop > 0 || row.offsetHeight > 0);
    if (!hasLayout) {
      previous.current = new Map();
      return;
    }
    const prev = previous.current;
    const next = new Map<string, number>();
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    rows.forEach((row) => {
      const id = row.dataset.row;
      if (!id) return;
      const top = row.offsetTop;
      next.set(id, top);
      if (reduce || !prev.size || typeof row.animate !== 'function') return;
      const before = prev.get(id);
      const shift = before === undefined ? 0 : before - top;
      if (shift) {
        row.animate(
          [{ transform: `translateY(${shift}px)` }, { transform: 'none' }],
          { duration: MOVE_MS, easing: MOVE_EASING },
        );
      }
    });
    previous.current = next;
  }, [orderKey, active]);

  return { list };
}

/**
 * 路由与优先级：一家供应商一行、一个开关。开着的行按优先级从高到低排列，其余的
 * 列在“Not enabled”之后。所有更改只改草稿，由父组件统一保存。
 */
export function SearchRouting({ active = true, order, providers, disabledBySwitch, busy, onToggle, onMove, onDrop, onReorder }: {
  /** 面板是否可见；隐藏态跳过位置采集，避免从 0 偏移触发误动画。 */
  active?: boolean;
  /** 已启用的供应商，按优先级排列。 */
  order: string[];
  providers: SearchProviderInfo[];
  disabledBySwitch: boolean;
  busy: boolean;
  onToggle: (id: string, enabled: boolean) => void;
  onMove: (id: string, offset: number) => void;
  /** 把 id 移到 target 所在的位置。 */
  onDrop: (id: string, target: string) => void;
  /** 整体替换顺序，用于取消拖动时回退。 */
  onReorder: (order: string[]) => void;
}) {
  const t = useT();
  // 总开关关闭时藏起行内操作并淡化整表；请求进行中只禁用交互，不抽掉控件也不闪暗整表。
  const interactionLocked = disabledBySwitch || busy;
  const [dragging, setDragging] = useState<string | null>(null);
  const origin = useRef<string[] | null>(null);
  const flip = useRouteFlip(order, active);
  const byId = new Map(providers.map((provider) => [provider.id, provider]));
  const enabled = order.filter((id) => byId.has(id));
  const parked = providers.filter((provider) => !order.includes(provider.id));
  const rows = [...enabled, ...parked.map((provider) => provider.id)];
  const daemon = byId.get('open_websearch');

  function dragStart(event: DragEvent<HTMLSpanElement>, id: string) {
    // Firefox 需要 setData 才会开始拖动；顺序以本地状态为准。
    event.dataTransfer.setData('text/plain', id);
    event.dataTransfer.effectAllowed = 'move';
    origin.current = order;
    setDragging(id);
  }

  function dragOver(event: DragEvent<HTMLDivElement>, target: string) {
    if (!dragging) return;
    event.preventDefault();
    if (dragging === target) return;
    // 指针越过目标行中线才交换：交换后指针下方正是被拖的行，不会刚换过去又换回来。
    const rect = event.currentTarget.getBoundingClientRect();
    const middle = rect.top + rect.height / 2;
    const upward = rows.indexOf(dragging) > rows.indexOf(target);
    if (upward ? event.clientY > middle : event.clientY < middle) return;
    onDrop(dragging, target);
  }

  function drop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    origin.current = null;
    setDragging(null);
  }

  function dragEnd() {
    // 没有落在列表里（按 Esc 或拖到列表外）时回到拖动前的顺序。
    const start = origin.current;
    origin.current = null;
    setDragging(null);
    if (start) onReorder(start);
  }

  function toggle(provider: SearchProviderInfo, on: boolean) {
    onToggle(provider.id, !on);
  }

  function render(provider: SearchProviderInfo, index?: number) {
    const { id, label } = provider;
    const on = index !== undefined;
    const searchOnly = !provider.fetch;
    return (
      <div
        key={id}
        role="listitem"
        className={on ? 'search-route' : 'search-route search-route-off'}
        data-testid={`search-route-${id}`}
        data-row={id}
        data-dragging={dragging === id || undefined}
        onDragOver={on && dragging ? (event) => dragOver(event, id) : undefined}
      >
        <span className="search-route-lead">
          {on ? (
            <>
              <span
                className="search-grip"
                aria-hidden="true"
                draggable={!interactionLocked}
                onDragStart={(event) => dragStart(event, id)}
                onDragEnd={dragEnd}
              >
                <GripIcon size={18} />
              </span>
              <span className="search-index" aria-hidden="true">{index + 1}</span>
            </>
          ) : null}
        </span>
        <span className="search-route-name">
          {label}
          {!provider.configured && SETUP_HINTS[provider.unconfigured] && <small>{t(SETUP_HINTS[provider.unconfigured])}</small>}
          {id === 'searxng' && provider.configured && (
            <small>{t('Configured in search.toml')}</small>
          )}
          {id === 'open_websearch' && daemon?.fetch_reason === 'mcp_transport' && (
            <small>{t('MCP (stdio): search only')}</small>
          )}
        </span>
        <span className="search-route-tags">
          {searchOnly && <span className="search-tag">{t('Search only')}</span>}
          <span className="search-tag" data-kind={tagKind(provider)}>{t(searchStatusTag(provider))}</span>
        </span>
        <span className="search-route-actions">
          <span className="search-steps">
            <button type="button" className="search-step" aria-label={t('Move {provider} up', { provider: label })}
              disabled={interactionLocked || Boolean(dragging) || index === 0} onClick={() => onMove(id, -1)}>
              <ArrowUpIcon size={18} />
            </button>
            <button type="button" className="search-step" aria-label={t('Move {provider} down', { provider: label })}
              disabled={interactionLocked || Boolean(dragging) || index === enabled.length - 1}
              onClick={() => onMove(id, 1)}>
              <ArrowDownIcon size={18} />
            </button>
          </span>
          <button
            type="button"
            role="switch"
            className="search-switch"
            aria-checked={on}
            aria-label={on ? t('Disable {provider}', { provider: label }) : t('Enable {provider}', { provider: label })}
            // 未配置的本地服务不能手动打开；已经在路由里的即使当前不可用，也仍然可以关掉。
            disabled={interactionLocked || Boolean(dragging) || (!on && !provider.configured)}
            onClick={() => toggle(provider, on)}
          />
        </span>
      </div>
    );
  }

  return (
    <div
      className="search-routes"
      data-switch-off={disabledBySwitch || undefined}
      data-busy={busy || undefined}
      ref={flip.list}
      onDragOver={dragging ? (event) => event.preventDefault() : undefined}
      onDrop={dragging ? drop : undefined}
    >
      <div className="search-route-list" role="list" aria-label={t('Providers by priority')} data-testid="search-routes">
        {enabled.map((id, index) => render(byId.get(id) as SearchProviderInfo, index))}
        {parked.length > 0 && <div className="search-route-divider" aria-hidden="true">{t('Not enabled')}</div>}
        {parked.map((provider) => render(provider))}
      </div>
    </div>
  );
}
