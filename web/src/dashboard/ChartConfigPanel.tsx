import clsx from "clsx";
import {
  AreaChart,
  BarChart3,
  BarChartHorizontal,
  Gauge,
  Globe2,
  LineChart,
  ListOrdered,
  PieChart,
  Plus,
  ScatterChart,
  Sparkles,
  Table2,
  Trash2,
  Type,
  X,
  Layers,
  ChartColumnStacked,
} from "lucide-react";
import { Button, Field, IconButton, Input, Select, Textarea, Toggle } from "../components/ui";
import { NUMERIC_TYPES, TIME_TYPES, TYPE_LABELS } from "../lib/format";
import type { CalcField, Column, Measure, Widget, WidgetType } from "../lib/types";
import { AGG_LABEL } from "../charts/options";

export const WIDGET_CATALOG: { type: WidgetType; label: string; icon: typeof BarChart3; hint: string }[] = [
  { type: "kpi", label: "KPI", icon: Gauge, hint: "Single headline number with change" },
  { type: "line", label: "Line", icon: LineChart, hint: "Trends over time" },
  { type: "area", label: "Area", icon: AreaChart, hint: "Volume over time" },
  { type: "column", label: "Column", icon: BarChart3, hint: "Compare categories" },
  { type: "bar", label: "Bar", icon: BarChartHorizontal, hint: "Ranked categories, long labels" },
  { type: "stacked_column", label: "Stacked column", icon: ChartColumnStacked, hint: "Composition over categories" },
  { type: "stacked_bar", label: "Stacked bar", icon: Layers, hint: "Composition, ranked" },
  { type: "combo", label: "Combo", icon: BarChart3, hint: "Bars + line on one shared axis" },
  { type: "donut", label: "Donut", icon: PieChart, hint: "Share of total (few categories)" },
  { type: "scatter", label: "Scatter", icon: ScatterChart, hint: "Relationship between two measures" },
  { type: "map", label: "Map", icon: Globe2, hint: "Values by country or US state" },
  { type: "table", label: "Table", icon: Table2, hint: "Aggregated table" },
  { type: "insights", label: "Insights", icon: Sparkles, hint: "Automatic findings" },
  { type: "text", label: "Text", icon: Type, hint: "Notes and context" },
];

const GRANULARITIES = ["year", "quarter", "month", "week", "day"];

export interface FieldOption {
  name: string;
  type: string;
  isCalc?: boolean;
  calcKind?: "row" | "aggregate";
}

export function fieldOptions(schema: Column[], calcs: CalcField[]): FieldOption[] {
  return [
    ...schema.map((c) => ({ name: c.name, type: c.type })),
    ...calcs.map((c) => ({ name: c.name, type: c.result_type === "number" ? "float" : c.result_type, isCalc: true, calcKind: c.kind })),
  ];
}

