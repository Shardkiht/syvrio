import type { ModelSearchResponse } from '../../types';

export type ModelCatalogItem = ModelSearchResponse['items'][number];

export interface ProviderModelGroup {
  provider: string;
  label: string;
  items: ModelCatalogItem[];
}

/** 提取面向界面的供应商展示名，优先使用后端返回的 provider_label。 */
export function providerDisplayLabel(item: ModelCatalogItem): string {
  const explicit = item.provider_label?.trim();
  if (explicit) return explicit;
  const suffix = ` · ${item.model}`;
  if (item.label && item.label.endsWith(suffix)) {
    const prefix = item.label.slice(0, -suffix.length).trim();
    if (prefix) return prefix;
  }
  return item.provider;
}

/** 按供应商分组并保持首次出现顺序，供聊天栏下拉菜单与设置页模型列表共用。 */
export function groupModelsByProvider(items: ModelCatalogItem[]): ProviderModelGroup[] {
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

/** 按供应商展示名首字母排序（英文 A–Z 在前，中文按拼音首字母在后），组内模型按展示名 A–Z 自然排序。 */
export function sortProviderGroups(groups: ProviderModelGroup[]): ProviderModelGroup[] {
  const isAsciiStart = (text: string) => /^[A-Za-z0-9]/.test(text.trim());
  return [...groups]
    .sort((a, b) => {
      const aAscii = isAsciiStart(a.label);
      const bAscii = isAsciiStart(b.label);
      if (aAscii !== bAscii) return aAscii ? -1 : 1;
      return a.label.localeCompare(b.label, 'zh-CN', { sensitivity: 'base', numeric: true });
    })
    .map((group) => ({
      ...group,
      items: [...group.items].sort((a, b) => (
        modelDisplayName(a).localeCompare(modelDisplayName(b), 'en', { sensitivity: 'base', numeric: true })
      )),
    }));
}

/** 在供应商分组内展示纯模型名，去掉重复的“供应商 · ”或“provider/”前缀。 */
export function modelDisplayName(item: ModelCatalogItem): string {
  const raw = item.label?.trim();
  if (!raw) return item.model;
  const providerPrefix = `${providerDisplayLabel(item)} · `;
  if (raw.startsWith(providerPrefix)) return raw.slice(providerPrefix.length);
  if (raw === `${item.provider}/${item.model}`) return item.model;
  return raw;
}
