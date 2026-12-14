import { buildChartOption, clickedCategory, pivot } from "./options";
import { CATEGORICAL, chartTheme } from "./palette";
import { matchRegion } from "./geo";
import type { QueryResult, Widget } from "../lib/types";

const w = (over: Partial<Widget> = {}): Widget =>
  ({ id: "w", type: "column", title: "t", layout: { x: 0, y: 0, w: 6, h: 6 }, options: {}, query: { dimensions: [{ field: "Region" }], measures: [{ field: "Revenue", agg: "sum" }] }, ...over }) as Widget;

const byRegion: QueryResult = {
  columns: ["d0", "b0", "m0"],
  rows: [
    ["West", "Online", 10],
    ["West", "Other", 3],
    ["East", "Online", 7],
    ["East", "Retail", 2],
  ],
  elapsed_ms: 1,
  truncated: false,
  fields: [
    { key: "d0", field: "Region", kind: "dimension" },
    { key: "b0", field: "Channel", kind: "breakdown" },
    { key: "m0", field: "Revenue", kind: "measure", agg: "sum" },
  ],
};

describe("pivot", () => {
  it("builds one series per breakdown value with 'Other' last and gaps as null", () => {
    const p = pivot(byRegion, w());
    expect(p.categories).toEqual(["West", "East"]);
    expect(p.series.map((s) => s.name)).toEqual(["Online", "Retail", "Other"]);
    expect(p.series.find((s) => s.name === "Retail")!.values).toEqual([null, 2]);
  });
});

describe("buildChartOption", () => {
  const ctx = { theme: chartTheme(false), fmt: {}, compact: false };
  it("assigns categorical colours in fixed order and shows a legend for 2+ series", () => {
    const o: any = buildChartOption(w({ type: "stacked_column" }), byRegion, ctx);
    expect(o.series).toHaveLength(3);
    expect(o.series[0].color ?? o.series[0].itemStyle?.color).toBe(CATEGORICAL.light[0]);
    expect(o.series[1].color ?? o.series[1].itemStyle?.color).toBe(CATEGORICAL.light[1]);
    expect(o.legend?.show ?? true).toBe(true);
    expect(o.tooltip).toBeTruthy();
  });
  it("uses a single value axis for combo charts (no dual axis)", () => {
    const combo: QueryResult = {
      ...byRegion,
      columns: ["d0", "m0", "m1"],
      rows: [["West", 10, 4], ["East", 7, 3]],
      fields: [
        { key: "d0", field: "Region", kind: "dimension" },
        { key: "m0", field: "Revenue", kind: "measure", agg: "sum" },
        { key: "m1", field: "Profit", kind: "measure", agg: "sum" },
      ],
    };
    const o: any = buildChartOption(w({ type: "combo" }), combo, ctx);
    const yAxes = Array.isArray(o.yAxis) ? o.yAxis : [o.yAxis];
    expect(yAxes).toHaveLength(1);
    expect(o.series.map((s: any) => s.type)).toEqual(["bar", "line"]);
  });
  it("maps a clicked mark back to the category value for cross-filtering", () => {
    const hit = clickedCategory(w(), byRegion, { dataIndex: 1, name: "East" });
    expect(hit).toMatchObject({ field: "Region", value: "East" });
  });
});

describe("map region matching", () => {
  const names = new Set(["United States of America", "United Kingdom", "Germany"]);
  it("resolves aliases and case-insensitive names", () => {
    expect(matchRegion("USA", "world", names)).toBe("United States of America");
    expect(matchRegion("germany", "world", names)).toBe("Germany");
    expect(matchRegion("Atlantis", "world", names)).toBeNull();
    expect(matchRegion("CA", "us", new Set(["California"]))).toBe("California");
  });
});

describe("data-driven target", () => {
  const ctx = { theme: chartTheme(false), fmt: {}, compact: false };
  const withTarget: QueryResult = {
    columns: ["d0", "m0", "t0"],
    rows: [["West", 10, 12], ["East", 7, 5]],
    elapsed_ms: 1,
    truncated: false,
    fields: [
      { key: "d0", field: "Region", kind: "dimension" },
      { key: "m0", field: "Revenue", kind: "measure", agg: "sum" },
      { key: "t0", field: "Quota", kind: "target", agg: "sum", label: "Quota" },
    ],
  };
  it("is kept out of the measure series and aligned per category", () => {
    const p = pivot(withTarget, w());
    expect(p.series).toHaveLength(1);
    expect(p.target).toEqual({ label: "Quota", values: [12, 5] });
  });
  it("draws a dashed line in the text ink with a legend entry, not a categorical colour", () => {
    const o: any = buildChartOption(w({ type: "column" }), withTarget, ctx);
    const tgt = o.series.find((s: any) => s.name === "Quota");
    expect(tgt.type).toBe("line");
    expect(tgt.lineStyle.type).toBe("dashed");
    expect(tgt.color).toBe(chartTheme(false).text);
    expect(CATEGORICAL.light).not.toContain(tgt.color);
    expect(o.legend?.show ?? true).toBe(true);
  });
  it("uses [value, index] pairs on horizontal bars, matching the reversed category order", () => {
    const o: any = buildChartOption(w({ type: "bar" }), withTarget, ctx);
    const tgt = o.series.find((s: any) => s.name === "Quota");
    expect(tgt.type).toBe("scatter");
    expect(o.yAxis.data).toEqual(["East", "West"]);
    expect(tgt.data).toEqual([[5, 0], [12, 1]]);
  });
});
