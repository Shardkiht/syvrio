import { useCallback, useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
import { api } from '../../api/client';
import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { usePanelRead } from './usePanelRead';
import { topicLabels, type TopicListItem } from './commands';
import { MemoryEntries } from './MemoryEntries';
import { SoulEditor } from './SoulEditor';
import { TopicEditor } from './TopicEditor';
import { CommandDialog, moveOption } from './CommandUI';
import { DocumentResult, InferenceReview } from './documentTabs';
import { ArrowUpIcon, DownloadIcon, EditIcon, FileIcon, SearchIcon } from '../../shared/Icons';
import { Highlight, literalPattern } from '../../shared/Highlight';
import { TabBar } from '../../shared/TabBar';
import './topics.css';

type TFunc = (text: string, params?: Record<string, string | number>) => string;

function memoryCount(n: number, t: TFunc) {
  return n === 1 ? t('1 memory') : t('{count} memories', { count: n });
}

function entryCount(n: number, t: TFunc) {
  return n === 1 ? t('1 entry') : t('{count} entries', { count: n });
}

function ReadError({ label, detail, retry }: { label: string; detail: string; retry: () => void }) {
  const t = useT();
  return (
    <div className="topics-error">
      <p role="alert">{label}{detail && ` ${detail}`}</p>
      <button type="button" onClick={(event) => {
        event.currentTarget.closest<HTMLElement>('[role="dialog"]')?.focus();
        retry();
      }}>{t('Retry')}</button>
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

export function TopicBrowser({ initialTopics, initialTopic, initialView, readTopics, loading, loadError, onRetryTopics, onRun, onOpenSource, onClose }: {
  initialTopics?: TopicListItem[];
  initialTopic?: string;
  initialView?: 'profile' | 'inferences';
  readTopics: () => Promise<TopicListItem[]>;
  loading?: boolean;
  loadError?: string;
  onRetryTopics?: () => void;
  onRun: (line: string) => void | Promise<unknown>;
  onOpenSource?: (sessionId: string, messageId: string, options?: { archived?: boolean; title?: string }) => void;
  onClose: () => void;
}) {
  const t = useT();
  const [directoryOpened, setDirectoryOpened] = useState(initialTopic === undefined && initialView === undefined);
  const [dirty, setDirty] = useState(false);
  const { value: topics, error, retry } = usePanelRead(dirty ? undefined : initialTopics, readTopics, directoryOpened);
  const [subview, setSubview] = useState<DocumentSubview | null>(
    initialTopic !== undefined ? { kind: 'memories', topic: initialTopic } : null,
  );
  const [tab, setTab] = useState<DocumentTab>(initialView ?? 'topics');
  const [filter, setFilter] = useState('');
  const [editingTopic, setEditingTopic] = useState<string | null>(null);
  const [topicNotice, setTopicNotice] = useState('');
  const [exportError, setExportError] = useState('');
  const [exporting, setExporting] = useState(false);
  const [inferencesCount, setInferencesCount] = useState<number | undefined>(undefined);
  const back = useRef<HTMLButtonElement>(null);
  const inferenceKeys = useRef<((event: KeyboardEvent<HTMLDivElement>) => void) | null>(null);
  const list = useRef<HTMLDivElement>(null);
  const lastRow = useRef<HTMLButtonElement | null>(null);
  const scrollPosition = useRef(0);

  const refreshDocumentCounts = useCallback((signal?: AbortSignal) => {
    api.documentCounts(signal).then(
      (counts) => {
        if (!signal?.aborted) setInferencesCount(counts.inferences);
      },
      () => undefined,
    );
  }, []);
  const handleInferencesChange = useCallback(() => {
    refreshDocumentCounts();
  }, [refreshDocumentCounts]);

  useEffect(() => {
    const controller = new AbortController();
    refreshDocumentCounts(controller.signal);
    return () => controller.abort();
  }, [refreshDocumentCounts]);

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
    setEditingTopic(null);
    setTopicNotice('');
    setExportError('');
    if (next === 'topics') setDirectoryOpened(true);
  }

  async function handleExport(scope: 'all' | 'memories' | 'profile', topic = '') {
    if (exporting) return;
    setExporting(true);
    setTopicNotice('');
    setExportError('');
    try {
      const filename = await api.exportDocumentsMarkdown(scope, topic);
      setTopicNotice(t('Exported {filename}', { filename }));
    } catch (failure) {
      setExportError(describeError(failure));
    } finally {
      setExporting(false);
    }
  }

  function refreshTopics() {
    setDirty(true);
    retry();
  }

  function handleTopicSaved(updated: TopicListItem, inDetail: boolean) {
    setEditingTopic(null);
    setTopicNotice(t('Topic updated.'));
    if (inDetail && subview && updated.topic !== subview.topic) {
      setSubview({ kind: 'memories', topic: updated.topic });
    }
    refreshTopics();
  }

  function handleTopicMerged(target: string, moved: number, inDetail: boolean) {
    setEditingTopic(null);
    setTopicNotice(moved === 1 ? t('Merged 1 memory.') : t('Merged {count} memories.', { count: moved }));
    if (inDetail) setSubview({ kind: 'memories', topic: target });
    refreshTopics();
  }

  const pattern = literalPattern(filter);
  const groups = new Map<string, TopicListItem[]>();
  let matches = 0;
  let totalEntries: number | null = topics && topics.length > 0 && topics.every((row) => typeof row.entries === 'number')
    ? 0 : null;
  for (const row of topics ?? []) {
    if (totalEntries !== null && typeof row.entries === 'number') totalEntries += row.entries;
    const { category, path, title } = topicLabels(row.topic, row.title);
    const desc = row.description ?? '';
    if (pattern && !pattern.test(title) && !pattern.test(path) && !pattern.test(desc)) continue;
    const group = groups.get(category);
    if (group) group.push(row);
    else groups.set(category, [row]);
    matches++;
  }
  const selected = subview?.kind === 'memories' ? subview.topic : null;
  const selectedRow = selected === null ? undefined
    : topics?.find((row) => row.topic === selected);
  const editingRow = editingTopic !== null
    ? topics?.find((row) => row.topic === editingTopic)
    : undefined;
  const subviewCount = selected === null ? undefined
    : selected ? selectedRow?.entries : totalEntries ?? undefined;
  const closeButton = <button type="button" className="icon-button topics-close" aria-label={t('Close documents')}
    title={t('Close documents')} onClick={onClose}>×</button>;
  const editorVisible = tab === 'topics' && editingRow !== undefined;
  const catalogVisible = tab === 'topics' && subview === null && !editorVisible;
  const detailVisible = tab === 'topics' && subview !== null && !editorVisible;
  const documentTabs = DOCUMENT_TABS.map((item) => ({
    key: item.key,
    label: t(item.label),
    count: item.key === 'topics' ? topics?.length : item.key === 'inferences' ? inferencesCount : undefined,
  }));

  return (
    <CommandDialog title={t('Documents')} className="command-panel topics-browser" overlayClass="fixed-panel-overlay" onClose={onClose}
      onKeyDown={(event) => {
        if (catalogVisible && editingTopic === null) {
          moveOption(event, Array.from(list.current?.querySelectorAll<HTMLButtonElement>('.topics-row') ?? []));
        } else if (tab === 'inferences' && !event.defaultPrevented) {
          // 页签内容收不到窗口上的按键：转发给内嵌的审核区。
          inferenceKeys.current?.(event);
        }
      }}>
      <header className="topics-head">
        <div className="topics-title">
          <h2>{t('Documents')}</h2>
          {catalogVisible && topics && (
            <span className="topics-total-badge" aria-live="polite">
              {loading ? t('Refreshing…') : pattern ? t('{matches} of {total}', { matches, total: topics.length }) : totalEntries !== null ? memoryCount(totalEntries, t) : topics.length}
            </span>
          )}
        </div>
        {closeButton}
      </header>
      <TabBar tabs={documentTabs} active={tab} onChange={chooseTab} idPrefix="documents" ariaLabel={t('Document views')} />
      <div className="topics-view" hidden={!catalogVisible}>
        {topics && (
          <div className="topics-toolbar">
            {topics.length > 0 && (
              <label className="review-search topics-search">
                <SearchIcon size={16} />
                <input type="search" aria-label={t('Filter topics')} placeholder={t('Filter topics')} value={filter}
                  onChange={(event) => {
                    setFilter(event.target.value);
                    if (list.current) list.current.scrollTop = 0;
                  }} />
              </label>
            )}
            <button
              type="button"
              className="topics-all-btn"
              disabled={exporting}
              onClick={() => void handleExport('all')}
            >
              <DownloadIcon size={14} />
              <span>{exporting ? t('Exporting…') : t('Export Markdown')}</span>
            </button>
          </div>
        )}
        <div ref={list} className="topics-scroll topics-catalog" role="region" aria-label={t('Topic list')}>
          {catalogVisible && exportError && <p className="memory-notice topics-inline-notice topics-export-error" role="alert">{exportError}</p>}
          {catalogVisible && topicNotice && <p className="memory-notice topics-inline-notice" role="status">{topicNotice}</p>}
          {topics && !pattern && (
            <div className="topics-all-section">
              <button
                type="button"
                className="topics-row topics-all-row"
                onClick={() => {
                  setEditingTopic(null);
                  setTopicNotice('');
                  setSubview({ kind: 'memories', topic: '' });
                }}
              >
                <SearchIcon size={16} />
                <span className="topics-row-title">{t('All memories')}</span>
                {totalEntries !== null && <span className="topics-count">{entryCount(totalEntries, t)}</span>}
                <span className="topics-chevron" aria-hidden="true" />
              </button>
            </div>
          )}
          {loadError && onRetryTopics && <ReadError label={loadError} detail="" retry={onRetryTopics} />}
          {error !== null ? <ReadError label={t('Couldn’t load topics.')} detail={error} retry={retry} />
            : !topics ? loadError ? null : <p className="topics-notice" role="status">{t('Loading topics…')}</p>
            : !matches ? <p className="topics-notice" role="status">
              {topics.length ? t('No matching topics.') : t('No topics yet.')}
            </p>
            : Array.from(groups, ([category, rows]) => (
              <section className="topics-group" key={category}>
                {category && <h3><span className="topics-group-name"><Highlight text={category} pattern={pattern} /></span>{' '}<span className="topics-group-count">{rows.length}</span></h3>}
                <ul>
                  {rows.map((row) => {
                    const { title, path } = topicLabels(row.topic, row.title);
                    return (
                      <li key={row.topic} className="topics-row-item">
                        <button
                          type="button"
                          className="topics-row"
                          onClick={(event) => {
                            lastRow.current = event.currentTarget;
                            scrollPosition.current = list.current?.scrollTop ?? 0;
                            setEditingTopic(null);
                            setTopicNotice('');
                            setSubview({ kind: 'memories', topic: row.topic });
                          }}
                        >
                          <FileIcon size={16} />
                          <span className="topics-row-title">
                            <Highlight text={title} pattern={pattern} />
                            {row.description && (
                              <small className="topics-row-desc">
                                <Highlight text={row.description} pattern={pattern} />
                              </small>
                            )}
                            {pattern && !pattern.test(title) && !pattern.test(category) && !(row.description && pattern.test(row.description)) && (
                              <small className="topics-match-path"><Highlight text={path} pattern={pattern} /></small>
                            )}
                          </span>
                          {row.entries !== undefined && <span className="topics-count">{entryCount(row.entries, t)}</span>}
                          <span className="topics-chevron" aria-hidden="true" />
                        </button>
                        <button
                          type="button"
                          className="topics-row-edit"
                          aria-label={t('Edit topic')}
                          title={t('Edit topic {title}', { title })}
                          onClick={() => {
                            scrollPosition.current = list.current?.scrollTop ?? 0;
                            setTopicNotice('');
                            setEditingTopic(row.topic);
                          }}
                        >
                          <EditIcon size={15} />
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </section>
            ))}
        </div>
      </div>
      {tab === 'topics' && subview !== null && <div className="topics-view" hidden={!detailVisible}>
        <div className="topics-head topics-nav">
          <button type="button" className="topics-back" ref={back} aria-label={t('Back to documents')}
            onClick={() => { setDirectoryOpened(true); setEditingTopic(null); setTopicNotice(''); setExportError(''); setSubview(null); }}><ArrowUpIcon size={16} />{t('Documents')}</button>
        </div>
        <header className="topics-reader-head">
          <div className="topics-reader-bar">
            <div className="topics-reader-title">
              <h2>{subview.topic ? topicLabels(subview.topic, selectedRow?.title).title : t('All memories')}</h2>
              {subviewCount !== undefined && <span className="topics-total-badge">{entryCount(subviewCount, t)}</span>}
            </div>
            <div className="topics-reader-actions">
              <button
                type="button"
                className="topics-all-btn"
                disabled={exporting}
                onClick={() => void handleExport('memories', subview.topic)}
              >
                <DownloadIcon size={14} />
                <span>{exporting ? t('Exporting…') : t('Export Markdown')}</span>
              </button>
              {subview.topic && selectedRow && (
                <button
                  type="button"
                  className="topics-all-btn"
                  onClick={() => {
                    setTopicNotice('');
                    setExportError('');
                    setEditingTopic(subview.topic);
                  }}
                >
                  <EditIcon size={14} />
                  <span>{t('Edit topic')}</span>
                </button>
              )}
            </div>
          </div>
          {subview.topic && selectedRow?.description && (
            <p className="topics-reader-desc">{selectedRow.description}</p>
          )}
          {detailVisible && exportError && <p className="memory-notice topics-inline-notice topics-export-error" role="alert">{exportError}</p>}
          {detailVisible && topicNotice && <p className="memory-notice topics-inline-notice" role="status">{topicNotice}</p>}
        </header>
        <MemoryEntries key={subview.topic} topic={subview.topic} topics={topics ?? undefined} onChanged={refreshTopics} onOpenSource={onOpenSource} />
      </div>}
      {editorVisible && editingRow && <div className="topics-view topics-editor-view">
        <header className="topics-editor-head">
          <button
            type="button"
            className="topics-back"
            aria-label={t('Back from edit topic')}
            onClick={() => setEditingTopic(null)}
          >
            <ArrowUpIcon size={16} />
            {subview ? t('Back') : t('Topics')}
          </button>
          <div className="topics-editor-heading">
            <h2>{topicLabels(editingRow.topic, editingRow.title).title}</h2>
            {editingRow.entries !== undefined && <span className="topics-total-badge">{entryCount(editingRow.entries, t)}</span>}
          </div>
        </header>
        <TopicEditor
          key={editingRow.topic}
          item={editingRow}
          allTopics={topics ?? [editingRow]}
          onCancel={() => setEditingTopic(null)}
          onSaved={(updated) => handleTopicSaved(updated, subview !== null)}
          onMerged={(target, moved) => handleTopicMerged(target, moved, subview !== null)}
        />
      </div>}
      {tab === 'soul' && <div className="topics-view">
        <header className="topics-reader-head"><h2>{t('Soul')}</h2></header>
        <SoulEditor />
      </div>}
      {tab === 'profile' && <div className="topics-view documents-tab-view">
        <DocumentResult line="/profile" onRun={onRun} />
      </div>}
      {tab === 'inferences' && <div className="topics-view documents-tab-view">
        <InferenceReview keyHandler={inferenceKeys} onCountChange={handleInferencesChange} />
      </div>}
    </CommandDialog>
  );
}
