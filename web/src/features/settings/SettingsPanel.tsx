import { describeError } from '../../shared/errors';
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { CommandDialog, moveOption } from '../commands/CommandUI';
import { api } from '../../api/client';
import { thinkingOptions } from '../commands/commands';
import type { ShortcutOverrides } from '../../shared/shortcuts';
import { ShortcutsSection } from './ShortcutsSection';
import type { ThemeMode } from '../../shared/theme';
import { LANGUAGES, setLanguage, useLanguage, useT } from '../../shared/i18n';
import type { CommandResponse, HealthResponse, ModelSearchResponse, ModelType } from '../../types';
import { useModelCatalog } from './useModelCatalog';
import { groupModelsByProvider, modelDisplayName, sortProviderGroups, type ProviderModelGroup } from './modelGroups';
import { FeedbackMessage } from '../../shared/ActionFeedback';
import { ConfirmPopover } from '../../shared/ConfirmPopover';
import { ProvidersSection } from './ProvidersSection';
import { SearchSection } from './SearchSection';
import { SoftwareUpdate } from './SoftwareUpdate';
import { UsageSection } from './UsageSection';
import { CheckIcon, ChevronDownIcon, FilterIcon, RefreshIcon, SearchIcon } from '../../shared/Icons';

const MODEL_TYPES: { value: ModelType; label: string; chatView?: boolean }[] = [
  { value: 'chat', label: 'Chat', chatView: true },
  { value: 'multimodal', label: 'Multimodal', chatView: true },
  { value: 'embedding', label: 'Embedding' },
  { value: 'rerank', label: 'Rerank' },
  { value: 'audio', label: 'Audio' },
  { value: 'visual', label: 'Image / video' },
  { value: 'other', label: 'Other' },
  { value: 'unknown', label: 'Unknown', chatView: true },
];

