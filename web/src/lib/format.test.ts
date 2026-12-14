import { formatBytes, formatCell, formatChange, formatNumber, formatPeriod } from "./format";

describe("formatNumber", () => {
  it("handles empties and non-numbers", () => {
    expect(formatNumber(null)).toBe("—");
    expect(formatNumber("")).toBe("—");
    expect(formatNumber("abc")).toBe("abc");
  });
  it("formats currency, percent and compact values", () => {
    expect(formatNumber(1234.5, { style: "currency", currency: "USD", compact: false })).toMatch(/\$1,234\.5/);
    expect(formatNumber(0.1234, { style: "percent" })).toMatch(/12\.3\s?%/);
    expect(formatNumber(1_500_000, { compact: true })).toMatch(/1\.5M/);
  });
  it("keeps axis ticks distinct when decimals are not forced", () => {
    const ticks = [1_200_000, 1_500_000, 1_800_000, 2_100_000].map((v) => formatNumber(v, { style: "currency", compact: true }));
    expect(new Set(ticks).size).toBe(ticks.length);
  });
});

describe("other formatters", () => {
  it("formats signed percentage changes", () => {
    expect(formatChange(0.125)).toMatch(/^\+12\.5%$/);
    expect(formatChange(-0.5)).toMatch(/50(\.0)?%$/);
    expect(formatChange(null)).toBe("—");
  });
  it("labels periods by granularity", () => {
    expect(formatPeriod("2024-04-01", "quarter")).toMatch(/Q2 2024/);
    expect(formatPeriod("2024-04-01", "year")).toBe("2024");
  });
  it("formats cells and sizes", () => {
    expect(formatCell(null)).toBe("");
    expect(formatBytes(1536)).toMatch(/1\.5\s?KB/);
  });
});
