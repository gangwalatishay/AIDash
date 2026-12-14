/** Dataset → Intelligence: business-role mapping + the Sales Intelligence report. Every number shown here comes
 * from the backend's executed query specs; each finding links to the evidence (the query and its rows). */
import { useMutation, useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import { AlertTriangle, ChevronDown, Info, Send, Sparkles, TrendingDown, TrendingUp } from "lucide-react";
import { useMemo, useState } from "react";
import { Badge, Button, Callout, Card, CardHeader, ErrorState, Select, Skeleton, Textarea, toast } from "../components/ui";
import { ChartBody, DataTable } from "../charts/WidgetBody";
import { EChart } from "../charts/EChart";
import { chartTheme } from "../charts/palette";
import { ApiError, api, errorMessage } from "../lib/api";
import { useNavigate } from "react-router-dom";
import { formatChange, formatNumber, formatPeriod, type NumberFormat } from "../lib/format";
import { queryClient, useOrg, useOrgId, useOrgPath, useRole, useTheme } from "../lib/session";
import type { Dataset, QueryResult, Widget } from "../lib/types";

interface RoleEntry { column: string | null; confidence: number; source: "auto" | "user" }
interface Semantic {
  roles: Record<string, RoleEntry>;
  auto: Record<string, RoleEntry>;
  catalog: { key: string; label: string; group: string; types: string[]; description: string }[];
  columns: { name: string; type: string }[];
}
interface Evidence { id: string; title: string; spec: any; fields: QueryResult["fields"]; rows: any[][]; row_count: number; truncated: boolean }
interface Finding { id: string; kind: string; tone: "positive" | "negative" | "neutral" | "warning"; title: string; detail: string; evidence: string[] }
interface Kpi { key: string; label: string; format: "currency" | "number" | "percent"; value: number; previous: number | null; change: number | null; change_kind: "relative" | "points"; lower_is_better?: boolean; evidence: string[] }
interface Breakdown { role: string; column: string; label: string; scope: string; total: number; count: number; rows: { value: unknown; metric: number; share: number | null; previous: number | null; change: number | null }[]; evidence: string[] }
interface SalesReport {
  status: "ready" | "insufficient";
  message?: string;
  metric?: { label: string; format: string; currency: string };
  period?: { granularity: string; data_from: string; data_to: string; current: { label: string }; previous: { label: string } | null; latest_partial: boolean };
  kpis?: Kpi[];
  trend?: { evidence: string; granularity: string };
  breakdowns?: Breakdown[];
  concentration?: { role: string; label: string; distinct: number; top_n: number; top_share: number; evidence: string[] }[];
  targets?: { actual: number; target: number; attainment: number; scope: string; evidence: string[] };
  findings?: Finding[];
  evidence?: Evidence[];
  assumptions?: string[];
  limitations?: string[];
}

const GROUP_LABEL: Record<string, string> = { time: "Time", sales: "Sales", entity: "Business entities", inventory: "Inventory", finance: "Finance" };

interface ModuleInfo { key: string; label: string; status: "implemented" | "experimental" | "planned"; summary: string }
const STATUS_BADGE = {
  implemented: <Badge tone="good">Implemented</Badge>,
  experimental: <Badge tone="warning">Experimental</Badge>,
  planned: <Badge>Planned</Badge>,
};

const REPORT_MODULES = ["sales", "inventory", "finance", "forecasting"]; // modules with a report view (the analyst is the panel above)

export function IntelligenceTab({ d }: { d: Dataset }) {
  const orgId = useOrgId();
  const org = useOrg();
  const currency = (org.data?.organization.settings?.currency as string) || "USD";
  const mods = useQuery<{ modules: ModuleInfo[] }>({ queryKey: ["intel-modules", orgId], queryFn: () => api(`/api/orgs/${orgId}/intelligence/modules`), staleTime: 3_600_000 });
  const sem = useQuery<Semantic>({ queryKey: ["semantic", orgId, d.id, d.current_version?.id], queryFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/semantic`) });
  const [picked, setPicked] = useState<string | null>(null);
  const has = (k: string) => !!sem.data?.roles[k]?.column;
  const guess = has("stock_on_hand") && !has("revenue") ? "inventory" : has("amount_due") || has("budget") || (has("expense") && !has("product")) ? "finance" : "sales";
  const module = picked ?? guess;
  const available = (mods.data?.modules ?? []).filter((m) => m.status !== "planned" && REPORT_MODULES.includes(m.key));
  const planned = (mods.data?.modules ?? []).filter((m) => m.status === "planned");
  const info = mods.data?.modules.find((m) => m.key === module);
  return (
    <div className="space-y-6">
      <AnalystPanel d={d} />
      <RecommendationsCard d={d} />
      <div className="flex flex-wrap items-center gap-3">
        <div role="tablist" aria-label="Intelligence module" className="inline-flex rounded-md border border-line p-0.5">
          {available.map((m) => (
            <button key={m.key} role="tab" aria-selected={module === m.key} onClick={() => setPicked(m.key)}
                    className={clsx("rounded px-3 py-1 text-[13px]", module === m.key ? "bg-subtle font-medium text-ink" : "text-ink-3 hover:text-ink")}>
              {m.label}
            </button>
          ))}
        </div>
        {info && STATUS_BADGE[info.status]}
        <span className="text-[13px] text-ink-3">Calculated from your data with fixed rules. No AI is involved, and every figure links to the query behind it.</span>
      </div>
      {module === "inventory" ? <InventoryModule d={d} currency={currency} /> : module === "finance" ? <FinanceModule d={d} currency={currency} /> : module === "forecasting" ? <ForecastModule d={d} currency={currency} /> : <SalesModule d={d} currency={currency} />}
      <RolesCard d={d} />
      {planned.length > 0 && (
        <Card className="p-4">
          <div className="mb-2 text-[13px] font-medium">Coming later</div>
          <p className="mb-3 text-[12px] text-ink-3">These are planned and not available yet.</p>
          <ul className="grid gap-2 text-[13px] md:grid-cols-2">
            {planned.map((m) => <li key={m.key} className="flex gap-2"><Badge>Planned</Badge><span><span className="text-ink">{m.label}.</span> <span className="text-ink-3">{m.summary}</span></span></li>)}
          </ul>
        </Card>
      )}
    </div>
  );
}

function ReportState({ q, children, hint }: { q: { isLoading: boolean; error: unknown; refetch: () => unknown; data?: { status: string; message?: string } }; children: React.ReactNode; hint: string }) {
  if (q.isLoading) return <div className="grid grid-cols-2 gap-4 md:grid-cols-4">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-24" />)}</div>;
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  if (q.data?.status === "insufficient") return <Callout tone="warning" title="Not enough to analyse yet">{q.data.message} {hint}</Callout>;
  return <>{q.data ? children : null}</>;
}

function SalesModule({ d, currency }: { d: Dataset; currency: string }) {
  const orgId = useOrgId();
  const report = useQuery<SalesReport>({
    queryKey: ["intel-sales", orgId, d.id, d.current_version?.id],
    queryFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/intelligence/sales`),
  });
  return <ReportState q={report} hint='Use "Column roles" below to tell AIDash which column holds revenue.'>{report.data && <SalesReportView r={report.data} currency={currency} />}</ReportState>;
}

function AssumptionsCard({ assumptions = [], limitations = [] }: { assumptions?: string[]; limitations?: string[] }) {
  if (!assumptions.length && !limitations.length) return null;
  return (
    <Card className="p-4 text-[13px]">
      {limitations.length > 0 && (<><div className="mb-1 font-medium">Limitations</div><ul className="mb-3 list-disc space-y-1 pl-5 text-ink-2">{limitations.map((s) => <li key={s}>{s}</li>)}</ul></>)}
      {assumptions.length > 0 && (<><div className="mb-1 font-medium">Assumptions</div><ul className="list-disc space-y-1 pl-5 text-ink-2">{assumptions.map((s) => <li key={s}>{s}</li>)}</ul></>)}
    </Card>
  );
}

