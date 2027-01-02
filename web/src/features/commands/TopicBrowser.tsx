import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { api } from '../../api/client';
import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { usePanelRead } from './usePanelRead';
import { topicLabels, type TopicListItem } from './commands';
import { MemoryEditor, MemoryRows } from './MemoryEntries';
import { SoulEditor } from './SoulEditor';
import { TopicEditor } from './TopicEditor';
import { CommandDialog, moveOption } from './CommandUI';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { DocumentResult, InferenceReview } from './documentTabs';
import { ArrowUpIcon, ChevronDownIcon, DownloadIcon, EditIcon, SearchIcon } from '../../shared/Icons';
import { literalPattern } from '../../shared/Highlight';
import { PanelCloseButton } from '../../shared/PanelButtons';
import { TabBar } from '../../shared/TabBar';
import type { MemoryRow, MemorySearchHit } from '../../types';
import './topics.css';

type TFunc = (text: string, params?: Record<string, string | number>) => string;

const TOPIC_PAGE_SIZE = 25;
const SEARCH_DEBOUNCE_MS = 250;
const SEARCH_LIMIT = 50;
const CATEGORY_PREFIX = 'category:';

const SEARCH_MODES: Record<string, string> = {
  keyword: 'Keyword search',
  'keyword-fallback-keyword': 'Keyword search',
  'hybrid-fallback-keyword': 'Keyword search',
  'vector-fallback-keyword': 'Keyword search',
  hybrid: 'Semantic search',
  vector: 'Semantic search',
};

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

type DocumentTab = 'topics' | 'profile' | 'inferences' | 'soul';

const DOCUMENT_TABS = [
  { key: 'topics', label: 'Topics' },
  { key: 'profile', label: 'Profile' },
  { key: 'inferences', label: 'Inferences' },
  { key: 'soul', label: 'Soul' },
] as const;

/** 单个主题的懒加载分页状态：收起再展开保留已拉数据。 */
type TopicMemoryState = {
  entries: MemoryRow[];
  next: string | null;
  loading: boolean;
  error: string;
  loaded: boolean;
};

const EMPTY_TOPIC_STATE: TopicMemoryState = {
  entries: [], next: null, loading: false, error: '', loaded: false,
};

