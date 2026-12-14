import { useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import { Calendar, ChevronDown, Search, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Button, Checkbox, Input, Spinner } from "../components/ui";
import { formatPeriod } from "../lib/format";
import type { FilterControl } from "../lib/types";
import type { ControlValue, CrossFilter, DataSource } from "./model";

function Popover({ label, active, children, width = "w-72" }: { label: React.ReactNode; active: boolean; children: (close: () => void) => React.ReactNode; width?: string }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const h = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && setOpen(false);
    const k = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", h);
    document.addEventListener("keydown", k);
    return () => {
      document.removeEventListener("mousedown", h);
      document.removeEventListener("keydown", k);
    };
  }, [open]);
  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((o) => !o)}
        className={clsx(
          "inline-flex h-8 max-w-64 items-center gap-1.5 rounded-md border px-2.5 text-[13px] transition-colors",
          active ? "border-accent/40 bg-accent-soft text-ink" : "border-line bg-panel text-ink-2 hover:bg-subtle",
        )}
      >
        <span className="truncate">{label}</span>
        <ChevronDown className="size-3.5 shrink-0 text-ink-3" aria-hidden />
      </button>
      {open && (
        <div role="dialog" className={clsx("absolute left-0 z-40 mt-1 rounded-lg border border-line bg-panel p-3 shadow-[var(--shadow-pop)]", width)}>
          {children(() => setOpen(false))}
        </div>
      )}
    </div>
  );
}

function MultiSelect({ c, value, onChange, source }: { c: FilterControl; value?: ControlValue; onChange: (v: ControlValue | undefined) => void; source: DataSource }) {
  const [search, setSearch] = useState("");
  const [debounced, setDebounced] = useState("");
  useEffect(() => {
    const t = setTimeout(() => setDebounced(search), 200);
    return () => clearTimeout(t);
  }, [search]);
  const selected = value?.kind === "values" ? value.values : [];
  const q = useQuery({ queryKey: ["values", source.cacheKey, c.field, debounced], queryFn: () => source.values(c.field, debounced || undefined), staleTime: 300_000 });
  const label = selected.length === 0 ? c.label : selected.length === 1 ? `${c.label}: ${String(selected[0])}` : `${c.label}: ${selected.length} selected`;
  const toggle = (v: unknown) => {
    const next = selected.some((s) => s === v) ? selected.filter((s) => s !== v) : [...selected, v];
    onChange(next.length ? { kind: "values", values: next } : undefined);
  };
  return (
    <Popover label={label} active={selected.length > 0}>
      {() => (
        <div className="space-y-2">
          <div className="relative">
            <Search className="pointer-events-none absolute top-2 left-2 size-4 text-ink-3" aria-hidden />
            <Input autoFocus placeholder={`Search ${c.label}`} value={search} onChange={(e) => setSearch(e.target.value)} className="pl-8" aria-label={`Search ${c.label}`} />
          </div>
          <div className="max-h-60 space-y-1.5 overflow-y-auto py-1">
            {q.isLoading ? (
              <Spinner />
            ) : q.error ? (
              <p className="text-[12px] text-critical">Could not load values.</p>
            ) : q.data?.values.length ? (
              q.data.values.map((v) => (
                <Checkbox
                  key={String(v.value)}
                  checked={selected.some((s) => s === v.value)}
                  onChange={() => toggle(v.value)}
                  label={
                    <span className="flex justify-between gap-3">
                      <span className="truncate">{v.value === null ? "(blank)" : String(v.value)}</span>
                      <span className="text-ink-3 tabular">{v.count.toLocaleString()}</span>
                    </span>
                  }
                />
              ))
            ) : (
              <p className="text-[12px] text-ink-3">No matching values.</p>
            )}
          </div>
          {selected.length > 0 && (
            <Button size="sm" variant="ghost" onClick={() => onChange(undefined)}>
              Clear selection
            </Button>
          )}
        </div>
      )}
    </Popover>
  );
}

const PRESETS = [
  { id: "data:7:day", label: "Last 7 days of data" },
  { id: "data:30:day", label: "Last 30 days of data" },
  { id: "data:3:month", label: "Last 3 months of data" },
  { id: "data:12:month", label: "Last 12 months of data" },
  { id: "30d", label: "Last 30 days (calendar)" },
  { id: "ytd", label: "Year to date" },
];

function DateRange({ c, value, onChange }: { c: FilterControl; value?: ControlValue; onChange: (v: ControlValue | undefined) => void }) {
  const v = value?.kind === "date" ? value : undefined;
  const [from, setFrom] = useState(v?.from ?? "");
  const [to, setTo] = useState(v?.to ?? "");
  const label = !v
    ? c.label
    : v.preset
      ? `${c.label}: ${PRESETS.find((p) => p.id === v.preset)?.label ?? v.preset}`
      : `${c.label}: ${v.from ? formatPeriod(v.from, "day") : "…"} – ${v.to ? formatPeriod(v.to, "day") : "…"}`;
  return (
    <Popover label={<span className="inline-flex items-center gap-1.5"><Calendar className="size-3.5" aria-hidden />{label}</span>} active={!!v} width="w-80">
      {(close) => (
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-1.5">
            {PRESETS.map((p) => (
              <button
                key={p.id}
                type="button"
                onClick={() => {
                  const { from: f, to: t } = p.id.startsWith("data:") ? {} : presetDates(p.id);
                  onChange({ kind: "date", preset: p.id, from: f, to: t });
                  close();
                }}
                className={clsx("rounded-md border px-2 py-1.5 text-left text-[12px] hover:bg-subtle", v?.preset === p.id ? "border-accent bg-accent-soft" : "border-line")}
              >
                {p.label}
              </button>
            ))}
          </div>
          <div className="grid grid-cols-2 gap-2">
            <label className="text-[12px] text-ink-2">
              From
              <Input type="date" value={from} onChange={(e) => setFrom(e.target.value)} className="mt-1" />
            </label>
            <label className="text-[12px] text-ink-2">
              To
              <Input type="date" value={to} onChange={(e) => setTo(e.target.value)} className="mt-1" />
            </label>
          </div>
          <div className="flex justify-between">
            <Button size="sm" variant="ghost" onClick={() => { setFrom(""); setTo(""); onChange(undefined); close(); }}>
              Clear
            </Button>
            <Button size="sm" variant="primary" disabled={!from && !to} onClick={() => { onChange({ kind: "date", from: from || undefined, to: to || undefined }); close(); }}>
              Apply
            </Button>
          </div>
        </div>
      )}
    </Popover>
  );
}