function ModelTypePicker({ value, onChange }: { value: ModelType | ''; onChange: (value: ModelType | '') => void }) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const selected = MODEL_TYPES.find(item => item.value === value);
  const options = [{ value: '' as const, label: 'All types' }, ...MODEL_TYPES];

  useLayoutEffect(() => {
    if (open) menu.current?.querySelector<HTMLButtonElement>('[aria-checked="true"]')?.focus();
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const dismiss = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('pointerdown', dismiss);
    return () => document.removeEventListener('pointerdown', dismiss);
  }, [open]);

  function close() {
    setOpen(false);
    trigger.current?.focus();
  }

  return (
    <div
      ref={root}
      className="model-type-picker"
      onBlur={event => {
        if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false);
      }}
    >
      <button
        ref={trigger}
        type="button"
        className="model-type-trigger"
        data-filtered={Boolean(value)}
        aria-label={t('Model type')}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? 'settings-model-type-menu' : undefined}
        title={selected ? `${t('Model type')}: ${t(selected.label)}` : t('Filter by model type')}
        onClick={() => setOpen(current => !current)}
        onKeyDown={event => {
          if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            event.preventDefault();
            setOpen(true);
          }
        }}
      >
        <FilterIcon size={20} />
      </button>
      {open && (
        <div
          id="settings-model-type-menu"
          ref={menu}
          className="model-type-menu"
          role="menu"
          aria-label={t('Model type')}
          onKeyDown={event => {
            const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button'));
            if (event.key === 'Escape') {
              event.preventDefault();
              event.stopPropagation();
              close();
            } else if (event.key === 'Home' || event.key === 'End') {
              event.preventDefault();
              items[event.key === 'Home' ? 0 : items.length - 1]?.focus();
            } else {
              moveOption(event, items);
            }
          }}
        >
          {options.map(item => (
            <button
              key={item.value}
              type="button"
              role="menuitemradio"
              tabIndex={-1}
              aria-checked={item.value === value}
              onClick={() => { onChange(item.value); close(); }}
            >
              <span>{t(item.label)}</span>
              {item.value === value && <CheckIcon size={16} />}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

type SectionKey = 'model' | 'appearance' | 'providers' | 'search' | 'usage' | 'shortcuts' | 'about';
type InitialSection = SectionKey | 'thinking' | 'context';

const SECTIONS: { key: SectionKey; label: string; description: string }[] = [
  { key: 'model', label: 'Model', description: 'Active provider and model' },
  { key: 'appearance', label: 'Appearance', description: 'Colour theme' },
  { key: 'providers', label: 'Providers', description: 'API keys and endpoints' },
  { key: 'search', label: 'Search', description: 'Web search and fetch routing' },
  { key: 'usage', label: 'Usage', description: 'LLM token usage' },
  { key: 'shortcuts', label: 'Shortcuts', description: 'Keyboard shortcuts' },
  { key: 'about', label: 'About', description: 'Project and runtime information' },
];

const ABOUT = {
  author: 'Shardkiht',
  authorUrl: 'https://github.com/Shardkiht',
  repositoryUrl: 'https://github.com/Shardkiht/syvrio',
  license: 'MIT',
};

function formatBytes(bytes: number): string {
  if (bytes >= 1024 * 1024) {
    const value = bytes / (1024 * 1024);
    return `${Number.isInteger(value) ? value : value.toFixed(1)} MB`;
  }
  if (bytes >= 1024) {
    const value = bytes / 1024;
    return `${Number.isInteger(value) ? value : value.toFixed(1)} KB`;
  }
  return `${bytes} B`;
}

const THEMES: { key: ThemeMode; label: string }[] = [
  { key: 'auto', label: 'System' },
  { key: 'light', label: 'Light' },
  { key: 'dark', label: 'Dark' },
];

interface ThinkState {
  current: string;
  options: string[];
}

interface ContextState {
  current: number;
  options: number[];
  minimum: number;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : null;
}

function readThink(result: CommandResponse): ThinkState | null {
  const data = asRecord(result.data);
  if (!data || typeof data.current !== 'string' || !Array.isArray(data.options)) return null;
  return {
    current: data.current,
    options: thinkingOptions(data.options),
  };
}

function thinkFromHealth(health: HealthResponse | null): ThinkState | null {
  if (!health || !Array.isArray(health.thinking_options)) return null;
  return {
    current: health.thinking_effort ?? '',
    options: thinkingOptions(health.thinking_options),
  };
}

function readContext(result: CommandResponse): ContextState | null {
  const data = asRecord(result.data);
  if (!data || typeof data.current !== 'number' || !Array.isArray(data.options)) return null;
  return {
    current: data.current,
    options: data.options.filter((value): value is number => typeof value === 'number'),
    minimum: typeof data.minimum === 'number' ? data.minimum : 50_000,
  };
}

/**
 * 网页设置面板对应 TUI 中的 /model、/think、/context 和 /setup。
 * 两端通过同一套应用层用例读写设置，面板只负责展示。
 */
export function SettingsPanel({
  health,
  theme,
  onTheme,
  onClose,
  onChanged,
  initialSection = 'model',
  initialNotice = '',
  shortcutOverrides = {},
  onShortcutsChange,
}: {
  health: HealthResponse | null;
  theme: ThemeMode;
  onTheme: (mode: ThemeMode) => void;
  onClose: () => void;
  onChanged: () => void;
  initialSection?: InitialSection;
  initialNotice?: string;
  shortcutOverrides?: ShortcutOverrides;
  onShortcutsChange?: (overrides: ShortcutOverrides) => void;
}) {
  const t = useT();
  const language = useLanguage();
  const [selectedSection, setSection] = useState<SectionKey | null>(null);
  const resolvedInitial: SectionKey = initialSection === 'thinking' || initialSection === 'context' ? 'model' : initialSection;
  const section = selectedSection ?? resolvedInitial;
  const thinkingSectionRef = useRef<HTMLDivElement>(null);
  const contextSectionRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (selectedSection !== null) return;
    if (initialSection === 'thinking') thinkingSectionRef.current?.scrollIntoView?.({ block: 'start' });
    else if (initialSection === 'context') contextSectionRef.current?.scrollIntoView?.({ block: 'start' });
  }, [initialSection, selectedSection]);
  const [think, setThink] = useState<ThinkState | null>(() => thinkFromHealth(health));
  const [context, setContext] = useState<ContextState | null>(null);
  const [customContext, setCustomContext] = useState('');
  const [confirmContext, setConfirmContext] = useState(false);
  const [optimisticModel, setOptimisticModel] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState(initialNotice);
  const [modelQuery, setModelQuery] = useState('');
  const [showAllModels, setShowAllModels] = useState(false);
  const [modelType, setModelType] = useState<ModelType | ''>('');
  const [collapsedProviders, setCollapsedProviders] = useState<Record<string, boolean>>({});
  const toggleProvider = (provider: string) => {
    setCollapsedProviders((current) => ({ ...current, [provider]: !current[provider] }));
  };
  const isSpecialized = (value: string) => MODEL_TYPES.some(item => item.value === value && !item.chatView);
  function setType(value: ModelType | '') {
    setModelType(value);
    if (isSpecialized(value)) setShowAllModels(true);
  }
  function toggleModelScope() {
    if (showAllModels && isSpecialized(modelType)) setModelType('');
    setShowAllModels(!showAllModels);
  }
  const query = modelQuery.trim();
  const catalog = useModelCatalog(section === 'model', query, health, showAllModels, modelType);
  const { results, loading: loadingModel } = catalog;
  const modelItems = results?.items ?? [];
  const recentModels = !query && !modelType ? modelItems.filter((item) => item.recent).slice(0, 6) : [];
  const otherModels = recentModels.length
    ? modelItems.filter((item) => !recentModels.includes(item))
    : modelItems;
  const recentGroups = groupModelsByProvider(recentModels);
  const otherGroups = sortProviderGroups(groupModelsByProvider(otherModels));
  const refreshing = catalog.feedback?.kind === 'pending';
  const refreshControl = useRef<HTMLButtonElement>(null);
  const earliestStop = useRef(1);

  useLayoutEffect(() => {
    const spin = refreshControl.current?.querySelector('svg')?.getAnimations?.()[0];
    if (!spin?.effect) return;
    if (refreshing && spin.playState === 'finished') spin.currentTime = 0;
    const turns = Number(spin.currentTime) / Number(spin.effect.getTiming().duration);
    if (refreshing) {
      // 在上一圈尚未转完时重试，从当前角度继续转动。
      earliestStop.current = Math.ceil(turns) + 1;
      spin.effect.updateTiming({ iterations: Infinity });
      spin.play();
    } else if (spin.playState === 'running') {
      spin.effect.updateTiming({ iterations: Math.max(earliestStop.current, Math.ceil(turns)) });
    }
  }, [refreshing, section]);

  const loadThinking = useCallback(async () => {
    try {
      const [thinkResult, contextResult] = await Promise.all([
        api.runCommand({ line: '/think', session_id: null, confirmed: false }),
        api.runCommand({ line: '/context', session_id: null, confirmed: false }),
      ]);
      const nextThink = readThink(thinkResult);
      const nextContext = readContext(contextResult);
      if (nextThink) setThink(nextThink);
      if (nextContext) setContext(nextContext);
      const failure = [thinkResult, contextResult].find((item) => item.status === 'error');
      if (failure) setError(failure.message);
    } catch (failure) {
      setError(describeError(failure));
    }
  }, []);

  useEffect(() => {
    void loadThinking();
  }, [loadThinking]);

  useEffect(() => {
    if (!health) return;
    setOptimisticModel(current => (current === `${health.provider}/${health.model}` ? null : current));
    setThink(current => current ?? thinkFromHealth(health));
  }, [health]);

  const run = async (line: string, after?: () => void, onError?: () => void) => {
    setBusy(true);
    setError('');
    try {
      const result = await api.runCommand({ line, session_id: null, confirmed: false });
      if (result.status === 'ok') {
        setNotice(result.message);
        after?.();
        onChanged();
      } else {
        setNotice('');
        onError?.();
        setError(result.message);
      }
      return result;
    } catch (failure) {
      setNotice('');
      onError?.();
      setError(describeError(failure));
      return null;
    } finally {
      setBusy(false);
    }
  };

  const applyContext = (value: number) => {
    const previous = context;
    setContext(current => current ? { ...current, current: value } : current);
    void run(`/context ${value}`, () => {
      setCustomContext('');
      void loadThinking();
    }, () => setContext(previous));
  };
  const customContextValue = Number(customContext);
  const minimumContext = context?.minimum ?? 50_000;
  const validCustomContext = /^\d+$/.test(customContext.trim())
    && Number.isSafeInteger(customContextValue) && customContextValue >= minimumContext;

  const syncModelTooltip = (button: HTMLButtonElement, label: string) => {
    const span = button.querySelector<HTMLSpanElement>(':scope > span');
    if (span && span.scrollWidth > span.clientWidth + 1) {
      if (button.getAttribute('data-tooltip') !== label) {
        button.setAttribute('title', label);
      }
    } else {
      button.removeAttribute('title');
      button.removeAttribute('data-tooltip');
    }
  };

  const renderModelOption = (item: ModelSearchResponse['items'][number], hidden = false) => {
    const key = `${item.provider}/${item.model}`;
    const fullLabel = item.label || key;
    const displayName = modelDisplayName(item);
    const selected = optimisticModel ? optimisticModel === key : item.current;
    return (
      <button
        key={key}
        type="button"
        className="model-choice"
        aria-label={fullLabel}
        aria-pressed={selected}
        aria-busy={busy && selected ? true : undefined}
        tabIndex={hidden ? -1 : undefined}
        data-testid={`model-${item.provider}-${item.model}`}
        onPointerOver={(event) => syncModelTooltip(event.currentTarget, displayName)}
        onFocus={(event) => syncModelTooltip(event.currentTarget, displayName)}
        onClick={() => {
          if (busy || selected) return;
          setOptimisticModel(key);
          void run(`/model ${key}`, () => { void loadThinking(); }, () => setOptimisticModel(null));
        }}
      >
        <span>{displayName}</span>
        {selected && <CheckIcon size={15} />}
      </button>
    );
  };

  const renderProviderSection = (group: ProviderModelGroup, collapsible: boolean) => {
    const forceExpanded = Boolean(query || modelType);
    const collapsed = collapsible && !forceExpanded && Boolean(collapsedProviders[group.provider]);
    const hasCurrent = group.items.some((item) => (
      optimisticModel ? optimisticModel === `${item.provider}/${item.model}` : item.current
    ));
    return (
      <div
        key={group.provider}
        className="model-provider-section"
        role="group"
        aria-label={group.label}
        data-testid={`model-provider-${collapsible ? 'all' : 'recent'}-${group.provider}`}
      >
        {collapsible ? (
          <button
            type="button"
            className="model-provider-toggle"
            aria-expanded={!collapsed}
            data-testid={`model-provider-toggle-${group.provider}`}
            onClick={() => toggleProvider(group.provider)}
          >
            <ChevronDownIcon size={14} className="model-provider-chevron" />
            <span className="model-provider-name">{group.label}</span>
            {collapsed && hasCurrent && <span className="model-provider-active-dot" aria-hidden="true" />}
            <span className="model-provider-count">{group.items.length}</span>
          </button>
        ) : (
          <div className="model-provider-head" aria-hidden="true">
            <span className="model-provider-name">{group.label}</span>
          </div>
        )}
        <div
          className="model-provider-body"
          data-collapsed={collapsed ? 'true' : undefined}
          aria-hidden={collapsed || undefined}
        >
          <div className="model-provider-body-inner">
            <div className="model-provider-items">
              {group.items.map((item) => renderModelOption(item, collapsed))}
            </div>
          </div>
        </div>
      </div>
    );
  };
  const refreshButton = (
    <button ref={refreshControl} type="button" className="model-refresh icon-button"
      aria-label={t('Refresh model list')} title={t('Refresh model list')} aria-busy={refreshing}
      disabled={busy} aria-disabled={busy || refreshing} onClick={() => void catalog.refresh()}>
      <RefreshIcon size={20} />
    </button>
  );

  return (
    <CommandDialog title={t('Settings')} className="settings-dialog" overlayClass="fixed-panel-overlay"
      testId="settings-overlay" onClose={onClose} onKeyDown={event => {
        if (section === 'model' && event.altKey && !event.ctrlKey && !event.metaKey && event.key.toLowerCase() === 's') {
          event.preventDefault();
          setSection('providers');
        } else if (event.target === event.currentTarget || (event.target as Element).closest('.model-choices, .setting-options')) {
          const choices = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>(
            '.model-choices button:not(:disabled), .setting-options button:not(:disabled)',
          )).filter((button) => !button.closest('[data-collapsed="true"]'));
          moveOption(event, choices);
        }
      }}>
        <div className="settings-head">
          <h2 className="confirm-title">{t('Settings')}</h2>
          <button type="button" className="icon-button" onClick={onClose} aria-label={t('Close settings')} title={t('Close settings')}>
            <span aria-hidden="true">×</span>
          </button>
        </div>
        <div className="settings-layout">
          <nav className="settings-nav" aria-label={t('Settings sections')}>
            {SECTIONS.map((item) => (
              <button
                key={item.key}
                type="button"
                className={section === item.key ? 'active' : ''}
                aria-current={section === item.key ? 'page' : undefined}
                data-testid={`settings-tab-${item.key}`}
                onClick={() => {
                  if (item.key !== section) {
                    setNotice('');
                    setError('');
                    setSection(item.key);
                  }
                }}
              >
                {t(item.label)}
              </button>
            ))}
          </nav>
          <div className="settings-content">
            {section === 'appearance' && (
              <div className="settings-section" data-testid="settings-appearance">
                <div className="settings-section-title">{t('Colour theme')}</div>
                <div className="setting-options" role="radiogroup" aria-label={t('Colour theme')}
                  onKeyDown={(event) => {
                    const step = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 }[event.key];
                    if (!step) return;
                    event.preventDefault();
                    const choices = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button'));
                    const index = choices.indexOf(event.target as HTMLButtonElement);
                    const next = choices[(index + step + choices.length) % choices.length];
                    next.focus();
                    next.click();
                  }}>
                  {THEMES.map((item) => (
                    <button
                      key={item.key}
                      type="button"
                      role="radio"
                      aria-checked={theme === item.key}
                      className="setting-choice"
                      tabIndex={theme === item.key ? 0 : -1}
                      data-testid={`theme-${item.key}`}
                      onClick={() => onTheme(item.key)}
                    >
                      <span className={`theme-swatch theme-swatch-${item.key}`} aria-hidden="true" />
                      <span>{t(item.label)}</span>
                      {theme === item.key && <CheckIcon size={14} />}
                    </button>
                  ))}
                </div>
                <div className="settings-appearance-language">
                  <div className="settings-section-title">{t('Language')}</div>
                  <div className="setting-options" role="group" aria-label={t('Language')}>
                    {LANGUAGES.map((item) => (
                      <button
                        key={item.key}
                        type="button"
                        className="setting-choice"
                        aria-pressed={language === item.key}
                        data-testid={`language-${item.key}`}
                        onClick={() => setLanguage(item.key)}
                      >
                        <span>{item.label}</span>
                        {language === item.key && <CheckIcon size={14} />}
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            )}
            {section === 'model' && (
              <div className="settings-section settings-model-section" data-testid="settings-model">
                <div className="settings-section-title">{t('Model')}</div>
                <div className="model-controls">
                  <div className="model-control-row" ref={thinkingSectionRef} data-testid="settings-thinking">
                    <div className="model-control-head">
                      <span className="model-control-label">{t('Reasoning')}</span>
                      {think?.options.includes('') && (
                        <span className="model-control-note">{t('“default” uses the provider setting.')}</span>
                      )}
                    </div>
                    <div className="setting-options" role="group" aria-label={t('Reasoning effort')}>
                      {!think?.options.length && <span className="model-control-note">{t('This model exposes no reasoning options.')}</span>}
                      {think?.options.map((value) => (
                        <button
                          key={value || 'default'}
                          type="button"
                          className="setting-choice"
                          aria-pressed={think.current === value}
                          data-testid={`think-${value || 'default'}`}
                          onClick={() => {
                            if (busy) return;
                            const previous = think;
                            setThink(current => current ? { ...current, current: value } : current);
                            void run(`/think ${value || 'default'}`, () => {
                              void loadThinking();
                            }, () => setThink(previous));
                          }}
                        >
                          <span>{t(value || 'default')}</span>
                          {think.current === value && <CheckIcon size={14} />}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="model-control-row" ref={contextSectionRef} data-testid="settings-context">
                    <div className="model-control-head">
                      <span className="model-control-label">{t('Context')}</span>
                      <span className="model-control-note">{t('Min {count} tokens', { count: minimumContext.toLocaleString() })}</span>
                    </div>
                    <div className="model-context-inline">
                      {context && context.options.length > 0 && (
                        <div className="setting-options" role="group" aria-label={t('Context window presets')}>
                          {context.options.map((value) => (
                            <button
                              key={value}
                              type="button"
                              className="setting-choice"
                              aria-label={`${value.toLocaleString()} tokens`}
                              aria-pressed={context.current === value}
                              data-testid={`context-${value}`}
                              onClick={() => { if (!busy) applyContext(value); }}
                            >
                              <span>{value % 1000 === 0 ? `${value / 1000}k` : value.toLocaleString()}</span>
                              {context.current === value && <CheckIcon size={14} />}
                            </button>
                          ))}
                        </div>
                      )}
                      <form className="context-custom" onSubmit={(event) => {
                        event.preventDefault();
                        if (!busy && validCustomContext) setConfirmContext(true);
                      }}>
                        <label className="sr-only" htmlFor="custom-context-window">{t('Custom budget')}</label>
                        <div className="context-custom-controls">
                          <input id="custom-context-window" type="number" min={minimumContext} step={1} inputMode="numeric"
                            placeholder={t('Custom')} disabled={busy || confirmContext} value={customContext}
                            onChange={(event) => { setConfirmContext(false); setCustomContext(event.target.value); }} />
                          <span className="confirm-anchor">
                            <button type="submit" disabled={busy || !validCustomContext} aria-expanded={confirmContext}>
                              {t('Apply')}
                            </button>
                            <ConfirmPopover
                              open={confirmContext && validCustomContext}
                              onDismiss={() => setConfirmContext(false)}
                              busy={busy}
                              placement="bottom"
                              align="end"
                              ariaLabel={t('Confirm custom context window')}
                              testId="context-apply-confirm"
                            >
                              <p>{t('Set context window to {count} tokens?', { count: customContextValue.toLocaleString() })}</p>
                              <div className="confirm-popover-actions">
                                <button type="button" autoFocus disabled={busy} onClick={() => setConfirmContext(false)}>
                                  {t('Cancel')}
                                </button>
                                <button type="button" className="is-primary" disabled={busy}
                                  onClick={() => { setConfirmContext(false); applyContext(customContextValue); }}>
                                  {busy ? t('Saving…') : t('Confirm')}
                                </button>
                              </div>
                            </ConfirmPopover>
                          </span>
                        </div>
                      </form>
                    </div>
                    {context && !context.options.includes(context.current) && (
                      <span className="model-control-note">
                        {t('Current: {count} tokens', { count: context.current.toLocaleString() })}
                      </span>
                    )}
                  </div>
                </div>

                <div className="model-catalog">
                  <div className="model-toolbar">
                    <label className="model-search">
                      <SearchIcon size={19} />
                      <input
                        type="search"
                        aria-label={t('Search models by name')}
                        aria-controls="settings-model-list"
                        placeholder={t('Search models')}
                        autoComplete="off"
                        maxLength={512}
                        spellCheck={false}
                        value={modelQuery}
                        onChange={event => setModelQuery(event.target.value)}
                      />
                    </label>
                    <ModelTypePicker value={modelType} onChange={setType} />
                    {refreshButton}
                  </div>
                  <FeedbackMessage feedback={catalog.feedback} />
                  {catalog.error && <p className="provider-error" role="alert">{catalog.error}</p>}
                  <div className="model-choices" id="settings-model-list" data-testid="settings-models">
                    {loadingModel && !refreshing && !results && <div className="empty" role="status">{t('Searching models…')}</div>}
                    {recentGroups.length > 0 && (
                      <div className="model-group" data-testid="settings-models-recent">
                        <div className="model-group-head">
                          <span className="model-group-label">{t('Recent')}</span>
                          <span className="model-group-count">{recentModels.length}</span>
                        </div>
                        <div className="model-provider-list">
                          {recentGroups.map((group) => renderProviderSection(group, false))}
                        </div>
                      </div>
                    )}
                    {/* 范围开关跟随列表标题：搜索行只留搜索、类型和刷新，列表为空时仍可点开全部模型。 */}
                    {results && (
                      <div className="model-group-head model-scope-head">
                        <span className="model-group-label">{query || modelType ? t('Matches') : t('All models')}</span>
                        <span className="model-group-count">{otherModels.length}</span>
                        <button
                          type="button"
                          className="model-filter-toggle"
                          aria-controls="settings-model-list"
                          aria-label={showAllModels ? t('Show chat models') : t('Show all models')}
                          onClick={toggleModelScope}
                        >
                          {showAllModels ? t('Show chat') : t('Show all')}
                        </button>
                      </div>
                    )}
                    {otherGroups.length > 0 && (
                      <div className="model-group" data-testid="settings-models-other">
                        <div className="model-provider-list">
                          {otherGroups.map((group) => renderProviderSection(group, true))}
                        </div>
                      </div>
                    )}
                    {!loadingModel && results && results.items.length === 0 && (
                      <div className="empty" role="status">
                        {query || modelType ? t('No matching models.') : t('No models available.')}
                      </div>
                    )}
                    {results && results.unavailable_providers.length > 0 && catalog.feedback?.kind !== 'warning' && (
                      <p className="settings-hint">
                        {t('Model catalog unavailable for {providers}.', { providers: results.unavailable_providers.join(', ') })}
                      </p>
                    )}
                  </div>
                </div>
              </div>
            )}

            {section === 'providers' && (
              <ProvidersSection
                onChanged={() => { catalog.invalidate(); onChanged(); }}
              />
            )}

            {/* 打开设置即后台预加载 Search 配置，切到 Search 分区时零等待且保留草稿。 */}
            <SearchSection active={section === 'search'} />

            {/* Usage 首次进入才拉取用量，避免打开设置就多一次请求。 */}
            {section === 'usage' && <UsageSection />}

            {section === 'shortcuts' && (
              <ShortcutsSection overrides={shortcutOverrides} onChange={onShortcutsChange ?? (() => {})} />
            )}

            {section === 'about' && (
              <div className="settings-section settings-about" data-testid="settings-about">
                <div className="settings-about-hero">
                  <div className="settings-about-hero-top">
                    <div className="settings-about-identity">
                      <span className="settings-about-logo-box">
                        <img className="settings-about-logo" src="/syvrio.svg" alt="" aria-hidden="true" width={30} height={30} />
                      </span>
                      <div className="settings-about-brand">
                        <div className="settings-about-name">Syvrio</div>
                        <p className="settings-about-description">{t('Transparent, governable personal AI memory and chat')}</p>
                      </div>
                    </div>
                    <span className="settings-about-status" data-state={health?.status === 'ok' ? 'ok' : 'other'}>
                      {health?.status === 'ok' ? t('Service healthy') : (health?.status ? t(health.status) : t('unknown'))}
                    </span>
                  </div>

                  <div className="settings-about-version-row">
                    <span className="settings-about-version-label">{t('Version')}</span>
                    <div className="settings-about-version-body">
                      <SoftwareUpdate version={health?.version} staticReady={health?.static_ready} onChanged={onChanged}
                        checkOnOpen={selectedSection === null && initialSection === 'about'} />
                    </div>
                  </div>

                  <div className="settings-about-meta">
                    <span className="settings-about-meta-item">
                      <span className="settings-about-meta-label">{t('Author')}</span>
                      <a className="settings-about-link" href={ABOUT.authorUrl} target="_blank" rel="noreferrer">{ABOUT.author}</a>
                    </span>
                    <span className="settings-about-meta-dot" aria-hidden="true">·</span>
                    <span className="settings-about-meta-item">
                      <span className="settings-about-meta-label">{t('License')}</span>
                      <a className="settings-about-link" href={`${ABOUT.repositoryUrl}/blob/main/LICENSE`} target="_blank" rel="noreferrer">{ABOUT.license}</a>
                    </span>
                    <span className="settings-about-meta-dot" aria-hidden="true">·</span>
                    <span className="settings-about-meta-item">
                      <span className="settings-about-meta-label">{t('Repository')}</span>
                      <a className="settings-about-link" href={ABOUT.repositoryUrl} target="_blank" rel="noreferrer">github.com/Shardkiht/syvrio</a>
                    </span>
                  </div>
                </div>

                <div className="settings-about-grid">
                  <section className="settings-about-card">
                    <h3>{t('Current model')}</h3>
                    <dl className="settings-about-list">
                      <div className="settings-about-row">
                        <dt>{t('Provider')}</dt>
                        <dd>{health?.provider ?? t('unknown')}</dd>
                      </div>
                      <div className="settings-about-row">
                        <dt>{t('Model')}</dt>
                        <dd title={health?.model ?? undefined}>{health?.model ?? t('unknown')}</dd>
                      </div>
                      <div className="settings-about-row">
                        <dt>{t('Reasoning')}</dt>
                        <dd>{health?.thinking_effort ? t(health.thinking_effort) : t('default')}</dd>
                      </div>
                    </dl>
                  </section>

                  <section className="settings-about-card">
                    <h3>{t('Attachments')}</h3>
                    <dl className="settings-about-list">
                      <div className="settings-about-row">
                        <dt>{t('Max files')}</dt>
                        <dd>{health?.attachment_policy?.max_files ?? t('unknown')}</dd>
                      </div>
                      <div className="settings-about-row">
                        <dt>{t('Max file size')}</dt>
                        <dd>{health?.attachment_policy ? formatBytes(health.attachment_policy.max_file_bytes) : t('unknown')}</dd>
                      </div>
                      <div className="settings-about-row">
                        <dt>{t('Max batch size')}</dt>
                        <dd>{health?.attachment_policy ? formatBytes(health.attachment_policy.max_batch_bytes) : t('unknown')}</dd>
                      </div>
                    </dl>
                  </section>

                  <section className="settings-about-card settings-about-card-wide">
                    <h3>{t('Runtime')}</h3>
                    <dl className="settings-about-metrics">
                      <div className="settings-about-metric">
                        <dt>{t('Generating')}</dt>
                        <dd data-tone={health?.busy ? 'active' : 'muted'}>{health?.busy ? t('yes') : t('no')}</dd>
                      </div>
                      <div className="settings-about-metric">
                        <dt>{t('Active turn')}</dt>
                        <dd data-tone={health?.active_turn_id != null ? 'active' : 'muted'}>
                          {health?.active_turn_id != null ? `#${health.active_turn_id}` : t('none')}
                        </dd>
                      </div>
                      <div className="settings-about-metric">
                        <dt>{t('Pending review')}</dt>
                        <dd data-tone={(health?.pending_count ?? 0) > 0 ? 'active' : 'muted'}>{health?.pending_count ?? 0}</dd>
                      </div>
                      <div className="settings-about-metric">
                        <dt>{t('Dream')}</dt>
                        <dd data-tone={health?.dream_state === 'running' ? 'active' : health?.dream_state === 'failed' || health?.dream_state === 'error' ? 'danger' : 'muted'}>
                          {health?.dream_state ? t(health.dream_state) : t('idle')}
                        </dd>
                      </div>
                      <div className="settings-about-metric">
                        <dt>{t('Maintenance')}</dt>
                        <dd data-tone={health?.maintenance_state === 'running' ? 'active' : health?.maintenance_state === 'failed' || health?.maintenance_state === 'error' ? 'danger' : 'muted'}>
                          {health?.maintenance_state ? t(health.maintenance_state) : t('idle')}
                        </dd>
                      </div>
                    </dl>
                    <dl className="settings-about-list settings-about-runtime-foot">
                      <div className="settings-about-row">
                        <dt>{t('Single client')}</dt>
                        <dd>{health?.single_client ? t('yes — one Vault writer at a time') : t('no')}</dd>
                      </div>
                    </dl>
                  </section>
                </div>
              </div>
            )}

            {notice && <div role="status" className="command-result-body">{t(notice)}</div>}
            {error && <div className="provider-error" data-testid="settings-error">{t(error)}</div>}
          </div>
        </div>
    </CommandDialog>
  );
}
