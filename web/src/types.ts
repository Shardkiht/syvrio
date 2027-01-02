/** 与 src/syvrio/backend/api/http/models.py 的协议结构保持一致。 */

export interface MaintenanceJob {
  state: 'idle' | 'queued' | 'failed' | 'completed';
  enabled?: boolean;
  interval_hours?: number;
  cursor: number;
  start_cursor?: number;
  through?: number;
  evidence_commit?: number;
  started_at?: number | null;
  completed_at?: number | null;
  next_at?: number | null;
  failures?: number;
  checked?: number;
  suggestions_found?: number;
  pending_count?: number;
  error?: string;
}
export interface DistillationStatus {
  state: 'idle' | 'queued' | 'running' | 'failed';
  enabled?: boolean;
  queued: number;
  failed: number;
  max_failures: number;
  next_retry_at: number | null;
  error: string | null;
}
export interface DreamJobStatus {
  state: 'idle' | 'queued' | 'running' | 'paused' | 'failed' | 'completed' | 'cancelled';
  pause_reason?: string | null;
  can_run: boolean;
  enabled: boolean;
  interval_hours?: number;
  next_at?: number | null;
  phase?: string | null;
  batch?: number;
  requests?: number;
  remaining_requests?: number;
  proposed?: number;
  phase_done?: number;
  phase_total?: number;
  items_done?: number;
  items_total?: number;
  retry_at?: number | null;
  error?: string | null;
  failures?: number;
  updated_at?: string | null;
}
export interface BackgroundStatus {
  dream: DreamJobStatus;
  maintenance: MaintenanceJob;
  distillation: DistillationStatus;
}
export interface MaintenanceFact {
  id: string; revision: number; text: string; topic: string; recorded_at: string;
  context: Record<string, unknown>; session_id: string | null; message_id: string | null;
  source: string | null; source_at: string | null; source_archived: boolean;
}
export interface MaintenanceSuggestion {
  id: number; kind: 'conflict' | 'duplicate'; reason: string; facts: [MaintenanceFact, MaintenanceFact];
}
export interface MaintenancePage { job: MaintenanceJob; items: MaintenanceSuggestion[]; next: number | null; total?: number }
export interface MaintenanceDecision {
  action: 'ignore' | 'deprecate' | 'transition'; selected_id?: string; previous_end?: string; current_start?: string;
}

export type EventType =
  | 'start'
  | 'message_saved'
  | 'message_inserted'
  | 'reasoning_delta'
  | 'reasoning_end'
  | 'content_delta'
  | 'tool_start'
  | 'tool_end'
  | 'event'
  | 'progress'
  | 'compaction'
  | 'done'
  | 'cancelled'
  | 'failed';

export interface StreamEvent {
  seq: number;
  type: EventType;
  turn_id?: number | null;
  session_id?: string | null;
  message_id?: string;
  submission_id?: string;
  attachments?: HistoryItem['attachments'] | null;
  text?: string;
  content?: string | null;
  name?: string | null;
  seconds?: number | null;
  phase?: number | null;
  steps?: number | null;
  estimated_tokens?: number | null;
  message?: string | null;
  code?: string | null;
  params?: Record<string, string | number> | null;
  interrupted?: boolean;
  /** 工具调用结果为 false 表示失败，null 表示结果未知。 */
  ok?: boolean | null;
}

export interface AttachmentPolicy {
  extensions: string[];
  max_files: number;
  max_file_bytes: number;
  max_batch_bytes: number;
  max_name_length: number;
}

export interface HealthResponse {
  attachment_policy: AttachmentPolicy;
  status: string;
  version: string;
  provider: string;
  model: string;
  thinking_effort?: string;
  thinking_options?: string[];
  busy: boolean;
  active_turn_id: number | null;
  static_ready: boolean;
  pending_count?: number;
  dream_state?: string;
  maintenance_state?: string;
  distillation_state?: string;
  backup_state?: string;
  backup_error?: string;
}

