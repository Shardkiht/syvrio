import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type FocusEvent, type KeyboardEvent, type RefObject } from 'react';
import { useT } from '../../shared/i18n';
import './message-rail.css';

/** 列表行只取开头一段，够认出是哪条消息即可。 */
const PREVIEW_LENGTH = 120;
/** 收起时每根横条占的高度；展开时横条并入浮窗列表的行尾。 */
const COLLAPSED_GAP = 14;
const MIN_RAIL = 56;
/** 收起状态放不下全部横条时，按这个最小间距抽稀。 */
const MIN_SPACING = 10;
/** 浮窗最大高度（与 message-rail.css 的 max-height 保持一致），刻度条不超过它才能被完整盖住。 */
const PANEL_MAX_VIEWPORT = 0.44;
const PANEL_MAX_REM = 17;
/** 刚触碰到刻度条时稍等片刻再展开，避免指针无意扫过右侧边缘就弹出浮窗。 */
const OPEN_DELAY = 220;
/** 指针从刻度条移到浮窗要跨过一段间隙，稍等一下再关，避免中途消失。 */
const CLOSE_DELAY = 160;
/** 收起：与展开同长，播完再卸载浮窗。 */
const CLOSE_MS = 440;
/** 刻度条上横条的高度：平移时按中心对齐到行尾横条。 */
const TICK_HEIGHT = 3;
/** 刻度条与浮窗整体在可读区内垂直居中后再往下挪一点，避开视觉上偏高的位置。 */
const RAIL_OFFSET_Y = 12;

/** idle 收起；open 刻度条平移到浮窗行尾、浮窗同步淡入；closing 刻度条平移回原位、浮窗淡出。 */
type Phase = 'idle' | 'open' | 'closing';

type Item = { id: string; top: number; bottom: number; preview: string };
type Rail = { step: number; items: Item[] };
type Range = [number, number];

/** 从消息数组取结构指纹：流式增量只改动助手正文，用户消息的身份与长度不变时不必重测刻度条。 */
function revisionSignature(revision: unknown): string {
  if (!Array.isArray(revision)) return typeof revision === 'string' ? revision : '';
  return revision.map((entry) => {
    const item = entry as { role?: string; id?: string; content?: string; text?: string } | null;
    if (!item || typeof item !== 'object') return 'x';
    if (item.role && item.role !== 'user') return `a:${item.id ?? ''}`;
    return `u:${item.id ?? ''}:${String(item.content ?? item.text ?? '').length}`;
  }).join('|');
}

/** 当前视口覆盖到的消息下标区间；刻度条与浮窗据此标出正在读的那几条。 */
function visibleRange(list: HTMLElement, items: Item[]): Range {
  const top = list.scrollTop;
  const bottom = top + list.clientHeight;
  let first = -1;
  let last = -1;
  for (let index = 0; index < items.length; index += 1) {
    const item = items[index];
    if (item.bottom <= top || item.top >= bottom) continue;
    if (first < 0) first = index;
    last = index;
  }
  return [first, last];
}

/**
 * 对话区右侧的消息导航：侧边中间一段等距排列的小横条，每条用户消息一根。
 * 鼠标移上去弹出可滚动的消息浮窗，点击横条或浮窗里的某一行即可精准定位到那条消息。
 */
