import type { EChartsCoreOption } from "echarts/core";
import { formatNumber, formatPeriod, type NumberFormat } from "../lib/format";
import type { QueryResult, Widget } from "../lib/types";
import { type ChartTheme, colorFor } from "./palette";

export interface Pivot {
  categories: unknown[];
  series: { name: string; values: (number | null)[]; measureIndex: number }[];
  granularity: string | null;
  dimField: string | null;
  /** per-category target values (data-driven target), aligned with categories */
  target: { label: string; values: (number | null)[] } | null;
}

/** Reshape d0[,b0],m0..mn rows into categories x series. Breakdown wins over multiple measures. */
export function pivot(r: QueryResult, w: Widget): Pivot {
  const dimIdx = r.fields.findIndex((f) => f.kind === "dimension");
  const brIdx = r.fields.findIndex((f) => f.kind === "breakdown");
  const mIdx = r.fields.map((f, i) => (f.kind === "measure" ? i : -1)).filter((i) => i >= 0);
  const dim = dimIdx >= 0 ? r.fields[dimIdx] : null;
  const cats: unknown[] = [];
  const catKey = (v: unknown) => String(v ?? "∅");
  const catPos = new Map<string, number>();
  for (const row of r.rows) {
    const v = dimIdx >= 0 ? row[dimIdx] : "Total";
    if (!catPos.has(catKey(v))) {
      catPos.set(catKey(v), cats.length);
      cats.push(v);
    }
  }
  const out: Pivot["series"] = [];
  if (brIdx >= 0) {
    const names: string[] = [];
    const byName = new Map<string, (number | null)[]>();
    for (const row of r.rows) {
      const n = String(row[brIdx] ?? "(blank)");
      if (!byName.has(n)) {
        byName.set(n, new Array(cats.length).fill(null));
        names.push(n);
      }
      byName.get(n)![catPos.get(catKey(dimIdx >= 0 ? row[dimIdx] : "Total"))!] = num(row[mIdx[0]]);
    }
    // "Other" last; others keep first-seen order (query sorts by total)
    names.sort((a, b) => (a === "Other" ? 1 : b === "Other" ? -1 : 0));
    for (const n of names) out.push({ name: n, values: byName.get(n)!, measureIndex: 0 });
  } else {
    mIdx.forEach((mi, k) => {
      const vals = new Array(cats.length).fill(null);
      for (const row of r.rows) vals[catPos.get(catKey(dimIdx >= 0 ? row[dimIdx] : "Total"))!] = num(row[mi]);
      out.push({ name: measureLabel(r.fields[mi], w, k), values: vals, measureIndex: k });
    });
  }
  const tIdx = r.fields.findIndex((f) => f.kind === "target");
  let target: Pivot["target"] = null;
  if (tIdx >= 0) {
    const vals = new Array(cats.length).fill(null);
    for (const row of r.rows) vals[catPos.get(catKey(dimIdx >= 0 ? row[dimIdx] : "Total"))!] = num(row[tIdx]);
    target = { label: r.fields[tIdx].label || "Target", values: vals };
  }
  return { categories: cats, series: out, granularity: dim?.granularity ?? null, dimField: dim?.field ?? null, target };
}