export type CompactionPhase = 'running' | 'done' | 'failed';

export interface ContextUsage {
  session_id: string | null;
  used: number;
  limit: number;
  compact_threshold: number;
  compaction_trigger_tokens?: number;
}

export type LlmUsageRange = 'today' | 'month' | 'all';

/** LLM 调用的 token 用量小计。 */
export interface LlmUsageTotals {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  /** 模型请求次数。 */
  requests: number;
}

export interface LlmProviderUsage extends LlmUsageTotals {
  provider: string;
}

export interface LlmModelUsage extends LlmUsageTotals {
  provider: string;
  model: string;
}

export interface LlmSourceUsage extends LlmUsageTotals {
  source: string;
}

/** GET /api/usage/llm：本机记录的 LLM token 用量统计。 */
export interface LlmUsageResponse {
  range: LlmUsageRange;
  total: LlmUsageTotals;
  by_provider: LlmProviderUsage[];
  by_model: LlmModelUsage[];
  by_source: LlmSourceUsage[];
}

export interface SessionInfo {
  id: string;
  title: string;
  title_pending?: boolean;
  messages: number;
  started_at: string;
  updated_at: string;
  last_message_at?: string;
  pinned_at?: string;
  current: boolean;
}

export interface SessionListResponse {
  items: SessionInfo[];
  has_more?: boolean;
}

export interface DeleteSessionResponse {
  session_id: string;
  deleted: boolean;
}

export interface SessionDeletionPreview {
  pending: Array<{ id: string; text: string }>;
  revision: string;
}

export interface ProviderInfo {
  can_remove_key: boolean;
  key: string;
  label: string;
  configured: boolean;
  current: boolean;
  endpoint: string;
  default_endpoint?: string;
}

export interface ProviderListResponse {
  items: ProviderInfo[];
}

export type ModelType = 'chat' | 'multimodal' | 'embedding' | 'rerank' | 'audio' | 'visual' | 'other' | 'unknown';

export interface ModelSearchResponse {
  items: Array<{
    provider: string;
    provider_label?: string;
    model: string;
    label: string;
    current: boolean;
    recent?: boolean;
  }>;
  unavailable_providers: string[];
}

export type ProviderAction = 'set_key' | 'update_key' | 'set_endpoint' | 'reset_endpoint' | 'remove_key';

export interface ProviderActionRequest {
  action: ProviderAction;
  api_key?: string;
  endpoint?: string;
  confirmed?: boolean;
}

export interface ActionResponse {
  ok: boolean;
  message: string;
  refresh_health: boolean;
  code?: string;
  params?: Record<string, string>;
}

export interface SearchQuota {
  provider: string;
  limit: number | null;
  remaining: number | null;
  /** Unix 秒。 */
  reset_at: number | null;
  window: string;
  /** upstream：官方额度接口；headers：正常请求响应头的被动采集。 */
  source: string;
  /** 快照时间，Unix 秒。 */
  at: number;
  /** 数值单位：空串为计数（次）；usd_cents 为美分金额。 */
  unit?: string;
}

export interface SearchUsage {
  /** 形如 2026-12，按后端所在机器的本地时区。 */
  month: string;
  search: number;
  fetch: number;
}

export type SearchProviderKind = 'local' | 'self_hosted' | 'cloud';
export type SearchAuthMode = 'key' | 'anonymous' | 'local';

export interface SearchProviderInfo {
  id: string;
  label: string;
  kind: SearchProviderKind;
  search: boolean;
  fetch: boolean;
  /** 当前不能抓取的原因；可抓取时为空串。 */
  fetch_reason: '' | 'unsupported' | 'mcp_transport';
  credential_name: string;
  key_required: boolean;
  /** 后端只报告是否已配置，永不返回 Key 本身。 */
  has_key: boolean;
  auth_mode: SearchAuthMode;
  paused: boolean;
  pause_reason: string;
  /** Unix 秒；null 表示无限期暂停，直到手动恢复。 */
  resume_at: number | null;
  /** 是否存在官方额度接口；为 false 时刷新不会访问上游。 */
  quota_supported: boolean;
  quota: SearchQuota | null;
  usage: SearchUsage;
  /** 本地与自托管供应商是否已具备运行条件；云端供应商恒为 true。 */
  configured: boolean;
  /** 未就绪的原因；已就绪时为空串。 */
  unconfigured: '' | 'instance_url' | 'daemon';
}

