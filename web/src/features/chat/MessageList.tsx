import { describeError } from '../../shared/errors';
import { memo, useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { ImagePreview, isPreviewImage } from './AttachmentImage';
import { api, attachmentUrl } from '../../api/client';
import { findLastUserMessage, type ChatMessage, type Segment } from './chat';
import { Collapsible } from '../../shared/Collapsible';
import { Markdown, MarkdownBody } from '../../shared/Markdown';
import { splitStreamingText } from '../../shared/markdownBlocks';
import { MessageActions, type MessageActionHandler, type OpenEditor, type RetryTurnHandler } from './MessageActions';
import { MessageRail } from './MessageRail';
import { ArrowUpIcon } from '../../shared/Icons';
import { literalPattern } from '../../shared/Highlight';
import { SurfacePresence } from '../../shared/SurfacePresence';
import { formatMessageTime } from '../../shared/time';
import { EarlierHistory } from './EarlierHistory';
import { Thinking } from './Thinking';

function MessageTime({ at }: { at?: string }) {
  const formatted = formatMessageTime(at);
  if (!formatted) return null;
  return (
    <time className="message-time" dateTime={at} title={formatted.full} data-tooltip-placement="bottom">
      {formatted.label}
    </time>
  );
}

type ToolSegment = Extract<Segment, { kind: 'tool' }>;
type InfoMessage = Extract<ChatMessage, { role: 'info' }>;

function toolState(segment: ToolSegment): string {
  if (!segment.done) return 'Running';
  return segment.ok === false ? 'Failed' : 'Done';
}

function ToolBody({ segment }: { segment: ToolSegment }) {
  const detail = segment.detail;
  const [content, setContent] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!detail) return;
    const controller = new AbortController();
    api.toolResult(detail.sessionId, detail.recordId, detail.archived, controller.signal)
      .then(result => { if (!controller.signal.aborted) setContent(result.content); })
      .catch(cause => { if (!controller.signal.aborted) setError(describeError(cause)); });
    return () => controller.abort();
  }, [detail, attempt]);
  return <>
    {content ?? segment.display}
    {detail && content === null && (error
      ? <div role="alert">{error} <button type="button" onClick={() => { setError(''); setAttempt(value => value + 1); }}>Retry</button></div>
      : <div role="status">Loading full result ({detail.length} characters)…</div>)}
  </>;
}

/** 单次工具调用显示为折叠行，展开后才显示结果。 */
function ToolView({ segment, onToggle }: { segment: ToolSegment; onToggle: () => void }) {
  const state = toolState(segment);
  if (!segment.display) {
    return (
      <div className="fold fold-static" data-testid="tool-event">
        <span className="fold-row">
          <span className="fold-label">{segment.name}</span>
          <span className="fold-meta">{state}</span>
        </span>
      </div>
    );
  }
  return (
    <Collapsible
      label={segment.name}
      meta={state}
      expanded={segment.expanded}
      onToggle={onToggle}
      testId="tool-event"
      bodyTestId="tool-body"
    >
      <ToolBody segment={segment} />
    </Collapsible>
  );
}

/** 连续调用合并为一行，展开后按列表显示。 */
function ToolGroup({
  segments,
  onToggle,
}: {
  segments: ToolSegment[];
  onToggle: (segmentId: string) => void;
}) {
  if (segments.length === 1) {
    return <ToolView segment={segments[0]} onToggle={() => onToggle(segments[0].id)} />;
  }
  // 组的展开状态取自首个成员，切换时同步设置全部成员，避免重新载入后只有部分展开。
  const expanded = segments[0].expanded;
  const running = segments.some((segment) => !segment.done);
  return (
    <Collapsible
      label={`${segments.length} tool calls`}
      meta={running ? 'Running' : 'Done'}
      expanded={expanded}
      onToggle={() => segments.forEach((segment) => onToggle(segment.id))}
      testId="tool-group"
      bodyTestId="tool-group-body"
    >
      {segments.map((segment) => (
        <div className="tool-item" key={segment.id}>
          <div className="tool-item-head">
            <span className="tool-item-name">{segment.name}</span>
            <span className="tool-item-state">{toolState(segment)}</span>
          </div>
          {segment.display && <div className="tool-item-body"><ToolBody segment={segment} /></div>}
        </div>
      ))}
    </Collapsible>
  );
}