/** Sensible defaults when switching chart type so the widget keeps rendering. */
export function adaptQuery(w: Widget, type: WidgetType, fields: FieldOption[]): Widget["query"] {
  const q = structuredClone(w.query);
  const numeric = fields.filter((f) => NUMERIC_TYPES.has(f.type) && f.calcKind !== "aggregate");
  const time = fields.find((f) => TIME_TYPES.has(f.type));
  const dims = fields.filter((f) => !NUMERIC_TYPES.has(f.type) && !TIME_TYPES.has(f.type) && f.type !== "identifier");
  if (!q.measures?.length && type !== "text") q.measures = [{ field: numeric[0]?.name, agg: numeric[0] ? "sum" : "count" }];
  if (type === "kpi") {
    q.dimensions = [];
    q.breakdown = null;
    if (time && !q.comparison) q.comparison = { time_field: time.name, granularity: "month" };
  } else if (type === "line" || type === "area") {
    if (!q.dimensions?.length || !TIME_TYPES.has(fields.find((f) => f.name === q.dimensions![0].field)?.type ?? "")) {
      if (time) q.dimensions = [{ field: time.name, granularity: "month" }];
    }
  } else if (type === "scatter") {
    if ((q.measures?.length ?? 0) < 2 && numeric[1]) q.measures = [...(q.measures ?? []).slice(0, 1), { field: numeric[1].name, agg: "sum" }];
    if (!q.dimensions?.length && dims[0]) q.dimensions = [{ field: dims[0].name }];
    q.breakdown = null;
  } else if (type === "combo") {
    if ((q.measures?.length ?? 0) < 2 && numeric[1]) q.measures = [...(q.measures ?? []).slice(0, 1), { field: numeric[1].name, agg: "sum" }];
    q.breakdown = null;
  } else if (type === "donut" || type === "pie" || type === "map") {
    q.breakdown = null;
    q.measures = (q.measures ?? []).slice(0, 1);
    const geo = fields.find((f) => f.type.startsWith("geo_"));
    if (type === "map" && geo) q.dimensions = [{ field: geo.name }];
    if (q.dimensions?.[0]?.granularity && type !== "map") q.dimensions = dims[0] ? [{ field: dims[0].name }] : q.dimensions;
  }
  if (type !== "kpi" && type !== "insights" && type !== "text" && !q.dimensions?.length) {
    const d = time && (type === "line" || type === "area") ? { field: time.name, granularity: "month" } : dims[0] ? { field: dims[0].name } : null;
    if (d) q.dimensions = [d];
  }
  if (type !== "kpi") q.comparison = null;
  return q;
}

function MeasureRow({ m, i, fields, onChange, onRemove }: { m: Measure; i: number; fields: FieldOption[]; onChange: (m: Measure) => void; onRemove?: () => void }) {
  const value = m.calc ? `calc:${m.calc}` : m.field ? `field:${m.field}` : "count";
  const f = fields.find((x) => x.name === (m.field ?? m.calc));
  const numeric = f ? NUMERIC_TYPES.has(f.type) : false;
  return (
    <div className="flex items-center gap-1.5">
      <Select
        aria-label={`Measure ${i + 1} field`}
        className="min-w-0 flex-1"
        value={value}
        onChange={(e) => {
          const v = e.target.value;
          if (v === "count") onChange({ agg: "count" });
          else if (v.startsWith("calc:")) {
            const c = fields.find((x) => x.name === v.slice(5));
            onChange(c?.calcKind === "aggregate" ? { calc: v.slice(5) } : { field: v.slice(5), agg: "sum" });
          } else {
            const nf = fields.find((x) => x.name === v.slice(6));
            onChange({ field: v.slice(6), agg: nf && NUMERIC_TYPES.has(nf.type) ? m.agg && m.agg !== "count" ? m.agg : "sum" : "count_distinct" });
          }
        }}
      >
        <option value="count">Row count</option>
        <optgroup label="Columns">
          {fields.filter((x) => !x.isCalc).map((x) => (
            <option key={x.name} value={`field:${x.name}`}>{x.name}</option>
          ))}
        </optgroup>
        {fields.some((x) => x.isCalc) && (
          <optgroup label="Calculated fields">
            {fields.filter((x) => x.isCalc).map((x) => (
              <option key={x.name} value={`calc:${x.name}`}>{x.name}</option>
            ))}
          </optgroup>
        )}
      </Select>
      {!m.calc && m.field && (
        <Select aria-label={`Measure ${i + 1} aggregation`} value={m.agg ?? "sum"} onChange={(e) => onChange({ ...m, agg: e.target.value })} className="w-28 shrink-0">
          {Object.entries(AGG_LABEL)
            .filter(([k]) => numeric || k === "count" || k === "count_distinct" || (k === "min" && f && TIME_TYPES.has(f.type)) || (k === "max" && f && TIME_TYPES.has(f.type)))
            .map(([k, l]) => (
              <option key={k} value={k}>{l}</option>
            ))}
        </Select>
      )}
      {onRemove && (
        <IconButton label="Remove measure" onClick={onRemove}>
          <X className="size-3.5" />
        </IconButton>
      )}
    </div>
  );
}

