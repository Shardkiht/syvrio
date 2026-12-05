import { useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
import { usePanelRead } from './usePanelRead';
import type { TopicListItem } from './commands';
import { MemoryEntries } from './MemoryEntries';
import { SoulEditor } from './SoulEditor';
import { CommandDialog, moveOption } from './CommandUI';
import { DocumentResult, InferenceReview } from './documentTabs';
import { ArrowUpIcon, FileIcon, SearchIcon } from '../../shared/Icons';
import { Highlight, literalPattern } from '../../shared/Highlight';
import { TabBar } from '../../shared/TabBar';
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

type DocumentSubview = { kind: 'memories'; topic: string };
type DocumentTab = 'topics' | 'profile' | 'inferences' | 'soul';

const DOCUMENT_TABS = [
  { key: 'topics', label: 'Topics' },
  { key: 'profile', label: 'Profile' },
  { key: 'inferences', label: 'Inferences' },
  { key: 'soul', label: 'Soul' },
] as const;

export function TopicBrowser({ initialTopics, initialTopic, initialView, readTopics, loading, loadError, onRetryTopics, onRun, onClose }: {
  initialTopics?: TopicListItem[];
  initialTopic?: string;
  initialView?: 'profile' | 'inferences';
  readTopics: () => Promise<TopicListItem[]>;
  loading?: boolean;
  loadError?: string;
  onRetryTopics?: () => void;
  onRun: (line: string) => void | Promise<unknown>;
  onClose: () => void;
}) {
  const [directoryOpened, setDirectoryOpened] = useState(initialTopic === undefined && initialView === undefined);
  const [dirty, setDirty] = useState(false);
  const { value: topics, error, retry } = usePanelRead(dirty ? undefined : initialTopics, readTopics, directoryOpened);
  const [subview, setSubview] = useState<DocumentSubview | null>(
    initialTopic !== undefined ? { kind: 'memories', topic: initialTopic } : null,
  );
  const [tab, setTab] = useState<DocumentTab>(initialView ?? 'topics');
  const [filter, setFilter] = useState('');
  const back = useRef<HTMLButtonElement>(null);
  const inferenceKeys = useRef<((event: KeyboardEvent<HTMLDivElement>) => void) | null>(null);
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

  // 命令路由可以把窗口切到指定页签（如 /profile）；目录在首次离开直达页签时才加载。
  useLayoutEffect(() => {
    if (initialView) {
      setTab(initialView);
      setSubview(null);
    }
  }, [initialView]);

  function chooseTab(next: DocumentTab) {
    setTab(next);
    setSubview(null);
    if (next === 'topics') setDirectoryOpened(true);
  }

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
  const catalogVisible = tab === 'topics' && subview === null;

  return (
    <CommandDialog title="Documents" className="command-panel topics-browser" overlayClass="fixed-panel-overlay" onClose={onClose}
      onKeyDown={(event) => {
        if (catalogVisible) {
          moveOption(event, Array.from(list.current?.querySelectorAll<HTMLButtonElement>('.topics-row') ?? []));
        } else if (tab === 'inferences' && !event.defaultPrevented) {
          // 页签内容收不到窗口上的按键：转发给内嵌的审核区。
          inferenceKeys.current?.(event);
        }
      }}>
      <header className="topics-head">
        <div className="topics-title">
          <h2>Documents</h2>
          {catalogVisible && topics && <span aria-live="polite">{loading ? 'Refreshing…' : pattern ? `${matches} of ${topics.length}` : topics.length}</span>}
        </div>
        {closeButton}
      </header>
      <TabBar tabs={DOCUMENT_TABS} active={tab} onChange={chooseTab} idPrefix="documents" ariaLabel="Document views" />
      <div className="topics-view" hidden={!catalogVisible}>
        <div className="memory-actions document-actions">
          <button type="button" onClick={() => setSubview({ kind: 'memories', topic: '' })}>All memories</button>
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
                {category && <h3><span className="topics-group-name"><Highlight text={category} pattern={pattern} /></span>{' '}<span className="topics-group-count">{rows.length}</span></h3>}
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
      {tab === 'topics' && subview !== null && <div className="topics-view">
        <div className="topics-head topics-nav">
          <button type="button" className="topics-back" ref={back} aria-label="Back to documents"
            onClick={() => { setDirectoryOpened(true); setSubview(null); }}><ArrowUpIcon size={16} />Documents</button>
        </div>
        <header className="topics-reader-head"><h2>{subview.topic ? topicLabels(subview.topic, selectedRow?.title).title : 'All memories'}</h2></header>
        <MemoryEntries key={subview.topic} topic={subview.topic} onChanged={() => { setDirty(true); retry(); }} />
      </div>}
      {tab === 'soul' && <div className="topics-view">
        <header className="topics-reader-head"><h2>Soul</h2></header>
        <SoulEditor />
      </div>}
      {tab === 'profile' && <div className="topics-view documents-tab-view">
        <DocumentResult line="/profile" onRun={onRun} />
      </div>}
      {tab === 'inferences' && <div className="topics-view documents-tab-view">
        <InferenceReview keyHandler={inferenceKeys} />
      </div>}
    </CommandDialog>
  );
}
