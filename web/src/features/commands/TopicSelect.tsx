import { useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { useT } from '../../shared/i18n';
import { topicLabels, type TopicListItem } from './commands';

export interface TopicSelectProps {
  id?: string;
  ariaLabel: string;
  value: string;
  options: readonly TopicListItem[];
  disabled?: boolean;
  allowNew?: boolean;
  onChange: (value: string) => void;
  onCreateNew?: () => void;
}

const MAX_LIST_HEIGHT = 260;
const EDGE_MARGIN = 16;

function optionLabel(item: TopicListItem): string {
  const info = topicLabels(item.topic, item.title);
  return info.category ? `${info.category} / ${info.title}` : info.title;
}

export function TopicSelect({
  id,
  ariaLabel,
  value,
  options,
  disabled = false,
  allowNew = false,
  onChange,
  onCreateNew,
}: TopicSelectProps) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [pos, setPos] = useState<{
    left: number;
    width: number;
    top?: number;
    bottom?: number;
    maxListHeight: number;
  } | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  const selected = useMemo(
    () => options.find((item) => item.topic === value) ?? null,
    [options, value],
  );

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return options;
    return options.filter((item) => {
      const info = topicLabels(item.topic, item.title);
      return (
        info.title.toLowerCase().includes(needle)
        || info.category.toLowerCase().includes(needle)
        || item.topic.toLowerCase().includes(needle)
      );
    });
  }, [options, query]);

  useLayoutEffect(() => {
    if (!open || !triggerRef.current) return;
    function updatePosition() {
      const trigger = triggerRef.current;
      if (!trigger) return;
      const rect = trigger.getBoundingClientRect();
      // 用布局尺寸测量触发按钮：:active 缩放或过渡中 getBoundingClientRect 会偏小。
      const triggerWidth = trigger.offsetWidth || rect.width;
      const triggerHeight = trigger.offsetHeight || rect.height;
      const triggerBottom = rect.top + triggerHeight;
      const spaceBelow = window.innerHeight - triggerBottom - EDGE_MARGIN;
      const spaceAbove = rect.top - EDGE_MARGIN;
      const openUp = spaceBelow < 180 && spaceAbove > spaceBelow;
      const available = Math.max(110, (openUp ? spaceAbove : spaceBelow) - 56);
      const maxListHeight = Math.min(MAX_LIST_HEIGHT, available);
      const width = Math.min(Math.max(triggerWidth, 220), window.innerWidth - EDGE_MARGIN * 2);
      const left = Math.max(
        EDGE_MARGIN,
        Math.min(rect.left, window.innerWidth - width - EDGE_MARGIN),
      );
      setPos(
        openUp
          ? { left, width, bottom: window.innerHeight - rect.top + 4, maxListHeight }
          : { left, width, top: triggerBottom + 4, maxListHeight },
      );
    }
    updatePosition();
    window.addEventListener('resize', updatePosition);
    window.addEventListener('scroll', updatePosition, true);
    return () => {
      window.removeEventListener('resize', updatePosition);
      window.removeEventListener('scroll', updatePosition, true);
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    searchRef.current?.focus({ preventScroll: true });
    function onPointerDown(event: PointerEvent) {
      const target = event.target as Node | null;
      if (!target) return;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
    }
    document.addEventListener('pointerdown', onPointerDown, true);
    return () => document.removeEventListener('pointerdown', onPointerDown, true);
  }, [open]);

  function close() {
    setOpen(false);
    setQuery('');
    triggerRef.current?.focus({ preventScroll: true });
  }

  function handleMenuKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (event.key === 'Tab') {
      // 让浏览器把焦点交给下一个控件，不抢回触发按钮。
      setOpen(false);
      setQuery('');
    }
  }

  const displayLabel = selected
    ? `${optionLabel(selected)} (${selected.entries ?? 0})`
    : value || t('Select topic');

  return (
    <>
      <button
        ref={triggerRef}
        id={id}
        type="button"
        role="combobox"
        aria-label={ariaLabel}
        aria-expanded={open}
        aria-haspopup="listbox"
        className="topic-select-trigger"
        disabled={disabled}
        onClick={() => {
          setQuery('');
          setOpen((current) => !current);
        }}
      >
        <span className="topic-select-value">{displayLabel}</span>
        <span className="topic-select-caret" aria-hidden="true" />
      </button>
      {open && pos && createPortal(
        <div
          ref={menuRef}
          className="topic-select-menu"
          style={{
            left: pos.left,
            width: pos.width,
            ...(pos.top !== undefined ? { top: pos.top } : { bottom: pos.bottom }),
          }}
          onKeyDown={handleMenuKeyDown}
        >
          <div className="topic-select-search">
            <input
              ref={searchRef}
              type="search"
              aria-label={t('Filter topic options')}
              placeholder={t('Filter topics…')}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>
          <ul
            role="listbox"
            aria-label={ariaLabel}
            className="topic-select-list"
            style={{ maxHeight: pos.maxListHeight }}
          >
            {filtered.length === 0 ? (
              <li className="topic-select-empty">{t('No matching topics')}</li>
            ) : (
              filtered.map((item) => {
                const active = item.topic === value;
                return (
                  <li key={item.topic} role="option" aria-selected={active}>
                    <button
                      type="button"
                      className={active ? 'topic-select-option is-active' : 'topic-select-option'}
                      onClick={() => {
                        onChange(item.topic);
                        close();
                      }}
                    >
                      <span className="topic-select-option-label">{optionLabel(item)}</span>
                      <span className="topic-select-option-count">{item.entries ?? 0}</span>
                    </button>
                  </li>
                );
              })
            )}
            {allowNew && onCreateNew && (
              <li className="topic-select-new-wrap">
                <button
                  type="button"
                  className="topic-select-option topic-select-new"
                  onClick={() => {
                    close();
                    onCreateNew();
                  }}
                >
                  {t('+ New topic…')}
                </button>
              </li>
            )}
          </ul>
        </div>,
        document.body,
      )}
    </>
  );
}
