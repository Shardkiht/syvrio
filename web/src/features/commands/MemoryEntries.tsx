import { describeError, ErrorCode } from '../../shared/errors';
import { useId, useMemo, useState, useEffect, type KeyboardEvent } from 'react';
import { api, ApiError, newRequestId } from '../../api/client';
import type { MemoryRow } from '../../types';
import { sortTopicsByEntries, topicLabels, type TopicListItem } from './commands';
import { usePanelRead } from './usePanelRead';
import { Highlight } from '../../shared/Highlight';
import { ConfirmPopover, type PopoverAlign } from '../../shared/ConfirmPopover';
import { useT } from '../../shared/i18n';
import { ChevronDownIcon } from '../../shared/Icons';
import { MemoryDetail } from './MemoryDetail';
import { SurfacePresence } from '../../shared/SurfacePresence';
import { TopicSelect } from './TopicSelect';
import { hasTextSelection } from '../../shared/selection';
import './topics.css';

export function MemoryEditor({ entry, topic, topics, confirmAlign = 'start', onCancel, onSaved, onDirtyChange }: {
  entry?: MemoryRow; topic: string; topics?: TopicListItem[]; confirmAlign?: PopoverAlign; onCancel: (refresh: boolean) => void; onSaved: () => void; onDirtyChange?: (dirty: boolean) => void;
}) {
  const t = useT();
  const orderedTopics = useMemo(() => sortTopicsByEntries(topics ?? []), [topics]);
  const hasKnownTopics = orderedTopics.length > 0;
  const initialTopic = entry?.topic ?? topic;
  const knownInitial = !initialTopic || orderedTopics.some(item => item.topic === initialTopic);
  const [name, setName] = useState(initialTopic || orderedTopics[0]?.topic || '');
  const [customTopic, setCustomTopic] = useState(!hasKnownTopics || !knownInitial);
  const [text, setText] = useState(entry?.text ?? '');
  const [requestId] = useState(newRequestId);
  const [confirm, setConfirm] = useState(false);
  const [discardConfirm, setDiscardConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  const [missing, setMissing] = useState(false);
  const topicFieldId = useId();
  const { value: latest, error: loadError, retry } = usePanelRead(undefined, async signal => {
    try { return await api.memory(entry!.id, signal); }
    catch (err) {
      if (err instanceof ApiError && err.code === ErrorCode.MEMORY_UNAVAILABLE) return null;
      throw err;
    }
  }, conflict && !!entry && !missing, entry?.id);
  const unavailable = missing || latest === null;
  const base = latest ?? entry;
  const trimmedTopic = name.trim();
  const topicChanged = !!base && trimmedTopic !== base.topic;
  const unchanged = !!base && text === base.text && !topicChanged;
  const initialTopicName = initialTopic || orderedTopics[0]?.topic || '';
  const dirty = base ? !unchanged : (text.trim() !== '' || trimmedTopic !== initialTopicName);

  useEffect(() => { onDirtyChange?.(dirty); }, [dirty, onDirtyChange]);
  useEffect(() => () => { onDirtyChange?.(false); }, [onDirtyChange]);

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    if (busy) return;
    if (discardConfirm) setDiscardConfirm(false);
    else if (confirm) setConfirm(false);
    else if (dirty) setDiscardConfirm(true);
    else onCancel(conflict || unavailable);
  }

  async function save() {
    setBusy(true);
    setError('');
    try {
      if (base) {
        if (topicChanged) await api.editMemory(base.id, text, base.revision, trimmedTopic);
        else await api.editMemory(base.id, text, base.revision);
      } else {
        await api.addMemory(trimmedTopic, text, requestId);
      }
      onSaved();
    } catch (err) {
      if (entry && err instanceof ApiError && err.code === ErrorCode.MEMORY_CHANGED) {
        if (conflict) retry();
        else setConflict(true);
      } else if (err instanceof ApiError && err.code === ErrorCode.MEMORY_UNAVAILABLE) setMissing(true);
      else setError(describeError(err));
      setConfirm(false);
    } finally { setBusy(false); }
  }
  const matchesLatest = !!latest && text === latest.text && trimmedTopic === latest.topic;
  return <div className="memory-editor" onKeyDown={handleKeyDown}>
    {unavailable && <p role="alert">{t('This memory is no longer available to edit. You can copy your draft before closing.')}</p>}
    {conflict && !unavailable && <section className="memory-conflict">
      {latest ? <>
        <p role="alert">{t('This memory changed while you were editing.')} {matchesLatest
          ? t('Your draft already matches saved revision {revision}.', { revision: latest.revision })
          : t('Compare your draft with revision {revision} before saving.', { revision: latest.revision })}</p>
        <strong>{t('Latest saved text')}</strong>
        <p>{latest.text}</p>
      </> : loadError ? <>
        <p role="alert">{t('Could not load the latest text.')} {loadError}</p>
        <button type="button" onClick={retry}>{t('Retry loading')}</button>
      </> : <p role="status">{t('Memory changed. Loading the latest text…')}</p>}
    </section>}
    {hasKnownTopics && !customTopic ? (
      <div className="memory-topic-field">
        <label htmlFor={topicFieldId}>{t('Topic')}</label>
        <TopicSelect
          id={topicFieldId}
          ariaLabel={t('Topic')}
          value={name}
          options={orderedTopics}
          disabled={confirm || busy}
          allowNew
          onChange={setName}
          onCreateNew={() => {
            setCustomTopic(true);
            setName('');
          }}
        />
      </div>
    ) : (
      <label>
        <span>{t('Topic')}</span>
        <div className="memory-topic-custom">
          <input
            autoFocus={!entry || customTopic}
            value={name}
            disabled={confirm || busy}
            placeholder={t('e.g. 饮食或分类/主题')}
            onChange={e => setName(e.target.value)}
          />
          {hasKnownTopics && (
            <button
              type="button"
              disabled={confirm || busy}
              onClick={() => {
                setCustomTopic(false);
                setName(orderedTopics.some(item => item.topic === initialTopic) ? initialTopic : orderedTopics[0].topic);
              }}
            >
              {t('Existing')}
            </button>
          )}
        </div>
      </label>
    )}
    <label><span className="memory-text-label">{t('Memory text')}</span><textarea autoFocus={!!entry} rows={4} value={text} readOnly={confirm}
      onChange={e => setText(e.target.value)} /></label>
    {error && <p role="alert">{error}</p>}
    <div className="memory-editor-actions">
      <span className="confirm-anchor">
        <button type="button" disabled={busy} aria-expanded={discardConfirm} onClick={() => {
          if (dirty) setDiscardConfirm(open => !open);
          else onCancel(conflict || unavailable);
        }}>{t('Cancel')}</button>
        <ConfirmPopover
          open={discardConfirm}
          onDismiss={() => setDiscardConfirm(false)}
          busy={busy}
          placement="bottom"
          align={confirmAlign}
          ariaLabel={t('Confirm discard changes')}
        >
          <p>{t('Discard unsaved changes?')}</p>
          <div className="confirm-popover-actions">
            <button type="button" autoFocus disabled={busy} onClick={() => setDiscardConfirm(false)}>{t('Back')}</button>
            <button type="button" className="is-danger" disabled={busy} onClick={() => {
              setDiscardConfirm(false);
              onCancel(conflict || unavailable);
            }}>{t('Discard changes')}</button>
          </div>
        </ConfirmPopover>
      </span>
      <span className="confirm-anchor">
        <button type="button" disabled={busy || unavailable || (conflict && !latest) || !trimmedTopic || !text.trim() || unchanged}
          aria-expanded={entry ? confirm : undefined}
          onClick={() => {
            if (entry) setConfirm(open => !open);
            else void save();
          }}>{t('Save')}</button>
        <ConfirmPopover
          open={confirm}
          onDismiss={() => setConfirm(false)}
          busy={busy}
          placement="bottom"
          align={confirmAlign}
          role="group"
          ariaLabel={t('Confirm save')}
        >
          <p>{entry ? t('Save this change to the existing memory?') : t('Add this memory to {topic}?', { topic: name })}</p>
          <div className="confirm-popover-actions">
            <button type="button" autoFocus disabled={busy} onClick={() => setConfirm(false)}>{t('Back')}</button>
            <button type="button" className="is-primary" disabled={busy} onClick={() => void save()}>{busy ? t('Saving…') : t('Confirm save')}</button>
          </div>
        </ConfirmPopover>
      </span>
    </div>
  </div>;
}