export interface SearchSettings {
  enabled: boolean;
  transport: string;
  search_providers: string[];
  fetch_providers: string[];
  providers: SearchProviderInfo[];
}

export interface SearchSettingsUpdate extends SearchSettings {
  /** 服务端是否已在后台探活或启动本地 daemon；仅作提示。 */
  warm_daemon: boolean;
}

export interface SearchRoutingRequest {
  enabled: boolean;
  search_providers: string[];
  fetch_providers: string[];
}

export interface SearchQuotaResponse {
  supported: boolean;
  quota: SearchQuota | null;
  provider: SearchProviderInfo;
}

export interface CreateSessionResponse {
  // 新聊天先打开空视图，发送首条消息前会话 ID 为 null。
  session_id: string | null;
  title: string;
  draft?: boolean;
}

export interface SwitchSessionResponse {
  session_id: string;
  title: string;
  history_version?: string;
  history?: HistoryResponse | null;
}

export interface ToolCallInfo {
  id: string;
  name: string;
}

export interface ReasoningBlock {
  text: string;
  seconds: number | null;
}

export interface HistoryItem {
  attachments?: { id: string; name: string; size: number; media_type: string }[];
  id: string;
  role: 'user' | 'assistant' | 'tool' | 'summary' | 'error';
  content: string;
  at: string;
  reasoning: ReasoningBlock | null;
  tool_calls: ToolCallInfo[];
  tool_name: string | null;
  tool_ok: boolean | null;
  tool_call_id?: string | null;
  tool_content_length?: number | null;
  tool_content_truncated?: boolean;
  interrupted: boolean;
  /** 错误项携带的错误码与参数，供历史错误行做本地化映射。 */
  code?: string | null;
  params?: Record<string, string | number> | null;
  /** 多版本重试元信息。 */
  turn_root?: string;
  attempt_id?: string;
  attempt_index?: number | null;
  attempt_active_index?: number | null;
  attempt_count?: number | null;
  attempt_ids?: string[];
}

export interface TurnAttemptResponse {
  session_id: string;
  turn_root: string;
  attempt_id: string;
  attempt_index: number;
  attempt_active_index: number;
  attempt_count: number;
  attempt_ids: string[];
  items: HistoryItem[];
  history_version?: string;
  queue_revision?: number;
}

export interface MessageDraft {
  text: string;
  attachments: { id: string; message_id: string; name: string; media_type: string }[];
}

export interface HistoryResponse {
  /** 读取完整 HTTP 会话历史时一并返回的修订版本。 */
  history_version?: string;
  session_id: string;
  title: string;
  items: HistoryItem[];
  summary: string | null;
  has_earlier: boolean;
  earlier_cursor?: number | null;
  current: boolean;
}

export interface ChatRequest {
  submission_id?: string;
  message: string;
  session_id: string | null;
}

export interface CancelResponse {
  cancelled: boolean;
  turn_id: number;
  active_turn_id: number | null;
}

export interface CommandInfo {
  name: string;
  usage: string;
  description: string;
  support: 'server' | 'client' | 'unsupported' | string;
  intent: string;
  confirm: boolean;
  note: string;
  shortcut: string;
  subcommands: { name: string; description: string }[];
}

export interface CommandCatalogResponse {
  items: CommandInfo[];
}

export interface CommandRequest {
  line: string;
  expected_message_id?: string;
  pending_text?: string;
  inference_text?: string;
  session_id: string | null;
  confirmed: boolean;
}

