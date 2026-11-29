import type { TopicListItem } from './commands';

// 仅存内存：刷新页面即清空。缓存只用于打开 Topics 前的瞬时显示，
// 每次打开都会后台重新拉取并覆盖，因此不设时间过期。
let cache: TopicListItem[] | null = null;

export function cachedTopics(): TopicListItem[] | undefined {
  return cache ?? undefined;
}

export function saveTopics(topics: TopicListItem[]) {
  cache = topics;
}
