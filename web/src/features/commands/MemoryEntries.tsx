import { describeError, ErrorCode } from '../../shared/errors';
import { useEffect, useId, useMemo, useState, type KeyboardEvent } from 'react';
import { api, ApiError, newRequestId } from '../../api/client';
import type { MemoryPage as MemoryPageData, MemoryRow, MemorySearchResponse } from '../../types';
import { sortTopicsByEntries, topicLabels, type TopicListItem } from './commands';
import { usePanelRead } from './usePanelRead';
import { Highlight, literalPattern } from '../../shared/Highlight';
import { ConfirmPopover, type PopoverAlign } from '../../shared/ConfirmPopover';
import { useT } from '../../shared/i18n';
import { ChevronDownIcon, EditIcon, SearchIcon } from '../../shared/Icons';
import { MemoryDetail } from './MemoryDetail';
import { TopicSelect } from './TopicSelect';
import './topics.css';

const SEARCH_DEBOUNCE_MS = 250;
const SEARCH_MODES: Record<string, string> = {
  keyword: 'Keyword search',
  'keyword-fallback-keyword': 'Keyword search',
  'hybrid-fallback-keyword': 'Keyword search',
  'vector-fallback-keyword': 'Keyword search',
  hybrid: 'Semantic search',
  vector: 'Semantic search',
};

export function MemoryEditor({ entry, topic, topics, confirmAlign = 'start', onCancel, onSaved }: {
  entry?: MemoryRow; topic: string; topics?: TopicListItem[]; confirmAlign?: PopoverAlign; onCancel: (refresh: boolean) => void; onSaved: () => void;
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
  }, conflict && !!entry && !missing);
  const unavailable = missing || latest === null;
  const base = latest ?? entry;
  const trimmedTopic = name.trim();
  const topicChanged = !!base && trimmedTopic !== base.topic;
  const unchanged = !!base && text === base.text && !topicChanged;

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    if (busy) return;
    if (confirm) setConfirm(false);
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
      <button type="button" disabled={busy} onClick={() => onCancel(conflict || unavailable)}>{t('Cancel')}</button>
      <span className="confirm-anchor">
        <button type="button" disabled={busy || unavailable || (conflict && !latest) || !trimmedTopic || !text.trim() || unchanged}
          aria-expanded={confirm}
          onClick={() => setConfirm(open => !open)}>{t('Save')}</button>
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

type PageProps = {
  topic: string; topics?: TopicListItem[]; search: string; after: string; page: number;
  editing: string | null; setEditing: (id: string | null) => void;
  detailId: string | null; toggleDetail: (id: string) => void; onDeprecated: () => void;
  onOpenSource?: OpenSource;
  previous: () => void; next: (cursor: string) => void; changed: () => void;
};

function detailDomId(id: string): string {
  return `memory-detail-${encodeURIComponent(id)}`;
}

