import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { useIsMobile } from '../../shared/device';
import { memo, useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { ImagePreview, isPreviewImage } from './AttachmentImage';
import { api, attachmentUrl } from '../../api/client';
import { findLastUserMessage, isMemoryWriteCommit, type ChatMessage, type Segment } from './chat';
import { Collapsible } from '../../shared/Collapsible';
import { Markdown, MarkdownBody } from '../../shared/Markdown';
import { splitStreamingText } from '../../shared/markdownBlocks';
import {
  AttemptSwitcher,
  MessageActions,
  RetryAction,
  type MessageActionHandler,
  type OpenEditor,
  type RetryTurnHandler,
  type SwitchTurnAttemptHandler,
} from './MessageActions';
import { MessageRail } from './MessageRail';
import { ArrowUpIcon } from '../../shared/Icons';
import { literalPattern } from '../../shared/Highlight';
import { SurfacePresence } from '../../shared/SurfacePresence';
import { formatMessageTime } from '../../shared/time';
import { EarlierHistory } from './EarlierHistory';
import { Thinking } from './Thinking';
import { ToolResultView } from './ToolResultView';
import type { CompactionPhase } from '../../types';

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
  const t = useT();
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
  const loadingFull = Boolean(detail && content === null && !error);
  return <>
    <ToolResultView name={segment.name} raw={content ?? segment.display} loadingFull={loadingFull} />
    {detail && content === null && (error
      ? <div className="tool-load-error" role="alert">{error} <button type="button" onClick={() => { setError(''); setAttempt(value => value + 1); }}>{t('Retry')}</button></div>
      : <div className="tool-load-status" role="status">{t('Loading full result ({count} characters)…', { count: detail.length })}</div>)}
  </>;
}

