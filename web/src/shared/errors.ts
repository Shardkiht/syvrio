import { NetworkError } from '../api/client';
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
  // 联网搜索设置：保存被拒说明服务端状态已与面板不一致，需要重新读取。
  SEARCH_KEY_REQUIRED: 'search_key_required',
  SEARCH_INVALID_ROUTING: 'search_invalid_routing',
  SEARCH_UNKNOWN_PROVIDER: 'search_unknown_provider',
} as const;

/**
 * 报错展示与后端错误一一对应：后端 ApiError 与前端已知 Error 直接展示其可读 message，
 * NetworkError（传输失败，后端无法返回响应）明确标为网络异常，无法识别的统一兜底未知错误。
 * status/code 仍保留在错误对象上供重连、在线状态与冲突处理使用。
 */
export function describeError(error: unknown): string {
  if (error instanceof NetworkError) return tNow(NETWORK_ERROR);
  if (error instanceof Error && error.message) return error.message;
  return tNow(UNKNOWN_ERROR);
}