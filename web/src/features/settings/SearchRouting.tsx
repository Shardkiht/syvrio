import { useLayoutEffect, useRef, useState, type DragEvent } from 'react';
import { ArrowDownIcon, ArrowUpIcon, GripIcon } from '../../shared/Icons';
import type { SearchProviderInfo } from '../../types';

/** 行滑到新位置所用的时间与曲线，与 composer 弹层的位移动效一致。 */
const MOVE_MS = 260;
const MOVE_EASING = 'cubic-bezier(.2, .8, .2, 1)';

/** 未就绪的本地服务为什么不能启用；与后端的 unconfigured 原因一一对应。 */
const SETUP_HINTS: Record<string, string> = {
  instance_url: 'Not configured: no SearXNG instance answers at the default address. '
    + 'Start one or set search.searxng_base_url in config.toml.',
  daemon: 'Cannot run on this device: the daemon is not running and npx was not found. '
    + 'Start the daemon or install Node.js.',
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
 * 让行从原位置滑到新位置（FLIP）。capture 在改动之前记下各行位置，随后的布局阶段
 * 按新旧位置差播放位移动画。行始终是同一个 DOM 节点，移动时焦点不会丢。
 */
function useRouteFlip(order: string[]) {
  const list = useRef<HTMLDivElement | null>(null);
  const before = useRef<Map<string, number>>(new Map());
  const lastOrder = useRef(order);

  useLayoutEffect(() => {
    const previous = before.current;
    before.current = new Map();
    if (!previous.size || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
    list.current?.querySelectorAll<HTMLElement>('[data-row]').forEach((row) => {
      if (typeof row.animate !== 'function') return;
      const top = previous.get(row.dataset.row ?? '');
      const shift = top === undefined ? 0 : top - row.getBoundingClientRect().top;
      if (shift) {
        row.animate(
          [{ transform: `translateY(${shift}px)` }, { transform: 'none' }],
          { duration: MOVE_MS, easing: MOVE_EASING },
        );
      }
    });
  }, [order]);

  // 顺序没有变化的提交会让记下的位置失效（例如开关只是打开了 Key 输入框）。
  useLayoutEffect(() => {
    if (lastOrder.current !== order) lastOrder.current = order;
    else before.current = new Map();
  });

  return {
    list,
    capture() {
      const tops = new Map<string, number>();
      list.current?.querySelectorAll<HTMLElement>('[data-row]').forEach((row) => {
        if (row.dataset.row) tops.set(row.dataset.row, row.getBoundingClientRect().top);
      });
      before.current = tops;
    },
  };
}

/**
 * 路由与优先级：一家供应商一行、一个开关。开着的行按优先级从高到低排列，其余的
 * 列在“Not enabled”之后。所有更改只改草稿，由父组件统一保存。
 */
export function SearchRouting({ order, providers, locked, onToggle, onMove, onDrop, onReorder }: {
  /** 已启用的供应商，按优先级排列。 */
  order: string[];
  providers: SearchProviderInfo[];
  locked: boolean;
  onToggle: (id: string, enabled: boolean) => void;
  onMove: (id: string, offset: number) => void;
  /** 把 id 移到 target 所在的位置。 */
  onDrop: (id: string, target: string) => void;
  /** 整体替换顺序，用于取消拖动时回退。 */
  onReorder: (order: string[]) => void;
}) {
  const [dragging, setDragging] = useState<string | null>(null);
  const origin = useRef<string[] | null>(null);
  const flip = useRouteFlip(order);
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
    flip.capture();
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
    if (start) { flip.capture(); onReorder(start); }
  }

  function toggle(provider: SearchProviderInfo, on: boolean) {
    if (!on || !provider.key_required || provider.has_key) flip.capture();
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
                title="Drag to reorder"
                draggable={!locked}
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
          {!provider.configured && <small>{SETUP_HINTS[provider.unconfigured]}</small>}
          {id === 'searxng' && provider.configured && (
            <small>The instance URL is set in config.toml (search.searxng_base_url).</small>
          )}
          {id === 'open_websearch' && daemon?.fetch_reason === 'mcp_transport' && (
            <small>Cannot fetch pages over MCP (stdio) transport, so it is routed for search only.</small>
          )}
        </span>
        <span className="search-route-tags">
          {searchOnly && <span className="search-tag">Search only</span>}
          <span className="search-tag" data-kind={tagKind(provider)}>{searchStatusTag(provider)}</span>
        </span>
        <span className="search-route-actions">
          <span className="search-steps">
            <button type="button" className="search-step" aria-label={`Move ${label} up`} title="Move up"
              disabled={locked || Boolean(dragging) || index === 0} onClick={() => { flip.capture(); onMove(id, -1); }}>
              <ArrowUpIcon size={18} />
            </button>
            <button type="button" className="search-step" aria-label={`Move ${label} down`} title="Move down"
              disabled={locked || Boolean(dragging) || index === enabled.length - 1}
              onClick={() => { flip.capture(); onMove(id, 1); }}>
              <ArrowDownIcon size={18} />
            </button>
          </span>
          <button
            type="button"
            role="switch"
            className="search-switch"
            aria-checked={on}
            aria-label={`${on ? 'Disable' : 'Enable'} ${label}`}
            // 未配置的本地服务不能手动打开；已经在路由里的即使当前不可用，也仍然可以关掉。
            disabled={locked || Boolean(dragging) || (!on && !provider.configured)}
            onClick={() => toggle(provider, on)}
          />
        </span>
      </div>
    );
  }

  return (
    <div
      className="search-routes"
      data-locked={locked || undefined}
      ref={flip.list}
      onDragOver={dragging ? (event) => event.preventDefault() : undefined}
      onDrop={dragging ? drop : undefined}
    >
      <div className="search-route-list" role="list" aria-label="Providers by priority" data-testid="search-routes">
        {enabled.map((id, index) => render(byId.get(id) as SearchProviderInfo, index))}
        {parked.length > 0 && <div className="search-route-divider" aria-hidden="true">Not enabled</div>}
        {parked.map((provider) => render(provider))}
      </div>
    </div>
  );
}