/** 单次工具调用显示为折叠行，展开后才显示结果。 */
function ToolView({
  segment,
  onToggle,
  live = false,
}: {
  segment: ToolSegment;
  onToggle: () => void;
  live?: boolean;
}) {
  const t = useT();
  const state = t(toolState(segment));
  const running = !segment.done;
  if (!segment.display) {
    const cls = ['fold', 'fold-static', live ? 'fold-live' : '', running ? 'fold-running' : '']
      .filter(Boolean)
      .join(' ');
    return (
      <div className={cls} data-testid="tool-event">
        <span className="fold-row">
          {running && <span className="fold-pulse" aria-hidden="true" />}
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
      running={running}
      expanded={segment.expanded}
      onToggle={onToggle}
      className={live ? 'tool-fold fold-live' : 'tool-fold'}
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
  live = false,
}: {
  segments: ToolSegment[];
  onToggle: (segmentId: string) => void;
  live?: boolean;
}) {
  const t = useT();
  if (segments.length === 1) {
    return <ToolView segment={segments[0]} onToggle={() => onToggle(segments[0].id)} live={live} />;
  }
  // 组的展开状态取自首个成员，切换时同步设置全部成员，避免重新载入后只有部分展开。
  const expanded = segments[0].expanded;
  const running = segments.some((segment) => !segment.done);
  const failed = segments.some((segment) => segment.ok === false);
  const meta = running ? t('Running') : failed ? t('Failed') : t('Done');
  return (
    <Collapsible
      label={t('{count} tool calls', { count: segments.length })}
      meta={meta}
      running={running}
      expanded={expanded}
      onToggle={() => segments.forEach((segment) => onToggle(segment.id))}
      className={live ? 'tool-fold fold-live' : 'tool-fold'}
      testId="tool-group"
      bodyTestId="tool-group-body"
    >
      {segments.map((segment, index) => {
        const stateCls = !segment.done
          ? ' tool-item-running'
          : segment.ok === false
            ? ' tool-item-failed'
            : ' tool-item-done';
        return (
          <div className="tool-item" key={segment.id}>
            <div className="tool-item-head">
              <span className="tool-item-index" aria-hidden="true">{index + 1}</span>
              <span className="tool-item-name">{segment.name}</span>
              <span className={`tool-item-state${stateCls}`}>
                {!segment.done && <span className="fold-pulse" aria-hidden="true" />}
                {t(toolState(segment))}
              </span>
            </div>
            {segment.display && <div className="tool-item-body"><ToolBody segment={segment} /></div>}
          </div>
        );
      })}
    </Collapsible>
  );
}

/** 长按用户消息弹出操作条的按住时长与允许抖动位移。 */
const LONG_PRESS_MS = 450;
const LONG_PRESS_MOVE_PX = 10;

const UserRow = memo(function UserRow({ message, sessionId, archived, editor, actionMessageId = null, undoing = false, onMessageAction, onEdit }: {
  message: Extract<ChatMessage, { role: 'user' }>;
  sessionId: string | null;
  archived: boolean;
  editor?: ReactNode;
  /** 只有最后一条用户消息带操作条。用基本类型传参，行级 memo 才不会被每次新建的子节点击穿。 */
  actionMessageId?: string | null;
  undoing?: boolean;
  onMessageAction?: MessageActionHandler;
  onEdit?: OpenEditor;
}) {
  const t = useT();
  const hasActions = Boolean(actionMessageId && sessionId && onMessageAction);
  const canTapEdit = Boolean(hasActions && onEdit && !undoing);
  const [actionsOpen, setActionsOpen] = useState(false);
  const rowRef = useRef<HTMLDivElement>(null);
  const pressTimer = useRef<number | null>(null);
  const pressOrigin = useRef<{ x: number; y: number } | null>(null);
  const longPressed = useRef(false);
  const lastPointerType = useRef<string | null>(null);

  const clearPress = useCallback(() => {
    if (pressTimer.current !== null) {
      window.clearTimeout(pressTimer.current);
      pressTimer.current = null;
    }
    pressOrigin.current = null;
  }, []);

  useEffect(() => {
    if (!hasActions || editor) setActionsOpen(false);
  }, [hasActions, editor]);

  useEffect(() => clearPress, [clearPress]);

  useEffect(() => {
    if (!actionsOpen) return;
    const onOutsidePointer = (event: PointerEvent) => {
      if (undoing) return;
      if (rowRef.current && !rowRef.current.contains(event.target as Node)) {
        setActionsOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (undoing || event.defaultPrevented) return;
      if (event.key === 'Escape') setActionsOpen(false);
    };
    document.addEventListener('pointerdown', onOutsidePointer, true);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onOutsidePointer, true);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [actionsOpen, undoing]);

  const onBubblePointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    if (!hasActions || undoing || (typeof event.button === 'number' && event.button > 0)) return;
    lastPointerType.current = event.pointerType || null;
    clearPress();
    longPressed.current = false;
    pressOrigin.current = { x: event.clientX, y: event.clientY };
    pressTimer.current = window.setTimeout(() => {
      pressTimer.current = null;
      pressOrigin.current = null;
      longPressed.current = true;
      setActionsOpen(true);
      navigator.vibrate?.(10);
    }, LONG_PRESS_MS);
  };

  const onBubblePointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    const origin = pressOrigin.current;
    if (!origin) return;
    if (Math.hypot(event.clientX - origin.x, event.clientY - origin.y) > LONG_PRESS_MOVE_PX) {
      clearPress();
    }
  };

  const onBubbleClick = () => {
    const pointerType = lastPointerType.current;
    lastPointerType.current = null;
    if (longPressed.current) {
      longPressed.current = false;
      return;
    }
    if (actionsOpen) {
      if (!undoing) setActionsOpen(false);
      return;
    }
    if (!canTapEdit || !sessionId || !actionMessageId) return;
    // 桌面端通过悬停按钮编辑，避免单击气泡打断鼠标双击选词；触屏/手写笔或粗指针设备支持轻点气泡直接编辑。
    const isTouchTap = pointerType === 'touch' || pointerType === 'pen'
      || (pointerType === null && Boolean(window.matchMedia?.('(hover: none), (pointer: coarse)').matches));
    if (!isTouchTap) return;
    if (window.getSelection?.()?.toString()) return;
    onEdit?.(sessionId, actionMessageId);
  };

  const onBubbleContextMenu = (event: React.MouseEvent<HTMLDivElement>) => {
    if (longPressed.current || actionsOpen) {
      event.preventDefault();
    }
  };

  const showMeta = !editor && (hasActions || Boolean(formatMessageTime(message.at)));
  return (
    <div
      ref={rowRef}
      className={`turn user${actionsOpen ? ' is-actions-open' : ''}`}
      data-testid="user-message"
      data-message-id={message.savedId ?? message.id}
      data-submission-id={message.submissionId}
    >
      {editor ?? ((Boolean(message.content) || !message.attachments?.length) ? (
        <div
          className={`bubble${canTapEdit ? ' bubble-editable' : ''}`}
          onPointerDown={hasActions ? onBubblePointerDown : undefined}
          onPointerMove={hasActions ? onBubblePointerMove : undefined}
          onPointerUp={hasActions ? clearPress : undefined}
          onPointerCancel={hasActions ? clearPress : undefined}
          onClick={hasActions ? onBubbleClick : undefined}
          onContextMenu={hasActions ? onBubbleContextMenu : undefined}
        >
          {message.content}
        </div>
      ) : null)}
      {!editor && sessionId && !!message.attachments?.length && (
        <ul className="message-attachments" aria-label={t('Message attachments')}>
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
              messageId={actionMessageId} undoing={undoing} onAction={onMessageAction} onEdit={onEdit}
              onAfterAction={() => setActionsOpen(false)} />
          )}
          <MessageTime at={message.at} />
        </div>
      )}
    </div>
  );
});