export function MessageRail({ listRef, contentRef, revision, measureRef, onJump }: {
  listRef: RefObject<HTMLDivElement | null>;
  contentRef: RefObject<HTMLDivElement | null>;
  /** 消息数组引用：内容变化时重新测量。 */
  revision: unknown;
  /** 列表尺寸变化时由外层调用，重新测量。 */
  measureRef: { current: (() => void) | null };
  onJump: (messageId: string) => void;
}) {
  const t = useT();
  const [rail, setRail] = useState<Rail | null>(null);
  const [range, setRange] = useState<Range>([-1, -1]);
  const [phase, setPhase] = useState<Phase>('idle');
  const [hovered, setHovered] = useState<number | null>(null);
  const pointer = useRef<{ x: number; y: number } | null>(null);
  const items = useRef<Item[]>([]);
  const thread = useRef<HTMLElement | null>(null);
  const rangeFrame = useRef<number | null>(null);
  const openTimer = useRef<number | null>(null);
  const closeTimer = useRef<number | null>(null);
  const unmountTimer = useRef<number | null>(null);
  const phaseRef = useRef<Phase>(phase);
  phaseRef.current = phase;
  const panelAnim = useRef<Animation | null>(null);
  const ignoreScroll = useRef(false);
  const ignoreScrollFrame = useRef<number | null>(null);
  const moved = useRef(false);
  const suppressFocusOpen = useRef(false);
  const ticks = useRef<(HTMLButtonElement | null)[]>([]);
  const rows = useRef<(HTMLButtonElement | null)[]>([]);
  const bars = useRef<(HTMLSpanElement | null)[]>([]);
  const trackRef = useRef<HTMLDivElement | null>(null);
  const panelRef = useRef<HTMLDivElement | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const rangeRef = useRef<Range>(range);
  rangeRef.current = range;
  /** 每根横条在刻度条上的原位（相对刻度条容器），平移与回位都以它为基准。 */
  const bases = useRef<({ right: number; top: number } | null)[]>([]);

  const measure = useCallback(() => {
    const list = listRef.current;
    const content = contentRef.current;
    const host = list?.parentElement;
    if (!list || !content || !host) return;
    const rows = content.querySelectorAll<HTMLElement>('.turn.user[data-message-id]');
    if (list.scrollHeight <= list.clientHeight + 1 || rows.length === 0) {
      items.current = [];
      setRail(null);
      setRange([-1, -1]);
      setPhase('idle');
      setHovered(null);
      return;
    }
    const hostRect = host.getBoundingClientRect();
    const listRect = list.getBoundingClientRect();
    const paddingTop = parseFloat(getComputedStyle(list).paddingTop) || 0;
    // 输入卡片会盖住列表底部，可读区只算真正看得见的那一段。
    const composer = host.querySelector<HTMLElement>(':scope > .composer');
    const readableTop = listRect.top + paddingTop;
    const readableBottom = Math.min(listRect.top + list.clientHeight, composer?.getBoundingClientRect().top ?? Infinity);
    const available = Math.max(0, readableBottom - readableTop);
    // 刻度条只占侧边中间一段并垂直居中，且不超过浮窗的最大高度：
    // 展开时落在浮窗可见范围之外的横条会留在原位，必须能被浮窗整个盖住。
    const panelMax = Math.min(window.innerHeight * PANEL_MAX_VIEWPORT, PANEL_MAX_REM * 16);
    const height = Math.min(available * 0.5, panelMax, Math.max(MIN_RAIL, rows.length * COLLAPSED_GAP));
    host.style.setProperty('--rail-top', `${readableTop - hostRect.top + (available - height) / 2 + RAIL_OFFSET_Y}px`);
    host.style.setProperty('--rail-height', `${height}px`);
    thread.current = host;

    // 一次布局读遍历全部用户消息：位置换算到列表的滚动坐标系，用于判断哪些在视口内。
    const base = listRect.top - list.scrollTop;
    const next: Item[] = Array.from(rows, row => {
      const rect = row.getBoundingClientRect();
      return {
        id: row.dataset.messageId ?? '',
        top: rect.top - base,
        bottom: rect.bottom - base,
        preview: (row.querySelector('.bubble') ?? row).textContent?.trim().slice(0, PREVIEW_LENGTH) ?? '',
      };
    });
    items.current = next;
    // 收起状态放不下全部横条时按步长抽稀；展开后每条消息在浮窗里各有一根。
    const slots = Math.max(1, Math.floor(height / MIN_SPACING));
    const step = Math.max(1, Math.ceil(next.length / slots));
    setRail({ step, items: next });
    setRange(visibleRange(list, next));
  }, [contentRef, listRef]);

  const revisionKey = useMemo(() => revisionSignature(revision), [revision]);
  // 测量放在被动副作用里：刻度条排在列表之前，布局副作用运行时列表的 ref 可能还没挂上。
  // 只在消息结构指纹变化时重测；流式改助手正文不改变用户消息位置，跳过全量布局读取。
  useEffect(() => { measure(); }, [measure, revisionKey]);

  useEffect(() => {
    measureRef.current = measure;
    return () => { measureRef.current = null; };
  }, [measure, measureRef]);

  useEffect(() => {
    const list = listRef.current;
    if (!list) return;
    // 滚动只重算视口区间，刻度位置不变，不必重新读取全部行的布局。
    const scheduleRange = () => {
      if (rangeFrame.current !== null) return;
      rangeFrame.current = requestAnimationFrame(() => {
        rangeFrame.current = null;
        const current = listRef.current;
        if (current) setRange(visibleRange(current, items.current));
      });
    };
    list.addEventListener('scroll', scheduleRange, { passive: true });
    return () => {
      list.removeEventListener('scroll', scheduleRange);
      if (rangeFrame.current !== null) cancelAnimationFrame(rangeFrame.current);
      rangeFrame.current = null;
    };
  }, [listRef]);

  useEffect(() => () => {
    if (openTimer.current !== null) window.clearTimeout(openTimer.current);
    if (closeTimer.current !== null) window.clearTimeout(closeTimer.current);
    if (unmountTimer.current !== null) window.clearTimeout(unmountTimer.current);
    if (ignoreScrollFrame.current !== null) cancelAnimationFrame(ignoreScrollFrame.current);
    ignoreScrollFrame.current = null;
    ignoreScroll.current = false;
    panelAnim.current?.cancel();
    panelAnim.current = null;
    thread.current?.style.removeProperty('--rail-top');
    thread.current?.style.removeProperty('--rail-height');
  }, []);

  const show = (immediate = false) => {
    if (openTimer.current !== null) window.clearTimeout(openTimer.current);
    if (closeTimer.current !== null) window.clearTimeout(closeTimer.current);
    if (unmountTimer.current !== null) window.clearTimeout(unmountTimer.current);
    openTimer.current = null;
    closeTimer.current = null;
    unmountTimer.current = null;
    if (immediate || phaseRef.current !== 'idle') {
      setPhase(current => (current === 'idle' || current === 'closing' ? 'open' : current));
      return;
    }
    openTimer.current = window.setTimeout(() => {
      openTimer.current = null;
      setPhase(current => (current === 'idle' || current === 'closing' ? 'open' : current));
    }, OPEN_DELAY);
  };
  const hide = () => {
    if (openTimer.current !== null) window.clearTimeout(openTimer.current);
    if (closeTimer.current !== null) window.clearTimeout(closeTimer.current);
    if (unmountTimer.current !== null) window.clearTimeout(unmountTimer.current);
    openTimer.current = null;
    unmountTimer.current = null;
    closeTimer.current = window.setTimeout(() => {
      closeTimer.current = null;
      setPhase(current => (current === 'idle' ? current : 'closing'));
      unmountTimer.current = window.setTimeout(() => {
        unmountTimer.current = null;
        setPhase('idle');
        setHovered(null);
      }, CLOSE_MS);
    }, CLOSE_DELAY);
  };

  const captureBases = useCallback((track: HTMLDivElement, listItems: Item[]) => {
    const trackRect = track.getBoundingClientRect();
    bases.current = listItems.map((_, index) => {
      const tick = ticks.current[index];
      if (!tick) return null;
      const rect = tick.getBoundingClientRect();
      return { right: rect.right - trackRect.right, top: rect.top - trackRect.top };
    });
  }, []);

  /**
   * 把每根横条平移到浮窗里对应消息的行尾位置。横条只做平移：没有淡出也没有闪现，
   * 超出浮窗可见范围的部分由刻度条容器的裁剪框切掉（与浮窗自身的滚动裁剪一致）。
   * animate 为 false 时不带过渡，用于跟随浮窗滚动。
   * 浮窗展开时会缩放，这里按最终尺寸还原目标位置，横条才不会跟着缩放中的行尾偏移。
   */
  const syncTicks = useCallback((animate: boolean) => {
    const track = trackRef.current;
    const panel = panelRef.current;
    if (!track || !panel || !rail) return;
    const trackRect = track.getBoundingClientRect();
    const scaled = panel.getBoundingClientRect();
    const factor = panel.offsetWidth && scaled.width ? scaled.width / panel.offsetWidth : 1;
    const originX = getComputedStyle(panel).direction === 'rtl' ? scaled.left : scaled.right;
    const originY = scaled.top + scaled.height / 2;
    const unscaled = (rect: DOMRect) => ({
      left: originX + (rect.left - originX) / factor,
      right: originX + (rect.right - originX) / factor,
      top: originY + (rect.top - originY) / factor,
      bottom: originY + (rect.bottom - originY) / factor,
    });
    const scrollBox = scrollRef.current;
    const panelClip = unscaled(scaled);
    const scrollRect = scrollBox ? unscaled(scrollBox.getBoundingClientRect()) : panelClip;
    const insetY = scrollBox ? scrollBox.clientTop : 0;
    const contentTop = scrollRect.top + insetY;
    const contentBottom = scrollRect.bottom - insetY;
    // 外层裁剪框对齐浮窗外框，保证最上/最下的刻度条在起始位置就在框内、不会先被裁掉再出现；
    // 落在滚动可视内容区外的横条则通过 opacity 平滑淡出。
    const left = panelClip.left - trackRect.left;
    const top = panelClip.top - trackRect.top;
    const right = panelClip.right - trackRect.left;
    const bottom = panelClip.bottom - trackRect.top;
    track.style.clipPath = `polygon(${left}px ${top}px, ${right}px ${top}px, ${right}px ${bottom}px, ${left}px ${bottom}px)`;
    for (const tick of ticks.current) if (tick && !animate) tick.style.transition = 'none';
    rail.items.forEach((_, index) => {
      const tick = ticks.current[index];
      const bar = bars.current[index];
      const base = bases.current[index];
      if (!tick || !bar || !base) return;
      const to = unscaled(bar.getBoundingClientRect());
      const center = (to.top + to.bottom) / 2;
      const dx = to.right - (trackRect.right + base.right);
      const dy = center - (trackRect.top + base.top + TICK_HEIGHT / 2);
      const inView = center >= contentTop && center <= contentBottom;
      tick.style.transform = `translate(${dx}px, ${dy}px)`;
      tick.style.opacity = inView ? '' : '0';
    });
    if (animate) return;
    requestAnimationFrame(() => {
      for (const tick of ticks.current) if (tick) tick.style.transition = '';
    });
  }, [rail]);

  const centerActiveRow = useCallback(() => {
    const scrollBox = scrollRef.current;
    const [first, last] = rangeRef.current;
    if (!scrollBox || first < 0 || scrollBox.scrollHeight <= scrollBox.clientHeight) return;
    const activeIndex = Math.floor((first + Math.max(first, last)) / 2);
    const activeRow = rows.current[activeIndex];
    if (!activeRow) return;
    const targetTop = activeRow.offsetTop - (scrollBox.clientHeight - activeRow.offsetHeight) / 2;
    const nextTop = Math.max(0, Math.min(targetTop, scrollBox.scrollHeight - scrollBox.clientHeight));
    const before = scrollBox.scrollTop;
    if (Math.abs(before - nextTop) > 0.5) {
      scrollBox.scrollTop = nextTop;
      if (scrollBox.scrollTop !== before) {
        // 展开前自动定位滚动条会异步触发一次 scroll 事件，忽略这次程序滚动，避免 onScroll 里的 syncTicks(false) 把入场过渡瞬间打断成瞬移；
        // 若浏览器未派发 scroll（或测试环境无自动事件），下一帧自动清零避免吞掉用户首次滚动。
        ignoreScroll.current = true;
        if (ignoreScrollFrame.current !== null) cancelAnimationFrame(ignoreScrollFrame.current);
        ignoreScrollFrame.current = requestAnimationFrame(() => {
          ignoreScrollFrame.current = null;
          ignoreScroll.current = false;
        });
      }
    }
  }, []);

  // 展开：刻度条只做平移，落到浮窗里对应消息的行尾位置；浮窗同步淡入并缓慢放大。
  useLayoutEffect(() => {
    if (phase !== 'open') { moved.current = false; return; }
    const track = trackRef.current;
    const panel = panelRef.current;
    if (!track || !panel) return;
    if (moved.current) {
      // 浮窗已展开期间若列表增删或尺寸重排，重新采集横条原位并瞬时对齐到行尾。
      for (const tick of ticks.current) {
        if (!tick) continue;
        tick.style.transition = 'none';
        tick.style.transform = '';
        tick.style.opacity = '';
      }
      track.style.clipPath = '';
      captureBases(track, rail?.items ?? []);
      syncTicks(false);
      return;
    }
    moved.current = true;
    const reduce = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const resuming = ticks.current.some(tick => tick?.style.transform);
    if (reduce) {
      for (const tick of ticks.current) {
        if (!tick) continue;
        tick.style.transition = 'none';
        tick.style.transform = '';
        tick.style.opacity = '';
      }
      track.style.clipPath = '';
      centerActiveRow();
      captureBases(track, rail?.items ?? []);
      syncTicks(false);
      return;
    }
    if (!resuming) {
      // 起始态：横条原本就已经以空闲态绘制在屏幕上且保留 transition，
      // 不要把 tick.style.transition 设为 none（否则同帧 rAF 会导致横条直接瞬移），
      // 直接采集原位并写入目标位移，即可与浮窗同步平滑过渡。
      panelAnim.current?.cancel();
      panelAnim.current = null;
      for (const tick of ticks.current) {
        if (!tick) continue;
        tick.style.transition = '';
        tick.style.transform = '';
        tick.style.opacity = '';
      }
      track.style.clipPath = '';
      centerActiveRow();
      captureBases(track, rail?.items ?? []);
      if (typeof panel.animate === 'function') {
        const rtl = getComputedStyle(panel).direction === 'rtl';
        const closedClip = rtl
          ? 'inset(-24px 92% -24px -24px round var(--radius-lg))'
          : 'inset(-24px -24px -24px 92% round var(--radius-lg))';
        panelAnim.current = panel.animate(
          [
            { opacity: 0, clipPath: closedClip },
            { opacity: 1, clipPath: 'inset(-24px -24px -24px -24px round var(--radius-lg))' },
          ],
          { duration: 420, easing: 'cubic-bezier(.38, 0, .2, 1)', fill: 'backwards' },
        );
      }
      syncTicks(true);
      return;
    }
    // 收起途中又被碰到：从当前位移继续平移回行尾，不先跳回原位。
    for (const tick of ticks.current) if (tick) tick.style.transition = '';
    syncTicks(true);
  }, [phase, rail, syncTicks, captureBases, centerActiveRow]);

  // 收起：与展开严格互逆——浮窗缩回并淡出，横条平移回刻度条原位；回位完成后才撤掉裁剪框。
  useLayoutEffect(() => {
    if (phase !== 'closing' && phase !== 'idle') return;
    if (ignoreScrollFrame.current !== null) cancelAnimationFrame(ignoreScrollFrame.current);
    ignoreScrollFrame.current = null;
    ignoreScroll.current = false;
    panelAnim.current?.cancel();
    panelAnim.current = null;
    for (const tick of ticks.current) {
      if (!tick) continue;
      tick.style.transition = '';
      tick.style.transform = '';
      tick.style.opacity = '';
    }
    if (phase === 'idle' && trackRef.current) trackRef.current.style.clipPath = '';
  }, [phase]);
  /** 浮窗滚动时指针没动、浏览器不会再派发进入事件，这里按指针位置重新认一次当前行。 */
  const syncHover = () => {
    const point = pointer.current;
    if (!point) return;
    const row = document.elementFromPoint(point.x, point.y)?.closest<HTMLElement>('.message-rail-row');
    setHovered(row ? Number(row.dataset.index) : null);
  };

  if (!rail) return null;
  const all = rail.items.map((item, index) => ({ item, index }));
  // 被抽稀的横条始终不显示；位置交给 flex 等距排布，间距上下一致。
  const shown = all.filter(({ index }) => index % rail.step === 0);
  const focusIndex = range[0] < 0 ? 0 : Math.min(rail.items.length - 1, Math.ceil(range[0] / rail.step) * rail.step);
  const isActive = (index: number) => range[0] >= 0 && index >= range[0] && index <= range[1];
  const total = rail.items.length;

  function onKeyDown(event: KeyboardEvent<HTMLElement>) {
    if (event.key === 'Escape') {
      if (openTimer.current !== null) window.clearTimeout(openTimer.current);
      if (closeTimer.current !== null) window.clearTimeout(closeTimer.current);
      if (unmountTimer.current !== null) window.clearTimeout(unmountTimer.current);
      openTimer.current = null;
      closeTimer.current = null;
      unmountTimer.current = null;
      const target = event.target as HTMLElement;
      if (target.classList.contains('message-rail-row') && shown.length > 0) {
        const index = Number(target.dataset.index);
        const fallback = shown.reduce((best, entry) => (
          Math.abs(entry.index - index) < Math.abs(best.index - index) ? entry : best
        ), shown[0]);
        suppressFocusOpen.current = true;
        ticks.current[fallback.index]?.focus();
        suppressFocusOpen.current = false;
      }
      setPhase('idle');
      setHovered(null);
      return;
    }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    const target = event.target as HTMLElement;
    event.preventDefault();
    if (target.classList.contains('message-rail-row')) {
      // 浮窗里按消息顺序上下移动。
      const current = Number(target.dataset.index);
      const next = event.key === 'ArrowDown' ? Math.min(total - 1, current + 1)
        : event.key === 'ArrowUp' ? Math.max(0, current - 1)
          : event.key === 'Home' ? 0 : total - 1;
      rows.current[next]?.focus();
      return;
    }
    if (!target.classList.contains('message-rail-tick')) return;
    const position = Math.max(0, shown.findIndex(({ index }) => index === Number(target.dataset.index)));
    const next = event.key === 'ArrowDown' ? Math.min(shown.length - 1, position + 1)
      : event.key === 'ArrowUp' ? Math.max(0, position - 1)
        : event.key === 'Home' ? 0 : shown.length - 1;
    ticks.current[shown[next].index]?.focus();
  }

  return (
    <nav
      className="message-rail"
      aria-label={t('Message navigation')}
      data-phase={phase}
      onPointerEnter={() => show(false)}
      onPointerLeave={hide}
      onPointerMove={event => { pointer.current = { x: event.clientX, y: event.clientY }; }}
      onFocus={() => { if (!suppressFocusOpen.current) show(true); }}
      onBlur={(event: FocusEvent<HTMLElement>) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) hide();
      }}
      onKeyDown={onKeyDown}
    >
      <div className="message-rail-track" ref={trackRef}>
        {all.map(({ item, index }) => (
          <button
            key={item.id}
            type="button"
            className="message-rail-tick"
            ref={node => { ticks.current[index] = node; }}
            data-thin={index % rail.step !== 0 ? '' : undefined}
            data-index={index}
            data-active={isActive(index) ? '' : undefined}
            data-hover={hovered === index ? '' : undefined}
            aria-current={isActive(index) ? 'true' : undefined}
            aria-label={t('Message {index} of {total}: {preview}', {
              index: index + 1,
              total: rail.items.length,
              preview: item.preview,
            })}
            tabIndex={index === focusIndex ? 0 : -1}
            onPointerEnter={() => setHovered(index)}
            onPointerLeave={() => setHovered(current => current === index ? null : current)}
            onClick={() => onJump(item.id)}
          />
        ))}
      </div>
      {phase !== 'idle' && (
        <div className="message-rail-panel" role="group" aria-label={t('Messages in this conversation')} ref={panelRef}>
          {/* 内层才是滚动容器：外层用 overflow: hidden 把滚动条裁在圆角之内。 */}
          <div className="message-rail-panel-scroll" ref={scrollRef} onScroll={() => {
            if (ignoreScroll.current) {
              ignoreScroll.current = false;
              if (ignoreScrollFrame.current !== null) {
                cancelAnimationFrame(ignoreScrollFrame.current);
                ignoreScrollFrame.current = null;
              }
              return;
            }
            syncHover();
            syncTicks(false);
          }}>
            {rail.items.map((item, index) => (
              <button
                key={item.id}
                type="button"
                className="message-rail-row"
                ref={node => { rows.current[index] = node; }}
                data-index={index}
                data-active={isActive(index) ? '' : undefined}
                data-hover={hovered === index ? '' : undefined}
                aria-current={isActive(index) ? 'true' : undefined}
                aria-label={t('Message {index} of {total}', { index: index + 1, total: rail.items.length })}
                onPointerEnter={() => setHovered(index)}
                onPointerLeave={() => setHovered(current => current === index ? null : current)}
                onFocus={() => setHovered(index)}
                onClick={() => onJump(item.id)}
              >
                <span className="message-rail-row-text">{item.preview}</span>
                {/* 行尾只留一个占位槽：横条由刻度条自己平移过来，行里不再重复画一根。 */}
                <span className="message-rail-row-slot" aria-hidden="true" ref={node => { bars.current[index] = node; }} />
              </button>
            ))}
          </div>
        </div>
      )}
    </nav>
  );
}
