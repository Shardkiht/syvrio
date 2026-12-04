import { useLayoutEffect, useRef, useState } from 'react';
import { usePanelRead } from './usePanelRead';
import type { TopicListItem } from './commands';
import { MemoryEntries } from './MemoryEntries';
import { SoulEditor } from './SoulEditor';
import { CommandDialog, moveOption } from './CommandUI';
import { ArrowUpIcon, FileIcon, SearchIcon } from '../../shared/Icons';
import { Highlight, literalPattern } from '../../shared/Highlight';
import './topics.css';

function topicLabels(topic: string, title?: string) {
  const path = topic;
  const slash = path.lastIndexOf('/');
  return {
    path,
    category: slash < 0 ? '' : path.slice(0, slash),
    title: title?.trim() || path.slice(slash + 1),
  };
}

function entryCount(n: number) {
  return n === 1 ? '1 entry' : `${n} entries`;
}

function ReadError({ label, detail, retry }: { label: string; detail: string; retry: () => void }) {
  return (
    <div className="topics-error">
      <p role="alert">{label}{detail && ` ${detail}`}</p>
      <button type="button" onClick={(event) => {
        event.currentTarget.closest<HTMLElement>('[role="dialog"]')?.focus();
        retry();
      }}>Retry</button>
    </div>
  );
}

type DocumentSubview = { kind: 'memories'; topic: string } | { kind: 'soul' };

export function TopicBrowser({ initialTopics, initialTopic, readTopics, loading, loadError, onRetryTopics, onOpenDocument, onClose }: {
  initialTopics?: TopicListItem[];
  initialTopic?: string;
  readTopics: () => Promise<TopicListItem[]>;
  loading?: boolean;
  loadError?: string;
  onRetryTopics?: () => void;
  onOpenDocument: (line: '/profile' | '/inferences') => void;
  onClose: () => void;
}) {
  const [directoryOpened, setDirectoryOpened] = useState(initialTopic === undefined);
  const [dirty, setDirty] = useState(false);
  const { value: topics, error, retry } = usePanelRead(dirty ? undefined : initialTopics, readTopics, directoryOpened);
  const [subview, setSubview] = useState<DocumentSubview | null>(
    initialTopic !== undefined ? { kind: 'memories', topic: initialTopic } : null,
  );
  const [filter, setFilter] = useState('');
  const back = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const lastRow = useRef<HTMLButtonElement | null>(null);
  const scrollPosition = useRef(0);
  useLayoutEffect(() => {
    if (subview !== null) {
      back.current?.focus({ preventScroll: true });
    } else {
      (lastRow.current ?? list.current?.closest<HTMLElement>('[role="dialog"]'))?.focus({ preventScroll: true });
      if (list.current) list.current.scrollTop = scrollPosition.current;
    }
  }, [subview]);

  const pattern = literalPattern(filter);
  const groups = new Map<string, TopicListItem[]>();
  let matches = 0;
  for (const row of topics ?? []) {
    const { category, path, title } = topicLabels(row.topic, row.title);
    if (pattern && !pattern.test(title) && !pattern.test(path)) continue;
    const group = groups.get(category);
    if (group) group.push(row);
    else groups.set(category, [row]);
    matches++;
  }
  const selected = subview?.kind === 'memories' ? subview.topic : null;
  const selectedRow = selected === null ? undefined
    : topics?.find((row) => row.topic === selected);
  const closeButton = <button type="button" className="icon-button topics-close" aria-label="Close documents"
    title="Close documents" onClick={onClose}>×</button>;

  return (
    <CommandDialog title="Documents" className="command-panel topics-browser" overlayClass="fixed-panel-overlay" onClose={onClose}
      onKeyDown={(event) => {
        if (subview === null) {
          moveOption(event, Array.from(list.current?.querySelectorAll<HTMLButtonElement>('.topics-row') ?? []));
        }
      }}>
      <div className="topics-view" hidden={subview !== null}>
        <header className="topics-head">
          <div className="topics-title">
            <h2>Documents</h2>
            {topics && <span aria-live="polite">{loading ? 'Refreshing…' : pattern ? `${matches} of ${topics.length}` : topics.length}</span>}
          </div>
          {closeButton}
        </header>
        <div className="memory-actions document-actions">
          <button type="button" onClick={() => setSubview({ kind: 'memories', topic: '' })}>All memories</button>
          <button type="button" onClick={() => onOpenDocument('/profile')}>Profile</button>
          <button type="button" onClick={() => onOpenDocument('/inferences')}>Inferences</button>
          <button type="button" onClick={() => setSubview({ kind: 'soul' })}>Soul</button>
        </div>
        {topics && topics.length > 0 && (
          <label className="review-search topics-search">
            <SearchIcon size={16} />
            <input type="search" aria-label="Filter topics" placeholder="Filter topics" value={filter}
              onChange={(event) => {
                setFilter(event.target.value);
                if (list.current) list.current.scrollTop = 0;
              }} />
          </label>
        )}
        <div ref={list} className="topics-scroll topics-catalog" role="region" aria-label="Topic list">
          {loadError && onRetryTopics && <ReadError label={loadError} detail="" retry={onRetryTopics} />}
          {error !== null ? <ReadError label="Couldn’t load topics." detail={error} retry={retry} />
            : !topics ? loadError ? null : <p className="topics-notice" role="status">Loading topics…</p>
            : !matches ? <p className="topics-notice" role="status">
              {topics.length ? 'No matching topics.' : 'No topics yet.'}
            </p>
            : Array.from(groups, ([category, rows]) => (
              <section className="topics-group" key={category}>
                {category && <h3><Highlight text={category} pattern={pattern} /></h3>}
                <ul>
                  {rows.map((row) => {
                    const { title, path } = topicLabels(row.topic, row.title);
                    return <li key={row.topic}><button type="button" className="topics-row" title={path}
                      onClick={(event) => {
                        lastRow.current = event.currentTarget;
                        scrollPosition.current = list.current?.scrollTop ?? 0;
                        setSubview({ kind: 'memories', topic: row.topic });
                      }}>
                      <FileIcon size={16} />
                      <span className="topics-row-title">
                        <Highlight text={title} pattern={pattern} />
                        {pattern && !pattern.test(title) && !pattern.test(category) &&
                          <small className="topics-match-path"><Highlight text={path} pattern={pattern} /></small>}
                      </span>
                      {row.entries !== undefined && <span className="topics-count">{entryCount(row.entries)}</span>}
                      <span className="topics-chevron" aria-hidden="true" />
                    </button></li>;
                  })}
                </ul>
              </section>
            ))}
        </div>
      </div>
      {subview !== null && <div className="topics-view">
        <div className="topics-head topics-nav">
          <button type="button" className="topics-back" ref={back} aria-label="Back to documents"
            onClick={() => { setDirectoryOpened(true); setSubview(null); }}><ArrowUpIcon size={16} />Documents</button>
          {closeButton}
        </div>
        {subview.kind === 'soul' ? <>
          <header className="topics-reader-head"><h2>Soul</h2></header>
          <SoulEditor />
        </> : <>
          <header className="topics-reader-head"><h2>{subview.topic ? topicLabels(subview.topic, selectedRow?.title).title : 'All memories'}</h2></header>
          <MemoryEntries key={subview.topic} topic={subview.topic} onChanged={() => { setDirty(true); retry(); }} />
        </>}
      </div>}
    </CommandDialog>
  );
}
