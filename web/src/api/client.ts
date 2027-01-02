
import type {
  BackgroundStatus,
  CancelResponse,
  ChatRequest,
  CommandCatalogResponse,
  CommandRequest,
  CommandResponse,
  ContextUsage,
  ActionResponse,
  CreateSessionResponse,
  DeleteSessionResponse,
  DistillationStatus,
  DocumentCounts,
  HealthResponse,
  InboxCounts,
  LlmUsageRange,
  LlmUsageResponse,
  ProviderActionRequest,
  ProviderListResponse,
  HistoryResponse,
  MessageContextResponse,
  MessageDraft,
  ModelSearchResponse,
  ModelType,
  InferencePageResponse,
  InferenceSource,
  MaintenanceDecision,
  MaintenanceJob,
  MaintenancePage,
  NgrokRouteKey,
  RemoteSettingsResponse,
  MemoryContext,
  MemoryDetail,
  MemoryRow,
  PendingEvidence,
  PendingPageResponse,
  MemoryPage,
  MemorySearchResponse,
  ChatSearchHit,
  SearchQuotaResponse,
  SearchRoutingRequest,
  SearchSettings,
  SearchSettingsUpdate,
  SessionDeletionPreview,
  SessionListResponse,
  SessionMemoryChangesResponse,
  SoulDocument,
  StreamEvent,
  SwitchSessionResponse,
  TopicsResponse,
  TurnAttemptResponse,
  UpdateCheck,
  UpdateStatus,
} from '../types';
import type { ShortcutOverrides, ShortcutSettingsResponse } from '../shared/shortcuts';

export class ApiError extends Error {
  constructor(
    message: string,
    readonly code?: string,
    readonly status?: number,
    readonly params?: Record<string, string | number>,
  ) {
    super(message);
  }
}

/** 上游/隧道返回非 JSON 错误页时使用的稳定错误码，与 shared/errors.ts 保持一致。 */
const UPSTREAM_ERROR_PAGE = 'upstream_error_page';

async function readError(response: Response, signal?: AbortSignal): Promise<ApiError> {
  try {
    const payload = await consumeBody(response, r => r.json(), DEFAULT_REQUEST_TIMEOUT_MS, signal);
    const error = payload?.error ?? payload;
    const params = error?.params ?? undefined;
    return new ApiError(
      error?.message || 'Unknown error',
      error?.code,
      response.status,
      params,
    );
  } catch (error) {
    if (error instanceof SyntaxError) {
      // 非 JSON 错误页（HTML 等）：保留 status 供重连分支使用，给出可读的网关错误。
      return new ApiError(
        'The gateway returned a non-JSON error response.',
        UPSTREAM_ERROR_PAGE,
        response.status,
      );
    }
    throw error;
  }
}

/** 传输失败，尚未收到 HTTP 错误响应。 */
export class NetworkError extends Error {}

type BoundBody = {
  controller: AbortController;
  external: AbortSignal | null | undefined;
  abortHandler: (() => void) | undefined;
  timeoutMs: number;
  deadline: number;
};
const boundReads = new WeakMap<Response, BoundBody>();

function isAbortError(error: unknown): boolean {
  return typeof error === 'object' && error !== null && (error as { name?: unknown }).name === 'AbortError';
}

function abortReason(signal?: AbortSignal | null): unknown {
  if (signal?.reason !== undefined) return signal.reason;
  return new DOMException('The request was aborted.', 'AbortError');
}

function cancelBodyQuietly(response: Response) {
  void Promise.resolve(response.body?.cancel?.()).catch(() => {});
}

/**
 * 正文读取阶段继续受控中止：沿用 fetchChecked 记录的总超时截止时间，避免首包 + 正文翻倍；
 * 未绑定超时的响应（如 SSE 返回错误状态）可传兜底超时；读完或失败后释放定时器与外部 abort 监听。
 */
