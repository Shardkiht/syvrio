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
  'Firefox reserves Ctrl+Shift+P for a private window; Alt+P works everywhere.':
    'Firefox 将 Ctrl+Shift+P 用于隐私窗口；Alt+P 在各浏览器都可用。',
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
  'Ctrl+P / Ctrl+Q': 'Ctrl+P / Ctrl+Q',
  'Not hijacked: browser Print / quit': '不拦截：浏览器打印 / 退出',
  'Use Alt+P for commands or Alt+S for model choices.':
    '使用 Alt+P 打开命令面板，或 Alt+S 打开模型选择。',
  'Ctrl+P': 'Ctrl+P',
  'Not hijacked: browser Print': '不拦截：浏览器打印',
  'Use Alt+P for commands or Alt+S for providers from model choices.':
    '使用 Alt+P 打开命令面板，或在模型选择中按 Alt+S 打开供应商。',
  'Ctrl+Q (TUI: quit)': 'Ctrl+Q（TUI：退出）',
  'Not hijacked: browser quit': '不拦截：浏览器退出',
  'Use /exit to return to the entry view; it never stops the Web server.':
    '使用 /exit 返回入口视图，不会停止 Web 服务。',
  'C / R / E': 'C / R / E',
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