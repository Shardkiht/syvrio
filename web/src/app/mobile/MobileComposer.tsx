import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { CloseIcon, PlusIcon, SendStopIcon } from '../../shared/Icons';
import { isComposing } from '../../shared/shortcuts';
import { SurfacePresence } from '../../shared/SurfacePresence';
import {
  memo,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type MutableRefObject,
  type RefObject,
} from 'react';
import type { AttachmentPolicy, CommandInfo, CompactionPhase, ContextUsage, HealthResponse } from '../../types';
import { canOpenDuringSelection, isCommandLine, suggestionsFor, type Suggestion } from '../../features/commands/commands';
import { CommandSuggestions } from '../../features/commands/CommandUI';
import { DraftAttachmentIcon, isPreviewableImageFile } from '../../features/chat/AttachmentImage';
import type { ComposerDraft } from '../../features/chat/Composer';
import { ComposerControls } from '../../features/chat/ComposerControls';
import type { MeterReading } from '../../features/chat/ContextMeter';
import { clipboardFiles, uniqueDraftFiles } from '../../features/chat/draftAttachments';
import { schedulePersist } from '../../features/chat/drafts';
import { QueuedStrip, type QueuedMessage } from '../../features/chat/QueuedStrip';

export interface MobileComposerProps {
  sessionId?: string | null;
  drafts?: Map<string | null, ComposerDraft>;
  busy: boolean;
  stopping?: boolean;
  checkingSelection?: boolean;
  onSendAfterSelection?: (text: string, files: readonly File[], handedOff: () => void) => Promise<void>;
  newChat?: boolean;
  contextUsage?: ContextUsage | null;
  meterReading?: MutableRefObject<MeterReading | null>;
  compaction?: CompactionPhase | null;
  attachmentPolicy?: AttachmentPolicy;
  pickerRef?: RefObject<HTMLInputElement>;
  openFiles?: () => void;
  onSend: (text: string, files?: File[]) => void;
  onInsert?: (text: string) => Promise<boolean>;
  queued?: QueuedMessage[];
  queuePaused?: boolean;
  onRemoveQueued?: (turnId: number) => Promise<void>;
  onEditQueued?: (turnId: number, text: string) => Promise<void>;
  onPromoteQueued?: (turnId: number) => Promise<void>;
  onResumeQueued?: () => Promise<void>;
  undoDraft?: string;
  onUndoDraftApplied?: () => void;
  onStop: () => void;
  catalog?: CommandInfo[];
  focusSignal?: number;
  onInputMount?: (input: HTMLTextAreaElement) => void;
  health?: HealthResponse | null;
  onOpenMoreModels?: () => void;
  onSettingsChanged?: () => void;
  /** 输入框只填了 “/” 时点击发送可改为打开命令面板。 */
  onOpenCommands?: () => void;
}

function formatPercent(value: number) {
  return value > 0 && value < 1 ? '<1%' : `${Math.floor(value)}%`;
}