async function consumeBody<T>(
  response: Response,
  read: (response: Response) => Promise<T>,
  fallbackTimeoutMs = 0,
  fallbackSignal?: AbortSignal,
): Promise<T> {
  const bound = boundReads.get(response);
  const external = bound?.external ?? fallbackSignal;
  const timeoutMs = bound ? bound.timeoutMs : fallbackTimeoutMs;
  const remaining = bound ? bound.deadline - Date.now() : fallbackTimeoutMs;
  const cleanupBound = () => {
    if (!bound) return;
    boundReads.delete(response);
    if (bound.external && bound.abortHandler) {
      bound.external.removeEventListener('abort', bound.abortHandler);
    }
  };

  if (external?.aborted) {
    bound?.controller.abort();
    cancelBodyQuietly(response);
    cleanupBound();
    throw abortReason(external);
  }
  if (timeoutMs > 0 && remaining <= 0) {
    bound?.controller.abort();
    cancelBodyQuietly(response);
    cleanupBound();
    throw new NetworkError(`Request timed out after ${timeoutMs} ms.`);
  }

  let bodyTimedOut = false;
  let bodyTimer: ReturnType<typeof setTimeout> | undefined;
  let externalAbortListener: (() => void) | undefined;
  const racers: Promise<T>[] = [read(response)];

  if (timeoutMs > 0) {
    racers.push(new Promise<T>((_resolve, reject) => {
      bodyTimer = setTimeout(() => {
        bodyTimedOut = true;
        bound?.controller.abort();
        cancelBodyQuietly(response);
        reject(new NetworkError(`Request timed out after ${timeoutMs} ms.`));
      }, remaining);
    }));
  }
  if (external) {
    racers.push(new Promise<T>((_resolve, reject) => {
      externalAbortListener = () => {
        bound?.controller.abort();
        cancelBodyQuietly(response);
        reject(abortReason(external));
      };
      external.addEventListener('abort', externalAbortListener, { once: true });
    }));
  }

  try {
    return await (racers.length === 1 ? racers[0] : Promise.race(racers));
  } catch (error) {
    if (bodyTimedOut) throw new NetworkError(`Request timed out after ${timeoutMs} ms.`);
    if (external?.aborted || isAbortError(error)) throw error;
    if (error instanceof SyntaxError || error instanceof NetworkError) throw error;
    throw new NetworkError(error instanceof Error ? error.message : 'Network unavailable');
  } finally {
    if (bodyTimer !== undefined) clearTimeout(bodyTimer);
    if (external && externalAbortListener) external.removeEventListener('abort', externalAbortListener);
    cleanupBound();
  }
}

// 每个页面（包括复制的标签页）独立管理导航。只有选中同一会话的客户端才共享对话。
export function newRequestId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
}
const viewId = newRequestId();

export const DEFAULT_REQUEST_TIMEOUT_MS = 30_000;
export const LONG_REQUEST_TIMEOUT_MS = 120_000;

export async function fetchChecked(
  path: string,
  init?: RequestInit,
  timeoutMs = DEFAULT_REQUEST_TIMEOUT_MS,
): Promise<Response> {
  const headers = new Headers(init?.headers);
  headers.set('X-Syvrio-View', viewId);
  const external = init?.signal;
  const controller = timeoutMs > 0 ? new AbortController() : null;
  const deadline = timeoutMs > 0 ? Date.now() + timeoutMs : 0;
  let timedOut = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let abortHandler: (() => void) | undefined;
  if (controller) {
    if (external?.aborted) controller.abort();
    else if (external) {
      abortHandler = () => controller.abort();
      external.addEventListener('abort', abortHandler, { once: true });
    }
    timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, timeoutMs);
  }
  try {
    const response = await fetch(path, {
      ...init,
      headers,
      ...(controller ? { signal: controller.signal } : {}),
    });
    if (controller) {
      if (timer !== undefined) clearTimeout(timer);
      boundReads.set(response, { controller, external, abortHandler, timeoutMs, deadline });
    }
    return response;
  } catch (error) {
    if (timer !== undefined) clearTimeout(timer);
    if (external && abortHandler) external.removeEventListener('abort', abortHandler);
    if (timedOut) throw new NetworkError(`Request timed out after ${timeoutMs} ms.`);
    throw new NetworkError(error instanceof Error ? error.message : 'Network unavailable');
  }
}

async function jsonRequest<T>(
  path: string,
  init?: RequestInit,
  timeoutMs = DEFAULT_REQUEST_TIMEOUT_MS,
): Promise<T> {
  const response = await fetchChecked(path, init, timeoutMs);
  if (!response.ok) throw await readError(response);
  return (await consumeBody(response, r => r.json())) as T;
}

/** 从 Content-Disposition 响应头提取下载文件名，优先 RFC 5987 filename*。 */
export function parseContentDispositionFilename(header: string | null, fallback: string): string {
  if (!header) return fallback;
  const extended = header.match(/filename\*\s*=\s*(?:UTF-8|utf-8)'[^']*'([^;\r\n]+)/i);
  if (extended) {
    const raw = extended[1].trim().replace(/^"(.*)"$/, '$1');
    try {
      const decoded = decodeURIComponent(raw).split(/[\\/]/).pop()?.trim();
      if (decoded) return decoded;
    } catch {
      // 忽略损坏的百分号编码，继续回退到 filename 或默认名。
    }
  }
  const quoted = header.match(/filename\s*=\s*"((?:[^"\\]|\\.)*)"/i);
  if (quoted) {
    const unescaped = quoted[1].replace(/\\(.)/g, '$1').split(/[\\/]/).pop()?.trim();
    if (unescaped) return unescaped;
  }
  const plain = header.match(/filename\s*=\s*([^;\r\n]+)/i);
  if (plain) {
    const value = plain[1].trim().split(/[\\/]/).pop()?.trim();
    if (value) return value;
  }
  return fallback;
}