function useDebounced(value: string, delayMs: number): string {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delayMs);
    return () => window.clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}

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
  const [tab, setTab] = useState<DocumentTab>(initialView ?? 'topics');
  const [dirty, setDirty] = useState(false);
  const { value: topics, error, retry } = usePanelRead(
    dirty ? undefined : initialTopics, readTopics, tab === 'topics', tab,
  );
  const [query, setQuery] = useState('');
  const search = useDebounced(query, SEARCH_DEBOUNCE_MS);
  const [topicFilter, setTopicFilter] = useState('');
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set(initialTopic ? [initialTopic] : []));
  const [groups, setGroups] = useState<Record<string, TopicMemoryState>>({});
  const [editingId, setEditingId] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [memoryDirty, setMemoryDirty] = useState(false);
  const [soulDirty, setSoulDirty] = useState(false);
  const [inferencesEditing, setInferencesEditing] = useState(false);
  const [leaveGuard, setLeaveGuard] = useState<(() => void) | null>(null);
  const handleMemoryDirty = useCallback((value: boolean) => setMemoryDirty(value), []);
  const handleSoulDirty = useCallback((value: boolean) => setSoulDirty(value), []);
  const handleInferencesEditing = useCallback((value: boolean) => setInferencesEditing(value), []);
  const [detailId, setDetailId] = useState<string | null>(null);
  const [notice, setNotice] = useState('');
  const [exportError, setExportError] = useState('');
  const [exporting, setExporting] = useState(false);
  const [editingTopic, setEditingTopic] = useState<string | null>(null);
  const [inferencesCount, setInferencesCount] = useState<number | undefined>(undefined);
  const [searchAttempt, setSearchAttempt] = useState(0);
  const [searchState, setSearchState] = useState<{
    hits: MemorySearchHit[]; mode: string; loading: boolean; error: string;
  } | null>(null);
  const list = useRef<HTMLDivElement>(null);
  const cardRefs = useRef(new Map<string, HTMLDivElement>());
  const topicRequestVersions = useRef(new Map<string, number>());
  const topicControllers = useRef(new Map<string, AbortController>());
  const inferenceKeys = useRef<((event: KeyboardEvent<HTMLDivElement>) => void) | null>(null);
  const pendingInitialTopic = useRef(initialTopic);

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

  // 命令路由可以把窗口切到指定页签（如 /profile）。
  useEffect(() => {
    if (initialView) setTab(initialView);
  }, [initialView]);

  useEffect(() => () => {
    for (const controller of topicControllers.current.values()) controller.abort();
    topicControllers.current.clear();
  }, []);

  const loadTopic = useCallback(async (topic: string, after = '') => {
    const version = (topicRequestVersions.current.get(topic) ?? 0) + 1;
    topicRequestVersions.current.set(topic, version);
    topicControllers.current.get(topic)?.abort();
    const controller = new AbortController();
    topicControllers.current.set(topic, controller);
    setGroups(prev => ({
      ...prev,
      [topic]: { ...(prev[topic] ?? EMPTY_TOPIC_STATE), loading: true, error: '' },
    }));
    try {
      const page = await api.memories(topic, '', after, controller.signal, TOPIC_PAGE_SIZE);
      if (controller.signal.aborted || topicRequestVersions.current.get(topic) !== version) return;
      setGroups(prev => {
        const current = prev[topic] ?? EMPTY_TOPIC_STATE;
        const entries = after
          ? [...current.entries, ...page.entries.filter(row => !current.entries.some(existing => existing.id === row.id))]
          : page.entries;
        return { ...prev, [topic]: { entries, next: page.next, loading: false, error: '', loaded: true } };
      });
    } catch (reason) {
      if (controller.signal.aborted || topicRequestVersions.current.get(topic) !== version) return;
      setGroups(prev => ({
        ...prev,
        [topic]: { ...(prev[topic] ?? EMPTY_TOPIC_STATE), loading: false, error: describeError(reason) },
      }));
    } finally {
      if (topicControllers.current.get(topic) === controller) {
        topicControllers.current.delete(topic);
      }
    }
  }, []);

  const toggleTopic = useCallback((topic: string) => {
    setExpanded(prev => {
      const next = new Set(prev);
      if (next.has(topic)) next.delete(topic);
      else next.add(topic);
      return next;
    });
    setDetailId(null);
    const state = groups[topic];
    if (!state?.loaded && !state?.loading) void loadTopic(topic);
  }, [groups, loadTopic]);

  const reloadExpanded = useCallback(() => {
    for (const topic of expanded) void loadTopic(topic);
  }, [expanded, loadTopic]);

  // 直达某个主题时自动展开并滚动定位。
  useEffect(() => {
    const topic = pendingInitialTopic.current;
    if (!topic || !topics) return;
    pendingInitialTopic.current = undefined;
    const state = groups[topic];
    if (!state?.loaded && !state?.loading) void loadTopic(topic);
    const node = cardRefs.current.get(topic);
    window.requestAnimationFrame(() => node?.scrollIntoView({ block: 'nearest' }));
  }, [topics, groups, loadTopic]);

  // 统一搜索：防抖后跨主题检索，命中按主题归组。
  useEffect(() => {
    const needle = search.trim();
    if (!needle) {
      setSearchState(null);
      return;
    }
    const controller = new AbortController();
    // 刷新检索时保留上一份命中结果，仅首次读取显示空态。
    setSearchState(prev => ({ hits: prev?.hits ?? [], mode: prev?.mode ?? '', loading: true, error: '' }));
    const scoped = topicFilter && !topicFilter.startsWith(CATEGORY_PREFIX) ? topicFilter : '';
    api.searchMemories(needle, scoped, controller.signal, SEARCH_LIMIT).then(
      page => {
        if (!controller.signal.aborted) {
          setSearchState({ hits: page.hits, mode: page.mode, loading: false, error: '' });
        }
      },
      reason => {
        if (!controller.signal.aborted) {
          setSearchState({ hits: [], mode: '', loading: false, error: describeError(reason) });
        }
      },
    );
    return () => controller.abort();
  }, [search, topicFilter, searchAttempt]);

  function refreshTopics() {
    setDirty(true);
    retry();
  }

  const editingRow = editingTopic !== null ? topics?.find(row => row.topic === editingTopic) : undefined;
  const editorVisible = tab === 'topics' && editingRow !== undefined;

  function confirmLeave(action: () => void) {
    const hasUnsaved = tab === 'topics' && !editorVisible
      ? (editingId !== null || adding) && memoryDirty
      : tab === 'soul'
        ? soulDirty
        : tab === 'inferences'
          ? inferencesEditing
          : false;
    if (hasUnsaved) {
      setLeaveGuard(() => action);
      return;
    }
    action();
  }

  function chooseTab(next: DocumentTab) {
    if (next === tab) return;
    confirmLeave(() => {
      setEditingId(null);
      setAdding(false);
      setTab(next);
      setEditingTopic(null);
      setNotice('');
      setExportError('');
    });
  }

  async function handleExport() {
    if (exporting) return;
    setExporting(true);
    setNotice('');
    setExportError('');
    try {
      const filename = await api.exportDocumentsMarkdown('all');
      setNotice(t('Exported {filename}', { filename }));
    } catch (failure) {
      setExportError(describeError(failure));
    } finally {
      setExporting(false);
    }
  }

  function startEdit(id: string) {
    const commit = () => {
      setAdding(false);
      setDetailId(null);
      setNotice('');
      setEditingId(id);
    };
    if ((editingId !== null && editingId !== id) || adding) confirmLeave(commit);
    else commit();
  }

  function refreshAfterMutation() {
    refreshTopics();
    reloadExpanded();
    if (search.trim()) setSearchAttempt(value => value + 1);
  }

  function cancelEdit(refresh: boolean) {
    setEditingId(null);
    if (refresh) refreshAfterMutation();
  }

  function handleSaved() {
    setEditingId(null);
    setAdding(false);
    setNotice(t('Memory saved.'));
    refreshAfterMutation();
  }

  function handleDeprecated() {
    setDetailId(null);
    setNotice(t('Memory deprecated.'));
    refreshAfterMutation();
  }

  function toggleDetail(id: string) {
    setDetailId(current => (current === id ? null : id));
  }

  function handleTopicSaved() {
    setEditingTopic(null);
    setNotice(t('Topic updated.'));
    refreshAfterMutation();
  }

  function handleTopicMerged(target: string, moved: number) {
    setEditingTopic(null);
    setNotice(moved === 1 ? t('Merged 1 memory.') : t('Merged {count} memories.', { count: moved }));
    setGroups({});
    setExpanded(new Set([target]));
    setDetailId(null);
    refreshTopics();
    void loadTopic(target);
    if (search.trim()) setSearchAttempt(value => value + 1);
  }

  const topicTitles = useMemo(() => {
    const map = new Map<string, string>();
    for (const item of topics ?? []) map.set(item.topic, topicLabels(item.topic, item.title).title);
    return map;
  }, [topics]);

  const grouped = useMemo(() => {
    const map = new Map<string, TopicListItem[]>();
    for (const row of topics ?? []) {
      const { category } = topicLabels(row.topic, row.title);
      const bucket = map.get(category);
      if (bucket) bucket.push(row);
      else map.set(category, [row]);
    }
    return map;
  }, [topics]);

  const visibleGroups = useMemo(() => {
    const out: [string, TopicListItem[]][] = [];
    for (const [category, rows] of grouped) {
      const kept = topicFilter.startsWith(CATEGORY_PREFIX)
        ? (category === topicFilter.slice(CATEGORY_PREFIX.length) ? rows : [])
        : topicFilter ? rows.filter(row => row.topic === topicFilter) : rows;
      if (kept.length) out.push([category, kept]);
    }
    return out;
  }, [grouped, topicFilter]);

  const totalEntries = useMemo(() => {
    if (!topics?.length || !topics.every(row => typeof row.entries === 'number')) return null;
    return topics.reduce((sum, row) => sum + (row.entries ?? 0), 0);
  }, [topics]);

  const searchGroups = useMemo(() => {
    const map = new Map<string, MemorySearchHit[]>();
    const category = topicFilter.startsWith(CATEGORY_PREFIX) ? topicFilter.slice(CATEGORY_PREFIX.length) : null;
    for (const hit of searchState?.hits ?? []) {
      if (category !== null && topicLabels(hit.topic).category !== category) continue;
      const bucket = map.get(hit.topic);
      if (bucket) bucket.push(hit);
      else map.set(hit.topic, [hit]);
    }
    return Array.from(map, ([topic, hits]) => ({ topic, hits }));
  }, [searchState, topicFilter]);

  const hitCount = useMemo(
    () => searchGroups.reduce((sum, group) => sum + group.hits.length, 0),
    [searchGroups],
  );
  const searching = search.trim() !== '';
  const pattern = useMemo(() => literalPattern(search.trim(), 'ascii'), [search]);
  const addTopic = topicFilter && !topicFilter.startsWith(CATEGORY_PREFIX) ? topicFilter : '';
  const documentTabs = DOCUMENT_TABS.map((item) => ({
    key: item.key,
    label: t(item.label),
    count: item.key === 'topics' ? topics?.length : item.key === 'inferences' ? inferencesCount : undefined,
  }));

  const searchBody = (
    <>
      {searchState?.loading ? <p className="topics-notice" role="status">{t('Searching…')}</p>
        : searchState?.error ? (
          <div role="alert">{searchState.error} <button type="button" onClick={() => setSearchAttempt(value => value + 1)}>{t('Retry')}</button></div>
        ) : !searchGroups.length ? <p className="topics-notice">{t('No matching memories.')}</p>
        : (
          <>
            <p className="memory-search-summary">
              {hitCount === 1 ? t('1 result') : t('{count} results', { count: hitCount })} · {t(SEARCH_MODES[searchState?.mode ?? ''] ?? 'Search')}
            </p>
            {searchGroups.map(group => (
              <section className="topics-group topics-search-group" key={group.topic}>
                <h3>
                  <span className="topics-group-name">{topicTitles.get(group.topic) ?? group.topic}</span>{' '}
                  <span className="topics-group-count">{group.hits.length}</span>
                </h3>
                <MemoryRows
                  rows={group.hits}
                  topics={topics ?? undefined}
                  pattern={pattern}
                  editingId={editingId}
                  onStartEdit={startEdit}
                  onCancelEdit={cancelEdit}
                  onSaved={handleSaved}
                  onDirtyChange={handleMemoryDirty}
                  detailId={detailId}
                  onToggleDetail={toggleDetail}
                  onDeprecated={handleDeprecated}
                  onOpenSource={onOpenSource}
                />
              </section>
            ))}
          </>
        )}
    </>
  );

  const catalogBody = (
    <>
      {loadError && onRetryTopics && <ReadError label={loadError} detail="" retry={onRetryTopics} />}
      {error !== null ? <ReadError label={t('Couldn’t load topics.')} detail={error} retry={retry} />
        : !topics ? (loadError ? null : <p className="topics-notice" role="status">{t('Loading topics…')}</p>)
        : !visibleGroups.length ? (
          <p className="topics-notice" role="status">
            {topics.length ? t('No matching topics.') : t('No topics yet.')}
          </p>
        ) : visibleGroups.map(([category, rows]) => (
          <section className="topics-group" key={category || '__root__'}>
            {category && (
              <h3>
                <span className="topics-group-name">{category}</span>{' '}
                <span className="topics-group-count">{rows.length}</span>
              </h3>
            )}
            {rows.map((row) => {
              const { title } = topicLabels(row.topic, row.title);
              const open = expanded.has(row.topic);
              const state = groups[row.topic];
              const remaining = Math.max(0, (row.entries ?? 0) - (state?.entries.length ?? 0));
              return (
                <div
                  key={row.topic}
                  className="topic-card"
                  data-open={open || undefined}
                  ref={(node) => {
                    if (node) cardRefs.current.set(row.topic, node);
                    else cardRefs.current.delete(row.topic);
                  }}
                >
                  <div className="topic-card-head">
                    <button
                      type="button"
                      className="topic-card-toggle"
                      aria-expanded={open}
                      onClick={() => toggleTopic(row.topic)}
                    >
                      <ChevronDownIcon size={16} className="topic-card-chevron" />
                      <span className="topics-row-title">
                        {title}
                        {row.description && <small className="topics-row-desc">{row.description}</small>}
                      </span>
                      {row.entries !== undefined && <span className="topics-count">{entryCount(row.entries, t)}</span>}
                    </button>
                    <button
                      type="button"
                      className="topics-row-edit"
                      aria-label={t('Edit topic')}
                      onClick={(event) => {
                        event.stopPropagation();
                        confirmLeave(() => {
                          setEditingId(null);
                          setAdding(false);
                          setNotice('');
                          setExportError('');
                          setEditingTopic(row.topic);
                        });
                      }}
                    >
                      <EditIcon size={15} />
                    </button>
                  </div>
                  {state && (
                    <div className="topic-card-body">
                      <div className="topic-card-body-clip">
                        {state.loading && !state.entries.length ? (
                          <p className="topics-notice" role="status">{t('Loading entries…')}</p>
                        ) : state.entries.length > 0 ? (
                          <MemoryRows
                            rows={state.entries}
                            topics={topics ?? undefined}
                            pattern={null}
                            editingId={editingId}
                            onStartEdit={startEdit}
                            onCancelEdit={cancelEdit}
                            onSaved={handleSaved}
                            onDirtyChange={handleMemoryDirty}
                            detailId={detailId}
                            onToggleDetail={toggleDetail}
                            onDeprecated={handleDeprecated}
                            onOpenSource={onOpenSource}
                          />
                        ) : !state.error ? (
                          <p className="topics-notice">{t('No entries in this topic.')}</p>
                        ) : null}
                        {state.error && (
                          <div role="alert">
                            {state.error}{' '}
                            <button type="button" onClick={() => void loadTopic(row.topic, state.next ?? '')}>{t('Retry')}</button>
                          </div>
                        )}
                        {state.loading && state.entries.length > 0 && (
                          <p className="topics-notice" role="status">{t('Loading more…')}</p>
                        )}
                        {!state.loading && !state.error && state.next && (
                          <button
                            type="button"
                            className="topics-load-more"
                            disabled={editingId !== null || adding}
                            onClick={() => void loadTopic(row.topic, state.next!)}
                          >
                            {remaining > 0 ? t('Load more ({count} remaining)', { count: remaining }) : t('Load more')}
                          </button>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </section>
        ))}
    </>
  );

  return (
    <CommandDialog title={t('Documents')} className="command-panel topics-browser" overlayClass="fixed-panel-overlay" onClose={() => confirmLeave(onClose)}
      onKeyDown={(event) => {
        if (tab === 'topics' && editingTopic === null && !searching) {
          moveOption(event, Array.from(list.current?.querySelectorAll<HTMLButtonElement>('.topic-card-toggle') ?? []));
        } else if (tab === 'inferences' && !event.defaultPrevented) {
          // 页签内容收不到窗口上的按键：转发给内嵌的审核区。
          inferenceKeys.current?.(event);
        }
      }}>
      <header className="topics-head">
        <div className="topics-title">
          <h2>{t('Documents')}</h2>
          {tab === 'topics' && topics && (
            <span className="topics-total-badge" aria-live="polite">
              {loading ? t('Refreshing…')
                : searching ? (searchState?.loading ? t('Searching…') : memoryCount(hitCount, t))
                : totalEntries !== null ? memoryCount(totalEntries, t) : topics.length}
            </span>
          )}
        </div>
        <span className="confirm-anchor">
          <PanelCloseButton className="topics-close" aria-label={t('Close documents')}
            onClick={() => confirmLeave(onClose)} />
          <ConfirmPopover
            open={leaveGuard !== null}
            onDismiss={() => setLeaveGuard(null)}
            placement="bottom"
            align="end"
            ariaLabel={t('Confirm discard changes')}
          >
            <p>{t('Discard unsaved changes?')}</p>
            <div className="confirm-popover-actions">
              <button type="button" autoFocus onClick={() => setLeaveGuard(null)}>{t('Back')}</button>
              <button type="button" className="is-danger" onClick={() => {
                const run = leaveGuard;
                setLeaveGuard(null);
                run?.();
              }}>{t('Discard changes')}</button>
            </div>
          </ConfirmPopover>
        </span>
      </header>
      <TabBar tabs={documentTabs} active={tab} onChange={chooseTab} idPrefix="documents" ariaLabel={t('Document views')} />
      {tab === 'topics' && !editorVisible && (
        <div className="topics-view">
          <div className="topics-toolbar">
            {topics && topics.length > 0 && (
              <>
                <label className="review-search topics-search">
                  <SearchIcon size={16} />
                  <input
                    type="search"
                    aria-label={t('Search memories')}
                    placeholder={t('Search memories')}
                    value={query}
                    disabled={editingId !== null || adding}
                    onChange={(event) => {
                      setQuery(event.target.value);
                      setDetailId(null);
                      setNotice('');
                    }}
                  />
                </label>
              <select
                className="topics-filter"
                aria-label={t('Filter by topic')}
                value={topicFilter}
                disabled={editingId !== null || adding}
                onChange={(event) => {
                  setTopicFilter(event.target.value);
                  setDetailId(null);
                }}
              >
                <option value="">{t('All topics')}</option>
                {Array.from(grouped, ([category, rows]) => (
                  <optgroup key={category || '__root__'} label={category || t('No category')}>
                    <option value={`${CATEGORY_PREFIX}${category}`}>{t('All in {category}', { category: category || t('No category') })}</option>
                    {rows.map(row => (
                      <option key={row.topic} value={row.topic}>{topicLabels(row.topic, row.title).title}</option>
                    ))}
                  </optgroup>
                ))}
              </select>
              </>
            )}
            <button
              type="button"
              className="topics-all-btn"
              disabled={editingId !== null || adding}
              onClick={() => {
                setEditingId(null);
                setDetailId(null);
                setNotice('');
                setAdding(true);
              }}
            >
              {t('Add memory')}
            </button>
            <button type="button" className="topics-all-btn" disabled={exporting} onClick={() => void handleExport()}>
              <DownloadIcon size={14} />
              <span>{exporting ? t('Exporting…') : t('Export Markdown')}</span>
            </button>
          </div>
          {exportError && <p className="memory-notice topics-inline-notice topics-export-error" role="alert">{exportError}</p>}
          {notice && <p className="memory-notice topics-inline-notice" role="status">{notice}</p>}
          {adding && (
            <div className="topics-add">
              <MemoryEditor
                topic={addTopic}
                topics={topics ?? undefined}
                confirmAlign="end"
                onCancel={() => setAdding(false)}
                onSaved={handleSaved}
                onDirtyChange={handleMemoryDirty}
              />
            </div>
          )}
          <div ref={list} className="topics-scroll topics-catalog" role="region" aria-label={t('Topic list')}>
            {searching ? searchBody : catalogBody}
          </div>
        </div>
      )}
      {editorVisible && editingRow && (
        <div className="topics-view topics-editor-view">
          <header className="topics-editor-head">
            <button
              type="button"
              className="topics-back"
              aria-label={t('Back from edit topic')}
              onClick={() => setEditingTopic(null)}
            >
              <ArrowUpIcon size={16} />
              {t('Topics')}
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
            onSaved={handleTopicSaved}
            onMerged={handleTopicMerged}
          />
        </div>
      )}
      {tab === 'soul' && <div className="topics-view">
        <header className="topics-reader-head"><h2>{t('Soul')}</h2></header>
        <SoulEditor onDirtyChange={handleSoulDirty} />
      </div>}
      {tab === 'profile' && <div className="topics-view documents-tab-view">
        <DocumentResult line="/profile" onRun={onRun} />
      </div>}
      {tab === 'inferences' && <div className="topics-view documents-tab-view">
        <InferenceReview
          keyHandler={inferenceKeys}
          onCountChange={handleInferencesChange}
          onResolved={handleInferencesChange}
          onEditingChange={handleInferencesEditing}
        />
      </div>}
    </CommandDialog>
  );
}