type OpenSource = (sessionId: string, messageId: string, options?: { archived?: boolean; title?: string }) => void;

function detailDomId(id: string): string {
  return `memory-detail-${encodeURIComponent(id)}`;
}

function handleEditableKeyDown(event: KeyboardEvent<HTMLDivElement>, onActivate: () => void) {
  if (event.key !== 'Enter' && event.key !== ' ') return;
  event.preventDefault();
  onActivate();
}

/** 单条记忆：点击正文原地编辑，⌄ 用 SurfacePresence 平滑展开详情。 */
function MemoryEntryRow({
  row, topics, pattern, editing, anyEditing, onStartEdit, onCancelEdit, onSaved, onDirtyChange,
  detailOpen, onToggleDetail, onDeprecated, onOpenSource, topicTitle,
}: {
  row: MemoryRow;
  topics?: TopicListItem[];
  pattern: RegExp | null;
  editing: boolean;
  anyEditing: boolean;
  onStartEdit: () => void;
  onCancelEdit: (refresh: boolean) => void;
  onSaved: () => void;
  onDirtyChange?: (dirty: boolean) => void;
  detailOpen: boolean;
  onToggleDetail: () => void;
  onDeprecated: () => void;
  onOpenSource?: OpenSource;
  topicTitle?: string;
}) {
  const t = useT();
  return (
    <li className="topics-entry" data-memory-id={row.id}>
      {topicTitle && <small>{topicTitle}</small>}
      {editing ? (
        <MemoryEditor entry={row} topic={row.topic} topics={topics} confirmAlign="end"
          onCancel={onCancelEdit} onSaved={onSaved} onDirtyChange={onDirtyChange} />
      ) : (
        <>
          <div
            role="button"
            tabIndex={0}
            className="topics-entry-editable"
            aria-label={t('Edit')}
            onClick={() => { if (!hasTextSelection()) onStartEdit(); }}
            onKeyDown={event => handleEditableKeyDown(event, onStartEdit)}
          >
            <p><Highlight text={row.text} pattern={pattern} /></p>
          </div>
          <button
            type="button"
            className="topics-entry-toggle"
            disabled={anyEditing}
            aria-label={t('Details')}
            aria-expanded={detailOpen}
            aria-controls={detailOpen ? detailDomId(row.id) : undefined}
            onClick={onToggleDetail}
          >
            <ChevronDownIcon size={16} />
          </button>
          <SurfacePresence>
            {detailOpen ? (
              <div key="detail" className="topics-detail-collapse">
                <div className="topics-detail-collapse-clip">
                  <MemoryDetail
                    key={row.id}
                    id={row.id}
                    domId={detailDomId(row.id)}
                    onDeprecated={onDeprecated}
                    onOpenSource={onOpenSource}
                  />
                </div>
              </div>
            ) : null}
          </SurfacePresence>
        </>
      )}
    </li>
  );
}

