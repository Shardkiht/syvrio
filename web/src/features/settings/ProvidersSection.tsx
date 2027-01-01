import { describeError, describeMessage } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api } from '../../api/client';
import type { ProviderAction, ProviderActionRequest, ProviderInfo } from '../../types';
import { FeedbackMessage, type ActionFeedback } from '../../shared/ActionFeedback';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { Highlight, literalPattern } from '../../shared/Highlight';
import { SearchIcon } from '../../shared/Icons';

type Editor = { key: string; action: ProviderAction };
type ProviderFeedback = ActionFeedback & { target: string };
type ConfirmAction = 'update_key' | 'set_endpoint' | 'reset_endpoint';

const editorLabels: Record<ProviderAction, { field: string; submit: string; pending: string }> = {
  set_key: { field: 'API key', submit: 'Save', pending: 'Saving key…' },
  update_key: { field: 'API key', submit: 'Save', pending: 'Saving key…' },
  set_endpoint: { field: 'Base URL', submit: 'Save', pending: 'Saving Base URL…' },
  reset_endpoint: { field: '', submit: 'Reset', pending: 'Resetting Base URL…' },
  remove_key: { field: '', submit: 'Remove key', pending: 'Removing API key…' },
};

async function submitProviderEdit(provider: string, action: ProviderAction, value: string) {
  const body: ProviderActionRequest = { action };
  if (action === 'remove_key') body.confirmed = true;
  else if (action === 'set_endpoint') body.endpoint = value;
  else if (action === 'set_key' || action === 'update_key') body.api_key = value;
  const result = await api.providerAction(provider, body);
  if (!result.ok) throw new Error(describeMessage(result.message, result.code, result.params));
  return describeMessage(result.message, result.code, result.params);
}

