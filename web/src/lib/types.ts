export type Role = "admin" | "editor" | "viewer";

export interface User {
  id: string;
  email: string;
  name: string;
  email_verified: boolean;
  created_at: string;
  has_password: boolean;
  mfa_enabled?: boolean;
  preferences: Record<string, unknown>;
}

export interface OrgSummary {
  id: string;
  name: string;
  slug: string;
  role: Role;
}

export interface Me {
  user: User;
  organizations: OrgSummary[];
  require_email_verification: boolean;
}

export interface Organization {
  id: string;
  name: string;
  slug: string;
  settings: Record<string, any>;
  plan: string;
  created_at: string;
  role: Role;
}

export interface Workspace {
  id: string;
  name: string;
  description: string;
  created_at: string;
}

export interface SheetInfo {
  name: string;
  rows: number;
  cols: number;
  empty: boolean;
  preview?: (string | number | null)[][];
  merged?: number[][];
  columns?: string[];
  detected?: Selection;
  subtotal_rows?: number[];
}

export interface Selection {
  header_row: number;
  header_rows: number;
  first_col: number;
  last_col: number | null;
  last_row: number | null;
  skip_subtotals: boolean;
}

export interface Upload {
  id: string;
  filename: string;
  file_kind: "xlsx" | "xls" | "csv";
  size_bytes: number;
  status: string;
  scan_status: string;
  source: string;
  error: string | null;
  workspace_id: string;
  sanitization: { notes: string[]; removed_parts: string[] } | null;
  target_dataset_id: string | null;
  target_mode?: string | null;
  created_at: string;
  sheets?: SheetInfo[];
  inspection?: { kind: string; hidden: string[]; sheets: SheetInfo[]; csv?: Record<string, unknown> };
}

export type SemanticType =
  | "integer" | "float" | "currency" | "percentage" | "date" | "datetime" | "boolean"
  | "category" | "text" | "identifier" | "geo_country" | "geo_state" | "geo_city";

export interface Column {
  name: string;
  source_name: string;
  type: SemanticType;
  role: "time" | "measure" | "identifier" | "attribute" | "geo" | "dimension";
  format: string | null;
  storage: string;
  confidence?: number;
  null_ratio?: number;
  inferred_type?: string;
  distinct_estimate?: number;
}

export interface ProfileColumn {
  name: string;
  type: SemanticType;
  role: string;
  null_count: number;
  null_ratio: number;
  distinct_count: number;
  min?: number | string;
  max?: number | string;
  mean?: number;
  median?: number;
  stddev?: number;
  sum?: number;
  p25?: number;
  p75?: number;
  outlier_count?: number;
  /** [bucket index 0-19 between min and max, count] */
  histogram?: [number, number][];
  top_values?: { value: string; count: number }[];
  case_variants?: number;
  whitespace_count?: number;
  invalid_count?: number;
  invalid_examples?: string[];
  max_length?: number;
}

export interface Issue {
  kind: string;
  column?: string;
  /** crosstab: the period-named columns to unpivot */
  columns?: string[];
  count?: number;
  message: string;
}

export interface Profile {
  row_count: number;
  column_count: number;
  duplicate_rows: number;
  quality_score: number;
  columns: ProfileColumn[];
  issues: Issue[];
  extraction?: { rows: number; empty_rows_removed: number; subtotal_rows_removed: number };
}

export interface RecipeStep {
  id?: string;
  op: string;
  auto?: boolean;
  created_at?: string;
  created_by?: string;
  [k: string]: unknown;
}

export interface Version {
  id: string;
  version_number: number;
  mode: "initial" | "replace" | "append" | "recipe" | "restore";
  status: "pending" | "needs_mapping" | "processing" | "ready" | "failed";
  row_count: number | null;
  column_count: number | null;
  error: string | null;
  progress: number;
  drift: { added: string[]; missing: string[]; suggestions: Record<string, string>; type_changes?: unknown[] } | null;
  note: string | null;
  created_at: string;
  completed_at: string | null;
  attempts: number;
  timings: Record<string, number> | null;
  upload_id: string | null;
  quality_score: number | null;
  is_current?: boolean;
  dataset_id?: string;
  schema?: Column[];
  base_schema?: Column[];
  profile?: Profile;
  recipe?: RecipeStep[];
}

export interface CalcField {
  id: string;
  name: string;
  expression: string;
  kind: "row" | "aggregate";
  result_type: string;
  format: Record<string, any>;
  auto_generated: boolean;
  created_at: string;
}

export interface Dataset {
  id: string;
  name: string;
  description: string;
  status: string;
  workspace_id: string;
  created_at: string;
  updated_at: string;
  source_kind: string;
  current_version: Version | null;
  latest_version: Version | null;
  has_inbound_email: boolean;
  sync: { enabled: boolean | null; provider: string | null; file_name: string | null; mode: string | null; last_synced_at: string | null; last_error: string | null; integration_id: string | null };
  recipe?: RecipeStep[];
  dashboards?: { id: string; name: string }[];
  calculated_fields?: CalcField[];
}

