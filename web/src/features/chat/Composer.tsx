import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { memo, useEffect, useLayoutEffect, useRef, useState, type MutableRefObject, type RefObject, type KeyboardEvent } from 'react';
import { canOpenDuringSelection, isCommandLine, suggestionsFor, type Suggestion } from '../commands/commands';
import { isComposing } from '../../shared/shortcuts';
import type { AttachmentPolicy, CommandInfo, CompactionPhase, ContextUsage, HealthResponse } from '../../types';
import { ContextMeter, type MeterReading } from './ContextMeter';
import { ComposerControls } from './ComposerControls';
import { QueuedStrip, type QueuedMessage } from './QueuedStrip';
import { CommandSuggestions } from '../commands/CommandUI';
import { SurfacePresence } from '../../shared/SurfacePresence';
import { clipboardFiles, uniqueDraftFiles } from './draftAttachments';
import { schedulePersist } from './drafts';
import { DraftAttachmentIcon, isPreviewableImageFile } from './AttachmentImage';
import { PaperclipIcon, SendStopIcon } from '../../shared/Icons';

export type ComposerDraft = { text: string; files: File[] };

// 流式回复期间输入框不应随聊天状态重绘：App 传入的回调保持稳定后，
// 只有进度、队列、上下文用量等真正变化时才重新渲染。
export const Composer = memo(function Composer({
  sessionId = null,
  drafts,
  busy,
  stopping = false,
  checkingSelection = false,
  onSendAfterSelection,
  newChat = false,
  contextUsage,
  meterReading,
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
}: {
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
}) {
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
  // 窄屏（手机）布局判定与 App.tsx 一致：max-width 767px。
  const [narrow, setNarrow] = useState(() =>
    typeof window !== 'undefined' && Boolean(window.matchMedia?.('(max-width: 767px)').matches),
  );
  useEffect(() => {
    const media = typeof window === 'undefined' ? null : window.matchMedia?.('(max-width: 767px)') as
      | (MediaQueryList & { addListener?: (fn: () => void) => void; removeListener?: (fn: () => void) => void })
      | undefined;
    if (!media) return;
    const onChange = () => setNarrow(media.matches);
    const useModern = typeof media.addEventListener === 'function';
    if (useModern) media.addEventListener('change', onChange);
    else if (typeof media.addListener === 'function') media.addListener(onChange);
    setNarrow(media.matches);
    return () => {
      if (useModern) media.removeEventListener('change', onChange);
      else if (typeof media.removeListener === 'function') media.removeListener(onChange);
    };
  }, []);
  const ref = useRef<HTMLTextAreaElement>(null);
  const lastFocusSignal = useRef(focusSignal);
  useLayoutEffect(() => {
    if (ref.current) onInputMount?.(ref.current);
  }, [onInputMount]);

  // 从当前布局的默认高度开始测量，内容放不下时再增高。
  // overflow-y 也由同一测量值控制，空闲输入框无需显示滚动条。
  // 在 border-box 下直接取 scrollHeight 作高度会漏算边距，留下 1 至 2 像素溢出，
  // 导致滚动条轨道一直可见。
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
    // 侧栏开关或设备旋转会改变宽度和换行。只观察宽度，避免写入高度再次触发观察器。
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
    if (checkingSelection && event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      if (!event.ctrlKey && !event.metaKey) submit();
      return;
    }
    if (event.key === 'Enter' && event.ctrlKey && !event.shiftKey && !isCommandLine(value)) {
      event.preventDefault();
      if (busy) void insert();
      else submit();
      return;
    }
    if (showSuggestions) {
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
        return;
      }
      if (event.key === 'Enter' && !event.shiftKey && active) {
        event.preventDefault();
        if (value.trim().toLowerCase() === active.insert.trim().toLowerCase()) submit();
        else applyCompletion(active);
        return;
      }
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  };

  const hasDraft = Boolean(value.trim() || files.length);
  const commandDraft = isCommandLine(value);
  // 回复过程中输入框一旦有草稿，主按钮即变回纸飞机并默认排入队列；清空草稿后自动恢复为停止方块。
  const showStop = busy && !hasDraft;
  // 窄屏（手机）下主按钮回到队列态时另留一个独立停止入口，避免进行中的回复没有停止按钮。
  const showStopEntry = busy && hasDraft && narrow;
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

  return (
    <div className="composer" onPaste={event => {
      const selection = clipboardFiles(event.clipboardData);
      if (selection.length) {
        event.preventDefault();
        void addFiles(selection);
      }
    }}>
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
      {files.length > 0 && (
        <ul className="attachment-list" aria-label={t('Attachments')}>
          {files.map((file, index) => {
            const imageFile = isPreviewableImageFile(file);
            const extension = file.name.match(/^.+(\.[a-z0-9]{1,10})$/i)?.[1] ?? '';
            const stem = file.name.slice(0, file.name.length - extension.length);
            return (
              <li
                className={imageFile ? 'attachment-preview attachment-preview-image' : 'attachment-preview'}
                title={imageFile ? file.name : undefined}
                key={index}
              >
                <DraftAttachmentIcon file={file} />
                {!imageFile && (
                  <span className="attachment-name" title={file.name}>
                    <bdi className="attachment-stem">{stem}</bdi>{extension}
                  </span>
                )}
                <button type="button" className="attachment-remove" disabled={waitingToSend || checkingFiles}
                  aria-label={t('Remove {name}', { name: file.name })}
                  onClick={() => setFiles(current => current.filter((_, position) => position !== index))}>
                  <span aria-hidden="true">×</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {fileError && <div className="progress" role="alert"><span>{fileError}</span></div>}
      {commandHint && <div className="progress" role="status"><span>{commandHint}</span></div>}
      {settingsError && <div className="progress" role="alert"><span>{settingsError}</span></div>}
      <div className="composer-lane">
        <SurfacePresence>
          {showSuggestions && suggestions.length > 0 && <CommandSuggestions
            suggestions={suggestions} index={index} onPick={applyCompletion} />}
        </SurfacePresence>
        <div className="composer-card">
          <input ref={picker} type="file" multiple hidden disabled={!attachmentPolicy || waitingToSend || checkingFiles} aria-label={t('Select attachments')}
            accept={attachmentPolicy?.extensions.join(',')}
            onChange={event => {
              const selection = Array.from(event.target.files ?? []);
              event.target.value = '';
              void addFiles(selection);
            }} />
          <textarea
            ref={ref}
            value={value}
            readOnly={waitingToSend}
            rows={2}
            aria-label={t('Message')}
            data-testid="composer-input"
            placeholder={t('Message Syvrio')}
            onChange={(event) => {
              setValue(event.target.value);
              setCommandHint('');
              setSettingsError('');
              setDismissed(false);
              setIndex(-1);
            }}
            onKeyDown={onKeyDown}
          />
          <div className="composer-bar">
            <div className="composer-left">
              <button type="button" className="icon-button composer-attach"
                disabled={!attachmentPolicy || waitingToSend || checkingFiles} aria-label={t('Attach files')} onClick={openFiles ?? (() => picker.current?.click())}>
                <PaperclipIcon size={16} />
              </button>
              {health && (
                <ComposerControls
                  health={health}
                  onOpenMoreModels={onOpenMoreModels}
                  onSettingsChanged={onSettingsChanged}
                  onError={setSettingsError}
                />
              )}
            </div>
            <div className="composer-actions">
              <ContextMeter reading={meterReading} usage={contextUsage} newChat={newChat} compaction={compaction} />
              {showStopEntry && (
                <button type="button" className="stop" onClick={onStop}
                  disabled={stopping || waitingToSend || checkingSelection}
                  aria-label={stopping ? t('Stopping') : t('Stop')}>
                  <SendStopIcon busy />
                </button>
              )}
              <button type="button" className={showStop ? 'stop' : 'send'} onClick={showStop ? onStop : submit}
                disabled={primaryDisabled}
                aria-label={primaryLabel}>
                <SendStopIcon busy={showStop} />
              </button>
            </div>
          </div>
        </div>
      </div>
      <div className="composer-hint">{waitingToSend ? t('Waiting to send…') : t('Enter to send or queue · Ctrl+Enter to insert')}</div>
    </div>
  );
});