function FindingsCard({ findings, evidence }: { findings?: Finding[]; evidence?: Evidence[] }) {
  const ev = useMemo(() => Object.fromEntries((evidence ?? []).map((e) => [e.id, e])), [evidence]);
  if (!findings?.length) return null;
  return (
    <Card>
      <CardHeader title="What needs attention" description="Each finding is calculated from the queries listed under it." />
      <ul className="divide-y divide-line" data-testid="intel-findings">{findings.map((f) => <FindingRow key={f.id} f={f} ev={ev} />)}</ul>
    </Card>
  );
}

function fmtFor(kind: string, currency: string): NumberFormat {
  return kind === "currency" ? { style: "currency", currency } : kind === "percent" ? { style: "percent" } : {};
}

function SalesReportView({ r, currency }: { r: SalesReport; currency: string }) {
  const ev = useMemo(() => Object.fromEntries((r.evidence ?? []).map((e) => [e.id, e])), [r.evidence]);
  const metricFmt = fmtFor(r.metric?.format ?? "number", currency);
  const p = r.period;
  return (
    <>
      {p && (
        <p className="text-[13px] text-ink-2">
          Data from {formatPeriod(p.data_from, "day")} to {formatPeriod(p.data_to, "day")}.{" "}
          {p.previous ? <>Comparing <b className="font-medium text-ink">{p.current.label}</b> with {p.previous.label}.</> : "Not enough complete periods to compare."}
        </p>
      )}
      <div className="grid grid-cols-[repeat(auto-fit,minmax(9.5rem,1fr))] gap-4" data-testid="intel-kpis">
        {r.kpis?.map((k) => <KpiTile key={k.key} k={k} currency={currency} prevLabel={p?.previous?.label} />)}
      </div>
      {r.findings && r.findings.length > 0 && (
        <Card>
          <CardHeader title="What changed" description="Each finding is calculated from the queries listed under it." />
          <ul className="divide-y divide-line" data-testid="intel-findings">
            {r.findings.map((f) => <FindingRow key={f.id} f={f} ev={ev} />)}
          </ul>
        </Card>
      )}
      {r.trend && ev[r.trend.evidence] && <TrendCard e={ev[r.trend.evidence]} label={r.metric?.label ?? "Revenue"} fmt={metricFmt} />}
      <div className="grid gap-4 lg:grid-cols-2">
        {r.breakdowns?.map((b) => <BreakdownCard key={b.role} b={b} fmt={metricFmt} metric={r.metric?.label ?? ""} hasPrev={!!p?.previous} />)}
      </div>
      {(r.concentration?.length || r.targets) && (
        <div className="grid gap-4 md:grid-cols-2">
          {r.concentration?.map((c) => (
            <Card key={c.role} className="p-4">
              <div className="text-[12px] text-ink-3">{c.label} concentration (all data)</div>
              <div className="mt-1 text-2xl font-semibold tabular">{formatNumber(c.top_share, { style: "percent" })}</div>
              <div className="text-[13px] text-ink-2">of {r.metric?.label.toLowerCase()} comes from the top {formatNumber(c.top_n)} of {formatNumber(c.distinct)} {c.label.toLowerCase()} values (top 20%).</div>
            </Card>
          ))}
          {r.targets && "attainment" in r.targets && (
            <Card className="p-4">
              <div className="text-[12px] text-ink-3">Target attainment, {r.targets.scope}</div>
              <div className="mt-1 text-2xl font-semibold tabular">{formatNumber(r.targets.attainment, { style: "percent" })}</div>
              <div className="text-[13px] text-ink-2">{formatNumber(r.targets.actual, metricFmt)} against {formatNumber(r.targets.target, metricFmt)}</div>
            </Card>
          )}
        </div>
      )}
      <AssumptionsCard assumptions={r.assumptions} limitations={r.limitations} />
    </>
  );
}

function KpiTile({ k, currency, prevLabel }: { k: Kpi; currency: string; prevLabel?: string }) {
  const fmt = fmtFor(k.format, currency);
  const ch = k.change;
  const changeText = ch === null || ch === undefined ? null : k.change_kind === "points" ? `${ch > 0 ? "+" : ch < 0 ? "−" : ""}${Math.abs(ch * 100).toFixed(1)} pts` : formatChange(ch);
  const good = ch ? (ch > 0) !== !!k.lower_is_better : null; // rising costs are bad news
  const Icon = ch && ch > 0 ? TrendingUp : TrendingDown;
  return (
    <Card className="p-4">
      <div className="text-[12px] text-ink-3">{k.label}</div>
      <div className="mt-1 text-xl font-semibold tabular">{formatNumber(k.value, fmt)}</div>
      {changeText && (
        <div className="mt-1 text-[12px] text-ink-2">
          <span className="inline-flex items-center gap-1">
            {ch ? <Icon className={clsx("size-3.5", good ? "text-good" : "text-critical")} aria-label={good ? "Better" : "Worse"} /> : null}
            <span className="tabular">{changeText}</span>
          </span>
          <div className="text-ink-3">vs {prevLabel}</div>
        </div>
      )}
    </Card>
  );
}

const TONE_ICON = {
  positive: <TrendingUp className="size-4 text-good" aria-label="Positive" />,
  negative: <TrendingDown className="size-4 text-critical" aria-label="Negative" />,
  warning: <AlertTriangle className="size-4 text-warning" aria-label="Watch" />,
  neutral: <Info className="size-4 text-ink-3" aria-label="Note" />,
};

function FindingRow({ f, ev }: { f: Finding; ev: Record<string, Evidence> }) {
  const [open, setOpen] = useState(false);
  return (
    <li className="px-4 py-3 text-[13px]">
      <div className="flex gap-3">
        <span className="mt-0.5 shrink-0">{TONE_ICON[f.tone]}</span>
        <div className="min-w-0 flex-1">
          <div className="font-medium text-ink">{f.title}</div>
          <div className="text-ink-2">{f.detail}</div>
          <button type="button" className="mt-1 inline-flex items-center gap-1 text-[12px] text-ink-3 hover:text-ink" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
            <ChevronDown className={clsx("size-3.5 transition-transform", open && "rotate-180")} aria-hidden />How this was calculated
          </button>
          {open && <div className="mt-2 space-y-3">{f.evidence.map((id) => ev[id] && <EvidenceView key={id} e={ev[id]} />)}</div>}
        </div>
      </div>
    </li>
  );
}

function describeSpec(spec: any): string {
  const m = (spec.measures ?? []).map((x: any) => `${(x.agg ?? "sum").replace("_", " ")} of ${x.field ?? "rows"}`).join(", ");
  const by = (spec.dimensions ?? []).map((x: any) => x.granularity ? `${x.field} by ${x.granularity}` : x.field).join(", ");
  const f = (spec.filters ?? []).map((x: any) => x.op === "date_range" ? `${x.field} ${x.value.from} to ${x.value.to}` : `${x.field} ${x.op.replace("_", " ")}`).join("; ");
  return [m, by && `grouped by ${by}`, f && `where ${f}`, spec.limit && `top ${spec.limit}`].filter(Boolean).join(" · ");
}

function EvidenceView({ e }: { e: Evidence }) {
  const cols = e.fields.map((f) => f.kind === "dimension" ? f.field : `${(f.agg ?? "sum").replace("_", " ")}(${f.field ?? "rows"})`);
  return (
    <div className="rounded-md border border-line">
      <div className="border-b border-line bg-subtle px-3 py-2">
        <div className="text-[12px] font-medium text-ink">{e.title}</div>
        <div className="text-[12px] text-ink-3">{describeSpec(e.spec)}</div>
      </div>
      <DataTable columns={cols} rows={e.rows.slice(0, 12)} formatters={e.fields.map((f) => (v: unknown) => f.kind === "dimension" ? (f.granularity ? formatPeriod(v, f.granularity) : String(v ?? "(blank)")) : formatNumber(v))} maxHeight={220} />
      {e.row_count > 12 && <div className="px-3 py-1.5 text-[12px] text-ink-3">Showing 12 of {e.row_count}{e.truncated ? "+" : ""} rows.</div>}
    </div>
  );
}