function TargetEditor({ w, fields, setO, setQ }: {
  w: Widget; fields: FieldOption[];
  setO: (patch: Partial<Widget["options"]>, coalesce?: string) => void;
  setQ: (patch: Partial<Widget["query"]>, coalesce?: string) => void;
}) {
  const dataT = w.query.target;
  const mode = dataT ? "column" : typeof w.options.target === "number" ? "fixed" : "none";
  const numeric = fields.filter((f) => NUMERIC_TYPES.has(f.type));
  const breakdown = !!w.query.breakdown;
  return (
    <div className="space-y-2">
      <div className="text-[12px] font-medium text-ink-2">Target</div>
      <Select
        aria-label="Target type"
        value={mode}
        onChange={(e) => {
          const m = e.target.value;
          if (m === "none") { setO({ target: null }); setQ({ target: null }); }
          else if (m === "fixed") { setQ({ target: null }); setO({ target: typeof w.options.target === "number" ? w.options.target : 0 }); }
          else { setO({ target: null }); setQ({ target: { field: numeric[0]?.name, agg: "sum", label: w.options.target_label || "Target" } }); }
        }}
      >
        <option value="none">No target</option>
        <option value="fixed">Fixed value</option>
        <option value="column" disabled={breakdown || numeric.length === 0}>From a column (e.g. quota per month){breakdown ? " — remove the breakdown first" : ""}</option>
      </Select>
      {mode === "fixed" && (
        <div className="grid grid-cols-2 gap-2">
          <Input type="number" aria-label="Target value" placeholder="Value" value={w.options.target ?? ""} onChange={(e) => setO({ target: e.target.value === "" ? null : Number(e.target.value) }, "target")} />
          <Input aria-label="Target label" placeholder="Label (e.g. Goal)" value={w.options.target_label ?? ""} onChange={(e) => setO({ target_label: e.target.value }, "target_label")} />
        </div>
      )}
      {mode === "column" && dataT && (
        <>
          <div className="flex gap-2">
            <Select aria-label="Target column" className="min-w-0 flex-1" value={dataT.calc ?? dataT.field ?? ""} onChange={(e) => {
              const f = numeric.find((x) => x.name === e.target.value);
              setQ({ target: { ...dataT, field: f?.isCalc ? undefined : e.target.value, calc: f?.isCalc ? e.target.value : undefined, agg: f?.calcKind === "aggregate" ? undefined : dataT.agg ?? "sum" } });
            }}>
              {numeric.map((f) => <option key={f.name} value={f.name}>{f.name}</option>)}
            </Select>
            <Select aria-label="Target aggregation" className="w-28 shrink-0" value={dataT.agg ?? "sum"} disabled={!!dataT.calc} onChange={(e) => setQ({ target: { ...dataT, agg: e.target.value } })}>
              {["sum", "avg", "min", "max", "median"].map((a) => <option key={a} value={a}>{AGG_LABEL[a] ?? a}</option>)}
            </Select>
          </div>
          <Input aria-label="Target label" placeholder="Label (e.g. Quota)" value={dataT.label ?? ""} onChange={(e) => setQ({ target: { ...dataT, label: e.target.value } }, "target_label")} />
          <p className="text-[11px] text-ink-3">Aggregated with the same filters and grouping as the chart, so each {w.type === "kpi" ? "period" : "bar or point"} gets its own target.</p>
        </>
      )}
    </div>
  );
}