async function downloadMarkdown(path: string, fallbackFilename: string): Promise<string> {
  const response = await fetchChecked(path, { cache: 'no-store' }, LONG_REQUEST_TIMEOUT_MS);
  if (!response.ok) throw await readError(response);
  const filename = parseContentDispositionFilename(
    response.headers?.get('Content-Disposition') ?? null,
    fallbackFilename,
  );
  const blob = await consumeBody(response, r => r.blob());
  const url = URL.createObjectURL(blob);
  try {
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    link.style.display = 'none';
    document.body.appendChild(link);
    link.click();
    link.remove();
  } finally {
    URL.revokeObjectURL(url);
  }
  return filename;
}

const jsonHeaders = { 'Content-Type': 'application/json' };

function messagePath(sessionId: string, messageId: string): string {
  return `/api/sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(messageId)}`;
}

export function attachmentUrl(sessionId: string, messageId: string, fileId: string, archived = false, preview = false): string {
  const query = new URLSearchParams();
  if (archived) query.set('archived', 'true');
  if (preview) query.set('preview', 'true');
  return `${messagePath(sessionId, messageId)}/attachments/${encodeURIComponent(fileId)}${query.size ? '?' + query : ''}`;
}

export const api = {
  backgroundStatus: (signal?: AbortSignal) =>
    jsonRequest<BackgroundStatus>('/api/background/status', { signal, cache: 'no-store' }),
  updateBackgroundSchedule: (
    task: 'dream' | 'maintenance' | 'distillation',
    body: { enabled?: boolean; interval_hours?: number; next_at?: number },
  ) =>
    jsonRequest<BackgroundStatus>(`/api/background/${task}/schedule`, {
      method: 'PUT',
      headers: jsonHeaders,
      body: JSON.stringify(body),
    }),
  retryDistillation: () =>
    jsonRequest<DistillationStatus>('/api/background/distillation/retry', { method: 'POST' }),
  maintenance: (after: number, signal: AbortSignal) =>
    jsonRequest<MaintenancePage>(`/api/maintenance?after=${after}`, { signal, cache: 'no-store' }),
  runMaintenance: () => jsonRequest<MaintenanceJob>('/api/maintenance/run', { method: 'POST' }),
  reviewMaintenance: (id: number, decision: MaintenanceDecision) =>
    jsonRequest<{state: string}>(`/api/maintenance/${id}/review`, { method: 'POST', headers: jsonHeaders,
      body: JSON.stringify({ ...decision, confirmed: true }) }),
  memories: (topic: string, q: string, after: string, signal: AbortSignal, limit = 25) =>
    jsonRequest<MemoryPage>(
      '/api/memories?' + new URLSearchParams({ topic, q, after, limit: String(limit) }),
      { signal, cache: 'no-store' },
    ),
  sessionMemories: (sessionId: string, includeTopics = false, signal?: AbortSignal) => {
    const params = new URLSearchParams({ session_id: sessionId });
    if (includeTopics) params.set('include_topics', 'true');
    return jsonRequest<SessionMemoryChangesResponse>(
      `/api/memories/session?${params}`,
      { signal, cache: 'no-store' },
    );
  },
  memory: (id: string, signal: AbortSignal) =>
    jsonRequest<MemoryRow>(`/api/memories/${encodeURIComponent(id)}`, { signal, cache: 'no-store' }),
  memoryDetail: (id: string, signal: AbortSignal) =>
    jsonRequest<MemoryDetail>(`/api/memories/${encodeURIComponent(id)}/detail`, { signal, cache: 'no-store' }),
  /** 上下文按补丁合并：只提交改动过的键，清空的值以 null 显式清除。 */
  editMemoryContext: (id: string, context: MemoryContext, expectedRevision: number) =>
    jsonRequest<{ id: string; revision: number; context: MemoryContext | null }>(
      `/api/memories/${encodeURIComponent(id)}/context`,
      {
        method: 'PUT',
        headers: jsonHeaders,
        body: JSON.stringify({ context, expected_revision: expectedRevision, confirmed: true }),
      },
    ),
  deprecateMemory: (id: string, expectedRevision: number) =>
    jsonRequest<{ id: string; revision: number; status: string }>(
      `/api/memories/${encodeURIComponent(id)}/deprecate`,
      {
        method: 'POST',
        headers: jsonHeaders,
        body: JSON.stringify({ expected_revision: expectedRevision, confirmed: true }),
      },
    ),
  /** 语义检索：q 不能为空白，topic 为空表示跨全部主题。 */
  searchMemories: (q: string, topic: string, signal: AbortSignal, limit = 20) =>
    jsonRequest<MemorySearchResponse>(
      '/api/memories/search?' + new URLSearchParams({ q, topic, limit: String(limit) }),
      { signal, cache: 'no-store' },
    ),
  addMemory: (topic: string, text: string, requestId: string) =>
    jsonRequest<{ id: string }>('/api/memories', { method: 'POST', headers: jsonHeaders,
      body: JSON.stringify({ topic, text, request_id: requestId, confirmed: true }) }),
  editMemory: (id: string, text: string, expectedRevision: number, topic?: string) =>
    jsonRequest<{ id: string; revision?: number; topic?: string }>(`/api/memories/${encodeURIComponent(id)}`, {
      method: 'PUT',
      headers: jsonHeaders,
      body: JSON.stringify({
        text,
        expected_revision: expectedRevision,
        ...(topic !== undefined ? { topic } : {}),
        confirmed: true,
      }),
    }),
  topics: (signal?: AbortSignal) =>
    jsonRequest<TopicsResponse>('/api/topics', { signal, cache: 'no-store' }),
  updateTopic: (topic: string, title: string, description: string, category: string) =>
    jsonRequest<{ topic: string; title: string; description?: string; entries: number; updated: string }>('/api/topics', {
      method: 'PUT',
      headers: jsonHeaders,
      body: JSON.stringify({ topic, title, description, category, confirmed: true }),
    }),
  mergeTopic: (source: string, target: string) =>
    jsonRequest<{ source: string; target: string; moved: number }>('/api/topics/merge', {
      method: 'POST',
      headers: jsonHeaders,
      body: JSON.stringify({ source, target, confirmed: true }),
    }),
  soul: (signal: AbortSignal) =>
    jsonRequest<SoulDocument>('/api/soul', { signal, cache: 'no-store' }),
  saveSoul: (text: string) =>
    jsonRequest<SoulDocument>('/api/soul', { method: 'PUT', headers: jsonHeaders,
      body: JSON.stringify({ text, confirmed: true }) }),
  documentCounts: (signal?: AbortSignal) =>
    jsonRequest<DocumentCounts>('/api/documents/counts', { signal, cache: 'no-store' }),
  exportDocumentsMarkdown: (scope: 'all' | 'memories' | 'profile', topic = ''): Promise<string> => {
    const fallback = scope === 'profile'
      ? 'profile.md'
      : scope === 'memories'
        ? (topic ? `${topic.replace(/[\\/]+/g, '-')}.md` : 'memories.md')
        : 'documents.md';
    const query = new URLSearchParams({ scope, topic });
    return downloadMarkdown(`/api/documents/export.md?${query}`, fallback);
  },
  inboxCounts: (signal?: AbortSignal) =>
    jsonRequest<InboxCounts>('/api/inbox/counts', { signal, cache: 'no-store' }),
  pendingPage: (q: string, after: number, limit: number, signal?: AbortSignal, topic = '') =>
    jsonRequest<PendingPageResponse>(
      '/api/pending?' + new URLSearchParams({ q, after: String(after), limit: String(limit), topic }),
      { signal, cache: 'no-store' },
    ),
  resolvePending: (id: string, action: 'approve' | 'reject' | 'edit', text?: string) =>
    jsonRequest<{ status: string; id: string; pending_count: number }>(
      `/api/pending/${encodeURIComponent(id)}/resolve`,
      { method: 'POST', headers: jsonHeaders, body: JSON.stringify({ action, text, confirmed: true }) },
    ),
  inferencesPage: (
    status: string, q: string, after: string, limit: number, signal?: AbortSignal, topic = '',
  ) =>
    jsonRequest<InferencePageResponse>(
      '/api/inferences?' + new URLSearchParams({ status, q, after, limit: String(limit), topic }),
      { signal, cache: 'no-store' },
    ),
  resolveInference: (id: string, action: 'approve' | 'reject' | 'edit', text?: string) =>
    jsonRequest<{ status: string; id: string; status_after: string }>(
      `/api/inferences/${encodeURIComponent(id)}/resolve`,
      { method: 'POST', headers: jsonHeaders, body: JSON.stringify({ action, text, confirmed: true }) },
    ),
  inferenceSources: (id: string, signal: AbortSignal) =>
    jsonRequest<{ sources: InferenceSource[] }>(`/api/inferences/${encodeURIComponent(id)}/sources`, { signal, cache: 'no-store' }),
  searchChats: (q: string, signal: AbortSignal) =>
    jsonRequest<{ results: ChatSearchHit[] }>('/api/sessions/search?' + new URLSearchParams({ q }), { signal, cache: 'no-store' }),
  messageContext: (sessionId: string, messageId: string, signal?: AbortSignal, includeArchived = false) =>
    jsonRequest<MessageContextResponse>(
      `/api/sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(messageId)}/context${includeArchived ? '?include_archived=true' : ''}`,
      { signal, cache: 'no-store' },
    ),
  toolResult: (sessionId: string, recordId: string, archived: boolean, signal: AbortSignal) =>
    jsonRequest<{ content: string }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/tools/${encodeURIComponent(recordId)}${archived ? '?archived=true' : ''}`,
      { signal, cache: 'no-store' },
    ),
  pendingEvidence: (id: string, signal: AbortSignal) =>
    jsonRequest<PendingEvidence>(`/api/pending/${encodeURIComponent(id)}/evidence`, { signal, cache: 'no-store' }),
  searchModels: (query: string, refresh: boolean, signal: AbortSignal, includeAll = false, modelType: ModelType | '' = '') => {
    const params = new URLSearchParams({ q: query });
    if (refresh) params.set('refresh', 'true');
    if (includeAll) params.set('include_all', 'true');
    if (modelType) params.set('model_type', modelType);
    return jsonRequest<ModelSearchResponse>('/api/settings/models?' + params, { signal, cache: 'no-store' });
  },
  editDraft: (sessionId: string, messageId: string) =>
    jsonRequest<MessageDraft>(messagePath(sessionId, messageId) + '/draft'),
  async readUpload(sessionId: string, item: MessageDraft['attachments'][number]): Promise<File> {
    const response = await fetchChecked(attachmentUrl(sessionId, item.message_id, item.id));
    if (!response.ok) throw new Error(`${item.name}: ${(await readError(response)).message}`);
    return new File([await consumeBody(response, r => r.blob())], item.name, { type: item.media_type });
  },
  disconnect: () => fetchChecked('/api/view/disconnect', { method: 'POST', keepalive: true }),
  health: () => jsonRequest<HealthResponse>('/api/health'),
  checkUpdate: (signal?: AbortSignal) => jsonRequest<UpdateCheck>('/api/update', { cache: 'no-store', signal }),
  updateStatus: (signal: AbortSignal) =>
    jsonRequest<UpdateStatus>('/api/update/status', { cache: 'no-store', signal }, LONG_REQUEST_TIMEOUT_MS),
  installUpdate: (version: string) => jsonRequest<UpdateStatus>('/api/update', {
    method: 'POST', headers: jsonHeaders, body: JSON.stringify({ version, confirmed: true }),
  }, LONG_REQUEST_TIMEOUT_MS),

  contextUsage: (sessionId: string | null, signal: AbortSignal) =>
    jsonRequest<ContextUsage>(
      '/api/context-usage' + (sessionId === null ? '' : '?' + new URLSearchParams({ session_id: sessionId })),
      { signal, cache: 'no-store' },
    ),

  llmUsage: (range: LlmUsageRange, signal?: AbortSignal) =>
    jsonRequest<LlmUsageResponse>(
      '/api/usage/llm?' + new URLSearchParams({ range }),
      { signal, cache: 'no-store' },
    ),

  listSessions: (offset = 0, limit = 100) => jsonRequest<SessionListResponse>(
    '/api/sessions?' + new URLSearchParams({ limit: String(limit), ...(offset ? { offset: String(offset) } : {}) }),
  ),
  renameSession: async (id: string, title: string) => {
    const response = await fetchChecked(`/api/sessions/${encodeURIComponent(id)}/title`, {
      method: 'PUT', headers: jsonHeaders, body: JSON.stringify({ title }),
    });
    if (!response.ok) throw await readError(response);
  },
  listArchive: (offset = 0) => jsonRequest<SessionListResponse>('/api/sessions?archived=true&limit=500' + (offset ? `&offset=${offset}` : '')),
  archiveSession: (id: string) => jsonRequest(`/api/sessions/${encodeURIComponent(id)}/archive`, { method: 'POST' }),
  restoreSession: (id: string) => jsonRequest(`/api/sessions/${encodeURIComponent(id)}/restore`, { method: 'POST' }),
  pinSession: (id: string) => jsonRequest(`/api/sessions/${encodeURIComponent(id)}/pin`, { method: 'POST' }),
  unpinSession: (id: string) => jsonRequest(`/api/sessions/${encodeURIComponent(id)}/unpin`, { method: 'POST' }),
  earlierHistory: (id: string, before: number, archived: boolean, signal: AbortSignal) =>
    jsonRequest<HistoryResponse>(
      `/api/sessions/${encodeURIComponent(id)}?before_seq=${before}${archived ? '&archived=true' : ''}`,
      { signal, cache: 'no-store' },
    ),
  archivedHistory: (id: string) => jsonRequest<HistoryResponse>(`/api/sessions/${encodeURIComponent(id)}?archived=true`),
  exportSessionMarkdown: (sessionId: string, archived = false): Promise<string> =>
    downloadMarkdown(
      `/api/sessions/${encodeURIComponent(sessionId)}/export.md?archived=${archived ? 'true' : 'false'}`,
      `session-${sessionId}.md`,
    ),

  createSession: () =>
    jsonRequest<CreateSessionResponse>('/api/sessions', { method: 'POST', headers: jsonHeaders }),

  switchSession: (sessionId: string, knownVersion?: string) => {
    const params = new URLSearchParams({ include_history: 'true' });
    if (knownVersion) params.set('known_version', knownVersion);
    return jsonRequest<SwitchSessionResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/switch?${params}`, {
      method: 'POST', headers: jsonHeaders,
    }, LONG_REQUEST_TIMEOUT_MS);
  },

  deletionPreview: (sessionId: string) =>
    jsonRequest<SessionDeletionPreview>(`/api/sessions/${encodeURIComponent(sessionId)}/deletion-preview`, { cache: 'no-store' }),
  deleteSession: (sessionId: string, revision: string) =>
    jsonRequest<DeleteSessionResponse>(
      `/api/sessions/${encodeURIComponent(sessionId)}?permanent=true&confirmed=true`
        + (revision ? '&pending_revision=' + encodeURIComponent(revision) : ''),
      { method: 'DELETE', headers: jsonHeaders },
    ),

  async history(sessionId: string): Promise<HistoryResponse> {
    const response = await fetchChecked(`/api/sessions/${encodeURIComponent(sessionId)}?include_version=true`, { cache: 'no-store' });
    if (!response.ok) throw await readError(response);
    const data: HistoryResponse = await consumeBody(response, r => r.json());
    const version = response.headers?.get('X-Syvrio-History-Version');
    return version ? { ...data, history_version: version } : data;
  },

  readTurnAttempt: (
    sessionId: string,
    turnRoot: string,
    attemptId: string,
    archived = false,
    signal?: AbortSignal,
  ) =>
    jsonRequest<TurnAttemptResponse>(
      `/api/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnRoot)}/attempts/${encodeURIComponent(attemptId)}${archived ? '?archived=true' : ''}`,
      { signal, cache: 'no-store' },
    ),

  selectTurnAttempt: async (
    sessionId: string,
    turnRoot: string,
    attemptId: string,
  ): Promise<TurnAttemptResponse> => {
    const response = await fetchChecked(
      `/api/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnRoot)}/attempt`,
      {
        method: 'POST',
        headers: jsonHeaders,
        body: JSON.stringify({ attempt_id: attemptId }),
      },
    );
    if (!response.ok) throw await readError(response);
    const data: TurnAttemptResponse = await consumeBody(response, r => r.json());
    const version = response.headers?.get('X-Syvrio-History-Version');
    return !data.history_version && version ? { ...data, history_version: version } : data;
  },

  insertMessage: async (turnId: number, sessionId: string | null, message: string): Promise<'inserted' | 'queued'> => {
    const response = await fetchChecked('/api/chat/insert', {
      method: 'POST',
      headers: jsonHeaders,
      body: JSON.stringify({ turn_id: turnId, session_id: sessionId, message }),
    }, LONG_REQUEST_TIMEOUT_MS);
    if (!response.ok) throw await readError(response);
    return response.status === 202 ? 'queued' : 'inserted';
  },

  cancelTurn: (turnId: number) =>
    jsonRequest<CancelResponse>('/api/chat/cancel', {
      method: 'POST',
      headers: jsonHeaders,
      body: JSON.stringify({ turn_id: turnId }),
    }),

  providers: (signal?: AbortSignal) => jsonRequest<ProviderListResponse>('/api/settings/providers', { signal }),

  providerAction: (provider: string, body: ProviderActionRequest) =>
    jsonRequest<ActionResponse>(`/api/settings/providers/${encodeURIComponent(provider)}`, {
      method: 'POST',
      headers: jsonHeaders,
      body: JSON.stringify(body),
    }),

  // 网页端快捷键覆盖项保存在 Vault settings；空对象表示全部使用默认键位。
  shortcutSettings: (signal?: AbortSignal) =>
    jsonRequest<ShortcutSettingsResponse>('/api/settings/shortcuts', { signal, cache: 'no-store' }),
  updateShortcutSettings: (overrides: ShortcutOverrides) =>
    jsonRequest<ShortcutSettingsResponse>('/api/settings/shortcuts', {
      method: 'PUT', headers: jsonHeaders, body: JSON.stringify({ overrides }),
    }),

  // 联网搜索设置：只在进入面板时读取一次，额度刷新必须由用户显式触发。
  searchSettings: (signal?: AbortSignal) =>
    jsonRequest<SearchSettings>('/api/search/settings', { signal, cache: 'no-store' }),
  updateSearchRouting: (body: SearchRoutingRequest) =>
    jsonRequest<SearchSettingsUpdate>('/api/search/routing', {
      method: 'PATCH', headers: jsonHeaders, body: JSON.stringify(body),
    }),
  resetSearchRouting: () =>
    jsonRequest<SearchSettingsUpdate>('/api/search/routing/reset', { method: 'POST', headers: jsonHeaders }),
  setSearchProviderKey: (id: string, apiKey: string) =>
    jsonRequest<SearchSettingsUpdate>(`/api/search/providers/${encodeURIComponent(id)}/key`, {
      method: 'PUT', headers: jsonHeaders, body: JSON.stringify({ api_key: apiKey }),
    }),
  deleteSearchProviderKey: (id: string) =>
    jsonRequest<SearchSettingsUpdate>(`/api/search/providers/${encodeURIComponent(id)}/key`, {
      method: 'DELETE', headers: jsonHeaders,
    }),
  refreshSearchQuota: (id: string) =>
    jsonRequest<SearchQuotaResponse>(`/api/search/providers/${encodeURIComponent(id)}/quota/refresh`, {
      method: 'POST', headers: jsonHeaders,
    }),
  resumeSearchProvider: (id: string) =>
    jsonRequest<SearchSettingsUpdate>(`/api/search/providers/${encodeURIComponent(id)}/resume`, {
      method: 'POST', headers: jsonHeaders,
    }),

  // ngrok 远程访问：配置读写与实时测速/热切。
  remoteSettings: (signal?: AbortSignal) =>
    jsonRequest<RemoteSettingsResponse>('/api/settings/remote', { signal, cache: 'no-store' }),
  updateRemoteSettings: (body: { auto_route?: boolean; preferred_route?: NgrokRouteKey }) =>
    jsonRequest<RemoteSettingsResponse>('/api/settings/remote', {
      method: 'PUT', headers: jsonHeaders, body: JSON.stringify(body),
    }, LONG_REQUEST_TIMEOUT_MS),
  probeRemoteRoutes: (switchRoute = false) =>
    jsonRequest<RemoteSettingsResponse>('/api/settings/remote/probe', {
      method: 'POST', headers: jsonHeaders, body: JSON.stringify({ switch: switchRoute }),
    }, LONG_REQUEST_TIMEOUT_MS),

  commands: () => jsonRequest<CommandCatalogResponse>('/api/commands'),

  runCommand: (body: CommandRequest) =>
    jsonRequest<CommandResponse>('/api/commands', {
      method: 'POST',
      headers: jsonHeaders,
      body: JSON.stringify(body),
    }, LONG_REQUEST_TIMEOUT_MS),
};

