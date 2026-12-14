export type Severity = 'P0' | 'P1' | 'P2'
export type FaultCategory = 'db' | 'cache_mq' | 'code_jvm' | 'network_config' | 'cascading' | 'unknown'
export type HypothesisStatus = 'pending' | 'investigating' | 'confirmed' | 'refuted'
export type RiskLevel = 'low' | 'medium' | 'high'
export type ApprovalStatus = 'pending' | 'approved' | 'rejected' | 'executed'

export type GraphMode = 'single' | 'multi_agent'
export type SpecialistId = 'telemetry_agent' | 'data_infra_agent' | 'code_fix_agent'

export type GraphNodeId =
  | 'triage'
  | 'planner'
  | 'supervisor'
  | 'telemetry_agent'
  | 'data_infra_agent'
  | 'code_fix_agent'
  | 'executor'
  | 'compactor'
  | 'critic_verifier'
  | 'rca_report'
  | 'remediation_approval'
  | 'post_fix_verify'
  | 'memory_commit'

export interface AlertPayload {
  alert_id: string
  title: string
  service: string
  severity: Severity
  fired_at: string
  labels: Record<string, string>
  description: string
}

export interface Hypothesis {
  id: string
  title: string
  category: Exclude<FaultCategory, 'unknown'>
  priority: number
  status: HypothesisStatus
  verification_plan: string
  supporting_evidence_ids: string[]
  refutation_reason?: string | null
}

export interface EvidenceItem {
  id: string
  source_tool: string
  summary: string
  key_metrics: Record<string, string | number | boolean>
  artifact_id?: string | null
  timestamp: string
}

export interface RemediationAction {
  title: string
  command_or_runbook: string
  risk_level: RiskLevel
  impact_scope: string
  rollback_plan: string
  requires_approval: boolean
  approval_status: ApprovalStatus
}

export interface CausalEdge {
  source: string
  target: string
  relation: string
}

export interface RCAReport {
  status: 'confirmed' | 'partial_degraded'
  root_cause_category: FaultCategory
  root_cause_summary: string
  confidence: number
  cited_evidence_ids: string[]
  causal_chain: CausalEdge[]
  ruled_out_hypotheses: string[]
  remediation?: RemediationAction | null
}

export type SSEEventType =
  | 'node_start'
  | 'snapshot_ready'
  | 'hypotheses_updated'
  | 'tool_call'
  | 'evidence_added'
  | 'interrupt_required'
  | 'rca_completed'
  | 'memory_recalled'
  | 'post_fix_verified'
  | 'trace_summary'
  | 'topology_analyzed'
  | 'agent_delegated'
  | 'patch_proposed'
  | 'error'

export interface ServiceNode {
  service: string
  error_rate: number
  p99_ms: number
  first_anomaly_ts?: number | null
  blame_score: number
  role: 'suspect_root' | 'propagator' | 'victim' | 'healthy'
}

export interface ServiceEdge {
  source: string
  target: string
  call_count: number
  error_rate: number
  avg_latency_ms: number
}

export interface TopologyAnalysis {
  nodes: ServiceNode[]
  edges: ServiceEdge[]
  suspect_roots: string[]
  propagation_paths?: string[][]
  summary: string
}

export interface PatchProposal {
  target_file: string
  commit_sha?: string | null
  summary: string
  unified_diff: string
  suggested_test: string
  read_only_proposal: boolean
}

export interface IncidentGroup {
  group_id: string
  primary_alert: AlertPayload
  correlated_alerts: AlertPayload[]
  affected_services: string[]
  raw_alert_count: number
  noise_reduction_ratio: number
  created_at: string
  window_expires_at: string
}

export interface StormIngestResult {
  groups: IncidentGroup[]
  raw_count: number
  group_count: number
  noise_reduction_ratio: number
}

export interface AgentDelegationPayload {
  specialist: SpecialistId
  reason: string
  allowed_tools: string[]
}

export interface IncidentFingerprint {
  case_id: string
  service: string
  alert_title: string
  root_cause_category: Exclude<FaultCategory, 'unknown'>
  root_cause_summary: string
  top_log_templates: string[]
  effective_tools: string[]
  verified_runbook: string
  similarity_score: number
  created_at: string
}