const UserRow = memo(function UserRow({ message, sessionId, archived, editor, actionMessageId = null, undoing = false, onMessageAction, onEdit, onRetry }: {
  message: Extract<ChatMessage, { role: 'user' }>;
  sessionId: string | null;
  archived: boolean;
  editor?: ReactNode;
  /** 只有最后一条用户消息带操作条。用基本类型传参，行级 memo 才不会被每次新建的子节点击穿。 */
  actionMessageId?: string | null;
  undoing?: boolean;
  onMessageAction?: MessageActionHandler;
  onEdit?: OpenEditor;
  onRetry?: RetryTurnHandler;
}) {
  const hasActions = Boolean(actionMessageId && sessionId && onMessageAction);
  const showMeta = !editor && (hasActions || Boolean(formatMessageTime(message.at)));
  return (
    <div className="turn user" data-testid="user-message" data-message-id={message.savedId ?? message.id}>
      {editor ?? <div className="bubble">{message.content}</div>}
      {!editor && sessionId && !!message.attachments?.length && (
        <ul className="message-attachments" aria-label="Message attachments">
          {message.attachments.map(file => {
            const messageId = message.savedId || message.id;
            const downloadHref = attachmentUrl(sessionId, messageId, file.id, archived);
            return <li key={file.id}>
              {isPreviewImage(file.media_type) ? (
                <ImagePreview
                  name={file.name}
                  src={attachmentUrl(sessionId, messageId, file.id, archived, true)}
                  downloadHref={downloadHref}
                />
              ) : (
                <a className="message-file-link" download={file.name} href={downloadHref}>
                  {file.name}
                </a>
              )}
            </li>;
          })}
        </ul>
      )}
      {showMeta && (
        <div className="message-meta">
          {hasActions && actionMessageId && sessionId && onMessageAction && (
            <MessageActions key={sessionId + '/' + actionMessageId} sessionId={sessionId}
              messageId={actionMessageId} undoing={undoing} onAction={onMessageAction} onEdit={onEdit} onRetry={onRetry} />
          )}
          <MessageTime at={message.at} />
        </div>
      )}
    </div>
  );
});

/** 压缩后的历史保持折叠，命令输出仍用普通消息行展示。 */
const InfoLine = memo(function InfoLine({ message }: { message: InfoMessage }) {
  const [open, setOpen] = useState(false);
  if (!message.folded) return <div className="info-line">{message.content}</div>;
  return (
    <Collapsible
      label={message.title || 'Summary'}
      expanded={open}
      onToggle={() => setOpen((value) => !value)}
      className="info-fold"
      testId="info-summary"
      bodyTestId="info-summary-body"
    >
      {message.content}
    </Collapsible>
  );
});

const AssistantRow = memo(function AssistantRow({ message, onToggle }: {
  message: Extract<ChatMessage, { role: 'assistant' }>;
  onToggle: (id: string) => void;
}) {
  const showTime = !message.streaming && (message.interrupted || message.segments.some(segment => segment.kind === 'text'));
  return (
    <div className="turn assistant" data-testid="assistant-message" data-message-id={message.id}>
      {renderSegments(message.segments, onToggle)}
      {message.interrupted && <div className="stopped">Stopped</div>}
      {showTime && <MessageTime at={message.at} />}
    </div>
  );
});

const EarlierRows = memo(function EarlierRows({ cursor, sessionId, archived }: {
  cursor: number; sessionId: string; archived: boolean;
}) {
  return <EarlierHistory cursor={cursor} sessionId={sessionId} archived={archived}>
    {(message, toggle) => {
      if (message.role === 'user') return <UserRow key={message.id} message={message} sessionId={sessionId} archived={archived} />;
      if (message.role === 'assistant') return <AssistantRow key={message.id} message={message} onToggle={toggle} />;
      return <InfoLine key={message.id} message={message} />;
    }}
  </EarlierHistory>;
});

