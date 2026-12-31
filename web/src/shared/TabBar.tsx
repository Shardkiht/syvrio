import { useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
import './tab-bar.css';

export interface TabItem<K extends string> { key: K; label: string; count?: number }

/** 左右切换的页签条：下划线跟随选中项滑动，方向键循环切换并移动焦点。
    idPrefix 用于生成页签与面板的关联 ID，同一界面内保持唯一。 */
export function TabBar<K extends string>({ tabs, active, onChange, idPrefix, ariaLabel }: {
  tabs: readonly TabItem<K>[];
  active: K;
  onChange: (key: K) => void;
  idPrefix: string;
  ariaLabel: string;
}) {
  const tablist = useRef<HTMLDivElement | null>(null);
  const [ink, setInk] = useState({ left: 0, width: 0 });
  useLayoutEffect(() => {
    const measure = () => {
      const selected = tablist.current?.querySelector<HTMLElement>('[aria-selected="true"]');
      if (selected) {
        const next = { left: selected.offsetLeft, width: selected.offsetWidth };
        setInk(current => (current.left === next.left && current.width === next.width ? current : next));
      }
    };
    measure();
    if (typeof ResizeObserver === 'undefined' || !tablist.current) return;
    const observer = new ResizeObserver(measure);
    observer.observe(tablist.current);
    tablist.current.querySelectorAll<HTMLElement>('[role="tab"]').forEach(tab => observer.observe(tab));
    return () => observer.disconnect();
  }, [active, tabs]);

  function keys(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    const index = tabs.findIndex((item) => item.key === active);
    const next = tabs[(index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length];
    onChange(next.key);
    tablist.current?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[tabs.indexOf(next)]?.focus();
  }

  return (
    <div className="tab-bar" role="tablist" aria-label={ariaLabel} onKeyDown={keys} ref={tablist}>
      {tabs.map((item) => (
        <button
          key={item.key}
          type="button"
          role="tab"
          id={`${idPrefix}-tab-${item.key}`}
          aria-selected={active === item.key}
          aria-controls={`${idPrefix}-tabpanel`}
          tabIndex={active === item.key ? 0 : -1}
          data-testid={`${idPrefix}-tab-${item.key}`}
          onClick={() => onChange(item.key)}
        >
          <span>{item.label}</span>
          {item.count !== undefined && (
            <span className="tab-bar-count" aria-hidden="true">{item.count}</span>
          )}
        </button>
      ))}
      <span className="tab-bar-ink" aria-hidden="true"
        style={{ transform: `translateX(${ink.left}px)`, width: ink.width }} />
    </div>
  );
}
