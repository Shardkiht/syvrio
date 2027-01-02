import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api } from '../../api/client';
import { describeError, describeMessage } from '../../shared/errors';
import { tNow, useLanguage, useT } from '../../shared/i18n';
import { CalendarIcon, CheckIcon, ChevronDownIcon, ChevronLeftIcon, ChevronRightIcon } from '../../shared/Icons';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { PanelCloseButton, PanelRefreshButton } from '../../shared/PanelButtons';
import { SurfacePresence } from '../../shared/SurfacePresence';
import { formatLocalTimestamp } from '../../shared/time';
import { usePageHidden } from '../../shared/usePageHidden';
import type { BackgroundStatus, DreamJobStatus, MaintenanceJob } from '../../types';
import { CommandDialog, moveOption } from './CommandUI';
import './background.css';

const POLL_MS = 3000;

const INTERVAL_PRESETS: ReadonlyArray<{ hours: number; label: string }> = [
  { hours: 24, label: 'Every day' },
  { hours: 168, label: 'Every week' },
  { hours: 720, label: 'Every month' },
];

type IntervalUnit = 'days' | 'weeks' | 'months';

const INTERVAL_UNITS: ReadonlyArray<{ unit: IntervalUnit; hours: number; max: number; label: string }> = [
  { unit: 'days', hours: 24, max: 3650, label: 'days' },
  { unit: 'weeks', hours: 168, max: 520, label: 'weeks' },
  { unit: 'months', hours: 720, max: 120, label: 'months' },
];

type TFunc = (text: string, params?: Record<string, string | number>) => string;

function decomposeInterval(hours: number): { amount: number; unit: IntervalUnit } {
  if (!Number.isFinite(hours) || hours < 24) return { amount: 1, unit: 'days' };
  if (hours >= 720 && hours % 720 === 0) return { amount: hours / 720, unit: 'months' };
  if (hours >= 168 && hours % 168 === 0) return { amount: hours / 168, unit: 'weeks' };
  return { amount: Math.max(1, Math.round(hours / 24)), unit: 'days' };
}

function formatIntervalLabel(hours: number, t: TFunc): string {
  const preset = INTERVAL_PRESETS.find(item => item.hours === hours);
  if (preset) return t(preset.label);
  if (hours >= 720 && hours % 720 === 0) {
    const months = hours / 720;
    return months === 1 ? t('Every month') : t('Every {months} months', { months });
  }
  if (hours >= 168 && hours % 168 === 0) {
    const weeks = hours / 168;
    return weeks === 1 ? t('Every week') : t('Every {weeks} weeks', { weeks });
  }
  if (hours >= 24 && hours % 24 === 0) {
    const days = hours / 24;
    return days === 1 ? t('Every day') : t('Every {days} days', { days });
  }
  return t('Every {hours}h', { hours });
}

function intervalOptions(current: number | undefined, t: TFunc): ReadonlyArray<{ hours: number; label: string }> {
  const base = INTERVAL_PRESETS.map(item => ({ hours: item.hours, label: t(item.label) }));
  if (!current || !Number.isFinite(current) || current <= 0) return base;
  if (INTERVAL_PRESETS.some(item => item.hours === current)) return base;
  return [...base, { hours: current, label: formatIntervalLabel(current, t) }]
    .sort((a, b) => a.hours - b.hours);
}

