import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from 'react';
import { api, NetworkError } from '../../api/client';
import { describeError } from '../../shared/errors';
import { CheckIcon, ChevronDownIcon, SparkleIcon } from '../../shared/Icons';
import { SurfacePresence } from '../../shared/SurfacePresence';
import type { HealthResponse, ModelSearchResponse } from '../../types';
import { moveOption } from '../commands/CommandUI';
import { thinkingOptions } from '../commands/commands';
import { catalogCacheKey, syncActiveModel, useModelCatalogCache } from '../settings/modelCatalogCache';

type OpenMenu = 'model' | 'thinking' | null;
type ModelItem = ModelSearchResponse['items'][number];
interface ProviderModelGroup {
  provider: string;
  label: string;
  items: ModelItem[];
}

const DEFAULT_CATALOG_KEY = catalogCacheKey(false, '');

function pickRecentModels(result: ModelSearchResponse): ModelItem[] {
  const recent = result.items.filter((item) => item.recent).slice(0, 6);
  return recent.length > 0 ? recent : result.items.slice(0, 6);
}

function providerDisplayLabel(item: ModelItem): string {
  const explicit = item.provider_label?.trim();
  if (explicit) return explicit;
  const suffix = ` · ${item.model}`;
  if (item.label && item.label.endsWith(suffix)) {
    const prefix = item.label.slice(0, -suffix.length).trim();
    if (prefix) return prefix;
  }
  return item.provider;
}

function groupModelsByProvider(items: ModelItem[]): ProviderModelGroup[] {
  const groups: ProviderModelGroup[] = [];
  const byProvider = new Map<string, ProviderModelGroup>();
  for (const item of items) {
    const displayLabel = providerDisplayLabel(item);
    let group = byProvider.get(item.provider);
    if (!group) {
      group = { provider: item.provider, label: displayLabel, items: [] };
      byProvider.set(item.provider, group);
      groups.push(group);
    } else if (group.label === group.provider && displayLabel !== item.provider) {
      group.label = displayLabel;
    }
    group.items.push(item);
  }
  return groups;
}

function effortDisplayLabel(value: string): string {
  if (!value || value === 'default') return 'Dflt';
  if (value === 'medium' || value === 'middle') return 'Mid';
  return value.charAt(0).toUpperCase() + value.slice(1);
}

