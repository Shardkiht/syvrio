import { useCallback, useSyncExternalStore } from 'react';

export type Language = 'en' | 'zh';

export const LANGUAGES: { key: Language; label: string }[] = [
  { key: 'en', label: 'English' },
  { key: 'zh', label: '中文' },
];

const STORAGE_KEY = 'syvrio.language';
const listeners = new Set<() => void>();

function readStoredLanguage(): Language | null {
  try {
    const value = window.localStorage.getItem(STORAGE_KEY);
    return value === 'zh' || value === 'en' ? value : null;
  } catch {
    return null;
  }
}

/** 未手动选择时跟随浏览器语言：中文界面用中文，其余语言回退英文。 */
export function detectBrowserLanguage(): Language {
  const preferred = navigator.languages?.[0] ?? navigator.language ?? '';
  return preferred.toLowerCase().startsWith('zh') ? 'zh' : 'en';
}

function syncDocument(language: Language): void {
  if (typeof document !== 'undefined') {
    document.documentElement.lang = language === 'zh' ? 'zh-CN' : 'en';
  }
}

let currentLanguage: Language = readStoredLanguage() ?? detectBrowserLanguage();
syncDocument(currentLanguage);

export function getLanguage(): Language {
  return currentLanguage;
}

/** 手动选择界面语言，写入当前浏览器并立即通知已挂载的组件；未选择时跟随浏览器。 */
export function setLanguage(language: Language): void {
  syncDocument(language);
  const changed = language !== currentLanguage;
  currentLanguage = language;
  try {
    window.localStorage.setItem(STORAGE_KEY, language);
  } catch {
    // 存储不可用时仍切换当前页面语言。
  }
  if (changed) for (const listener of listeners) listener();
}