/** 压缩后的历史保持折叠，命令输出与失败提示仍用普通消息行展示。 */
const InfoLine = memo(function InfoLine({
  message,
  retrySessionId = null,
  retryMessageId = null,
  undoing = false,
  onRetry,
  attemptSessionId = null,
  attemptCanSelect = false,
  attemptArchived = false,
  attemptDisabled = false,
  switchingAttemptTargetId = null,
  attemptError = null,
  onSwitchAttempt,
}: {
  message: InfoMessage;
  retrySessionId?: string | null;
  retryMessageId?: string | null;
  undoing?: boolean;
  onRetry?: RetryTurnHandler;
  attemptSessionId?: string | null;
  attemptCanSelect?: boolean;
  attemptArchived?: boolean;
  attemptDisabled?: boolean;
  switchingAttemptTargetId?: string | null;
  attemptError?: string | null;
  onSwitchAttempt?: SwitchTurnAttemptHandler;
}) {
  const t = useT();
  const [open, setOpen] = useState(false);
  if (!message.folded) {
    const showRetry = Boolean(retrySessionId && retryMessageId && onRetry);
    const showAttempt = Boolean(
      message.retryable && message.attempt && message.attempt.total > 1 && attemptSessionId && onSwitchAttempt,
    );
    if (!showRetry && !showAttempt) return <div className="info-line">{t(message.content)}</div>;
    return (
      <div className="info-line info-line-retryable">
        <div>{t(message.content)}</div>
        <div className="assistant-meta">
          {showAttempt && attemptSessionId && message.attempt && onSwitchAttempt && (
            <AttemptSwitcher
              sessionId={attemptSessionId}
              attempt={message.attempt}
              canSelect={attemptCanSelect}
              archived={attemptArchived}
              disabled={attemptDisabled}
              switchingTargetId={switchingAttemptTargetId}
              error={attemptError}
              onSwitch={onSwitchAttempt}
            />
          )}
          {showRetry && retrySessionId && retryMessageId && onRetry && (
            <RetryAction
              key={retrySessionId + '/' + retryMessageId}
              sessionId={retrySessionId}
              messageId={retryMessageId}
              undoing={undoing}
              onRetry={onRetry}
            />
          )}
        </div>
      </div>
    );
  }
  return (
    <Collapsible
      label={message.title ? t(message.title) : t('Summary')}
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

const AssistantRow = memo(function AssistantRow({
  message,
  onToggle,
  compacting = false,
  retrySessionId = null,
  retryMessageId = null,
  undoing = false,
  onRetry,
  attemptSessionId = null,
  attemptCanSelect = false,
  attemptArchived = false,
  attemptDisabled = false,
  switchingAttemptTargetId = null,
  attemptError = null,
  onSwitchAttempt,
}: {
  message: Extract<ChatMessage, { role: 'assistant' }>;
  onToggle: (id: string) => void;
  compacting?: boolean;
  retrySessionId?: string | null;
  retryMessageId?: string | null;
  undoing?: boolean;
  onRetry?: RetryTurnHandler;
  attemptSessionId?: string | null;
  attemptCanSelect?: boolean;
  attemptArchived?: boolean;
  attemptDisabled?: boolean;
  switchingAttemptTargetId?: string | null;
  attemptError?: string | null;
  onSwitchAttempt?: SwitchTurnAttemptHandler;
}) {
  const t = useT();
  const showPendingPill = message.streaming && message.segments.length === 0;
  const showCompactingPill = message.streaming && compacting && !showPendingPill;
  const showTime = !message.streaming && (message.interrupted || message.segments.some(segment => segment.kind === 'text'));
  const showRetry = !message.streaming && Boolean(retrySessionId && retryMessageId && onRetry);
  const showAttempt = !message.streaming && Boolean(
    message.attempt && message.attempt.total > 1 && attemptSessionId && onSwitchAttempt,
  );
  const showMeta = showRetry || showAttempt || (showTime && Boolean(formatMessageTime(message.at)));
  return (
    <div
      className={`turn assistant${message.streaming ? ' assistant-streaming' : ''}`}
      data-testid="assistant-message"
      data-message-id={message.id}
      data-message-ids={message.mergedIds?.length ? message.mergedIds.join(' ') : undefined}
    >
      {showPendingPill ? (
        <div className="fold fold-static fold-live fold-running" data-testid="reply-pending" role="status">
          <span className="fold-row">
            <span className="fold-pulse" aria-hidden="true" />
            <span className="fold-label">{compacting ? t('Compacting context…') : t('Responding…')}</span>
          </span>
        </div>
      ) : (
        <>
          {renderSegments(message.segments, onToggle, Boolean(message.streaming))}
          {showCompactingPill && (
            <div className="fold fold-static fold-live fold-running" data-testid="reply-compacting" role="status">
              <span className="fold-row">
                <span className="fold-pulse" aria-hidden="true" />
                <span className="fold-label">{t('Compacting context…')}</span>
              </span>
            </div>
          )}
        </>
      )}
      {message.interrupted && <div className="stopped">{t('Stopped')}</div>}
      {showMeta && (
        <div className="assistant-meta">
          {showTime && <MessageTime at={message.at} />}
          {showAttempt && attemptSessionId && message.attempt && onSwitchAttempt && (
            <AttemptSwitcher
              sessionId={attemptSessionId}
              attempt={message.attempt}
              canSelect={attemptCanSelect}
              archived={attemptArchived}
              disabled={attemptDisabled}
              switchingTargetId={switchingAttemptTargetId}
              error={attemptError}
              onSwitch={onSwitchAttempt}
            />
          )}
          {showRetry && retrySessionId && retryMessageId && onRetry && (
            <RetryAction
              key={retrySessionId + '/' + retryMessageId}
              sessionId={retrySessionId}
              messageId={retryMessageId}
              undoing={undoing}
              onRetry={onRetry}
            />
          )}
        </div>
      )}
    </div>
  );
});

const EarlierRows = memo(function EarlierRows({ cursor, sessionId, archived, busy = false }: {
  cursor: number; sessionId: string; archived: boolean; busy?: boolean;
}) {
  return <EarlierHistory cursor={cursor} sessionId={sessionId} archived={archived}>
    {(message, toggle, preview) => {
      if (message.role === 'user') return <UserRow key={message.id} message={message} sessionId={sessionId} archived={archived} />;
      if (message.role === 'assistant') {
        const turnRoot = message.attempt?.turnRoot;
        const showAttempt = Boolean(turnRoot && message.attempt && message.attempt.total > 1);
        return <AssistantRow key={message.id} message={message} onToggle={toggle}
          attemptSessionId={showAttempt ? sessionId : null}
          attemptCanSelect={false}
          attemptArchived={archived}
          attemptDisabled={busy}
          switchingAttemptTargetId={turnRoot && preview.switchingAttempt?.turnRoot === turnRoot ? preview.switchingAttempt.targetId : null}
          attemptError={turnRoot ? (preview.attemptErrors[turnRoot] ?? null) : null}
          onSwitchAttempt={preview.switchAttempt}
        />;
      }
      if (message.retryable && message.attempt && message.attempt.total > 1) {
        const turnRoot = message.attempt.turnRoot;
        return <InfoLine key={message.id} message={message}
          attemptSessionId={sessionId}
          attemptCanSelect={false}
          attemptArchived={archived}
          attemptDisabled={busy}
          switchingAttemptTargetId={preview.switchingAttempt?.turnRoot === turnRoot ? preview.switchingAttempt.targetId : null}
          attemptError={preview.attemptErrors[turnRoot] ?? null}
          onSwitchAttempt={preview.switchAttempt}
        />;
      }
      return <InfoLine key={message.id} message={message} />;
    }}
  </EarlierHistory>;
});

function SegmentView({
  segment,
  onToggle,
  live = false,
}: {
  segment: Exclude<Segment, ToolSegment>;
  onToggle: () => void;
  live?: boolean;
}) {
  if (segment.kind === 'thinking') return <Thinking segment={segment} onToggle={onToggle} live={live} />;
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

function isDirectMemoryWrite(segment: ToolSegment): boolean {
  return segment.done && isMemoryWriteCommit(segment.name, segment.display, segment.ok);
}

/** 将连续的常规工具片段合并为一个折叠组；已落盘的记忆写入保留独立药丸以便默认展开展示。 */
function renderSegments(segments: Segment[], onToggle: (id: string) => void, live = false): ReactNode[] {
  const nodes: ReactNode[] = [];
  let group: ToolSegment[] = [];
  const flush = () => {
    if (!group.length) return;
    nodes.push(<ToolGroup key={`group-${group[0].id}`} segments={group} onToggle={onToggle} live={live} />);
    group = [];
  };
  for (const segment of segments) {
    if (segment.kind === 'tool') {
      if (isDirectMemoryWrite(segment)) {
        flush();
        nodes.push(
          <ToolView
            key={segment.id}
            segment={segment}
            onToggle={() => onToggle(segment.id)}
            live={live}
          />,
        );
        continue;
      }
      group.push(segment);
      continue;
    }
    flush();
    nodes.push(
      <SegmentView
        key={segment.id}
        segment={segment}
        onToggle={() => onToggle(segment.id)}
        live={live}
      />,
    );
  }
  flush();
  return nodes;
}

function HistoryLoading() {
  const t = useT();
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    const timer = window.setTimeout(() => setVisible(true), 200);
    return () => window.clearTimeout(timer);
  }, []);
  return visible ? <p className="history-loading" role="status">{t('Loading conversation…')}</p> : null;
}

/** 定位目标不在已加载窗口时，最多再翻多少页更早的历史。 */
const MAX_REVEAL_PAGES = 8;
const REVEAL_PAGE_TIMEOUT = 8000;
const LOCATED_HIGHLIGHT = 1600;
const SEARCH_HIGHLIGHT_MS = 3200;
const SEARCH_HIGHLIGHT_NAME = 'search-locate';
const SEND_POP_DURATION = 320;
const SEND_POP_EASING = 'cubic-bezier(0.16, 1, 0.3, 1)';
const SEND_POP_KEYFRAMES: Keyframe[] = [
  { opacity: 0, transform: 'translateY(16px) scale(0.97)' },
  { opacity: 1, transform: 'translateY(0) scale(1)' },
];
const SESSION_SWITCH_DURATION = 140;
const SESSION_SWITCH_EASING = 'cubic-bezier(0.22, 1, 0.36, 1)';
// 切会话只做极轻透明度过渡，不做纵向位移，避免整个聊天区上下抽搐。
const SESSION_SWITCH_KEYFRAMES: Keyframe[] = [
  { opacity: 0.45 },
  { opacity: 1 },
];
const SEND_RESEND_WINDOW_MS = 6000;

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
  busy = false,
  onSwitchAttempt,
  switchingAttempt = null,
  attemptErrors,
  inlineEditor,
  undoing = false,
  archived = false,
  loading = false,
  compaction = null,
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
  busy?: boolean;
  onSwitchAttempt?: SwitchTurnAttemptHandler;
  switchingAttempt?: { turnRoot: string; targetId: string } | null;
  attemptErrors?: Record<string, string>;
  inlineEditor?: { messageId: string; content: ReactNode };
  undoing?: boolean;
  archived?: boolean;
  loading?: boolean;
  compaction?: CompactionPhase | null;
  outgoing?: ReactNode[];
  /** 外部请求定位到某条消息：搜索命中点击后带着后端消息 id 进来。 */
  locate?: { sessionId: string; messageId: string; query?: string; nonce: number } | null;
}) {
  const t = useT();
  const isMobile = useIsMobile();
  const isBusy = busy || messages.some(message => message.role === 'assistant' && Boolean(message.streaming));
  const latestUser = findLastUserMessage(messages);
  let latestReplyTarget: ChatMessage | null = null;
  if (latestUser) {
    const userIndex = messages.indexOf(latestUser);
    for (let i = messages.length - 1; i > userIndex; i -= 1) {
      const candidate = messages[i];
      if (
        candidate.role === 'assistant' ||
        (candidate.role === 'info' && Boolean(candidate.retryable))
      ) {
        latestReplyTarget = candidate;
        break;
      }
    }
  }
  const latestTurnRoot = latestReplyTarget && (latestReplyTarget.role === 'assistant' || latestReplyTarget.role === 'info')
    ? latestReplyTarget.attempt?.turnRoot ?? null
    : null;
  const latestRetryMessageId = !archived && !inlineEditor && latestUser?.savedId && sessionId && onRetry
    ? latestUser.savedId : null;
  const ref = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  const [showJump, setShowJump] = useState(false);
  const returnFrame = useRef<number | null>(null);
  const followFrame = useRef<number | null>(null);
  const [announcement, setAnnouncement] = useState('');
  const lastTop = useRef(0);
  const previousSession = useRef<string | null | undefined>(undefined);
  // 切换会话后直到首批历史消息渲染到位都应瞬时贴底，避免冷加载历史时从顶部一路滑到底部。
  const pendingInitialSnap = useRef(true);
  const lastSessionSwitchAt = useRef(0);
  const isStreamingRef = useRef(false);
  isStreamingRef.current = messages.some(message => message.role === 'assistant' && Boolean(message.streaming));
  // 定位到某条消息后停在这里：内容继续增长也不把读者拉回底部，直到本人滚动或点回底部。
  const locateHold = useRef(false);
  // 用户主动展开/收起面板后视为打断：后续内容增高不自动追底，直到本人滚动或点回底部。
  const interrupted = useRef(false);
  const revealAbort = useRef<AbortController | null>(null);
  const pendingLocate = useRef<{ messageId: string; query?: string } | null>(null);
  const handledLocateNonce = useRef<number | null>(null);
  const locatedTimer = useRef<number | null>(null);
  const locatedRow = useRef<HTMLElement | null>(null);
  const searchHighlightTimer = useRef<number | null>(null);
  const revealing = useRef(false);
  const railMeasure = useRef<(() => void) | null>(null);
  // 切换时已缓存快照立现浮入，冷会话历史加载到位后同样柔和浮入；新建会话与流式输出保持稳定不重播。
  const lastShownSelection = useRef(selectionVersion ?? 0);
  const pendingColdSelection = useRef<number | null>(null);
  const activeEntrance = useRef<Animation | null>(null);
  const seenSubmissions = useRef<Map<string, number>>(new Map());
  const lastOutgoingPop = useRef<{ submissionId: string; text: string; startedAt: number } | null>(null);
  const animatedNodes = useRef<WeakSet<Element>>(new WeakSet());
  const knownUserKeys = useRef<Set<string>>(new Set());
  const lastMotionSession = useRef<string | null>(sessionId);
  const lastMotionSendRevision = useRef(sendRevision);
  const lastSendAt = useRef(0);
  // 重试同一条用户消息时，在浏览器绘制前为新出现的 Responding 占位暂留旧回复高度，避免整页先往下塌再往上顶。
  const lastReplyMetric = useRef<{ sessionId: string | null; userId: string; height: number } | null>(null);
  const retryMinHeight = useRef<{ sessionId: string | null; userId: string; height: number } | null>(null);
  const heldRetryEl = useRef<HTMLElement | null>(null);
  const contentReady = !loading || messages.length > 0;

  useLayoutEffect(() => {
    const clearHeld = () => {
      if (heldRetryEl.current) {
        heldRetryEl.current.style.minHeight = '';
        heldRetryEl.current = null;
      }
    };
    const list = ref.current;
    const content = contentRef.current;
    if (!list || !content) {
      clearHeld();
      return;
    }
    const userId = latestUser?.id ?? null;
    if (!userId || !latestReplyTarget) {
      clearHeld();
      lastReplyMetric.current = null;
      retryMinHeight.current = null;
      return;
    }
    let targetEl: HTMLElement | null = null;
    if (latestReplyTarget.role === 'assistant') {
      for (const el of content.querySelectorAll<HTMLElement>('.turn.assistant[data-message-id]')) {
        if (el.dataset.messageId === latestReplyTarget.id) {
          targetEl = el;
          break;
        }
      }
    } else {
      const infoNodes = content.querySelectorAll<HTMLElement>('.info-line-retryable');
      targetEl = infoNodes[infoNodes.length - 1] ?? null;
    }
    if (!targetEl) {
      clearHeld();
      return;
    }
    if (heldRetryEl.current && heldRetryEl.current !== targetEl) {
      clearHeld();
    }

    const isStreamingPending = latestReplyTarget.role === 'assistant' && latestReplyTarget.streaming;
    const isEmptyPending =
      latestReplyTarget.role === 'assistant' &&
      latestReplyTarget.streaming &&
      latestReplyTarget.segments.length === 0;
    const prev = lastReplyMetric.current;
    if (
      isEmptyPending &&
      prev &&
      prev.sessionId === sessionId &&
      prev.userId === userId &&
      prev.height > targetEl.offsetHeight
    ) {
      const cap = list.clientHeight > 0 ? Math.round(list.clientHeight * 0.6) : prev.height;
      retryMinHeight.current = { sessionId, userId, height: Math.min(prev.height, cap) };
    }

    const held = retryMinHeight.current;
    if (isStreamingPending && held && held.sessionId === sessionId && held.userId === userId) {
      targetEl.style.minHeight = `${held.height}px`;
      heldRetryEl.current = targetEl;
    } else {
      clearHeld();
      targetEl.style.minHeight = '';
      if (!isStreamingPending) {
        retryMinHeight.current = null;
        lastReplyMetric.current = { sessionId, userId, height: targetEl.offsetHeight };
      }
    }
    return () => {
      if (!latestReplyTarget || latestReplyTarget.role !== 'assistant' || !latestReplyTarget.streaming) {
        clearHeld();
      }
    };
  }, [latestReplyTarget, latestUser?.id, messages, sessionId]);

  // 只对气泡本体播放轻柔弹出动效（不缩放含 .message-meta 的整行，避免交接时锚点偏移跳动）；
  // 本地快回执替换 OutgoingMessage 时按已流逝时间无缝接续，编辑重发/重试产生的新用户气泡同样平滑弹出。
  useLayoutEffect(() => {
    const switched = lastMotionSession.current !== null && lastMotionSession.current !== sessionId;
    if (switched) {
      seenSubmissions.current.clear();
      lastOutgoingPop.current = null;
      knownUserKeys.current.clear();
      lastSendAt.current = 0;
    }
    lastMotionSession.current = sessionId;

    const now = performance.now();
    if (sendRevision !== lastMotionSendRevision.current) {
      lastMotionSendRevision.current = sendRevision;
      lastSendAt.current = now;
    }

    const content = contentRef.current;
    const motion = window.matchMedia?.('(prefers-reduced-motion: no-preference)');
    const allowMotion = Boolean(content && motion?.matches);
    const inSendWindow = lastSendAt.current > 0 && now - lastSendAt.current <= SEND_RESEND_WINDOW_MS;

    const animateBubble = (row: HTMLElement, elapsed = 0) => {
      const target = row.querySelector<HTMLElement>('.bubble') ?? row;
      if (typeof target.animate !== 'function') return;
      const animation = target.animate(SEND_POP_KEYFRAMES, {
        duration: SEND_POP_DURATION,
        easing: SEND_POP_EASING,
        fill: 'backwards',
      });
      if (elapsed > 0) animation.currentTime = elapsed;
    };

    if (content) {
      const nodes = content.querySelectorAll<HTMLElement>('.turn.user');
      for (const node of nodes) {
        const messageKey = node.dataset.messageId;
        const submissionId = node.dataset.submissionId;
        const alreadyAnimated = animatedNodes.current.has(node);
        if (!alreadyAnimated) animatedNodes.current.add(node);

        if (node.dataset.sendEnter === 'true') {
          if (!alreadyAnimated && submissionId && allowMotion) {
            seenSubmissions.current.set(submissionId, now);
            lastOutgoingPop.current = {
              submissionId,
              text: node.querySelector('.bubble')?.textContent ?? '',
              startedAt: now,
            };
            animateBubble(node);
          }
          continue;
        }

        if (messageKey) {
          const isNewMessage = !knownUserKeys.current.has(messageKey);
          knownUserKeys.current.add(messageKey);
          if (alreadyAnimated || !allowMotion) continue;

          if (submissionId && seenSubmissions.current.has(submissionId)) {
            const startedAt = seenSubmissions.current.get(submissionId)!;
            seenSubmissions.current.delete(submissionId);
            if (lastOutgoingPop.current?.submissionId === submissionId) lastOutgoingPop.current = null;
            const elapsed = Math.max(0, now - startedAt);
            if (elapsed < SEND_POP_DURATION) animateBubble(node, elapsed);
            continue;
          }

          // 后端历史同步回来的 UserRow 可能不带 submissionId：按同文本短窗口接续，避免重播一遍动画。
          const recent = lastOutgoingPop.current;
          const bubbleText = node.querySelector('.bubble')?.textContent ?? '';
          if (isNewMessage && recent && recent.text === bubbleText && now - recent.startedAt <= SEND_RESEND_WINDOW_MS) {
            seenSubmissions.current.delete(recent.submissionId);
            lastOutgoingPop.current = null;
            const elapsed = Math.max(0, now - recent.startedAt);
            if (elapsed < SEND_POP_DURATION) animateBubble(node, elapsed);
            continue;
          }

          if (isNewMessage && inSendWindow && !switched) {
            animateBubble(node);
          }
        }
      }
    }
  }, [messages, outgoing, sendRevision, sessionId]);

  useLayoutEffect(() => {
    if (selectionVersion === undefined) return;
    const isNewSelection = selectionVersion > lastShownSelection.current;
    if (isNewSelection) {
      activeEntrance.current?.cancel();
      activeEntrance.current = null;
      if (sessionId === null) {
        lastShownSelection.current = selectionVersion;
        pendingColdSelection.current = null;
        return;
      }
      if (loading && !cachedSelection) {
        pendingColdSelection.current = selectionVersion;
        return;
      }
    }

    const readyCached = isNewSelection && cachedSelection && messages.length > 0;
    const readyCold = pendingColdSelection.current === selectionVersion && !loading && messages.length > 0;
    if (!readyCached && !readyCold) return;

    lastShownSelection.current = selectionVersion;
    pendingColdSelection.current = null;

    const content = contentRef.current;
    const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)');
    if (!content?.animate || !reducedMotion || reducedMotion.matches) return;
    const entrance = content.animate(SESSION_SWITCH_KEYFRAMES, {
      duration: SESSION_SWITCH_DURATION,
      easing: SESSION_SWITCH_EASING,
    });
    activeEntrance.current = entrance;
    const stop = () => {
      entrance.cancel();
      if (activeEntrance.current === entrance) activeEntrance.current = null;
    };
    reducedMotion.addEventListener?.('change', stop);
    return () => {
      reducedMotion.removeEventListener?.('change', stop);
      if (activeEntrance.current === entrance) {
        entrance.cancel();
        activeEntrance.current = null;
      }
    };
  }, [cachedSelection, loading, messages.length, selectionVersion, sessionId]);

  const stopFollowMotion = useCallback(() => {
    if (followFrame.current !== null) {
      cancelAnimationFrame(followFrame.current);
      followFrame.current = null;
    }
  }, []);

  const updateFollow = useCallback((element: HTMLDivElement) => {
    if (returnFrame.current !== null) return;
    const top = element.scrollTop;
    if (locateHold.current) {
      lastTop.current = top;
      return;
    }
    // 程序化平滑追底期间的向下滚动事件不应误判为用户脱离底部。
    if (followFrame.current !== null && top >= lastTop.current - 1) {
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

  const followLatest = useCallback((element: HTMLDivElement, sessionChanged = false, instant = false) => {
    if (sessionChanged) {
      if (returnFrame.current !== null) cancelAnimationFrame(returnFrame.current);
      returnFrame.current = null;
      stopFollowMotion();
      following.current = true;
      locateHold.current = false;
      interrupted.current = false;
      setShowJump(false);
    } else {
      if (returnFrame.current !== null) return;
      if (interrupted.current) return;
      // 视口因排队条/软键盘缩放而收缩且原本已在贴底跟随时，不要因单帧高度变化误判用户脱离底部。
      if (!(instant && following.current)) updateFollow(element);
    }
    const bottom = element.scrollHeight - element.clientHeight;
    if (!following.current || (!sessionChanged && element.scrollTop >= bottom)) return;

    const motion = window.matchMedia?.('(prefers-reduced-motion: no-preference)');
    // 切换会话、视口缩放（如软键盘开合）、减弱动效或距离极小时直接贴底；流式内容增长期间用 rAF 指数阻尼平滑上移。
    if (sessionChanged || instant || !motion?.matches || bottom - element.scrollTop <= 1) {
      stopFollowMotion();
      element.scrollTo({ top: element.scrollHeight, behavior: 'instant' });
      lastTop.current = element.scrollTop;
      return;
    }
    if (followFrame.current !== null) return;
    let previousTime = performance.now();
    const glide = (now: number) => {
      if (!following.current || returnFrame.current !== null || locateHold.current) {
        followFrame.current = null;
        return;
      }
      const targetBottom = element.scrollHeight - element.clientHeight;
      const remaining = targetBottom - element.scrollTop;
      if (remaining <= 0.75 || !motion.matches) {
        element.scrollTo({ top: element.scrollHeight, behavior: 'instant' });
        lastTop.current = element.scrollTop;
        followFrame.current = null;
        return;
      }
      const dt = Math.max(0, Math.min(64, now - previousTime));
      previousTime = now;
      const factor = 1 - Math.exp(-dt / 95);
      const step = Math.max(0.75, remaining * factor);
      element.scrollTo({ top: Math.min(targetBottom, element.scrollTop + step), behavior: 'instant' });
      lastTop.current = element.scrollTop;
      followFrame.current = requestAnimationFrame(glide);
    };
    followFrame.current = requestAnimationFrame(glide);
  }, [stopFollowMotion, updateFollow]);

  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    const sessionChanged = previousSession.current !== sessionId;
    previousSession.current = sessionId;
    if (sessionChanged) {
      pendingInitialSnap.current = true;
      lastSessionSwitchAt.current = performance.now();
    }
    const initialSnap = sessionChanged || (pendingInitialSnap.current && messages.length > 0);
    if (messages.length > 0) {
      if (pendingInitialSnap.current) lastSessionSwitchAt.current = performance.now();
      pendingInitialSnap.current = false;
    }
    // 发送新消息的这一帧让位给 jumpToBottom 平滑上推，避免 instant 硬切导致整个会话界面抖一下。
    if (!initialSnap && lastSend.current !== sendRevision) return;
    followLatest(element, initialSnap);
  }, [followLatest, messages, sendRevision, sessionId]);

  const jumpToBottom = useCallback((button?: HTMLButtonElement) => {
    const list = ref.current;
    if (!list) return;
    if (button) {
      button.dataset.activated = 'true';
      list.focus({ preventScroll: true });
    }
    if (returnFrame.current !== null) cancelAnimationFrame(returnFrame.current);
    stopFollowMotion();
    const distance = list.scrollHeight - list.clientHeight - list.scrollTop;
    const motion = window.matchMedia?.('(prefers-reduced-motion: no-preference)');
    if (distance <= 1 || !motion?.matches) {
      followLatest(list, true);
      setAnnouncement('At latest message');
      return;
    }

    following.current = false;
    locateHold.current = false;
    interrupted.current = false;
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
      // 按 ease-out 进度移动剩余距离：起步即响应、减速柔和，每次都以最新底部为目标。
      const eased = t * (2 - t);
      const remaining = list.scrollHeight - list.clientHeight - list.scrollTop;
      list.scrollTo({ top: list.scrollTop + remaining * (eased - previous) / (1 - previous), behavior: 'instant' });
      previous = eased;
      returnFrame.current = requestAnimationFrame(advance);
    };
    returnFrame.current = requestAnimationFrame(advance);
  }, [followLatest, stopFollowMotion]);

  // 用户主动展开/收起折叠面板视作滚动打断：离开贴底跟随，后续内容增高也不把视图拉回底部。
  const handleToggle = useCallback((segmentId: string) => {
    onToggle(segmentId);
    stopFollowMotion();
    following.current = false;
    locateHold.current = false;
    interrupted.current = true;
    if (returnFrame.current !== null) {
      cancelAnimationFrame(returnFrame.current);
      returnFrame.current = null;
    }
    const list = ref.current;
    if (list) {
      setShowJump(list.clientHeight > 0 && list.scrollHeight - list.scrollTop - list.clientHeight > list.clientHeight / 2);
    }
  }, [onToggle, stopFollowMotion]);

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
      interrupted.current = false;
      stopFollowMotion();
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
      stopFollowMotion();
      list.removeEventListener('wheel', interrupt);
      list.removeEventListener('pointerdown', interrupt);
      list.removeEventListener('keydown', interrupt);
    };
  }, [followLatest, stopFollowMotion, updateFollow]);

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
      .find(node => node.dataset.messageId === messageId
        || Boolean(node.dataset.messageIds?.split(' ').includes(messageId)));
    if (!row) return false;
    if (returnFrame.current !== null) {
      cancelAnimationFrame(returnFrame.current);
      returnFrame.current = null;
    }
    stopFollowMotion();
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
  }, [clearSearchHighlight, stopFollowMotion]);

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
          setAnnouncement(t("Couldn't find that message in this conversation"));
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
  }, [locateMessage, t]);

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
    let lastClientHeight = element.clientHeight;
    const observer = new ResizeObserver(() => {
      syncScrollbarWidth();
      const viewportResized = element.clientHeight !== lastClientHeight;
      lastClientHeight = element.clientHeight;
      // 切会话后的排版稳定期和非流式状态下直接瞬时贴底，避免触发 rAF 滑动导致上下抽搐。
      const instant =
        viewportResized ||
        !isStreamingRef.current ||
        performance.now() - lastSessionSwitchAt.current < 600;
      followLatest(element, false, instant);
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
      {!isMobile && <MessageRail listRef={ref} contentRef={contentRef} revision={messages} measureRef={railMeasure} onJump={locateMessage} />}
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
                actionMessageId={actionMessageId} undoing={undoing} onMessageAction={onMessageAction} onEdit={onEdit} />;
            }
            if (message.role === 'assistant') {
              const retryId = message === latestReplyTarget ? latestRetryMessageId : null;
              const turnRoot = message.attempt?.turnRoot;
              const showAttempt = Boolean(turnRoot && message.attempt && message.attempt.total > 1 && sessionId && onSwitchAttempt);
              const canSelect = Boolean(showAttempt && !archived && !isBusy && turnRoot === latestTurnRoot);
              return <AssistantRow key={message.id} message={message} onToggle={handleToggle}
                compacting={Boolean(message.streaming && compaction === 'running')}
                retrySessionId={retryId ? sessionId : null} retryMessageId={retryId} undoing={undoing} onRetry={onRetry}
                attemptSessionId={showAttempt ? sessionId : null}
                attemptCanSelect={canSelect}
                attemptArchived={archived}
                attemptDisabled={isBusy}
                switchingAttemptTargetId={turnRoot && switchingAttempt?.turnRoot === turnRoot ? switchingAttempt.targetId : null}
                attemptError={turnRoot ? (attemptErrors?.[turnRoot] ?? null) : null}
                onSwitchAttempt={onSwitchAttempt} />;
            }
            if (message.earlierCursor && sessionId) {
              return <EarlierRows key={message.id} cursor={message.earlierCursor} sessionId={sessionId} archived={archived} busy={isBusy} />;
            }
            const infoRetryId = message === latestReplyTarget ? latestRetryMessageId : null;
            const infoTurnRoot = message.retryable ? message.attempt?.turnRoot : undefined;
            const infoShowAttempt = Boolean(infoTurnRoot && message.attempt && message.attempt.total > 1 && sessionId && onSwitchAttempt);
            const infoCanSelect = Boolean(infoShowAttempt && !archived && !isBusy && infoTurnRoot === latestTurnRoot);
            return <InfoLine key={message.id} message={message}
              retrySessionId={infoRetryId ? sessionId : null} retryMessageId={infoRetryId} undoing={undoing} onRetry={onRetry}
              attemptSessionId={infoShowAttempt ? sessionId : null}
              attemptCanSelect={infoCanSelect}
              attemptArchived={archived}
              attemptDisabled={isBusy}
              switchingAttemptTargetId={infoTurnRoot && switchingAttempt?.turnRoot === infoTurnRoot ? switchingAttempt.targetId : null}
              attemptError={infoTurnRoot ? (attemptErrors?.[infoTurnRoot] ?? null) : null}
              onSwitchAttempt={onSwitchAttempt} />;
          })}
          {outgoing}
        </div>
      </div>
      <div className="jump-to-bottom">
        <SurfacePresence>
          {showJump && (
            <button type="button" aria-label={t('Scroll to bottom')}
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