/** 记忆行列表：主题卡片与搜索结果分组共用，同一时间只允许一条处于编辑态。 */
export function MemoryRows({
  rows, topics, pattern, editingId, onStartEdit, onCancelEdit, onSaved, onDirtyChange,
  detailId, onToggleDetail, onDeprecated, onOpenSource, showTopic = false,
}: {
  rows: MemoryRow[];
  topics?: TopicListItem[];
  pattern: RegExp | null;
  editingId: string | null;
  onStartEdit: (id: string) => void;
  onCancelEdit: (refresh: boolean) => void;
  onSaved: () => void;
  onDirtyChange?: (dirty: boolean) => void;
  detailId: string | null;
  onToggleDetail: (id: string) => void;
  onDeprecated: (id: string) => void;
  onOpenSource?: OpenSource;
  showTopic?: boolean;
}) {
  const topicTitles = useMemo(() => {
    const map = new Map<string, string>();
    for (const item of topics ?? []) map.set(item.topic, topicLabels(item.topic, item.title).title);
    return map;
  }, [topics]);
  return (
    <ul className="topics-entries">
      {rows.map(row => (
        <MemoryEntryRow
          key={row.id}
          row={row}
          topics={topics}
          pattern={pattern}
          editing={editingId === row.id}
          anyEditing={editingId !== null}
          onStartEdit={() => onStartEdit(row.id)}
          onCancelEdit={onCancelEdit}
          onSaved={onSaved}
          onDirtyChange={onDirtyChange}
          detailOpen={detailId === row.id}
          onToggleDetail={() => onToggleDetail(row.id)}
          onDeprecated={() => onDeprecated(row.id)}
          onOpenSource={onOpenSource}
          topicTitle={showTopic ? (topicTitles.get(row.topic) ?? row.topic) : undefined}
        />
      ))}
    </ul>
  );
}