export type CommandStatus =
  | 'ok'
  | 'client'
  | 'unsupported'
  | 'unknown'
  | 'busy'
  | 'confirm_required'
  | 'error';

export interface CommandResponse {
  status: CommandStatus;
  command: string;
  intent: string;
  message: string;
  data: Record<string, unknown> | null;
  session_id: string | null;
  refresh_sessions: boolean;
  refresh_history: boolean;
  code?: string;
  params?: Record<string, string>;
}

export interface UpdateStatus {
  state: 'idle' | 'running' | 'completed' | 'failed';
  message: string;
  progress?: { stage: string; message: string; downloaded?: number | null; total?: number | null } | null;
}

export interface UpdateCheck extends UpdateStatus {
  current: string;
  latest: string;
  available: boolean;
  managed: boolean;
}

export interface ChatSearchHit {
  session_id: string;
  title: string;
  message_id: string;
  role: 'title' | 'assistant' | 'user';
  excerpt: string;
}

export interface MessageContextSnippet {
  message_id: string;
  role: string;
  content: string;
  at: string;
}

export interface MessageContextResponse {
  title: string;
  archived?: boolean;
  messages: MessageContextSnippet[];
}

export interface MemoryEmotion {
  event?: string | null;
  recollection?: string | null;
  unspecified?: string | null;
}
/** 事实上下文；日期字符串自身保留 YYYY / YYYY-MM / YYYY-MM-DD 精度。 */
export interface MemoryContext {
  event_time?: string | null;
  valid_from?: string | null;
  valid_to?: string | null;
  location?: string | null;
  emotion?: MemoryEmotion | null;
}
export interface MemorySource {
  session_id: string;
  message_id: string;
}
export interface MemoryRow {
  id: string; text: string; topic: string; revision: number;
  timestamp?: string | null;
  context?: MemoryContext | null;
  supersedes?: string | null;
  source?: MemorySource | null;
}
export interface MemoryPage {
  entries: MemoryRow[]; next: string | null;
}
/** 语义检索命中：与列表行同构，附带检索得分；mode 为当前检索器模式。 */
export interface MemorySearchHit extends MemoryRow {
  score: number;
}
export interface MemorySearchResponse {
  hits: MemorySearchHit[]; mode: string;
}
export interface MemoryVersion {
  commit_id: number; revision: number; topic: string; status: string; text: string;
  timestamp: string; context: MemoryContext | null; supersedes: string | null; changed_at: string;
}
/** supersedes 演进链节点，按旧 -> 新排列；current 标记本次查看的条目。 */
export interface MemoryChainNode {
  id: string; topic: string; status: string; text: string; revision: number;
  timestamp: string; supersedes: string | null; current: boolean;
}
export interface MemoryDetail {
  id: string; topic: string; topic_title: string; text: string; revision: number; status: string;
  timestamp: string; context: MemoryContext | null; supersedes: string | null; source: MemorySource | null;
  versions: MemoryVersion[]; chain: MemoryChainNode[];
}
export interface DocumentCounts {
  confirmed_inferences: number;
  deprecated_inferences: number;
  inferences: number;
}
export interface InboxCounts {
  facts: number;
  inferences: number;
  suggestions: number;
  total: number;
}
export interface PendingPageItem {
  id: string; topic: string; text: string; question?: string; created_at?: string;
}
export interface PendingPageResponse {
  items: PendingPageItem[]; total: number; next: number | null; topics?: string[];
}
export interface InferencePageItem {
  id: string; topic: string; text: string; status: string; created_at?: string; updated_at?: string;
}
export interface InferencePageResponse {
  items: InferencePageItem[]; total: number; next: string | null; topics?: string[];
}
export interface SourceVersion {
  commit: number; text: string; topic: string; status: string; context: Record<string, unknown> | null;
}
export interface InferenceSource {
  id: string; cited_commit: number | null; cited: SourceVersion | null; current: SourceVersion | null;
}