function TrendCard({ e, label, fmt }: { e: Evidence; label: string; fmt: NumberFormat }) {
  const [dark] = useTheme();
  const w: Widget = { id: "intel-trend", type: "line", title: `${label} trend`, query: e.spec, options: { format: fmt, show_legend: e.fields.length > 2 }, layout: { x: 0, y: 0, w: 12, h: 4 } };
  const res: QueryResult = { columns: e.fields.map((f) => f.key), rows: e.rows, fields: e.fields, elapsed_ms: 0, truncated: e.truncated };
  return (
    <Card>
      <CardHeader title={`${label} by ${e.fields[0]?.granularity ?? "period"}`} />
      <div className="h-72 p-2"><ChartBody w={w} r={res} theme={chartTheme(dark)} /></div>
    </Card>
  );
}

function BreakdownCard({ b, fmt, metric, hasPrev }: { b: Breakdown; fmt: NumberFormat; metric: string; hasPrev: boolean }) {
  return (
    <Card>
      <CardHeader title={`${metric} by ${b.label.toLowerCase()}`} description={`${b.scope} · top ${Math.min(10, b.count)} of ${formatNumber(b.count)} · column “${b.column}”`} />
      <table className="w-full text-[13px]">
        <thead className="border-b border-line text-left text-[12px] text-ink-3">
          <tr>
            <th scope="col" className="px-4 py-2 font-medium">{b.label}</th>
            <th scope="col" className="px-4 py-2 text-right font-medium">{metric}</th>
            <th scope="col" className="px-4 py-2 text-right font-medium">Share</th>
            {hasPrev && <th scope="col" className="px-4 py-2 text-right font-medium">Change</th>}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {b.rows.map((x) => (
            <tr key={String(x.value)}>
              <td className="max-w-[16rem] truncate px-4 py-2" title={String(x.value ?? "")}>{x.value === null ? "(blank)" : String(x.value)}</td>
              <td className="px-4 py-2 text-right tabular">{formatNumber(x.metric, fmt)}</td>
              <td className="px-4 py-2 text-right tabular text-ink-2">{formatNumber(x.share, { style: "percent" })}</td>
              {hasPrev && <td className={clsx("px-4 py-2 text-right tabular", x.change !== null && (x.change > 0 ? "text-good" : x.change < 0 ? "text-critical" : ""))}>{x.previous === null ? <span className="text-ink-3">new</span> : formatChange(x.change)}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

/* ------------------------------------------------------------------ business roles */

function RolesCard({ d }: { d: Dataset }) {
  const orgId = useOrgId();
  const { can } = useRole();
  const [open, setOpen] = useState(false);
  const sem = useQuery<Semantic>({ queryKey: ["semantic", orgId, d.id, d.current_version?.id], queryFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/semantic`) });
  const save = useMutation({
    mutationFn: (body: { roles?: Record<string, string | null>; reset?: string[] }) => api(`/api/orgs/${orgId}/datasets/${d.id}/semantic`, { method: "PUT", body: { roles: {}, ...body } }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["semantic", orgId, d.id] });
      for (const k of ["intel-sales", "intel-inventory", "intel-finance", "recommendations"]) queryClient.invalidateQueries({ queryKey: [k, orgId, d.id] });
      toast.success("Column roles saved. The analysis has been recalculated.");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const s = sem.data;
  const mapped = s ? Object.entries(s.roles).filter(([, v]) => v.column) : [];
  const groups = s ? Object.keys(GROUP_LABEL).map((g) => [g, s.catalog.filter((c) => c.group === g)] as const) : [];
  return (
    <Card>
      <CardHeader
        title="Column roles"
        description="How AIDash reads your columns, for example which one is revenue and which is the customer. These were detected automatically; change any that are wrong."
        actions={<Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen((v) => !v)}>{open ? "Hide" : `Review ${mapped.length} roles`}</Button>}
      />
      {sem.error && <div className="p-4"><ErrorState error={sem.error} /></div>}
      {open && s && (
        <div className="space-y-5 p-4" data-testid="roles-editor">
          {groups.map(([g, roles]) => (
            <div key={g}>
              <div className="mb-2 text-[12px] font-medium uppercase tracking-wide text-ink-3">{GROUP_LABEL[g]}</div>
              <div className="grid gap-x-6 gap-y-2 md:grid-cols-2">
                {roles.map((role) => {
                  const cur = s.roles[role.key];
                  const options = s.columns.filter((c) => role.types.includes(c.type));
                  return (
                    <label key={role.key} className="flex items-center gap-2 text-[13px]" title={role.description}>
                      <span className="w-44 shrink-0 text-ink-2">{role.label}</span>
                      <Select aria-label={role.label} disabled={!can("editor") || save.isPending} className="min-w-0 flex-1"
                              value={cur?.column ?? ""}
                              onChange={(e) => save.mutate({ roles: { [role.key]: e.target.value || null } })}>
                        <option value="">— not in this data —</option>
                        {options.map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}
                      </Select>
                      {cur?.source === "user" ? (
                        can("editor") ? <Button size="sm" variant="ghost" onClick={() => save.mutate({ reset: [role.key] })} title="Use automatic detection">Auto</Button> : <Badge>Set</Badge>
                      ) : cur?.column ? <span title="Detected automatically (confidence)"><Badge tone={cur.confidence >= 0.7 ? "neutral" : "warning"}>{Math.round(cur.confidence * 100)}%</Badge></span> : <span className="w-10" />}
                    </label>
                  );
                })}
              </div>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

/* ------------------------------------------------------------------ inventory */

interface InvItem { product: unknown; on_hand: number; unit_cost: number | null; value: number | null; category?: unknown; supplier?: unknown; last_activity: string | null; days_since_activity: number | null; demand_per_day: number | null; cover_days: number | null; lead_days?: number; suggested_qty?: number; suggested_cost?: number | null }
interface InventoryReport {
  status: "ready" | "insufficient";
  message?: string;
  as_of?: string;
  measure?: "value" | "units";
  demand?: { from: string; to: string; window_days: number; matched_items: number; items: number } | null;
  kpis?: { key: string; label: string; format: "currency" | "number"; value: number }[];
  ageing?: { basis: string; buckets: { label: string; items: number; units: number; value: number }[]; undated_items: number };
  dead_stock?: InvItem[];
  slow_stock?: InvItem[];
  stockout_risk?: InvItem[];
  overstock?: InvItem[];
  reorder?: InvItem[];
  abc?: { basis: string; classes: { class: string; items: number; share: number }[] };
  findings?: Finding[];
  evidence?: Evidence[];
  assumptions?: string[];
  limitations?: string[];
}

function InventoryModule({ d, currency }: { d: Dataset; currency: string }) {
  const orgId = useOrgId();
  const report = useQuery<InventoryReport>({
    queryKey: ["intel-inventory", orgId, d.id, d.current_version?.id],
    queryFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/intelligence/inventory`),
  });
  const r = report.data;
  const money: NumberFormat = r?.measure === "value" ? { style: "currency", currency } : {};
  return (
    <ReportState q={report} hint='Use "Column roles" below to mark the product and stock-on-hand columns.'>
      {r && (
        <div className="space-y-6" data-testid="inventory-report">
          <DemandLink d={d} r={r} />
          <div className="grid grid-cols-[repeat(auto-fit,minmax(9.5rem,1fr))] gap-4" data-testid="intel-kpis">
            {r.kpis?.map((k) => (
              <Card key={k.key} className="p-4">
                <div className="text-[12px] text-ink-3">{k.label}</div>
                <div className="mt-1 text-xl font-semibold tabular">{formatNumber(k.value, k.format === "currency" ? { style: "currency", currency } : { decimals: k.key === "turnover" ? 1 : 0 })}</div>
              </Card>
            ))}
          </div>
          <FindingsCard findings={r.findings} evidence={r.evidence} />
          {r.reorder && r.reorder.length > 0 && (
            <ItemTable title="Reorder suggestions" description="Suggestions for review. Nothing is ordered automatically." items={r.reorder} money={money}
                       cols={["on_hand", "demand_per_day", "cover_days", "lead_days", "suggested_qty", "suggested_cost"]} testId="reorder-table" />
          )}
          {r.ageing && <AgeingCard a={r.ageing} money={money} measure={r.measure ?? "units"} />}
          <div className="grid gap-4 lg:grid-cols-2">
            {r.dead_stock && r.dead_stock.length > 0 && <ItemTable title="Dead stock" description="No movement for more than 180 days" items={r.dead_stock} money={money} cols={["on_hand", "value", "days_since_activity"]} />}
            {r.slow_stock && r.slow_stock.length > 0 && <ItemTable title="Slow-moving stock" description="91–180 days without movement" items={r.slow_stock} money={money} cols={["on_hand", "value", "days_since_activity"]} />}
            {r.overstock && r.overstock.length > 0 && <ItemTable title="Overstock" description="More than 180 days of current demand on hand" items={r.overstock} money={money} cols={["on_hand", "value", "cover_days"]} />}
            {r.abc && (
              <Card>
                <CardHeader title="ABC classes" description={`By ${r.abc.basis}`} />
                <table className="w-full text-[13px]"><tbody className="divide-y divide-line">
                  {r.abc.classes.map((c) => <tr key={c.class}><td className="px-4 py-2 font-medium">{c.class}</td><td className="px-4 py-2 text-right tabular">{formatNumber(c.items)} items</td><td className="px-4 py-2 text-right tabular text-ink-2">{formatNumber(c.share, { style: "percent" })}</td></tr>)}
                </tbody></table>
              </Card>
            )}
          </div>
          <AssumptionsCard assumptions={r.assumptions} limitations={r.limitations} />
        </div>
      )}
    </ReportState>
  );
}

const ITEM_COL: Record<string, string> = { on_hand: "On hand", value: "Value", days_since_activity: "Days idle", demand_per_day: "Sold / day", cover_days: "Days of cover", lead_days: "Lead time", suggested_qty: "Suggested qty", suggested_cost: "Est. cost" };

function ItemTable({ title, description, items, cols, money, testId }: { title: string; description: string; items: InvItem[]; cols: (keyof InvItem)[]; money: NumberFormat; testId?: string }) {
  const fmt = (k: keyof InvItem, v: unknown) => v === null || v === undefined ? "—" : k === "value" || k === "suggested_cost" ? formatNumber(v, money.style ? money : {}) : k === "demand_per_day" ? formatNumber(v, { decimals: 1 }) : formatNumber(v, { decimals: 0 });
  return (
    <Card data-testid={testId}>
      <CardHeader title={title} description={`${description} · ${items.length} item${items.length === 1 ? "" : "s"}`} />
      <div className="max-h-80 overflow-auto">
        <table className="w-full text-[13px]">
          <thead className="sticky top-0 border-b border-line bg-panel text-left text-[12px] text-ink-3">
            <tr><th scope="col" className="px-4 py-2 font-medium">Item</th>{cols.map((c) => <th key={c} scope="col" className="px-4 py-2 text-right font-medium">{ITEM_COL[c]}</th>)}</tr>
          </thead>
          <tbody className="divide-y divide-line">
            {items.slice(0, 50).map((it) => (
              <tr key={String(it.product)}>
                <td className="max-w-[14rem] truncate px-4 py-2" title={String(it.product)}>{String(it.product)}</td>
                {cols.map((c) => <td key={c} className="px-4 py-2 text-right tabular">{fmt(c, it[c])}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function AgeingCard({ a, money, measure }: { a: NonNullable<InventoryReport["ageing"]>; money: NumberFormat; measure: "value" | "units" }) {
  const [dark] = useTheme();
  const fill = chartTheme(dark).series[0];
  const max = Math.max(...a.buckets.map((b) => (measure === "value" ? b.value : b.units)), 1);
  return (
    <Card>
      <CardHeader title="Stock ageing" description={`Days since ${a.basis}${a.undated_items ? ` · ${a.undated_items} items without a date not shown` : ""}`} />
      <table className="w-full text-[13px]">
        <thead className="border-b border-line text-left text-[12px] text-ink-3"><tr><th scope="col" className="px-4 py-2 font-medium">Age</th><th scope="col" className="px-4 py-2 font-medium">{measure === "value" ? "Stock value" : "Units"}</th><th scope="col" className="px-4 py-2 text-right font-medium">Items</th></tr></thead>
        <tbody className="divide-y divide-line">
          {a.buckets.map((b) => {
            const v = measure === "value" ? b.value : b.units;
            return (
              <tr key={b.label}>
                <td className="w-36 px-4 py-2 text-ink-2">{b.label}</td>
                <td className="px-4 py-2">
                  <div className="flex items-center gap-2">
                    <div className="h-2.5 rounded-r-[4px]" style={{ background: fill, width: `${Math.max((v / max) * 70, v > 0 ? 1 : 0)}%` }} aria-hidden />
                    <span className="tabular">{formatNumber(v, measure === "value" ? money : {})}</span>
                  </div>
                </td>
                <td className="px-4 py-2 text-right tabular">{formatNumber(b.items)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Card>
  );
}

function DemandLink({ d, r }: { d: Dataset; r: InventoryReport }) {
  const orgId = useOrgId();
  const { can } = useRole();
  const list = useQuery<{ datasets: Dataset[] }>({ queryKey: ["datasets", orgId], queryFn: () => api(`/api/orgs/${orgId}/datasets`) });
  const sem = useQuery<Semantic & { links?: { demand_dataset_id?: string } }>({ queryKey: ["semantic", orgId, d.id, d.current_version?.id], queryFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/semantic`) });
  const link = useMutation({
    mutationFn: (id: string) => api(`/api/orgs/${orgId}/datasets/${d.id}/semantic`, { method: "PUT", body: id ? { roles: {}, demand_dataset_id: id } : { roles: {}, clear_demand_dataset: true } }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["semantic", orgId, d.id] });
      queryClient.invalidateQueries({ queryKey: ["intel-inventory", orgId, d.id] });
      queryClient.invalidateQueries({ queryKey: ["recommendations", orgId, d.id] });
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const current = sem.data?.links?.demand_dataset_id ?? "";
  return (
    <Card className="flex flex-wrap items-center gap-3 p-4 text-[13px]">
      <div className="min-w-0 flex-1">
        <div className="font-medium">Sales data for demand</div>
        <div className="text-ink-3">
          {r.demand ? `Using sales from ${formatPeriod(r.demand.from, "day")} to ${formatPeriod(r.demand.to, "day")}; ${r.demand.matched_items} of ${r.demand.items} items matched by product code.`
            : "Link a dataset of sales or stock issues (product, quantity and date) to calculate days of cover, stock-out risk and reorder suggestions."}
        </div>
      </div>
      <Select aria-label="Sales dataset for demand" className="w-64" disabled={!can("editor") || link.isPending} value={current} onChange={(e) => link.mutate(e.target.value)}>
        <option value="">{current ? "— unlink —" : "— none —"}</option>
        {list.data?.datasets.filter((x) => x.id !== d.id && x.current_version).map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
      </Select>
    </Card>
  );
}

/* ------------------------------------------------------------------ finance */

interface FinanceReport {
  status: "ready" | "insufficient";
  message?: string;
  skipped?: Record<string, string>;
  pnl?: { kpis: Kpi[]; scope: string; period?: { granularity: string; current: { label: string }; previous: { label: string }; latest_partial: boolean }; trend?: { evidence: string; granularity: string } };
  expenses?: { column: string; scope: string; total: number; rows: { value: unknown; amount: number; share: number | null; previous: number | null; change: number | null }[] };
  budget?: { kind: string; budget: number; actual: number; variance: number; variance_pct: number | null; by?: string; lines?: { value: unknown; budget: number; actual: number; variance: number; variance_pct: number | null }[] };
  ageing?: { as_of: string; total: number; open_items: number; overdue: number; overdue_share: number | null; buckets: { label: string; amount: number; count: number }[]; top_overdue?: { value: unknown; amount: number }[] };
  findings?: Finding[];
  evidence?: Evidence[];
  assumptions?: string[];
  limitations?: string[];
}

function FinanceModule({ d, currency }: { d: Dataset; currency: string }) {
  const orgId = useOrgId();
  const report = useQuery<FinanceReport>({
    queryKey: ["intel-finance", orgId, d.id, d.current_version?.id],
    queryFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/intelligence/finance`),
  });
  const r = report.data;
  const money: NumberFormat = { style: "currency", currency };
  const ev = useMemo(() => Object.fromEntries((r?.evidence ?? []).map((e) => [e.id, e])), [r?.evidence]);
  const [dark] = useTheme();
  const fill = chartTheme(dark).series[0];
  return (
    <ReportState q={report} hint='Use "Column roles" below to mark revenue, expense, budget or amount-outstanding columns.'>
      {r && (
        <div className="space-y-6" data-testid="finance-report">
          {r.pnl && (
            <>
              <p className="text-[13px] text-ink-2">{r.pnl.period ? <>Comparing <b className="font-medium text-ink">{r.pnl.period.current.label}</b> with {r.pnl.period.previous.label}.</> : `Totals for ${r.pnl.scope}.`}</p>
              <div className="grid grid-cols-[repeat(auto-fit,minmax(9.5rem,1fr))] gap-4" data-testid="intel-kpis">
                {r.pnl.kpis.map((k) => <KpiTile key={k.key} k={k} currency={currency} prevLabel={r.pnl?.period?.previous.label} />)}
              </div>
            </>
          )}
          <FindingsCard findings={r.findings} evidence={r.evidence} />
          {r.pnl?.trend && ev[r.pnl.trend.evidence] && <TrendCard e={ev[r.pnl.trend.evidence]} label="Income and expenses" fmt={money} />}
          <div className="grid gap-4 lg:grid-cols-2">
            {r.expenses && (
              <Card>
                <CardHeader title="Expenses by category" description={`${r.expenses.scope} · column “${r.expenses.column}”`} />
                <SimpleTable head={["Category", "Amount", "Share", ...(r.pnl?.period ? ["Change"] : [])]}
                             rows={r.expenses.rows.map((x) => [String(x.value ?? "(blank)"), formatNumber(x.amount, money), formatNumber(x.share, { style: "percent" }), ...(r.pnl?.period ? [x.previous === null ? "new" : formatChange(x.change)] : [])])} />
              </Card>
            )}
            {r.budget && (
              <Card data-testid="budget-card">
                <CardHeader title="Budget vs actual" description={`Actual ${formatNumber(r.budget.actual, money)} against budget ${formatNumber(r.budget.budget, money)} (${formatChange(r.budget.variance_pct)})`} />
                {r.budget.lines && <SimpleTable head={[r.budget.by ?? "Line", "Budget", "Actual", "Variance"]}
                                                rows={r.budget.lines.map((x) => [String(x.value ?? "(blank)"), formatNumber(x.budget, money), formatNumber(x.actual, money), `${formatNumber(x.variance, money)} (${formatChange(x.variance_pct)})`])} />}
              </Card>
            )}
            {r.ageing && (
              <Card data-testid="ageing-card">
                <CardHeader title="Outstanding balances by age" description={`As of ${formatPeriod(r.ageing.as_of, "day")} · ${formatNumber(r.ageing.open_items)} open items · ${formatNumber(r.ageing.overdue_share, { style: "percent" })} overdue`} />
                <table className="w-full text-[13px]">
                  <tbody className="divide-y divide-line">
                    {r.ageing.buckets.map((b) => (
                      <tr key={b.label}>
                        <td className="w-44 px-4 py-2 text-ink-2">{b.label}</td>
                        <td className="px-4 py-2"><div className="flex items-center gap-2"><div className="h-2.5 rounded-r-[4px]" style={{ background: fill, width: `${r.ageing!.total ? Math.max((b.amount / r.ageing!.total) * 70, b.amount > 0 ? 1 : 0) : 0}%` }} aria-hidden /><span className="tabular">{formatNumber(b.amount, money)}</span></div></td>
                        <td className="px-4 py-2 text-right tabular text-ink-3">{formatNumber(b.count)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </Card>
            )}
            {r.ageing?.top_overdue && r.ageing.top_overdue.length > 0 && (
              <Card>
                <CardHeader title="Largest overdue balances" />
                <SimpleTable head={["Name", "Overdue"]} rows={r.ageing.top_overdue.map((x) => [String(x.value ?? "(blank)"), formatNumber(x.amount, money)])} />
              </Card>
            )}
          </div>
          {r.skipped && Object.keys(r.skipped).length > 0 && (
            <Card className="p-4 text-[13px]"><div className="mb-1 font-medium">Not shown for this data</div><ul className="list-disc space-y-1 pl-5 text-ink-2">{Object.entries(r.skipped).map(([k, v]) => <li key={k}>{v}</li>)}</ul></Card>
          )}
          <AssumptionsCard assumptions={r.assumptions} limitations={r.limitations} />
        </div>
      )}
    </ReportState>
  );
}

function SimpleTable({ head, rows }: { head: string[]; rows: string[][] }) {
  return (
    <table className="w-full text-[13px]">
      <thead className="border-b border-line text-left text-[12px] text-ink-3"><tr>{head.map((h, i) => <th key={h} scope="col" className={clsx("px-4 py-2 font-medium", i > 0 && "text-right")}>{h}</th>)}</tr></thead>
      <tbody className="divide-y divide-line">{rows.map((r, j) => <tr key={j}>{r.map((c, i) => <td key={i} className={clsx("px-4 py-2", i > 0 ? "text-right tabular" : "max-w-[16rem] truncate")}>{c}</td>)}</tr>)}</tbody>
    </table>
  );
}

/* ------------------------------------------------------------------ AI analyst (experimental) */

interface AnalystEvidence { id: string; kind: "query" | "module"; title: string; spec?: any; fields?: QueryResult["fields"]; rows?: any[][]; truncated?: boolean; module?: string; cited: boolean }
interface AnalystCalc { id: string; op: string; inputs: number[]; result: number; label: string; operands: any[]; cited: boolean }
interface AnalystAnswer { status: "answered" | "unverified" | "incomplete" | "declined"; answer: string; followups: string[]; evidence: AnalystEvidence[]; calculations: AnalystCalc[]; unverified?: string[]; model: string; elapsed_ms: number }
interface Turn { question: string; answer?: AnalystAnswer; error?: string }

const OP_LABEL: Record<string, string> = { percent_change: "percent change", difference: "difference", ratio: "ratio", share: "share", sum: "sum", average: "average" };

function AnalystPanel({ d }: { d: Dataset }) {
  const orgId = useOrgId();
  const org = useOrg();
  const { can } = useRole();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [q, setQ] = useState("");
  const caps = org.data?.capabilities;
  const on = !!org.data?.organization.settings?.ai_analyst;
  const ask = useMutation({
    mutationFn: (question: string) => api<AnalystAnswer>(`/api/orgs/${orgId}/datasets/${d.id}/analyst`, {
      body: { question, history: turns.filter((t) => t.answer?.status === "answered").slice(-4).flatMap((t) => [{ role: "user", text: t.question }, { role: "assistant", text: t.answer!.answer }]) },
    }),
    onMutate: (question) => setTurns((t) => [...t, { question }]),
    onSuccess: (answer) => setTurns((t) => t.map((x, i) => (i === t.length - 1 ? { ...x, answer } : x))),
    onError: (e) => setTurns((t) => t.map((x, i) => (i === t.length - 1 ? { ...x, error: errorMessage(e) } : x))),
  });
  const submit = (text: string) => { const v = text.trim(); if (v.length >= 2 && !ask.isPending) { ask.mutate(v); setQ(""); } };
  return (
    <Card data-testid="analyst-panel">
      <CardHeader
        title={<span className="inline-flex items-center gap-2"><Sparkles className="size-4 text-ink-3" aria-hidden />Ask about this data <Badge tone="warning">Experimental</Badge></span>}
        description="The AI can only run validated, read-only queries on this dataset. Every figure in an answer is checked against those query results."
      />
      <div className="space-y-4 p-4">
        {caps && !caps.ai_analyst ? (
          <Callout tone="info" title="Not available on this server">The AI analyst needs an Anthropic API key on the server. The sales, inventory and finance analysis below does not use AI.</Callout>
        ) : !on ? (
          <Callout tone="info" title="Turned off for this organization">{can("admin") ? "Turn it on in Settings → Sharing & AI." : "An admin can turn it on in Settings → Sharing & AI."}</Callout>
        ) : (
          <>
            {turns.map((t, i) => <TurnView key={i} t={t} onFollow={submit} pending={ask.isPending && i === turns.length - 1} />)}
            <form className="flex items-end gap-2" onSubmit={(e) => { e.preventDefault(); submit(q); }}>
              <Textarea aria-label="Question" rows={2} maxLength={2000} placeholder="e.g. Which region grew fastest last quarter?" value={q} onChange={(e) => setQ(e.target.value)}
                        onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(q); } }} className="min-h-0 flex-1" />
              <Button type="submit" variant="primary" icon={<Send className="size-3.5" />} loading={ask.isPending} disabled={q.trim().length < 2}>Ask</Button>
            </form>
          </>
        )}
      </div>
    </Card>
  );
}

function TurnView({ t, onFollow, pending }: { t: Turn; onFollow: (q: string) => void; pending: boolean }) {
  const [open, setOpen] = useState<string | null>(null);
  const a = t.answer;
  const evById = useMemo(() => Object.fromEntries((a?.evidence ?? []).map((e) => [e.id, e])), [a]);
  const calcById = useMemo(() => Object.fromEntries((a?.calculations ?? []).map((c) => [c.id, c])), [a]);
  return (
    <div className="space-y-2 text-[13px]" data-testid="analyst-turn">
      <div className="ml-auto w-fit max-w-[85%] rounded-lg bg-subtle px-3 py-2 text-ink">{t.question}</div>
      {pending && !a && !t.error && <div className="flex items-center gap-2 text-ink-3"><Skeleton className="h-3 w-40" />Running queries…</div>}
      {t.error && <Callout tone="critical">{t.error}</Callout>}
      {a && (
        <div className="space-y-2">
          {a.status === "answered" ? (
            <AnswerText text={a.answer} onCite={(id) => setOpen(open === id ? null : id)} />
          ) : (
            <Callout tone="warning" title={a.status === "unverified" ? "Answer withheld" : a.status === "declined" ? "Can't help with that" : "Incomplete"}>
              {a.answer}{a.unverified?.length ? ` Unverified figures: ${a.unverified.join(", ")}.` : ""}
            </Callout>
          )}
          {open && (evById[open] || calcById[open]) && (
            <div>{evById[open] ? <AnalystEvidenceView e={evById[open]} /> : <CalcView c={calcById[open]} />}</div>
          )}
          {(a.evidence.length > 0 || a.calculations.length > 0) && (
            <details className="text-[12px] text-ink-3" open={a.status !== "answered"}>
              <summary className="cursor-pointer hover:text-ink">{a.evidence.length} quer{a.evidence.length === 1 ? "y" : "ies"}{a.calculations.length ? `, ${a.calculations.length} calculation${a.calculations.length === 1 ? "" : "s"}` : ""} · how this answer was produced</summary>
              <div className="mt-2 space-y-2">
                {a.evidence.map((e) => <AnalystEvidenceView key={e.id} e={e} />)}
                {a.calculations.map((c) => <CalcView key={c.id} c={c} />)}
              </div>
            </details>
          )}
          {a.followups.length > 0 && (
            <div className="flex flex-wrap gap-2">{a.followups.map((f) => <button key={f} type="button" className="rounded-full border border-line px-2.5 py-1 text-[12px] text-ink-2 hover:bg-subtle" onClick={() => onFollow(f)}>{f}</button>)}</div>
          )}
        </div>
      )}
    </div>
  );
}

/** Renders the model's text as plain text (no HTML): paragraphs, "- " bullets, **bold**, and [e1]/[c1] citations. */
function AnswerText({ text, onCite }: { text: string; onCite: (id: string) => void }) {
  const inline = (line: string) => line.split(/(\*\*[^*]+\*\*|\[(?:e|c)\d+\])/g).map((part, i) => {
    const cite = /^\[((?:e|c)\d+)\]$/.exec(part);
    if (cite) return <button key={i} type="button" onClick={() => onCite(cite[1])} className="mx-0.5 rounded bg-subtle px-1 font-mono text-[11px] text-ink-2 hover:text-ink" title="Show the query behind this figure">{cite[1]}</button>;
    if (part.startsWith("**") && part.endsWith("**")) return <strong key={i} className="font-medium text-ink">{part.slice(2, -2)}</strong>;
    return part;
  });
  const blocks: React.ReactNode[] = [];
  let bullets: string[] = [];
  const flush = () => { if (bullets.length) { blocks.push(<ul key={blocks.length} className="list-disc space-y-1 pl-5">{bullets.map((b, i) => <li key={i}>{inline(b)}</li>)}</ul>); bullets = []; } };
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    const m = /^(?:[-•*]|\d+\.)\s+(.*)$/.exec(line);
    if (m) bullets.push(m[1]);
    else { flush(); if (line) blocks.push(<p key={blocks.length}>{inline(line.replace(/^#+\s*/, ""))}</p>); }
  }
  flush();
  return <div className="space-y-2 text-ink-2" data-testid="analyst-answer">{blocks}</div>;
}

function AnalystEvidenceView({ e }: { e: AnalystEvidence }) {
  if (e.kind === "query" && e.fields && e.rows) return <EvidenceView e={{ id: e.id, title: `${e.id} · ${e.title}`, spec: e.spec, fields: e.fields, rows: e.rows, row_count: e.rows.length, truncated: !!e.truncated }} />;
  return <div className="rounded-md border border-line px-3 py-2 text-[12px]"><span className="font-medium text-ink">{e.id} · {e.title}</span> <span className="text-ink-3">(the platform's {e.module} analysis shown above)</span></div>;
}

function CalcView({ c }: { c: AnalystCalc }) {
  const pct = ["percent_change", "ratio", "share"].includes(c.op);
  const refs = c.operands.map((o) => (o.calc ? o.calc : `${o.evidence} row ${Number(o.row) + 1}, col ${Number(o.column) + 1}`));
  return (
    <div className="rounded-md border border-line px-3 py-2 text-[12px]">
      <span className="font-medium text-ink">{c.id} · {c.label}</span>
      <div className="text-ink-3">{OP_LABEL[c.op] ?? c.op} of {c.inputs.map((v, i) => `${formatNumber(v)} (${refs[i]})`).join(", ")} = <span className="tabular text-ink">{pct ? formatNumber(c.result, { style: "percent", decimals: 2 }) : formatNumber(c.result)}</span></div>
    </div>
  );
}

/* ------------------------------------------------------------------ recommendations */

interface Rec {
  key: string; module: string; title: string; status: "open" | "accepted" | "dismissed" | "done";
  finding: { title: string; detail: string } | null; impact: { summary: string; amount: number | null; kind: string };
  action: string; confidence: { level: "low" | "medium" | "high"; reasons: string[] }; assumptions: string[];
  records: { title: string; columns: string[]; rows: Record<string, unknown>[] } | null;
  evidence_items: Evidence[]; decision?: { note: string; at: string };
}

const CONF_TONE = { high: "good", medium: "neutral", low: "warning" } as const;
const STATUS_LABEL = { open: "Open", accepted: "Accepted", dismissed: "Dismissed", done: "Done" } as const;

function RecommendationsCard({ d }: { d: Dataset }) {
  const orgId = useOrgId();
  const q = useQuery<{ recommendations: Rec[]; note: string }>({
    queryKey: ["recommendations", orgId, d.id, d.current_version?.id],
    queryFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/recommendations`),
  });
  const recs = q.data?.recommendations ?? [];
  const open = recs.filter((r) => r.status === "open");
  const [showClosed, setShowClosed] = useState(false);
  if (q.isLoading) return <Skeleton className="h-24" />;
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  return (
    <Card data-testid="recommendations">
      <CardHeader
        title={<span className="inline-flex items-center gap-2">Recommendations <Badge tone="good">Implemented</Badge></span>}
        description={q.data?.note}
        actions={recs.length > open.length ? <Button size="sm" variant="ghost" onClick={() => setShowClosed((v) => !v)}>{showClosed ? "Hide decided" : `Show ${recs.length - open.length} decided`}</Button> : undefined}
      />
      {!recs.length ? (
        <p className="p-4 text-[13px] text-ink-3">No recommendations: nothing in this data meets the thresholds, or the columns needed aren't mapped yet.</p>
      ) : (
        <ul className="divide-y divide-line">{(showClosed ? recs : open).map((r) => <RecRow key={r.key} r={r} d={d} />)}</ul>
      )}
    </Card>
  );
}

function RecRow({ r, d }: { r: Rec; d: Dataset }) {
  const orgId = useOrgId();
  const { can } = useRole();
  const [expanded, setExpanded] = useState(false);
  const [note, setNote] = useState(r.decision?.note ?? "");
  const decide = useMutation({
    mutationFn: (status: string) => api(`/api/orgs/${orgId}/datasets/${d.id}/recommendations/decision`, { method: "PUT", body: { key: r.key, status, note } }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["recommendations", orgId, d.id] }),
    onError: (e) => toast.error(errorMessage(e)),
  });
  const nav = useNavigate();
  const p = useOrgPath();
  const draft = useMutation({
    mutationFn: () => api<{ action: { id: string } }>(`/api/orgs/${orgId}/datasets/${d.id}/recommendations/action`, { body: { key: r.key } }),
    onSuccess: (res) => {
      queryClient.invalidateQueries({ queryKey: ["recommendations", orgId, d.id] });
      queryClient.invalidateQueries({ queryKey: ["actions", orgId] });
      nav(p(`/actions?open=${res.action.id}`));
    },
    onError: (e) => {
      const existing = e instanceof ApiError ? (e.detail as { action_id?: string } | undefined)?.action_id : undefined;
      if (existing) nav(p(`/actions?open=${existing}`));
      else toast.error(errorMessage(e));
    },
  });
  const fmtCell = (v: unknown) => (typeof v === "number" ? formatNumber(v, { decimals: Math.abs(v) < 10 && !Number.isInteger(v) ? 2 : 0 }) : v === null || v === undefined ? "—" : String(v));
  return (
    <li className="px-4 py-3 text-[13px]" data-testid="rec-row">
      <div className="flex flex-wrap items-start gap-2">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-ink">{r.title}</span>
            <Badge>{r.module}</Badge>
            <span title={r.confidence.reasons.join(" ")}><Badge tone={CONF_TONE[r.confidence.level]}>{r.confidence.level} confidence</Badge></span>
            {r.status !== "open" && <Badge tone="accent">{STATUS_LABEL[r.status]}</Badge>}
          </div>
          <div className="text-ink-2">{r.impact.summary}</div>
        </div>
        <Button size="sm" variant="ghost" aria-expanded={expanded} onClick={() => setExpanded((v) => !v)}>{expanded ? "Less" : "Details"}</Button>
      </div>
      {expanded && (
        <div className="mt-3 space-y-3 border-l-2 border-line pl-3">
          {r.finding && <div><div className="text-[12px] font-medium text-ink-3">Finding</div><div>{r.finding.title}. <span className="text-ink-2">{r.finding.detail}</span></div></div>}
          <div><div className="text-[12px] font-medium text-ink-3">Recommended action</div><div>{r.action}</div></div>
          <div><div className="text-[12px] font-medium text-ink-3">Why this confidence</div><ul className="list-disc pl-5 text-ink-2">{r.confidence.reasons.map((x) => <li key={x}>{x}</li>)}</ul></div>
          {r.assumptions.length > 0 && <div><div className="text-[12px] font-medium text-ink-3">Assumptions and limitations</div><ul className="list-disc pl-5 text-ink-2">{r.assumptions.map((x) => <li key={x}>{x}</li>)}</ul></div>}
          {r.records && r.records.rows.length > 0 && (
            <div>
              <div className="mb-1 text-[12px] font-medium text-ink-3">{r.records.title}</div>
              <DataTable columns={r.records.columns.map((c) => ITEM_COL[c] ?? c.replace(/_/g, " "))} rows={r.records.rows.slice(0, 20).map((x) => r.records!.columns.map((c) => x[c]))} formatters={r.records.columns.map(() => fmtCell)} maxHeight={260} />
            </div>
          )}
          {r.evidence_items.length > 0 && (
            <details><summary className="cursor-pointer text-[12px] text-ink-3 hover:text-ink">Evidence: {r.evidence_items.length} quer{r.evidence_items.length === 1 ? "y" : "ies"}</summary>
              <div className="mt-2 space-y-2">{r.evidence_items.map((e) => <EvidenceView key={e.id} e={e} />)}</div>
            </details>
          )}
          {can("editor") && (
            <div className="flex flex-wrap items-center gap-2">
              <input aria-label="Decision note" className="h-8 min-w-48 flex-1 rounded-md border border-line bg-panel px-2 text-[13px]" placeholder="Note (optional)" value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} />
              {r.status === "open" ? (
                <>
                  <Button size="sm" variant="primary" loading={draft.isPending} onClick={() => draft.mutate()}>Draft action</Button>
                  <Button size="sm" loading={decide.isPending} onClick={() => decide.mutate("accepted")}>Accept</Button>
                  <Button size="sm" loading={decide.isPending} onClick={() => decide.mutate("dismissed")}>Dismiss</Button>
                </>
              ) : (
                <>
                  {r.status === "accepted" && <Button size="sm" loading={draft.isPending} onClick={() => draft.mutate()}>Draft action</Button>}
                  {r.status === "accepted" && <Button size="sm" variant="primary" loading={decide.isPending} onClick={() => decide.mutate("done")}>Mark done</Button>}
                  <Button size="sm" variant="ghost" loading={decide.isPending} onClick={() => decide.mutate("open")}>Reopen</Button>
                </>
              )}
            </div>
          )}
        </div>
      )}
    </li>
  );
}

/* ------------------------------------------------------------------ forecasting */

interface FPoint { period: string; label: string; value: number; low?: number; high?: number }
interface ForecastReport {
  status: "ready" | "insufficient"; message?: string; available_metrics: string[];
  metric?: { key: string; label: string; column: string }; granularity?: string; horizon?: number;
  method?: string; method_description?: string; interval?: number; reliability?: "good" | "moderate" | "low"; reliability_reason?: string;
  accuracy?: { mape: number | null; mae: number; mase: number | null; backtest_predictions: number; origins: number };
  compared?: { method: string; description: string; mae: number; mape: number | null }[];
  history?: FPoint[]; points?: FPoint[]; anomalies?: { period: string; label: string; value: number; expected: number; direction: string }[];
  assumptions?: string[]; limitations?: string[];
}
const METRIC_LABEL: Record<string, string> = { revenue: "Revenue", quantity: "Units sold", orders: "Orders", expense: "Expenses" };
const METHOD_LABEL: Record<string, string> = { naive: "Naive (last value)", seasonal_naive: "Seasonal naive", moving_average: "Moving average", holt: "Holt linear trend", holt_winters: "Holt-Winters seasonal" };

function ForecastModule({ d, currency }: { d: Dataset; currency: string }) {
  const orgId = useOrgId();
  const [metric, setMetric] = useState("revenue");
  const [horizon, setHorizon] = useState(6);
  const [gran, setGran] = useState("");
  const q = useQuery<ForecastReport>({
    queryKey: ["intel-forecast", orgId, d.id, d.current_version?.id, metric, horizon, gran],
    queryFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/forecast?metric=${metric}&horizon=${horizon}${gran ? `&granularity=${gran}` : ""}`),
  });
  const r = q.data;
  const money: NumberFormat = metric === "revenue" || metric === "expense" ? { style: "currency", currency } : {};
  const metrics = r?.available_metrics?.length ? r.available_metrics : ["revenue"];
  return (
    <div className="space-y-6" data-testid="forecast-report">
      <div className="flex flex-wrap items-center gap-2 text-[13px]">
        <Select aria-label="Metric to forecast" className="w-40" value={metric} onChange={(e) => setMetric(e.target.value)}>{metrics.map((m) => <option key={m} value={m}>{METRIC_LABEL[m] ?? m}</option>)}</Select>
        <Select aria-label="Period" className="w-36" value={gran} onChange={(e) => setGran(e.target.value)}>
          <option value="">Auto period</option><option value="day">Daily</option><option value="week">Weekly</option><option value="month">Monthly</option><option value="quarter">Quarterly</option>
        </Select>
        <Select aria-label="Horizon" className="w-44" value={String(horizon)} onChange={(e) => setHorizon(Number(e.target.value))}>{[3, 6, 12].map((h) => <option key={h} value={h}>{h} periods ahead</option>)}</Select>
      </div>
      {q.isLoading ? <Skeleton className="h-72" /> : q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : r?.status !== "ready" ? (
        <Callout tone="warning" title="Not enough history to forecast">{r?.message}</Callout>
      ) : (
        <>
          <Callout tone={r.reliability === "good" ? "good" : r.reliability === "moderate" ? "info" : "warning"}
                   title={`${r.reliability === "good" ? "Good" : r.reliability === "moderate" ? "Moderate" : "Low"} reliability: ${METHOD_LABEL[r.method!] ?? r.method}`}>
            {r.method_description} Chosen because it had the smallest error when tested on past periods: {r.reliability_reason}. This is an estimate, not a certainty. The band shows an approximate {Math.round((r.interval ?? 0.8) * 100)}% range.
          </Callout>
          <ForecastChart r={r} fmt={money} />
          <div className="grid gap-4 lg:grid-cols-2">
            <Card>
              <CardHeader title="Forecast" description={`${r.metric?.label} (column “${r.metric?.column}”), next ${r.horizon} ${r.granularity}s`} />
              <SimpleTable head={["Period", "Forecast", "Low", "High"]} rows={(r.points ?? []).map((p) => [p.label, formatNumber(p.value, money), formatNumber(p.low, money), formatNumber(p.high, money)])} />
            </Card>
            <Card>
              <CardHeader title="Methods compared" description={`Backtest: ${r.accuracy?.backtest_predictions} past predictions from ${r.accuracy?.origins} cut-off points`} />
              <SimpleTable head={["Method", "Avg error", "Avg % error"]} rows={(r.compared ?? []).map((c) => [METHOD_LABEL[c.method] ?? c.method, formatNumber(c.mae, money), c.mape === null ? "—" : formatNumber(c.mape, { style: "percent" })])} />
            </Card>
          </div>
          {r.anomalies && r.anomalies.length > 0 && (
            <Card>
              <CardHeader title="Unusual periods" description="Far from the surrounding periods. Check them for one-off events or data errors." />
              <SimpleTable head={["Period", "Actual", "Typical", ""]} rows={r.anomalies.map((a) => [a.label, formatNumber(a.value, money), formatNumber(a.expected, money), a.direction === "high" ? "unusually high" : "unusually low"])} />
            </Card>
          )}
          <AssumptionsCard assumptions={r.assumptions} limitations={r.limitations} />
        </>
      )}
    </div>
  );
}

function ForecastChart({ r, fmt }: { r: ForecastReport; fmt: NumberFormat }) {
  const [dark] = useTheme();
  const t = chartTheme(dark);
  const hue = t.series[0];
  const hist = r.history ?? [];
  const pts = r.points ?? [];
  const cats = [...hist.map((h) => h.label), ...pts.map((p) => p.label)];
  const n = hist.length;
  const last = hist[n - 1];
  const pad = (k: number) => Array(k).fill(null);
  const anomalyIdx = new Set((r.anomalies ?? []).map((a) => a.label));
  const option = {
    animation: false,
    grid: { left: 8, right: 16, top: 36, bottom: 8, containLabel: true },
    legend: { top: 0, left: 0, textStyle: { color: t.text }, data: ["Actual", "Forecast", `${Math.round((r.interval ?? 0.8) * 100)}% range`] },
    tooltip: { trigger: "axis", valueFormatter: (v: unknown) => formatNumber(v, fmt) },
    xAxis: { type: "category", data: cats, axisLine: { lineStyle: { color: t.axis } }, axisLabel: { color: t.textMuted, hideOverlap: true }, axisTick: { show: false } },
    yAxis: { type: "value", splitLine: { lineStyle: { color: t.grid } }, axisLabel: { color: t.textMuted, formatter: (v: number) => formatNumber(v, { ...fmt, compact: true }) } },
    series: [
      { name: "band-base", type: "line", stack: "band", data: [...pad(n - 1), last?.value ?? null, ...pts.map((p) => p.low)], lineStyle: { opacity: 0 }, symbol: "none", tooltip: { show: false }, silent: true },
      { name: `${Math.round((r.interval ?? 0.8) * 100)}% range`, type: "line", stack: "band", data: [...pad(n - 1), 0, ...pts.map((p) => (p.high ?? 0) - (p.low ?? 0))], lineStyle: { opacity: 0 }, symbol: "none", areaStyle: { color: hue, opacity: 0.15 }, itemStyle: { color: hue }, tooltip: { show: false } },
      { name: "Actual", type: "line", data: [...hist.map((h) => h.value), ...pad(pts.length)], color: hue, lineStyle: { width: 2 }, symbol: "circle", symbolSize: (_v: unknown, p: any) => (anomalyIdx.has(cats[p.dataIndex]) ? 9 : 0), itemStyle: { color: hue, borderColor: t.surface, borderWidth: 2 } },
      { name: "Forecast", type: "line", data: [...pad(n - 1), last?.value ?? null, ...pts.map((p) => p.value)], color: hue, lineStyle: { width: 2, type: "dashed" }, symbol: "none" },
    ],
  };
  return (
    <Card>
      <CardHeader title={`${r.metric?.label} — actual and forecast`} description={(r.anomalies?.length ?? 0) > 0 ? "Dots mark unusual periods." : undefined} />
      <div className="h-80 p-2"><EChart option={option} ariaLabel={`${r.metric?.label} history and forecast`} className="h-full w-full" /></div>
    </Card>
  );
}
