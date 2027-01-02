import { describeError } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { useCallback, useEffect, useState } from 'react';
import { api } from '../../api/client';
import { initialChatState, loadHistory, toggleSegment, type ChatState } from '../chat/chat';
import { useAttemptPreview } from '../chat/useAttemptPreview';
import type { SessionInfo } from '../../types';
import { CommandDialog } from '../commands/CommandUI';
import { MessageList } from '../chat/MessageList';
import { PanelCloseButton } from '../../shared/PanelButtons';

export function ArchivePanel({ onClose, onRestore, onDelete, initialSelected, focusDelete = true }: {
  initialSelected?: SessionInfo;
  focusDelete?: boolean;
  onClose: () => void;
  onRestore: () => Promise<void>;
  onDelete: (row: SessionInfo) => void;
}) {
  const t = useT();
  const [rows, setRows] = useState<SessionInfo[]>([]);
  const [selected, setSelected] = useState<SessionInfo | null>(initialSelected ?? null);
  const [history, setHistory] = useState<ChatState | null>(null);
  const [error, setError] = useState('');
  const [exportNotice, setExportNotice] = useState('');
  const [exporting, setExporting] = useState(false);
  const [loading, setLoading] = useState(true);
  const [more, setMore] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [reloading, setReloading] = useState(false);
  const updateHistory = useCallback((updater: (prev: ChatState) => ChatState) => {
    setHistory(prev => (prev ? updater(prev) : prev));
  }, []);
  const attemptPreview = useAttemptPreview(selected?.id ?? null, true, updateHistory);
  useEffect(() => {
    let alive = true;
    api.listArchive().then(result => {
      if (alive) { setRows(result.items); setMore(result.items.length === 500); }
    })
      .catch(e => { if (alive) setError(describeError(e)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, []);
  useEffect(() => {
    if (!selected) return;
    let alive = true;
    setHistory(null);
    api.archivedHistory(selected.id).then(result => { if (alive) setHistory(loadHistory(initialChatState, result, true)); })
      .catch(e => { if (alive) setError(describeError(e)); });
    return () => { alive = false; };
  }, [selected]);
  async function reloadList() {
    if (reloading) return;
    setReloading(true);
    setError('');
    try {
      const result = await api.listArchive();
      setRows(result.items);
      setMore(result.items.length === 500);
    } catch (e) {
      setError(describeError(e));
    } finally {
      setReloading(false);
    }
  }
  async function loadMore() {
    setLoading(true);
    try {
      const page = await api.listArchive(rows.length);
      setRows(previous => [...new Map([...previous, ...page.items].map(row => [row.id, row])).values()]);
      setMore(page.items.length === 500);
      setError('');
    } catch (e) { setError(describeError(e)); }
    finally { setLoading(false); }
  }
  async function restore() {
    if (!selected || restoring) return;
    const target = selected;
    const previousRows = rows;
    setRestoring(true);
    setRows(previous => previous.filter(row => row.id !== target.id));
    setSelected(null);
    setError('');
    try {
      await api.restoreSession(target.id);
      void onRestore();
    } catch (e) {
      setRows(previousRows);
      setSelected(target);
      setError(describeError(e));
    } finally { setRestoring(false); }
  }
  async function exportMarkdown() {
    if (!selected || exporting) return;
    setExporting(true);
    setError('');
    setExportNotice('');
    try {
      const filename = await api.exportSessionMarkdown(selected.id, true);
      setExportNotice(t('Exported {filename}', { filename }));
    } catch (e) {
      setError(describeError(e));
    } finally {
      setExporting(false);
    }
  }
  return (
    <CommandDialog title={t('Archive')} className="command-panel archive-panel" onClose={onClose}>
      <header className="pending-header">
        <strong>{t('Archive')}</strong>
        <PanelCloseButton aria-label={t('Close Archive')} onClick={onClose} />
      </header>
      {error && <div role="alert">{error}</div>}
      {exportNotice && <div className="archive-notice" role="status">{exportNotice}</div>}
      {selected ? <>
        <div className="archive-controls">
          <button type="button" onClick={() => { setSelected(null); setError(''); setExportNotice(''); }}>{t('Back')}</button>
          <strong>{selected.title}</strong>
        </div>
        {(history || !error) && <MessageList archived loading={!history}
          messages={history?.messages ?? initialChatState.messages} sessionId={selected.id}
          onToggle={id => setHistory(prev => prev && toggleSegment(prev, id))}
          onSwitchAttempt={attemptPreview.switchAttempt}
          switchingAttempt={attemptPreview.switchingAttempt}
          attemptErrors={attemptPreview.attemptErrors} />}
        <footer className="archive-controls">
          <button type="button" disabled={restoring} onClick={() => void restore()}>{t('Restore to chats')}</button>
          <button type="button" disabled={restoring || exporting} onClick={() => void exportMarkdown()}>
            {exporting ? t('Exporting…') : t('Export Markdown')}
          </button>
          <button type="button" className="archive-purge" autoFocus={!!initialSelected && focusDelete} disabled={restoring} onClick={() => onDelete(selected)}>{t('Delete permanently…')}</button>
        </footer>
      </> : <div className="archive-list">
        {loading && !rows.length ? (
          <p role="status">{t('Loading…')}</p>
        ) : !rows.length && !error && !reloading ? (
          <p>{t('No archived conversations.')}</p>
        ) : null}
        {!rows.length && (error || reloading) && (
          <div className="archive-list-error">
            <button type="button" disabled={reloading} onClick={() => void reloadList()}>
              {reloading ? t('Loading…') : t('Retry')}
            </button>
          </div>
        )}
        {rows.map(row => <button type="button" className="session" key={row.id}
          onClick={() => { setHistory(null); setSelected(row); setError(''); setExportNotice(''); }}>{row.title}</button>)}
        {more && <button type="button" disabled={loading} onClick={() => void loadMore()}>{t('Load more')}</button>}
      </div>}
    </CommandDialog>
  );
}
