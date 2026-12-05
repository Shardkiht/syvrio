import type { ReviewPanel } from './commands';

// 仅存内存：刷新页面即清空。缓存只用于打开审核列表前的瞬时显示，
// 每次打开都会后台重新拉取并覆盖，因此不设时间过期。
const cache: Partial<Record<ReviewPanel['kind'], Pick<ReviewPanel, 'rows' | 'count'>>> = {};

export function cachedReview(kind: ReviewPanel['kind']): Pick<ReviewPanel, 'rows' | 'count'> | undefined {
  return cache[kind];
}

export function saveReview(kind: ReviewPanel['kind'], value: Pick<ReviewPanel, 'rows' | 'count'>) {
  cache[kind] = value;
}
