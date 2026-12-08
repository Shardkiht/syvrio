import { createContext, useContext, useRef, type ReactNode } from 'react';
import type { HealthResponse, ModelSearchResponse, ModelType } from '../../types';

export type CatalogCache = Map<string, ModelSearchResponse>;

const ModelCatalogCacheContext = createContext<CatalogCache | null>(null);

export function ModelCatalogCacheProvider({ children }: { children: ReactNode }) {
  const cache = useRef<CatalogCache>(new Map());
  return (
    <ModelCatalogCacheContext.Provider value={cache.current}>
      {children}
    </ModelCatalogCacheContext.Provider>
  );
}

export function useModelCatalogCache(): CatalogCache {
  const shared = useContext(ModelCatalogCacheContext);
  const local = useRef<CatalogCache | null>(null);
  if (shared) return shared;
  if (!local.current) local.current = new Map();
  return local.current;
}

export function catalogCacheKey(showAll: boolean, modelType: ModelType | ''): string {
  return `${showAll ? 'all' : 'chat'}:${modelType}`;
}

export function syncActiveModel(
  catalog: ModelSearchResponse | null,
  health: Pick<HealthResponse, 'provider' | 'model'> | null,
  reorder = true,
): ModelSearchResponse | null {
  if (!catalog || !health) return catalog;
  let found = false;
  const items = catalog.items.map(item => {
    const isCurrent = item.provider === health.provider && item.model === health.model;
    if (isCurrent) found = true;
    if (isCurrent === Boolean(item.current)) return item;
    return { ...item, current: isCurrent, recent: reorder && isCurrent ? true : item.recent };
  });
  if (reorder && found) {
    const currentIndex = items.findIndex(item => item.current);
    if (currentIndex > 0) {
      const [active] = items.splice(currentIndex, 1);
      items.unshift(active);
    }
  }
  return { ...catalog, items };
}