function SegmentView({ segment, onToggle }: { segment: Exclude<Segment, ToolSegment>; onToggle: () => void }) {
  if (segment.kind === 'thinking') return <Thinking segment={segment} onToggle={onToggle} />;
  if (segment.kind === 'text') {
    // 长文本在已定稿块边界拆分：前缀 memo 命中不重解析，每批只重解析活跃尾部。
    // 两段平铺在同一个 .markdown 里，CSS 按后代选择器生效，边界间距与普通块一致。
    const parts = splitStreamingText(segment.content);
    return parts ? (
      <div className="markdown">
        <MarkdownBody text={parts[0]} />
        <MarkdownBody text={parts[1]} />
      </div>
    ) : (
      <Markdown text={segment.content} />
    );
  }
  return <div className="event-line">{segment.text}</div>;
}

/** 将连续的工具片段合并为一个折叠组。 */
function renderSegments(segments: Segment[], onToggle: (id: string) => void): ReactNode[] {
  const nodes: ReactNode[] = [];
  let group: ToolSegment[] = [];
  const flush = () => {
    if (!group.length) return;
    nodes.push(<ToolGroup key={`group-${group[0].id}`} segments={group} onToggle={onToggle} />);
    group = [];
  };
  for (const segment of segments) {
    if (segment.kind === 'tool') {
      group.push(segment);
      continue;
    }
    flush();
    nodes.push(
      <SegmentView
        key={segment.id}
        segment={segment}
        onToggle={() => onToggle(segment.id)}
      />,
    );
  }
  flush();
  return nodes;
}

function HistoryLoading() {
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    const timer = window.setTimeout(() => setVisible(true), 200);
    return () => window.clearTimeout(timer);
  }, []);
  return visible ? <p className="history-loading" role="status">Loading conversation…</p> : null;
}

/** 定位目标不在已加载窗口时，最多再翻多少页更早的历史。 */
const MAX_REVEAL_PAGES = 8;
const REVEAL_PAGE_TIMEOUT = 8000;
const LOCATED_HIGHLIGHT = 1600;
const SEARCH_HIGHLIGHT_MS = 3200;
const SEARCH_HIGHLIGHT_NAME = 'search-locate';

type HighlightRegistry = { set(name: string, value: unknown): void; delete(name: string): boolean };
type HighlightCtor = new (...ranges: Range[]) => unknown;

function cssHighlights(): { registry: HighlightRegistry; Ctor: HighlightCtor } | null {
  const css = (globalThis as { CSS?: { highlights?: HighlightRegistry } }).CSS;
  const Ctor = (globalThis as { Highlight?: HighlightCtor }).Highlight;
  if (!css?.highlights || typeof Ctor !== 'function') return null;
  return { registry: css.highlights, Ctor };
}

/** 收集目标消息正文里命中搜索词的文本 Range（跳过按钮与时间戳），用于无 DOM 改动高亮。 */
function collectMatchRanges(row: HTMLElement, query: string): Range[] {
  const base = literalPattern(query);
  if (!base) return [];
  const flags = base.flags.includes('g') ? base.flags : `${base.flags}g`;
  const matcher = new RegExp(base.source, flags);
  const ranges: Range[] = [];
  const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      const parent = node.parentElement;
      if (!parent || parent.closest('button, .message-time, .message-actions')) return NodeFilter.FILTER_REJECT;
      return node.nodeValue ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP;
    },
  });
  let current = walker.nextNode();
  while (current) {
    const text = current.nodeValue ?? '';
    matcher.lastIndex = 0;
    let match = matcher.exec(text);
    while (match) {
      if (match[0].length > 0) {
        const range = document.createRange();
        range.setStart(current, match.index);
        range.setEnd(current, match.index + match[0].length);
        ranges.push(range);
      }
      match = matcher.exec(text);
    }
    current = walker.nextNode();
  }
  return ranges;
}