function presetDates(id: string) {
  // imported lazily to keep this component free of date math
  const now = new Date();
  const d = (n: number) => new Date(now.getTime() - n * 864e5).toISOString().slice(0, 10);
  if (id === "30d") return { from: d(29), to: d(0) };
  if (id === "ytd") return { from: `${now.getFullYear()}-01-01`, to: d(0) };
  return {};
}

function NumericRange({ c, value, onChange, source }: { c: FilterControl; value?: ControlValue; onChange: (v: ControlValue | undefined) => void; source: DataSource }) {
  const v = value?.kind === "range" ? value : undefined;
  const r = useQuery({ queryKey: ["range", source.cacheKey, c.field], queryFn: () => source.range(c.field), staleTime: 300_000 });
  const [min, setMin] = useState(v?.min?.toString() ?? "");
  const [max, setMax] = useState(v?.max?.toString() ?? "");
  const label = v ? `${c.label}: ${v.min ?? "…"} – ${v.max ?? "…"}` : c.label;
  return (
    <Popover label={label} active={!!v}>
      {(close) => (
        <div className="space-y-3">
          {r.data && <p className="text-[12px] text-ink-3">Data ranges from {String(r.data.min)} to {String(r.data.max)}.</p>}
          <div className="grid grid-cols-2 gap-2">
            <Input type="number" placeholder="Min" aria-label="Minimum" value={min} onChange={(e) => setMin(e.target.value)} />
            <Input type="number" placeholder="Max" aria-label="Maximum" value={max} onChange={(e) => setMax(e.target.value)} />
          </div>
          <div className="flex justify-between">
            <Button size="sm" variant="ghost" onClick={() => { setMin(""); setMax(""); onChange(undefined); close(); }}>Clear</Button>
            <Button size="sm" variant="primary" onClick={() => {
              const lo = min === "" ? undefined : Number(min);
              const hi = max === "" ? undefined : Number(max);
              onChange(lo === undefined && hi === undefined ? undefined : { kind: "range", min: lo, max: hi });
              close();
            }}>Apply</Button>
          </div>
        </div>
      )}
    </Popover>
  );
}

function TextSearch({ c, value, onChange }: { c: FilterControl; value?: ControlValue; onChange: (v: ControlValue | undefined) => void }) {
  const [text, setText] = useState(value?.kind === "text" ? value.text : "");
  useEffect(() => {
    const t = setTimeout(() => onChange(text.trim() ? { kind: "text", text } : undefined), 350);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text]);
  return (
    <div className="relative">
      <Search className="pointer-events-none absolute top-2 left-2 size-4 text-ink-3" aria-hidden />
      <Input value={text} onChange={(e) => setText(e.target.value)} placeholder={c.label} aria-label={c.label} className="w-48 pl-8" />
    </div>
  );
}

export function FilterBar({
  controls,
  values,
  onChange,
  cross,
  onClearCross,
  onReset,
  source,
}: {
  controls: FilterControl[];
  values: Record<string, ControlValue>;
  onChange: (id: string, v: ControlValue | undefined) => void;
  cross: CrossFilter[];
  onClearCross: (i: number) => void;
  onReset: () => void;
  source: DataSource;
}) {
  const active = Object.keys(values).length + cross.length;
  if (!controls.length && !cross.length) return null;
  return (
    <div className="flex flex-wrap items-center gap-2" role="toolbar" aria-label="Dashboard filters">
      {controls.map((c) =>
        c.type === "multi_select" ? (
          <MultiSelect key={c.id} c={c} value={values[c.id]} onChange={(v) => onChange(c.id, v)} source={source} />
        ) : c.type === "date_range" ? (
          <DateRange key={c.id} c={c} value={values[c.id]} onChange={(v) => onChange(c.id, v)} />
        ) : c.type === "numeric_range" ? (
          <NumericRange key={c.id} c={c} value={values[c.id]} onChange={(v) => onChange(c.id, v)} source={source} />
        ) : (
          <TextSearch key={c.id} c={c} value={values[c.id]} onChange={(v) => onChange(c.id, v)} />
        ),
      )}
      {cross.map((x, i) => (
        <span key={i} className="inline-flex h-8 items-center gap-1.5 rounded-md border border-accent/40 bg-accent-soft px-2.5 text-[13px] text-ink">
          {x.field}: {x.values.map(String).join(", ")}
          <button type="button" aria-label={`Remove ${x.field} filter`} onClick={() => onClearCross(i)} className="text-ink-3 hover:text-ink">
            <X className="size-3.5" />
          </button>
        </span>
      ))}
      {active > 0 && (
        <Button size="sm" variant="ghost" onClick={onReset}>
          Reset filters
        </Button>
      )}
    </div>
  );
}
