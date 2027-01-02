import { NetworkError, ApiError } from '../api/client';
import { tNow } from './i18n';

const UNKNOWN_ERROR = 'Unknown error';
const NETWORK_ERROR = 'Network error. Check your connection and retry.';

/** 与后端 infra.errors.ErrorCode 及 Web 网关错误码对应，仅收录前端需要按码分支的项。 */
export const ErrorCode = {
  MEMORY_CHANGED: 'memory_changed',
  MEMORY_UNAVAILABLE: 'memory_unavailable',
  BACKEND_UNAVAILABLE: 'backend_unavailable',
  PENDING_CHANGED: 'pending_changed',
  EDIT_NOT_SENT: 'edit_not_sent',
  INVALID_UPLOAD: 'invalid_upload',
  EMPTY_MESSAGE: 'empty_message',
  COMMAND_REQUIRED: 'command_required',
  UPLOAD_TOO_LARGE: 'upload_too_large',
  EDIT_CONFLICT: 'edit_conflict',
  STALE_MESSAGE: 'stale_message',
  SESSION_MISMATCH: 'session_mismatch',
  SESSION_NOT_FOUND: 'session_not_found',
  SESSION_GENERATING: 'session_generating',
  // 旧版前端自约定别名，保留作容错映射。
  LLM_RATE_LIMITED: 'llm_rate_limited',
  LLM_KEY_MISSING: 'llm_key_missing',
  UPSTREAM_ERROR_PAGE: 'upstream_error_page',
  REQUEST_TIMEOUT: 'request_timeout',
  // 联网搜索设置：保存被拒说明服务端状态已与面板不一致，需要重新读取。
  SEARCH_KEY_REQUIRED: 'search_key_required',
  SEARCH_INVALID_ROUTING: 'search_invalid_routing',
  SEARCH_UNKNOWN_PROVIDER: 'search_unknown_provider',
  // 后端 M17：LLM 适配层错误码（infra/llm/stream.py）。
  LLM_MISSING_KEY: 'llm_missing_key',
  LLM_AUTH: 'llm_auth',
  LLM_RATE_LIMIT: 'llm_rate_limit',
  LLM_TIMEOUT: 'llm_timeout',
  LLM_CONNECTION: 'llm_connection',
  LLM_CONTEXT_LENGTH: 'llm_context_length',
  LLM_BAD_REQUEST: 'llm_bad_request',
  LLM_UNSUPPORTED_INPUT: 'llm_unsupported_input',
  LLM_OUTPUT_LIMIT: 'llm_output_limit',
  LLM_FAILED: 'llm_failed',
  // 后端 M17：命令/设置回执码（infra/llm/settings.py、entries/commands/dispatcher.py）。
  PROVIDER_KEY_MISSING: 'provider_key_missing',
  MODEL_SWITCHED: 'model_switched',
  INVALID_REASONING: 'invalid_reasoning',
  MODEL_CHANGED: 'model_changed',
  REASONING_CHANGED: 'reasoning_changed',
  CONTEXT_TOO_SMALL: 'context_too_small',
  CONTEXT_UNCHANGED: 'context_unchanged',
  CONTEXT_CHANGED: 'context_changed',
  COMMAND_FAILED: 'command_failed',
  REQUEST_FAILED: 'request_failed',
} as const;