export interface MergedTurnReceipt {
  turn_id: number;
  text: string;
  message_id?: string | null;
  submission_id?: string;
  has_attachments?: boolean;
}
export interface TurnReceipt {
  turn_id: number;
  submission_id?: string;
  status?: string;
  history_only?: boolean;
  session_id: string;
  text: string;
  message_id?: string | null;
  retry_turn_root?: string | null;
  has_attachments?: boolean;
  merged?: MergedTurnReceipt[];
}
export interface BatchTurnReceipt {
  status: 'started' | 'queued' | 'history_only';
  session_id: string | null;
  active: TurnReceipt | null;
  receipts: TurnReceipt[];
}
export interface QueueState {
  archived_session_id?: string;
  replying_session_ids?: string[];
  session_id: string | null;
  active: TurnReceipt | null;
  waiting: TurnReceipt[];
  paused: boolean;
  revision: number;
}

export async function submitChat(body: ChatRequest, files: readonly File[] = [], replace?: string, editId?: string): Promise<TurnReceipt> {
  const form = files.length ? new FormData() : null;
  if (form) {
    form.append('message', body.message);
    if (body.session_id) form.append('session_id', body.session_id);
    if (body.submission_id) form.append('submission_id', body.submission_id);
    for (const file of files) form.append('files', file);
  }
  const path = form ? '/api/chat/attachments' : '/api/chat';
  const query = new URLSearchParams({ receipt: '1' });
  if (replace) query.set('replace', replace);
  const response = await fetchChecked(path + '?' + query, {
    method: 'POST', headers: { ...(form ? {} : jsonHeaders), ...(editId ? { 'X-Syvrio-Edit': editId } : {}) },
    body: form ?? JSON.stringify(body),
  }, form || replace || editId ? LONG_REQUEST_TIMEOUT_MS : DEFAULT_REQUEST_TIMEOUT_MS);
  if (!response.ok) throw await readError(response);
  try {
    return await consumeBody(response, r => r.json());
  } catch {
    throw new NetworkError('The delivery receipt was interrupted.');
  }
}