export type WidgetType =
  | "kpi" | "line" | "area" | "bar" | "column" | "stacked_column" | "stacked_bar" | "donut" | "pie"
  | "combo" | "scatter" | "map" | "table" | "insights" | "text" | "records";

export interface Measure {
  field?: string;
  agg?: string;
  calc?: string;
  label?: string;
}

export interface QuerySpec {
  dimensions?: { field: string; granularity?: string | null }[];
  measures?: Measure[];
  breakdown?: { field: string; limit?: number } | null;
  filters?: Filter[];
  sort?: { by: string; dir: "asc" | "desc" }[];
  limit?: number;
  comparison?: { time_field: string; granularity: string } | null;
  /** data-driven target (e.g. a quota column), aggregated like the measures per category/period */
  target?: { field?: string; calc?: string; agg?: string; label?: string } | null;
}

export interface Filter {
  field: string;
  op: string;
  values?: unknown[];
  value?: unknown;
  granularity?: string;
  scope?: string | string[];
}

export interface WidgetOptions {
  format?: Record<string, any>;
  show_legend?: boolean;
  show_labels?: boolean;
  target?: number | null;
  target_label?: string;
  map_scope?: "world" | "us";
  text?: string;
  [k: string]: unknown;
}

export interface Widget {
  id: string;
  type: WidgetType;
  title: string;
  description?: string;
  query: QuerySpec;
  options: WidgetOptions;
  layout: { x: number; y: number; w: number; h: number };
}

export interface FilterControl {
  id: string;
  type: "date_range" | "multi_select" | "numeric_range" | "search";
  field: string;
  label: string;
  scope: "all" | string[];
  default?: unknown;
}

export interface DashboardConfig {
  version: number;
  widgets: Widget[];
  filters: FilterControl[];
  rationale?: string[];
  theme?: Record<string, unknown>;
}

export interface Dashboard {
  id: string;
  name: string;
  description: string;
  dataset_id: string;
  workspace_id: string;
  auto_generated: boolean;
  domain: string | null;
  revision: number;
  has_unpublished_changes: boolean;
  published_at: string | null;
  created_at: string;
  updated_at: string;
  is_published: boolean;
  dataset_name: string;
  widget_count?: number;
  config?: DashboardConfig;
  draft_config?: DashboardConfig;
  published_config?: DashboardConfig;
  can_edit?: boolean;
}

export interface QueryResult {
  columns: string[];
  rows: any[][];
  elapsed_ms: number;
  fields: { key: string; field: string; granularity?: string | null; kind: "dimension" | "breakdown" | "measure" | "target"; agg?: string; calc?: string; label?: string }[];
  truncated: boolean;
  cached?: boolean;
}

export interface KpiResult {
  value: number | null;
  current: number | null;
  previous: number | null;
  current_period: string | null;
  granularity: string | null;
  change: number | null;
  series: [string, number | null][];
  target?: { value: number | null; current: number | null; label: string } | null;
}

export interface Insight {
  id: string;
  kind: string;
  severity: "positive" | "negative" | "warning" | "neutral" | "info";
  title: string;
  text: string;
  metric?: string;
  dimension?: string;
  evidence: Record<string, unknown>;
}

export interface Share {
  id: string;
  kind: "public" | "embed";
  url: string;
  status: "active" | "expired" | "revoked";
  password_protected: boolean;
  expires_at: string | null;
  allowed_origins: string[];
  allow_export: boolean;
  allow_underlying_data: boolean;
  access_count: number;
  last_accessed_at: string | null;
  created_at: string;
  embed_code?: string;
}

export interface Alert {
  id: string;
  name: string;
  dataset_id: string;
  dashboard_id: string | null;
  metric: { field?: string; calc?: string; agg?: string; time_field?: string; period?: string; filters?: Filter[] };
  condition: { type: "threshold" | "target" | "change"; op?: string; threshold?: number; direction?: string; pct?: number };
  channels: { emails: string[]; slack: boolean; notify_admins: boolean };
  enabled: boolean;
  state: "ok" | "triggered" | "error" | "unknown";
  last_value: number | null;
  last_evaluated_at: string | null;
  created_at: string;
}

export interface Schedule {
  id: string;
  name: string;
  dashboard_id: string;
  cron: string;
  timezone: string;
  format: "pdf" | "pptx" | "png" | "csv";
  filters: Filter[];
  enabled: boolean;
  channels: { emails: string[]; slack: boolean };
  next_run_at: string | null;
  last_run_at: string | null;
  created_at: string;
}

export interface Member {
  id: string;
  user_id: string;
  email: string;
  name: string;
  role: Role;
  joined_at: string;
  is_you: boolean;
}

export interface Invitation {
  id: string;
  email: string;
  role: Role;
  expires_at: string;
}

export interface ExportJob {
  id: string;
  format: string;
  status: "queued" | "running" | "ready" | "failed";
  filename: string | null;
  error: string | null;
  created_at: string;
  download_url?: string;
}
