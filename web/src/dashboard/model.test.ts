import { controlToFilter, datePreset, filtersForWidget, globalFilters, nextGranularity, specWithDrill } from "./model";
import type { DashboardConfig, FilterControl, Widget } from "../lib/types";

const ctl = (over: Partial<FilterControl> = {}): FilterControl => ({ id: "f1", field: "Region", type: "multi_select", label: "Region", scope: "all", ...over });
const widget = (id: string, over: Partial<Widget> = {}): Widget =>
  ({ id, type: "line", title: id, layout: { x: 0, y: 0, w: 6, h: 6 }, options: {}, query: { dimensions: [{ field: "Order Date", granularity: "year" }], measures: [{ field: "Revenue", agg: "sum" }] }, ...over }) as Widget;

describe("drill-down", () => {
  it("walks year → quarter → month → day and stops", () => {
    expect(nextGranularity("year")).toBe("quarter");
    expect(nextGranularity("quarter")).toBe("month");
    expect(nextGranularity("month")).toBe("day");
    expect(nextGranularity("day")).toBeNull();
    expect(nextGranularity(undefined)).toBeNull();
  });
  it("rewrites the time dimension granularity and keeps the stored widget untouched", () => {
    const w = widget("w1");
    const s = specWithDrill(w, { path: [{ granularity: "year", value: "2024-01-01", label: "2024" }] });
    expect(s.dimensions![0].granularity).toBe("quarter");
    expect(w.query.dimensions![0].granularity).toBe("year");
  });
  it("adds one period filter per drill level on the time field", () => {
    const cfg = { widgets: [], filters: [] } as unknown as DashboardConfig;
    const f = filtersForWidget(widget("w1"), cfg, {}, [], {
      path: [
        { granularity: "year", value: "2024-01-01", label: "2024" },
        { granularity: "quarter", value: "2024-04-01", label: "Q2" },
      ],
    });
    expect(f).toEqual([
      { field: "Order Date", op: "period", granularity: "year", value: "2024-01-01" },
      { field: "Order Date", op: "period", granularity: "quarter", value: "2024-04-01" },
    ]);
  });
});

describe("filter controls → backend filters", () => {
  it("maps each control kind to an operator the API accepts", () => {
    expect(controlToFilter(ctl(), { kind: "values", values: ["West"] })).toEqual({ field: "Region", op: "in", values: ["West"] });
    expect(controlToFilter(ctl(), { kind: "values", values: [] })).toBeNull();
    expect(controlToFilter(ctl({ field: "d" }), { kind: "date", from: "2024-01-01" })).toEqual({ field: "d", op: "date_range", value: { from: "2024-01-01", to: null } });
    expect(controlToFilter(ctl({ field: "d" }), { kind: "date", preset: "data:3:month" })).toEqual({ field: "d", op: "relative", value: { last: 3, unit: "month", anchor: "data" } });
    expect(controlToFilter(ctl({ field: "n" }), { kind: "range", min: 1, max: 5 })).toEqual({ field: "n", op: "between", value: [1, 5] });
    expect(controlToFilter(ctl({ field: "n" }), { kind: "range", min: 1 })).toEqual({ field: "n", op: "gte", value: 1 });
    expect(controlToFilter(ctl({ field: "n" }), { kind: "range", max: 9 })).toEqual({ field: "n", op: "lte", value: 9 });
    expect(controlToFilter(ctl({ field: "t" }), { kind: "text", text: "  acme " })).toEqual({ field: "t", op: "contains", value: "acme" });
    expect(controlToFilter(ctl(), { kind: "text", text: "   " })).toBeNull();
    expect(controlToFilter(ctl(), undefined)).toBeNull();
  });

  it("respects per-widget scope and never cross-filters the source widget", () => {
    const scoped = ctl({ id: "f2", field: "Channel", scope: ["w2"] });
    const cfg = { widgets: [], filters: [ctl(), scoped] } as unknown as DashboardConfig;
    const controls = { f1: { kind: "values" as const, values: ["West"] }, f2: { kind: "values" as const, values: ["Online"] } };
    const cross = [{ sourceWidget: "w1", field: "Category", values: ["Furniture"] }];
    const w1 = filtersForWidget(widget("w1"), cfg, controls, cross);
    const w2 = filtersForWidget(widget("w2"), cfg, controls, cross);
    expect(w1.map((f) => f.field)).toEqual(["Region"]);
    expect(w2.map((f) => f.field)).toEqual(["Region", "Channel", "Category"]);
    // exports/global use only dashboard-wide controls + cross filters
    expect(globalFilters(cfg, controls, cross).map((f) => f.field)).toEqual(["Region", "Category"]);
  });

  it("computes inclusive calendar presets in UTC", () => {
    const now = new Date(Date.UTC(2024, 2, 10, 23, 59));
    expect(datePreset("7d", now)).toEqual({ from: "2024-03-04", to: "2024-03-10" });
    expect(datePreset("ytd", now)).toEqual({ from: "2024-01-01", to: "2024-03-10" });
    expect(datePreset("unknown", now)).toEqual({});
  });
});
