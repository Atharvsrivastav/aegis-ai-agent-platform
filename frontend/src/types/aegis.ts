export type ModelProvider =
  | "openai"
  | "anthropic"
  | "google"
  | "nvidia"
  | "openrouter"
  | "groq"
  | "together"
  | "huggingface"
  | "openai_compatible"
  | "ollama"
  | "azure_openai"
  | "bedrock"
  | "test";
export type RunStatus = "pending" | "running" | "completed" | "failed" | "timed_out";

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  environment: string;
  timestamp: string;
}

export interface ReadinessResponse {
  status: string;
  service: string;
  checks: { database: string };
  timestamp: string;
}

export interface OrchestrationHealthResponse {
  status: "healthy" | "degraded" | "unhealthy";
  service: string;
  checks: { database: string; workers: string };
  healthy_workers: number;
  stale_after_seconds?: number;
  timestamp: string;
}

export interface AgentConfiguration {
  temperature: number;
  max_tokens: number;
  timeout_seconds: number;
  max_total_tokens: number;
  test_behavior: string | null;
}

export interface AgentDefinition {
  id: string;
  name: string;
  description: string | null;
  model_provider: ModelProvider | string;
  model_name: string;
  provider_connection_id?: string | null;
  validation_status?: "validated" | "unvalidated" | "invalid" | string;
  system_prompt: string;
  configuration: AgentConfiguration;
  created_at: string;
  updated_at: string;
}

export interface ModelCapability {
  id: string;
  display_name: string;
  context_window: number | null;
  max_output_tokens: number;
  supports_temperature: boolean;
  supports_tools: boolean;
  supports_structured_output: boolean;
  input_cost_per_1m_usd: string | null;
  output_cost_per_1m_usd: string | null;
}

export interface ProviderCatalogEntry {
  id: ModelProvider;
  display_name: string;
  description: string;
  supports_env_managed: boolean;
  supports_byok: boolean;
  supports_model_discovery: boolean;
  requires_base_url: boolean;
  env_configured: boolean;
  config_fields: string[];
  credential_fields: string[];
  models: ModelCapability[];
}

export interface ProviderCatalogResponse {
  environment: string;
  providers: ProviderCatalogEntry[];
}

export interface ProviderConnection {
  id: string;
  organization_id: string;
  name: string;
  provider: ModelProvider | string;
  auth_mode: "env_managed" | "byok" | string;
  credential_hint: string | null;
  encryption_key_id: string | null;
  config: Record<string, unknown>;
  status: "untested" | "healthy" | "error" | "revoked" | string;
  last_tested_at: string | null;
  last_error: string | null;
  discovered_models: Array<{ id: string; display_name?: string | null }>;
  created_at: string;
  updated_at: string;
}

export interface ProviderConnectionTestResponse {
  connection_id: string;
  ok: boolean;
  status: string;
  message: string;
  discovered_models: Array<{ id: string; display_name?: string | null }>;
  tested_at: string;
}

export interface TokenUsage {
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
}

export interface RunError {
  category: string;
  message: string;
  retryable: boolean;
}

export interface AgentRun {
  id: string;
  agent_id: string;
  status: RunStatus;
  input: { prompt: string; context: Record<string, unknown> };
  output: {
    summary: string;
    answer: string;
    confidence: number | null;
    metadata: Record<string, unknown>;
  } | null;
  error: RunError | null;
  token_usage: TokenUsage | null;
  estimated_cost: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
}

export interface ExecutionSpan {
  id: string;
  span_id: string;
  parent_span_id: string | null;
  trace_id: string;
  operation_name: string;
  started_at: string;
  ended_at: string;
  duration_ms: number;
  status: string;
  metadata: Record<string, unknown>;
}