function MemoryPage({ topic, topics, search, after, page, editing, setEditing, detailId, toggleDetail, onDeprecated, onOpenSource, previous, next, changed }: PageProps) {
  const t = useT();
  const searching = search !== '';
  const { value, error, retry } = usePanelRead<MemoryPageData | MemorySearchResponse>(undefined, signal =>
    searching ? api.searchMemories(search, topic, signal) : api.memories(topic, '', after, signal));
  const rows = !value ? null : 'hits' in value ? value.hits : value.entries;
  const nextCursor = value && 'entries' in value ? value.next : null;
  const pattern = literalPattern(search, 'ascii');
  const topicTitleMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const item of topics ?? []) {
      const info = topicLabels(item.topic, item.title);
      map.set(item.topic, info.title);
    }
    return map;
  }, [topics]);
  return <>
    <div className="topics-scroll topics-reader-body" role="region" aria-label={t('Topic entries')} tabIndex={0}>
      {editing === '' && <MemoryEditor topic={topic} topics={topics} onCancel={() => setEditing(null)} onSaved={changed} />}
      {error ? <div role="alert">{error} <button type="button" onClick={retry}>{t('Retry')}</button></div>
        : !rows ? <p className="topics-notice" role="status">{searching ? t('Searching…') : t('Loading entries…')}</p>
        : !rows.length ? <p className="topics-notice">{searching ? t('No matching memories.') : t('No entries in this topic.')}</p>
        : <>
          {searching && value && 'hits' in value && (
            <p className="memory-search-summary">
              {rows.length === 1 ? t('1 result') : t('{count} results', { count: rows.length })} · {t(SEARCH_MODES[value.mode] ?? 'Search')}
            </p>
          )}
          <ul className="topics-entries">{rows.map(row => <li key={row.id}>
            {!topic && (() => {
              const label = topicTitleMap.get(row.topic) ?? row.topic;
              return <small title={label !== row.topic ? row.topic : undefined}>{label}</small>;
            })()}
            {editing === row.id ? <MemoryEditor entry={row} topic={row.topic} topics={topics}
              onCancel={refresh => { setEditing(null); if (refresh) retry(); }} onSaved={changed} />
              : <><p><Highlight text={row.text} pattern={pattern} /></p>
                <button type="button" disabled={editing !== null} aria-label={t('Details')}
                  aria-expanded={detailId === row.id}
                  aria-controls={detailId === row.id ? detailDomId(row.id) : undefined}
                  onClick={() => toggleDetail(row.id)}><ChevronDownIcon size={16} /></button>
                <button type="button" disabled={editing !== null} aria-label={t('Edit')}
                  onClick={() => setEditing(row.id)}><EditIcon size={16} /></button>
                {detailId === row.id && (
                  <MemoryDetail
                    key={row.id}
                    id={row.id}
                    domId={detailDomId(row.id)}
                    onDeprecated={onDeprecated}
                    onOpenSource={onOpenSource}
                  />
                )}</>}
          </li>)}</ul>
        </>}
    </div>
    {(page > 1 || nextCursor) && <nav className="memory-pages" aria-label={t('Memory pages')}>
      <button disabled={page === 1 || editing !== null} onClick={previous}>{t('Previous')}</button><span>{t('Page {page}', { page })}</span>
      <button disabled={!nextCursor || editing !== null} onClick={() => nextCursor && next(nextCursor)}>{t('Next')}</button>
    </nav>}
  </>;
}

export function MemoryEntries({ topic, topics, onChanged, onOpenSource }: {
  topic: string;
  topics?: TopicListItem[];
  onChanged: () => void;
  onOpenSource?: OpenSource;
}) {
  const t = useT();
  const [editing, setEditing] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [search, setSearch] = useState('');
  const [cursors, setCursors] = useState(['']);
  const [generation, setGeneration] = useState(0);
  const [notice, setNotice] = useState('');
  const [detailId, setDetailId] = useState<string | null>(null);
  const [deprecatedId, setDeprecatedId] = useState<string | null>(null);
  const after = cursors[cursors.length - 1];
  const pending = query.trim() !== search;

  // 语义检索按输入防抖：停笔后才请求，避免每个按键都触发一次检索。
  useEffect(() => {
    const next = query.trim();
    if (next === search) return;
    const timer = window.setTimeout(() => setSearch(next), SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [query, search]);

  // 已弃用的条目在详情关闭后才从列表消失，让弃用结果先在原处可见。
  function reloadAfterDeprecation() {
    setDeprecatedId(null);
    setGeneration(value => value + 1);
    setNotice(t('Memory deprecated.'));
  }

  function toggleDetail(id: string) {
    if (detailId === id) {
      if (deprecatedId !== null) reloadAfterDeprecation();
      setDetailId(null);
      return;
    }
    if (deprecatedId !== null) reloadAfterDeprecation();
    setDetailId(id);
  }

  return <>
    <div className="topics-toolbar">
      <label className="review-search topics-search">
        <SearchIcon size={16} />
        <input type="search" aria-label={t('Search memories')}
          placeholder={t('Search memories')} value={query} disabled={editing !== null} onChange={e => {
            setQuery(e.target.value); setCursors(['']); setNotice(''); setDetailId(null); setDeprecatedId(null);
          }} />
      </label>
      <button type="button" className="topics-all-btn" disabled={editing !== null}
        onClick={() => setEditing('')}>{t('Add memory')}</button>
    </div>
    {pending && <p className="memory-notice memory-search-pending" role="status">{t('Searching…')}</p>}
    {notice && <p className="memory-notice" role="status">{notice}</p>}
    <MemoryPage key={JSON.stringify([search, after, generation])} topic={topic} topics={topics} search={search} after={after}
      editing={editing} setEditing={setEditing} detailId={detailId} toggleDetail={toggleDetail}
      onOpenSource={onOpenSource}
      onDeprecated={() => { setDeprecatedId(detailId); onChanged(); }}
      page={cursors.length} previous={() => setCursors(v => v.slice(0, -1))}
      next={cursor => setCursors(v => [...v, cursor])} changed={() => {
        setEditing(null); setCursors(['']); setGeneration(v => v + 1); setNotice(t('Memory saved.')); onChanged();
      }} />
  </>;
}
