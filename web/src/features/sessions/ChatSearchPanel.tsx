import { useCallback, useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { api } from '../../api/client';
import { usePanelRead } from '../commands/usePanelRead';
import { isComposing } from '../../shared/shortcuts';
import { Highlight, literalPattern } from '../../shared/Highlight';
import { useT } from '../../shared/i18n';
import type { ChatSearchHit } from '../../types';
import './chat-search.css';

function ResultTitle({ text, pattern }: { text: string; pattern: RegExp | null }) {
  const hit = pattern?.exec(text);
  if (!hit) return <strong>{text}</strong>;
  return <strong className="chat-search-matched-title">
    <span>{text.slice(0, hit.index)}</span>
    <mark>{hit[0]}</mark>
    <span><Highlight text={text.slice(hit.index + hit[0].length)} pattern={pattern} /></span>
  </strong>;
}

function ReadNotice({ message, retry, alert = false }: { message: string; retry: () => void; alert?: boolean }) {
  const t = useT();
  return <div className="chat-search-notice">
    <span role={alert ? 'alert' : 'status'}>{message}</span>
    <button type="button" className="chat-search-action" onClick={retry}>{t('Retry')}</button>
  </div>;
}

function Matches({ query, onSelect }: { query: string; onSelect: (hit: ChatSearchHit) => void }) {
  const t = useT();
  const { value, error, retry } = usePanelRead(
    undefined, signal => api.searchChats(query, signal), true, query,
  );
  if (error) return <ReadNotice message={error} retry={retry} alert />;
  if (value && value.results.length === 0) return <ReadNotice message={t('No results to display.')} retry={retry} />;
  if (!value) return <p className="chat-search-status" role="status">{t('Searching…')}</p>;
  const pattern = literalPattern(query);
  return <>
    <p className="chat-search-status" role="status">
      {value.results.length === 1 ? t('1 match') : t('{count} matches', { count: value.results.length })}
    </p>
    <ul className="chat-search-results" aria-label={t('Search results')}>{value.results.map(hit =>
      <li key={hit.session_id + ':' + hit.message_id}><button type="button" className="chat-search-result" onClick={() => onSelect(hit)}>
        <span className="chat-search-result-head">
          <ResultTitle text={hit.title} pattern={pattern} />
          <small>{hit.role === 'title' ? t('Title') : hit.role === 'user' ? t('You') : 'Syvrio'}</small>
        </span>
        {hit.role !== 'title' && <span className="chat-search-excerpt"><Highlight text={hit.excerpt} pattern={pattern} /></span>}
      </button></li>)}</ul>
  </>;
}

export function useChatSearch() {
  const [draft, setDraft] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [composing, setComposing] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const matches = useRef<HTMLDivElement>(null);
  const expanded = draft !== null;
  const keyword = draft?.trim() ?? '';

  useLayoutEffect(() => {
    if (expanded) input.current?.focus();
  }, [expanded]);
  useEffect(() => {
    if (!keyword || keyword === query || composing) return;
    const timer = window.setTimeout(() => setQuery(keyword), 300);
    return () => window.clearTimeout(timer);
  }, [keyword, query, composing]);

  const close = useCallback(() => {
    setDraft(null);
    setQuery('');
    setComposing(false);
  }, []);

  useEffect(() => {
    if (!expanded) return;
    function dismissOutside(event: MouseEvent) {
      const target = event.target;
      if (!(target instanceof Node) || trigger.current?.contains(target)
        || input.current?.form?.contains(target) || matches.current?.contains(target)) return;
      close();
    }
    document.addEventListener('click', dismissOutside, true);
    return () => document.removeEventListener('click', dismissOutside, true);
  }, [expanded, close]);

  function toggle() {
    if (expanded) close();
    else setDraft('');
  }
  function onKeyDown(event: KeyboardEvent) {
    if (!expanded || event.key !== 'Escape' || isComposing(event) || composing) return;
    event.preventDefault();
    event.stopPropagation();
    close();
    trigger.current?.focus();
  }
  function clear() {
    setDraft('');
    setQuery('');
    input.current?.focus();
  }

  return {
    draft, setDraft, expanded, keyword, setComposing, input, trigger, matches, toggle, onKeyDown, clear,
    submit: () => { if (!composing) setQuery(keyword); },
    resultQuery: !composing && keyword === query ? query : '',
  };
}

type SearchState = ReturnType<typeof useChatSearch>;

export function ChatSearchField({ search }: { search: SearchState }) {
  const t = useT();
  return <form id="sidebar-chat-search-field" className="chat-search-field" aria-hidden={!search.expanded}
    onSubmit={event => { event.preventDefault(); search.submit(); }}>
    <input ref={search.input} disabled={!search.expanded} type="search" maxLength={160} aria-label={t('Search chats')}
      placeholder={t('Search chats')} value={search.draft ?? ''} onChange={event => search.setDraft(event.target.value)}
      onCompositionStart={() => search.setComposing(true)} onCompositionEnd={() => search.setComposing(false)} />
    {search.draft && <button type="button" className="icon-button" aria-label={t('Clear search')} onClick={search.clear}>×</button>}
  </form>;
}

export function ChatSearchPanel({ children, onOpen, search }: {
  children: ReactNode; onOpen: (hit: ChatSearchHit) => void; search: SearchState;
}) {
  const t = useT();
  return <section className="sidebar-chat-search" aria-label={t('Chat history')} onKeyDown={search.onKeyDown}>
    <div className="chat-browse" hidden={!!search.keyword}>{children}</div>
    {search.resultQuery ? (
      // 防抖等待与请求进行中立即显示占位，避免输入首字符时列表空闪 300ms。
      <div className="chat-search-matches" ref={search.matches}>
        <Matches key={search.resultQuery} query={search.resultQuery} onSelect={onOpen} />
      </div>
    ) : search.keyword ? (
      <p className="chat-search-status" role="status">{t('Searching…')}</p>
    ) : null}
  </section>;
}
