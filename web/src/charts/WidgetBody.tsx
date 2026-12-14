import { useVirtualizer } from "@tanstack/react-virtual";
import clsx from "clsx";
import { ArrowDownRight, ArrowRight, ArrowUpRight, Lightbulb, Sparkles, TrendingDown, TrendingUp, TriangleAlert } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { formatChange, formatNumber, formatPeriod, type NumberFormat } from "../lib/format";
import type { Insight, KpiResult, QueryResult, Widget } from "../lib/types";
import { EChart, echarts } from "./EChart";
import { guessScope, loadMap, matchRegion, type MapScope } from "./geo";
import { buildChartOption, catLabel, clickedCategory, measureLabel, pivot } from "./options";
import { chartTheme, type ChartTheme } from "./palette";

export interface CategoryClick {
  field: string;
  value: unknown;
  granularity: string | null;
}

/* ------------------------------------------------------------------ KPI */

export function KpiBody({ w, r, theme }: { w: Widget; r: KpiResult; theme: ChartTheme }) {
  const fmt: NumberFormat = useMemo(() => w.options.format ?? {}, [w.options.format]);
  const ch = r.change;
  const goodWhenUp = w.options.good_direction !== "down";
  const dir = ch === null || ch === undefined || Math.abs(ch) < 0.0005 ? "flat" : ch > 0 ? "up" : "down";
  const tone = dir === "flat" ? "text-ink-3" : (dir === "up") === goodWhenUp ? "text-good" : "text-critical";
  const Arrow = dir === "up" ? ArrowUpRight : dir === "down" ? ArrowDownRight : ArrowRight;
  // a data-driven target (query.target, computed by the server) wins over a fixed options.target
  const dataTarget = r.target && typeof r.target.value === "number" ? r.target : null;
  const target = dataTarget ? dataTarget.value : typeof w.options.target === "number" ? w.options.target : null;
  const targetLabel = dataTarget?.label || w.options.target_label || "target";
  const spark = useMemo(() => {
    const pts = (r.series ?? []).slice(-24);
    if (pts.length < 2) return null;
    return {
      grid: { left: 0, right: 0, top: 2, bottom: 2 },
      xAxis: { type: "category", show: false, data: pts.map((p) => p[0]) },
      yAxis: { type: "value", show: false, scale: true },
      tooltip: {
        trigger: "axis", confine: true, backgroundColor: theme.surface, borderColor: theme.grid, textStyle: { color: theme.text, fontSize: 11 },
        formatter: (ps: any) => `${formatPeriod(ps[0].axisValue, r.granularity)}<br/><b>${formatNumber(ps[0].value, fmt)}</b>`,
      },
      series: [{ type: "line", data: pts.map((p) => p[1]), showSymbol: false, lineStyle: { width: 2 }, color: theme.series[0], areaStyle: { opacity: 0.08 } }],
    };
  }, [r, theme, fmt]);
  return (
    <div className="flex h-full flex-col justify-between">
      <div>
        <div className="text-[28px] font-semibold leading-none tracking-tight text-ink tabular" title={formatNumber(r.value, { ...fmt, compact: false })}>
          {formatNumber(r.value, fmt)}
        </div>
        {r.current_period && (
          <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12px]">
            <span className={clsx("inline-flex items-center gap-0.5 font-medium tabular", tone)}>
              <Arrow className="size-3.5" aria-hidden />
              {formatChange(ch)}
            </span>
            <span className="text-ink-3">
              {formatPeriod(r.current_period, r.granularity)} vs previous {r.granularity}
            </span>
          </div>
        )}
        {target !== null && r.value !== null && (
          <div className="mt-1 text-[12px] text-ink-3">
            {r.value >= target ? "At or above" : "Below"} {targetLabel.toLowerCase()} of {formatNumber(target, fmt)}
            {target !== 0 && <span className="tabular"> · {Math.round((r.value / target) * 100)}%</span>}
          </div>
        )}
      </div>
      {spark && (
        <div className="mt-2 h-10 min-h-0 flex-1">
          <EChart option={spark} ariaLabel={`Trend of ${w.title}`} />
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ charts */

export function ChartBody({ w, r, theme, onCategoryClick, activeValues }: { w: Widget; r: QueryResult; theme: ChartTheme; onCategoryClick?: (c: CategoryClick) => void; activeValues?: unknown[] }) {
  const option = useMemo(() => {
    const o: any = buildChartOption(w, r, { theme, fmt: w.options.format ?? {}, compact: w.layout.w <= 4 });
    // de-emphasize non-selected categories when this widget is the cross-filter source
    if (activeValues?.length && o.series && (w.type === "bar" || w.type === "column" || w.type === "donut" || w.type === "pie")) {
      const p = pivot(r, w);
      const keep = new Set(activeValues.map(String));
      const cats = w.type === "bar" ? [...p.categories].reverse() : p.categories;
      o.series = o.series.map((s: any) => ({
        ...s,
        data: s.data.map((d: any, i: number) => {
          const sel = keep.has(String(cats[i]));
          const base = typeof d === "object" && d !== null ? d : { value: d };
          return { ...base, itemStyle: { ...(base.itemStyle ?? {}), opacity: sel ? 1 : 0.3 } };
        }),
      }));
    }
    return o;
  }, [w, r, theme, activeValues]);
  if (!r.rows.length) return <NoData />;
  return (
    <EChart
      option={option}
      ariaLabel={`${w.title}: ${w.type} chart`}
      onClick={
        onCategoryClick
          ? (params) => {
              const c = clickedCategory(w, r, params);
              if (c) onCategoryClick(c);
            }
          : undefined
      }
    />
  );
}

export function NoData({ message = "No data matches the current filters." }: { message?: string }) {
  return <div className="flex h-full items-center justify-center p-4 text-center text-[12px] text-ink-3">{message}</div>;
}

/* ------------------------------------------------------------------ map */

export function MapBody({ w, r, theme, onCategoryClick }: { w: Widget; r: QueryResult; theme: ChartTheme; onCategoryClick?: (c: CategoryClick) => void }) {
  const p = pivot(r, w);
  const scope: MapScope = (w.options.map_scope as MapScope) ?? guessScope(p.categories);
  const [names, setNames] = useState<Set<string> | null>(null);
  useEffect(() => {
    let live = true;
    loadMap(scope, (name, geo) => echarts.registerMap(name, geo as any)).then((n) => live && setNames(n));
    return () => {
      live = false;
    };
  }, [scope]);
  const fmt: NumberFormat = w.options.format ?? {};
  const { data, unmatched, max, min } = useMemo(() => {
    const data: { name: string; value: number | null; raw: unknown }[] = [];
    const unmatched: string[] = [];
    if (!names) return { data, unmatched, max: 0, min: 0 };
    p.categories.forEach((c, i) => {
      const n = matchRegion(c, scope, names);
      const v = p.series[0]?.values[i] ?? null;
      if (n) data.push({ name: n, value: v, raw: c });
      else unmatched.push(String(c));
    });
    const vals = data.map((d) => d.value ?? 0);
    return { data, unmatched, max: Math.max(0, ...vals), min: Math.min(0, ...vals) };
  }, [names, p, scope]);
  if (!r.rows.length) return <NoData />;
  if (!names) return <div className="skeleton h-full w-full" aria-label="Loading map" />;
  const option = {
    tooltip: {
      trigger: "item", confine: true, backgroundColor: theme.surface, borderColor: theme.grid, textStyle: { color: theme.text, fontSize: 12 },
      formatter: (x: any) => `${x.name}<br/><b>${x.value === undefined || Number.isNaN(x.value) ? "No data" : formatNumber(x.value, { ...fmt, compact: false })}</b>`,
    },
    visualMap: {
      min, max, calculable: false, orient: "horizontal", left: 0, bottom: 0, itemWidth: 10, itemHeight: 90,
      inRange: { color: theme.sequential }, textStyle: { color: theme.textMuted, fontSize: 10 },
      formatter: (v: number) => formatNumber(v, { ...fmt, compact: true }),
    },
    series: [{
      type: "map", map: scope, roam: false, top: 4, bottom: 28, data,
      ...(scope === "us" ? { projection: { project: (pt: number[]) => pt, unproject: (pt: number[]) => pt } } : {}),
      itemStyle: { areaColor: theme.dark ? "#1f1f23" : "#efefef", borderColor: theme.surface, borderWidth: 0.6 },
      emphasis: { label: { show: false }, itemStyle: { areaColor: theme.series[1] } },
      select: { disabled: true },
    }],
  };
  return (
    <div className="flex h-full flex-col">
      <div className="min-h-0 flex-1">
        <EChart
          option={option}
          ariaLabel={`${w.title}: map`}
          onClick={onCategoryClick && p.dimField ? (x) => {
            const d = data.find((dd) => dd.name === x.name);
            if (d) onCategoryClick({ field: p.dimField!, value: d.raw, granularity: null });
          } : undefined}
        />
      </div>
      {unmatched.length > 0 && (
        <p className="truncate pt-1 text-[11px] text-ink-3" title={unmatched.join(", ")}>
          {unmatched.length} value{unmatched.length > 1 ? "s" : ""} not on map: {unmatched.slice(0, 3).join(", ")}
          {unmatched.length > 3 ? "…" : ""}
        </p>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ table */

export function DataTable({ columns, rows, formatters, onRowClick, maxHeight }: { columns: string[]; rows: unknown[][]; formatters?: ((v: unknown) => string)[]; onRowClick?: (row: unknown[]) => void; maxHeight?: number }) {
  const parent = useRef<HTMLDivElement>(null);
  const v = useVirtualizer({ count: rows.length, getScrollElement: () => parent.current, estimateSize: () => 30, overscan: 12 });
  const numeric = columns.map((_, ci) => rows.slice(0, 20).every((r) => r[ci] === null || typeof r[ci] === "number"));
  const tpl = columns.map(() => "minmax(110px, 1fr)").join(" ");
  return (
    <div ref={parent} className="h-full overflow-auto rounded-md text-[12px]" style={maxHeight ? { maxHeight } : undefined} role="table" aria-rowcount={rows.length + 1}>
      <div role="row" className="sticky top-0 z-10 grid border-b border-line bg-panel font-medium text-ink-2" style={{ gridTemplateColumns: tpl, minWidth: columns.length * 110 }}>
        {columns.map((c, i) => (
          <div role="columnheader" key={i} className={clsx("truncate px-2.5 py-1.5", numeric[i] && "text-right")} title={c}>
            {c}
          </div>
        ))}
      </div>
      <div style={{ height: v.getTotalSize(), position: "relative", minWidth: columns.length * 110 }}>
        {v.getVirtualItems().map((it) => {
          const row = rows[it.index];
          return (
            <div
              role="row"
              key={it.key}
              onClick={onRowClick ? () => onRowClick(row) : undefined}
              className={clsx("absolute inset-x-0 grid border-b border-line/60 text-ink hover:bg-subtle", onRowClick && "cursor-pointer")}
              style={{ transform: `translateY(${it.start}px)`, height: it.size, gridTemplateColumns: tpl }}
            >
              {row.map((cell, ci) => {
                const s = formatters?.[ci] ? formatters[ci](cell) : cell === null || cell === undefined ? "" : String(cell);
                return (
                  <div role="cell" key={ci} className={clsx("truncate px-2.5 py-1.5", numeric[ci] && "text-right tabular")} title={s}>
                    {cell === null || cell === undefined ? <span className="text-ink-3">—</span> : s}
                  </div>
                );
              })}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function TableBody({ w, r, onCategoryClick }: { w: Widget; r: QueryResult; onCategoryClick?: (c: CategoryClick) => void }) {
  const fmt: NumberFormat = w.options.format ?? {};
  let mk = 0;
  const headers = r.fields.map((f) => (f.kind === "measure" ? measureLabel(f, w, mk++) : f.field));
  const formatters = r.fields.map((f) => (f.kind === "measure" ? (v: unknown) => formatNumber(v, { ...fmt, compact: false }) : (v: unknown) => catLabel(v, f.granularity ?? null)));
  const dim = r.fields.findIndex((f) => f.kind === "dimension");
  if (!r.rows.length) return <NoData />;
  return (
    <DataTable
      columns={headers}
      rows={r.rows}
      formatters={formatters}
      onRowClick={onCategoryClick && dim >= 0 ? (row) => onCategoryClick({ field: r.fields[dim].field, value: row[dim], granularity: r.fields[dim].granularity ?? null }) : undefined}
    />
  );
}

/* ------------------------------------------------------------------ insights */

const SEV_ICON = { positive: TrendingUp, negative: TrendingDown, warning: TriangleAlert, neutral: Lightbulb, info: Lightbulb } as const;
const SEV_TONE = { positive: "text-good", negative: "text-critical", warning: "text-warning", neutral: "text-ink-3", info: "text-accent" } as const;

export function InsightsBody({ insights, narrative }: { insights: Insight[]; narrative?: { summary: string; method: string; ai_error?: string } }) {
  return (
    <div className="h-full space-y-3 overflow-y-auto pr-1">
      {narrative?.summary && (
        <div className="rounded-lg bg-subtle p-3 text-[13px] leading-relaxed text-ink">
          <div className="mb-1 flex items-center gap-1.5 text-[11px] font-medium text-ink-3">
            <Sparkles className="size-3" aria-hidden />
            {narrative.method === "ai" ? "AI summary · grounded in the findings below" : "Summary · computed from the data"}
          </div>
          {narrative.summary}
        </div>
      )}
      <ul className="space-y-2.5">
        {insights.map((i) => {
          const Icon = SEV_ICON[i.severity] ?? Lightbulb;
          return (
            <li key={i.id} className="flex gap-2.5">
              <Icon className={clsx("mt-0.5 size-4 shrink-0", SEV_TONE[i.severity] ?? "text-ink-3")} aria-label={i.severity} />
              <div className="min-w-0">
                <div className="text-[13px] font-medium text-ink">{i.title}</div>
                <div className="text-[12px] leading-snug text-ink-2">{i.text}</div>
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

export { chartTheme };