export interface TopicDirectoryItem {
  topic: string; title: string; description?: string; entries: number; updated: string;
}
export interface TopicsResponse { topics: TopicDirectoryItem[]; }

export interface PendingEvidence {
  state: 'found' | 'unrecorded' | 'unavailable';
  source: { title: string; content: string; at: string; archived: boolean } | null;
  related: Array<{ id: string; text: string | null }>;
}

export interface SoulDocument {
  text: string;
  exists: boolean;
  default_text: string;
  tokens: number;
  max_tokens: number;
  truncated: boolean;
}

export type SessionMemoryChangeKind = 'added' | 'updated' | 'transitioned' | 'deprecated';

export interface SessionMemorySnapshot {
  id: string;
  status: string;
  topic: string;
  text: string;
  context?: MemoryContext | null;
  revision?: number;
}

export interface SessionMemoryChange extends MemoryRow {
  topic_title: string;
  status: string;
  changed_at: string;
  change_kind: SessionMemoryChangeKind;
  previous: SessionMemorySnapshot | null;
}

export interface SessionPendingItem {
  id: string;
  topic: string;
  text: string;
  question: string;
  created_at: string;
  context: MemoryContext | null;
  related_ids: string[];
}

export interface SessionTopicOption {
  topic: string;
  title: string;
  description?: string;
  category?: string;
  entries?: number;
  updated?: string;
}

export interface SessionMemoryChangesResponse {
  session_id: string;
  memories: SessionMemoryChange[];
  pending: SessionPendingItem[];
  total: number;
  topics?: SessionTopicOption[];
}

export type NgrokRouteKey = '' | 'ap' | 'jp' | 'au';

export interface NgrokCandidateInfo {
  key: 'ap' | 'jp' | 'au';
  url: string;
}

export interface NgrokCandidateScore {
  key: 'ap' | 'jp' | 'au';
  url: string;
  reachable: boolean;
  p50_ms: number | null;
  p90_ms: number | null;
  effective_ms: number | null;
  failure_rate: number;
  stall_rate: number;
  penalized_until?: string | null;
  error?: string;
}

export interface NgrokHealthSample {
  ok: boolean;
  probes: number;
  failures: number;
  p50_s: number;
  p90_s: number;
  checked_at: string;
}

export interface NgrokAutoRule {
  check_interval_s: number;
  improve_ratio: number;
  improve_min_ms: number;
}

export interface NgrokRouteRuntime {
  state: 'idle' | 'probing' | 'pending_idle' | 'switching' | 'cooldown';
  current_key: NgrokRouteKey;
  current_url: string;
  pending_target_key?: NgrokRouteKey;
  pooling_supported: boolean;
  active_streams: number;
  in_flight: number;
  last_health: NgrokHealthSample | null;
  last_scores_at: string | null;
  last_switch_at: string | null;
  cooldown_remaining_s: number;
  last_error: string;
  /** 此刻「切到最优」能切到的线路，由后端按切换规则判定；空表示不能切。 */
  switch_candidate?: NgrokRouteKey;
  auto_rule?: NgrokAutoRule | null;
}

export interface RemoteProbeOutcome {
  outcome: 'switched' | 'queued' | 'kept' | 'failed';
  target_key: NgrokRouteKey;
  reason: 'drain_timeout' | 'switch_failed' | 'already_best' | 'no_candidate' | 'probe_failed' | '';
  error: string;
}

export interface RemoteSettingsResponse {
  configured: boolean;
  domain: string;
  ngrok_installed?: boolean;
  ngrok_token_configured?: boolean;
  share_active: boolean;
  auto_route: boolean;
  preferred_route: NgrokRouteKey;
  candidates: NgrokCandidateInfo[];
  scores: NgrokCandidateScore[];
  scores_at: string | null;
  runtime: NgrokRouteRuntime | null;
  probe_outcome?: RemoteProbeOutcome;
}
