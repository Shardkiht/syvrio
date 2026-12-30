import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useLanguage, useT } from './i18n';
import { CalendarIcon, ChevronLeftIcon, ChevronRightIcon } from './Icons';
import { SurfacePresence } from './SurfacePresence';
import './date-input.css';

type CalendarMonth = { year: number; month: number };

const EN_MONTHS = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December',
];
const EN_WEEKDAYS = ['Su', 'Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa'];
const ZH_WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六'];
const CALENDAR_GAP = 6;
const CALENDAR_MARGIN = 12;
const FALLBACK_WIDTH = 276;
const FALLBACK_HEIGHT = 310;

function todayLocalDate(): string {
  const now = new Date();
  return formatDate(now.getFullYear(), now.getMonth(), now.getDate());
}

function formatDate(year: number, month: number, day: number): string {
  return `${String(year).padStart(4, '0')}-${String(month + 1).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
}

function formatYearMonth(year: number, month: number): string {
  return `${String(year).padStart(4, '0')}-${String(month + 1).padStart(2, '0')}`;
}

function parseMonthForValue(value: string): CalendarMonth {
  const trimmed = value.trim();
  const full = /^(\d{4})-(\d{2})(?:-\d{2})?$/.exec(trimmed);
  if (full) {
    const year = Number(full[1]);
    const month = Number(full[2]) - 1;
    if (year >= 1 && year <= 9999 && month >= 0 && month <= 11) {
      return { year, month };
    }
  }
  const yearOnly = /^(\d{4})$/.exec(trimmed);
  if (yearOnly) {
    const year = Number(yearOnly[1]);
    if (year >= 1 && year <= 9999) return { year, month: 0 };
  }
  const now = new Date();
  return { year: now.getFullYear(), month: now.getMonth() };
}

function shiftMonth(view: CalendarMonth, delta: number): CalendarMonth {
  const next = new Date(view.year, view.month + delta, 1);
  return { year: next.getFullYear(), month: next.getMonth() };
}

function shiftYear(view: CalendarMonth, delta: number): CalendarMonth {
  const year = Math.max(1, Math.min(9999, view.year + delta));
  return { year, month: view.month };
}

function DoubleChevronLeft() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <path d="M11 17l-5-5 5-5" />
      <path d="M18 17l-5-5 5-5" />
    </svg>
  );
}

function DoubleChevronRight() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <path d="M13 17l5-5-5-5" />
      <path d="M6 17l5-5-5-5" />
    </svg>
  );
}

/**
 * 兼顾手动输入（YYYY / YYYY-MM / YYYY-MM-DD）与可视化日历点选的日期输入控件。
 * 日历弹窗挂载到 document.body，避免被紧凑浮窗裁剪，且阻止事件冒泡误关外层弹窗。
 */
export function DateInput({
  id,
  value,
  placeholder,
  readOnly = false,
  disabled = false,
  allowPartialMonth = false,
  onChange,
}: {
  id: string;
  value: string;
  placeholder?: string;
  readOnly?: boolean;
  disabled?: boolean;
  allowPartialMonth?: boolean;
  onChange: (next: string) => void;
}) {
  const t = useT();
  const language = useLanguage();
  const popoverId = useId();
  const [open, setOpen] = useState(false);
  const [viewMonth, setViewMonth] = useState<CalendarMonth>(() => parseMonthForValue(value));
  const [position, setPosition] = useState<{ top: number; left: number } | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);

  const locked = readOnly || disabled;
  const today = todayLocalDate();
  const selectedDay = /^\d{4}-\d{2}-\d{2}$/.test(value.trim()) ? value.trim() : '';
  const firstWeekday = new Date(viewMonth.year, viewMonth.month, 1).getDay();
  const daysInMonth = new Date(viewMonth.year, viewMonth.month + 1, 0).getDate();
  const monthLabel = language === 'zh'
    ? `${viewMonth.year} 年 ${viewMonth.month + 1} 月`
    : `${EN_MONTHS[viewMonth.month]} ${viewMonth.year}`;
  const weekdays = language === 'zh' ? ZH_WEEKDAYS : EN_WEEKDAYS;

  useEffect(() => {
    if (open && locked) setOpen(false);
  }, [locked, open]);

  useLayoutEffect(() => {
    if (!open) return;
    function updatePosition() {
      const anchorEl = rootRef.current;
      const popEl = popoverRef.current;
      if (!anchorEl || !popEl) return;
      const rect = anchorEl.getBoundingClientRect();
      if (!rect.width && !rect.height) {
        setPosition({ top: 0, left: 0 });
        return;
      }
      const popRect = popEl.getBoundingClientRect();
      const width = popRect.width || FALLBACK_WIDTH;
      const height = popRect.height || FALLBACK_HEIGHT;
      const fitsBelow = rect.bottom + CALENDAR_GAP + height <= window.innerHeight - CALENDAR_MARGIN;
      const fitsAbove = rect.top - CALENDAR_GAP - height >= CALENDAR_MARGIN;
      const placeAbove = !fitsBelow && (fitsAbove || rect.top > window.innerHeight - rect.bottom);
      const rawTop = placeAbove ? rect.top - CALENDAR_GAP - height : rect.bottom + CALENDAR_GAP;
      const maxTop = Math.max(CALENDAR_MARGIN, window.innerHeight - height - CALENDAR_MARGIN);
      const top = placeAbove
        ? Math.max(CALENDAR_MARGIN, Math.min(rawTop, maxTop))
        : Math.min(rawTop, maxTop);
      const maxLeft = Math.max(CALENDAR_MARGIN, window.innerWidth - width - CALENDAR_MARGIN);
      const left = Math.max(CALENDAR_MARGIN, Math.min(rect.left, maxLeft));
      setPosition({ top, left });
    }
    updatePosition();
    window.addEventListener('resize', updatePosition);
    window.addEventListener('scroll', updatePosition, true);
    return () => {
      window.removeEventListener('resize', updatePosition);
      window.removeEventListener('scroll', updatePosition, true);
    };
  }, [open, viewMonth]);

  useEffect(() => {
    if (!open) return;
    function onPointerDown(event: PointerEvent) {
      const target = event.target as Node | null;
      if (!target) return;
      if (rootRef.current?.contains(target) || popoverRef.current?.contains(target)) return;
      setOpen(false);
    }
    function onKeyDown(event: KeyboardEvent) {
      if (event.key !== 'Escape' || event.isComposing) return;
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      triggerRef.current?.focus({ preventScroll: true });
    }
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('keydown', onKeyDown, true);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('keydown', onKeyDown, true);
    };
  }, [open]);

  function openPicker() {
    if (locked) return;
    setViewMonth(parseMonthForValue(value));
    setPosition(null);
    setOpen(true);
  }

  function pick(next: string) {
    onChange(next);
    setOpen(false);
    triggerRef.current?.focus({ preventScroll: true });
  }

  const popover = (
    <SurfacePresence>
      {open && (
        <div
          key={popoverId}
          id={popoverId}
          ref={popoverRef}
          className="date-popover"
          role="dialog"
          aria-label={t('Choose date')}
          style={{
            top: position?.top ?? 0,
            left: position?.left ?? 0,
            visibility: position ? 'visible' : 'hidden',
          }}
          onClick={event => event.stopPropagation()}
          onPointerDown={event => event.stopPropagation()}
        >
          <div className="date-popover-head">
            <button
              type="button"
              className="date-popover-nav"
              aria-label={t('Previous year')}
              onClick={() => setViewMonth(cur => shiftYear(cur, -1))}
            >
              <DoubleChevronLeft />
            </button>
            <button
              type="button"
              className="date-popover-nav"
              aria-label={t('Previous month')}
              onClick={() => setViewMonth(cur => shiftMonth(cur, -1))}
            >
              <ChevronLeftIcon size={15} />
            </button>
            <span className="date-popover-month" aria-live="polite">{monthLabel}</span>
            <button
              type="button"
              className="date-popover-nav"
              aria-label={t('Next month')}
              onClick={() => setViewMonth(cur => shiftMonth(cur, 1))}
            >
              <ChevronRightIcon size={15} />
            </button>
            <button
              type="button"
              className="date-popover-nav"
              aria-label={t('Next year')}
              onClick={() => setViewMonth(cur => shiftYear(cur, 1))}
            >
              <DoubleChevronRight />
            </button>
          </div>
          <div className="date-popover-weekdays" aria-hidden="true">
            {weekdays.map(day => <span key={day}>{day}</span>)}
          </div>
          <div className="date-popover-grid">
            {Array.from({ length: firstWeekday }, (_, idx) => (
              <span key={`blank-${idx}`} className="date-popover-blank" aria-hidden="true" />
            ))}
            {Array.from({ length: daysInMonth }, (_, idx) => {
              const day = idx + 1;
              const dateStr = formatDate(viewMonth.year, viewMonth.month, day);
              const isToday = dateStr === today;
              const isSelected = dateStr === selectedDay;
              return (
                <button
                  key={dateStr}
                  type="button"
                  className={`date-popover-day${isToday ? ' is-today' : ''}${isSelected ? ' is-selected' : ''}`}
                  data-date={dateStr}
                  aria-current={isToday ? 'date' : undefined}
                  aria-pressed={isSelected}
                  onClick={() => pick(dateStr)}
                >
                  {day}
                </button>
              );
            })}
          </div>
          <div className="date-popover-footer">
            <div className="date-popover-quick">
              <button type="button" className="date-popover-action" onClick={() => pick(today)}>
                {t('Today')}
              </button>
              {allowPartialMonth && (
                <button
                  type="button"
                  className="date-popover-action"
                  onClick={() => pick(formatYearMonth(viewMonth.year, viewMonth.month))}
                >
                  {t('Use month')}
                </button>
              )}
            </div>
            <button
              type="button"
              className="date-popover-action date-popover-clear"
              disabled={!value.trim()}
              onClick={() => pick('')}
            >
              {t('Clear')}
            </button>
          </div>
        </div>
      )}
    </SurfacePresence>
  );

  return (
    <div ref={rootRef} className="date-input-field">
      <input
        id={id}
        type="text"
        value={value}
        placeholder={placeholder}
        readOnly={readOnly}
        disabled={disabled}
        onChange={event => onChange(event.target.value)}
      />
      <button
        ref={triggerRef}
        type="button"
        className="date-input-trigger"
        aria-label={t('Choose date')}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? popoverId : undefined}
        disabled={locked}
        onClick={() => {
          if (open) setOpen(false);
          else openPicker();
        }}
      >
        <CalendarIcon size={15} />
      </button>
      {typeof document !== 'undefined' ? createPortal(popover, document.body) : popover}
    </div>
  );
}
