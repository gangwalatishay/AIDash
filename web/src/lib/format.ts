/** Number/date formatting shared by charts, KPI cards and tables (mirrors backend render.fmt_value). */

export interface NumberFormat {
  style?: "number" | "currency" | "percent";
  currency?: string;
  decimals?: number;
  compact?: boolean;
}

export function formatNumber(v: unknown, f: NumberFormat = {}): string {
  if (v === null || v === undefined || v === "") return "—";
  const n = typeof v === "number" ? v : Number(v);
  if (!Number.isFinite(n)) return String(v);
  const style = f.style ?? "number";
  const compact = f.compact ?? Math.abs(n) >= 100_000;
  const opts: Intl.NumberFormatOptions = {};
  if (style === "currency") {
    opts.style = "currency";
    opts.currency = f.currency || "USD";
  }
  if (style === "percent") opts.style = "percent";
  if (compact && style !== "percent") {
    opts.notation = "compact";
    opts.maximumFractionDigits = f.decimals ?? 1;
  } else {
    const d = f.decimals ?? (style === "percent" ? 1 : Number.isInteger(n) ? 0 : 2);
    opts.minimumFractionDigits = style === "currency" && !compact ? Math.min(d, 2) : 0;
    opts.maximumFractionDigits = d;
  }
  try {
    return new Intl.NumberFormat(undefined, opts).format(n);
  } catch {
    return n.toLocaleString();
  }
}

export function formatChange(change: number | null | undefined): string {
  if (change === null || change === undefined || !Number.isFinite(change)) return "—";
  const s = formatNumber(Math.abs(change), { style: "percent", decimals: 1 });
  return `${change > 0 ? "+" : change < 0 ? "−" : ""}${s}`;
}

const GRAN_FMT: Record<string, Intl.DateTimeFormatOptions> = {
  year: { year: "numeric" },
  quarter: { year: "numeric", month: "short" },
  month: { year: "numeric", month: "short" },
  week: { year: "numeric", month: "short", day: "numeric" },
  day: { year: "numeric", month: "short", day: "numeric" },
};

export function formatPeriod(v: unknown, granularity?: string | null): string {
  if (v === null || v === undefined) return "(blank)";
  const s = String(v);
  if (!/^\d{4}-\d{2}-\d{2}/.test(s)) return s;
  const d = new Date(s.length === 10 ? `${s}T00:00:00Z` : s);
  if (Number.isNaN(d.getTime())) return s;
  if (granularity === "quarter") return `Q${Math.floor(d.getUTCMonth() / 3) + 1} ${d.getUTCFullYear()}`;
  return new Intl.DateTimeFormat(undefined, { ...(GRAN_FMT[granularity ?? "day"] ?? GRAN_FMT.day), timeZone: "UTC" }).format(d);
}

export function formatCell(v: unknown, type?: string, fmt?: NumberFormat): string {
  if (v === null || v === undefined) return "";
  if (type === "currency") return formatNumber(v, { style: "currency", compact: false, ...fmt });
  if (type === "percentage") return formatNumber(v, { style: "percent", ...fmt });
  if (type === "date") return formatPeriod(v, "day");
  if (typeof v === "number") return formatNumber(v, { compact: false, ...fmt });
  if (typeof v === "boolean") return v ? "true" : "false";
  return String(v);
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 ** 2).toFixed(1)} MB`;
}

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return "never";
  const t = new Date(iso).getTime();
  const s = Math.round((Date.now() - t) / 1000);
  const abs = Math.abs(s);
  const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
  if (abs < 60) return rtf.format(-s, "second");
  if (abs < 3600) return rtf.format(-Math.round(s / 60), "minute");
  if (abs < 86400) return rtf.format(-Math.round(s / 3600), "hour");
  if (abs < 86400 * 30) return rtf.format(-Math.round(s / 86400), "day");
  return new Date(iso).toLocaleDateString();
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export const TYPE_LABELS: Record<string, string> = {
  integer: "Integer", float: "Decimal", currency: "Currency", percentage: "Percentage", date: "Date",
  datetime: "Date & time", boolean: "Boolean", category: "Category", text: "Text", identifier: "Identifier",
  geo_country: "Country", geo_state: "State / region", geo_city: "City",
};

export const NUMERIC_TYPES = new Set(["integer", "float", "currency", "percentage"]);
export const TIME_TYPES = new Set(["date", "datetime"]);
