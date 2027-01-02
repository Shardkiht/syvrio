import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from 'react';
import { api, NetworkError } from '../../api/client';
import { describeError, describeMessage } from '../../shared/errors';
import { useT } from '../../shared/i18n';
import { CheckIcon, ChevronDownIcon, SparkleIcon } from '../../shared/Icons';
import { SurfacePresence } from '../../shared/SurfacePresence';
import { useIsMobile } from '../../shared/device';
import { MobileBottomSheet } from '../../app/mobile/MobileBottomSheet';
import type { HealthResponse, ModelSearchResponse } from '../../types';
import { moveOption } from '../commands/CommandUI';
import { thinkingOptions } from '../commands/commands';
import { catalogCacheKey, syncActiveModel, useModelCatalogCache } from '../settings/modelCatalogCache';
import { groupModelsByProvider, type ModelCatalogItem } from '../settings/modelGroups';

type OpenMenu = 'model' | 'thinking' | null;

const DEFAULT_CATALOG_KEY = catalogCacheKey(false, '');

function pickRecentModels(result: ModelSearchResponse): ModelCatalogItem[] {
  const recent = result.items.filter((item) => item.recent).slice(0, 6);
  return recent.length > 0 ? recent : result.items.slice(0, 6);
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
  const t = useT();
  const isMobile = useIsMobile();
  const cache = useModelCatalogCache();
  const [openMenu, setOpenMenu] = useState<OpenMenu>(null);
  const [saving, setSaving] = useState<'model' | 'thinking' | null>(null);
  const [optimisticModel, setOptimisticModel] = useState<{ key: string; label: string } | null>(null);
  const [optimisticEffort, setOptimisticEffort] = useState<{ key: string; value: string } | null>(null);

  const [models, setModels] = useState<ModelCatalogItem[] | null>(() => {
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
  const effortLabel = t(effortDisplayLabel(currentEffort));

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
    // 移动端由底部抽屉自己处理遮罩与关闭，不挂桌面级外部点击监听。
    if (!openMenu || isMobile) return;
    const dismiss = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpenMenu(null);
    };
    document.addEventListener('pointerdown', dismiss);
    return () => document.removeEventListener('pointerdown', dismiss);
  }, [openMenu, isMobile]);

  useLayoutEffect(() => {
    if (isMobile || openMenu !== 'model') return;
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
  }, [openMenu, isMobile]);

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

  async function selectModel(item: ModelCatalogItem) {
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
        onError?.(describeMessage(result.message, result.code, result.params));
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
        onError?.(describeMessage(result.message, result.code, result.params));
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

  function syncModelTriggerTooltip(button: HTMLButtonElement) {
    const labelEl = button.querySelector<HTMLSpanElement>('.composer-chip-label');
    if (openMenu !== 'model' && labelEl && labelEl.scrollWidth > labelEl.clientWidth + 1) {
      if (button.getAttribute('data-tooltip') !== modelLabel) {
        button.setAttribute('title', modelLabel);
      }
    } else {
      button.removeAttribute('title');
      button.removeAttribute('data-tooltip');
    }
  }

  return (
    <div
      ref={root}
      className="composer-controls"
      onBlur={(event) => {
        // 移动端底抽屉点选时会短暂移走焦点，不能立即关闭，否则点击会闪退。
        if (isMobile) return;
        if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setOpenMenu(null);
      }}
    >
      <div className="composer-picker">
        <button
          ref={modelTrigger}
          type="button"
          className="composer-chip composer-model-chip"
          data-testid="composer-model-trigger"
          aria-label={t('Model: {model}', { model: activeKey })}
          aria-haspopup="menu"
          aria-expanded={openMenu === 'model'}
          aria-controls={openMenu === 'model' && !isMobile ? 'composer-model-menu' : undefined}
          aria-busy={saving === 'model'}
          disabled={saving !== null}
          onPointerOver={isMobile ? undefined : (event) => syncModelTriggerTooltip(event.currentTarget)}
          onFocus={isMobile ? undefined : (event) => syncModelTriggerTooltip(event.currentTarget)}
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

        {isMobile ? (
          <MobileBottomSheet
            open={openMenu === 'model'}
            onClose={() => setOpenMenu(null)}
            title={t('Recent models')}
            testId="composer-model-menu"
            role="menu"
          >
            {loadingModels && !models && (
              <div className="m-picker-status" role="status">{t('Loading models…')}</div>
            )}
            {modelsError && (
              <div className="m-picker-error" role="alert">
                <span>{modelsError}</span>
                <button type="button" className="m-picker-retry" onClick={() => void loadRecentModels(true)}>
                  {t('Retry')}
                </button>
              </div>
            )}
            {models && groupModelsByProvider(models).map((group) => (
              <div
                key={group.provider}
                className="m-picker-group"
                role="group"
                aria-label={group.label}
              >
                <div className="m-picker-group-label" aria-hidden="true">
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
                      aria-label={item.label || fullKey}
                      aria-checked={isCurrent}
                      className={`m-picker-item${isCurrent ? ' is-selected' : ''}`}
                      style={{ minHeight: 48 }}
                      onClick={() => void selectModel(item)}
                    >
                      <span className="m-picker-label">{item.model}</span>
                      {isCurrent && <CheckIcon size={16} className="m-picker-check" />}
                    </button>
                  );
                })}
              </div>
            ))}
            {models && models.length === 0 && !loadingModels && !modelsError && (
              <div className="m-picker-status" role="status">{t('No models available.')}</div>
            )}
            {onOpenMoreModels && (
              <button
                type="button"
                className="m-picker-more"
                style={{ minHeight: 48 }}
                onClick={() => {
                  setOpenMenu(null);
                  onOpenMoreModels();
                }}
              >
                {t('More models…')}
              </button>
            )}
          </MobileBottomSheet>
        ) : (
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
                aria-label={t('Recent models')}
                onKeyDown={handleMenuKeyDown}
              >
                <div className="composer-popover-head">
                  <div className="composer-popover-title">{t('Recent models')}</div>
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
                      {t('More models…')}
                    </button>
                  )}
                </div>
                {loadingModels && !models && (
                  <div className="composer-popover-status" role="status">{t('Loading models…')}</div>
                )}
                {modelsError && (
                  <div className="composer-popover-error" role="alert">
                    <span>{modelsError}</span>
                    <button type="button" onClick={() => void loadRecentModels(true)}>{t('Retry')}</button>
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
                  <div className="composer-popover-status" role="status">{t('No models available.')}</div>
                )}
              </div>
            )}
          </SurfacePresence>
        )}
      </div>

      {hasThinking && (
        <div className="composer-picker">
          <button
            ref={thinkTrigger}
            type="button"
            className="composer-chip composer-think-chip"
            data-testid="composer-think-trigger"
            aria-label={t('Reasoning effort: {effort}', { effort: effortLabel })}
            aria-haspopup="menu"
            aria-expanded={openMenu === 'thinking'}
            aria-controls={openMenu === 'thinking' && !isMobile ? 'composer-think-menu' : undefined}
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

          {isMobile ? (
            <MobileBottomSheet
              open={openMenu === 'thinking'}
              onClose={() => setOpenMenu(null)}
              title={t('Reasoning effort')}
              testId="composer-think-menu"
              role="menu"
            >
              {options.map((value) => {
                const rawLabel = effortDisplayLabel(value);
                const label = t(rawLabel);
                const isCurrent = currentEffort === value;
                return (
                  <button
                    key={rawLabel}
                    type="button"
                    role="menuitemradio"
                    aria-checked={isCurrent}
                    className={`m-picker-item${isCurrent ? ' is-selected' : ''}`}
                    style={{ minHeight: 48 }}
                    onClick={() => void selectThinking(value)}
                  >
                    <span className="m-picker-label">{label}</span>
                    {isCurrent && <CheckIcon size={16} className="m-picker-check" />}
                  </button>
                );
              })}
            </MobileBottomSheet>
          ) : (
            <SurfacePresence>
              {openMenu === 'thinking' && (
                <div
                  key="thinking-menu"
                  id="composer-think-menu"
                  ref={menuRef}
                  className="composer-popover composer-think-popover"
                  data-testid="composer-think-menu"
                  role="menu"
                  aria-label={t('Reasoning effort')}
                  onKeyDown={handleMenuKeyDown}
                >
                  <div className="composer-popover-title">{t('Reasoning effort')}</div>
                  {options.map((value) => {
                    const rawLabel = effortDisplayLabel(value);
                    const label = t(rawLabel);
                    const isCurrent = currentEffort === value;
                    return (
                      <button
                        key={rawLabel}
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
          )}
        </div>
      )}
    </div>
  );
}