export function ChartConfigPanel({ w, fields, onChange, onRemove, onClose }: { w: Widget; fields: FieldOption[]; onChange: (patch: Partial<Widget>, coalesce?: string) => void; onRemove: () => void; onClose: () => void }) {
  const q = w.query;
  const dim = q.dimensions?.[0];
  const dimField = fields.find((f) => f.name === dim?.field);
  const isTime = dimField ? TIME_TYPES.has(dimField.type) : false;
  const dimFields = fields.filter((f) => f.calcKind !== "aggregate");
  const setQ = (patch: Partial<Widget["query"]>, coalesce?: string) => onChange({ query: { ...q, ...patch } }, coalesce);
  const setO = (patch: Partial<Widget["options"]>, coalesce?: string) => onChange({ options: { ...w.options, ...patch } }, coalesce);
  const fmt = w.options.format ?? {};
  const maxMeasures = w.type === "scatter" || w.type === "combo" ? 2 : q.breakdown ? 1 : w.type === "kpi" || w.type === "donut" || w.type === "pie" || w.type === "map" ? 1 : 4;
  const noQuery = w.type === "text" || w.type === "insights";

  return (
    <aside aria-label="Chart configuration" className="flex h-full flex-col">
      <div className="flex items-center justify-between border-b border-line px-4 py-3">
        <h2 className="text-[13px] font-semibold">Configure widget</h2>
        <IconButton label="Close panel" onClick={onClose}>
          <X className="size-4" />
        </IconButton>
      </div>
      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto p-4">
        <Field label="Title">{(id) => <Input id={id} value={w.title} onChange={(e) => onChange({ title: e.target.value }, "title")} />}</Field>

        <div>
          <div className="mb-1.5 text-[12px] font-medium text-ink-2">Visualization</div>
          <div className="grid grid-cols-4 gap-1.5" role="radiogroup" aria-label="Chart type">
            {WIDGET_CATALOG.map((c) => (
              <button
                key={c.type}
                type="button"
                role="radio"
                aria-checked={w.type === c.type}
                title={c.hint}
                onClick={() => onChange({ type: c.type, query: adaptQuery(w, c.type, fields) })}
                className={clsx(
                  "flex flex-col items-center gap-1 rounded-md border px-1 py-2 text-[11px] transition-colors",
                  w.type === c.type ? "border-accent bg-accent-soft text-ink" : "border-line text-ink-2 hover:bg-subtle",
                )}
              >
                <c.icon className="size-4" aria-hidden />
                {c.label}
              </button>
            ))}
          </div>
        </div>

        {w.type === "text" && (
          <Field label="Text">{(id) => <Textarea id={id} rows={6} value={String(w.options.text ?? "")} onChange={(e) => setO({ text: e.target.value }, "text")} />}</Field>
        )}

        {!noQuery && (
          <>
            {w.type !== "kpi" && (
              <div className="space-y-2">
                <div className="text-[12px] font-medium text-ink-2">{w.type === "scatter" ? "Plot one point per" : w.type === "map" ? "Region" : "Group by"}</div>
                <Select aria-label="Group by field" value={dim?.field ?? ""} onChange={(e) => {
                  const f = fields.find((x) => x.name === e.target.value);
                  setQ({ dimensions: e.target.value ? [{ field: e.target.value, granularity: f && TIME_TYPES.has(f.type) ? "month" : null }] : [] });
                }}>
                  <option value="">— None —</option>
                  {dimFields.map((f) => (
                    <option key={f.name} value={f.name}>{f.name} · {TYPE_LABELS[f.type] ?? f.type}</option>
                  ))}
                </Select>
                {isTime && (
                  <Select aria-label="Time granularity" value={dim?.granularity ?? "month"} onChange={(e) => setQ({ dimensions: [{ field: dim!.field, granularity: e.target.value }] })}>
                    {GRANULARITIES.map((g) => (
                      <option key={g} value={g}>By {g}</option>
                    ))}
                  </Select>
                )}
              </div>
            )}

            <div className="space-y-2">
              <div className="text-[12px] font-medium text-ink-2">{w.type === "scatter" ? "X and Y measures" : "Measures"}</div>
              {(q.measures ?? []).map((m, i) => (
                <MeasureRow
                  key={i}
                  m={m}
                  i={i}
                  fields={fields}
                  onChange={(nm) => setQ({ measures: (q.measures ?? []).map((x, j) => (j === i ? nm : x)) })}
                  onRemove={(q.measures?.length ?? 0) > 1 ? () => setQ({ measures: (q.measures ?? []).filter((_, j) => j !== i) }) : undefined}
                />
              ))}
              {(q.measures?.length ?? 0) < maxMeasures && (
                <Button size="sm" variant="ghost" icon={<Plus className="size-3.5" />} onClick={() => setQ({ measures: [...(q.measures ?? []), { agg: "count" }] })}>
                  Add measure
                </Button>
              )}
              {w.type === "combo" && <p className="text-[11px] text-ink-3">First measure as bars, second as a line — both share one axis so they stay comparable.</p>}
            </div>

            {["line", "area", "column", "bar", "stacked_column", "stacked_bar", "table"].includes(w.type) && (q.measures?.length ?? 0) <= 1 && (
              <div className="space-y-2">
                <div className="text-[12px] font-medium text-ink-2">Break down by</div>
                <Select aria-label="Breakdown field" value={q.breakdown?.field ?? ""} onChange={(e) => setQ({ breakdown: e.target.value ? { field: e.target.value, limit: q.breakdown?.limit ?? 6 } : null })}>
                  <option value="">— None —</option>
                  {dimFields.filter((f) => !NUMERIC_TYPES.has(f.type) && f.name !== dim?.field).map((f) => (
                    <option key={f.name} value={f.name}>{f.name}</option>
                  ))}
                </Select>
                {q.breakdown && (
                  <label className="flex items-center justify-between text-[12px] text-ink-2">
                    Series shown (rest grouped as “Other”)
                    <Select aria-label="Number of series" value={q.breakdown.limit ?? 6} onChange={(e) => setQ({ breakdown: { ...q.breakdown!, limit: Number(e.target.value) } })} className="w-20">
                      {[3, 4, 5, 6, 7].map((n) => <option key={n} value={n}>{n}</option>)}
                    </Select>
                  </label>
                )}
              </div>
            )}

            {w.type === "kpi" && (
              <div className="space-y-2">
                <div className="text-[12px] font-medium text-ink-2">Compare against previous</div>
                <div className="flex gap-1.5">
                  <Select aria-label="Comparison date field" value={q.comparison?.time_field ?? ""} onChange={(e) => setQ({ comparison: e.target.value ? { time_field: e.target.value, granularity: q.comparison?.granularity ?? "month" } : null })}>
                    <option value="">No comparison</option>
                    {fields.filter((f) => TIME_TYPES.has(f.type)).map((f) => <option key={f.name} value={f.name}>{f.name}</option>)}
                  </Select>
                  {q.comparison && (
                    <Select aria-label="Comparison period" value={q.comparison.granularity} onChange={(e) => setQ({ comparison: { ...q.comparison!, granularity: e.target.value } })} className="w-28">
                      {["day", "week", "month", "quarter", "year"].map((g) => <option key={g} value={g}>{g}</option>)}
                    </Select>
                  )}
                </div>
                <label className="flex items-center justify-between text-[12px] text-ink-2">
                  Increase is good
                  <Toggle label="Increase is good" checked={w.options.good_direction !== "down"} onChange={(v) => setO({ good_direction: v ? "up" : "down" })} />
                </label>
              </div>
            )}

            {!["kpi", "scatter", "map", "donut", "pie"].includes(w.type) && (
              <div className="grid grid-cols-2 gap-2">
                <Field label="Sort">
                  {(id) => (
                    <Select id={id} value={q.sort?.[0] ? `${q.sort[0].by}:${q.sort[0].dir}` : ""} onChange={(e) => {
                      const [by, dir] = e.target.value.split(":");
                      setQ({ sort: e.target.value ? [{ by, dir: dir as "asc" | "desc" }] : [] });
                    }}>
                      <option value="">Default</option>
                      <option value="m0:desc">Value, high → low</option>
                      <option value="m0:asc">Value, low → high</option>
                      <option value="d0:asc">Label, A → Z</option>
                      <option value="d0:desc">Label, Z → A</option>
                    </Select>
                  )}
                </Field>
                <Field label="Limit">
                  {(id) => (
                    <Input id={id} type="number" min={1} max={5000} value={q.limit ?? ""} placeholder="All" onChange={(e) => setQ({ limit: e.target.value ? Math.max(1, Math.min(5000, Number(e.target.value))) : undefined }, "limit")} />
                  )}
                </Field>
              </div>
            )}

            <div className="space-y-2">
              <div className="text-[12px] font-medium text-ink-2">Number format</div>
              <div className="grid grid-cols-2 gap-2">
                <Select aria-label="Number style" value={fmt.style ?? "number"} onChange={(e) => setO({ format: { ...fmt, style: e.target.value } })}>
                  <option value="number">Number</option>
                  <option value="currency">Currency</option>
                  <option value="percent">Percent</option>
                </Select>
                <Select aria-label="Decimals" value={fmt.decimals ?? ""} onChange={(e) => setO({ format: { ...fmt, decimals: e.target.value === "" ? undefined : Number(e.target.value) } })}>
                  <option value="">Auto decimals</option>
                  {[0, 1, 2, 3].map((d) => <option key={d} value={d}>{d} decimals</option>)}
                </Select>
                {fmt.style === "currency" && (
                  <Input aria-label="Currency code" maxLength={3} value={fmt.currency ?? "USD"} onChange={(e) => setO({ format: { ...fmt, currency: e.target.value.toUpperCase() } }, "currency")} />
                )}
                <label className="flex items-center gap-2 text-[12px] text-ink-2">
                  <Toggle label="Compact numbers" checked={!!fmt.compact} onChange={(v) => setO({ format: { ...fmt, compact: v } })} />
                  Compact (1.2M)
                </label>
              </div>
            </div>

            {["line", "area", "column", "bar", "combo", "kpi", "stacked_column", "stacked_bar"].includes(w.type) && (
              <TargetEditor w={w} fields={fields} setO={setO} setQ={setQ} />
            )}

            {w.type === "map" && (
              <Field label="Map">
                {(id) => (
                  <Select id={id} value={(w.options.map_scope as string) ?? ""} onChange={(e) => setO({ map_scope: (e.target.value || undefined) as any })}>
                    <option value="">Detect automatically</option>
                    <option value="world">World (countries)</option>
                    <option value="us">United States (states)</option>
                  </Select>
                )}
              </Field>
            )}

            {!["kpi", "table", "scatter", "map"].includes(w.type) && (
              <label className="flex items-center justify-between text-[12px] text-ink-2">
                Show legend (2+ series)
                <Toggle label="Show legend" checked={w.options.show_legend ?? true} onChange={(v) => setO({ show_legend: v })} />
              </label>
            )}
          </>
        )}
      </div>
      <div className="border-t border-line p-3">
        <Button variant="ghost" className="w-full text-critical" icon={<Trash2 className="size-3.5" />} onClick={onRemove}>
          Remove widget
        </Button>
      </div>
    </aside>
  );
}

export function WidgetPicker({ onPick }: { onPick: (t: WidgetType) => void }) {
  return (
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
      {WIDGET_CATALOG.map((c) => (
        <button key={c.type} type="button" onClick={() => onPick(c.type)} className="flex items-start gap-2.5 rounded-lg border border-line p-3 text-left hover:border-line-strong hover:bg-subtle">
          <c.icon className="mt-0.5 size-4 shrink-0 text-ink-2" aria-hidden />
          <span>
            <span className="block text-[13px] font-medium text-ink">{c.label}</span>
            <span className="block text-[11px] text-ink-3">{c.hint}</span>
          </span>
        </button>
      ))}
    </div>
  );
}

export { ListOrdered };
