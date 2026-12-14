import { api, qs } from "../lib/api";
import type { DashboardConfig, Filter, FilterControl, Insight, KpiResult, QueryResult, QuerySpec, Widget } from "../lib/types";

/* ------------------------------------------------------------------ filter state */

export type ControlValue =
  | { kind: "values"; values: unknown[] }
  | { kind: "date"; from?: string; to?: string; preset?: string }
  | { kind: "range"; min?: number; max?: number }
  | { kind: "text"; text: string };

export interface CrossFilter {
  sourceWidget: string;
  field: string;
  values: unknown[];
}

export interface DrillState {
  /** stack of applied period filters, e.g. [{granularity:"year", value:"2024-01-01"}] */
  path: { granularity: string; value: string; label: string }[];
}

export const DRILL_ORDER = ["year", "quarter", "month", "day"] as const;

export function nextGranularity(g: string | null | undefined): string | null {
  const i = DRILL_ORDER.indexOf((g ?? "") as (typeof DRILL_ORDER)[number]);
  return i >= 0 && i < DRILL_ORDER.length - 1 ? DRILL_ORDER[i + 1] : null;
}

const iso = (d: Date) => d.toISOString().slice(0, 10);

export function datePreset(preset: string, now = new Date()): { from?: string; to?: string } {
  const d = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()));
  const back = (days: number) => iso(new Date(d.getTime() - days * 864e5));
  switch (preset) {
    case "7d": return { from: back(6), to: iso(d) };
    case "30d": return { from: back(29), to: iso(d) };
    case "90d": return { from: back(89), to: iso(d) };
    case "ytd": return { from: `${d.getUTCFullYear()}-01-01`, to: iso(d) };
    case "12m": return { from: back(364), to: iso(d) };
    default: return {};
  }
}

export function controlToFilter(c: FilterControl, v: ControlValue | undefined): Filter | null {
  if (!v) return null;
  if (v.kind === "values" && v.values.length) return { field: c.field, op: "in", values: v.values };
  if (v.kind === "date") {
    if (v.preset?.startsWith("data:")) {
      // relative to the latest date in the data, resolved server-side
      const [, n, unit] = v.preset.split(":");
      return { field: c.field, op: "relative", value: { last: Number(n), unit, anchor: "data" } };
    }
    if (v.from || v.to) return { field: c.field, op: "date_range", value: { from: v.from ?? null, to: v.to ?? null } };
  }
  if (v.kind === "range" && (v.min !== undefined || v.max !== undefined)) {
    if (v.min !== undefined && v.max !== undefined) return { field: c.field, op: "between", value: [v.min, v.max] };
    if (v.min !== undefined) return { field: c.field, op: "gte", value: v.min };
    return { field: c.field, op: "lte", value: v.max };
  }
  if (v.kind === "text" && v.text.trim()) return { field: c.field, op: "contains", value: v.text.trim() };
  return null;
}

export function appliesTo(c: FilterControl, widgetId: string): boolean {
  return c.scope === "all" || (Array.isArray(c.scope) && c.scope.includes(widgetId));
}

/** All runtime filters for one widget: dashboard controls in scope + cross filters from OTHER widgets + drill path. */
export function filtersForWidget(
  w: Widget,
  cfg: DashboardConfig,
  controls: Record<string, ControlValue>,
  cross: CrossFilter[],
  drill?: DrillState,
): Filter[] {
  const out: Filter[] = [];
  for (const c of cfg.filters) {
    if (!appliesTo(c, w.id)) continue;
    const f = controlToFilter(c, controls[c.id]);
    if (f) out.push(f);
  }
  for (const x of cross) if (x.sourceWidget !== w.id) out.push({ field: x.field, op: "in", values: x.values });
  const timeField = w.query.dimensions?.[0]?.field;
  if (drill && timeField) for (const p of drill.path) out.push({ field: timeField, op: "period", granularity: p.granularity, value: p.value });
  return out;
}

export function globalFilters(cfg: DashboardConfig, controls: Record<string, ControlValue>, cross: CrossFilter[]): Filter[] {
  const out: Filter[] = [];
  for (const c of cfg.filters) {
    if (c.scope !== "all") continue;
    const f = controlToFilter(c, controls[c.id]);
    if (f) out.push(f);
  }
  for (const x of cross) out.push({ field: x.field, op: "in", values: x.values });
  return out;
}

export function specWithDrill(w: Widget, drill?: DrillState): QuerySpec {
  const spec: QuerySpec = structuredClone(w.query);
  if (drill?.path.length && spec.dimensions?.[0]?.granularity) {
    const g = nextGranularity(drill.path[drill.path.length - 1].granularity);
    if (g) spec.dimensions[0] = { ...spec.dimensions[0], granularity: g };
  }
  return spec;
}

/* ------------------------------------------------------------------ data sources */

export interface DataSource {
  kind: "internal" | "public";
  query(w: Widget, filters: Filter[], drill?: DrillState): Promise<QueryResult | KpiResult>;
  insights(filters: Filter[]): Promise<{ insights: Insight[]; narrative?: { summary: string; method: string; ai_error?: string; ai_available?: boolean } }>;
  values(field: string, search?: string): Promise<{ values: { value: unknown; count: number }[] }>;
  range(field: string): Promise<{ min: unknown; max: unknown }>;
  records?: (filters: Filter[], limit: number, offset: number) => Promise<{ columns: string[]; rows: unknown[][]; total: number }>;
  cacheKey: string;
}

export function internalSource(orgId: string, datasetId: string, versionKey = ""): DataSource {
  const base = `/api/orgs/${orgId}/datasets/${datasetId}`;
  return {
    kind: "internal",
    cacheKey: `int:${datasetId}:${versionKey}`,
    query: (w, filters, drill) => {
      const spec = specWithDrill(w, drill);
      spec.filters = [...(spec.filters ?? []), ...filters];
      return api(`${base}/query`, { body: { spec, type: w.type === "kpi" ? "kpi" : "chart" } });
    },
    insights: (filters) => api(`${base}/insights`, { body: { filters, narrative: true } }),
    values: (field, search) => api(`${base}/fields/${encodeURIComponent(field)}/values${qs({ search })}`),
    range: (field) => api(`${base}/fields/${encodeURIComponent(field)}/range`),
    records: (filters, limit, offset) => api(`${base}/records`, { body: { filters, limit, offset } }),
  };
}

export function publicSource(token: string, access: string | null, allowRecords: boolean): DataSource {
  const base = `/api/public/shares/${encodeURIComponent(token)}`;
  const headers: Record<string, string> = access ? { "X-Share-Access": access } : {};
  return {
    kind: "public",
    cacheKey: `pub:${token}`,
    query: (w, filters, drill) => {
      const g = specWithDrill(w, drill).dimensions?.[0]?.granularity ?? undefined;
      return api(`${base}/widgets/${encodeURIComponent(w.id)}/query`, { body: { filters, granularity: drill?.path.length ? g : undefined }, headers });
    },
    insights: (filters) => api(`${base}/insights`, { body: { filters }, headers }),
    values: (field, search) => api(`${base}/fields/${encodeURIComponent(field)}/values${qs({ search })}`, { headers }),
    range: (field) => api(`${base}/fields/${encodeURIComponent(field)}/range`, { headers }),
    records: allowRecords ? (filters, limit, offset) => api(`${base}/records`, { body: { filters, limit, offset }, headers }) : undefined,
  };
}

export function newId(prefix: string) {
  return `${prefix}_${Math.random().toString(16).slice(2, 12)}`;
}