export async function retryTurn(sessionId: string, messageId: string): Promise<TurnReceipt> {
  const response = await fetchChecked('/api/chat/retry?receipt=1', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ session_id: sessionId, message_id: messageId }),
  }, DEFAULT_REQUEST_TIMEOUT_MS);
  if (!response.ok) throw await readError(response);
  try {
    return await consumeBody(response, r => r.json());
  } catch {
    throw new NetworkError('The delivery receipt was interrupted.');
  }
}

export async function submitChatBatch(
  sessionId: string | null,
  items: readonly { message: string; submission_id: string; files?: readonly File[] }[],
): Promise<BatchTurnReceipt> {
  const hasFiles = items.some(item => (item.files?.length ?? 0) > 0);
  const payload = {
    session_id: sessionId,
    items: items.map(item => ({
      message: item.message,
      submission_id: item.submission_id,
      file_count: item.files?.length ?? 0,
    })),
  };
  let body: FormData | string;
  let headers: Record<string, string> | undefined;
  if (hasFiles) {
    const form = new FormData();
    form.append('payload', JSON.stringify(payload));
    for (const item of items) {
      for (const file of item.files ?? []) form.append('files', file);
    }
    body = form;
  } else {
    headers = jsonHeaders;
    body = JSON.stringify(payload);
  }
  const response = await fetchChecked(
    '/api/chat/batch', { method: 'POST', headers, body },
    hasFiles ? LONG_REQUEST_TIMEOUT_MS : DEFAULT_REQUEST_TIMEOUT_MS,
  );
  if (!response.ok) throw await readError(response);
  try {
    return await consumeBody(response, r => r.json());
  } catch {
    throw new NetworkError('The delivery receipt was interrupted.');
  }
}