export interface ExecutionTraceSummary {
  id: string;
  trace_id: string;
  run_id: string;
  agent_id: string;
  provider: string;
  model: string;
  status: string;
  started_at: string;
  ended_at: string | null;
  duration_ms: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  error_category: string | null;
  retry_count: number;
  pricing_source: string | null;
  pricing_version: string | null;
  estimated_input_cost: string | null;
  estimated_output_cost: string | null;
  total_estimated_cost: string | null;
  currency: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface ExecutionTraceDetail extends ExecutionTraceSummary {
  spans: ExecutionSpan[];
}

export interface CurrencyCostSummary {
  currency: string;
  priced_executions: number;
  priced_successful_executions: number;
  total_estimated_cost: string;
  cost_per_priced_successful_execution: string | null;
}

export interface ReliabilityMetrics {
  total_executions: number;
  successful_executions: number;
  failed_executions: number;
  timeout_count: number;
  success_rate: number;
  failure_rate: number;
  avg_latency_ms: number | null;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  total_tokens: number;
  avg_tokens_per_execution: number | null;
  priced_executions: number;
  unpriced_executions: number;
  priced_successful_executions: number;
  costs_by_currency: CurrencyCostSummary[];
  total_estimated_cost: string | null;
  cost_per_priced_successful_execution: string | null;
  currency: string | null;
}

export interface CostBreakdownItem {
  provider: string;
  model: string;
  pricing_version: string | null;
  currency: string;
  run_count: number;
  priced_run_count: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  total_estimated_cost: string | null;
}

export interface CostSummary {
  items: CostBreakdownItem[];
  totals_by_currency: CurrencyCostSummary[];
  total_estimated_cost: string | null;
  total_tokens: number;
  priced_executions: number;
  unpriced_executions: number;
  currency: string | null;
}

export interface EvaluationDataset {
  id: string;
  name: string;
  version: number;
  description: string | null;
  is_immutable: boolean;
  case_count: number;
  created_at: string;
  updated_at: string;
}

export interface EvaluationCase {
  id: string;
  dataset_id: string;
  case_key: string;
  input_prompt: string;
  input_context: Record<string, unknown>;
  expected_output: Record<string, unknown> | null;
  assertions: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface EvaluationResult {
  id: string;
  evaluation_run_id: string;
  case_id: string;
  agent_run_id: string | null;
  trace_id: string | null;
  passed: boolean;
  score: string | null;
  failure_category: string | null;
  details: Record<string, unknown>;
  created_at: string;
}

export interface EvaluationRunSummary {
  id: string;
  dataset_id: string;
  agent_id: string;
  status: string;
  dataset_version: number;
  agent_snapshot: Record<string, unknown>;
  evaluator_config: Record<string, unknown>;
  total_cases: number;
  completed_cases: number;
  passed_cases: number;
  failed_cases: number;
  pass_rate: number;
  total_tokens: number;
  costs_by_currency: Array<{ currency: string; total_estimated_cost: string }>;
  error_message: string | null;
  recovery_count: number;
  started_at: string | null;
  deadline_at: string | null;
  completed_at: string | null;
  created_at: string;
}

export interface EvaluationRunDetail extends EvaluationRunSummary {
  results: EvaluationResult[];
}

export interface ToolSpec {
  name: string;
  description: string;
  parameters_schema: Record<string, unknown>;
}

export interface ToolPolicy {
  id: string;
  agent_id: string;
  tool_name: string;
  effect: "allow" | "deny";
  is_active: boolean;
  max_calls_per_run: number;
  argument_constraints: {
    allowed_keys: string[];
    blocked_substrings: string[];
    max_string_length: number;
  };
  created_at: string;
  updated_at: string;
}

export interface ToolAuditLog {
  id: string;
  run_id: string;
  agent_id: string;
  trace_id: string | null;
  tool_name: string;
  decision: "allowed" | "denied" | string;
  reason: string;
  arguments_summary: Record<string, unknown>;
  execution_status: string;
  duration_ms: number;
  created_at: string;
}

export interface ExecutionJob {
  id: string;
  job_type: "agent_execution" | "evaluation_execution" | string;
  status:
    | "queued"
    | "scheduled"
    | "running"
    | "retrying"
    | "succeeded"
    | "failed"
    | "cancelled"
    | "dead_letter"
    | string;
  priority: number;
  payload: Record<string, unknown>;
  result_reference: Record<string, unknown> | null;
  attempts: number;
  max_attempts: number;
  scheduled_at: string;
  started_at: string | null;
  completed_at: string | null;
  failed_at: string | null;
  cancelled_at: string | null;
  cancel_requested: boolean;
  heartbeat_at: string | null;
  lease_expires_at: string | null;
  worker_id: string | null;
  idempotency_key: string | null;
  last_error_category: string | null;
  last_error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface JobMetrics {
  total_jobs: number;
  queued: number;
  scheduled: number;
  running: number;
  retrying: number;
  succeeded: number;
  failed: number;
  cancelled: number;
  dead_letter: number;
  queue_depth: number;
  total_retries: number;
  active_workers: number;
  expired_leases: number;
  avg_queue_wait_ms: number | null;
  avg_execution_duration_ms: number | null;
}

export interface WorkerHeartbeat {
  worker_id: string;
  status: string;
  active_jobs: number;
  max_concurrent_jobs: number;
  started_at: string;
  last_heartbeat_at: string;
  updated_at: string;
}

export interface WorkerFleet {
  healthy_workers: number;
  stale_after_seconds: number;
  workers: WorkerHeartbeat[];
}

export type OrganizationRole = "owner" | "admin" | "developer" | "viewer";
export type MembershipStatus = "active" | "suspended" | "revoked";

export interface OrganizationDetail {
  id: string;
  name: string;
  slug: string;
  status: string;
  is_legacy: boolean;
  member_count: number;
  current_user_role: OrganizationRole;
  current_membership_status: MembershipStatus;
  created_at: string;
  updated_at: string;
}

export interface OrganizationMember {
  id: string;
  organization_id: string;
  user_id: string;
  email: string;
  full_name: string;
  user_status: string;
  role: OrganizationRole;
  status: MembershipStatus;
  created_at: string;
  updated_at: string;
}

export interface OrganizationMemberList {
  items: OrganizationMember[];
  total: number;
}

export interface SecurityAuditLogItem {
  id: string;
  organization_id: string;
  actor_user_id: string | null;
  event_type: string;
  resource_type: string | null;
  resource_id: string | null;
  request_id: string | null;
  safe_metadata: Record<string, unknown>;
  created_at: string;
}

export interface SecurityAuditLogList {
  items: SecurityAuditLogItem[];
  total: number;
  limit: number;
  offset: number;
}
