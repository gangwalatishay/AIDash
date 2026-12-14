import { useMutation, useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import { Database, Mail, RefreshCw, Upload, Wand2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { PageContainer } from "../components/AppShell";
import { Badge, Button, Callout, Card, CardHeader, ConfirmDialog, CopyField, EmptyState, ErrorState, Field, Input, PageHeader, Segmented, Select, Skeleton, SkeletonRows, Tabs, Textarea, Tooltip, toast } from "../components/ui";
import { DataTable } from "../charts/WidgetBody";
import { api, errorMessage } from "../lib/api";
import { formatCell, formatDateTime, formatNumber, NUMERIC_TYPES, timeAgo, TYPE_LABELS } from "../lib/format";
import { queryClient, useOrg, useOrgId, useOrgPath, useRole } from "../lib/session";
import type { Dataset, Profile, ProfileColumn } from "../lib/types";
import { DatasetStatus } from "./HomePages";
import { CalcFieldsTab, CleaningTab, VersionsTab } from "./DatasetTabs";
import { IntelligenceTab } from "./IntelligenceTab";

/* ------------------------------------------------------------------ list */

export function DatasetsPage() {
  const orgId = useOrgId();
  const p = useOrgPath();
  const { can } = useRole();
  const [q, setQ] = useState("");
  const ds = useQuery<{ datasets: Dataset[] }>({
    queryKey: ["datasets", orgId],
    queryFn: () => api(`/api/orgs/${orgId}/datasets`),
    refetchInterval: (qq) => (qq.state.data?.datasets.some((d) => d.latest_version && ["pending", "processing"].includes(d.latest_version.status)) ? 2500 : false),
  });
  const list = (ds.data?.datasets ?? []).filter((d) => !q || d.name.toLowerCase().includes(q.toLowerCase()));
  return (
    <PageContainer>
      <PageHeader title="Datasets" description="Each dataset keeps every version of its data. Dashboards always use the current version." actions={can("editor") && <Link to={p("/upload")}><Button variant="primary" icon={<Upload className="size-3.5" />}>Upload data</Button></Link>} />
      <div className="mb-4"><Input aria-label="Search datasets" placeholder="Search datasets…" value={q} onChange={(e) => setQ(e.target.value)} className="max-w-xs" /></div>
      {ds.isLoading ? <SkeletonRows rows={6} /> : ds.error ? <ErrorState error={ds.error} onRetry={() => ds.refetch()} /> : !list.length ? (
        <Card><EmptyState icon={<Database className="size-5" />} title={q ? "No matching datasets" : "No datasets yet"} description={q ? "Try another search." : "Upload a spreadsheet to create your first dataset."} action={!q && can("editor") && <Link to={p("/upload")}><Button variant="primary">Upload data</Button></Link>} /></Card>
      ) : (
        <Card className="overflow-x-auto">
          <table className="w-full text-[13px]">
            <thead className="border-b border-line text-left text-[12px] text-ink-3">
              <tr>
                <th scope="col" className="px-4 py-2.5 font-medium">Name</th>
                <th scope="col" className="px-4 py-2.5 text-right font-medium">Rows</th>
                <th scope="col" className="px-4 py-2.5 text-right font-medium">Columns</th>
                <th scope="col" className="px-4 py-2.5 font-medium">Version</th>
                <th scope="col" className="px-4 py-2.5 font-medium">Quality</th>
                <th scope="col" className="px-4 py-2.5 font-medium">Updated</th>
                <th scope="col" className="px-4 py-2.5 font-medium">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {list.map((d) => (
                <tr key={d.id} className="hover:bg-subtle">
                  <td className="px-4 py-3"><Link to={p(`/datasets/${d.id}`)} className="font-medium hover:underline">{d.name}</Link>{d.sync?.enabled && <Badge className="ml-2" tone="accent">Synced</Badge>}</td>
                  <td className="px-4 py-3 text-right tabular">{d.current_version?.row_count != null ? d.current_version.row_count.toLocaleString() : "—"}</td>
                  <td className="px-4 py-3 text-right tabular">{d.current_version?.column_count ?? "—"}</td>
                  <td className="px-4 py-3 tabular">{d.current_version ? `v${d.current_version.version_number}` : "—"}</td>
                  <td className="px-4 py-3"><QualityBadge score={d.current_version?.quality_score} /></td>
                  <td className="px-4 py-3 text-ink-3">{timeAgo(d.current_version?.completed_at ?? d.updated_at)}</td>
                  <td className="px-4 py-3"><DatasetStatus d={d} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </PageContainer>
  );
}

export function QualityBadge({ score }: { score: number | null | undefined }) {
  if (score == null) return <span className="text-ink-3">—</span>;
  const tone = score >= 90 ? "good" : score >= 70 ? "warning" : "critical";
  const label = score >= 90 ? "Good" : score >= 70 ? "Fair" : "Poor";
  return <Badge tone={tone}>{label} · {Math.round(score)}</Badge>;
}

/* ------------------------------------------------------------------ detail shell */

type Tab = "overview" | "intelligence" | "data" | "cleaning" | "fields" | "versions" | "settings";

export function DatasetDetailPage() {
  const { datasetId, tab: tabParam } = useParams();
  const orgId = useOrgId();
  const p = useOrgPath();
  const nav = useNavigate();
  const { can } = useRole();
  const [params, setParams] = useSearchParams();
  const tab = (tabParam as Tab) || "overview";
  const q = useQuery<{ dataset: Dataset }>({
    queryKey: ["dataset", orgId, datasetId],
    queryFn: () => api(`/api/orgs/${orgId}/datasets/${datasetId}`),
    refetchInterval: (qq) => {
      const lv = qq.state.data?.dataset.latest_version;
      return lv && ["pending", "processing"].includes(lv.status) ? 1500 : false;
    },
  });
  const d = q.data?.dataset;
  const regen = useMutation({
    mutationFn: () => api<{ dashboard: { id: string } }>(`/api/orgs/${orgId}/datasets/${datasetId}/generate-dashboard`, { method: "POST" }),
    onSuccess: (r) => { queryClient.invalidateQueries({ queryKey: ["dashboards", orgId] }); nav(p(`/dashboards/${r.dashboard.id}`)); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const [regenOpen, setRegenOpen] = useState(false);
  useEffect(() => {
    if (params.get("regenerate")) {
      setRegenOpen(true);
      setParams({}, { replace: true });
    }
  }, [params, setParams]);

  // when a processing version finishes, refresh everything that depends on the snapshot
  const lvStatus = d?.latest_version?.status;
  useEffect(() => {
    if (lvStatus === "ready") {
      queryClient.invalidateQueries({ queryKey: ["dataset-version", orgId, datasetId] });
      queryClient.invalidateQueries({ queryKey: ["versions", orgId, datasetId] });
    }
  }, [lvStatus, orgId, datasetId]);

  if (q.isLoading) return <PageContainer wide><Skeleton className="h-8 w-80" /><div className="mt-6 grid grid-cols-4 gap-4">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-24" />)}</div></PageContainer>;
  if (q.error || !d) return <PageContainer><ErrorState error={q.error ?? "Dataset not found"} onRetry={() => q.refetch()} /></PageContainer>;

  const lv = d.latest_version;
  const tabs: { id: Tab; label: string; count?: number }[] = [
    { id: "overview", label: "Overview" },
    { id: "intelligence", label: "Intelligence" },
    { id: "data", label: "Data" },
    ...(can("editor") ? [{ id: "cleaning" as Tab, label: "Cleaning", count: d.recipe?.length || undefined }] : []),
    { id: "fields", label: "Calculated fields", count: d.calculated_fields?.length || undefined },
    { id: "versions", label: "Versions" },
    ...(can("editor") ? [{ id: "settings" as Tab, label: "Settings" }] : []),
  ];

  return (
    <PageContainer wide>
      <PageHeader
        breadcrumb={<Link to={p("/datasets")} className="hover:text-ink">Datasets</Link>}
        title={d.name}
        description={d.current_version ? `${formatNumber(d.current_version.row_count, {})} rows · ${d.current_version.column_count} columns · v${d.current_version.version_number} · updated ${timeAgo(d.current_version.completed_at)}` : d.description || undefined}
        actions={<>
          <DatasetStatus d={d} />
          {can("editor") && <Link to={p(`/upload?dataset=${d.id}`)}><Button icon={<RefreshCw className="size-3.5" />}>Update data</Button></Link>}
          {d.dashboards?.[0] && <Link to={p(`/dashboards/${d.dashboards[0].id}`)}><Button variant="primary">Open dashboard</Button></Link>}
          {can("editor") && d.current_version && !d.dashboards?.length && <Button variant="primary" icon={<Wand2 className="size-3.5" />} loading={regen.isPending} onClick={() => regen.mutate()}>Generate dashboard</Button>}
        </>}
      />
      {lv && lv.id !== d.current_version?.id && (
        lv.status === "processing" || lv.status === "pending" ? (
          <div className="mb-4"><Callout title={`Processing version ${lv.version_number}… ${Math.round(lv.progress ?? 0)}%`}>Dashboards keep showing v{d.current_version?.version_number ?? "—"} until it's ready.</Callout></div>
        ) : lv.status === "failed" ? (
          <div className="mb-4"><Callout tone="critical" title={`Version ${lv.version_number} failed`}>{lv.error} — the previous version is still live. <Link className="underline" to={p(`/datasets/${d.id}/versions`)}>See versions</Link></Callout></div>
        ) : lv.status === "needs_mapping" ? (
          <div className="mb-4"><Callout tone="warning" title="Columns changed in the latest upload">Map renamed or missing columns so dashboards keep working. <Link className="underline" to={p(`/datasets/${d.id}/versions`)}>Resolve now</Link></Callout></div>
        ) : null
      )}
      <div className="mb-6"><Tabs tabs={tabs} value={tab} onChange={(t) => nav(p(`/datasets/${d.id}${t === "overview" ? "" : `/${t}`}`))} /></div>
      {!d.current_version && tab !== "versions" && tab !== "settings" ? (
        lv?.status === "failed" ? <ErrorState error={lv.error ?? "Import failed"} /> : <Card className="p-8 text-center text-[13px] text-ink-3"><Skeleton className="mx-auto mb-3 h-2 w-64" />Importing your data…</Card>
      ) : tab === "overview" ? (
        <OverviewTab d={d} />
      ) : tab === "intelligence" ? (
        <IntelligenceTab d={d} />
      ) : tab === "data" ? (
        <DataTab d={d} />
      ) : tab === "cleaning" ? (
        <CleaningTab d={d} />
      ) : tab === "fields" ? (
        <CalcFieldsTab d={d} />
      ) : tab === "versions" ? (
        <VersionsTab d={d} />
      ) : (
        <SettingsTab d={d} />
      )}
      <ConfirmDialog open={regenOpen} onClose={() => setRegenOpen(false)} onConfirm={() => { setRegenOpen(false); regen.mutate(); }} title="Generate a new dashboard?" description="A new auto-generated dashboard is created from the current data. Existing dashboards are not changed." confirmLabel="Generate" />
    </PageContainer>
  );
}

export function useVersionDetail(orgId: string, datasetId: string, versionId: string | undefined) {
  return useQuery<{ version: { schema: any[]; profile: Profile; recipe: any[]; base_schema: any[] } & Record<string, any> }>({
    queryKey: ["dataset-version", orgId, datasetId, versionId],
    queryFn: () => api(`/api/orgs/${orgId}/datasets/${datasetId}/versions/${versionId}`),
    enabled: !!versionId,
    staleTime: 60_000,
  });
}

/* ------------------------------------------------------------------ overview / profile */

function Histogram({ h }: { h: [number, number][] }) {
  const max = Math.max(1, ...h.map((x) => x[1]));
  const buckets = Array.from({ length: 20 }, (_, i) => h.find((x) => x[0] === i)?.[1] ?? 0);
  return (
    <div className="flex h-10 items-end gap-[2px]" aria-hidden>
      {buckets.map((c, i) => <div key={i} className="flex-1 rounded-t-[2px] bg-[#257de0] dark:bg-[#338ced]" style={{ height: `${Math.max(c ? 6 : 0, (c / max) * 100)}%` }} />)}
    </div>
  );
}

function ColumnCard({ c, rows }: { c: ProfileColumn; rows: number }) {
  const numeric = NUMERIC_TYPES.has(c.type);
  return (
    <Card className="p-4">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="truncate text-[13px] font-semibold" title={c.name}>{c.name}</div>
          <div className="text-[11px] text-ink-3">{TYPE_LABELS[c.type] ?? c.type} · {c.role}</div>
        </div>
        {c.null_ratio > 0.05 && <Tooltip content={`${formatNumber(c.null_count, {})} empty values`}><Badge tone={c.null_ratio > 0.3 ? "critical" : "warning"}>{Math.round(c.null_ratio * 100)}% empty</Badge></Tooltip>}
      </div>
      <dl className="mt-3 grid grid-cols-2 gap-x-3 gap-y-1 text-[12px]">
        <dt className="text-ink-3">Distinct</dt><dd className="text-right tabular">{formatNumber(c.distinct_count, { compact: true })}</dd>
        {numeric ? (
          <>
            <dt className="text-ink-3">Min</dt><dd className="text-right tabular">{formatCell(c.min, c.type)}</dd>
            <dt className="text-ink-3">Median</dt><dd className="text-right tabular">{formatCell(c.median, c.type)}</dd>
            <dt className="text-ink-3">Max</dt><dd className="text-right tabular">{formatCell(c.max, c.type)}</dd>
            {c.outlier_count ? <><dt className="text-ink-3">Outliers</dt><dd className="text-right tabular">{c.outlier_count}</dd></> : null}
          </>
        ) : c.type === "date" || c.type === "datetime" ? (
          <>
            <dt className="text-ink-3">From</dt><dd className="text-right tabular">{formatCell(c.min, c.type)}</dd>
            <dt className="text-ink-3">To</dt><dd className="text-right tabular">{formatCell(c.max, c.type)}</dd>
          </>
        ) : null}
      </dl>
      {numeric && c.histogram?.length ? <div className="mt-3"><Histogram h={c.histogram} /></div> : null}
      {!numeric && c.top_values?.length ? (
        <ul className="mt-3 space-y-1">
          {c.top_values.slice(0, 4).map((t) => (
            <li key={t.value} className="text-[12px]">
              <div className="flex justify-between gap-2"><span className="truncate" title={t.value}>{t.value}</span><span className="tabular text-ink-3">{formatNumber(t.count, { compact: true })}</span></div>
              <div className="mt-0.5 h-1 rounded-full bg-subtle"><div className="h-1 rounded-full bg-[#257de0] dark:bg-[#338ced]" style={{ width: `${Math.max(2, (t.count / Math.max(rows, 1)) * 100)}%` }} /></div>
            </li>
          ))}
        </ul>
      ) : null}
    </Card>
  );
}

const ISSUE_TONE: Record<string, "warning" | "critical" | "neutral"> = { invalid: "critical", missing: "warning", duplicates: "warning", outliers: "neutral", whitespace: "neutral", inconsistent: "warning", empty_rows: "neutral", subtotals: "neutral" };

function OverviewTab({ d }: { d: Dataset }) {
  const orgId = useOrgId();
  const p = useOrgPath();
  const { can } = useRole();
  const v = useVersionDetail(orgId, d.id, d.current_version?.id);
  const [filter, setFilter] = useState("");
  if (v.isLoading) return <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">{Array.from({ length: 8 }, (_, i) => <Skeleton key={i} className="h-40" />)}</div>;
  if (v.error || !v.data) return <ErrorState error={v.error} onRetry={() => v.refetch()} />;
  const prof = v.data.version.profile;
  const cols = prof.columns.filter((c) => !filter || c.name.toLowerCase().includes(filter.toLowerCase()));
  return (
    <div className="space-y-6">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card className="p-4"><div className="text-[12px] text-ink-3">Rows</div><div className="mt-1 text-[24px] font-semibold tabular">{prof.row_count.toLocaleString()}</div></Card>
        <Card className="p-4"><div className="text-[12px] text-ink-3">Columns</div><div className="mt-1 text-[24px] font-semibold tabular">{prof.column_count}</div></Card>
        <Card className="p-4"><div className="text-[12px] text-ink-3">Data quality</div><div className="mt-1 flex items-center gap-2 text-[24px] font-semibold tabular">{Math.round(prof.quality_score)}<span className="text-[13px] font-normal text-ink-3">/ 100</span></div></Card>
        <Card className="p-4"><div className="text-[12px] text-ink-3">Duplicate rows</div><div className="mt-1 text-[24px] font-semibold tabular">{prof.duplicate_rows.toLocaleString()}</div></Card>
      </div>
      <Card>
        <CardHeader title="Data quality issues" description={prof.issues.length ? "Detected automatically. Fix them without changing your original file." : undefined} actions={can("editor") && prof.issues.length > 0 && <Link to={p(`/datasets/${d.id}/cleaning`)}><Button size="sm">Fix issues</Button></Link>} />
        {prof.issues.length === 0 ? (
          <p className="px-4 py-5 text-[13px] text-ink-3">No issues detected. Nice and clean.</p>
        ) : (
          <ul className="divide-y divide-line">
            {prof.issues.map((i, k) => (
              <li key={k} className="flex items-center gap-3 px-4 py-2.5 text-[13px]">
                <Badge tone={ISSUE_TONE[i.kind] ?? "neutral"}>{i.kind.replace("_", " ")}</Badge>
                <span className="flex-1">{i.message}</span>
                {i.column && <span className="text-[12px] text-ink-3">{i.column}</span>}
              </li>
            ))}
          </ul>
        )}
        {prof.extraction && (prof.extraction.empty_rows_removed > 0 || prof.extraction.subtotal_rows_removed > 0) && (
          <p className="border-t border-line px-4 py-2.5 text-[12px] text-ink-3">During import we skipped {prof.extraction.empty_rows_removed} empty and {prof.extraction.subtotal_rows_removed} subtotal rows.</p>
        )}
      </Card>
      <div>
        <div className="mb-3 flex items-center justify-between gap-3">
          <h2 className="text-[15px] font-semibold">Columns</h2>
          <Input aria-label="Filter columns" placeholder="Filter columns…" className="max-w-xs" value={filter} onChange={(e) => setFilter(e.target.value)} />
        </div>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          {cols.map((c) => <ColumnCard key={c.name} c={c} rows={prof.row_count} />)}
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ data preview */

function DataTab({ d }: { d: Dataset }) {
  const orgId = useOrgId();
  const [limit, setLimit] = useState(200);
  const [sort, setSort] = useState<{ by: string; dir: "asc" | "desc" } | null>(null);
  const [search, setSearch] = useState("");
  const [term, setTerm] = useState("");
  const schema = useMemo(() => d.current_version?.schema ?? [], [d.current_version?.schema]);
  useEffect(() => {
    const t = setTimeout(() => setTerm(search), 300);
    return () => clearTimeout(t);
  }, [search]);
  const textCol = schema.find((c) => c.type === "text" || c.type === "category" || c.type === "identifier");
  const recs = useQuery<{ columns: string[]; rows: unknown[][]; total: number }>({
    queryKey: ["records", orgId, d.id, d.current_version?.id, limit, sort, term],
    queryFn: () =>
      api(`/api/orgs/${orgId}/datasets/${d.id}/records`, {
        body: {
          filters: term && textCol ? [{ field: textCol.name, op: "contains", value: term }] : [],
          limit,
          offset: 0,
          sort: sort ? [{ field: sort.by, dir: sort.dir }] : [],
        },
      }),
    placeholderData: (prev) => prev,
  });
  const formatters = useMemo(() => {
    const t = Object.fromEntries(schema.map((c) => [c.name, c.type]));
    return (recs.data?.columns ?? []).map((c) => (v: unknown) => formatCell(v, t[c]));
  }, [schema, recs.data?.columns]);
  return (
    <Card>
      <div className="flex flex-wrap items-center gap-3 border-b border-line px-4 py-3">
        {textCol && <Input aria-label={`Search ${textCol.name}`} placeholder={`Search ${textCol.name}…`} className="max-w-xs" value={search} onChange={(e) => setSearch(e.target.value)} />}
        <Select aria-label="Sort by" className="w-56" value={sort ? `${sort.by}:${sort.dir}` : ""} onChange={(e) => { const [by, dir] = e.target.value.split(/:(?=asc$|desc$)/); setSort(e.target.value ? { by, dir: dir as "asc" | "desc" } : null); }}>
          <option value="">Original order</option>
          {schema.flatMap((c) => [<option key={`${c.name}a`} value={`${c.name}:asc`}>{c.name} ↑</option>, <option key={`${c.name}d`} value={`${c.name}:desc`}>{c.name} ↓</option>])}
        </Select>
        <span className="ml-auto text-[12px] text-ink-3 tabular">{recs.data ? `Showing ${Math.min(recs.data.rows.length, recs.data.total).toLocaleString()} of ${recs.data.total.toLocaleString()} rows` : ""}</span>
      </div>
      {recs.isLoading ? <div className="p-4"><SkeletonRows rows={10} /></div> : recs.error ? <ErrorState error={recs.error} onRetry={() => recs.refetch()} /> : recs.data ? (
        <>
          <div className={clsx("h-[560px]", recs.isFetching && "opacity-70")}><DataTable columns={recs.data.columns} rows={recs.data.rows} formatters={formatters} maxHeight={560} /></div>
          {recs.data.total > recs.data.rows.length && limit < 1000 && (
            <div className="border-t border-line p-3 text-center"><Button size="sm" onClick={() => setLimit((l) => Math.min(1000, l + 400))} loading={recs.isFetching}>Load more</Button></div>
          )}
        </>
      ) : null}
    </Card>
  );
}

/* ------------------------------------------------------------------ settings */

function SettingsTab({ d }: { d: Dataset }) {
  const orgId = useOrgId();
  const p = useOrgPath();
  const nav = useNavigate();
  const org = useOrg().data;
  const [name, setName] = useState(d.name);
  const [desc, setDesc] = useState(d.description ?? "");
  const [ws, setWs] = useState(d.workspace_id);
  const [inboundMode, setInboundMode] = useState<"replace" | "append">("replace");
  const [address, setAddress] = useState<string | null>(null);
  const [del, setDel] = useState(false);
  const [confirmName, setConfirmName] = useState("");
  const integ = useQuery<{ available: { provider: string; configured: boolean }[] }>({ queryKey: ["integrations", orgId], queryFn: () => api(`/api/orgs/${orgId}/integrations`) });
  const emailConfigured = integ.data?.available.find((a) => a.provider === "email")?.configured;
  const inv = () => queryClient.invalidateQueries({ queryKey: ["dataset", orgId, d.id] });
  const save = useMutation({
    mutationFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}`, { method: "PATCH", body: { name, description: desc, workspace_id: ws } }),
    onSuccess: () => { inv(); queryClient.invalidateQueries({ queryKey: ["datasets", orgId] }); toast.success("Saved."); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const inbound = useMutation({
    mutationFn: () => api<{ address: string }>(`/api/orgs/${orgId}/datasets/${d.id}/inbound-email`, { body: { mode: inboundMode } }),
    onSuccess: (r) => { setAddress(r.address); inv(); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const noInbound = useMutation({
    mutationFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/inbound-email`, { method: "DELETE" }),
    onSuccess: () => { setAddress(null); inv(); toast.success("Email address disabled."); },
  });
  const noSync = useMutation({
    mutationFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}/sync`, { method: "DELETE" }),
    onSuccess: () => { inv(); toast.success("Sync turned off."); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: () => api(`/api/orgs/${orgId}/datasets/${d.id}`, { method: "DELETE" }),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ["datasets", orgId] }); queryClient.invalidateQueries({ queryKey: ["dashboards", orgId] }); nav(p("/datasets")); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <div className="max-w-3xl space-y-6">
      <Card>
        <CardHeader title="Details" />
        <form className="space-y-4 p-4" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
          <Field label="Name">{(id) => <Input id={id} required value={name} onChange={(e) => setName(e.target.value)} />}</Field>
          <Field label="Description">{(id) => <Textarea id={id} rows={3} value={desc} onChange={(e) => setDesc(e.target.value)} />}</Field>
          {(org?.workspaces.length ?? 0) > 1 && (
            <Field label="Workspace">{(id) => <Select id={id} value={ws} onChange={(e) => setWs(e.target.value)}>{org!.workspaces.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}</Select>}</Field>
          )}
          <Button type="submit" variant="primary" loading={save.isPending}>Save changes</Button>
        </form>
      </Card>

      <Card>
        <CardHeader title="Cloud sync" description="Re-import automatically when the source file changes." />
        <div className="p-4 text-[13px]">
          {d.sync?.enabled ? (
            <div className="space-y-2">
              <div className="flex items-center gap-2"><Badge tone="good">On</Badge><span>{d.sync.file_name ?? "Linked file"} · {d.sync.provider} · {d.sync.mode}</span></div>
              <p className="text-[12px] text-ink-3">Last checked {timeAgo(d.sync.last_synced_at)}{d.sync.last_error ? ` · last error: ${d.sync.last_error}` : ""}</p>
              <Button size="sm" onClick={() => noSync.mutate()} loading={noSync.isPending}>Turn off sync</Button>
            </div>
          ) : (
            <p className="text-ink-3">Not synced. Import this file from Google Drive or OneDrive with “Keep in sync” on — <Link className="underline" to={p(`/upload?dataset=${d.id}`)}>update from the cloud</Link>.</p>
          )}
        </div>
      </Card>

      <Card>
        <CardHeader title="Email-to-ingest" description="Email an attachment to a private address to create a new version." />
        <div className="space-y-3 p-4 text-[13px]">
          {!emailConfigured ? (
            <Callout tone="warning">Inbound email isn't configured on this server (INBOUND_EMAIL_DOMAIN). See docs/DEPLOYMENT.md.</Callout>
          ) : address ? (
            <>
              <Callout tone="good" title="Copy this address now">It's shown only once. Anyone with it can add data to this dataset — treat it like a password.</Callout>
              <CopyField value={address} label="Inbound address" />
            </>
          ) : (
            <>
              {d.has_inbound_email && <div className="flex items-center gap-2"><Mail className="size-4 text-ink-3" aria-hidden /><Badge tone="good">Enabled</Badge><span className="text-ink-3">Rotate to get a new address; the old one stops working.</span></div>}
              <div className="flex flex-wrap items-center gap-3">
                <Segmented label="Inbound mode" value={inboundMode} onChange={setInboundMode} options={[{ id: "replace", label: "Replace data" }, { id: "append", label: "Append rows" }]} />
                <Button onClick={() => inbound.mutate()} loading={inbound.isPending}>{d.has_inbound_email ? "Rotate address" : "Create address"}</Button>
                {d.has_inbound_email && <Button variant="ghost" onClick={() => noInbound.mutate()} loading={noInbound.isPending}>Disable</Button>}
              </div>
            </>
          )}
        </div>
      </Card>

      <Card className="border-critical/40">
        <CardHeader title="Delete dataset" description="Deletes every version, its dashboards, alerts and share links. This can't be undone." />
        <div className="p-4"><Button variant="danger" onClick={() => setDel(true)}>Delete dataset…</Button></div>
      </Card>
      <ConfirmDialog
        open={del}
        onClose={() => { setDel(false); setConfirmName(""); }}
        onConfirm={() => remove.mutate()}
        loading={remove.isPending}
        danger
        title={`Delete “${d.name}”?`}
        description={`${d.dashboards?.length ? `${d.dashboards.length} dashboard${d.dashboards.length === 1 ? "" : "s"} will also be deleted.` : "No dashboards use it."} Type the dataset name to confirm.`}
        confirmLabel="Delete forever"
        disabled={confirmName !== d.name}
      >
        <Input aria-label="Type the dataset name to confirm" value={confirmName} onChange={(e) => setConfirmName(e.target.value)} />
      </ConfirmDialog>
      <p className="text-[12px] text-ink-3">Created {formatDateTime(d.created_at)} · source: {d.source_kind}</p>
    </div>
  );
}