export const queueState = () => jsonRequest<QueueState>('/api/chat/queue', { cache: 'no-store' });
export async function updateQueuedTurn(id: number, message: string): Promise<TurnReceipt> {
  return jsonRequest<TurnReceipt>(`/api/chat/queue/${id}`, {
    method: 'PATCH',
    headers: jsonHeaders,
    body: JSON.stringify({ message }),
  });
}
export async function promoteQueuedTurn(id: number): Promise<'inserted' | 'queued'> {
  const response = await fetchChecked(
    `/api/chat/queue/${id}/insert`, { method: 'POST' }, LONG_REQUEST_TIMEOUT_MS,
  );
  if (!response.ok) throw await readError(response);
  return response.status === 202 ? 'queued' : 'inserted';
}
export async function resumeQueuedTurns(): Promise<QueueState> {
  return jsonRequest<QueueState>('/api/chat/queue/resume', { method: 'POST' });
}
export async function removeQueuedTurn(id: number) {
  const response = await fetchChecked(`/api/chat/queue/${id}`, { method: 'DELETE' });
  if (!response.ok) throw await readError(response);
}

/** 服务端每 15s 发送一次保活帧，超过该时长没有收到任何字节即判定连接失联。 */
export const STREAM_IDLE_TIMEOUT_MS = 45_000;