function subscribeLanguage(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function useLanguage(): Language {
  return useSyncExternalStore(subscribeLanguage, getLanguage, getLanguage);
}

const ZH: Record<string, string> = {
  // Settings shell
  Settings: '设置',
  'Close settings': '关闭设置',
  'Settings sections': '设置分区',
  'Active provider and model': '当前供应商与模型',
  Appearance: '外观',
  'Colour theme': '颜色主题',
  Providers: '供应商',
  'API keys and endpoints': 'API 密钥与接口地址',
  Search: '搜索',
  'Web search and fetch routing': '联网搜索与抓取路由',
  Shortcuts: '快捷键',
  'Keyboard shortcuts': '键盘快捷键',
  About: '关于',
  'Version and status': '版本与状态',

  // Appearance
  'System follows your device. Changes apply to this browser.':
    '跟随系统设置。更改仅对当前浏览器生效。',
  System: '跟随系统',
  Light: '浅色',
  Dark: '深色',

  // Model section
  Model: '模型',
  Reasoning: '推理强度',
  '“default” uses the provider setting.': '“默认”使用供应商设置。',
  'Reasoning effort': '推理强度',
  'This model exposes no reasoning options.': '该模型没有可选的推理强度。',
  Context: '上下文',
  'Min {count} tokens': '最小 {count} tokens',
  'Context window presets': '上下文长度预设',
  'Custom budget': '自定义上下文长度',
  Custom: '自定义',
  Apply: '应用',
  'Search models by name': '按名称搜索模型',
  'Search models': '搜索模型',
  'Model type': '模型类型',
  'Filter by model type': '按模型类型筛选',
  'All types': '全部类型',
  Chat: '对话',
  Multimodal: '多模态',
  Embedding: '向量',
  Rerank: '重排',
  Audio: '语音',
  'Image / video': '图像 / 视频',
  Other: '其他',
  Unknown: '未知',
  'No matching models.': '没有匹配的模型。',
  'No models available.': '暂无可用模型。',
  'Model catalog unavailable for {providers}.': '以下供应商的模型目录不可用：{providers}。',
  'Refresh model list': '刷新模型列表',
  'Current: {count} tokens': '当前：{count} tokens',
  'Searching models…': '正在搜索模型…',
  Recent: '最近使用',
  Matches: '匹配结果',
  'All models': '全部模型',
  'Show chat models': '仅显示对话模型',
  'Show all models': '显示全部模型',
  'Show chat': '仅显示对话',
  'Show all': '显示全部',
  default: '默认',
  tokens: 'tokens',

  // Usage settings
  Usage: '用量',
  'Usage range': '统计周期',
  Today: '今日',
  'This month': '本月',
  'All time': '全部',
  'LLM token usage recorded on this device.': '本机记录的 LLM token 用量。',
  'Loading usage…': '正在加载用量…',
  'Total tokens': '总 tokens',
  'Input tokens': '输入 tokens',
  'Output tokens': '输出 tokens',
  Requests: '请求次数',
  'By provider': '按供应商',
  'By model': '按模型',
  'By source': '按来源',
  Source: '来源',
  Compaction: '上下文压缩',
  Distillation: '记忆蒸馏',
  Title: '标题生成',
  'Context fill': '上下文补全',
  Background: '后台任务',
  'No usage recorded yet.': '暂无用量记录。',
  'Refresh usage': '刷新用量',
  'Refreshing usage…': '正在刷新用量…',
  'Usage refreshed.': '用量已刷新。',
  Retry: '重试',

  // About
  Language: '语言',
  'Interface language. Follows the browser until you choose one.':
    '界面语言，未手动选择时跟随浏览器（非中文浏览器使用英文）。',
  Version: '版本',
  Provider: '供应商',
  Generating: '正在生成',
  yes: '是',
  no: '否',
  unknown: '未知',
  'Single client': '单客户端',
  'yes — one Vault writer at a time': '是 — 同一时间仅一个 Vault 写入者',
  'Local-first personal AI agent with persistent memory': '本地优先、具有持久记忆的个人 AI 助手',
  'Transparent, governable personal AI memory and chat': '透明、可治理的个人 AI 记忆与对话系统',
  'Service healthy': '服务正常',
  Application: '应用信息',
  Author: '作者',
  License: '许可证',
  Repository: '代码仓库',
  'Current model': '当前模型',
  Runtime: '运行状态',
  'Active turn': '活动回合',
  none: '无',
  'Pending review': '待审条目',
  Dream: 'Dream',
  Maintenance: '维护任务',
  Attachments: '附件限制',
  'Max files': '最大文件数',
  'Max file size': '单文件大小',
  'Max batch size': '单次总量',
  idle: '空闲',
  running: '运行中',
  failed: '失败',
  completed: '已完成',
  done: '已完成',
  queued: '排队中',
  paused: '已暂停',
  stopped: '已停止',
  error: '错误',

  // Shortcuts settings
  'Choose Change, then press Ctrl or Alt with a letter, digit, or F1–F12.':
    '点击“更改”后，按 Ctrl 或 Alt 加字母、数字或 F1–F12。',
  'Reset all': '全部恢复默认',
  'Saving shortcuts…': '正在保存快捷键…',
  'Shortcuts saved.': '快捷键已保存。',
  Change: '更改',
  Reset: '恢复默认',
  'Press keys…': '请按键…',
  'Press a shortcut… (Esc to cancel)': '请按快捷键…（Esc 取消）',
  'Use Ctrl or Alt with a letter, digit, or F1–F12.':
    '请使用 Ctrl 或 Alt 加字母、数字或 F1–F12。',
  'Default: {keys}': '默认：{keys}',
  'Press a shortcut for {description}': '为“{description}”按新快捷键',
  '{combo} is already used by {action}.': '{combo} 已被“{action}”占用。',
  'the command palette': '命令面板',
  'new chat': '新会话',
  'model choices': '模型选择',
  'the settings panel': '设置面板',
  'the session sidebar': '会话侧栏',
  'Open the command palette': '打开命令面板',
  'Toggle the session sidebar (TUI: Ctrl+B)': '展开或收起会话侧栏（TUI：Ctrl+B）',
  'Start a new chat': '开始新会话',
  'Also available via /new or the New chat button.':
    '也可通过 /new 或“新会话”按钮触发。',
  'Open model choices': '打开模型选择',
  'Also available via /model or the model button in the header.':
    '也可通过 /model 或顶栏的模型按钮触发。',
  'Open the settings panel': '打开设置面板',
  'From model choices, opens Providers directly. Also available via /setup or the Settings button.':
    '在模型选择中会直接打开供应商分区；也可通过 /setup 或设置按钮触发。',
  'Approve or confirm, reject, or edit in memory review': '记忆审核中确认、拒绝或编辑',
  'Ctrl+S / ⌘S': 'Ctrl+S / ⌘S',
  'Save an edit in its dialog': '在弹窗中保存编辑',
  'Page Up / Page Down': 'Page Up / Page Down',
  'Scroll the selected review item': '滚动所选的审核条目',
  Esc: 'Esc',
  'Close overlays or stop generation': '关闭弹层或停止生成',
  '↑ / ↓': '↑ / ↓',
  'Move through command suggestions': '在命令建议中上下移动',
  Tab: 'Tab',
  'Complete the highlighted command': '补全高亮的命令',
  Enter: 'Enter',
  'Send, or run the highlighted command': '发送，或运行高亮的命令',
  'Shift+Enter': 'Shift+Enter',
  'New line in the composer': '在输入框中换行',
  'C / R / E': 'C / R / E',

  // Export
  'Export Markdown': '导出 Markdown',
  'Exporting…': '正在导出…',
  'Exported {filename}': '已导出 {filename}',
  Dismiss: '关闭',

  // Documents: memory list, detail, context editor and evolution
  'Search memories': '搜索记忆',
  'Add memory': '添加记忆',
  'Topic entries': '主题条目',
  'Memory pages': '记忆分页',
  'Searching…': '正在搜索…',
  'Loading entries…': '正在加载条目…',
  'No matching memories.': '没有匹配的记忆。',
  'No entries in this topic.': '该主题下暂无条目。',
  '1 result': '1 条结果',
  '{count} results': '{count} 条结果',
  'Keyword search': '关键词检索',
  'Semantic search': '语义检索',
  Details: '详情',
  Previous: '上一页',
  Next: '下一页',
  'Page {page}': '第 {page} 页',
  'Memory saved.': '记忆已保存。',
  'Memory deprecated.': '记忆已弃用。',
  'Memory details': '记忆详情',
  'Loading details…': '正在加载详情…',
  'Couldn’t load the details.': '无法加载详情。',
  'Refreshing…': '正在刷新…',
  'Couldn’t refresh the details.': '无法刷新详情。',
  Status: '状态',
  Revision: '版本号',
  'Revision {revision}': '版本 {revision}',
  Recorded: '记录时间',
  Topic: '主题',
  Deprecated: '已弃用',
  Active: '有效',
  'View source message': '查看来源消息',
  'Hide source message': '收起来源消息',
  'Open in chat': '在对话中打开',
  Supersedes: '取代',
  'Source message': '来源消息',
  Archived: '已归档',
  'Loading source message…': '正在加载来源消息…',
  'Viewing linked memory {id}.': '正在查看关联记忆 {id}。',
  'Back to selected': '返回所选记忆',
  'Version history': '版本历史',
  Evolution: '演进链',
  'This memory': '当前记忆',
  Inspect: '查看',
  'This memory is deprecated and is no longer recalled.': '该记忆已弃用，不再被回忆或检索。',
  'Edit context': '编辑上下文',
  'Close context editor': '收起上下文编辑',
  Deprecate: '弃用',
  'Confirm deprecate': '确认弃用',
  'Deprecate this memory? It will no longer be recalled in chats or searches.':
    '弃用这条记忆？它不会再出现在对话或检索中。',
  'Deprecating…': '正在弃用…',
  'Context saved.': '上下文已保存。',
  'Event date': '事件日期',
  'Valid from': '生效起始',
  'Valid to': '生效截止',
  Location: '地点',
  'Feeling at the time': '当时的感受',
  'Feeling when recalled': '回忆时的感受',
  'Feeling (time not stated)': '感受（时间未说明）',
  Cleared: '已清空',
  Cancel: '取消',
  Save: '保存',
  Back: '返回',
  'Confirm save': '确认保存',
  'Saving…': '正在保存…',
  'Save this context change to the existing memory?': '将这次上下文修改保存到现有记忆？',
  'Loading the latest version…': '正在加载最新版本…',
  'This memory changed while you were editing.': '编辑期间该记忆已发生变化。',
  'Compare your draft with revision {revision} before saving.': '保存前请对照版本 {revision} 比较你的草稿。',
  'Latest saved text': '最新已保存正文',
  'Latest saved context': '最新已保存上下文',
  'No context is saved.': '尚未保存上下文。',
};

/** 按当前语言翻译界面短语；未收录的短语保留英文原文。 */
export function translate(language: Language, text: string, params?: Record<string, string | number>): string {
  const template = language === 'zh' ? ZH[text] ?? text : text;
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (_, key: string) => String(params[key] ?? `{${key}}`));
}

export function useT(): (text: string, params?: Record<string, string | number>) => string {
  const language = useLanguage();
  return useCallback(
    (text: string, params?: Record<string, string | number>) => translate(language, text, params),
    [language],
  );
}