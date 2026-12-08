import { describeError } from '../../shared/errors';
import { useCallback, useEffect, useState, type KeyboardEvent } from 'react';
import { api } from '../../api/client';
import { panelFor, resultPanelFor, type PendingAction, type ResultPanel, type ReviewPanel } from './commands';
import { cachedReview, saveReview } from './reviewCache';
import { usePanelRead } from './usePanelRead';
import { Markdown } from '../../shared/Markdown';
import { PendingReview } from './PendingReview';

/** 结果面板的页签内视图：与弹窗版同源的结构与样式，不带返回与关闭按钮。 */
function ResultView({ panel, onRun }: { panel: ResultPanel; onRun: (line: string) => void | Promise<unknown> }) {
  const [working, setWorking] = useState<string | null>(null);
  const [actionError, setActionError] = useState('');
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

  return (
    <div className="result-embedded">
      <header className="result-header"><h2>{panel.title}</h2></header>
      {panel.metadata && panel.metadata.length > 0 &&
        <ul className="result-metadata">{panel.metadata.map((item) => <li key={item}>{item}</li>)}</ul>}
      {(panel.message || grouped) && <div className="result-scroll" tabIndex={0}>
        {grouped ? panel.groups?.map((group) => <section className="result-group" key={group.title}>
          <h3>{group.title}</h3>
          <dl>{group.fields.map(({ label, value }) => <div key={label}><dt>{label}</dt><dd><span>{value}</span></dd></div>)}</dl>
        </section>) : panel.reading
          ? <article className="result-article"><Markdown text={panel.message} reading /></article>
          : <div className="result-text" role={panel.feedback === 'error' ? 'alert' : 'status'}>{panel.message}</div>}
      </div>}
      {actionError && <p className="result-error" role="alert">{actionError}</p>}
      {actions.length > 0 && (
        <div className="confirm-actions result-actions">
          {actions.map((action) => (
            <button type="button" key={action.line} className={action.primary ? 'result-primary' : undefined}
              disabled={working !== null} aria-busy={working === action.line}
              onClick={() => void run(action.line)}>
              {working === action.line ? 'Working…' : action.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

/** Documents 的 Profile 页签：在窗口内读取并展示命令结果，不另开弹窗。 */
export function DocumentResult({ line, onRun }: { line: string; onRun: (line: string) => void | Promise<unknown> }) {
  const read = useCallback(
    async () => resultPanelFor(await api.runCommand({ line, session_id: null, confirmed: false })),
    [line],
  );
  const { value: panel, error, retry } = usePanelRead<ResultPanel>(undefined, read);
  if (error !== null) {
    return (
      <div className="topics-error">
        <p role="alert">{error}</p>
        <button type="button" onClick={retry}>Retry</button>
      </div>
    );
  }
  if (!panel) return <p className="topics-notice" role="status">Loading…</p>;
  return <ResultView panel={panel} onRun={onRun} />;
}

const INFERENCE_VERBS: Record<PendingAction, string> = { approve: 'confirm', reject: 'reject', edit: 'correct' };

/** Documents 或 Inbox 的 Inferences 页签：按 scope 展示已生效/历史推断或待审推断。 */
export function InferenceReview({
  keyHandler,
  scope = 'documents',
}: {
  keyHandler?: { current: ((event: KeyboardEvent<HTMLDivElement>) => void) | null };
  scope?: 'documents' | 'inbox';
}) {
  // 缓存先行显示，随后由本次读取覆盖；缓存只在内存里，刷新页面即清空。
  const [panel, setPanel] = useState<ReviewPanel | null>(() => {
    const cached = cachedReview('inferences');
    return cached
      ? { kind: 'inferences', title: 'Inference review', rows: cached.rows, count: cached.count, loading: true }
      : null;
  });
  const [loadError, setLoadError] = useState('');
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoadError('');
    api.runCommand({ line: '/inferences', session_id: null, confirmed: false }).then(
      (result) => {
        if (controller.signal.aborted) return;
        const next = panelFor(result);
        if (!next || !('rows' in next) || next.kind !== 'inferences') {
          setLoadError(result.message || 'Could not read inferences.');
          return;
        }
        saveReview('inferences', { rows: next.rows, count: next.count });
        setPanel(next);
      },
      (reason: unknown) => { if (!controller.signal.aborted) setLoadError(describeError(reason)); },
    );
    return () => controller.abort();
  }, [attempt]);

  const resolve = useCallback(async (action: PendingAction, id: string, text?: string) => {
    const result = await api.runCommand({
      line: `/inferences ${INFERENCE_VERBS[action]} ${id}`,
      inference_text: text,
      session_id: null,
      confirmed: true,
    });
    const next = panelFor(result);
    if (result.status !== 'ok' || !next || !('rows' in next) || next.kind !== 'inferences') {
      throw new Error(result.message || 'Unable to update the inference.');
    }
    saveReview('inferences', { rows: next.rows, count: next.count });
    setPanel(next);
  }, []);

  if (!panel) {
    return loadError ? (
      <div className="topics-error">
        <p role="alert">{loadError}</p>
        <button type="button" onClick={() => setAttempt((value) => value + 1)}>Retry</button>
      </div>
    ) : <p className="topics-notice" role="status">Loading inferences…</p>;
  }
  return <PendingReview panel={panel} onRetry={() => setAttempt((value) => value + 1)}
    onResolve={resolve} onClose={() => {}} embedded inferenceScope={scope} keyHandler={keyHandler} />;
}