export async function replayTurn(
  turn: number,
  after: number,
  onEvent: (event: StreamEvent) => void,
  signal?: AbortSignal,
  idleTimeoutMs = STREAM_IDLE_TIMEOUT_MS,
) {
  // SSE 由 consumeStream 的空闲读超时负责，普通请求超时不得提前取消流。
  const response = await fetchChecked(
    `/api/chat/turns/${turn}?after=${after}`, { signal }, 0,
  );
  return consumeStream(response, onEvent, idleTimeoutMs, signal);
}

/** 按空行解析 SSE 帧，增量解码跨分块的 UTF-8 字符。 */
async function consumeStream(
  response: Response,
  onEvent: (event: StreamEvent) => void,
  idleTimeoutMs = STREAM_IDLE_TIMEOUT_MS,
  signal?: AbortSignal,
) {
  if (!response.ok) throw await readError(response, signal);
  if (!response.body) throw new Error('Streaming is unavailable in this browser.');

  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  let idleTimer: ReturnType<typeof setTimeout> | undefined;
  let abortHandler: (() => void) | undefined;
  const clearIdleTimer = () => {
    if (idleTimer !== undefined) {
      clearTimeout(idleTimer);
      idleTimer = undefined;
    }
  };
  const consume = (frame: string) => {
    const data = frame
      .split('\n')
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trimStart())
      .join('\n');
    if (!data) return; // 注释帧或保活帧。
    try {
      onEvent(JSON.parse(data) as StreamEvent);
    } catch {
      // 忽略损坏的事件帧，终止事件仍正常关闭回合。
    }
  };
  const readChunk = () => new Promise<Awaited<ReturnType<typeof reader.read>>>((resolve, reject) => {
    let settled = false;
    const settle = (fn: () => void) => {
      if (settled) return;
      settled = true;
      clearIdleTimer();
      if (signal && abortHandler) signal.removeEventListener('abort', abortHandler);
      abortHandler = undefined;
      fn();
    };
    const cancelAndReject = (error: Error) => {
      settle(() => {
        void reader.cancel().catch(() => {}).finally(() => reject(error));
      });
    };
    if (signal?.aborted) {
      cancelAndReject(new DOMException('The stream was aborted.', 'AbortError'));
      return;
    }
    abortHandler = () => {
      cancelAndReject(new DOMException('The stream was aborted.', 'AbortError'));
    };
    signal?.addEventListener('abort', abortHandler, { once: true });
    idleTimer = setTimeout(() => {
      idleTimer = undefined;
      cancelAndReject(new Error('Stream timed out while waiting for data.'));
    }, idleTimeoutMs);
    reader.read().then(
      (result) => settle(() => resolve(result)),
      (error) => settle(() => reject(error)),
    );
  });
  try {
    for (;;) {
      const { done, value } = await readChunk();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let boundary = buffer.indexOf('\n\n');
      while (boundary >= 0) {
        consume(buffer.slice(0, boundary));
        buffer = buffer.slice(boundary + 2);
        boundary = buffer.indexOf('\n\n');
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) consume(buffer);
  } finally {
    clearIdleTimer();
    if (signal && abortHandler) signal.removeEventListener('abort', abortHandler);
    abortHandler = undefined;
    reader.releaseLock();
  }
}