/** 等待一页更早的历史落地：消息行变多、分页入口消失、加载态解除或超时都算这一页结束。 */
function waitForMoreRows(content: HTMLElement, before: number, signal: AbortSignal, waitForEnable = false): Promise<void> {
  if (signal.aborted) return Promise.resolve();
  return new Promise(resolve => {
    let observer: MutationObserver | null = null;
    let timer = 0;
    const done = () => {
      observer?.disconnect();
      window.clearTimeout(timer);
      signal.removeEventListener('abort', done);
      resolve();
    };
    observer = new MutationObserver(() => {
      const button = content.querySelector<HTMLButtonElement>('.history-page-actions button');
      if (content.querySelectorAll('[data-message-id]').length > before
        || !button
        || (waitForEnable && !button.disabled)
        || content.querySelector('.history-page-actions [role="alert"]')) done();
    });
    observer.observe(content, { childList: true, subtree: true, attributes: true });
    timer = window.setTimeout(done, REVEAL_PAGE_TIMEOUT);
    signal.addEventListener('abort', done);
  });
}

export function MessageList({
  messages,
  sessionId,
  selectionVersion,
  cachedSelection = false,
  sendRevision = 0,
  onToggle,
  onMessageAction,
  onEdit,
  onRetry,
  inlineEditor,
  undoing = false,
  archived = false,
  loading = false,
  outgoing,
  locate = null,
}: {
  messages: ChatMessage[];
  sessionId: string | null;
  selectionVersion?: number;
  cachedSelection?: boolean;
  sendRevision?: number;
  onToggle: (segmentId: string) => void;
  onMessageAction?: MessageActionHandler;
  onEdit?: OpenEditor;
  onRetry?: RetryTurnHandler;
  inlineEditor?: { messageId: string; content: ReactNode };
  undoing?: boolean;
  archived?: boolean;
  loading?: boolean;
  outgoing?: ReactNode[];
  /** 外部请求定位到某条消息：搜索命中点击后带着后端消息 id 进来。 */
  locate?: { sessionId: string; messageId: string; query?: string; nonce: number } | null;
}) {
  const latestUser = findLastUserMessage(messages);
  const ref = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  const [showJump, setShowJump] = useState(false);
  const returnFrame = useRef<number | null>(null);
  const [announcement, setAnnouncement] = useState('');
  const lastTop = useRef(0);
  const previousSession = useRef<string | null | undefined>(undefined);
  // 定位到某条消息后停在这里：内容继续增长也不把读者拉回底部，直到本人滚动或点回底部。
  const locateHold = useRef(false);
  const revealAbort = useRef<AbortController | null>(null);
  const pendingLocate = useRef<{ messageId: string; query?: string } | null>(null);
  const handledLocateNonce = useRef<number | null>(null);
  const locatedTimer = useRef<number | null>(null);
  const locatedRow = useRef<HTMLElement | null>(null);
  const searchHighlightTimer = useRef<number | null>(null);
  const revealing = useRef(false);
  const railMeasure = useRef<(() => void) | null>(null);
  // 切换时只有立即呈现的缓存快照淡入，确认或刷新当前会话不重播。
  const lastShownSelection = useRef(selectionVersion ?? 0);
  const contentReady = !loading || messages.length > 0;

  useLayoutEffect(() => {
    if (!cachedSelection || selectionVersion === undefined || selectionVersion <= lastShownSelection.current) return;
    lastShownSelection.current = selectionVersion;
    const content = contentRef.current;
    const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)');
    if (!content?.animate || !reducedMotion || reducedMotion.matches) return;
    const entrance = content.animate([
      { opacity: 0.82 },
      { opacity: 1 },
    ], { duration: 130, easing: 'ease-out' });
    const stop = () => entrance.cancel();
    reducedMotion.addEventListener?.('change', stop);
    return () => {
      reducedMotion.removeEventListener?.('change', stop);
      stop();
    };
  }, [cachedSelection, selectionVersion]);

  const updateFollow = useCallback((element: HTMLDivElement) => {
    if (returnFrame.current !== null) return;
    const top = element.scrollTop;
    if (locateHold.current) {
      lastTop.current = top;
      return;
    }
    const distance = element.scrollHeight - top - element.clientHeight;
    const nearBottom = distance < 48;
    // 内容增高后才抵达的事件可能仍报告原来的底部位置，只有向上滚动才暂停自动跟随。
    if (nearBottom || top < lastTop.current) following.current = nearBottom;
    lastTop.current = top;
    setShowJump(!following.current && element.clientHeight > 0 && distance > element.clientHeight / 2);
  }, []);

  const followLatest = useCallback((element: HTMLDivElement, sessionChanged = false) => {
    if (sessionChanged) {
      if (returnFrame.current !== null) cancelAnimationFrame(returnFrame.current);
      returnFrame.current = null;
      following.current = true;
      locateHold.current = false;
      setShowJump(false);
    } else {
      if (returnFrame.current !== null) return;
      updateFollow(element);
    }
    const bottom = element.scrollHeight - element.clientHeight;
    if (following.current && (sessionChanged || element.scrollTop < bottom)) {
      // 平滑滚动会发出中间事件，可能落后于流式内容的更新。
      element.scrollTo({ top: element.scrollHeight, behavior: 'instant' });
      lastTop.current = element.scrollTop;
    }
  }, [updateFollow]);

  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    const sessionChanged = previousSession.current !== sessionId;
    previousSession.current = sessionId;
    followLatest(element, sessionChanged);
  }, [followLatest, messages, sessionId]);

  const jumpToBottom = useCallback((button?: HTMLButtonElement) => {
    const list = ref.current;
    if (!list) return;
    if (button) {
      button.dataset.activated = 'true';
      list.focus({ preventScroll: true });
    }
    if (returnFrame.current !== null) cancelAnimationFrame(returnFrame.current);
    const distance = list.scrollHeight - list.clientHeight - list.scrollTop;
    const motion = window.matchMedia?.('(prefers-reduced-motion: no-preference)');
    if (distance <= 1 || !motion?.matches) {
      followLatest(list, true);
      setAnnouncement('At latest message');
      return;
    }

    following.current = false;
    locateHold.current = false;
    setShowJump(false);
    setAnnouncement('Scrolling to latest message');
    const start = performance.now();
    const duration = Math.min(540, 260 + 70 * Math.log1p(distance / Math.max(1, list.clientHeight)));
    let previous = 0;
    const advance = (now: number) => {
      const t = Math.min(1, Math.max(0, (now - start) / duration));
      if (t >= 1 || !motion.matches) {
        returnFrame.current = null;
        followLatest(list, true);
        setAnnouncement('At latest message');
        return;
      }
      // 按缓动进度移动剩余距离，每次都以最新底部为目标。
      const eased = t * t * (3 - 2 * t);
      const remaining = list.scrollHeight - list.clientHeight - list.scrollTop;
      list.scrollTo({ top: list.scrollTop + remaining * (eased - previous) / (1 - previous), behavior: 'instant' });
      previous = eased;
      returnFrame.current = requestAnimationFrame(advance);
    };
    returnFrame.current = requestAnimationFrame(advance);
  }, [followLatest]);

  const lastSend = useRef(sendRevision);
  useLayoutEffect(() => {
    if (lastSend.current === sendRevision) return;
    lastSend.current = sendRevision;
    jumpToBottom();
  }, [sendRevision, jumpToBottom]);

  useLayoutEffect(() => {
    const list = ref.current;
    if (!list) return;
    const interrupt = () => {
      // 本人一旦动手（滚轮、按下、按键），定位后的停驻就让位给常规跟随判定。
      locateHold.current = false;
      if (returnFrame.current === null) return;
      cancelAnimationFrame(returnFrame.current);
      returnFrame.current = null;
      updateFollow(list);
      setAnnouncement('');
    };
    list.addEventListener('wheel', interrupt, { passive: true });
    list.addEventListener('pointerdown', interrupt);
    list.addEventListener('keydown', interrupt);
    return () => {
      if (returnFrame.current !== null) cancelAnimationFrame(returnFrame.current);
      returnFrame.current = null;
      list.removeEventListener('wheel', interrupt);
      list.removeEventListener('pointerdown', interrupt);
      list.removeEventListener('keydown', interrupt);
    };
  }, [followLatest, updateFollow]);

  const clearSearchHighlight = useCallback(() => {
    if (searchHighlightTimer.current !== null) {
      window.clearTimeout(searchHighlightTimer.current);
      searchHighlightTimer.current = null;
    }
    cssHighlights()?.registry.delete(SEARCH_HIGHLIGHT_NAME);
  }, []);

  /** 把某条消息滚到可视区顶部并短暂高亮；找不到返回 false，由调用方继续翻更早的历史。 */
  const locateMessage = useCallback((messageId: string, query?: string): boolean => {
    const list = ref.current;
    if (!list) return false;
    const row = Array.from(list.querySelectorAll<HTMLElement>('[data-message-id]'))
      .find(node => node.dataset.messageId === messageId);
    if (!row) return false;
    if (returnFrame.current !== null) {
      cancelAnimationFrame(returnFrame.current);
      returnFrame.current = null;
    }
    following.current = false;
    locateHold.current = true;
    const paddingTop = parseFloat(getComputedStyle(list).paddingTop) || 0;
    const listRect = list.getBoundingClientRect();
    let offset = row.getBoundingClientRect().top - listRect.top + list.scrollTop - paddingTop;
    clearSearchHighlight();
    if (query) {
      const ranges = collectMatchRanges(row, query);
      if (ranges.length > 0) {
        const firstRect = typeof ranges[0].getBoundingClientRect === 'function'
          ? ranges[0].getBoundingClientRect()
          : null;
        // 长回复里若首个命中位置超出首屏，直接滚到命中段落附近。
        if (firstRect && firstRect.height > 0 && firstRect.top - row.getBoundingClientRect().top > list.clientHeight * 0.6) {
          offset = firstRect.top - listRect.top + list.scrollTop - paddingTop - 24;
        }
        const api = cssHighlights();
        if (api) {
          api.registry.set(SEARCH_HIGHLIGHT_NAME, new api.Ctor(...ranges));
          searchHighlightTimer.current = window.setTimeout(() => {
            searchHighlightTimer.current = null;
            api.registry.delete(SEARCH_HIGHLIGHT_NAME);
          }, SEARCH_HIGHLIGHT_MS);
        }
      }
    }
    const limit = Math.max(0, list.scrollHeight - list.clientHeight);
    // 列表本身是平滑滚动，定位必须显式瞬时到位，否则落点会跟着动画漂。
    list.scrollTo({ top: Math.min(Math.max(0, offset), limit), behavior: 'instant' });
    lastTop.current = list.scrollTop;
    setShowJump(list.clientHeight > 0 && list.scrollHeight - list.scrollTop - list.clientHeight > list.clientHeight / 2);
    if (locatedTimer.current !== null) {
      window.clearTimeout(locatedTimer.current);
      locatedTimer.current = null;
    }
    if (locatedRow.current && locatedRow.current !== row) {
      locatedRow.current.classList.remove('is-located');
    }
    row.classList.remove('is-located');
    void row.offsetWidth;
    row.classList.add('is-located');
    locatedRow.current = row;
    locatedTimer.current = window.setTimeout(() => {
      locatedTimer.current = null;
      row.classList.remove('is-located');
      if (locatedRow.current === row) locatedRow.current = null;
    }, LOCATED_HIGHLIGHT);
    setAnnouncement('Jumped to message');
    return true;
  }, [clearSearchHighlight]);

  /** 目标不在已加载窗口时逐页点开更早的历史直到找到；每页都有超时，不会无限等待。 */
  const reveal = useCallback(async () => {
    if (revealing.current) return;
    revealing.current = true;
    const controller = new AbortController();
    revealAbort.current = controller;
    try {
      let target = pendingLocate.current;
      let pages = 0;
      for (;;) {
        const current = pendingLocate.current;
        if (!current || controller.signal.aborted) return;
        if (current !== target) { target = current; pages = 0; }
        if (locateMessage(target.messageId, target.query)) { pendingLocate.current = null; return; }
        const content = contentRef.current;
        if (!content) return;
        const button = content.querySelector<HTMLButtonElement>('.history-page-actions button');
        const rows = content.querySelectorAll('[data-message-id]').length;
        // 历史还没读到：既没有消息也没有分页入口，等内容变化后再试。
        if (rows === 0 && !button) return;
        const giveUp = () => {
          if (pendingLocate.current !== target) return false;
          pendingLocate.current = null;
          setAnnouncement("Couldn't find that message in this conversation");
          return true;
        };
        if (!button || pages >= MAX_REVEAL_PAGES) {
          if (!giveUp()) continue;
          return;
        }
        const alreadyLoading = button.disabled;
        if (!alreadyLoading) {
          pages += 1;
          button.click();
        }
        await waitForMoreRows(content, rows, controller.signal, alreadyLoading);
        if (content.querySelector('.history-page-actions [role="alert"]') && giveUp()) return;
      }
    } finally {
      revealing.current = false;
    }
  }, [locateMessage]);

  useEffect(() => {
    if (!locate || locate.sessionId !== sessionId) {
      revealAbort.current?.abort();
      pendingLocate.current = null;
      clearSearchHighlight();
      return;
    }
    if (handledLocateNonce.current === locate.nonce) return;
    handledLocateNonce.current = locate.nonce;
    pendingLocate.current = { messageId: locate.messageId, query: locate.query };
    void reveal();
  }, [clearSearchHighlight, locate, reveal, sessionId]);

  useEffect(() => {
    if (pendingLocate.current) void reveal();
  }, [loading, messages, reveal]);

  useEffect(() => () => {
    revealAbort.current?.abort();
    pendingLocate.current = null;
    if (locatedTimer.current !== null) window.clearTimeout(locatedTimer.current);
    clearSearchHighlight();
  }, [clearSearchHighlight]);

  useLayoutEffect(() => {
    const element = ref.current;
    const content = contentRef.current;
    if (!element || !content || typeof ResizeObserver === 'undefined') return;
    const thread = element.parentElement;
    // 正文滚动条占用的宽度也要从输入框扣除，浮动滚动条的占宽为零。
    const syncScrollbarWidth = () => {
      thread?.style.setProperty('--message-scrollbar-width', `${element.offsetWidth - element.clientWidth}px`);
    };
    syncScrollbarWidth();
    const observer = new ResizeObserver(() => {
      syncScrollbarWidth();
      followLatest(element);
      // 刻度条跟着列表尺寸重排，位置由它自己测量。
      railMeasure.current?.();
    });
    observer.observe(element);
    observer.observe(content);
    return () => {
      observer.disconnect();
      thread?.style.removeProperty('--message-scrollbar-width');
    };
  }, [followLatest]);

  return (
    <>
      <MessageRail listRef={ref} contentRef={contentRef} revision={messages} measureRef={railMeasure} onJump={locateMessage} />
      <div
        className="messages"
        ref={ref}
        tabIndex={-1}
        onScroll={(event) => updateFollow(event.currentTarget)}
        data-testid="message-list"
      >
        <div className="messages-content" ref={contentRef}>
          {!contentReady && <HistoryLoading key={selectionVersion ?? sessionId} />}
          {sessionId === null && messages.length === 0 && !loading && !outgoing?.length && (
            <h1 className="welcome">
              <picture>
                <source media="(prefers-reduced-motion: reduce)" srcSet="/syvrio-wordmark.svg#still" />
                <img src="/syvrio-wordmark.svg" alt="Syvrio" width="224" height="66" />
              </picture>
            </h1>
          )}
          {messages.map(message => {
            if (message.role === 'user') {
              const editor = !archived && inlineEditor && inlineEditor.messageId === message.savedId
                ? inlineEditor.content : undefined;
              const actionMessageId = !editor && message === latestUser && sessionId && onMessageAction
                ? message.savedId ?? null : null;
              return <UserRow key={message.id} message={message} sessionId={sessionId} archived={archived} editor={editor}
                actionMessageId={actionMessageId} undoing={undoing} onMessageAction={onMessageAction} onEdit={onEdit} onRetry={onRetry} />;
            }
            if (message.role === 'assistant') return <AssistantRow key={message.id} message={message} onToggle={onToggle} />;
            if (message.earlierCursor && sessionId) {
              return <EarlierRows key={message.id} cursor={message.earlierCursor} sessionId={sessionId} archived={archived} />;
            }
            return <InfoLine key={message.id} message={message} />;
          })}
          {outgoing}
        </div>
      </div>
      <div className="jump-to-bottom">
        <SurfacePresence>
          {showJump && (
            <button type="button" aria-label="Scroll to bottom" title="Scroll to bottom"
              onClick={event => jumpToBottom(event.currentTarget)}>
              <ArrowUpIcon size={20} />
            </button>
          )}
        </SurfacePresence>
        <span className="sr-only" aria-live="polite">{announcement}</span>
      </div>
    </>
  );
}