function num(v: unknown): number | null {
  if (v === null || v === undefined) return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

export function measureLabel(f: QueryResult["fields"][number] | undefined, w: Widget, k: number): string {
  const m = w.query.measures?.[k];
  if (m?.label) return m.label;
  if (f?.label) return f.label;
  if (m?.calc) return m.calc;
  const agg = m?.agg ?? f?.agg ?? "sum";
  const name = m?.field ?? f?.field ?? `Value ${k + 1}`;
  return agg === "sum" ? name : `${AGG_LABEL[agg] ?? agg} of ${name}`;
}

export const AGG_LABEL: Record<string, string> = {
  sum: "Sum", avg: "Average", count: "Count", count_distinct: "Distinct count", min: "Min", max: "Max", median: "Median",
};

export const catLabel = (v: unknown, granularity: string | null) => (granularity ? formatPeriod(v, granularity) : v === null || v === undefined ? "(blank)" : String(v));

function baseText(t: ChartTheme) {
  return { color: t.textMuted, fontSize: 11, fontFamily: "Inter, ui-sans-serif, system-ui, sans-serif" };
}

function tooltip(t: ChartTheme, trigger: "axis" | "item", fmt: NumberFormat, extra: Record<string, unknown> = {}) {
  return {
    trigger,
    confine: true,
    backgroundColor: t.surface,
    borderColor: t.grid,
    borderWidth: 1,
    padding: [8, 10],
    textStyle: { color: t.text, fontSize: 12 },
    extraCssText: "box-shadow: 0 6px 20px -6px rgba(0,0,0,.25); border-radius: 8px;",
    valueFormatter: (v: unknown) => formatNumber(v, { ...fmt, compact: false }),
    ...extra,
  };
}

function legend(t: ChartTheme, show: boolean) {
  return {
    show,
    type: "scroll",
    top: 0,
    left: 0,
    icon: "roundRect",
    itemWidth: 10,
    itemHeight: 10,
    itemGap: 14,
    textStyle: { color: t.text, fontSize: 11 },
    pageTextStyle: { color: t.textMuted },
  };
}

export interface BuildContext {
  theme: ChartTheme;
  fmt: NumberFormat;
  compact: boolean; // small widget: fewer labels
}

/** Data-driven target: a dashed reference in the text ink (never a categorical colour), one value per category.
 * On horizontal bars it is drawn as tick marks, on vertical charts as a dashed step line. */
function targetSeries(tg: NonNullable<Pivot["target"]>, t: ChartTheme, horizontal: boolean) {
  return horizontal
    ? { type: "scatter", name: tg.label, data: tg.values.map((v, i) => [v, i]), symbol: "rect", symbolSize: [3, 18], color: t.text, z: 5 }
    : { type: "line", name: tg.label, data: tg.values, color: t.text, step: "middle", symbol: "none", z: 5,
        lineStyle: { type: "dashed", width: 1.5, color: t.text }, emphasis: { disabled: true } };
}

export function buildChartOption(w: Widget, r: QueryResult, ctx: BuildContext): EChartsCoreOption {
  const { theme: t, fmt } = ctx;
  const p = pivot(r, w);
  const names = p.series.map((s) => s.name);
  const multi = p.series.length + (p.target ? 1 : 0) >= 2;
  const showLegend = (w.options.show_legend ?? true) && multi;
  const cats = p.categories.map((c) => catLabel(c, p.granularity));
  const valueAxis = {
    type: "value",
    axisLabel: { ...baseText(t), formatter: (v: number) => formatNumber(v, { ...fmt, compact: true, decimals: undefined }) },
    splitLine: { lineStyle: { color: t.grid } },
    axisLine: { show: false },
    axisTick: { show: false },
  };
  const catAxis = {
    type: "category",
    data: cats,
    axisLabel: { ...baseText(t), hideOverlap: true },
    axisLine: { lineStyle: { color: t.axis } },
    axisTick: { show: false },
  };
  const grid = { left: 4, right: 12, top: showLegend ? 30 : 10, bottom: 4, containLabel: true };
  const target = typeof w.options.target === "number" ? w.options.target : null;
  const markLine = target !== null
    ? {
        silent: true,
        symbol: "none",
        lineStyle: { color: t.text, type: "dashed", width: 1 },
        label: { color: t.text, fontSize: 11, formatter: `${w.options.target_label || "Target"}: ${formatNumber(target, fmt)}`, position: "insideEndTop" },
        data: [{ yAxis: target }],
      }
    : undefined;

  switch (w.type) {
    case "line":
    case "area":
      return {
        grid, legend: legend(t, showLegend),
        tooltip: tooltip(t, "axis", fmt, { axisPointer: { type: "line", lineStyle: { color: t.axis } } }),
        xAxis: { ...catAxis, boundaryGap: false }, yAxis: valueAxis,
        series: (p.series.map((s, i) => ({
          type: "line", name: s.name, data: s.values, smooth: false, showSymbol: s.values.length <= 2, symbolSize: 8,
          lineStyle: { width: 2 }, color: colorFor(s.name, names, t), emphasis: { focus: "series" },
          areaStyle: w.type === "area" ? { opacity: 0.12 } : undefined, connectNulls: false,
          markLine: i === 0 ? markLine : undefined,
        })) as any[]).concat(p.target ? [targetSeries(p.target, t, false)] : []),
      };
    case "bar":
    case "stacked_bar":
    case "column":
    case "stacked_column":
    case "combo": {
      const horizontal = w.type === "bar" || w.type === "stacked_bar";
      const stacked = w.type.startsWith("stacked");
      const series = p.series.map((s, i) => {
        const asLine = w.type === "combo" && i > 0;
        const color = colorFor(s.name, names, t);
        if (asLine) {
          return { type: "line", name: s.name, data: s.values, color, lineStyle: { width: 2 }, symbolSize: 8, showSymbol: true, emphasis: { focus: "series" } };
        }
        const lastInStack = !stacked || i === p.series.length - 1;
        return {
          type: "bar", name: s.name, data: s.values, color, stack: stacked ? "s" : undefined, barMaxWidth: 36,
          barGap: "8%",
          itemStyle: {
            // rounded data-end only, 2px surface gap between neighbouring fills
            borderRadius: lastInStack ? (horizontal ? [0, 4, 4, 0] : [4, 4, 0, 0]) : 0,
            borderColor: t.surface,
            borderWidth: stacked ? 1 : 0,
          },
          emphasis: { focus: "series" },
          markLine: i === 0 ? markLine : undefined,
        };
      });
      // horizontal bars: largest at the top
      const hCats = horizontal ? [...cats].reverse() : cats;
      const rev: any[] = horizontal ? series.map((s: any) => ({ ...s, data: [...s.data].reverse() })) : series;
      const hSeries = p.target ? [...rev, targetSeries(horizontal ? { ...p.target, values: [...p.target.values].reverse() } : p.target, t, horizontal)] : rev;
      const markHorizontal = horizontal && markLine ? { ...markLine, data: [{ xAxis: target }] } : markLine;
      if (horizontal && hSeries[0]) (hSeries[0] as any).markLine = markHorizontal;
      return {
        grid, legend: legend(t, showLegend),
        tooltip: tooltip(t, "axis", fmt, { axisPointer: { type: "shadow", shadowStyle: { color: t.dark ? "rgba(255,255,255,.04)" : "rgba(0,0,0,.035)" } } }),
        xAxis: horizontal ? valueAxis : catAxis,
        yAxis: horizontal ? { ...catAxis, data: hCats } : valueAxis,
        series: hSeries,
      };
    }
    case "donut":
    case "pie": {
      const s = p.series[0];
      const data = p.categories.map((c, i) => ({ name: catLabel(c, p.granularity), value: s?.values[i] ?? 0, raw: c }));
      const order = data.map((d) => d.name);
      return {
        legend: { ...legend(t, w.options.show_legend ?? true), orient: "vertical", left: "right", top: "middle" },
        tooltip: tooltip(t, "item", fmt, { formatter: (x: any) => `${x.marker} ${x.name}<br/><b>${formatNumber(x.value, { ...fmt, compact: false })}</b> · ${x.percent}%` }),
        series: [{
          type: "pie", radius: w.type === "donut" ? ["52%", "78%"] : [0, "78%"], center: ["38%", "52%"],
          data: data.map((d) => ({ ...d, itemStyle: { color: colorFor(d.name, order, t), borderColor: t.surface, borderWidth: 2 } })),
          label: { show: false }, emphasis: { scale: true, scaleSize: 4 }, avoidLabelOverlap: true,
        }],
      };
    }
    case "scatter": {
      const mi = r.fields.map((f, i) => (f.kind === "measure" ? i : -1)).filter((i) => i >= 0);
      const di = r.fields.findIndex((f) => f.kind === "dimension");
      const xl = measureLabel(r.fields[mi[0]], w, 0);
      const yl = measureLabel(r.fields[mi[1]], w, 1);
      return {
        grid: { ...grid, top: 16, bottom: 20, left: 8 },
        tooltip: tooltip(t, "item", fmt, {
          formatter: (x: any) => `${x.data[2] ?? ""}<br/>${xl}: <b>${formatNumber(x.data[0], fmt)}</b><br/>${yl}: <b>${formatNumber(x.data[1], fmt)}</b>`,
        }),
        xAxis: { ...valueAxis, name: xl, nameLocation: "middle", nameGap: 24, nameTextStyle: baseText(t), splitLine: { lineStyle: { color: t.grid } } },
        yAxis: { ...valueAxis, name: yl, nameTextStyle: baseText(t) },
        series: [{
          type: "scatter", symbolSize: 9, color: t.series[0],
          itemStyle: { borderColor: t.surface, borderWidth: 2, opacity: 0.85 },
          data: r.rows.map((row) => [num(row[mi[0]]), num(row[mi[1]]), di >= 0 ? row[di] : null]),
        }],
      };
    }
    default:
      return {};
  }
}

/** Which category value did the user click (for cross-filter / drill)? */
export function clickedCategory(w: Widget, r: QueryResult, params: any): { field: string; value: unknown; granularity: string | null } | null {
  const p = pivot(r, w);
  if (!p.dimField) return null;
  let idx: number = params.dataIndex;
  if ((w.type === "bar" || w.type === "stacked_bar") && typeof idx === "number") idx = p.categories.length - 1 - idx;
  if (w.type === "donut" || w.type === "pie") idx = params.dataIndex;
  if (idx === undefined || idx < 0 || idx >= p.categories.length) return null;
  return { field: p.dimField, value: p.categories[idx], granularity: p.granularity };
}