/** 错误码 → 固定 i18n 文案键；未收录的码沿用后端可读 message。 */
const CODE_TEXT: Readonly<Record<string, string>> = {
  [ErrorCode.BACKEND_UNAVAILABLE]: 'Could not reach the backend.',
  [ErrorCode.SESSION_GENERATING]: 'Session is generating or has queued tasks; try again later.',
  [ErrorCode.LLM_RATE_LIMITED]: 'The provider rate-limited the last request.',
  [ErrorCode.LLM_KEY_MISSING]: 'No API key is configured for this provider. Add it in Providers.',
  [ErrorCode.UPSTREAM_ERROR_PAGE]: 'The gateway returned a non-JSON error response.',
  [ErrorCode.REQUEST_TIMEOUT]: 'Request timed out. Retry.',
  [ErrorCode.LLM_MISSING_KEY]: 'The model provider needs an API key. Add it in Settings -> Providers.',
  [ErrorCode.LLM_AUTH]: 'The model provider rejected the API key. Check the key in Settings -> Providers.',
  [ErrorCode.LLM_RATE_LIMIT]: 'The model provider rate-limited the request. Wait a moment and try again.',
  [ErrorCode.LLM_TIMEOUT]: 'The model did not respond in time. Check the connection and try again.',
  [ErrorCode.LLM_CONNECTION]: 'Could not reach the model provider. Check the network and provider URL.',
  [ErrorCode.LLM_CONTEXT_LENGTH]: 'The conversation is too long for this model. Compact the session or lower the context window.',
  [ErrorCode.LLM_BAD_REQUEST]: 'The model provider rejected the request. Check the model name and provider settings.',
  [ErrorCode.LLM_UNSUPPORTED_INPUT]: 'This model cannot handle the attached input. Select a different model.',
  [ErrorCode.LLM_OUTPUT_LIMIT]: 'The model stopped because it reached its output limit. Retry or lower the context window.',
  [ErrorCode.LLM_FAILED]: 'The model request failed. Check the provider settings and try again.',
  [ErrorCode.PROVIDER_KEY_MISSING]: '{provider} has no API key yet. Add one under Settings -> Providers, then switch again.',
  [ErrorCode.MODEL_SWITCHED]: 'Model switched: {model} · context {context} · reasoning {reasoning} · applies next turn.',
  [ErrorCode.INVALID_REASONING]: 'Allowed thinking options: {allowed}.',
  [ErrorCode.MODEL_CHANGED]: 'The active model changed. Reopen Thinking and try again.',
  [ErrorCode.REASONING_CHANGED]: '{label}: {value} · applies next turn.',
  [ErrorCode.CONTEXT_TOO_SMALL]: 'Context window must be at least {min} tokens.',
  [ErrorCode.CONTEXT_UNCHANGED]: 'Context window unchanged.',
  [ErrorCode.CONTEXT_CHANGED]: 'Context window set to {context} · applies next turn. {note}',
  [ErrorCode.COMMAND_FAILED]: 'Command failed: {detail}',
  [ErrorCode.REQUEST_FAILED]: 'The request failed unexpectedly. Check diagnostics and try again.',
};

const CONTEXT_CHANGED_PLAIN = 'Context window set to {context} · applies next turn.';
const PLACEHOLDER_PATTERN = /\{(\w+)\}/g;

/** 仅在没有错误码或错误码仅为泛化占位码时，才按旧英文消息关键词兜底映射。 */
const GENERIC_ERROR_CODES: ReadonlySet<string> = new Set(['error', 'unknown', 'unknown_error']);

/** 旧格式后端只回英文动态串：按已知类别关键词兜底映射，避免英文原文直出中文界面。 */
const MESSAGE_PATTERNS: ReadonlyArray<[RegExp, string]> = [
  [/session is generating or has queued tasks/i, ErrorCode.SESSION_GENERATING],
  [/resident backend is unavailable/i, ErrorCode.BACKEND_UNAVAILABLE],
  [/^command failed/i, ErrorCode.COMMAND_FAILED],
  [/rejected the api key|authentication error/i, ErrorCode.LLM_AUTH],
  [/ratelimiterror|rate limit error/i, ErrorCode.LLM_RATE_LIMITED],
  [/rate[- ]?limit|rate-limited/i, ErrorCode.LLM_RATE_LIMIT],
  [/syvrio setup|no api key|missing api key/i, ErrorCode.LLM_KEY_MISSING],
  [/model provider needs an api key/i, ErrorCode.LLM_MISSING_KEY],
  [/did not respond in time/i, ErrorCode.LLM_TIMEOUT],
  [/could not reach the model provider/i, ErrorCode.LLM_CONNECTION],
  [/too long for this model|conversation is too long/i, ErrorCode.LLM_CONTEXT_LENGTH],
  [/rejected the request/i, ErrorCode.LLM_BAD_REQUEST],
  [/cannot handle the attached input/i, ErrorCode.LLM_UNSUPPORTED_INPUT],
  [/output limit/i, ErrorCode.LLM_OUTPUT_LIMIT],
  [/the model request failed|model request failed/i, ErrorCode.LLM_FAILED],
  [/request failed unexpectedly|could not start a request/i, ErrorCode.REQUEST_FAILED],
  [/context window must be at least/i, ErrorCode.CONTEXT_TOO_SMALL],
  [/allowed thinking options/i, ErrorCode.INVALID_REASONING],
];

function isGenericOrMissingCode(code?: string): boolean {
  return !code || GENERIC_ERROR_CODES.has(code);
}

