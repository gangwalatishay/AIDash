import { useMutation, useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import { ArrowDown, ArrowUp, CheckCircle2, GitCompare, GripVertical, History, Plus, RotateCcw, Sparkles, Trash2, Wand2, XCircle } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Badge, Button, Callout, Card, CardHeader, ConfirmDialog, EmptyState, ErrorState, Field, IconButton, Input, Modal, Select, Skeleton, SkeletonRows, Spinner, Textarea, toast } from "../components/ui";
import { DataTable } from "../charts/WidgetBody";
import { ApiError, api, errorMessage } from "../lib/api";
import { formatChange, formatCell, formatDateTime, formatNumber, TYPE_LABELS } from "../lib/format";
import { queryClient, useOrgId, useRole } from "../lib/session";
import type { CalcField, Column, Dataset, RecipeStep, Version } from "../lib/types";
import { useVersionDetail } from "./DatasetPages";

/* ------------------------------------------------------------------ cleaning recipe */

const OPS: { op: string; label: string; needs: ("column" | "columns" | "to" | "type" | "mode" | "find" | "strategy" | "operator" | "value" | "unpivot")[] }[] = [
  { op: "trim", label: "Trim whitespace", needs: [] },
  { op: "change_case", label: "Change text case", needs: ["column", "mode"] },
  { op: "replace", label: "Find & replace values", needs: ["column", "find"] },
  { op: "fill_nulls", label: "Fill empty values", needs: ["column", "strategy"] },
  { op: "drop_nulls", label: "Remove rows with empty values", needs: ["column"] },
  { op: "remove_duplicates", label: "Remove duplicate rows", needs: [] },
  { op: "drop_invalid", label: "Remove rows with invalid values", needs: ["column"] },
  { op: "remove_subtotals", label: "Remove subtotal / total rows", needs: [] },
  { op: "filter_rows", label: "Keep only rows where…", needs: ["column", "operator", "value"] },
  { op: "cast", label: "Change column type", needs: ["column", "type"] },
  { op: "rename", label: "Rename column", needs: ["column", "to"] },
  { op: "drop_column", label: "Remove column", needs: ["column"] },
  { op: "unpivot", label: "Unpivot columns into rows (crosstab → table)", needs: ["unpivot"] },
];

export function describeStep(s: RecipeStep): string {
  const c = s.column ? `“${s.column}”` : "";
  switch (s.op) {
    case "trim": return Array.isArray(s.columns) ? `Trim whitespace in ${(s.columns as string[]).join(", ")}` : "Trim whitespace in all text columns";
    case "change_case": return `Change ${c} to ${s.mode} case`;
    case "replace": return `Replace ${s.match === "contains" ? "text containing" : ""} “${s.find}” with ${s.replace == null ? "empty" : `“${s.replace}”`} in ${c}`;
    case "fill_nulls": return `Fill empty ${c} with ${s.strategy === "value" ? `“${s.value}”` : s.strategy}`;
    case "drop_nulls": return s.column ? `Remove rows where ${c} is empty` : "Remove rows with any empty value";
    case "remove_duplicates": return "Remove duplicate rows";
    case "drop_invalid": return `Remove rows with invalid ${c}`;
    case "remove_subtotals": return "Remove subtotal / total rows";
    case "filter_rows": return `Keep rows where ${c} ${String(s.operator).replace("_", " ")} “${s.value}”`;
    case "cast": return `Change ${c} to ${TYPE_LABELS[String(s.to)] ?? s.to}`;
    case "rename": return `Rename ${c} to “${s.to}”`;
    case "drop_column": return `Remove column ${c}`;
    case "unpivot": return `Unpivot ${(s.columns as string[]).length} columns into “${s.names_to}” and “${s.values_to}”`;
    default: return s.op;
  }
}

/** Column names visible after applying `steps` to `base` (renames and drops). */
function columnsAfter(base: string[], steps: RecipeStep[]): string[] {
  let cols = [...base];
  for (const s of steps) {
    if (s.op === "rename") cols = cols.map((c) => (c === s.column ? String(s.to) : c));
    else if (s.op === "drop_column") cols = cols.filter((c) => c !== s.column);
    else if (s.op === "unpivot" && Array.isArray(s.columns)) {
      const gone = new Set(s.columns as string[]);
      cols = [...cols.filter((c) => !gone.has(c)), String(s.names_to), String(s.values_to)];
    }
  }
  return cols;
}

