import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { DownloadIcon } from '../../shared/Icons';
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { api } from '../../api/client';
import { resultPanelFor, type PendingAction, type ResultPanel, type ReviewPanel } from './commands';
type ReviewRow = ReviewPanel['rows'][number];
import { usePanelRead } from './usePanelRead';
import { Markdown } from '../../shared/Markdown';
import type { TopicDirectoryItem } from '../../types';
import { PanelCloseButton } from '../../shared/PanelButtons';
import { TabBar } from '../../shared/TabBar';
import { CommandDialog } from './CommandUI';
import { MaintenanceReview } from './MaintenanceReview';
import { PendingReview, type InboxTab } from './PendingReview';

const REVIEW_PAGE_SIZE = 30;
const SEARCH_DEBOUNCE_MS = 250;
const DOCUMENT_STATUSES = ['confirmed', 'deprecated'] as const;
const INBOX_TABS = [
  { key: 'facts', label: 'Facts' },
  { key: 'inferences', label: 'Inferences' },
  { key: 'suggestions', label: 'Suggestions' },
] as const;

function useDebounced(value: string, delayMs: number): string {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delayMs);
    return () => window.clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}

/** 结果面板的页签内视图：与弹窗版同源的结构与样式，不带返回与关闭按钮。 */
function ResultView({ panel, onRun, exportProfile }: { panel: ResultPanel; onRun: (line: string) => void | Promise<unknown>; exportProfile?: boolean }) {
  const t = useT();
  const [working, setWorking] = useState<string | null>(null);
  const [actionError, setActionError] = useState('');
  const [exporting, setExporting] = useState(false);
  const [exportNotice, setExportNotice] = useState('');
  const actions = panel.actions ?? [];
  const grouped = Boolean(panel.groups?.length);

  async function run(line: string) {
    if (working !== null) return;
    setWorking(line);
    setActionError('');
    try { await onRun(line); }
    catch (failure) { setActionError(describeError(failure)); }
    finally { setWorking(null); }
  }

  async function handleExportProfile() {
    if (exporting) return;
    setExporting(true);
    setActionError('');
    setExportNotice('');
    try {
      const filename = await api.exportDocumentsMarkdown('profile');
      setExportNotice(t('Exported {filename}', { filename }));
    } catch (failure) {
      setActionError(describeError(failure));
    } finally {
      setExporting(false);
    }
  }

  return (
    <div className="result-embedded">
      <header className="result-header topics-reader-bar">
        <h2>{t(panel.title)}</h2>
        {exportProfile && (
          <button
            type="button"
            className="topics-all-btn"
            disabled={exporting}
            onClick={() => void handleExportProfile()}
          >
            <DownloadIcon size={14} />
            <span>{exporting ? t('Exporting…') : t('Export Markdown')}</span>
          </button>
        )}
      </header>
      {exportNotice && <p className="memory-notice topics-inline-notice" role="status">{exportNotice}</p>}
      {panel.metadata && panel.metadata.length > 0 &&
        <ul className="result-metadata">{panel.metadata.map((item) => <li key={item}>{item}</li>)}</ul>}
      {(panel.message || grouped) && <div className="result-scroll" tabIndex={0}>
        {grouped ? panel.groups?.map((group) => <section className="result-group" key={group.title}>
          <h3>{t(group.title)}</h3>
          <dl>{group.fields.map(({ label, value }) => <div key={label}><dt>{t(label)}</dt><dd><span>{t(value)}</span></dd></div>)}</dl>
        </section>) : panel.reading
          ? <article className="result-article"><Markdown text={panel.message} reading /></article>
          : <div className="result-text" role={panel.feedback === 'error' ? 'alert' : 'status'}>{t(panel.message)}</div>}
      </div>}
      {actionError && <p className="result-error" role="alert">{actionError}</p>}
      {actions.length > 0 && (
        <div className="confirm-actions result-actions">
          {actions.map((action) => (
            <button type="button" key={action.line} className={action.primary ? 'result-primary' : undefined}
              disabled={working !== null} aria-busy={working === action.line}
              onClick={() => void run(action.line)}>
              {working === action.line ? t('Working…') : t(action.label)}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

/** Documents 的 Profile 页签：在窗口内读取并展示命令结果，不另开弹窗。 */
export function DocumentResult({ line, onRun }: { line: string; onRun: (line: string) => void | Promise<unknown> }) {
  const t = useT();
  const read = useCallback(
    async () => resultPanelFor(await api.runCommand({ line, session_id: null, confirmed: false })),
    [line],
  );
  const { value: panel, error, retry } = usePanelRead<ResultPanel>(undefined, read, true, line);
  if (error !== null) {
    return (
      <div className="topics-error">
        <p role="alert">{error}</p>
        <button type="button" onClick={retry}>{t('Retry')}</button>
      </div>
    );
  }
  if (!panel) return <p className="topics-notice" role="status">{t('Loading…')}</p>;
  return <ResultView panel={panel} onRun={onRun} exportProfile={line === '/profile'} />;
}

/** Documents 或 Inbox 的 Inferences 页签：按状态后端游标分页，滚动到底自动续加载。 */
export function InferenceReview({
  keyHandler,
  scope = 'documents',
  onCountChange,
  onResolved,
  onEditingChange,
}: {
  keyHandler?: { current: ((event: KeyboardEvent<HTMLDivElement>) => void) | null };
  scope?: 'documents' | 'inbox';
  onCountChange?: (total: number) => void;
  onResolved?: () => void;
  onEditingChange?: (editing: boolean) => void;
}) {
  const [filterIndex, setFilterIndex] = useState(0);
  const [query, setQuery] = useState('');
  const debouncedQuery = useDebounced(query, SEARCH_DEBOUNCE_MS);
  const [topic, setTopic] = useState('');
  const [availableKinds, setAvailableKinds] = useState<string[]>([]);
  const [rows, setRows] = useState<ReviewRow[]>([]);
  const [total, setTotal] = useState(0);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [moreError, setMoreError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const moreInFlight = useRef(false);
  const requestVersion = useRef(0);
  const moreController = useRef<AbortController | null>(null);
  const onCountChangeRef = useRef(onCountChange);
  useEffect(() => { onCountChangeRef.current = onCountChange; }, [onCountChange]);
  const onResolvedRef = useRef(onResolved);
  useEffect(() => { onResolvedRef.current = onResolved; }, [onResolved]);

  const t = useT();
  const status = scope === 'inbox' ? 'hypothesis' : DOCUMENT_STATUSES[filterIndex] ?? 'confirmed';
  const keepsEdited = scope === 'documents' && status === 'confirmed';

  const topicOptions = useMemo<TopicDirectoryItem[]>(() => {
    const names = topic && !availableKinds.includes(topic) ? [topic, ...availableKinds] : availableKinds;
    return names.map((kind) => ({ topic: kind, title: kind, entries: 0, updated: '' }));
  }, [availableKinds, topic]);

  const handleFilterChange = useCallback((next: number) => {
    setFilterIndex(next);
    setTopic('');
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const version = ++requestVersion.current;
    moreController.current?.abort();
    moreController.current = null;
    moreInFlight.current = false;
    setLoading(true);
    setLoadingMore(false);
    setLoadError('');
    setMoreError('');
    setRows([]);
    setTotal(0);
    setNextCursor(null);
    api.inferencesPage(status, debouncedQuery, '', REVIEW_PAGE_SIZE, controller.signal, topic).then(
      (page) => {
        if (controller.signal.aborted || version !== requestVersion.current) return;
        setRows(page.items);
        setTotal(page.total);
        if (page.topics) setAvailableKinds(page.topics);
        if (!debouncedQuery && !topic) onCountChangeRef.current?.(page.total);
        setNextCursor(page.next);
        setLoading(false);
      },
      (reason: unknown) => {
        if (controller.signal.aborted || version !== requestVersion.current) return;
        setLoadError(describeError(reason));
        setLoading(false);
      },
    );
    return () => {
      controller.abort();
      moreController.current?.abort();
      moreController.current = null;
    };
  }, [status, debouncedQuery, topic, attempt]);

  const loadMore = useCallback(async () => {
    if (!nextCursor || moreInFlight.current) return;
    const version = requestVersion.current;
    const controller = new AbortController();
    moreController.current?.abort();
    moreController.current = controller;
    moreInFlight.current = true;
    setLoadingMore(true);
    setMoreError('');
    try {
      const page = await api.inferencesPage(
        status, debouncedQuery, nextCursor, REVIEW_PAGE_SIZE, controller.signal, topic,
      );
      if (controller.signal.aborted || version !== requestVersion.current) return;
      setRows((prev) => {
        const seen = new Set(prev.map((item) => item.id));
        return [...prev, ...page.items.filter((item) => !seen.has(item.id))];
      });
      setTotal(page.total);
      setNextCursor(page.next);
    } catch (reason) {
      if (!controller.signal.aborted && version === requestVersion.current) {
        setMoreError(describeError(reason));
      }
    } finally {
      if (moreController.current === controller) {
        moreController.current = null;
        moreInFlight.current = false;
        setLoadingMore(false);
      }
    }
  }, [debouncedQuery, nextCursor, status, topic]);

  const retryMore = useCallback(() => {
    setMoreError('');
    void loadMore();
  }, [loadMore]);

  const resolve = useCallback(async (action: PendingAction, id: string, text?: string) => {
    const result = await api.resolveInference(id, action, text);
    if (keepsEdited && action === 'edit') {
      // 已确认推断的修正就地更新，不移出列表。
      setRows((prev) => prev.map((row) => (
        row.id === id ? { ...row, id: result.id, text: text?.trim() || row.text } : row
      )));
      return;
    }
    setTotal((prev) => {
      const next = Math.max(0, prev - 1);
      if (onResolvedRef.current) onResolvedRef.current();
      else if (!debouncedQuery && !topic) onCountChangeRef.current?.(next);
      return next;
    });
  }, [debouncedQuery, keepsEdited, topic]);

  const removeRow = useCallback((id: string) => {
    setRows((prev) => prev.filter((row) => row.id !== id));
  }, []);

  const panel: ReviewPanel = {
    kind: 'inferences',
    title: scope === 'inbox' ? 'Pending inferences' : 'Inferences',
    rows,
    count: total,
    loading,
    loadError: loadError || undefined,
  };

  return (
    <>
      <PendingReview
        panel={panel}
        onRetry={() => setAttempt((value) => value + 1)}
        onResolve={resolve}
        onRemove={removeRow}
        keepsEdited={keepsEdited}
        onClose={() => {}}
        embedded
        inferenceScope={scope}
        serverPaginated
        hasMore={nextCursor !== null}
        loadingMore={loadingMore}
        onLoadMore={() => { void loadMore(); }}
        query={query}
        onQueryChange={setQuery}
        filterIndex={filterIndex}
        onFilterChange={handleFilterChange}
        topicOptions={topicOptions}
        topic={topic}
        onTopicChange={setTopic}
        keyHandler={keyHandler}
        onEditingChange={onEditingChange}
      />
      {moreError && (
        <div className="topics-inline-notice" role="alert">
          {t('Couldn’t load more.')} {moreError}{' '}
          <button type="button" onClick={retryMore}>{t('Retry')}</button>
        </div>
      )}
    </>
  );
}

/** 独立居中 Inbox 窗口：Facts / Inferences / Suggestions 全部按需分页加载。 */
export function InboxPanel({
  initialTab = 'facts',
  onClose,
  onChanged,
}: {
  initialTab?: InboxTab;
  onClose: () => void;
  onChanged?: () => void;
}) {
  const t = useT();
  const [tab, setTab] = useState<InboxTab>(initialTab);
  const [counts, setCounts] = useState<{ facts: number; inferences: number; suggestions: number } | null>(null);
  const [query, setQuery] = useState('');
  const debouncedQuery = useDebounced(query, SEARCH_DEBOUNCE_MS);
  const [topic, setTopic] = useState('');
  const [directoryTopics, setDirectoryTopics] = useState<TopicDirectoryItem[]>([]);
  const [pendingTopics, setPendingTopics] = useState<string[] | null>(null);
  const [rows, setRows] = useState<ReviewRow[]>([]);
  const [total, setTotal] = useState(0);
  const [nextCursor, setNextCursor] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [moreError, setMoreError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [factsEditing, setFactsEditing] = useState(false);
  const [inferencesEditing, setInferencesEditing] = useState(false);
  const editing = factsEditing || inferencesEditing;
  const [tabHint, setTabHint] = useState('');
  const moreInFlight = useRef(false);
  const requestVersion = useRef(0);
  const moreController = useRef<AbortController | null>(null);
  const childKeyHandler = useRef<((event: KeyboardEvent<HTMLDivElement>) => void) | null>(null);

  useEffect(() => {
    if (!editing) setTabHint('');
  }, [editing]);

  const handleClose = useCallback(() => {
    if (editing) {
      setTabHint(t('Finish or cancel the current edit before closing.'));
      return;
    }
    onClose();
  }, [editing, onClose, t]);

  useEffect(() => { setTab(initialTab); }, [initialTab]);
  // 主题目录用于为候选主题补齐可读标题；读取失败时回退展示原始路径。
  useEffect(() => {
    const controller = new AbortController();
    api.topics(controller.signal).then(
      (result) => { if (!controller.signal.aborted) setDirectoryTopics(result.topics); },
      () => undefined,
    );
    return () => controller.abort();
  }, []);

  const topicOptions = useMemo<TopicDirectoryItem[]>(() => {
    if (pendingTopics === null) return directoryTopics;
    const byKey = new Map(directoryTopics.map((item) => [item.topic, item]));
    const names = topic && !pendingTopics.includes(topic) ? [topic, ...pendingTopics] : pendingTopics;
    return names.map((key) => byKey.get(key) ?? { topic: key, title: '', entries: 0, updated: '' });
  }, [directoryTopics, pendingTopics, topic]);

  useEffect(() => {
    const controller = new AbortController();
    api.inboxCounts(controller.signal).then(
      (result) => {
        if (!controller.signal.aborted) {
          setCounts({ facts: result.facts, inferences: result.inferences, suggestions: result.suggestions });
        }
      },
      () => undefined,
    );
    return () => controller.abort();
  }, []);

  const updateCount = useCallback((key: InboxTab, value: number) => {
    setCounts((prev) => (prev ? { ...prev, [key]: value } : prev));
  }, []);
  const updateInferencesCount = useCallback((value: number) => updateCount('inferences', value), [updateCount]);
  const decrementInferencesCount = useCallback(() => {
    setCounts((prev) => (prev ? { ...prev, inferences: Math.max(0, prev.inferences - 1) } : prev));
  }, []);
  const updateSuggestionsCount = useCallback((value: number) => updateCount('suggestions', value), [updateCount]);

  useEffect(() => {
    if (tab !== 'facts') return;
    const controller = new AbortController();
    const version = ++requestVersion.current;
    moreController.current?.abort();
    moreController.current = null;
    moreInFlight.current = false;
    setLoading(true);
    setLoadingMore(false);
    setLoadError('');
    setMoreError('');
    setRows([]);
    setTotal(0);
    setNextCursor(null);
    api.pendingPage(debouncedQuery, 0, REVIEW_PAGE_SIZE, controller.signal, topic).then(
      (page) => {
        if (controller.signal.aborted || version !== requestVersion.current) return;
        setRows(page.items);
        setTotal(page.total);
        if (page.topics) setPendingTopics(page.topics);
        if (!debouncedQuery && !topic) updateCount('facts', page.total);
        setNextCursor(page.next);
        setLoading(false);
      },
      (reason: unknown) => {
        if (controller.signal.aborted || version !== requestVersion.current) return;
        setLoadError(describeError(reason));
        setLoading(false);
      },
    );
    return () => {
      controller.abort();
      moreController.current?.abort();
      moreController.current = null;
    };
  }, [tab, debouncedQuery, topic, attempt, updateCount]);

  const loadMoreFacts = useCallback(async () => {
    if (nextCursor === null || moreInFlight.current) return;
    const version = requestVersion.current;
    const controller = new AbortController();
    moreController.current?.abort();
    moreController.current = controller;
    moreInFlight.current = true;
    setLoadingMore(true);
    setMoreError('');
    try {
      const page = await api.pendingPage(debouncedQuery, nextCursor, REVIEW_PAGE_SIZE, controller.signal, topic);
      if (controller.signal.aborted || version !== requestVersion.current) return;
      setRows((prev) => {
        const seen = new Set(prev.map((item) => item.id));
        return [...prev, ...page.items.filter((item) => !seen.has(item.id))];
      });
      setTotal(page.total);
      setNextCursor(page.next);
    } catch (reason) {
      if (!controller.signal.aborted && version === requestVersion.current) {
        setMoreError(describeError(reason));
      }
    } finally {
      if (moreController.current === controller) {
        moreController.current = null;
        moreInFlight.current = false;
        setLoadingMore(false);
      }
    }
  }, [debouncedQuery, nextCursor, topic]);

  const retryMoreFacts = useCallback(() => {
    setMoreError('');
    void loadMoreFacts();
  }, [loadMoreFacts]);

  const resolveFact = useCallback(async (action: PendingAction, id: string, text?: string) => {
    const result = await api.resolvePending(id, action, text);
    setTotal((prev) => (debouncedQuery || topic ? Math.max(0, prev - 1) : result.pending_count));
    updateCount('facts', result.pending_count);
    onChanged?.();
  }, [debouncedQuery, onChanged, topic, updateCount]);

  const removeFact = useCallback((id: string) => {
    setRows((prev) => prev.filter((row) => row.id !== id));
  }, []);

  const grandTotal = counts ? counts.facts + counts.inferences + counts.suggestions : null;
  const inboxTabs = INBOX_TABS.map((item) => ({
    key: item.key,
    label: t(item.label),
    count: counts ? counts[item.key] : undefined,
  }));

  const factsPanel: ReviewPanel = {
    kind: 'pending',
    title: 'Pending review',
    rows,
    count: total,
    loading,
    loadError: loadError || undefined,
  };

  return (
    <CommandDialog
      title={t('Inbox')}
      className="command-panel pending-review inbox-dialog"
      overlayClass="fixed-panel-overlay"
      onClose={handleClose}
      onKeyDown={(event) => {
        if (tab === 'facts' || tab === 'inferences') {
          childKeyHandler.current?.(event);
          if (event.defaultPrevented) return;
        }
        if (event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          handleClose();
        }
      }}
    >
      <header className="pending-header">
        <div className="inbox-title-row">
          <div className="confirm-title">{t('Inbox')}</div>
          {grandTotal !== null && <span className="inbox-total-count" aria-live="polite">{grandTotal}</span>}
        </div>
        <PanelCloseButton aria-label={t('Close pending review')} onClick={handleClose} />
      </header>
      <TabBar
        tabs={inboxTabs}
        active={tab}
        onChange={(next) => {
          if (next === tab) return;
          if (editing) {
            setTabHint(t('Finish or cancel the current edit before switching tabs.'));
            return;
          }
          setTabHint('');
          setTab(next);
        }}
        idPrefix="inbox"
        ariaLabel={t('Inbox sections')}
      />
      {tabHint && <p className="pending-meta" role="status">{tabHint}</p>}
      {tab === 'inferences' ? (
        <InferenceReview
          scope="inbox"
          keyHandler={childKeyHandler}
          onCountChange={updateInferencesCount}
          onResolved={decrementInferencesCount}
          onEditingChange={setInferencesEditing}
        />
      ) : tab === 'suggestions' ? (
        <MaintenanceReview
          embedded
          onClose={handleClose}
          onCountChange={updateSuggestionsCount}
        />
      ) : (
        <>
          <PendingReview
            panel={factsPanel}
            embedded
            serverPaginated
            hasMore={nextCursor !== null}
            loadingMore={loadingMore}
            onLoadMore={() => { void loadMoreFacts(); }}
            query={query}
            onQueryChange={setQuery}
            topicOptions={topicOptions}
            topic={topic}
            onTopicChange={setTopic}
            onRetry={() => setAttempt((value) => value + 1)}
            onResolve={resolveFact}
            onRemove={removeFact}
            onClose={onClose}
            keyHandler={childKeyHandler}
            onEditingChange={setFactsEditing}
          />
          {moreError && (
            <div className="topics-inline-notice" role="alert">
              {t('Couldn’t load more.')} {moreError}{' '}
              <button type="button" onClick={retryMoreFacts}>{t('Retry')}</button>
            </div>
          )}
        </>
      )}
    </CommandDialog>
  );
}