function formatLocalDate(seconds?: number | null): string {
  if (!seconds || !Number.isFinite(seconds)) return '';
  const date = new Date(seconds * 1000);
  if (Number.isNaN(date.getTime())) return '';
  const y = String(date.getFullYear()).padStart(4, '0');
  const m = String(date.getMonth() + 1).padStart(2, '0');
  const d = String(date.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function todayLocalDate(): string {
  const now = new Date();
  const y = String(now.getFullYear()).padStart(4, '0');
  const m = String(now.getMonth() + 1).padStart(2, '0');
  const d = String(now.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function parseLocalDateToUnix(raw: string): number | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(raw);
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (year < 2000 || year > 2099 || month < 1 || month > 12 || day < 1 || day > 31) return null;
  const date = new Date(year, month - 1, day, 0, 0, 0, 0);
  if (date.getFullYear() !== year || date.getMonth() !== month - 1 || date.getDate() !== day) return null;
  return Math.floor(date.getTime() / 1000);
}

type CalendarMonth = { year: number; month: number };

const EN_MONTHS: ReadonlyArray<string> = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December',
];
const ZH_WEEKDAYS: ReadonlyArray<string> = ['日', '一', '二', '三', '四', '五', '六'];
const EN_WEEKDAYS: ReadonlyArray<string> = ['Su', 'Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa'];
const CALENDAR_GAP = 6;
const CALENDAR_MARGIN = 12;
const CALENDAR_FALLBACK_WIDTH = 280;
const CALENDAR_FALLBACK_HEIGHT = 340;

function calendarDate(year: number, month: number, day: number): string {
  return `${String(year).padStart(4, '0')}-${String(month + 1).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
}

function monthForDate(value: string): CalendarMonth {
  const match = /^(\d{4})-(\d{2})-\d{2}$/.exec(value);
  if (match) {
    const year = Number(match[1]);
    const month = Number(match[2]) - 1;
    if (year >= 2000 && month >= 0 && month < 12) return { year, month };
  }
  const now = new Date();
  return { year: now.getFullYear(), month: now.getMonth() };
}

function shiftMonth(view: CalendarMonth, delta: number): CalendarMonth {
  const date = new Date(view.year, view.month + delta, 1);
  return { year: date.getFullYear(), month: date.getMonth() };
}

function IntervalPicker({
  id,
  label,
  value,
  disabled,
  onChange,
}: {
  id: string;
  label: string;
  value: number;
  disabled: boolean;
  onChange: (hours: number) => void;
}) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const initialCustom = decomposeInterval(value);
  const [customAmount, setCustomAmount] = useState(String(initialCustom.amount));
  const [customUnit, setCustomUnit] = useState<IntervalUnit>(initialCustom.unit);
  const [confirming, setConfirming] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const options = intervalOptions(value, t);
  const currentLabel = formatIntervalLabel(value, t);
  const unitMeta = INTERVAL_UNITS.find(item => item.unit === customUnit) ?? INTERVAL_UNITS[0];
  const parsedAmount = Number(customAmount);
  const validCustom = Number.isInteger(parsedAmount) && parsedAmount >= 1 && parsedAmount <= unitMeta.max;
  const pendingLabel = validCustom ? formatIntervalLabel(parsedAmount * unitMeta.hours, t) : '';

  useEffect(() => {
    if (!open) return;
    const next = decomposeInterval(value);
    setCustomAmount(String(next.amount));
    setCustomUnit(next.unit);
    setConfirming(false);
  }, [open, value]);

  useLayoutEffect(() => {
    if (open) menu.current?.querySelector<HTMLButtonElement>('[aria-checked="true"]')?.focus();
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const dismiss = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('pointerdown', dismiss);
    return () => document.removeEventListener('pointerdown', dismiss);
  }, [open]);

  useEffect(() => {
    if (disabled && open) setOpen(false);
  }, [disabled, open]);

  function close() {
    setConfirming(false);
    setOpen(false);
    trigger.current?.focus();
  }

  function applyCustom() {
    if (!validCustom) return;
    setConfirming(true);
  }

  function confirmCustom() {
    if (!validCustom) return;
    const hours = parsedAmount * unitMeta.hours;
    setConfirming(false);
    onChange(hours);
    close();
  }

  return (
    <div
      ref={root}
      className="bg-interval-picker"
      onBlur={event => {
        if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setOpen(false);
      }}
    >
      <button
        ref={trigger}
        type="button"
        className="bg-interval-trigger"
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        disabled={disabled}
        onClick={() => setOpen(current => !current)}
        onKeyDown={event => {
          if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            event.preventDefault();
            setOpen(true);
          }
        }}
      >
        <span>{currentLabel}</span>
        <ChevronDownIcon size={14} />
      </button>
      <SurfacePresence>
        {open && (
          <div
            key={id}
            id={id}
            ref={menu}
            className="model-type-menu bg-interval-menu"
            role="menu"
            aria-label={label}
            onKeyDown={event => {
              if (event.key === 'Escape') {
                event.preventDefault();
                event.stopPropagation();
                close();
                return;
              }
              const target = event.target as HTMLElement | null;
              if (target?.closest('.bg-interval-custom')) return;
              const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]'));
              if (event.key === 'Home' || event.key === 'End') {
                event.preventDefault();
                items[event.key === 'Home' ? 0 : items.length - 1]?.focus();
              } else {
                moveOption(event, items);
              }
            }}
          >
            {options.map(opt => (
              <button
                key={opt.hours}
                type="button"
                role="menuitemradio"
                tabIndex={-1}
                aria-checked={opt.hours === value}
                onClick={() => { onChange(opt.hours); close(); }}
              >
                <span>{opt.label}</span>
                {opt.hours === value && <CheckIcon size={15} />}
              </button>
            ))}
            <div className="bg-interval-divider" role="separator" />
            <div className="bg-interval-custom">
              <span className="bg-interval-custom-label">{t('Custom')}</span>
              <div className="bg-interval-custom-units" role="radiogroup" aria-label={t('Interval unit')}>
                {INTERVAL_UNITS.map(item => (
                  <button
                    key={item.unit}
                    type="button"
                    role="radio"
                    aria-checked={customUnit === item.unit}
                    className={`bg-interval-unit-btn${customUnit === item.unit ? ' is-active' : ''}`}
                    onClick={() => { setConfirming(false); setCustomUnit(item.unit); }}
                  >
                    {t(item.label)}
                  </button>
                ))}
              </div>
              <div className="bg-interval-custom-row">
                <input
                  type="number"
                  className="bg-interval-custom-input"
                  min={1}
                  max={unitMeta.max}
                  step={1}
                  inputMode="numeric"
                  aria-label={t('Interval value')}
                  value={customAmount}
                  onChange={event => { setConfirming(false); setCustomAmount(event.target.value); }}
                  onKeyDown={event => {
                    if (event.key === 'Enter') {
                      event.preventDefault();
                      applyCustom();
                    }
                  }}
                />
                <span className="confirm-anchor">
                  <button
                    type="button"
                    className="bg-interval-custom-apply"
                    disabled={!validCustom}
                    aria-expanded={confirming}
                    onClick={applyCustom}
                  >
                    {t('Apply')}
                  </button>
                  <ConfirmPopover
                    open={confirming && validCustom}
                    onDismiss={() => setConfirming(false)}
                    placement="bottom"
                    align="end"
                    ariaLabel={t('Set interval to {label}?', { label: pendingLabel })}
                    testId="bg-interval-apply-confirm"
                  >
                    <p>{t('Set interval to {label}?', { label: pendingLabel })}</p>
                    <div className="confirm-popover-actions">
                      <button type="button" autoFocus onClick={() => setConfirming(false)}>{t('Cancel')}</button>
                      <button type="button" className="is-primary" onClick={confirmCustom}>{t('Confirm')}</button>
                    </div>
                  </ConfirmPopover>
                </span>
              </div>
            </div>
          </div>
        )}
      </SurfacePresence>
    </div>
  );
}

function NextDatePicker({
  id,
  label,
  nextAt,
  disabled,
  busy = false,
  onChange,
}: {
  id: string;
  label: string;
  nextAt?: number | null;
  disabled: boolean;
  busy?: boolean;
  onChange: (nextAt: number) => void;
}) {
  const t = useT();
  const language = useLanguage();
  const savedDate = formatLocalDate(nextAt);
  const minDate = todayLocalDate();
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(savedDate);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [viewMonth, setViewMonth] = useState<CalendarMonth>(() => monthForDate(savedDate >= minDate ? savedDate : minDate));
  const [position, setPosition] = useState<{ top: number; left: number } | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const popover = useRef<HTMLDivElement>(null);
  const popoverId = `${id}-calendar`;
  const viewKey = `${String(viewMonth.year).padStart(4, '0')}-${String(viewMonth.month + 1).padStart(2, '0')}`;
  const canGoPrevious = viewKey > minDate.slice(0, 7);
  const firstWeekday = new Date(viewMonth.year, viewMonth.month, 1).getDay();
  const daysInMonth = new Date(viewMonth.year, viewMonth.month + 1, 0).getDate();
  const monthLabel = language === 'zh'
    ? `${viewMonth.year} 年 ${viewMonth.month + 1} 月`
    : `${EN_MONTHS[viewMonth.month]} ${viewMonth.year}`;
  const weekdays = language === 'zh' ? ZH_WEEKDAYS : EN_WEEKDAYS;
  const draftUnix = parseLocalDateToUnix(draft);
  const saveDisabled = !draft || draft < minDate || draft === savedDate || draftUnix === null || disabled || busy;

  useEffect(() => {
    setDraft(savedDate);
    setConfirmOpen(false);
  }, [savedDate]);

  useEffect(() => {
    if (open && (disabled || busy)) {
      setOpen(false);
      setConfirmOpen(false);
    }
  }, [busy, disabled, open]);

  useLayoutEffect(() => {
    if (!open) return;
    function updatePosition() {
      const triggerEl = trigger.current;
      const popoverEl = popover.current;
      if (!triggerEl || !popoverEl) return;
      const rect = triggerEl.getBoundingClientRect();
      // 用布局尺寸测量弹层：入场 scale(.98) 或过渡期间 getBoundingClientRect 会偏小。
      const width = popoverEl.offsetWidth || CALENDAR_FALLBACK_WIDTH;
      const height = popoverEl.offsetHeight || CALENDAR_FALLBACK_HEIGHT;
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

  useLayoutEffect(() => {
    if (!open) return;
    const target = popover.current?.querySelector<HTMLButtonElement>(
      '.bg-date-day.is-selected:not(:disabled), .bg-date-day.is-today:not(:disabled), .bg-date-day:not(:disabled)',
    );
    target?.focus({ preventScroll: true });
  }, [open]);

  useEffect(() => {
    if (!open) return;
    function handlePointerDown(event: PointerEvent) {
      const target = event.target as Node | null;
      if (!target) return;
      if (root.current?.contains(target) || popover.current?.contains(target)) return;
      setConfirmOpen(false);
      setOpen(false);
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key !== 'Escape' || event.isComposing) return;
      event.preventDefault();
      event.stopPropagation();
      if (confirmOpen) {
        if (!busy) setConfirmOpen(false);
        return;
      }
      setConfirmOpen(false);
      setOpen(false);
      trigger.current?.focus({ preventScroll: true });
    }
    document.addEventListener('pointerdown', handlePointerDown, true);
    document.addEventListener('keydown', handleKeyDown, true);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown, true);
      document.removeEventListener('keydown', handleKeyDown, true);
    };
  }, [busy, confirmOpen, open]);

  function openPicker() {
    if (disabled || busy) return;
    const baseDate = savedDate && savedDate >= minDate ? savedDate : minDate;
    setDraft(savedDate);
    setViewMonth(monthForDate(baseDate));
    setConfirmOpen(false);
    setPosition(null);
    setOpen(true);
  }

  function closePicker(restoreFocus = false) {
    setConfirmOpen(false);
    setDraft(savedDate);
    setOpen(false);
    if (restoreFocus) trigger.current?.focus({ preventScroll: true });
  }

  function selectDate(date: string) {
    setDraft(date);
    setConfirmOpen(false);
  }

  function confirmDate() {
    const unix = parseLocalDateToUnix(draft);
    if (saveDisabled || unix === null) return;
    onChange(unix);
    setConfirmOpen(false);
    setOpen(false);
    trigger.current?.focus({ preventScroll: true });
  }

  return (
    <div ref={root} className="bg-next-date">
      <label htmlFor={id}>{t('Next start')}</label>
      <button
        ref={trigger}
        id={id}
        type="button"
        className="bg-date-trigger"
        aria-label={label}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? popoverId : undefined}
        disabled={disabled || busy}
        onClick={() => {
          if (open) closePicker(true);
          else openPicker();
        }}
      >
        <span>{savedDate || '—'}</span>
        <CalendarIcon size={15} />
      </button>
      <SurfacePresence>
        {open && (
          <div
            key={popoverId}
            id={popoverId}
            ref={popover}
            className="bg-date-popover"
            role="dialog"
            aria-label={t('Choose date')}
            style={{
              top: position?.top ?? 0,
              left: position?.left ?? 0,
              visibility: position ? 'visible' : 'hidden',
            }}
          >
            <div className="bg-date-head">
              <button
                type="button"
                className="bg-date-nav"
                aria-label={t('Previous month')}
                disabled={!canGoPrevious}
                onClick={() => setViewMonth(current => shiftMonth(current, -1))}
              >
                <ChevronLeftIcon size={16} />
              </button>
              <span className="bg-date-month" aria-live="polite">{monthLabel}</span>
              <button
                type="button"
                className="bg-date-nav"
                aria-label={t('Next month')}
                onClick={() => setViewMonth(current => shiftMonth(current, 1))}
              >
                <ChevronRightIcon size={16} />
              </button>
            </div>
            <div className="bg-date-weekdays" aria-hidden="true">
              {weekdays.map(day => <span key={day}>{day}</span>)}
            </div>
            <div className="bg-date-grid">
              {Array.from({ length: firstWeekday }, (_, index) => (
                <span key={`blank-${index}`} className="bg-date-blank" aria-hidden="true" />
              ))}
              {Array.from({ length: daysInMonth }, (_, index) => {
                const day = index + 1;
                const date = calendarDate(viewMonth.year, viewMonth.month, day);
                const isToday = date === minDate;
                const isSelected = date === draft;
                return (
                  <button
                    key={date}
                    type="button"
                    className={`bg-date-day${isToday ? ' is-today' : ''}${isSelected ? ' is-selected' : ''}`}
                    data-date={date}
                    aria-current={isToday ? 'date' : undefined}
                    aria-pressed={isSelected}
                    disabled={date < minDate}
                    onClick={() => selectDate(date)}
                  >
                    {day}
                  </button>
                );
              })}
            </div>
            <div className="bg-date-footer">
              <span className="bg-date-preview">{draft || '—'}</span>
              <div className="bg-date-actions">
                <button type="button" className="bg-date-cancel" onClick={() => closePicker(true)}>
                  {t('Cancel')}
                </button>
                <span className="confirm-anchor">
                  <button
                    type="button"
                    className="bg-date-save"
                    disabled={saveDisabled}
                    aria-expanded={confirmOpen}
                    onClick={() => setConfirmOpen(current => !current)}
                  >
                    {t('Save')}
                  </button>
                  <ConfirmPopover
                    open={confirmOpen}
                    onDismiss={() => setConfirmOpen(false)}
                    busy={busy}
                    placement="bottom"
                    align="end"
                  >
                    <p>{t('Set next start date to {date}?', { date: draft })}</p>
                    <div className="confirm-popover-actions">
                      <button type="button" disabled={busy} onClick={() => setConfirmOpen(false)}>
                        {t('Cancel')}
                      </button>
                      <button
                        type="button"
                        className="is-primary"
                        autoFocus
                        disabled={busy || saveDisabled}
                        onClick={confirmDate}
                      >
                        {t('Confirm')}
                      </button>
                    </div>
                  </ConfirmPopover>
                </span>
              </div>
            </div>
          </div>
        )}
      </SurfacePresence>
    </div>
  );
}

const ERROR_TEXT: Record<string, string> = {
  DreamOutputTruncated: 'The model reached its output limit.',
  ValidationError: 'The last model response failed validation.',
  TimeoutError: 'The last attempt timed out.',
  RateLimitError: 'The provider rate-limited the last request.',
};

function formatUnix(seconds?: number | null): string | null {
  if (!seconds || !Number.isFinite(seconds)) return null;
  return formatLocalTimestamp(new Date(seconds * 1000).toISOString());
}

function dreamProgress(job: DreamJobStatus, t: TFunc) {
  const active = job.state === 'running' || job.state === 'queued';
  const completed = job.state === 'completed';
  const visible = active || completed || job.state === 'paused' || job.state === 'failed';
  if (!visible) return { visible: false, percent: 0, indeterminate: false, profileDone: false, inferencesDone: false, summary: '' };
  const total = job.items_total ?? 0;
  const done = Math.min(job.items_done ?? 0, total);
  const percent = completed ? 100 : total > 0 ? Math.min(99, Math.round((done / total) * 100)) : 0;
  const indeterminate = active && total === 0;
  const profileDone = completed || job.phase === 'hypotheses';
  const inferencesDone = completed;
  const parts: string[] = [];
  if (total > 0) parts.push(t('{done} / {total} items', { done: completed ? total : done, total }));
  if (job.requests) parts.push(job.requests === 1 ? t('1 request') : t('{count} requests', { count: job.requests }));
  if (job.proposed) parts.push(job.proposed === 1 ? t('1 proposal') : t('{count} proposals', { count: job.proposed }));
  return { visible: true, percent, indeterminate, profileDone, inferencesDone, summary: parts.join(' · ') };
}

function dreamDescription(job: DreamJobStatus, t: TFunc): string {
  if (job.pause_reason === 'budget_disabled') return t('Paused because dream.default_budget is 0.');
  if (job.pause_reason === 'budget_exhausted') return t('Used its request budget for this burst. Will auto-resume or run manually.');
  if (job.pause_reason === 'output_limit') return t('The model reached its output limit. Retry to continue this batch.');
  const reason = (job.error && ERROR_TEXT[job.error] ? t(ERROR_TEXT[job.error]) : null)
    || (job.error ? t('Last error: {error}.', { error: job.error }) : t('The last attempt failed.'));
  const retry = job.state === 'queued' && (job.retry_at || job.failures || job.error);
  if (job.state === 'failed') {
    return job.failures && job.failures > 1
      ? t('Stopped after {count} failed attempts. {reason}', { count: job.failures, reason })
      : t('Stopped. {reason}', { reason });
  }
  if (retry) {
    const next = job.retry_at && job.retry_at * 1000 > Date.now() ? formatUnix(job.retry_at) : null;
    return next ? t('{reason} Next retry at {next}.', { reason, next }) : t('{reason} A retry is pending.', { reason });
  }
  if (job.state === 'running') return t('Updating your profile and suggesting inferences.');
  if (job.state === 'queued') return t('Queued to run in the background.');
  if (job.state === 'completed') return t('The last run finished.');
  if (job.state === 'paused') return t('Dream is paused.');
  return t('Ready to summarize your profile and suggest inferences.');
}

function maintenanceProgress(job: MaintenanceJob) {
  if (job.state !== 'queued' && job.state !== 'failed') {
    return { visible: false, percent: 0, indeterminate: false };
  }
  const through = job.through ?? 0;
  const start = job.start_cursor ?? 0;
  const span = through - start;
  if (span <= 0) return { visible: job.state === 'queued', percent: 0, indeterminate: true };
  const done = Math.max(0, Math.min(span, job.cursor - start));
  return { visible: true, percent: Math.round((done / span) * 100), indeterminate: false };
}

function maintenanceDescription(job: MaintenanceJob, t: TFunc): string {
  if (job.state === 'queued') {
    return job.through != null
      ? t('Checking memories · Audit {cursor} / {through}', { cursor: job.cursor, through: job.through })
      : t('Checking memories…');
  }
  if (job.state === 'failed') {
    const reason = (job.error && ERROR_TEXT[job.error] ? t(ERROR_TEXT[job.error]) : null)
      || (job.error ? t('Check failed ({error}).', { error: job.error }) : t('The last check failed.'));
    const retry = job.next_at && job.next_at * 1000 > Date.now() ? formatUnix(job.next_at) : null;
    return retry ? t('{reason} Next retry at {next}.', { reason, next: retry }) : t('{reason} A retry is pending.', { reason });
  }
  if (job.state === 'completed') {
    return job.checked === 0 ? t('No new memories to check since the last run.') : t('The last check finished.');
  }
  return t('Ready to scan saved memories for duplicates and conflicts.');
}

function badgeTone(state: string): 'running' | 'attention' | 'done' | 'idle' {
  if (state === 'running' || state === 'queued') return 'running';
  if (state === 'failed' || state === 'paused') return 'attention';
  if (state === 'completed') return 'done';
  return 'idle';
}

export function BackgroundPanel({
  onClose,
  onChanged,
}: {
  onClose: () => void;
  onChanged?: () => void;
}) {
  const t = useT();
  const [status, setStatus] = useState<BackgroundStatus | null>(null);
  const [opError, setOpError] = useState('');
  const [pollError, setPollError] = useState('');
  const [refreshing, setRefreshing] = useState(false);
  const mounted = useRef(true);
  const loadSeq = useRef(0);
  const [busy, setBusy] = useState<'dream' | 'maintenance' | 'distillation' | null>(null);
  const [savingTask, setSavingTask] = useState<'dream' | 'maintenance' | 'distillation' | null>(null);
  const [confirmDream, setConfirmDream] = useState(false);
  const hidden = usePageHidden();

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const load = useCallback(async (signal?: AbortSignal) => {
    const seq = ++loadSeq.current;
    try {
      const next = await api.backgroundStatus(signal);
      if (signal?.aborted || seq !== loadSeq.current || !mounted.current) return;
      setStatus(prev => (prev && JSON.stringify(prev) === JSON.stringify(next) ? prev : next));
      setPollError('');
    } catch (cause) {
      if (!signal?.aborted && seq === loadSeq.current && mounted.current) setPollError(describeError(cause));
    }
  }, []);

  const handleRefresh = useCallback(async () => {
    if (refreshing) return;
    setRefreshing(true);
    try {
      await load();
      onChanged?.();
    } finally {
      if (mounted.current) setRefreshing(false);
    }
  }, [load, onChanged, refreshing]);

  const anyActive = Boolean(
    status && (
      status.dream.state === 'running' || status.dream.state === 'queued'
      || status.maintenance.state === 'queued'
      || status.distillation.state === 'running' || status.distillation.state === 'queued'
    ),
  );

  useEffect(() => {
    if (hidden) return;
    const ctl = new AbortController();
    void load(ctl.signal);
    return () => ctl.abort();
  }, [hidden, load]);

  useEffect(() => {
    if (hidden || !anyActive) return;
    const ctl = new AbortController();
    let inFlight = false;
    const timer = window.setInterval(() => {
      if (inFlight) return;
      inFlight = true;
      void load(ctl.signal).finally(() => { inFlight = false; });
    }, POLL_MS);
    return () => { ctl.abort(); window.clearInterval(timer); };
  }, [anyActive, hidden, load]);

  async function updateSchedule(
    task: 'dream' | 'maintenance' | 'distillation',
    patch: { enabled?: boolean; interval_hours?: number; next_at?: number },
  ) {
    if (savingTask !== null) return;
    // 写操作开始和成功时都推进序号，丢弃早于最新写操作的过期状态读取。
    loadSeq.current += 1;
    setSavingTask(task);
    setOpError('');
    try {
      const next = await api.updateBackgroundSchedule(task, patch);
      loadSeq.current += 1;
      if (!mounted.current) return;
      setStatus(next);
      onChanged?.();
    } catch (cause) {
      if (mounted.current) setOpError(describeError(cause));
    } finally {
      if (mounted.current) setSavingTask(null);
    }
  }

  async function runDream() {
    if (busy) return;
    setBusy('dream');
    setOpError('');
    try {
      const result = await api.runCommand({ line: '/dream run', session_id: null, confirmed: true });
      if (result.status !== 'ok') {
        setOpError(describeMessage(result.message, result.code, result.params) || tNow('Unknown error'));
      } else {
        setConfirmDream(false);
        await load();
        onChanged?.();
      }
    } catch (cause) {
      setOpError(describeError(cause));
    } finally {
      setBusy(null);
    }
  }

  async function runMaintenance() {
    if (busy) return;
    setBusy('maintenance');
    setOpError('');
    try {
      await api.runMaintenance();
      await load();
      onChanged?.();
    } catch (cause) {
      setOpError(describeError(cause));
    } finally {
      setBusy(null);
    }
  }

  async function retryDistillation() {
    if (busy) return;
    setBusy('distillation');
    setOpError('');
    try {
      await api.retryDistillation();
      await load();
      onChanged?.();
    } catch (cause) {
      setOpError(describeError(cause));
    } finally {
      setBusy(null);
    }
  }

  const dream = status?.dream;
  const dreamHasStats = Boolean(dream && (
    (dream.requests != null && dream.requests > 0)
    || (dream.remaining_requests != null && dream.state !== 'idle' && dream.state !== 'completed')
    || (dream.proposed != null && dream.proposed > 0)
    || (dream.failures ?? 0) > 0
  ));
  const dreamProg = dream ? dreamProgress(dream, t) : null;
  const dreamQueuedRetry = Boolean(dream?.state === 'queued' && (dream.retry_at || dream.failures || dream.error));
  const dreamActive = Boolean(dream && (dream.state === 'running' || (dream.state === 'queued' && !dreamQueuedRetry)));
  const dreamActionLabel = busy === 'dream' ? t('Starting…')
    : dreamActive ? t('Running…')
    : dream?.state === 'paused' ? t('Resume Dream')
    : (dream?.state === 'failed' || dreamQueuedRetry) ? t('Retry now') : t('Run Dream');

  const maint = status?.maintenance;
  const maintProg = maint ? maintenanceProgress(maint) : null;
  const maintActionLabel = busy === 'maintenance' ? t('Starting…')
    : maint?.state === 'queued' ? t('Checking…')
    : maint?.state === 'failed' ? t('Retry now') : t('Run check');

  const dist = status?.distillation;
  const distDesc = !dist ? ''
    : dist.state === 'running'
      ? t('Extracting facts from recent chats ({count} in queue).', { count: dist.queued })
      : dist.state === 'failed'
        ? (dist.error && dist.next_retry_at
          ? t('{count} session(s) failed extraction ({error}). Next retry at {next}.', { count: dist.failed, error: dist.error, next: formatUnix(dist.next_retry_at) ?? '' })
          : dist.error
            ? t('{count} session(s) failed extraction ({error}).', { count: dist.failed, error: dist.error })
            : dist.next_retry_at
              ? t('{count} session(s) failed extraction. Next retry at {next}.', { count: dist.failed, next: formatUnix(dist.next_retry_at) ?? '' })
              : t('{count} session(s) failed extraction.', { count: dist.failed }))
        : dist.queued > 0
          ? t('{count} session(s) queued for fact extraction.', { count: dist.queued })
          : t('All recent chats have been distilled.');

  return (
    <CommandDialog title={t('Background tasks')} className="command-panel background-panel" overlayClass="fixed-panel-overlay" onClose={onClose}>
      <header className="bg-panel-head">
        <div>
          <h2 className="confirm-title">{t('Background tasks')}</h2>
          <p className="bg-panel-sub">{t('Monitor automatic memory jobs and retry interrupted runs.')}</p>
        </div>
        <div className="bg-panel-head-actions">
          <PanelRefreshButton
            className="bg-refresh"
            refreshing={refreshing}
            aria-label={t('Refresh background tasks')}
            onClick={() => { void handleRefresh(); }}
          />
          <PanelCloseButton aria-label={t('Close background tasks')} onClick={onClose} />
        </div>
      </header>

      {(opError || pollError) && <p className="bg-error" role="alert">{opError || pollError}</p>}
      {!status && !opError && !pollError && <p className="bg-loading" role="status">{t('Loading background tasks…')}</p>}

      {status && dream && maint && dist && (
        <div className="bg-cards">
          {/* 1. Dream */}
          <section className="bg-card" data-testid="bg-card-dream">
            <div className="bg-card-head">
              <div className="bg-card-title">
                <h3>{t('Dream')}</h3>
                <span className={`bg-badge is-${badgeTone(dream.state)}`}>{t(dream.state)}</span>
              </div>
              <div className="bg-card-actions">
                {!dreamActive && (
                  <span className="confirm-anchor">
                    <button type="button" className={dream.state === 'failed' || dreamQueuedRetry ? 'is-primary' : undefined}
                      disabled={!dream.can_run || busy !== null}
                      aria-expanded={confirmDream}
                      onClick={() => setConfirmDream(open => !open)}>
                      {dreamActionLabel}
                    </button>
                    <ConfirmPopover
                      open={confirmDream}
                      onDismiss={() => setConfirmDream(false)}
                      busy={busy === 'dream'}
                      placement="bottom"
                      align="end"
                      ariaLabel={t('Confirm {action}', { action: dreamActionLabel })}
                    >
                      <p>{t('Start or resume Dream in the background?')}</p>
                      <div className="confirm-popover-actions">
                        <button type="button" disabled={busy !== null} onClick={() => setConfirmDream(false)}>{t('Cancel')}</button>
                        <button type="button" className="is-primary" autoFocus disabled={busy !== null} onClick={() => void runDream()}>
                          {busy === 'dream' ? t('Starting…') : t('Confirm')}
                        </button>
                      </div>
                    </ConfirmPopover>
                  </span>
                )}
                <button
                  type="button"
                  role="switch"
                  className="bg-switch"
                  aria-checked={dream.enabled}
                  aria-label={t('Automatic Dream')}
                  disabled={savingTask !== null}
                  onClick={() => void updateSchedule('dream', { enabled: !dream.enabled })}
                >
                  <span className="bg-switch-track" aria-hidden="true"><span className="bg-switch-thumb" /></span>
                </button>
              </div>
            </div>
            <p className="bg-card-desc" data-tone={dream.state === 'failed' ? 'danger' : undefined}>
              {dreamDescription(dream, t)}
            </p>
            {dreamProg?.visible && (
              <div className="bg-progress">
                <div className="bg-steps" aria-hidden="true">
                  <span className="bg-step" data-done={dreamProg.profileDone || undefined}>
                    {dreamProg.profileDone ? <CheckIcon size={12} /> : <span className="bg-step-num">1</span>}
                    {t('Profile')}
                  </span>
                  <span className="bg-step-sep">→</span>
                  <span className="bg-step" data-done={dreamProg.inferencesDone || undefined}>
                    {dreamProg.inferencesDone ? <CheckIcon size={12} /> : <span className="bg-step-num">2</span>}
                    {t('Inferences')}
                  </span>
                  <span className="bg-progress-right">
                    {dreamProg.summary && <span className="bg-progress-meta">{dreamProg.summary}</span>}
                    {!dreamProg.indeterminate && <span className="bg-pct">{dreamProg.percent}%</span>}
                  </span>
                </div>
                <div className="bg-bar" role="progressbar" aria-label={t('Dream progress')}
                  aria-valuemin={0} aria-valuemax={100}
                  aria-valuenow={dreamProg.indeterminate ? undefined : dreamProg.percent}>
                  <span className={dreamProg.indeterminate ? 'bg-bar-fill is-indeterminate' : 'bg-bar-fill'}
                    style={dreamProg.indeterminate ? undefined : { width: `${dreamProg.percent}%` }} />
                </div>
              </div>
            )}
            <div className="bg-schedule">
              <div className="bg-interval">
                <span>{t('Interval')}</span>
                <IntervalPicker
                  id="bg-dream-interval-menu"
                  label={t('Dream interval')}
                  value={dream.interval_hours ?? 168}
                  disabled={savingTask !== null || !dream.enabled}
                  onChange={hours => void updateSchedule('dream', { interval_hours: hours })}
                />
              </div>
              <NextDatePicker
                id="bg-dream-next-date"
                label={t('Dream next start date')}
                nextAt={dream.next_at}
                disabled={savingTask !== null || !dream.enabled}
                busy={savingTask === 'dream'}
                onChange={nextAt => void updateSchedule('dream', { next_at: nextAt })}
              />
              {savingTask === 'dream' && <span className="bg-saving" role="status">{t('Saving…')}</span>}
            </div>
            {dreamHasStats && (
              <dl className="bg-stats">
                {dream.requests != null && dream.requests > 0 && <div><dt>{t('Requests')}</dt><dd>{dream.requests}</dd></div>}
                {dream.remaining_requests != null && dream.state !== 'idle' && dream.state !== 'completed' && (
                  <div><dt>{t('Budget left')}</dt><dd>{dream.remaining_requests}</dd></div>
                )}
                {dream.proposed != null && dream.proposed > 0 && <div><dt>{t('Proposed')}</dt><dd>{dream.proposed}</dd></div>}
                {(dream.failures ?? 0) > 0 && <div><dt>{t('Failures')}</dt><dd>{dream.failures}</dd></div>}
              </dl>
            )}
          </section>

          {/* 2. Maintenance */}
          <section className="bg-card" data-testid="bg-card-maintenance">
            <div className="bg-card-head">
              <div className="bg-card-title">
                <h3>{t('Maintenance')}</h3>
                <span className={`bg-badge is-${badgeTone(maint.state)}`}>
                  {t(maint.state === 'queued' ? 'running' : maint.state)}
                </span>
              </div>
              <div className="bg-card-actions">
                <button
                  type="button"
                  className={maint.state === 'failed' ? 'is-primary' : undefined}
                  disabled={busy !== null || maint.state === 'queued'}
                  onClick={() => void runMaintenance()}
                >
                  {maintActionLabel}
                </button>
                <button
                  type="button"
                  role="switch"
                  className="bg-switch"
                  aria-checked={maint.enabled !== false}
                  aria-label={t('Automatic Maintenance')}
                  disabled={savingTask !== null}
                  onClick={() => void updateSchedule('maintenance', { enabled: maint.enabled === false })}
                >
                  <span className="bg-switch-track" aria-hidden="true"><span className="bg-switch-thumb" /></span>
                </button>
              </div>
            </div>
            <p className="bg-card-desc" data-tone={maint.state === 'failed' ? 'danger' : undefined}>
              {maintenanceDescription(maint, t)}
            </p>
            {maintProg?.visible && (
              <div className="bg-progress">
                <div className="bg-bar-row">
                  <div className="bg-bar" role="progressbar" aria-label={t('Maintenance progress')}
                    aria-valuemin={0} aria-valuemax={100}
                    aria-valuenow={maintProg.indeterminate ? undefined : maintProg.percent}>
                    <span className={maintProg.indeterminate ? 'bg-bar-fill is-indeterminate' : 'bg-bar-fill'}
                      style={maintProg.indeterminate ? undefined : { width: `${maintProg.percent}%` }} />
                  </div>
                  {!maintProg.indeterminate && <span className="bg-pct">{maintProg.percent}%</span>}
                </div>
              </div>
            )}
            <div className="bg-schedule">
              <div className="bg-interval">
                <span>{t('Interval')}</span>
                <IntervalPicker
                  id="bg-maintenance-interval-menu"
                  label={t('Maintenance interval')}
                  value={maint.interval_hours ?? 168}
                  disabled={savingTask !== null || maint.enabled === false}
                  onChange={hours => void updateSchedule('maintenance', { interval_hours: hours })}
                />
              </div>
              <NextDatePicker
                id="bg-maintenance-next-date"
                label={t('Maintenance next start date')}
                nextAt={maint.next_at}
                disabled={savingTask !== null || maint.enabled === false || maint.state === 'queued'}
                busy={savingTask === 'maintenance'}
                onChange={nextAt => void updateSchedule('maintenance', { next_at: nextAt })}
              />
              {savingTask === 'maintenance' && <span className="bg-saving" role="status">{t('Saving…')}</span>}
            </div>
            <dl className="bg-stats">
              <div><dt>{t('Audit')}</dt><dd>{maint.through != null ? `${maint.cursor} / ${maint.through}` : maint.cursor}</dd></div>
              {maint.checked != null && <div><dt>{t('Checked')}</dt><dd>{maint.checked}</dd></div>}
              {maint.suggestions_found != null && <div><dt>{t('Found')}</dt><dd>{maint.suggestions_found}</dd></div>}
              {(maint.failures ?? 0) > 0 && <div><dt>{t('Failures')}</dt><dd>{maint.failures}</dd></div>}
              {formatUnix(maint.started_at) && <div><dt>{t('Started')}</dt><dd>{formatUnix(maint.started_at)}</dd></div>}
              {maint.state === 'completed' && formatUnix(maint.completed_at) && (
                <div><dt>{t('Completed')}</dt><dd>{formatUnix(maint.completed_at)}</dd></div>
              )}
            </dl>
          </section>

          {/* 3. Distillation */}
          <section className="bg-card bg-card--compact" data-testid="bg-card-distillation">
            <div className="bg-card-head">
              <div className="bg-card-title">
                <h3>{t('Distillation')}</h3>
                <span className={`bg-badge is-${badgeTone(dist.state)}`}>{t(dist.state)}</span>
              </div>
              <div className="bg-card-actions">
                {dist.failed > 0 && (
                  <button type="button" className="is-primary" disabled={busy !== null}
                    onClick={() => void retryDistillation()}>
                    {busy === 'distillation' ? t('Retrying…') : t('Retry now')}
                  </button>
                )}
                {savingTask === 'distillation' && <span className="bg-saving" role="status">{t('Saving…')}</span>}
                <button
                  type="button"
                  role="switch"
                  className="bg-switch"
                  aria-checked={dist.enabled !== false}
                  aria-label={t('Automatic Distillation')}
                  disabled={savingTask !== null}
                  onClick={() => void updateSchedule('distillation', { enabled: dist.enabled === false })}
                >
                  <span className="bg-switch-track" aria-hidden="true"><span className="bg-switch-thumb" /></span>
                </button>
              </div>
            </div>
            <p className="bg-card-desc" data-tone={dist.state === 'failed' ? 'danger' : undefined}>
              {distDesc}
            </p>
            <dl className="bg-stats">
              <div><dt>{t('Queued')}</dt><dd>{dist.queued}</dd></div>
              {dist.failed > 0 && <div><dt>{t('Failed')}</dt><dd>{dist.failed}</dd></div>}
              {dist.max_failures > 0 && <div><dt>{t('Max retries')}</dt><dd>{dist.max_failures}</dd></div>}
              {dist.next_retry_at && <div><dt>{t('Next retry')}</dt><dd>{formatUnix(dist.next_retry_at)}</dd></div>}
            </dl>
          </section>
        </div>
      )}
    </CommandDialog>
  );
}
