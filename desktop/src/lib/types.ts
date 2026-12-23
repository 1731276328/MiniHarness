/** Typed mirror of server/schemas.py and src/harness/ Pydantic models. */

export type CompactionStrategyType =
  | 'none'
  | 'sliding_window'
  | 'summarization'
  | 'structured'
  | 'selective_retrieval'

export type MemoryRetrievalStrategy =
  | 'none'
  | 'inject_all'
  | 'top_k_keyword'
  | 'threshold_filter'
  | 'retrieve_and_rerank'

export type SkillRoutingStrategy =
  | 'inject_all'
  | 'keyword'
  | 'vector'
  | 'hybrid'
  | 'hierarchical'

export type SandboxMode = 'auto' | 'docker' | 'macos_sandbox' | 'subprocess'

export type MemoryType = 'working' | 'semantic' | 'episodic' | 'procedural'
export type ConflictStrategy = 'newest_wins' | 'highest_confidence' | 'keep_both_flagged'

export type ToolIdempotency = 'read_only' | 'idempotent_write' | 'non_idempotent'
export type ActionJournalStatus = 'in_flight' | 'committed' | 'reconciled_skipped'
export type ReconcileDecision = 'skip_already_applied' | 'replay' | 'abort'

export interface HarnessOptions {
  context_strategy: CompactionStrategyType
  context_window: number
  preserve_constraints: boolean
  memory_enabled: boolean
  memory_strategy: MemoryRetrievalStrategy
  memory_top_k: number
  skills_enabled: boolean
  skill_strategy: SkillRoutingStrategy
  skill_top_k: number
  sandbox_mode: SandboxMode
  reliable_mode: boolean
  max_steps: number
  max_run_tokens: number | null
}

export interface SettingsResponse {
  base_url: string
  model: string
  available_models: string[]
  has_api_key: boolean
  api_key_masked: string
  temperature: number
  max_tokens: number | null
  timeout_seconds: number
  default_workspace: string
  sandbox_mode: SandboxMode
  detected_sandbox_backend: string
  docker_image: string
  harness: HarnessOptions
  denied_tools: string[]
  approval_required_tools: string[]
  disabled_skills: string[]
  available_tools: string[]
}

export interface SettingsUpdatePayload {
  base_url?: string
  model?: string
  available_models?: string[]
  api_key?: string
  clear_api_key?: boolean
  temperature?: number
  max_tokens?: number | null
  clear_max_tokens?: boolean
  timeout_seconds?: number
  default_workspace?: string
  sandbox_mode?: SandboxMode
  docker_image?: string
  harness?: HarnessOptions
  denied_tools?: string[]
  approval_required_tools?: string[]
  disabled_skills?: string[]
}

export interface FetchModelsResponse {
  ok: boolean
  models: string[]
  source_url: string
  message: string
}

export interface SkillCreatePayload {
  name: string
  description: string
  domain?: string
  use_cases?: string[]
  required_tools?: string[]
  instructions: string
}

export interface SkillUpdatePayload {
  description?: string
  domain?: string
  use_cases?: string[]
  required_tools?: string[]
  instructions?: string
}

export interface BudgetReport {
  system_tokens: number
  tools_tokens: number
  memory_and_skills_tokens: number
  history_tokens: number
  current_input_tokens: number
  output_reserve_tokens: number
  total_input_tokens: number
  max_input_tokens: number
  available_history_tokens: number
  over_budget: boolean
  should_compact: boolean
}

export interface PromptCacheReport {
  turns: number
  stable_prefix_turns: number
  prefix_break_count: number
  prefix_stability_rate: number
  volatile_system_warnings: string[]
  total_input_tokens: number
  total_cached_tokens: number
  provider_reported_turns: number
  observed_cache_hit_rate: number | null
  break_reasons: string[]
}

export interface StructuredTaskState {
  goal: string
  constraints: string[]
  completed_steps: string[]
  pending_steps: string[]
  known_facts: Record<string, unknown>
  artifacts: string[]
  unresolved_errors: string[]
  evidence_refs: string[]
}

