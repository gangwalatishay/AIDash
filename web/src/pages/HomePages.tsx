import { useMutation, useQuery } from "@tanstack/react-query";
import { ArrowRight, Bell, CalendarClock, Database, FileSpreadsheet, Filter, FunctionSquare, History, LayoutDashboard, Lock, Plus, Share2, ShieldCheck, Sparkles, Upload, Wand2 } from "lucide-react";
import { useState } from "react";
import { Link, Navigate, useNavigate } from "react-router-dom";
import { Logo, PageContainer, ThemeToggle } from "../components/AppShell";
import { Badge, Button, Card, CardHeader, EmptyState, ErrorState, Field, Input, Modal, PageHeader, Select, SkeletonRows, toast } from "../components/ui";
import { api, errorMessage } from "../lib/api";
import { formatNumber, timeAgo } from "../lib/format";
import { queryClient, useMe, useOrg, useOrgId, useOrgPath, useRole } from "../lib/session";
import type { Alert, Dashboard, Dataset } from "../lib/types";

/* ------------------------------------------------------------------ landing */

const FEATURES = [
  { icon: FileSpreadsheet, title: "Messy spreadsheets welcome", text: "Multi-sheet Excel, legacy .xls and CSV. Title banners, merged cells, subtotal rows and odd encodings are detected for you." },
  { icon: Wand2, title: "A dashboard in one step", text: "Column types, business domain and the right charts are inferred automatically — KPIs, trends, rankings, maps and tables." },
  { icon: Sparkles, title: "Findings you can trust", text: "Top performers, anomalies, trends and concentration risks, each backed by the numbers it came from." },
  { icon: Filter, title: "Explore, don't just look", text: "Global filters, click-to-cross-filter, drill from year to day down to the underlying rows." },
  { icon: FunctionSquare, title: "Formulas without code", text: "Safe, spreadsheet-style calculated fields like Profit Margin = SUM([Profit]) / SUM([Revenue])." },
  { icon: History, title: "Every upload is a snapshot", text: "Append or replace data, catch renamed columns, compare versions and restore any earlier one." },
  { icon: Bell, title: "Alerts & scheduled reports", text: "Get emailed or pinged in Slack when a metric crosses a threshold, plus PDF/PPTX reports on your schedule." },
  { icon: Share2, title: "Share safely", text: "Password-protected and expiring links, revocable embeds limited to your own domains, full access logs." },
];

export function LandingPage() {
  const me = useMe();
  return (
    <div className="min-h-full">
      <header className="mx-auto flex max-w-6xl items-center justify-between px-6 py-5">
        <Logo />
        <nav className="flex items-center gap-2" aria-label="Account">
          <ThemeToggle />
          {me.data ? (
            <Link to="/app"><Button variant="primary">Open app</Button></Link>
          ) : (
            <>
              <Link to="/login"><Button variant="ghost">Sign in</Button></Link>
              <Link to="/register"><Button variant="primary">Get started</Button></Link>
            </>
          )}
        </nav>
      </header>
      <main>
        <section className="mx-auto max-w-4xl px-6 pt-16 pb-20 text-center sm:pt-24">
          <Badge tone="accent">Spreadsheet → dashboard, automatically</Badge>
          <h1 className="mt-5 text-[40px] font-semibold leading-[1.08] tracking-tight sm:text-[56px]">
            Upload a spreadsheet.<br />Get the dashboard your team needs.
          </h1>
          <p className="mx-auto mt-5 max-w-2xl text-[16px] leading-relaxed text-ink-2">
            AIDash cleans your Excel and CSV files, understands what's in them and builds an interactive, shareable dashboard — then keeps it current every time the data changes.
          </p>
          <div className="mt-8 flex flex-wrap justify-center gap-3">
            <Link to="/register"><Button variant="primary" size="lg">Start free <ArrowRight className="size-4" /></Button></Link>
            <Link to="/login"><Button size="lg">Sign in</Button></Link>
          </div>
        </section>
        <section aria-labelledby="how" className="border-y border-line bg-panel">
          <div className="mx-auto grid max-w-6xl gap-px sm:grid-cols-3">
            {[
              { n: "1", t: "Upload", d: "Drop in .xlsx, .xls or .csv files up to 100 MB. Pick the sheets and preview what gets imported." },
              { n: "2", t: "Review", d: "See inferred types, data-quality issues and one-click fixes. Your original file is never modified." },
              { n: "3", t: "Share", d: "Refine the generated dashboard, publish it, invite your team or share a secure link." },
            ].map((s) => (
              <div key={s.n} className="p-8">
                <div className="flex size-7 items-center justify-center rounded-full bg-ink text-[12px] font-semibold text-bg">{s.n}</div>
                <h2 id={s.n === "1" ? "how" : undefined} className="mt-4 text-[15px] font-semibold">{s.t}</h2>
                <p className="mt-1.5 text-[13px] leading-relaxed text-ink-3">{s.d}</p>
              </div>
            ))}
          </div>
        </section>
        <section className="mx-auto max-w-6xl px-6 py-20">
          <h2 className="text-[24px] font-semibold tracking-tight">Everything between the spreadsheet and the decision</h2>
          <div className="mt-8 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {FEATURES.map((f) => (
              <Card key={f.title} className="p-5">
                <f.icon className="size-5 text-ink-2" aria-hidden />
                <h3 className="mt-3 text-[14px] font-semibold">{f.title}</h3>
                <p className="mt-1.5 text-[13px] leading-relaxed text-ink-3">{f.text}</p>
              </Card>
            ))}
          </div>
        </section>
        <section className="mx-auto max-w-6xl px-6 pb-20">
          <Card className="flex flex-col gap-6 p-8 sm:flex-row sm:items-center">
            <ShieldCheck className="size-10 shrink-0 text-ink-2" aria-hidden />
            <div className="flex-1">
              <h2 className="text-[17px] font-semibold">Built for sensitive business data</h2>
              <p className="mt-1.5 text-[13px] leading-relaxed text-ink-3">
                Per-organization encryption keys for stored data, strict tenant isolation, role-based access, macro stripping on upload (with optional malware scanning), CSV-injection-safe exports and an append-only audit log.
              </p>
            </div>
            <Lock className="hidden size-6 text-ink-3 sm:block" aria-hidden />
          </Card>
        </section>
      </main>
      <footer className="border-t border-line py-8 text-center text-[12px] text-ink-3">© {new Date().getFullYear()} AIDash</footer>
    </div>
  );
}