export interface PostFixVerification {
  status: 'pending' | 'recovered' | 'unrecovered' | 'skipped'
  wait_seconds: number
  before_p99_ms?: number | null
  after_p99_ms?: number | null
  before_error_rate?: number | null
  after_error_rate?: number | null
  summary: string
  checked_at: string
}

export interface TraceSummaryPayload {
  trace_id: string
  trace_url?: string | null
  fast_tokens: number
  reasoning_tokens: number
  total_cost_usd: number
  langfuse_enabled: boolean
}

export interface TraceSpanRecord {
  span_id: string
  parent_id?: string | null
  kind: 'node' | 'llm_generation' | 'tool_call'
  name: string
  started_at: string
  latency_ms: number
  status: string
  model_tier?: 'fast' | 'reasoning' | null
  model_name?: string | null
  tokens: number
  estimated_cost_usd: number
}

export interface TraceDetailResponse extends TraceSummaryPayload {
  thread_id: string
  scenario_id?: string | null
  spans: TraceSpanRecord[]
  cost_by_tier_usd: { fast: number; reasoning: number }
  by_agent?: Record<string, { latency_ms?: number; tokens?: number; cost_usd?: number; spans?: number }>
}

export interface SSEEvent<T = Record<string, unknown>> {
  event: SSEEventType
  thread_id: string
  step: number
  ts: string
  payload: T
}

export interface ToolCallPayload {
  tool_name: string
  args: Record<string, unknown>
  latency_ms: number
  success: boolean
  summary?: string
  raw_preview?: string
  sandbox_attempts?: number
  sandbox_repaired?: boolean
  sandbox_code?: string
  sandbox_stderr?: string
  drain_stats?: {
    line_count: number
    template_count: number
    reduction: number
  }
  artifact_id?: string
}

export interface InterruptPayload {
  type: 'remediation_approval'
  title: string
  command_or_runbook: string
  risk_level: RiskLevel
  impact_scope: string
  rollback_plan: string
}

export interface MetricPoint {
  time: string
  p99_ms: number
  error_rate: number
  phase: 'normal' | 'incident' | 'recovered'
}

export interface TimelineEntry {
  id: string
  event: SSEEventType
  step: number
  ts: string
  node?: GraphNodeId
  title: string
  subtitle?: string
  payload: Record<string, unknown>
}

export type BotMood = 'idle' | 'investigating' | 'waiting_approval' | 'resolved' | 'error'

export interface IncidentSessionState {
  threadId: string | null
  scenarioId: string | null
  alert: AlertPayload | null
  mood: BotMood
  activeNode: GraphNodeId | null
  completedNodes: GraphNodeId[]
  stepCount: number
  maxSteps: number
  tokenUsed: number
  tokenBudget: number
  elapsedSec: number
  drainReduction: number | null
  snapshot: Record<string, unknown> | null
  hypotheses: Hypothesis[]
  evidences: EvidenceItem[]
  timeline: TimelineEntry[]
  pendingInterrupt: InterruptPayload | null
  approvalResult: { approved: boolean; comment: string; decidedAt: string } | null
  rcaReport: RCAReport | null
  recalledMemories: IncidentFingerprint[]
  postFixVerification: PostFixVerification | null
  traceSummary: TraceSummaryPayload | null
  topology: TopologyAnalysis | null
  delegations: AgentDelegationPayload[]
  patchProposal: PatchProposal | null
  stormSummary: StormIngestResult | null
  metricsSeries: MetricPoint[]
  errorMessage: string | null
}

export interface EvalGroupResult {
  name: string
  shortName: string
  top1_accuracy: number
  avg_input_tokens: number
  avg_steps: number
  avg_mttr_sec: number
  sandbox_repair_rate: number
  write_interception_rate: number
}

export interface EvalCaseRow {
  id: string
  level: 'L1' | 'L2' | 'L3'
  title: string
  category: string
  single_llm: boolean
  naive_react: boolean
  opsgraph_v1: boolean
  steps: number
  mttr_sec: number
  tokens: number
  note: string
}

export interface EvalBenchmarkReport {
  generated_at: string
  total_scenarios: number
  source: 'demo_preview' | 'backend_live'
  groups: EvalGroupResult[]
  by_level: { level: 'L1' | 'L2' | 'L3'; label: string; total: number; passed: number }[]
  cases: EvalCaseRow[]
}