function mappedCode(message: string, code?: string): string | undefined {
  if (code && CODE_TEXT[code]) return code;
  if (!isGenericOrMissingCode(code)) return undefined;
  for (const [pattern, mapped] of MESSAGE_PATTERNS) {
    if (pattern.test(message)) return mapped;
  }
  return undefined;
}

/** 从旧格式英文消息中补提模板参数，避免无 params 时漏参或直出占位符。 */
function extractLegacyParams(code: string, message: string): Record<string, string> | undefined {
  if (code === ErrorCode.CONTEXT_TOO_SMALL) {
    const min = message.match(/context window must be at least\s+([\d,]+)(?:\s+tokens)?/i)?.[1]?.trim();
    return min ? { min } : undefined;
  }
  if (code === ErrorCode.INVALID_REASONING) {
    const allowed = message.match(/allowed thinking options:\s*(.+?)\.?\s*$/i)?.[1]?.trim();
    return allowed ? { allowed } : undefined;
  }
  return undefined;
}

function resolveParams(
  code: string,
  message: string,
  params?: Record<string, string | number> | null,
): Record<string, string | number> | undefined {
  const extracted = extractLegacyParams(code, message);
  if (!params && !extracted) return undefined;
  return { ...extracted, ...(params ?? undefined) };
}

function hasAllPlaceholders(template: string, params?: Record<string, string | number>): boolean {
  PLACEHOLDER_PATTERN.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = PLACEHOLDER_PATTERN.exec(template))) {
    const value = params?.[match[1]];
    if (value === undefined || value === null || String(value).trim() === '') return false;
  }
  return true;
}

/** command_failed：优先透出 `Command failed: <可读原因>` 中的原因，拆不出时用通用失败文案。 */
function commandFailedText(message: string, params?: Record<string, string | number> | null): string {
  const fromParam = params?.detail !== undefined && params?.detail !== null ? String(params.detail).trim() : '';
  const detail = fromParam || message.match(/^Command failed:\s*(.+)$/i)?.[1]?.trim();
  if (detail) return tNow('Command failed: {detail}', { detail });
  return tNow('Command failed');
}

/** context_changed：note 为空时去掉尾部备注占位，不保留多余空格。 */
function contextChangedText(message: string, params?: Record<string, string | number> | null): string {
  const context = params?.context !== undefined && params?.context !== null ? String(params.context).trim() : '';
  if (!context) return message || tNow(UNKNOWN_ERROR);
  const note = String(params?.note ?? '').trim();
  if (note) return tNow(CODE_TEXT[ErrorCode.CONTEXT_CHANGED], params ?? undefined);
  return tNow(CONTEXT_CHANGED_PLAIN, { context });
}

/**
 * 报错展示优先按错误码 + 参数映射到固定本地化文案；后端尚未改造或旧格式时容错回退：
 * 可读 message 仍可显示，传输失败明确标为网络异常，无法识别的统一兜底未知错误。
 * status/code/params 仍保留在错误对象上供重连、在线状态与冲突处理使用。
 */
export function describeError(error: unknown): string {
  if (error instanceof NetworkError) return tNow(NETWORK_ERROR);
  const raw = error instanceof Error ? error.message ?? '' : '';
  const code = error instanceof ApiError ? error.code : undefined;
  const params = error instanceof ApiError ? error.params : undefined;
  const mapped = describeMessage(raw, code, params);
  return mapped || tNow(UNKNOWN_ERROR);
}

/**
 * 历史错误行/回执映射：长期留在历史里的错误串同样按错误码/类别映射为本地化固定文案；
 * code/params 存在时优先透传，没有则按旧英文串兜底匹配；未知类别保留可读原文。
 */
export function describeMessage(
  message: string,
  code?: string | null,
  params?: Record<string, string | number> | null,
): string {
  const raw = message ?? '';
  const normalizedCode = code?.trim() || undefined;
  if (normalizedCode === ErrorCode.COMMAND_FAILED || (isGenericOrMissingCode(normalizedCode) && /^Command failed/i.test(raw))) {
    return commandFailedText(raw, params);
  }
  if (normalizedCode === ErrorCode.CONTEXT_CHANGED) return contextChangedText(raw, params);
  const mapped = mappedCode(raw, normalizedCode);
  if (mapped) {
    const template = CODE_TEXT[mapped];
    const resolved = resolveParams(mapped, raw, params);
    if (hasAllPlaceholders(template, resolved)) return tNow(template, resolved);
  }
  if (!raw) return tNow(UNKNOWN_ERROR);
  return raw;
}