export function ProvidersSection({ active = true, onChanged }: {
  active?: boolean;
  onChanged: () => void;
}) {
  const t = useT();
  const [providers, setProviders] = useState<ProviderInfo[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [retrying, setRetrying] = useState(false);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [confirm, setConfirm] = useState<ConfirmAction | null>(null);
  const [value, setValue] = useState('');
  const [query, setQuery] = useState('');
  const [feedback, setFeedback] = useState<ProviderFeedback | null>(null);
  const busy = feedback?.kind === 'pending';
  const opener = useRef<HTMLButtonElement | null>(null);
  const restoreFocus = useRef(false);

  const load = useCallback(async (signal?: AbortSignal) => {
    try {
      const result = await api.providers(signal);
      if (!signal?.aborted) {
        setProviders(result.items);
        setLoadError('');
      }
    } catch (failure) {
      if (!signal?.aborted) {
        setLoadError(describeError(failure));
      }
    } finally {
      if (!signal?.aborted) setLoaded(true);
    }
  }, []);

  useEffect(() => {
    if (!active) return;
    const request = new AbortController();
    void load(request.signal);
    return () => request.abort();
  }, [active, load]);

  async function retryLoad() {
    if (retrying) return;
    setRetrying(true);
    try {
      await load();
    } finally {
      setRetrying(false);
    }
  }

  useLayoutEffect(() => {
    if (!editor && restoreFocus.current) {
      restoreFocus.current = false;
      opener.current?.focus();
    }
  }, [editor]);

  function closeEditor() {
    restoreFocus.current = true;
    setEditor(null);
    setConfirm(null);
    setValue('');
  }

  function openEditor(provider: ProviderInfo, action: ProviderAction, button: HTMLButtonElement) {
    setFeedback(null);
    setConfirm(null);
    if (editor?.key === provider.key && editor.action === action) {
      closeEditor();
      return;
    }
    opener.current = button;
    setValue(action === 'set_endpoint' ? provider.endpoint : '');
    setEditor({ key: provider.key, action });
  }

  async function apply(provider: ProviderInfo, action: ProviderAction) {
    if (busy || (action !== 'remove_key' && action !== 'reset_endpoint' && !value.trim())) return;
    const target = provider.key;
    setFeedback({ target, kind: 'pending', message: t(editorLabels[action].pending) });
    try {
      const message = await submitProviderEdit(target, action, value.trim());
      if (action === 'remove_key') {
        // 密钥删除后原按钮会消失，将焦点还给同一行的密钥编辑按钮。
        opener.current = opener.current?.closest('.provider-buttons')?.querySelector('button') ?? null;
      }
      await load();
      closeEditor();
      setFeedback({ target, kind: 'success', message });
      onChanged();
    } catch (failure) {
      setFeedback({ target, kind: 'error', message: describeError(failure) });
    }
  }

  const pattern = literalPattern(query);
  const filtered = pattern
    ? providers.filter((provider) =>
      pattern.test(provider.label) || pattern.test(provider.key) || pattern.test(provider.endpoint))
    : providers;

  return (
    <div className="settings-section" data-testid="providers-section" hidden={!active}
      style={active ? undefined : { display: 'none' }}>
      <div className="settings-section-title">{t('Providers')}</div>
      <p className="settings-hint">
        {t('API keys are saved in the system credential store.')}
      </p>
      {providers.length > 0 && (
        <label className="review-search providers-search">
          <SearchIcon size={16} />
          <input
            type="search"
            aria-label={t('Search providers')}
            placeholder={t('Search providers')}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </label>
      )}
      <div className="providers-list" data-testid="providers-list">
        {!loaded && <div className="empty" role="status">{t('Loading providers…')}</div>}
        {loadError && (
          <p className="provider-error" role="alert">
            {loadError}
            <button type="button" onClick={() => void retryLoad()} disabled={retrying}>
              {retrying ? t('Retrying…') : t('Retry')}
            </button>
          </p>
        )}
        {loaded && !loadError && providers.length === 0 && <div className="empty">{t('No providers available.')}</div>}
        {loaded && !loadError && providers.length > 0 && filtered.length === 0 && (
          <div className="empty" role="status">{t('No matching providers.')}</div>
        )}
        {filtered.map((provider) => {
          const action = editor?.key === provider.key ? editor.action : null;
          const editorId = `provider-editor-${provider.key}`;
          const actions: [ProviderAction, string][] = [
            provider.configured ? ['update_key', t('Update key')] : ['set_key', t('Add key')],
            ['set_endpoint', t('Base URL')],
          ];
          if (provider.can_remove_key) actions.push(['remove_key', t('Remove API key')]);
          const keyField = action === 'set_key' || action === 'update_key';
          const confirmAction = action === 'update_key' || action === 'set_endpoint' ? action : null;
          const defaultEndpoint = provider.default_endpoint;
          return (
            <div className="provider-row" key={provider.key} data-testid={`provider-${provider.key}`}>
              <div className="provider-head">
                <span><Highlight text={provider.label} pattern={pattern} />{provider.current ? t(' · current') : ''}</span>
                <span className="provider-state">{provider.configured ? t('configured') : t('no key')}</span>
              </div>
              <div className="provider-endpoint"><Highlight text={provider.endpoint} pattern={pattern} /></div>
              <div className="provider-buttons">
                {actions.map(([choice, label]) => (
                  choice === 'remove_key' ? (
                    <span className="confirm-anchor" key="remove_key">
                      <button type="button" className="danger" disabled={busy}
                        aria-expanded={action === 'remove_key'} aria-controls={action === 'remove_key' ? editorId : undefined}
                        onClick={(event) => openEditor(provider, 'remove_key', event.currentTarget)}>
                        {label}
                      </button>
                      <ConfirmPopover
                        open={action === 'remove_key'}
                        onDismiss={() => { closeEditor(); setFeedback(null); }}
                        onSubmit={() => { void apply(provider, 'remove_key'); }}
                        busy={busy}
                        placement="bottom"
                        align="end"
                        ariaLabel={t('Remove API key for {provider}', { provider: provider.label })}
                        ariaDescribedBy={`${editorId}-warning`}
                        testId="provider-remove-key"
                      >
                        <div id={`${editorId}-warning`}>{t('Remove the saved API key for {provider}?', { provider: provider.label })}</div>
                        <div className="confirm-popover-actions">
                          <button type="button" autoFocus disabled={busy}
                            onClick={() => { closeEditor(); setFeedback(null); }}>{t('Cancel')}</button>
                          <button type="submit" className="danger" disabled={busy} aria-busy={busy || undefined}>
                            {t(editorLabels.remove_key.submit)}
                          </button>
                        </div>
                      </ConfirmPopover>
                    </span>
                  ) : (
                    <button key={choice === 'update_key' ? 'set_key' : choice} type="button"
                      disabled={busy}
                      aria-expanded={action === choice} aria-controls={action === choice ? editorId : undefined}
                      onClick={(event) => openEditor(provider, choice, event.currentTarget)}>
                      {label}
                    </button>
                  )
                ))}
              </div>
              {provider.configured && !provider.can_remove_key && (
                <p className="settings-hint">{t('Switch to a model that uses a different API key before removing this one.')}</p>
              )}
              {action && action !== 'remove_key' && (
                <form key={action} id={editorId} className="provider-form provider-editor"
                  aria-label={t('Edit {provider}', { provider: provider.label })}
                  data-testid="provider-form"
                  onKeyDown={(event) => {
                    if (event.key !== 'Escape' || event.nativeEvent.isComposing) return;
                    event.preventDefault();
                    event.stopPropagation();
                    if (!busy) { closeEditor(); setFeedback(null); }
                  }}
                  onSubmit={(event) => {
                    event.preventDefault();
                    if (busy || !value.trim() || confirmAction === null) {
                      if (action === 'set_key' && !busy && value.trim()) void apply(provider, 'set_key');
                      return;
                    }
                    setConfirm(confirmAction);
                  }}>
                  <label>
                    {t('{provider} {field}', { provider: provider.label, field: t(editorLabels[action].field) })}
                    <input autoFocus type={keyField ? 'password' : 'text'}
                      value={value} readOnly={busy || confirm !== null} autoComplete="off" spellCheck={false}
                      onChange={(event) => setValue(event.target.value)} />
                  </label>
                  <div className="confirm-actions">
                    <button type="button" disabled={busy}
                      onClick={() => { closeEditor(); setFeedback(null); }}>{t('Cancel')}</button>
                    {action === 'set_endpoint' && defaultEndpoint && (
                      <span className="confirm-anchor">
                        <button type="button" disabled={busy || provider.endpoint === defaultEndpoint}
                          aria-expanded={confirm === 'reset_endpoint'}
                          onClick={() => setConfirm(current => (current === 'reset_endpoint' ? null : 'reset_endpoint'))}>
                          {t('Reset')}
                        </button>
                        <ConfirmPopover
                          open={confirm === 'reset_endpoint'}
                          onDismiss={() => setConfirm(null)}
                          busy={busy}
                          placement="bottom"
                          align="start"
                          ariaLabel={t('Confirm reset Base URL for {provider}', { provider: provider.label })}
                          testId="provider-reset-endpoint"
                        >
                          <p>{t('Reset {provider} Base URL to default ({url})?', { provider: provider.label, url: defaultEndpoint })}</p>
                          <div className="confirm-popover-actions">
                            <button type="button" autoFocus disabled={busy} onClick={() => setConfirm(null)}>{t('Cancel')}</button>
                            <button type="button" className="is-primary" disabled={busy} aria-busy={busy || undefined}
                              onClick={() => { void apply(provider, 'reset_endpoint'); }}>
                              {t('Confirm')}
                            </button>
                          </div>
                        </ConfirmPopover>
                      </span>
                    )}
                    {action === 'set_key' ? (
                      <button type="submit" disabled={busy || !value.trim()} aria-busy={busy || undefined}>
                        {t(editorLabels.set_key.submit)}
                      </button>
                    ) : (
                      <span className="confirm-anchor">
                        <button type="submit" disabled={busy || !value.trim()} aria-busy={busy || undefined}
                          aria-expanded={confirm === confirmAction}>
                          {t(editorLabels[action].submit)}
                        </button>
                        <ConfirmPopover
                          open={confirm !== null && confirm === confirmAction}
                          onDismiss={() => setConfirm(null)}
                          busy={busy}
                          placement="bottom"
                          align="end"
                          ariaLabel={confirmAction === 'update_key'
                            ? t('Confirm update key for {provider}', { provider: provider.label })
                            : t('Confirm save Base URL for {provider}', { provider: provider.label })}
                          testId={confirmAction === 'update_key' ? 'provider-update-key' : 'provider-set-endpoint'}
                        >
                          <p>{confirmAction === 'update_key'
                            ? t('Update the saved API key for {provider}?', { provider: provider.label })
                            : t('Save Base URL for {provider}?', { provider: provider.label })}</p>
                          <div className="confirm-popover-actions">
                            <button type="button" autoFocus disabled={busy} onClick={() => setConfirm(null)}>{t('Cancel')}</button>
                            <button type="button" className="is-primary" disabled={busy} aria-busy={busy || undefined}
                              onClick={() => { void apply(provider, action); }}>
                              {t('Confirm')}
                            </button>
                          </div>
                        </ConfirmPopover>
                      </span>
                    )}
                  </div>
                </form>
              )}
              <FeedbackMessage feedback={feedback?.target === provider.key ? feedback : null} />
            </div>
          );
        })}
      </div>
    </div>
  );
}