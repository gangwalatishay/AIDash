import { useMutation, useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import { AlertTriangle, CheckCircle2, Cloud, FileSpreadsheet, Mail, RefreshCw, ShieldCheck, Trash2, UploadCloud, XCircle } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { PageContainer } from "../components/AppShell";
import { Badge, Button, Callout, Card, CardHeader, Checkbox, ConfirmDialog, EmptyState, ErrorState, Field, Input, Modal, PageHeader, ProgressBar, Segmented, Select, Skeleton, SkeletonRows, Spinner, toast } from "../components/ui";
import { api, errorMessage, qs, uploadWithProgress } from "../lib/api";
import { formatBytes, formatDateTime, timeAgo } from "../lib/format";
import { queryClient, useOrg, useOrgId, useOrgPath, useRole } from "../lib/session";
import type { Dataset, SheetInfo, Upload, Version } from "../lib/types";
import { ConnectionImportCard } from "./ConnectionsPages";

const ACCEPT = ".xlsx,.xlsm,.xls,.csv,.tsv,.txt";
const MAX_BYTES = 100 * 1024 * 1024;

export function uploadStatus(u: Upload) {
  switch (u.status) {
    case "inspecting":
    case "pending":
      return <Badge tone="accent">Inspecting</Badge>;
    case "awaiting_selection":
      return <Badge tone="warning">Choose sheets</Badge>;
    case "ingesting":
      return <Badge tone="accent">Processing</Badge>;
    case "needs_mapping":
      return <Badge tone="warning">Needs column mapping</Badge>;
    case "completed":
      return <Badge tone="good">Imported</Badge>;
    case "failed":
      return <Badge tone="critical">Failed</Badge>;
    default:
      return <Badge>{u.status}</Badge>;
  }
}

interface Integrations {
  available: { provider: string; label: string; configured: boolean }[];
  connections: { id: string; provider: string; label: string; account_email: string | null; status: string; error: string | null }[];
}

type Pending = { file: File; progress: number; state: "uploading" | "done" | "error"; error?: string; uploadId?: string };

/* ------------------------------------------------------------------ upload center */

export function UploadCenterPage() {
  const orgId = useOrgId();
  const p = useOrgPath();
  const nav = useNavigate();
  const { can } = useRole();
  const [params] = useSearchParams();
  const org = useOrg().data;
  const workspaces = org?.workspaces ?? [];
  const [ws, setWs] = useState("");
  const targetId = params.get("dataset");
  const [mode, setMode] = useState<"append" | "replace">((params.get("mode") as "append" | "replace") || "replace");
  const [drag, setDrag] = useState(false);
  const [pending, setPending] = useState<Pending[]>([]);
  const input = useRef<HTMLInputElement>(null);
  const workspace = ws || workspaces[0]?.id || "";
  const target = useQuery<{ dataset: Dataset }>({ queryKey: ["dataset", orgId, targetId], queryFn: () => api(`/api/orgs/${orgId}/datasets/${targetId}`), enabled: !!targetId });

  const uploads = useQuery<{ uploads: Upload[] }>({
    queryKey: ["uploads", orgId],
    queryFn: () => api(`/api/orgs/${orgId}/uploads`),
    refetchInterval: (q) => (q.state.data?.uploads.some((u) => ["inspecting", "pending", "ingesting"].includes(u.status)) ? 2000 : false),
  });
  const integ = useQuery<Integrations>({ queryKey: ["integrations", orgId], queryFn: () => api(`/api/orgs/${orgId}/integrations`) });

  useEffect(() => {
    const c = params.get("connected");
    if (c) toast.success(`Connected ${c === "google_drive" ? "Google Drive" : c === "onedrive" ? "OneDrive" : c}. You can now import files.`);
  }, [params]);

  async function send(files: File[]) {
    if (!workspace) return toast.error("Create a workspace first.");
    const valid: File[] = [];
    for (const f of files) {
      if (f.size > MAX_BYTES) toast.error(`${f.name} is larger than 100 MB.`);
      else if (!/\.(xlsx|xlsm|xls|csv|tsv|txt)$/i.test(f.name)) toast.error(`${f.name}: only Excel (.xlsx, .xls) and CSV files are supported.`);
      else valid.push(f);
    }
    if (!valid.length) return;
    const start = pending.length;
    setPending((p0) => [...p0, ...valid.map((file) => ({ file, progress: 0, state: "uploading" as const }))]);
    const results = await Promise.all(
      valid.map(async (file, k) => {
        const i = start + k;
        const form = new FormData();
        form.append("files", file);
        form.append("workspace_id", workspace);
        if (targetId) {
          form.append("target_dataset_id", targetId);
          form.append("mode", mode);
        }
        try {
          const r = await uploadWithProgress<{ results: { ok: boolean; upload?: Upload; error?: string }[] }>(`/api/orgs/${orgId}/uploads`, form, (pct) =>
            setPending((p0) => p0.map((x, j) => (j === i ? { ...x, progress: pct } : x))),
          );
          const res = r.results[0];
          setPending((p0) => p0.map((x, j) => (j === i ? { ...x, progress: 100, state: res.ok ? "done" : "error", error: res.error, uploadId: res.upload?.id } : x)));
          return res.ok ? res.upload!.id : null;
        } catch (e) {
          setPending((p0) => p0.map((x, j) => (j === i ? { ...x, state: "error", error: errorMessage(e) } : x)));
          return null;
        }
      }),
    );
    queryClient.invalidateQueries({ queryKey: ["uploads", orgId] });
    const ok = results.filter(Boolean) as string[];
    if (ok.length === 1 && valid.length === 1) nav(p(`/uploads/${ok[0]}`));
  }

  if (!can("editor"))
    return (
      <PageContainer>
        <PageHeader title="Upload data" />
        <Callout tone="warning">Only editors and admins can upload data. Ask an admin to change your role.</Callout>
      </PageContainer>
    );

  return (
    <PageContainer>
      <PageHeader
        title={target.data ? `Update “${target.data.dataset.name}”` : "Upload data"}
        description={target.data ? "Upload a new file to create the next version. Dashboards update automatically." : `Excel (.xlsx, .xls) or CSV, up to ${org?.capabilities?.max_upload_mb ?? 100} MB per file and 20 files at once.`}
      />
      {params.get("welcome") && !targetId && (
        <div className="mb-4"><Callout tone="good" title="Your organization is ready">Upload a spreadsheet to generate your first dashboard.</Callout></div>
      )}
      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <div className="flex flex-wrap items-end gap-3">
            {!targetId && workspaces.length > 1 && (
              <Field label="Workspace">{(id) => (
                <Select id={id} value={workspace} onChange={(e) => setWs(e.target.value)} className="w-56">
                  {workspaces.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
                </Select>
              )}</Field>
            )}
            {targetId && (
              <Segmented label="Update mode" value={mode} onChange={setMode} options={[{ id: "replace", label: "Replace all rows" }, { id: "append", label: "Append rows" }]} />
            )}
          </div>
          <div
            role="button"
            tabIndex={0}
            aria-label="Upload files: drop files here or press Enter to browse"
            onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), input.current?.click())}
            onClick={() => input.current?.click()}
            onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
            onDragLeave={() => setDrag(false)}
            onDrop={(e) => { e.preventDefault(); setDrag(false); void send(Array.from(e.dataTransfer.files)); }}
            className={clsx(
              "flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed px-6 py-16 text-center transition-colors focus-visible:outline-2 focus-visible:outline-accent",
              drag ? "border-accent bg-accent-soft" : "border-line-strong hover:bg-subtle",
            )}
          >
            <UploadCloud className="size-8 text-ink-3" aria-hidden />
            <p className="mt-3 text-[14px] font-medium">Drop spreadsheets here, or <span className="text-accent underline">browse</span></p>
            <p className="mt-1 text-[12px] text-ink-3">Multi-sheet workbooks are supported — you'll choose which sheets to import next.</p>
            <p className="mt-3 flex items-center gap-1.5 text-[11px] text-ink-3"><ShieldCheck className="size-3.5" aria-hidden />{org?.capabilities?.malware_scan ? "Macros are removed and files are scanned for malware before processing." : "Macros and other active content are removed before processing."}</p>
            <input ref={input} type="file" accept={ACCEPT} multiple hidden onChange={(e) => { void send(Array.from(e.target.files ?? [])); e.target.value = ""; }} data-testid="file-input" />
          </div>

          {pending.length > 0 && (
            <Card>
              <CardHeader title="This session" />
              <ul className="divide-y divide-line">
                {pending.map((x, i) => (
                  <li key={i} className="flex items-center gap-3 px-4 py-3">
                    <FileSpreadsheet className="size-4 shrink-0 text-ink-3" aria-hidden />
                    <div className="min-w-0 flex-1">
                      <div className="flex justify-between gap-2 text-[13px]"><span className="truncate font-medium">{x.file.name}</span><span className="shrink-0 text-ink-3">{formatBytes(x.file.size)}</span></div>
                      {x.state === "uploading" ? <ProgressBar value={x.progress} label={`Uploading ${x.file.name}`} /> : x.state === "error" ? <p className="text-[12px] text-critical">{x.error}</p> : null}
                    </div>
                    {x.state === "done" && x.uploadId && <Link to={p(`/uploads/${x.uploadId}`)}><Button size="sm">Continue</Button></Link>}
                    {x.state === "error" && <XCircle className="size-4 text-critical" aria-label="Failed" />}
                  </li>
                ))}
              </ul>
            </Card>
          )}

          <Card>
            <CardHeader title="Recent uploads" />
            {uploads.isLoading ? <div className="p-4"><SkeletonRows rows={4} /></div> : uploads.error ? <ErrorState error={uploads.error} compact onRetry={() => uploads.refetch()} /> : !uploads.data?.uploads.length ? (
              <EmptyState icon={<FileSpreadsheet className="size-5" />} title="No uploads yet" description="Files you upload appear here with their processing status." />
            ) : (
              <ul className="divide-y divide-line">
                {uploads.data.uploads.map((u) => (
                  <li key={u.id}>
                    <Link to={p(`/uploads/${u.id}`)} className="flex items-center gap-3 px-4 py-3 hover:bg-subtle">
                      <FileSpreadsheet className="size-4 shrink-0 text-ink-3" aria-hidden />
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-[13px] font-medium">{u.filename}</div>
                        <div className="text-[12px] text-ink-3">
                          {formatBytes(u.size_bytes)} · {u.file_kind.toUpperCase()}{u.sheets ? ` · ${u.sheets.length} sheet${u.sheets.length === 1 ? "" : "s"}` : ""} · {u.source !== "upload" ? `${u.source} · ` : ""}{timeAgo(u.created_at)}
                        </div>
                        {u.status === "failed" && u.error && <div className="truncate text-[12px] text-critical">{u.error}</div>}
                      </div>
                      {uploadStatus(u)}
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>
        <IntegrationsPanel integ={integ.data} loading={integ.isLoading} workspace={workspace} targetId={targetId} mode={mode} />
      </div>
    </PageContainer>
  );
}

function IntegrationsPanel({ integ, loading, workspace, targetId, mode }: { integ?: Integrations; loading: boolean; workspace: string; targetId: string | null; mode: string }) {
  const orgId = useOrgId();
  const { can } = useRole();
  const [browse, setBrowse] = useState<string | null>(null);
  const connect = useMutation({
    mutationFn: (provider: string) => api<{ url: string }>(`/api/orgs/${orgId}/integrations/${provider}/connect`),
    onSuccess: (r) => { window.location.href = r.url; },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <div className="space-y-4">
      <Card>
        <CardHeader title="Import from the cloud" description="Connect a storage account to import files and keep datasets in sync." />
        <div className="space-y-3 p-4">
          {loading && <SkeletonRows rows={2} />}
          {integ?.available.filter((a) => a.provider !== "email").map((a) => {
            const conns = integ.connections.filter((c) => c.provider === a.provider);
            return (
              <div key={a.provider} className="rounded-lg border border-line p-3">
                <div className="flex items-center gap-2">
                  <Cloud className="size-4 text-ink-3" aria-hidden />
                  <span className="flex-1 text-[13px] font-medium">{a.label}</span>
                  {!a.configured ? <Badge>Not configured</Badge> : conns.length ? <Badge tone="good">Connected</Badge> : <Badge>Not connected</Badge>}
                </div>
                {!a.configured ? (
                  <p className="mt-2 text-[12px] text-ink-3">The server administrator hasn't set OAuth credentials for {a.label}. See the deployment guide to enable it.</p>
                ) : (
                  <div className="mt-2 space-y-2">
                    {conns.map((c) => (
                      <div key={c.id} className="flex items-center gap-2 text-[12px]">
                        <span className="min-w-0 flex-1 truncate text-ink-2">{c.account_email ?? "Connected account"}</span>
                        {c.status === "error" ? <Badge tone="critical">Reconnect needed</Badge> : <Button size="sm" onClick={() => setBrowse(c.id)}>Browse files</Button>}
                      </div>
                    ))}
                    {can("admin") ? (
                      <Button size="sm" variant={conns.length ? "ghost" : "secondary"} loading={connect.isPending && connect.variables === a.provider} onClick={() => connect.mutate(a.provider)}>
                        {conns.length ? "Connect another account" : `Connect ${a.label}`}
                      </Button>
                    ) : !conns.length ? (
                      <p className="text-[12px] text-ink-3">Ask an admin to connect {a.label}.</p>
                    ) : null}
                  </div>
                )}
              </div>
            );
          })}
          {integ?.available.find((a) => a.provider === "email") && (
            <div className="rounded-lg border border-line p-3">
              <div className="flex items-center gap-2">
                <Mail className="size-4 text-ink-3" aria-hidden />
                <span className="flex-1 text-[13px] font-medium">Email-to-ingest</span>
                {integ.available.find((a) => a.provider === "email")!.configured ? <Badge tone="good">Available</Badge> : <Badge>Not configured</Badge>}
              </div>
              <p className="mt-2 text-[12px] text-ink-3">
                {integ.available.find((a) => a.provider === "email")!.configured
                  ? "Each dataset can get its own private address — enable it from the dataset's settings tab."
                  : "The server has no inbound email domain configured. See the deployment guide."}
              </p>
            </div>
          )}
        </div>
      </Card>
      <ConnectionImportCard workspace={workspace} targetId={targetId} />
      {browse && <BrowseFiles integrationId={browse} onClose={() => setBrowse(null)} workspace={workspace} targetId={targetId} mode={mode} />}
    </div>
  );
}

function BrowseFiles({ integrationId, onClose, workspace, targetId, mode }: { integrationId: string; onClose: () => void; workspace: string; targetId: string | null; mode: string }) {
  const orgId = useOrgId();
  const p = useOrgPath();
  const nav = useNavigate();
  const [q, setQ] = useState("");
  const [term, setTerm] = useState("");
  const [sync, setSync] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setTerm(q), 300);
    return () => clearTimeout(t);
  }, [q]);
  const files = useQuery<{ files: { id: string; name: string; modified: string | null; size: number }[] }>({
    queryKey: ["integration-files", integrationId, term],
    queryFn: () => api(`/api/orgs/${orgId}/integrations/${integrationId}/files${qs({ q: term || undefined })}`),
  });
  const imp = useMutation({
    mutationFn: (fileId: string) =>
      api<{ upload: Upload }>(`/api/orgs/${orgId}/integrations/${integrationId}/import`, { body: { file_id: fileId, workspace_id: workspace, sync, target_dataset_id: targetId ?? undefined, mode } }),
    onSuccess: (r) => {
      queryClient.invalidateQueries({ queryKey: ["uploads", orgId] });
      nav(p(`/uploads/${r.upload.id}`));
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <Modal open onClose={onClose} title="Import a file" width="max-w-xl">
      <div className="space-y-3">
        <Input aria-label="Search files" placeholder="Search spreadsheets…" value={q} onChange={(e) => setQ(e.target.value)} autoFocus />
        <Checkbox checked={sync} onChange={setSync} label="Keep in sync" description="Check the file for changes hourly and import new versions automatically." />
        {files.isLoading ? <SkeletonRows rows={5} /> : files.error ? <ErrorState error={files.error} compact onRetry={() => files.refetch()} /> : !files.data?.files.length ? (
          <EmptyState title="No spreadsheets found" description="Only Excel and CSV files are listed." />
        ) : (
          <ul className="max-h-80 divide-y divide-line overflow-y-auto rounded-lg border border-line">
            {files.data.files.map((f) => (
              <li key={f.id} className="flex items-center gap-3 px-3 py-2">
                <FileSpreadsheet className="size-4 shrink-0 text-ink-3" aria-hidden />
                <div className="min-w-0 flex-1">
                  <div className="truncate text-[13px]">{f.name}</div>
                  <div className="text-[11px] text-ink-3">{formatBytes(f.size)} · modified {timeAgo(f.modified)}</div>
                </div>
                <Button size="sm" loading={imp.isPending && imp.variables === f.id} onClick={() => imp.mutate(f.id)}>Import</Button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Modal>
  );
}

/* ------------------------------------------------------------------ upload detail: sheet selection + preview */

type Sel = { header_row: number; header_rows: number; first_col: number; last_col: number | null; last_row: number | null; skip_subtotals: boolean };

function colLetter(i: number) {
  let s = "";
  i += 1;
  while (i > 0) {
    const m = (i - 1) % 26;
    s = String.fromCharCode(65 + m) + s;
    i = Math.floor((i - 1) / 26);
  }
  return s;
}

function GridPreview({ grid, sel, onHeader, merged, subtotals }: { grid: (string | number | null)[][]; sel: Sel; onHeader: (r: number) => void; merged?: number[][]; subtotals?: number[] }) {
  const cols = Math.max(0, ...grid.map((r) => r.length));
  const sub = new Set(subtotals ?? []);
  const inRange = (c: number) => c >= sel.first_col && (sel.last_col == null || c <= sel.last_col);
  return (
    <div className="max-h-[460px] overflow-auto rounded-lg border border-line" role="region" aria-label="Sheet preview" tabIndex={0}>
      <table className="w-max min-w-full border-collapse text-[12px]">
        <thead className="sticky top-0 z-10 bg-subtle">
          <tr>
            <th className="sticky left-0 z-10 w-10 border-r border-b border-line bg-subtle px-2 py-1 text-ink-3" scope="col"><span className="sr-only">Row</span></th>
            {Array.from({ length: cols }, (_, c) => (
              <th key={c} scope="col" className={clsx("border-r border-b border-line px-2 py-1 font-medium", inRange(c) ? "text-ink-2" : "text-ink-3/50")}>{colLetter(c)}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {grid.map((row, r) => {
            const isHeader = sel.header_row >= 0 && r >= sel.header_row && r < sel.header_row + sel.header_rows;
            const before = sel.header_row >= 0 ? r < sel.header_row : false;
            const after = sel.last_row != null && r > sel.last_row;
            const isSub = sub.has(r) && sel.skip_subtotals;
            return (
              <tr key={r} className={clsx(isHeader && "bg-accent-soft font-semibold", (before || after || isSub) && "text-ink-3/60 line-through decoration-ink-3/40")}>
                <th scope="row" className="sticky left-0 border-r border-b border-line bg-panel p-0 text-right font-normal text-ink-3">
                  <button type="button" onClick={() => onHeader(r)} className="w-full px-2 py-1 hover:bg-accent-soft hover:text-ink" title={`Use row ${r + 1} as the header`} aria-label={`Use row ${r + 1} as header`}>
                    {r + 1}
                  </button>
                </th>
                {Array.from({ length: cols }, (_, c) => (
                  <td key={c} className={clsx("max-w-[220px] truncate border-r border-b border-line px-2 py-1", !inRange(c) && "bg-subtle/60 text-ink-3/50")} title={row[c] == null ? "" : String(row[c])}>
                    {row[c] == null ? "" : String(row[c])}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
      {merged && merged.length > 0 && <p className="sticky left-0 px-3 py-2 text-[11px] text-ink-3">{merged.length} merged cell range{merged.length === 1 ? "" : "s"} detected — their values are filled across the merged area.</p>}
    </div>
  );
}

export function UploadDetailPage() {
  const { uploadId } = useParams();
  const orgId = useOrgId();
  const p = useOrgPath();
  const nav = useNavigate();
  const q = useQuery<{ upload: Upload; versions: (Version & { dataset_id: string })[] }>({
    queryKey: ["upload", orgId, uploadId],
    queryFn: () => api(`/api/orgs/${orgId}/uploads/${uploadId}`),
    refetchInterval: (qq) => {
      const u = qq.state.data?.upload;
      const vs = qq.state.data?.versions ?? [];
      return u && (["inspecting", "pending", "ingesting"].includes(u.status) || vs.some((v) => v.status === "pending" || v.status === "processing")) ? 1500 : false;
    },
  });
  const datasets = useQuery<{ datasets: Dataset[] }>({ queryKey: ["datasets", orgId], queryFn: () => api(`/api/orgs/${orgId}/datasets`) });
  const up = q.data?.upload;
  const sheets: SheetInfo[] = useMemo(() => (up?.inspection?.sheets ?? []).filter((s) => !(s as any).error), [up]);
  const [chosen, setChosen] = useState<string[] | null>(null);
  const [active, setActive] = useState<string | null>(null);
  const [sels, setSels] = useState<Record<string, Sel>>({});
  const [name, setName] = useState("");
  const [combine, setCombine] = useState(false);
  const [mode, setMode] = useState<"new" | "append" | "replace">("new");
  const [target, setTarget] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);

  // initialise choices from the detected structure
  useEffect(() => {
    if (!up || chosen !== null || !sheets.length) return;
    const nonEmpty = sheets.filter((s) => !s.empty).map((s) => s.name);
    setChosen(nonEmpty.slice(0, 1).length ? nonEmpty.slice(0, Math.min(nonEmpty.length, 1)) : []);
    setActive(nonEmpty[0] ?? sheets[0].name);
    setName(up.filename.replace(/\.[^.]+$/, ""));
    if (up.target_dataset_id) {
      setMode(up.target_mode === "append" ? "append" : "replace");
      setTarget(up.target_dataset_id);
    }
  }, [up, sheets, chosen]);

  const sheet = sheets.find((s) => s.name === active);
  const sel: Sel | undefined = sheet ? sels[sheet.name] ?? { header_row: 0, header_rows: 1, first_col: 0, last_col: null, last_row: null, skip_subtotals: true, ...(sheet.detected as Partial<Sel>) } : undefined;
  const setSel = (patch: Partial<Sel>) => sheet && sel && setSels((s) => ({ ...s, [sheet.name]: { ...sel, ...patch } }));
  const previewKey = up?.file_kind === "csv" ? "" : (sheet?.name ?? "");
  const grid = useQuery<{ grid: (string | null)[][] }>({
    queryKey: ["upload-grid", uploadId, previewKey],
    queryFn: () => api(`/api/orgs/${orgId}/uploads/${uploadId}/preview${qs({ sheet: up?.file_kind === "csv" ? undefined : sheet?.name, rows: 80 })}`),
    enabled: !!sheet && up?.status !== "inspecting",
  });

  const ingest = useMutation({
    mutationFn: () => {
      const selected = up!.file_kind === "csv" ? [] : chosen ?? [];
      const per: Record<string, Sel> = {};
      for (const s of sheets) {
        const k = up!.file_kind === "csv" ? "" : s.name;
        if (sels[s.name]) per[k] = sels[s.name];
      }
      return api<{ versions: (Version & { dataset_id: string })[] }>(`/api/orgs/${orgId}/uploads/${uploadId}/ingest`, {
        body: {
          sheets: selected,
          combine: combine && selected.length > 1,
          selection: { per_sheet: per },
          dataset_name: name || undefined,
          mode,
          target_dataset_id: mode !== "new" ? target : undefined,
        },
      });
    },
    onSuccess: (r) => {
      queryClient.invalidateQueries({ queryKey: ["datasets", orgId] });
      queryClient.invalidateQueries({ queryKey: ["upload", orgId, uploadId] });
      if (r.versions.length === 1) nav(p(`/datasets/${r.versions[0].dataset_id}`));
      else toast.success(`Importing ${r.versions.length} datasets.`);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const retry = useMutation({
    mutationFn: () => api(`/api/orgs/${orgId}/uploads/${uploadId}/retry`, { method: "POST" }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["upload", orgId, uploadId] }),
    onError: (e) => toast.error(errorMessage(e)),
  });
  const del = useMutation({
    mutationFn: () => api(`/api/orgs/${orgId}/uploads/${uploadId}`, { method: "DELETE" }),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ["uploads", orgId] }); nav(p("/upload")); },
    onError: (e) => toast.error(errorMessage(e)),
  });

  if (q.isLoading) return <PageContainer><Skeleton className="h-8 w-72" /><div className="mt-6"><Skeleton className="h-96" /></div></PageContainer>;
  if (q.error || !up) return <PageContainer><ErrorState error={q.error ?? "Upload not found"} onRetry={() => q.refetch()} /></PageContainer>;

  const versions = q.data!.versions;
  const removed = up.sanitization?.removed_parts ?? [];
  const isCsv = up.file_kind === "csv";
  const selectable = up.status === "awaiting_selection" || (up.status === "completed" && !versions.some((v) => v.status === "processing" || v.status === "pending"));
  const chosenList = isCsv ? [""] : chosen ?? [];
  const sameShape = chosenList.length > 1 && new Set(chosenList.map((n) => JSON.stringify(sheets.find((s) => s.name === n)?.columns ?? []))).size === 1;

  return (
    <PageContainer wide>
      <PageHeader
        breadcrumb={<Link to={p("/upload")} className="hover:text-ink">Uploads</Link>}
        title={up.filename}
        description={`${formatBytes(up.size_bytes)} · ${up.file_kind.toUpperCase()} · uploaded ${formatDateTime(up.created_at)}`}
        actions={<>
          {uploadStatus(up)}
          <Button variant="ghost" icon={<Trash2 className="size-3.5" />} onClick={() => setConfirmDelete(true)}>Delete</Button>
        </>}
      />
      {removed.length > 0 && <div className="mb-4"><Callout tone="warning" title="Active content removed">For safety we removed {removed.join(", ")} from this file. Your data is unaffected.</Callout></div>}

      {up.status === "inspecting" || up.status === "pending" ? (
        <Card className="flex items-center gap-3 p-6"><Spinner /><div><div className="text-[14px] font-medium">Inspecting the file…</div><div className="text-[12px] text-ink-3">Scanning for malware, detecting sheets, headers and data ranges.</div></div></Card>
      ) : up.status === "failed" && !up.inspection ? (
        <Card className="p-6">
          <div className="flex items-start gap-3">
            <AlertTriangle className="size-5 shrink-0 text-critical" aria-hidden />
            <div className="flex-1">
              <div className="text-[14px] font-medium">We couldn't read this file</div>
              <p className="mt-1 text-[13px] text-ink-2">{up.error}</p>
              <div className="mt-4 flex gap-2"><Button icon={<RefreshCw className="size-3.5" />} loading={retry.isPending} onClick={() => retry.mutate()}>Retry</Button><Link to={p("/upload")}><Button variant="ghost">Upload a different file</Button></Link></div>
            </div>
          </div>
        </Card>
      ) : (
        <div className="space-y-6">
          {versions.length > 0 && (
            <Card>
              <CardHeader title="Imports from this file" />
              <ul className="divide-y divide-line">
                {versions.map((v) => {
                  const ds = datasets.data?.datasets.find((d) => d.id === v.dataset_id);
                  return (
                    <li key={v.id} className="flex items-center gap-3 px-4 py-3">
                      {v.status === "ready" ? <CheckCircle2 className="size-4 text-good" aria-hidden /> : v.status === "failed" ? <XCircle className="size-4 text-critical" aria-hidden /> : v.status === "needs_mapping" ? <AlertTriangle className="size-4 text-warning" aria-hidden /> : <Spinner className="size-4" />}
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-[13px] font-medium">{ds?.name ?? "Dataset"} · v{v.version_number}</div>
                        <div className="text-[12px] text-ink-3">
                          {v.status === "ready" ? `${v.row_count?.toLocaleString()} rows × ${v.column_count} columns` : v.status === "failed" ? v.error : v.status === "needs_mapping" ? "Columns changed — map them to continue." : `Processing… ${Math.round(v.progress ?? 0)}%`}
                        </div>
                        {(v.status === "processing" || v.status === "pending") && <ProgressBar value={v.progress ?? 0} label="Import progress" />}
                      </div>
                      {v.status === "failed" && <Button size="sm" icon={<RefreshCw className="size-3.5" />} loading={retry.isPending} onClick={() => retry.mutate()}>Retry</Button>}
                      <Link to={p(`/datasets/${v.dataset_id}${v.status === "needs_mapping" ? "/versions" : ""}`)}><Button size="sm" variant={v.status === "ready" ? "primary" : "secondary"}>{v.status === "needs_mapping" ? "Map columns" : "Open dataset"}</Button></Link>
                    </li>
                  );
                })}
              </ul>
            </Card>
          )}

          {selectable && (
            <div className="grid gap-6 xl:grid-cols-[300px_1fr]">
              <div className="space-y-4">
                {!isCsv && (
                  <Card>
                    <CardHeader title="Sheets" description={`${sheets.length} in this workbook${up.inspection?.hidden?.length ? ` · ${up.inspection.hidden.length} hidden` : ""}`} />
                    <ul className="divide-y divide-line">
                      {sheets.map((s) => (
                        <li key={s.name} className={clsx("flex items-center gap-2 px-3 py-2", active === s.name && "bg-subtle")}>
                          <input
                            type="checkbox"
                            className="size-4 accent-[var(--color-accent)]"
                            aria-label={`Import sheet ${s.name}`}
                            disabled={s.empty}
                            checked={(chosen ?? []).includes(s.name)}
                            onChange={(e) => setChosen((c) => (e.target.checked ? [...(c ?? []), s.name] : (c ?? []).filter((x) => x !== s.name)))}
                          />
                          <button type="button" className="min-w-0 flex-1 text-left" onClick={() => setActive(s.name)}>
                            <div className="truncate text-[13px] font-medium">{s.name}</div>
                            <div className="text-[11px] text-ink-3">{s.empty ? "Empty" : `${s.rows.toLocaleString()} rows × ${s.cols} cols`}{up.inspection?.hidden?.includes(s.name) ? " · hidden" : ""}</div>
                          </button>
                        </li>
                      ))}
                    </ul>
                  </Card>
                )}
                <Card className="space-y-4 p-4">
                  <Segmented label="Import as" value={mode} onChange={(m) => setMode(m)} options={[{ id: "new", label: "New dataset" }, { id: "replace", label: "Replace" }, { id: "append", label: "Append" }]} />
                  {mode === "new" ? (
                    <Field label={chosenList.length > 1 && !combine ? "Name prefix" : "Dataset name"} hint={chosenList.length > 1 && !combine ? "Each sheet becomes its own dataset." : undefined}>
                      {(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} />}
                    </Field>
                  ) : (
                    <Field label="Existing dataset" hint={mode === "append" ? "New rows are added after the existing ones." : "All rows are replaced; earlier versions stay restorable."}>
                      {(id) => (
                        <Select id={id} value={target} onChange={(e) => setTarget(e.target.value)}>
                          <option value="">Choose…</option>
                          {datasets.data?.datasets.filter((d) => d.current_version).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
                        </Select>
                      )}
                    </Field>
                  )}
                  {chosenList.length > 1 && (
                    <Checkbox checked={combine} onChange={setCombine} label="Combine selected sheets into one dataset" description={sameShape ? "The sheets have matching columns. A “Sheet” column records each row's source." : "Columns differ between sheets — missing values will be empty."} />
                  )}
                  <Button
                    variant="primary"
                    className="w-full"
                    size="lg"
                    loading={ingest.isPending}
                    disabled={(!isCsv && !(chosen ?? []).length) || (mode !== "new" && !target)}
                    onClick={() => ingest.mutate()}
                  >
                    {mode === "new" ? "Import & build dashboard" : mode === "append" ? "Append rows" : "Replace data"}
                  </Button>
                </Card>
              </div>

              <Card className="min-w-0">
                <CardHeader
                  title={isCsv ? "Preview" : `Preview · ${sheet?.name ?? ""}`}
                  description="Click a row number to use it as the header. Struck-through rows are skipped."
                />
                <div className="space-y-3 p-4">
                  {sel && (
                    <div className="flex flex-wrap items-end gap-3 text-[12px]">
                      <Field label="Header row">{(id) => <Input id={id} type="number" min={0} className="w-20" value={sel.header_row + 1} onChange={(e) => setSel({ header_row: Math.max(-1, Number(e.target.value) - 1) })} />}</Field>
                      <Field label="Header rows">{(id) => <Select id={id} className="w-20" value={sel.header_rows} onChange={(e) => setSel({ header_rows: Number(e.target.value) })}>{[1, 2, 3].map((n) => <option key={n} value={n}>{n}</option>)}</Select>}</Field>
                      <Field label="First column">{(id) => <Select id={id} className="w-20" value={sel.first_col} onChange={(e) => setSel({ first_col: Number(e.target.value) })}>{Array.from({ length: Math.max(sheet?.cols ?? 1, 1) }, (_, i) => <option key={i} value={i}>{colLetter(i)}</option>)}</Select>}</Field>
                      <Field label="Last row">{(id) => <Input id={id} type="number" min={1} className="w-24" placeholder="End" value={sel.last_row == null ? "" : sel.last_row + 1} onChange={(e) => setSel({ last_row: e.target.value ? Number(e.target.value) - 1 : null })} />}</Field>
                      <Checkbox checked={sel.skip_subtotals} onChange={(v) => setSel({ skip_subtotals: v })} label="Skip subtotal / total rows" />
                      <Button size="sm" variant="ghost" onClick={() => sheet && setSels((s) => { const n = { ...s }; delete n[sheet.name]; return n; })}>Reset to detected</Button>
                    </div>
                  )}
                  {grid.isLoading ? <Skeleton className="h-80" /> : grid.error ? <ErrorState error={grid.error} compact onRetry={() => grid.refetch()} /> : grid.data && sel ? (
                    grid.data.grid.length ? <GridPreview grid={grid.data.grid} sel={sel} onHeader={(r) => setSel({ header_row: r })} merged={sheet?.merged} subtotals={sheet?.subtotal_rows} /> : <EmptyState title="This sheet is empty" />
                  ) : null}
                  {sheet?.columns && sheet.columns.length > 0 && (
                    <p className="text-[12px] text-ink-3">Detected columns: {sheet.columns.slice(0, 20).join(", ")}{sheet.columns.length > 20 ? ` … +${sheet.columns.length - 20}` : ""}</p>
                  )}
                </div>
              </Card>
            </div>
          )}
        </div>
      )}
      <ConfirmDialog open={confirmDelete} onClose={() => setConfirmDelete(false)} onConfirm={() => del.mutate()} loading={del.isPending} danger title="Delete this upload?" description="The upload is removed from this list. Datasets already imported from it are kept, with their history." confirmLabel="Delete upload" />
    </PageContainer>
  );
}