export interface ContextSnapshot {
  budget_report: BudgetReport | null
  context_window: number
  compaction_trigger_ratio: number
  strategy: string
  cache_report: PromptCacheReport | null
  pinned_constraints: string[]
  structured_state: StructuredTaskState | null
  compaction_count: number
  injected_memories: Array<Record<string, unknown>>
  injected_skills: Array<Record<string, unknown>>
}

export interface TraceEvent {
  run_id: string
  step: number
  event:
    | 'run.start'
    | 'step.start'
    | 'model.generate'
    | 'tool.call'
    | 'tool.execute'
    | 'context.modify'
    | 'error'
    | 'run.end'
  timestamp: string
  status?: string
  duration_ms?: number
  input_tokens?: number
  output_tokens?: number
  cached_tokens?: number
  total_tokens?: number
  model?: string
  finish_reason?: string
  messages?: Array<Record<string, unknown>>
  tools?: Array<Record<string, unknown>>
  content?: string
  tool_calls?: Array<Record<string, unknown>>
  call_id?: string
  tool?: string
  arguments?: Record<string, unknown>
  result?: string
  error_type?: string
  error?: string
  task?: string
  output?: string
  total_steps?: number
  tool_calls_count?: number
  metadata?: Record<string, unknown>
}

export interface TraceSummary {
  run_id: string
  task: string
  status: string
  steps: number
  model_calls: number
  tool_calls: number
  failed_tool_calls: number
  invalid_tool_calls: number
  errors: number
  input_tokens: number
  output_tokens: number
  cached_tokens: number
  total_tokens: number
  wall_time_ms: number
  started_at?: string | null
  ended_at?: string | null
  final_output?: string | null
}

export interface PendingInteraction {
  request_id: string
  run_id: string
  kind: 'approval' | 'reconcile'
  created_at: string
  payload: Record<string, unknown>
}

export interface LoopDirectiveEvent {
  run_id: string
  step: number
  directive: string
  intervention_count: number
  will_abort: boolean
}

export type ProjectColor = 'blue' | 'purple' | 'green' | 'orange' | 'teal' | 'red'

export interface ProjectItem {
  project_id: string
  name: string
  workspace: string
  description: string
  instructions: string
  color: ProjectColor
  memory_scope: string
  default_model: string | null
  default_harness: HarnessOptions | null
  run_count: number
  created_at: string
  updated_at: string
}

export interface ProjectCreatePayload {
  name: string
  workspace: string
  description?: string
  instructions?: string
  color?: ProjectColor
  default_model?: string | null
  default_harness?: HarnessOptions | null
}

export interface ProjectUpdatePayload {
  name?: string
  workspace?: string
  description?: string
  instructions?: string
  color?: ProjectColor
  default_model?: string | null
  clear_default_model?: boolean
  default_harness?: HarnessOptions | null
}

export interface GlobalTokenUsage {
  total_tokens: number
  input_tokens: number
  output_tokens: number
  cached_tokens: number
  unclassified_tokens: number
  model_calls: number
  estimated_calls: number
  conversation_count: number
  fallback_runs: number
  incomplete_runs: number
}

export interface RunListItem {
  run_id: string
  title: string
  task: string
  status: string
  project_id: string | null
  workspace: string
  model: string
  steps: number
  tool_calls_count: number
  total_tokens: number
  created_at: string
  updated_at: string
  resumable: boolean
  has_pending_interaction: boolean
}

export interface LiveModelSnapshot {
  run_id: string
  step: number
  attempt_id: string
  revision: number
  content: string
  messages?: Array<Record<string, unknown>>
}

export interface RunDetailResponse {
  run: RunListItem
  harness: HarnessOptions
  events: TraceEvent[]
  summary: TraceSummary | null
  context: ContextSnapshot
  pending_interactions: PendingInteraction[]
  touched_files: string[]
  sandbox_backend: string
  live_model?: LiveModelSnapshot | null
  output: string | null
  error: string | null
}

export interface CreateRunPayload {
  task: string
  title?: string
  project_id?: string | null
  workspace?: string
  model?: string
  harness?: HarnessOptions
  pinned_constraints?: string[]
  pin_message?: boolean
  continue_run_id?: string
}

export interface WorkspaceFileEntry {
  path: string
  name: string
  is_dir: boolean
  size: number
  modified_at: string | null
  touched: boolean
  depth: number
}