/* ------------------------------------------------------------------ overview */

export function OverviewPage() {
  const orgId = useOrgId();
  const p = useOrgPath();
  const { can } = useRole();
  const org = useOrg().data?.organization;
  const me = useMe().data;
  const ds = useQuery<{ datasets: Dataset[] }>({ queryKey: ["datasets", orgId], queryFn: () => api(`/api/orgs/${orgId}/datasets`) });
  const db = useQuery<{ dashboards: Dashboard[] }>({ queryKey: ["dashboards", orgId], queryFn: () => api(`/api/orgs/${orgId}/dashboards`) });
  const al = useQuery<{ alerts: Alert[] }>({ queryKey: ["alerts", orgId], queryFn: () => api(`/api/orgs/${orgId}/alerts`) });
  const triggered = al.data?.alerts.filter((a) => a.state === "triggered") ?? [];
  const empty = ds.data && ds.data.datasets.length === 0;
  return (
    <PageContainer>
      <PageHeader title={`Good ${greeting()}${me?.user.name ? `, ${me.user.name.split(" ")[0]}` : ""}`} description={org?.name} actions={can("editor") && <Link to={p("/upload")}><Button variant="primary" icon={<Upload className="size-3.5" />}>Upload data</Button></Link>} />
      {empty ? (
        <Card>
          <EmptyState
            icon={<FileSpreadsheet className="size-5" />}
            title="Upload your first spreadsheet"
            description={can("editor") ? "Drop in an Excel or CSV file and we'll build a dashboard from it automatically." : "An editor or admin needs to upload data before dashboards appear here."}
            action={can("editor") && <Link to={p("/upload")}><Button variant="primary">Upload a file</Button></Link>}
          />
        </Card>
      ) : (
        <div className="grid gap-6 lg:grid-cols-3">
          <div className="space-y-6 lg:col-span-2">
            <Card>
              <CardHeader title="Recent dashboards" actions={<Link to={p("/dashboards")} className="text-[12px] text-ink-3 hover:text-ink">View all</Link>} />
              {db.isLoading ? <div className="p-4"><SkeletonRows rows={3} /></div> : db.error ? <ErrorState error={db.error} compact /> : (
                <ul className="divide-y divide-line">
                  {db.data!.dashboards.slice(0, 6).map((d) => (
                    <li key={d.id}>
                      <Link to={p(`/dashboards/${d.id}`)} className="flex items-center gap-3 px-4 py-3 hover:bg-subtle">
                        <LayoutDashboard className="size-4 text-ink-3" aria-hidden />
                        <div className="min-w-0 flex-1">
                          <div className="truncate text-[13px] font-medium">{d.name}</div>
                          <div className="text-[12px] text-ink-3">{d.dataset_name} · {d.widget_count} widgets · updated {timeAgo(d.updated_at)}</div>
                        </div>
                        {!d.is_published && <Badge>Draft</Badge>}
                      </Link>
                    </li>
                  ))}
                  {db.data!.dashboards.length === 0 && <li className="px-4 py-6 text-[13px] text-ink-3">No dashboards yet.</li>}
                </ul>
              )}
            </Card>
            <Card>
              <CardHeader title="Datasets" actions={<Link to={p("/datasets")} className="text-[12px] text-ink-3 hover:text-ink">View all</Link>} />
              {ds.isLoading ? <div className="p-4"><SkeletonRows rows={3} /></div> : (
                <ul className="divide-y divide-line">
                  {ds.data?.datasets.slice(0, 5).map((d) => (
                    <li key={d.id}>
                      <Link to={p(`/datasets/${d.id}`)} className="flex items-center gap-3 px-4 py-3 hover:bg-subtle">
                        <Database className="size-4 text-ink-3" aria-hidden />
                        <div className="min-w-0 flex-1">
                          <div className="truncate text-[13px] font-medium">{d.name}</div>
                          <div className="text-[12px] text-ink-3">
                            {d.current_version ? `${formatNumber(d.current_version.row_count, { compact: false })} rows · v${d.current_version.version_number} · ${timeAgo(d.current_version.completed_at)}` : "Processing…"}
                          </div>
                        </div>
                        <DatasetStatus d={d} />
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>
          <div className="space-y-6">
            <Card>
              <CardHeader title="Alerts" actions={<Link to={p("/alerts")} className="text-[12px] text-ink-3 hover:text-ink">Manage</Link>} />
              <div className="p-4 text-[13px]">
                {al.isLoading ? <SkeletonRows rows={2} /> : triggered.length ? (
                  <ul className="space-y-2">
                    {triggered.map((a) => (
                      <li key={a.id} className="flex items-center gap-2"><Badge tone="critical">Triggered</Badge><span className="truncate">{a.name}</span></li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-ink-3">{al.data?.alerts.length ? `All ${al.data.alerts.length} alerts are OK.` : "No alerts configured."}</p>
                )}
              </div>
            </Card>
            <Card className="p-4">
              <h3 className="text-[13px] font-semibold">Quick actions</h3>
              <div className="mt-3 grid gap-2">
                {can("editor") && <Link to={p("/upload")}><Button className="w-full justify-start" icon={<Upload className="size-3.5" />}>Upload or refresh data</Button></Link>}
                <Link to={p("/alerts")}><Button className="w-full justify-start" icon={<Bell className="size-3.5" />}>Set up an alert</Button></Link>
                <Link to={p("/reports")}><Button className="w-full justify-start" icon={<CalendarClock className="size-3.5" />}>Schedule a report</Button></Link>
              </div>
            </Card>
          </div>
        </div>
      )}
    </PageContainer>
  );
}

function greeting() {
  const h = new Date().getHours();
  return h < 12 ? "morning" : h < 18 ? "afternoon" : "evening";
}

export function DatasetStatus({ d }: { d: Dataset }) {
  const lv = d.latest_version;
  if (lv && lv.status === "failed" && lv.id !== d.current_version?.id) return <Badge tone="critical">Last update failed</Badge>;
  if (lv && lv.status === "needs_mapping") return <Badge tone="warning">Needs column mapping</Badge>;
  if (lv && (lv.status === "processing" || lv.status === "pending")) return <Badge tone="accent">Processing</Badge>;
  if (d.status === "ready") return <Badge tone="good">Ready</Badge>;
  if (d.status === "failed") return <Badge tone="critical">Failed</Badge>;
  return <Badge>{d.status}</Badge>;
}

/* ------------------------------------------------------------------ dashboards list */

export function DashboardsPage() {
  const orgId = useOrgId();
  const p = useOrgPath();
  const nav = useNavigate();
  const { can } = useRole();
  const [create, setCreate] = useState(false);
  const [name, setName] = useState("");
  const [dsId, setDsId] = useState("");
  const [q, setQ] = useState("");
  const db = useQuery<{ dashboards: Dashboard[] }>({ queryKey: ["dashboards", orgId], queryFn: () => api(`/api/orgs/${orgId}/dashboards`) });
  const ds = useQuery<{ datasets: Dataset[] }>({ queryKey: ["datasets", orgId], queryFn: () => api(`/api/orgs/${orgId}/datasets`), enabled: create });
  const m = useMutation({
    mutationFn: (auto: boolean) =>
      auto
        ? api<{ dashboard: Dashboard }>(`/api/orgs/${orgId}/datasets/${dsId}/generate-dashboard`, { body: { name: name || undefined } })
        : api<{ dashboard: Dashboard }>(`/api/orgs/${orgId}/dashboards`, { body: { name: name || "Untitled dashboard", dataset_id: dsId } }),
    onSuccess: (r) => {
      queryClient.invalidateQueries({ queryKey: ["dashboards", orgId] });
      nav(p(`/dashboards/${r.dashboard.id}?edit=1`));
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const list = (db.data?.dashboards ?? []).filter((d) => !q || d.name.toLowerCase().includes(q.toLowerCase()) || d.dataset_name.toLowerCase().includes(q.toLowerCase()));
  return (
    <PageContainer>
      <PageHeader title="Dashboards" description="Published dashboards are visible to everyone in the organization." actions={can("editor") && <Button variant="primary" icon={<Plus className="size-3.5" />} onClick={() => setCreate(true)}>New dashboard</Button>} />
      <div className="mb-4"><Input aria-label="Search dashboards" placeholder="Search dashboards…" value={q} onChange={(e) => setQ(e.target.value)} className="max-w-xs" /></div>
      {db.isLoading ? <SkeletonRows rows={5} /> : db.error ? <ErrorState error={db.error} onRetry={() => db.refetch()} /> : list.length === 0 ? (
        <Card><EmptyState icon={<LayoutDashboard className="size-5" />} title={q ? "No matching dashboards" : "No dashboards yet"} description={q ? "Try a different search." : "Dashboards are created automatically when you upload data."} action={!q && can("editor") && <Link to={p("/upload")}><Button variant="primary">Upload data</Button></Link>} /></Card>
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {list.map((d) => (
            <Link key={d.id} to={p(`/dashboards/${d.id}`)} className="group rounded-[var(--radius-card)] border border-line bg-panel p-4 transition-shadow hover:shadow-[var(--shadow-pop)]">
              <div className="flex items-start justify-between gap-2">
                <LayoutDashboard className="size-5 text-ink-3" aria-hidden />
                <div className="flex gap-1.5">
                  {d.auto_generated && <Badge tone="accent">Auto</Badge>}
                  {!d.is_published ? <Badge>Draft</Badge> : d.has_unpublished_changes && can("editor") ? <Badge tone="warning">Unpublished edits</Badge> : null}
                </div>
              </div>
              <h3 className="mt-3 truncate text-[14px] font-semibold group-hover:underline">{d.name}</h3>
              <p className="mt-0.5 truncate text-[12px] text-ink-3">{d.dataset_name}</p>
              <p className="mt-3 text-[12px] text-ink-3">{d.widget_count ?? 0} widgets · updated {timeAgo(d.updated_at)}</p>
            </Link>
          ))}
        </div>
      )}
      <Modal open={create} onClose={() => setCreate(false)} title="New dashboard" footer={<>
        <Button onClick={() => setCreate(false)}>Cancel</Button>
        <Button disabled={!dsId} loading={m.isPending && m.variables === false} onClick={() => m.mutate(false)}>Start blank</Button>
        <Button variant="primary" disabled={!dsId} loading={m.isPending && m.variables === true} icon={<Wand2 className="size-3.5" />} onClick={() => m.mutate(true)}>Generate automatically</Button>
      </>}>
        <div className="space-y-4">
          <Field label="Dataset">{(id) => (
            <Select id={id} value={dsId} onChange={(e) => setDsId(e.target.value)}>
              <option value="">Choose a dataset…</option>
              {ds.data?.datasets.filter((d) => d.current_version).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
            </Select>
          )}</Field>
          <Field label="Name (optional)">{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} />}</Field>
        </div>
      </Modal>
    </PageContainer>
  );
}

export function NotFoundPage() {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-3 p-8 text-center">
      <h1 className="text-[20px] font-semibold">Page not found</h1>
      <p className="text-[13px] text-ink-3">The page you're looking for doesn't exist or you don't have access.</p>
      <Link to="/app"><Button>Go to your workspace</Button></Link>
    </div>
  );
}

export function RootRedirect() {
  return <Navigate to="/app" replace />;
}
