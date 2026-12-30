import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { DownloadIcon } from '../../shared/Icons';
import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { api } from '../../api/client';
import { resultPanelFor, type PendingAction, type ResultPanel, type ReviewPanel } from './commands';
type ReviewRow = ReviewPanel['rows'][number];
import { usePanelRead } from './usePanelRead';
import { Markdown } from '../../shared/Markdown';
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
  const { value: panel, error, retry } = usePanelRead<ResultPanel>(undefined, read);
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
}: {
  keyHandler?: { current: ((event: KeyboardEvent<HTMLDivElement>) => void) | null };
  scope?: 'documents' | 'inbox';
  onCountChange?: (total: number) => void;
}) {
  const [filterIndex, setFilterIndex] = useState(0);
  const [query, setQuery] = useState('');
  const debouncedQuery = useDebounced(query, SEARCH_DEBOUNCE_MS);
  const [rows, setRows] = useState<ReviewRow[]>([]);
  const [total, setTotal] = useState(0);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const moreInFlight = useRef(false);
  const onCountChangeRef = useRef(onCountChange);
  useEffect(() => { onCountChangeRef.current = onCountChange; }, [onCountChange]);

  const status = scope === 'inbox' ? 'hypothesis' : DOCUMENT_STATUSES[filterIndex] ?? 'confirmed';

  useEffect(() => {
    const controller = new AbortController();
    moreInFlight.current = false;
    setLoading(true);
    setLoadingMore(false);
    setLoadError('');
    setNextCursor(null);
    api.inferencesPage(status, debouncedQuery, '', REVIEW_PAGE_SIZE, controller.signal).then(
      (page) => {
        if (controller.signal.aborted) return;
        setRows(page.items);
        setTotal(page.total);
        if (!debouncedQuery) onCountChangeRef.current?.(page.total);
        setNextCursor(page.next);
        setLoading(false);
      },
      (reason: unknown) => {
        if (controller.signal.aborted) return;
        setLoadError(describeError(reason));
        setLoading(false);
      },
    );
    return () => controller.abort();
  }, [status, debouncedQuery, attempt]);

  const loadMore = useCallback(async () => {
    if (!nextCursor || moreInFlight.current) return;
    moreInFlight.current = true;
    setLoadingMore(true);
    try {
      const page = await api.inferencesPage(status, debouncedQuery, nextCursor, REVIEW_PAGE_SIZE);
      setRows((prev) => {
        const seen = new Set(prev.map((item) => item.id));
        return [...prev, ...page.items.filter((item) => !seen.has(item.id))];
      });
      setTotal(page.total);
      setNextCursor(page.next);
    } catch (reason) {
      setLoadError(describeError(reason));
    } finally {
      moreInFlight.current = false;
      setLoadingMore(false);
    }
  }, [debouncedQuery, nextCursor, status]);

  const resolve = useCallback(async (action: PendingAction, id: string, text?: string) => {
    const result = await api.resolveInference(id, action, text);
    if (scope === 'documents' && action === 'edit' && status === 'confirmed') {
      setRows((prev) => prev.map((row) => (
        row.id === id ? { ...row, id: result.id, text: text?.trim() || row.text } : row
      )));
    } else {
      setRows((prev) => prev.filter((row) => row.id !== id));
      setTotal((prev) => {
        const next = Math.max(0, prev - 1);
        if (!debouncedQuery) onCountChange?.(next);
        return next;
      });
    }
  }, [debouncedQuery, onCountChange, scope, status]);

  const panel: ReviewPanel = {
    kind: 'inferences',
    title: scope === 'inbox' ? 'Pending inferences' : 'Inferences',
    rows,
    count: total,
    loading,
    loadError: loadError || undefined,
  };

  return (
    <PendingReview
      panel={panel}
      onRetry={() => setAttempt((value) => value + 1)}
      onResolve={resolve}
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
      onFilterChange={setFilterIndex}
      keyHandler={keyHandler}
    />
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
  const [rows, setRows] = useState<ReviewRow[]>([]);
  const [total, setTotal] = useState(0);
  const [nextCursor, setNextCursor] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const moreInFlight = useRef(false);
  const childKeyHandler = useRef<((event: KeyboardEvent<HTMLDivElement>) => void) | null>(null);

  useEffect(() => { setTab(initialTab); }, [initialTab]);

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
  const updateSuggestionsCount = useCallback((value: number) => updateCount('suggestions', value), [updateCount]);

  useEffect(() => {
    if (tab !== 'facts') return;
    const controller = new AbortController();
    moreInFlight.current = false;
    setLoading(true);
    setLoadingMore(false);
    setLoadError('');
    setNextCursor(null);
    api.pendingPage(debouncedQuery, 0, REVIEW_PAGE_SIZE, controller.signal).then(
      (page) => {
        if (controller.signal.aborted) return;
        setRows(page.items);
        setTotal(page.total);
        if (!debouncedQuery) updateCount('facts', page.total);
        setNextCursor(page.next);
        setLoading(false);
      },
      (reason: unknown) => {
        if (controller.signal.aborted) return;
        setLoadError(describeError(reason));
        setLoading(false);
      },
    );
    return () => controller.abort();
  }, [tab, debouncedQuery, attempt, updateCount]);

  const loadMoreFacts = useCallback(async () => {
    if (nextCursor === null || moreInFlight.current) return;
    moreInFlight.current = true;
    setLoadingMore(true);
    try {
      const page = await api.pendingPage(debouncedQuery, nextCursor, REVIEW_PAGE_SIZE);
      setRows((prev) => {
        const seen = new Set(prev.map((item) => item.id));
        return [...prev, ...page.items.filter((item) => !seen.has(item.id))];
      });
      setTotal(page.total);
      setNextCursor(page.next);
    } catch (reason) {
      setLoadError(describeError(reason));
    } finally {
      moreInFlight.current = false;
      setLoadingMore(false);
    }
  }, [debouncedQuery, nextCursor]);

  const resolveFact = useCallback(async (action: PendingAction, id: string, text?: string) => {
    const result = await api.resolvePending(id, action, text);
    setRows((prev) => prev.filter((row) => row.id !== id));
    setTotal(result.pending_count);
    updateCount('facts', result.pending_count);
    onChanged?.();
  }, [onChanged, updateCount]);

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
      onClose={onClose}
      onKeyDown={(event) => {
        if (tab === 'facts' || tab === 'inferences') {
          childKeyHandler.current?.(event);
          if (event.defaultPrevented) return;
        }
        if (event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          onClose();
        }
      }}
    >
      <header className="pending-header">
        <div className="inbox-title-row">
          <div className="confirm-title">{t('Inbox')}</div>
          {grandTotal !== null && <span className="inbox-total-count" aria-live="polite">{grandTotal}</span>}
        </div>
        <PanelCloseButton aria-label={t('Close pending review')} onClick={onClose} />
      </header>
      <TabBar
        tabs={inboxTabs}
        active={tab}
        onChange={setTab}
        idPrefix="inbox"
        ariaLabel={t('Inbox sections')}
      />
      {tab === 'inferences' ? (
        <InferenceReview
          scope="inbox"
          keyHandler={childKeyHandler}
          onCountChange={updateInferencesCount}
        />
      ) : tab === 'suggestions' ? (
        <MaintenanceReview
          embedded
          onClose={onClose}
          onCountChange={updateSuggestionsCount}
        />
      ) : (
        <PendingReview
          panel={factsPanel}
          embedded
          serverPaginated
          hasMore={nextCursor !== null}
          loadingMore={loadingMore}
          onLoadMore={() => { void loadMoreFacts(); }}
          query={query}
          onQueryChange={setQuery}
          onRetry={() => setAttempt((value) => value + 1)}
          onResolve={resolveFact}
          onClose={onClose}
          keyHandler={childKeyHandler}
        />
      )}
    </CommandDialog>
  );
}