export interface WorkspaceFilesResponse {
  workspace: string
  files: WorkspaceFileEntry[]
}

export interface WorkspaceFileContentResponse {
  workspace: string
  path: string
  absolute_path: string
  size: number
  language: string
  truncated: boolean
  binary: boolean
  content: string
}

export interface MemoryEntry {
  id: string
  content: string
  memory_type: MemoryType
  created_at: string
  source: string
  confidence: number
  last_accessed_at: string
  scope: string
  mutable: boolean
  key: string | null
  access_count: number
  active: boolean
  superseded_by: string | null
  metadata: Record<string, unknown>
}

export interface MemoryItemResponse {
  entry: MemoryEntry
  relevance_score: number | null
}

export interface MemoryListResponse {
  items: MemoryItemResponse[]
  total: number
  query: string | null
}

export interface MemoryChainResponse {
  memory_id: string
  chain: MemoryEntry[]
}

export interface SkillMetadata {
  name: string
  description: string
  domain: string
  use_cases: string[]
  required_tools: string[]
  skill_path: string | null
  scripts: string[]
}

export interface SkillListItem {
  metadata: SkillMetadata
  enabled: boolean
  score: number | null
}

export interface SkillListResponse {
  skills_dir: string
  skills: SkillListItem[]
}

export interface SkillScriptContent {
  relative_path: string
  absolute_path: string
  content: string
}

export interface SkillDetailResponse {
  metadata: SkillMetadata
  enabled: boolean
  instructions: string
  scripts: SkillScriptContent[]
}

export interface ActionJournalRecord {
  action_key: string
  run_id: string
  step: number
  call_id: string
  tool_name: string
  arguments: Record<string, unknown>
  idempotency_class: ToolIdempotency
  status: ActionJournalStatus
  result: {
    ok: boolean
    output: string
    error: string | null
    duration_ms: number
  } | null
  note: string | null
  updated_at: string
}

export interface CheckpointListItem {
  run_id: string
  task: string
  step: number
  status: string
  total_tokens: number
  updated_at: string
  resumable: boolean
  actions_count: number
  in_flight_count: number
}

export interface CheckpointListResponse {
  checkpoints: CheckpointListItem[]
}

export interface CheckpointActionsResponse {
  run_id: string
  status: string
  actions: ActionJournalRecord[]
}

export interface BackendConnectionInfo {
  base_url: string
  token: string
  port: number
  ready: boolean
  error: string | null
}

export interface NetworkSettings {
  mode: 'off' | 'ask' | 'public'
  max_requests: number
  timeout: number
  max_bytes: number
  search_provider: 'auto' | 'deepseek' | 'brave' | 'mcp'
  fetch_provider: 'http' | 'deepseek'
}

export interface NetworkProviderStatus {
  search_ready: Record<'deepseek' | 'brave', boolean>
  fetch_ready: Record<'http' | 'deepseek', boolean>
  active_search: 'deepseek' | 'brave' | null
  active_fetch: 'http' | 'deepseek' | null
}

export interface MCPConfig {
  id: string
  name: string
  transport: 'stdio' | 'streamable_http'
  command: string
  args: string[]
  url: string
  env: Record<string, string>
  headers: Record<string, string>
  enabled: boolean
  trusted_local: boolean
  permission: 'ask' | 'allow'
  denied_tools: string[]
}
export interface MCPToolInfo { name: string; alias: string; description: string; input_schema: Record<string, unknown> }
export interface MCPStatus { ok: boolean; message: string; tools: MCPToolInfo[] }
export interface ExtensionCatalogItem {
  id: string; kind: 'mcp' | 'skill' | 'network'; name: string; publisher: string; description: string
  url?: string; config?: Partial<MCPConfig>
}
export interface ExtensionInventory {
  network: NetworkSettings
  network_status: NetworkProviderStatus
  servers: { config: MCPConfig; status: MCPStatus | null }[]
  catalog: ExtensionCatalogItem[]
  skills: { name: string; description: string; enabled: boolean }[]
}
export interface SkillPreview { preview_id: string; sha256: string; name: string; url: string; resolved_url?: string; markdown: string }