// 移动端原生输入底座：复用草稿、附件、命令补全与队列等业务契约，JSX 与交互按触屏习惯独立实现。
export const MobileComposer = memo(function MobileComposer({
  sessionId = null,
  drafts,
  busy,
  stopping = false,
  checkingSelection = false,
  onSendAfterSelection,
  contextUsage,
  compaction = null,
  pickerRef,
  attachmentPolicy,
  openFiles,
  onSend,
  onInsert,
  queued = [],
  queuePaused = false,
  onRemoveQueued,
  onEditQueued,
  onPromoteQueued,
  onResumeQueued,
  undoDraft,
  onUndoDraftApplied,
  onStop,
  catalog = [],
  focusSignal = 0,
  onInputMount,
  health,
  onOpenMoreModels,
  onSettingsChanged,
  onOpenCommands,
}: MobileComposerProps) {
  const t = useT();
  const [value, setValue] = useState(() => drafts?.get(sessionId)?.text ?? '');
  const [files, setFiles] = useState<File[]>(() => drafts?.get(sessionId)?.files ?? []);
  const currentFiles = useRef(files);
  useLayoutEffect(() => { currentFiles.current = files; }, [files]);
  const previousId = useRef(sessionId);
  useLayoutEffect(() => {
    if (!drafts) return;
    // 首次发送取得会话 ID，或归档时将未完成的输入移回空视图，均复用已挂载的输入框。
    if (previousId.current !== sessionId) drafts.delete(previousId.current);
    previousId.current = sessionId;
    if (value || files.length) drafts.set(sessionId, { text: value, files });
    else drafts.delete(sessionId);
    schedulePersist(drafts);
  }, [drafts, files, sessionId, value]);
  const comparingFiles = useRef(false);
  const pendingSelections = useRef<File[][]>([]);
  const [checkingFiles, setCheckingFiles] = useState(false);
  const [fileError, setFileError] = useState('');
  const localPicker = useRef<HTMLInputElement>(null);
  const picker = pickerRef ?? localPicker;
  const deferredSend = useRef(false);
  const [waitingToSend, setWaitingToSend] = useState(false);
  const [index, setIndex] = useState(-1);
  const [commandHint, setCommandHint] = useState('');
  const [settingsError, setSettingsError] = useState('');
  const [dismissed, setDismissed] = useState(false);
  const ref = useRef<HTMLTextAreaElement>(null);
  const lastFocusSignal = useRef(focusSignal);
  useLayoutEffect(() => {
    if (ref.current) onInputMount?.(ref.current);
  }, [onInputMount]);

  // 16px 输入框随内容自适应增高：只观察宽度变化，避免写入高度再次触发观察器。
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    const fit = () => {
      element.style.height = '';
      const borders = element.offsetHeight - element.clientHeight;
      const needed = element.scrollHeight + borders;
      const style = window.getComputedStyle(element);
      const max = Number.parseFloat(style.maxHeight) || 200;
      // 加 1 用于吸收行高的亚像素舍入误差，避免每次按键都让输入框增高一个像素。
      if (needed > element.offsetHeight + 1) {
        element.style.height = `${Math.min(needed, max)}px`;
      }
      element.style.overflowY = needed > max ? 'auto' : 'hidden';
    };
    fit();
    let width = element.clientWidth;
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => {
      if (element.clientWidth === width) return;
      width = element.clientWidth;
      fit();
    });
    observer?.observe(element);
    return () => observer?.disconnect();
  }, [value]);

  useEffect(() => {
    if (focusSignal !== lastFocusSignal.current) {
      lastFocusSignal.current = focusSignal;
      ref.current?.focus({ preventScroll: true });
    }
  }, [focusSignal]);

  useEffect(() => {
    if (undoDraft === undefined) return;
    if (undoDraft) {
      setValue((current) => {
        const existing = current.trimEnd();
        return existing ? `${existing}\n\n${undoDraft}` : undoDraft;
      });
    }
    onUndoDraftApplied?.();
  }, [undoDraft, onUndoDraftApplied]);

  const suggestions = suggestionsFor(value, catalog);
  const showSuggestions = !dismissed && suggestions.length > 0;
  const active = suggestions[index];

  const applyCompletion = (suggestion: Suggestion) => {
    setValue(suggestion.insert);
    setCommandHint('');
    setIndex(-1);
    setDismissed(false);
    ref.current?.focus();
    ref.current?.setSelectionRange(suggestion.insert.length, suggestion.insert.length);
  };

  const addFiles = async (selection: File[]) => {
    if (deferredSend.current || !selection.length) return;
    if (!attachmentPolicy) {
      setFileError(t('Connect to the backend before attaching files.'));
      return;
    }
    pendingSelections.current.push(selection);
    if (comparingFiles.current) return;
    comparingFiles.current = true;
    let draft = currentFiles.current;
    try {
      for (let next = pendingSelections.current.shift(); next; next = pendingSelections.current.shift()) {
        try {
          const result = uniqueDraftFiles([...draft, ...next], attachmentPolicy);
          if (Array.isArray(result)) draft = result;
          else {
            setCheckingFiles(true);
            draft = await result;
          }
          currentFiles.current = draft;
          setFiles(draft);
          setFileError('');
        } catch (error) {
          setFileError(describeError(error));
        }
      }
    } finally {
      comparingFiles.current = false;
      setCheckingFiles(false);
    }
  };

  const submit = () => {
    if (deferredSend.current || comparingFiles.current) return;
    const text = value.trim();
    if (!text && !files.length) return;
    if (isCommandLine(text)) {
      const matches = suggestionsFor(text, catalog);
      if (text === '/' && onOpenCommands) {
        onOpenCommands();
        return;
      }
      if (text === '/' || (matches.length && !matches.some(row => row.key === text.slice(1).toLowerCase()))) {
        setCommandHint(t('Complete the command before sending.'));
        return;
      }
    }
    if (checkingSelection && !canOpenDuringSelection(text)) {
      if (!onSendAfterSelection || isCommandLine(text)) return;
      deferredSend.current = true;
      setWaitingToSend(true);
      let handedOff = false;
      const release = () => { deferredSend.current = false; setWaitingToSend(false); };
      void onSendAfterSelection(text, files, () => {
        handedOff = true;
        drafts?.delete(sessionId);
        setValue('');
        setFiles([]);
        setFileError('');
        release();
      }).finally(() => {
        if (!handedOff) release(); // 绑定失败或被后续请求取代时，保留当前草稿。
      });
      return;
    }
    if (files.length && !isCommandLine(text)) {
      onSend(text, files);
      setFiles([]);
      setFileError('');
    } else onSend(text);
    setValue('');
    setDismissed(false);
    setIndex(-1);
  };

  const insert = async () => {
    if (checkingSelection || comparingFiles.current) return;
    if (files.length) {
      setFileError(t('Press Enter to send these attachments with the next message.'));
      return;
    }
    const text = value.trim();
    if (!text || isCommandLine(text) || !onInsert) return;
    // 立即清空输入框并交由外层乐观展示到对话流；允许在等待安全边界期间连续插入多条。
    setValue('');
    drafts?.delete(sessionId);
    const ok = await onInsert(text);
    if (!ok) setValue((draft) => (draft === '' ? text : draft));
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // 中日文输入法组词期间不能触发快捷键。
    if (isComposing(event)) return;
    // 外接键盘保留 Ctrl+Enter 插入或发送；普通 Enter 在移动端交给输入框自然换行。
    if (event.key === 'Enter' && event.ctrlKey && !event.shiftKey && !isCommandLine(value)) {
      event.preventDefault();
      if (busy) void insert();
      else submit();
      return;
    }
    if (!showSuggestions) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setIndex((current) => Math.min(current + 1, suggestions.length - 1));
      return;
    }
    if (event.key === 'ArrowUp') {
      event.preventDefault();
      setIndex((current) => Math.max(current - 1, 0));
      return;
    }
    if (event.key === 'Tab') {
      event.preventDefault();
      applyCompletion(active ?? suggestions[0]);
      return;
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      setDismissed(true);
    }
  };

  const hasDraft = Boolean(value.trim() || files.length);
  const commandDraft = isCommandLine(value);
  // 忙碌且输入为空时主按钮保持停止；有草稿时主按钮让位给排队按钮与独立停止按钮。
  const showStop = busy && !hasDraft;
  const queueDisabled = waitingToSend
    || checkingFiles
    || (commandDraft ? (checkingSelection && !canOpenDuringSelection(value)) : checkingSelection);
  const primaryDisabled = showStop
    ? (stopping || waitingToSend || checkingSelection)
    : (waitingToSend
      || checkingFiles
      || !hasDraft
      || (busy
        ? (commandDraft
          ? (checkingSelection && !canOpenDuringSelection(value))
          : checkingSelection)
        : (checkingSelection && !canOpenDuringSelection(value) && (!onSendAfterSelection || commandDraft))));
  const primaryLabel = showStop
    ? (stopping ? t('Stopping') : t('Stop'))
    : (busy ? (commandDraft ? t('Run') : t('Queue message')) : t('Send'));
  const percent = contextUsage && contextUsage.limit > 0
    ? Math.min(100, 100 * contextUsage.used / contextUsage.limit)
    : 0;
  const contextDetail = contextUsage && percent > 0
    ? t('{used} / {limit} tokens ({percent})', {
      used: contextUsage.used.toLocaleString(),
      limit: contextUsage.limit.toLocaleString(),
      percent: formatPercent(percent),
    })
    : '';

  return (
    <section
      className="m-composer-dock"
      data-testid="mobile-composer"
      onPaste={(event) => {
        const selection = clipboardFiles(event.clipboardData);
        if (selection.length) {
          event.preventDefault();
          void addFiles(selection);
        }
      }}
    >
      <QueuedStrip
        items={queued}
        paused={queuePaused}
        busy={busy}
        disabled={checkingSelection}
        onEdit={onEditQueued}
        onInsert={onPromoteQueued}
        onRemove={onRemoveQueued}
        onResume={onResumeQueued}
      />
      <SurfacePresence>
        {showSuggestions && suggestions.length > 0 && (
          <CommandSuggestions suggestions={suggestions} index={index} onPick={applyCompletion} />
        )}
      </SurfacePresence>
      {fileError && <div className="m-composer-error" role="alert">{fileError}</div>}
      {settingsError && <div className="m-composer-error" role="alert">{settingsError}</div>}
      {commandHint && <div className="m-composer-status" role="status">{commandHint}</div>}
      {waitingToSend && <div className="m-composer-status" role="status">{t('Waiting to send…')}</div>}
      <div className="m-composer-box">
        <input
          ref={picker}
          type="file"
          multiple
          hidden
          disabled={!attachmentPolicy || waitingToSend || checkingFiles}
          aria-label={t('Select attachments')}
          accept={attachmentPolicy?.extensions.join(',')}
          onChange={(event) => {
            const selection = Array.from(event.target.files ?? []);
            event.target.value = '';
            void addFiles(selection);
          }}
        />
        {files.length > 0 && (
          <ul className="m-composer-attachments" aria-label={t('Attachments')}>
            {files.map((file, position) => {
              const imageFile = isPreviewableImageFile(file);
              const extension = file.name.match(/^.+(\.[a-z0-9]{1,10})$/i)?.[1] ?? '';
              const stem = file.name.slice(0, file.name.length - extension.length);
              return (
                <li
                  className={`m-composer-attachment${imageFile ? ' is-image' : ''}`}
                  title={imageFile ? file.name : undefined}
                  key={position}
                >
                  <DraftAttachmentIcon file={file} />
                  {!imageFile && (
                    <span className="m-composer-attachment-name" title={file.name}>
                      <bdi>{stem}</bdi>{extension}
                    </span>
                  )}
                  <button
                    type="button"
                    className="m-composer-attachment-remove"
                    disabled={waitingToSend || checkingFiles}
                    aria-label={t('Remove {name}', { name: file.name })}
                    onClick={() => setFiles(current => current.filter((_, currentIndex) => currentIndex !== position))}
                  >
                    <CloseIcon size={14} />
                  </button>
                </li>
              );
            })}
          </ul>
        )}
        <textarea
          ref={ref}
          className="m-composer-input"
          value={value}
          readOnly={waitingToSend}
          rows={1}
          aria-label={t('Message')}
          data-testid="composer-input"
          placeholder={t('Message Syvrio')}
          enterKeyHint="enter"
          onChange={(event) => {
            setValue(event.target.value);
            setCommandHint('');
            setSettingsError('');
            setDismissed(false);
            setIndex(-1);
          }}
          onKeyDown={onKeyDown}
        />
        <div className="m-composer-toolbar">
          <div className="m-composer-tools">
            <button
              type="button"
              className="m-composer-attach"
              disabled={!attachmentPolicy || waitingToSend || checkingFiles}
              aria-label={t('Attach files')}
              onClick={openFiles ?? (() => picker.current?.click())}
            >
              <PlusIcon size={20} />
            </button>
            {health && (
              <ComposerControls
                health={health}
                onOpenMoreModels={onOpenMoreModels}
                onSettingsChanged={onSettingsChanged}
                onError={setSettingsError}
              />
            )}
            {contextUsage && percent > 0 && (
              <span
                className="m-composer-ctx"
                data-compaction={compaction ?? undefined}
                title={contextDetail}
                aria-label={t('Context estimate: {detail}', { detail: contextDetail })}
              >
                {formatPercent(percent)}
              </span>
            )}
          </div>
          <div className="m-composer-submit-group">
            {busy && hasDraft ? (
              <>
                <button
                  type="button"
                  className="m-composer-queue-btn"
                  disabled={queueDisabled}
                  onClick={submit}
                >
                  {commandDraft ? t('Run') : t('Queue message')}
                </button>
                <button
                  type="button"
                  className="m-composer-send m-composer-stop"
                  onClick={onStop}
                  disabled={stopping || waitingToSend || checkingSelection}
                  aria-label={stopping ? t('Stopping') : t('Stop')}
                >
                  <SendStopIcon busy />
                </button>
              </>
            ) : (
              <button
                type="button"
                className="m-composer-send"
                onClick={showStop ? onStop : submit}
                disabled={primaryDisabled}
                aria-label={primaryLabel}
              >
                <SendStopIcon busy={showStop} />
              </button>
            )}
          </div>
        </div>
      </div>
    </section>
  );
});