export function ComposerControls({
  health,
  onOpenMoreModels,
  onSettingsChanged,
  onError,
}: {
  health: HealthResponse;
  onOpenMoreModels?: () => void;
  onSettingsChanged?: () => void;
  onError?: (message: string) => void;
}) {
  const cache = useModelCatalogCache();
  const [openMenu, setOpenMenu] = useState<OpenMenu>(null);
  const [saving, setSaving] = useState<'model' | 'thinking' | null>(null);
  const [optimisticModel, setOptimisticModel] = useState<{ key: string; label: string } | null>(null);
  const [optimisticEffort, setOptimisticEffort] = useState<{ key: string; value: string } | null>(null);

  const [models, setModels] = useState<ModelItem[] | null>(() => {
    const cached = syncActiveModel(cache.get(DEFAULT_CATALOG_KEY) ?? null, health);
    return cached ? pickRecentModels(cached) : null;
  });
  const [loadingModels, setLoadingModels] = useState(false);
  const [modelsError, setModelsError] = useState('');

  const root = useRef<HTMLDivElement>(null);
  const modelTrigger = useRef<HTMLButtonElement>(null);
  const thinkTrigger = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const loadAbort = useRef<AbortController | null>(null);
  const [modelPopoverBottom, setModelPopoverBottom] = useState<number | null>(null);

  const activeKey = `${health.provider}/${health.model}`;
  const modelLabel = optimisticModel && optimisticModel.key === activeKey
    ? optimisticModel.label
    : health.model;

  const options = thinkingOptions(health.thinking_options ?? []);
  const hasThinking = options.length > 0;
  const currentEffort = optimisticEffort && optimisticEffort.key === activeKey
    ? optimisticEffort.value
    : (health.thinking_effort ?? '');
  const effortLabel = effortDisplayLabel(currentEffort);

  useEffect(() => {
    setOptimisticModel(null);
    setOptimisticEffort(null);
  }, [health.provider, health.model, health.thinking_effort]);

  const { provider, model } = health;
  const loadRecentModels = useCallback(async (force = false) => {
    const cached = !force ? syncActiveModel(cache.get(DEFAULT_CATALOG_KEY) ?? null, { provider, model }) : null;
    if (cached) {
      cache.set(DEFAULT_CATALOG_KEY, cached);
      setModels(pickRecentModels(cached));
      setModelsError('');
      setLoadingModels(false);
      return;
    }
    loadAbort.current?.abort();
    const controller = new AbortController();
    loadAbort.current = controller;
    setLoadingModels(true);
    setModelsError('');
    try {
      let result: ModelSearchResponse;
      try {
        result = await api.searchModels('', false, controller.signal);
      } catch (failure) {
        if (controller.signal.aborted || !(failure instanceof NetworkError)) throw failure;
        await new Promise(resolve => setTimeout(resolve, 250));
        if (controller.signal.aborted) return;
        result = await api.searchModels('', false, controller.signal);
      }
      if (controller.signal.aborted) return;
      cache.set(DEFAULT_CATALOG_KEY, result);
      setModels(pickRecentModels(result));
    } catch (failure) {
      if (controller.signal.aborted) return;
      setModelsError(describeError(failure));
    } finally {
      if (!controller.signal.aborted) {
        loadAbort.current = null;
        setLoadingModels(false);
      }
    }
  }, [cache, provider, model]);

  useEffect(() => {
    if (openMenu === 'model') {
      void loadRecentModels(false);
    } else {
      loadAbort.current?.abort();
      loadAbort.current = null;
    }
    return () => {
      loadAbort.current?.abort();
    };
  }, [openMenu, loadRecentModels]);

  useEffect(() => {
    if (!openMenu) return;
    const dismiss = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpenMenu(null);
    };
    document.addEventListener('pointerdown', dismiss);
    return () => document.removeEventListener('pointerdown', dismiss);
  }, [openMenu]);

  useLayoutEffect(() => {
    if (openMenu !== 'model') return;
    const syncPosition = () => {
      const trigger = modelTrigger.current;
      if (!trigger) return;
      const rect = trigger.getBoundingClientRect();
      // 窄屏下模型菜单采用 fixed 满宽定位，按触发按钮顶边实时锚定在按钮正上方 10px。
      if (rect.height > 0 || rect.top > 0) {
        setModelPopoverBottom(Math.max(16, Math.round(window.innerHeight - rect.top + 10)));
      }
    };
    syncPosition();
    window.addEventListener('resize', syncPosition);
    window.addEventListener('scroll', syncPosition, true);
    return () => {
      window.removeEventListener('resize', syncPosition);
      window.removeEventListener('scroll', syncPosition, true);
    };
  }, [openMenu]);

  useLayoutEffect(() => {
    if (!openMenu || !menuRef.current) return;
    const focusTarget = menuRef.current.querySelector<HTMLButtonElement>('[aria-checked="true"]')
      ?? menuRef.current.querySelector<HTMLButtonElement>('button:not(:disabled)');
    focusTarget?.focus({ preventScroll: true });
  }, [openMenu, models]);

  function close(restoreFocus = false) {
    const previous = openMenu;
    setOpenMenu(null);
    if (restoreFocus) {
      (previous === 'thinking' ? thinkTrigger.current : modelTrigger.current)?.focus({ preventScroll: true });
    }
  }

  async function selectModel(item: ModelItem) {
    if (saving !== null) return;
    close(false);
    if (item.provider === health.provider && item.model === health.model) return;
    setSaving('model');
    setOptimisticModel({ key: activeKey, label: item.model });
    try {
      const result = await api.runCommand({
        line: `/model ${item.provider}/${item.model}`,
        session_id: null,
        confirmed: false,
      });
      if (result.status === 'ok') {
        setModels(null);
        onError?.('');
        onSettingsChanged?.();
      } else {
        setOptimisticModel(null);
        onError?.(result.message);
      }
    } catch (failure) {
      setOptimisticModel(null);
      onError?.(describeError(failure));
    } finally {
      setSaving(null);
    }
  }

  async function selectThinking(value: string) {
    if (saving !== null) return;
    close(false);
    if (value === currentEffort) return;
    setSaving('thinking');
    setOptimisticEffort({ key: activeKey, value });
    try {
      const result = await api.runCommand({
        line: `/think ${value || 'default'}`,
        session_id: null,
        confirmed: false,
      });
      if (result.status === 'ok') {
        onError?.('');
        onSettingsChanged?.();
      } else {
        setOptimisticEffort(null);
        onError?.(result.message);
      }
    } catch (failure) {
      setOptimisticEffort(null);
      onError?.(describeError(failure));
    } finally {
      setSaving(null);
    }
  }

  function handleMenuKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
    const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)'));
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      close(true);
    } else if (event.key === 'Home' || event.key === 'End') {
      event.preventDefault();
      items[event.key === 'Home' ? 0 : items.length - 1]?.focus();
    } else {
      moveOption(event, items);
    }
  }

  return (
    <div
      ref={root}
      className="composer-controls"
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) setOpenMenu(null);
      }}
    >
      <div className="composer-picker">
        <button
          ref={modelTrigger}
          type="button"
          className="composer-chip composer-model-chip"
          data-testid="composer-model-trigger"
          aria-label={`Model: ${activeKey}`}
          aria-haspopup="menu"
          aria-expanded={openMenu === 'model'}
          aria-controls={openMenu === 'model' ? 'composer-model-menu' : undefined}
          aria-busy={saving === 'model'}
          disabled={saving !== null}
          onClick={() => setOpenMenu((current) => (current === 'model' ? null : 'model'))}
          onKeyDown={(event) => {
            if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
              event.preventDefault();
              setOpenMenu('model');
            }
          }}
        >
          <span className="composer-chip-label">{modelLabel}</span>
          <ChevronDownIcon size={14} className="composer-chip-chevron" />
        </button>

        <SurfacePresence>
          {openMenu === 'model' && (
            <div
              key="model-menu"
              id="composer-model-menu"
              ref={menuRef}
              className="composer-popover composer-model-popover"
              style={modelPopoverBottom != null ? ({ '--composer-model-bottom': `${modelPopoverBottom}px` } as CSSProperties) : undefined}
              data-testid="composer-model-menu"
              role="menu"
              aria-label="Recent models"
              onKeyDown={handleMenuKeyDown}
            >
              <div className="composer-popover-head">
                <div className="composer-popover-title">Recent models</div>
                {onOpenMoreModels && (
                  <button
                    type="button"
                    role="menuitem"
                    tabIndex={-1}
                    className="composer-popover-more"
                    onClick={() => {
                      setOpenMenu(null);
                      onOpenMoreModels();
                    }}
                  >
                    More models…
                  </button>
                )}
              </div>
              {loadingModels && !models && (
                <div className="composer-popover-status" role="status">Loading models…</div>
              )}
              {modelsError && (
                <div className="composer-popover-error" role="alert">
                  <span>{modelsError}</span>
                  <button type="button" onClick={() => void loadRecentModels(true)}>Retry</button>
                </div>
              )}
              {models && groupModelsByProvider(models).map((group) => (
                <div
                  key={group.provider}
                  className="composer-model-group"
                  role="group"
                  aria-label={group.label}
                >
                  <div className="composer-model-group-label" aria-hidden="true">
                    {group.label}
                  </div>
                  {group.items.map((item) => {
                    const isCurrent = item.provider === health.provider && item.model === health.model;
                    const fullKey = `${item.provider}/${item.model}`;
                    return (
                      <button
                        key={fullKey}
                        type="button"
                        role="menuitemradio"
                        tabIndex={-1}
                        aria-label={item.label || fullKey}
                        aria-checked={isCurrent}
                        onClick={() => void selectModel(item)}
                      >
                        <span className="composer-popover-label">{item.model}</span>
                      </button>
                    );
                  })}
                </div>
              ))}
              {models && models.length === 0 && !loadingModels && !modelsError && (
                <div className="composer-popover-status" role="status">No models available.</div>
              )}
            </div>
          )}
        </SurfacePresence>
      </div>

      {hasThinking && (
        <div className="composer-picker">
          <button
            ref={thinkTrigger}
            type="button"
            className="composer-chip composer-think-chip"
            data-testid="composer-think-trigger"
            aria-label={`Reasoning effort: ${effortLabel}`}
            aria-haspopup="menu"
            aria-expanded={openMenu === 'thinking'}
            aria-controls={openMenu === 'thinking' ? 'composer-think-menu' : undefined}
            aria-busy={saving === 'thinking'}
            disabled={saving !== null}
            onClick={() => {
              setOpenMenu((current) => (current === 'thinking' ? null : 'thinking'));
            }}
            onKeyDown={(event) => {
              if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                event.preventDefault();
                setOpenMenu('thinking');
              }
            }}
          >
            <SparkleIcon size={20} className="composer-chip-icon" />
            <span className="composer-chip-label">{effortLabel}</span>
            <ChevronDownIcon size={14} className="composer-chip-chevron" />
          </button>

          <SurfacePresence>
            {openMenu === 'thinking' && (
              <div
                key="thinking-menu"
                id="composer-think-menu"
                ref={menuRef}
                className="composer-popover composer-think-popover"
                data-testid="composer-think-menu"
                role="menu"
                aria-label="Reasoning effort"
                onKeyDown={handleMenuKeyDown}
              >
                <div className="composer-popover-title">Reasoning effort</div>
                {options.map((value) => {
                  const label = effortDisplayLabel(value);
                  const isCurrent = currentEffort === value;
                  return (
                    <button
                      key={label}
                      type="button"
                      role="menuitemradio"
                      tabIndex={-1}
                      aria-checked={isCurrent}
                      onClick={() => void selectThinking(value)}
                    >
                      <span className="composer-popover-label">{label}</span>
                      {isCurrent && <CheckIcon size={15} className="composer-popover-check" />}
                    </button>
                  );
                })}
              </div>
            )}
          </SurfacePresence>
        </div>
      )}
    </div>
  );
}