function StepEditor({ columns, onAdd, initial }: { columns: string[]; onAdd: (s: RecipeStep) => void; initial?: Partial<RecipeStep> }) {
  const [s, setS] = useState<RecipeStep>({ op: "trim", ...initial } as RecipeStep);
  const def = OPS.find((o) => o.op === s.op)!;
  const set = (patch: Record<string, unknown>) => setS((x) => ({ ...x, ...patch }));
  const ready = def.needs.every((n) => {
    if (n === "column") return !!s.column || s.op === "drop_nulls";
    if (n === "to") return !!String(s.to ?? "").trim();
    if (n === "type") return !!s.to;
    if (n === "find") return s.find !== undefined && s.find !== "";
    if (n === "value") return s.value !== undefined && s.value !== "";
    if (n === "unpivot") {
      const picked = Array.isArray(s.columns) ? (s.columns as string[]) : [];
      const a = String(s.names_to ?? "").trim();
      const b = String(s.values_to ?? "").trim();
      const kept = columns.filter((c) => !picked.includes(c));
      return picked.length >= 2 && kept.length >= 1 && !!a && !!b && a !== b && !kept.includes(a) && !kept.includes(b);
    }
    return !!(s as any)[n];
  }) && (s.strategy !== "value" || (s.value !== undefined && s.value !== ""));
  return (
    <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (ready) onAdd(s); }}>
      <Field label="Transformation">{(id) => (
        <Select id={id} value={s.op} onChange={(e) => setS({ op: e.target.value, ...(s.column && OPS.find((o) => o.op === e.target.value)?.needs.includes("column") ? { column: s.column } : {}) } as RecipeStep)}>
          {OPS.map((o) => <option key={o.op} value={o.op}>{o.label}</option>)}
        </Select>
      )}</Field>
      {def.needs.includes("column") && (
        <Field label="Column">{(id) => (
          <Select id={id} value={String(s.column ?? "")} onChange={(e) => set({ column: e.target.value || undefined })}>
            <option value="">{s.op === "drop_nulls" ? "Any column" : "Choose…"}</option>
            {columns.map((c) => <option key={c} value={c}>{c}</option>)}
          </Select>
        )}</Field>
      )}
      {s.op === "change_case" && <Field label="Case">{(id) => <Select id={id} value={String(s.mode ?? "")} onChange={(e) => set({ mode: e.target.value })}><option value="">Choose…</option><option value="title">Title Case</option><option value="upper">UPPER</option><option value="lower">lower</option></Select>}</Field>}
      {s.op === "replace" && (
        <>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Find">{(id) => <Input id={id} value={String(s.find ?? "")} onChange={(e) => set({ find: e.target.value })} />}</Field>
            <Field label="Replace with" hint="Empty = blank value">{(id) => <Input id={id} value={String(s.replace ?? "")} onChange={(e) => set({ replace: e.target.value === "" ? null : e.target.value })} />}</Field>
          </div>
          <Select aria-label="Match" value={String(s.match ?? "exact")} onChange={(e) => set({ match: e.target.value })}><option value="exact">Whole value matches</option><option value="contains">Value contains the text</option></Select>
        </>
      )}
      {s.op === "fill_nulls" && (
        <div className="grid grid-cols-2 gap-2">
          <Field label="Fill with">{(id) => <Select id={id} value={String(s.strategy ?? "")} onChange={(e) => set({ strategy: e.target.value })}><option value="">Choose…</option><option value="zero">Zero</option><option value="mean">Average</option><option value="median">Median</option><option value="mode">Most common value</option><option value="forward">Previous row's value</option><option value="backward">Next row's value</option><option value="value">A fixed value</option></Select>}</Field>
          {s.strategy === "value" && <Field label="Value">{(id) => <Input id={id} value={String(s.value ?? "")} onChange={(e) => set({ value: e.target.value })} />}</Field>}
        </div>
      )}
      {s.op === "filter_rows" && (
        <div className="grid grid-cols-2 gap-2">
          <Select aria-label="Operator" value={String(s.operator ?? "")} onChange={(e) => set({ operator: e.target.value })}>
            <option value="">Choose…</option>
            {[["eq", "equals"], ["neq", "does not equal"], ["gt", "greater than"], ["gte", "at least"], ["lt", "less than"], ["lte", "at most"], ["contains", "contains"], ["not_contains", "does not contain"]].map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </Select>
          <Input aria-label="Value" value={String(s.value ?? "")} onChange={(e) => set({ value: e.target.value })} />
        </div>
      )}
      {s.op === "cast" && <Field label="New type">{(id) => <Select id={id} value={String(s.to ?? "")} onChange={(e) => set({ to: e.target.value })}><option value="">Choose…</option>{Object.entries(TYPE_LABELS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select>}</Field>}
      {s.op === "unpivot" && <UnpivotFields columns={columns} s={s} set={set} />}
      {s.op === "rename" && <Field label="New name">{(id) => <Input id={id} value={String(s.to ?? "")} onChange={(e) => set({ to: e.target.value })} />}</Field>}
      <Button type="submit" variant="primary" disabled={!ready} className="w-full">Add step</Button>
    </form>
  );
}

function UnpivotFields({ columns, s, set }: { columns: string[]; s: RecipeStep; set: (p: Record<string, unknown>) => void }) {
  const picked = Array.isArray(s.columns) ? (s.columns as string[]) : [];
  const toggle = (c: string) => set({ columns: picked.includes(c) ? picked.filter((x) => x !== c) : [...picked, c] });
  return (
    <>
      <p className="text-[12px] text-ink-3">
        For sheets laid out as a grid, e.g. one row per product and one column per month. The chosen columns become two columns:
        a label (the old column header) and its value. Empty cells are skipped.
      </p>
      <fieldset>
        <legend className="mb-1 text-[12px] font-medium text-ink-2">Columns to unpivot ({picked.length} selected)</legend>
        <div className="max-h-40 space-y-1 overflow-auto rounded-md border border-line p-2">
          {columns.map((c) => (
            <label key={c} className="flex items-center gap-2 text-[13px]">
              <input type="checkbox" checked={picked.includes(c)} onChange={() => toggle(c)} />
              {c}
            </label>
          ))}
        </div>
      </fieldset>
      <div className="grid grid-cols-2 gap-2">
        <Field label="Label column name" hint="e.g. Month">{(id) => <Input id={id} value={String(s.names_to ?? "")} onChange={(e) => set({ names_to: e.target.value })} />}</Field>
        <Field label="Value column name" hint="e.g. Sales">{(id) => <Input id={id} value={String(s.values_to ?? "")} onChange={(e) => set({ values_to: e.target.value })} />}</Field>
      </div>
    </>
  );
}

function quickFix(kind: string, column?: string, columns?: string[]): RecipeStep | null {
  switch (kind) {
    case "crosstab": return columns && columns.length >= 2 ? { op: "unpivot", columns, names_to: "Period", values_to: "Value" } : null;
    case "whitespace": return { op: "trim", columns: column ? [column] : "*" };
    case "inconsistent": return column ? { op: "change_case", column, mode: "title" } : null;
    case "duplicates": return { op: "remove_duplicates" };
    case "invalid": return column ? { op: "drop_invalid", column } : null;
    case "subtotals": return { op: "remove_subtotals" };
    default: return null;
  }
}

export function CleaningTab({ d }: { d: Dataset }) {
  const orgId = useOrgId();
  const v = useVersionDetail(orgId, d.id, d.current_version?.id);
  const saved = useMemo(() => (d.recipe ?? []) as RecipeStep[], [d.recipe]);
  const [steps, setSteps] = useState<RecipeStep[]>(saved);
  const [adding, setAdding] = useState<Partial<RecipeStep> | null>(null);
  useEffect(() => setSteps(saved), [saved]);
  const base = useMemo(() => (v.data?.version.base_schema ?? []).map((c: Column) => c.name), [v.data]);
  const dirty = JSON.stringify(steps) !== JSON.stringify(saved);

  const preview = useQuery<{ columns: string[]; rows: unknown[][]; effects: { step: string; rows: number; delta: number }[]; row_count: number; source_rows: number }>({
    queryKey: ["recipe-preview", orgId, d.id, d.current_version?.id, JSON.stringify(steps)],
    queryFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/recipe/preview`, { body: { recipe: steps } }),
    enabled: !!v.data,
    placeholderData: (p) => p,
    retry: false,
  });
  const save = useMutation({
    mutationFn: () => api<{ version: Version; warnings: string[] }>(`/api/orgs/${orgId}/datasets/${d.id}/recipe`, { method: "PUT", body: { recipe: steps } }),
    onSuccess: (r) => {
      queryClient.invalidateQueries({ queryKey: ["dataset", orgId, d.id] });
      toast.success(`Creating version ${r.version.version_number} with your cleaning steps.`);
      for (const w of r.warnings) toast.info(w);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  if (v.isLoading) return <Skeleton className="h-96" />;
  if (v.error || !v.data) return <ErrorState error={v.error} onRetry={() => v.refetch()} />;
  const issues = v.data.version.profile.issues
    .filter((i) => quickFix(i.kind, i.column ?? undefined, i.columns) || i.kind === "missing")
    .sort((a, b) => Number(b.kind === "crosstab") - Number(a.kind === "crosstab")); // reshaping comes first
  const move = (i: number, dir: -1 | 1) => setSteps((s) => { const n = [...s]; const [x] = n.splice(i, 1); n.splice(i + dir, 0, x); return n; });

  return (
    <div className="grid gap-6 xl:grid-cols-[380px_1fr]">
      <div className="space-y-4">
        {issues.length > 0 && (
          <Card>
            <CardHeader title="Suggested fixes" description="From the data quality scan." />
            <ul className="divide-y divide-line">
              {issues.slice(0, 8).map((i, k) => {
                const fix = quickFix(i.kind, i.column ?? undefined, i.columns);
                return (
                  <li key={k} className="flex items-center gap-2 px-4 py-2.5 text-[12px]">
                    <Sparkles className="size-3.5 shrink-0 text-ink-3" aria-hidden />
                    <span className="flex-1">{i.message}</span>
                    <Button size="sm" onClick={() => (i.kind === "missing" ? setAdding({ op: "fill_nulls", column: i.column ?? undefined }) : i.kind === "crosstab" && fix ? setAdding(fix) : fix && setSteps((s) => [...s, fix]))}>
                      {i.kind === "missing" ? "Fill…" : i.kind === "crosstab" ? "Unpivot…" : "Apply"}
                    </Button>
                  </li>
                );
              })}
            </ul>
          </Card>
        )}
        <Card>
          <CardHeader title="Cleaning steps" description="Applied in order to the original data. Your file is never modified." actions={<Button size="sm" icon={<Plus className="size-3.5" />} onClick={() => setAdding({})}>Add</Button>} />
          {steps.length === 0 ? (
            <p className="px-4 py-5 text-[13px] text-ink-3">No steps yet.</p>
          ) : (
            <ol className="divide-y divide-line">
              {steps.map((s, i) => {
                const eff = preview.data?.effects[i + 1] ?? preview.data?.effects.find((e) => e.step === describeStep(s));
                return (
                  <li key={(s.id as string) ?? i} className="flex items-center gap-2 px-3 py-2.5">
                    <GripVertical className="size-3.5 shrink-0 text-ink-3" aria-hidden />
                    <span className="w-5 text-[11px] text-ink-3 tabular">{i + 1}</span>
                    <div className="min-w-0 flex-1">
                      <div className="text-[13px]">{describeStep(s)}</div>
                      <div className="text-[11px] text-ink-3">
                        {s.auto ? "Added automatically · " : ""}
                        {eff && eff.delta !== 0 ? `${eff.delta > 0 ? "+" : ""}${eff.delta.toLocaleString()} rows` : eff ? "No rows removed" : ""}
                      </div>
                    </div>
                    <IconButton label="Move step up" disabled={i === 0} onClick={() => move(i, -1)}><ArrowUp className="size-3.5" /></IconButton>
                    <IconButton label="Move step down" disabled={i === steps.length - 1} onClick={() => move(i, 1)}><ArrowDown className="size-3.5" /></IconButton>
                    <IconButton label="Remove step" onClick={() => setSteps((x) => x.filter((_, j) => j !== i))}><Trash2 className="size-3.5" /></IconButton>
                  </li>
                );
              })}
            </ol>
          )}
          <div className="flex gap-2 border-t border-line p-3">
            <Button variant="primary" disabled={!dirty || !!preview.error} loading={save.isPending} onClick={() => save.mutate()}>Apply & create new version</Button>
            {dirty && <Button variant="ghost" onClick={() => setSteps(saved)}>Discard</Button>}
          </div>
        </Card>
      </div>
      <Card className="min-w-0">
        <CardHeader
          title="Preview"
          description={preview.data ? `${preview.data.row_count.toLocaleString()} of ${preview.data.source_rows.toLocaleString()} source rows after cleaning · first ${preview.data.rows.length} shown` : "Live preview of the cleaned data"}
          actions={preview.isFetching && <Spinner className="size-4" />}
        />
        {preview.error ? (
          <div className="p-4"><Callout tone="critical" title="A step can't be applied">{errorMessage(preview.error)}</Callout></div>
        ) : preview.data ? (
          <DataTable columns={preview.data.columns} rows={preview.data.rows} maxHeight={560} />
        ) : (
          <div className="p-4"><SkeletonRows rows={10} /></div>
        )}
      </Card>
      <Modal open={adding !== null} onClose={() => setAdding(null)} title="Add a cleaning step">
        {adding !== null && <StepEditor columns={columnsAfter(base, steps)} initial={adding} onAdd={(s) => { setSteps((x) => [...x, s]); setAdding(null); }} />}
      </Modal>
    </div>
  );
}

/* ------------------------------------------------------------------ calculated fields */

const SNIPPETS = [
  { label: "Ratio", text: "SUM([Profit]) / SUM([Revenue])" },
  { label: "Growth", text: "([Revenue] - [Cost]) / [Cost]" },
  { label: "Condition", text: 'IF([Revenue] > 1000, "Large", "Small")' },
  { label: "Date part", text: "YEAR([Order Date])" },
  { label: "Days between", text: 'DATEDIFF([Order Date], [Ship Date], "day")' },
  { label: "Safe divide", text: "DIVIDE([Profit], [Revenue], 0)" },
];

const FUNCTION_GROUPS: Record<string, string[]> = {
  Aggregate: ["SUM", "AVG", "MEDIAN", "MIN", "MAX", "COUNT", "COUNTD", "STDEV"],
  Math: ["ABS", "ROUND", "FLOOR", "CEILING", "SQRT", "POWER", "LN", "LOG", "MOD", "DIVIDE"],
  Logic: ["IF", "AND", "OR", "NOT", "ISNULL", "IFNULL", "COALESCE"],
  Text: ["UPPER", "LOWER", "TRIM", "LEN", "LEFT", "RIGHT", "CONCAT", "CONTAINS", "SUBSTITUTE"],
  Date: ["YEAR", "QUARTER", "MONTH", "DAY", "WEEKDAY", "DATEDIFF", "DATEADD", "DATETRUNC", "TODAY"],
};

function CalcEditor({ d, editing, onClose }: { d: Dataset; editing: CalcField | null; onClose: () => void }) {
  const orgId = useOrgId();
  const [name, setName] = useState(editing?.name ?? "");
  const [expr, setExpr] = useState(editing?.expression ?? "");
  const [debounced, setDebounced] = useState(expr);
  const [style, setStyle] = useState<string>(editing?.format?.style ?? "number");
  const ta = useMemo(() => ({ el: null as HTMLTextAreaElement | null }), []);
  useEffect(() => {
    const t = setTimeout(() => setDebounced(expr), 350);
    return () => clearTimeout(t);
  }, [expr]);
  const validate = useQuery<{ valid: boolean; kind: string; result_type: string; references: string[]; sample: unknown[][] }>({
    queryKey: ["calc-validate", d.id, debounced],
    queryFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/calculated-fields/validate`, { body: { name: name || "preview", expression: debounced } }),
    enabled: debounced.trim().length > 0,
    retry: false,
  });
  const err = validate.error instanceof ApiError ? (validate.error.detail as { message?: string; position?: number | null }) : null;
  const save = useMutation({
    mutationFn: () =>
      editing
        ? api(`/api/orgs/${orgId}/datasets/${d.id}/calculated-fields/${editing.id}`, { method: "PATCH", body: { name, expression: expr, format: { style } } })
        : api(`/api/orgs/${orgId}/datasets/${d.id}/calculated-fields`, { body: { name, expression: expr, format: { style } } }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["dataset", orgId, d.id] });
      toast.success(editing ? "Field updated." : `“${name}” is ready to use in charts.`);
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const insert = (text: string) => {
    const el = ta.el;
    if (!el) return setExpr((x) => x + text);
    const [a, b] = [el.selectionStart, el.selectionEnd];
    const next = expr.slice(0, a) + text + expr.slice(b);
    setExpr(next);
    requestAnimationFrame(() => { el.focus(); el.setSelectionRange(a + text.length, a + text.length); });
  };
  const cols = d.current_version?.schema ?? [];
  const pending = expr !== debounced || validate.isFetching;
  return (
    <Modal open onClose={onClose} title={editing ? `Edit “${editing.name}”` : "New calculated field"} width="max-w-3xl" footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" disabled={!name.trim() || !validate.data || !!validate.error || pending} loading={save.isPending} onClick={() => save.mutate()}>Save field</Button>
    </>}>
      <div className="grid gap-5 md:grid-cols-[1fr_220px]">
        <div className="space-y-4">
          <Field label="Name">{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} placeholder="Profit Margin" autoFocus />}</Field>
          <Field label="Formula" hint="Reference columns as [Column Name]. Spreadsheet-style functions; no code is executed.">
            {(id) => (
              <Textarea
                id={id}
                ref={(el) => { ta.el = el; }}
                rows={4}
                spellCheck={false}
                className={clsx("font-mono text-[13px]", err && "border-critical")}
                value={expr}
                onChange={(e) => setExpr(e.target.value)}
                placeholder="SUM([Profit]) / SUM([Revenue])"
                aria-invalid={!!err}
                aria-describedby="calc-status"
              />
            )}
          </Field>
          <div className="flex flex-wrap gap-1.5">{SNIPPETS.map((s) => <button key={s.label} type="button" className="rounded-md border border-line px-2 py-1 text-[11px] hover:bg-subtle" onClick={() => setExpr(s.text)}>{s.label}</button>)}</div>
          <div id="calc-status" aria-live="polite" className="min-h-16">
            {!expr.trim() ? null : pending ? (
              <div className="flex items-center gap-2 text-[12px] text-ink-3"><Spinner className="size-3.5" />Checking…</div>
            ) : err || validate.error ? (
              <Callout tone="critical" title="Formula error">
                {err?.message ?? errorMessage(validate.error)}
                {err?.position != null && (
                  <pre className="mt-2 overflow-x-auto font-mono text-[12px]">{expr}{"\n"}{" ".repeat(Math.max(0, err.position))}^</pre>
                )}
              </Callout>
            ) : validate.data ? (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2 text-[12px]">
                  <CheckCircle2 className="size-4 text-good" aria-hidden />
                  <span>Valid</span>
                  <Badge>{validate.data.kind === "aggregate" ? "Aggregate metric" : "Row-level column"}</Badge>
                  <Badge>{validate.data.result_type}</Badge>
                  {validate.data.references.length > 0 && <span className="text-ink-3">uses {validate.data.references.join(", ")}</span>}
                </div>
                {validate.data.sample.length > 0 && (
                  <div className="rounded-lg border border-line bg-subtle px-3 py-2 text-[12px]">
                    <div className="mb-1 text-ink-3">{validate.data.kind === "aggregate" ? "Result on current data" : "Sample values"}</div>
                    <div className="flex flex-wrap gap-x-4 gap-y-1 font-mono tabular">{validate.data.sample.map((r, i) => <span key={i}>{formatCell(r[r.length - 1])}</span>)}</div>
                  </div>
                )}
              </div>
            ) : null}
          </div>
          <Field label="Display as">{(id) => <Select id={id} value={style} onChange={(e) => setStyle(e.target.value)} className="w-40"><option value="number">Number</option><option value="currency">Currency</option><option value="percent">Percent</option></Select>}</Field>
        </div>
        <div className="space-y-3 text-[12px]">
          <div>
            <div className="mb-1 font-medium text-ink-2">Columns</div>
            <ul className="max-h-48 space-y-0.5 overflow-y-auto">
              {cols.map((c) => <li key={c.name}><button type="button" className="w-full truncate rounded px-1.5 py-0.5 text-left hover:bg-subtle" onClick={() => insert(`[${c.name}]`)} title={`Insert [${c.name}]`}>{c.name} <span className="text-ink-3">· {TYPE_LABELS[c.type] ?? c.type}</span></button></li>)}
            </ul>
          </div>
          {Object.entries(FUNCTION_GROUPS).map(([g, fns]) => (
            <div key={g}>
              <div className="mb-1 font-medium text-ink-2">{g}</div>
              <div className="flex flex-wrap gap-1">{fns.map((f) => <button key={f} type="button" className="rounded border border-line px-1.5 py-0.5 font-mono text-[11px] hover:bg-subtle" onClick={() => insert(`${f}(`)}>{f}</button>)}</div>
            </div>
          ))}
        </div>
      </div>
    </Modal>
  );
}

export function CalcFieldsTab({ d }: { d: Dataset }) {
  const orgId = useOrgId();
  const { can } = useRole();
  const [edit, setEdit] = useState<CalcField | null | "new">(null);
  const [del, setDel] = useState<CalcField | null>(null);
  const remove = useMutation({
    mutationFn: (c: CalcField) => api(`/api/orgs/${orgId}/datasets/${d.id}/calculated-fields/${c.id}`, { method: "DELETE" }),
    onSuccess: () => { setDel(null); queryClient.invalidateQueries({ queryKey: ["dataset", orgId, d.id] }); toast.success("Field deleted."); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const fields = d.calculated_fields ?? [];
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-[13px] text-ink-3">Formulas become new columns or metrics you can use in any chart on this dataset.</p>
        {can("editor") && <Button variant="primary" icon={<Plus className="size-3.5" />} onClick={() => setEdit("new")}>New field</Button>}
      </div>
      {fields.length === 0 ? (
        <Card><EmptyState icon={<Wand2 className="size-5" />} title="No calculated fields" description="Create metrics like Profit Margin = SUM([Profit]) / SUM([Revenue])." action={can("editor") && <Button onClick={() => setEdit("new")}>Create one</Button>} /></Card>
      ) : (
        <Card>
          <ul className="divide-y divide-line">
            {fields.map((c) => (
              <li key={c.id} className="flex items-center gap-3 px-4 py-3">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2 text-[13px] font-medium">{c.name}<Badge>{c.kind === "aggregate" ? "Metric" : "Column"}</Badge>{c.auto_generated && <Badge tone="accent">Suggested</Badge>}</div>
                  <code className="mt-0.5 block truncate font-mono text-[12px] text-ink-3">{c.expression}</code>
                </div>
                {can("editor") && <>
                  <Button size="sm" variant="ghost" onClick={() => setEdit(c)}>Edit</Button>
                  <IconButton label={`Delete ${c.name}`} onClick={() => setDel(c)}><Trash2 className="size-3.5" /></IconButton>
                </>}
              </li>
            ))}
          </ul>
        </Card>
      )}
      {edit && <CalcEditor d={d} editing={edit === "new" ? null : edit} onClose={() => setEdit(null)} />}
      <ConfirmDialog open={!!del} onClose={() => setDel(null)} onConfirm={() => del && remove.mutate(del)} loading={remove.isPending} danger title={`Delete “${del?.name}”?`} description="Charts that use this field will show an error until you change them." confirmLabel="Delete field" />
    </div>
  );
}

/* ------------------------------------------------------------------ versions */

const MODE_LABEL: Record<string, string> = { initial: "Initial import", replace: "Replaced data", append: "Appended rows", recipe: "Cleaning steps", restore: "Restored" };

function MappingDialog({ d, v, onClose }: { d: Dataset; v: Version; onClose: () => void }) {
  const orgId = useOrgId();
  const drift = v.drift!;
  // mapping: new column -> existing column
  const [map, setMap] = useState<Record<string, string>>(() => Object.fromEntries(Object.entries(drift.suggestions ?? {}).map(([old, nw]) => [nw, old])));
  const [ignore, setIgnore] = useState(false);
  const mappedOld = new Set(Object.values(map).filter(Boolean));
  const unresolved = drift.missing.filter((m) => !mappedOld.has(m));
  const submit = useMutation({
    mutationFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/versions/${v.id}/mapping`, { body: { mapping: Object.fromEntries(Object.entries(map).filter(([, o]) => o)), ignore_missing: ignore } }),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ["dataset", orgId, d.id] }); queryClient.invalidateQueries({ queryKey: ["versions", orgId, d.id] }); toast.success("Mapping saved. Processing the new version…"); onClose(); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <Modal open onClose={onClose} title={`Map columns for version ${v.version_number}`} description="The new file's columns don't match the existing dataset. Tell us which new column replaces each missing one so charts and formulas keep working." width="max-w-2xl" footer={<>
      <Button onClick={onClose}>Later</Button>
      <Button variant="primary" disabled={unresolved.length > 0 && !ignore} loading={submit.isPending} onClick={() => submit.mutate()}>Continue import</Button>
    </>}>
      <div className="space-y-4">
        <table className="w-full text-[13px]">
          <thead className="text-left text-[12px] text-ink-3"><tr><th scope="col" className="pb-2 font-medium">Existing column</th><th scope="col" className="pb-2 font-medium">Comes from new column</th></tr></thead>
          <tbody className="divide-y divide-line">
            {drift.missing.map((old) => {
              const current = Object.entries(map).find(([, o]) => o === old)?.[0] ?? "";
              return (
                <tr key={old}>
                  <td className="py-2 pr-3 font-medium">{old}</td>
                  <td className="py-2">
                    <Select aria-label={`New column for ${old}`} value={current} onChange={(e) => setMap((m) => { const n = Object.fromEntries(Object.entries(m).filter(([, o]) => o !== old)); if (e.target.value) n[e.target.value] = old; return n; })}>
                      <option value="">— Missing from new file —</option>
                      {drift.added.map((a) => <option key={a} value={a} disabled={!!map[a] && map[a] !== old}>{a}</option>)}
                    </Select>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {drift.added.filter((a) => !map[a]).length > 0 && <p className="text-[12px] text-ink-3">New columns kept as-is: {drift.added.filter((a) => !map[a]).join(", ")}</p>}
        {unresolved.length > 0 && (
          <label className="flex items-start gap-2 text-[13px]">
            <input type="checkbox" className="mt-0.5 size-4" checked={ignore} onChange={(e) => setIgnore(e.target.checked)} />
            <span>Continue without {unresolved.join(", ")} — widgets that use {unresolved.length === 1 ? "it" : "them"} will show an error.</span>
          </label>
        )}
      </div>
    </Modal>
  );
}

function CompareDialog({ d, versions, onClose }: { d: Dataset; versions: Version[]; onClose: () => void }) {
  const orgId = useOrgId();
  const ready = versions.filter((v) => v.status === "ready");
  const [a, setA] = useState(ready[1]?.id ?? ready[0]?.id ?? "");
  const [b, setB] = useState(ready[0]?.id ?? "");
  const cmp = useQuery<{ a: { version: number; rows: number }; b: { version: number; rows: number }; metrics: { name: string; a: number | null; b: number | null; change: number | null }[]; columns_added: string[]; columns_removed: string[] }>({
    queryKey: ["compare", orgId, d.id, a, b],
    queryFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/compare`, { body: { version_a: a, version_b: b } }),
    enabled: !!a && !!b && a !== b,
  });
  return (
    <Modal open onClose={onClose} title="Compare versions" width="max-w-2xl">
      <div className="space-y-4">
        <div className="flex items-center gap-2">
          <Select aria-label="Base version" value={a} onChange={(e) => setA(e.target.value)}>{ready.map((v) => <option key={v.id} value={v.id}>v{v.version_number} · {formatDateTime(v.completed_at)}</option>)}</Select>
          <span className="text-ink-3" aria-hidden>→</span>
          <Select aria-label="Compared version" value={b} onChange={(e) => setB(e.target.value)}>{ready.map((v) => <option key={v.id} value={v.id}>v{v.version_number} · {formatDateTime(v.completed_at)}</option>)}</Select>
        </div>
        {a === b ? <p className="text-[13px] text-ink-3">Choose two different versions.</p> : cmp.isLoading ? <SkeletonRows rows={5} /> : cmp.error ? <ErrorState error={cmp.error} compact /> : cmp.data ? (
          <>
            <table className="w-full text-[13px]">
              <thead className="border-b border-line text-left text-[12px] text-ink-3"><tr><th scope="col" className="py-2 font-medium">Metric</th><th scope="col" className="py-2 text-right font-medium">v{cmp.data.a.version}</th><th scope="col" className="py-2 text-right font-medium">v{cmp.data.b.version}</th><th scope="col" className="py-2 text-right font-medium">Change</th></tr></thead>
              <tbody className="divide-y divide-line">
                <tr><td className="py-2">Rows</td><td className="py-2 text-right tabular">{cmp.data.a.rows.toLocaleString()}</td><td className="py-2 text-right tabular">{cmp.data.b.rows.toLocaleString()}</td><td className="py-2 text-right tabular">{formatChange(cmp.data.a.rows ? (cmp.data.b.rows - cmp.data.a.rows) / cmp.data.a.rows : null)}</td></tr>
                {cmp.data.metrics.map((m) => (
                  <tr key={m.name}><td className="py-2">{m.name}</td><td className="py-2 text-right tabular">{formatNumber(m.a, { compact: true })}</td><td className="py-2 text-right tabular">{formatNumber(m.b, { compact: true })}</td><td className="py-2 text-right tabular">{formatChange(m.change)}</td></tr>
                ))}
              </tbody>
            </table>
            {(cmp.data.columns_added.length > 0 || cmp.data.columns_removed.length > 0) && (
              <div className="space-y-1 text-[12px]">
                {cmp.data.columns_added.length > 0 && <p><Badge tone="good">Added</Badge> {cmp.data.columns_added.join(", ")}</p>}
                {cmp.data.columns_removed.length > 0 && <p><Badge tone="critical">Removed</Badge> {cmp.data.columns_removed.join(", ")}</p>}
              </div>
            )}
          </>
        ) : null}
      </div>
    </Modal>
  );
}

export function VersionsTab({ d }: { d: Dataset }) {
  const orgId = useOrgId();
  const { can } = useRole();
  const q = useQuery<{ versions: Version[] }>({
    queryKey: ["versions", orgId, d.id, d.latest_version?.status],
    queryFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/versions`),
  });
  const [mapFor, setMapFor] = useState<Version | null>(null);
  const [restore, setRestore] = useState<Version | null>(null);
  const [compare, setCompare] = useState(false);
  const inv = () => { queryClient.invalidateQueries({ queryKey: ["dataset", orgId, d.id] }); queryClient.invalidateQueries({ queryKey: ["versions", orgId, d.id] }); };
  const doRestore = useMutation({
    mutationFn: (v: Version) => api<{ version: Version; warnings: string[] }>(`/api/orgs/${orgId}/datasets/${d.id}/versions/${v.id}/restore`, { method: "POST" }),
    onSuccess: (r) => { setRestore(null); inv(); toast.success(`Restoring as version ${r.version.version_number}.`); r.warnings.forEach((w) => toast.info(w)); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const retry = useMutation({
    mutationFn: (v: Version) => api(`/api/orgs/${orgId}/datasets/${d.id}/versions/${v.id}/retry`, { method: "POST" }),
    onSuccess: () => { inv(); toast.success("Retrying…"); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  if (q.isLoading) return <SkeletonRows rows={6} />;
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  const versions = q.data!.versions;
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-[13px] text-ink-3">Every upload, cleaning change and restore creates an immutable snapshot.</p>
        <Button icon={<GitCompare className="size-3.5" />} disabled={versions.filter((v) => v.status === "ready").length < 2} onClick={() => setCompare(true)}>Compare</Button>
      </div>
      {versions.length === 0 ? <Card><EmptyState icon={<History className="size-5" />} title="No versions yet" /></Card> : (
        <Card>
          <ol className="divide-y divide-line">
            {versions.map((v) => (
              <li key={v.id} className={clsx("flex flex-wrap items-center gap-3 px-4 py-3", v.is_current && "bg-accent-soft/40")}>
                <div className="flex w-12 shrink-0 items-center text-[13px] font-semibold tabular">v{v.version_number}</div>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2 text-[13px]">
                    <span className="font-medium">{MODE_LABEL[v.mode] ?? v.mode}</span>
                    {v.is_current && <Badge tone="accent">Current</Badge>}
                    {v.status === "ready" ? null : v.status === "failed" ? <Badge tone="critical"><XCircle className="size-3" aria-hidden />Failed</Badge> : v.status === "needs_mapping" ? <Badge tone="warning">Needs mapping</Badge> : <Badge tone="accent">Processing {Math.round(v.progress ?? 0)}%</Badge>}
                  </div>
                  <div className="text-[12px] text-ink-3">
                    {formatDateTime(v.created_at)}
                    {v.row_count != null && ` · ${v.row_count.toLocaleString()} rows × ${v.column_count} cols`}
                    {v.note && ` · ${v.note}`}
                  </div>
                  {v.error && <div className="text-[12px] text-critical">{v.error}</div>}
                  {v.drift && (v.drift.added.length > 0 || v.drift.missing.length > 0) && v.status !== "needs_mapping" && (
                    <div className="text-[12px] text-ink-3">Schema changes: {v.drift.added.length ? `+${v.drift.added.join(", +")}` : ""} {v.drift.missing.length ? `−${v.drift.missing.join(", −")}` : ""}</div>
                  )}
                </div>
                {can("editor") && (
                  <div className="flex gap-2">
                    {v.status === "needs_mapping" && <Button size="sm" variant="primary" onClick={() => setMapFor(v)}>Map columns</Button>}
                    {v.status === "failed" && <Button size="sm" icon={<RotateCcw className="size-3.5" />} loading={retry.isPending && retry.variables?.id === v.id} onClick={() => retry.mutate(v)}>Retry</Button>}
                    {v.status === "ready" && !v.is_current && <Button size="sm" icon={<History className="size-3.5" />} onClick={() => setRestore(v)}>Restore</Button>}
                  </div>
                )}
              </li>
            ))}
          </ol>
        </Card>
      )}
      {mapFor && <MappingDialog d={d} v={mapFor} onClose={() => setMapFor(null)} />}
      {compare && <CompareDialog d={d} versions={versions} onClose={() => setCompare(false)} />}
      <ConfirmDialog open={!!restore} onClose={() => setRestore(null)} onConfirm={() => restore && doRestore.mutate(restore)} loading={doRestore.isPending} title={`Restore version ${restore?.version_number}?`} description="This creates a new version with that data. Nothing is deleted, so you can switch back at any time." confirmLabel="Restore" />
    </div>
  );
}
