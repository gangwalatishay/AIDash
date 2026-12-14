import { useMutation, useQuery } from "@tanstack/react-query";
import { Bell, CalendarClock, Play, Plus, Send, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { PageContainer } from "../components/AppShell";
import { Badge, Button, Callout, Card, ConfirmDialog, EmptyState, ErrorState, Field, IconButton, Input, Modal, PageHeader, Segmented, Select, SkeletonRows, Tabs, Toggle, toast } from "../components/ui";
import { api, errorMessage } from "../lib/api";
import { formatDateTime, formatNumber, NUMERIC_TYPES, timeAgo, TIME_TYPES } from "../lib/format";
import { queryClient, useOrg, useOrgId, useOrgPath, useRole } from "../lib/session";
import type { Alert, Dashboard, Dataset, Schedule } from "../lib/types";

interface Delivery { id: string; kind: string; channel: string; target: string; subject: string; status: string; attempts: number; error: string | null; created_at: string; sent_at: string | null }

function DeliveryStatus({ s }: { s: string }) {
  const tone = s === "sent" ? "good" : s === "failed" ? "critical" : s === "skipped" ? "neutral" : "accent";
  return <Badge tone={tone}>{s}</Badge>;
}

function emailList(v: string): string[] {
  return v.split(/[\s,;]+/).map((x) => x.trim()).filter(Boolean);
}

function ChannelFields({ emails, setEmails, slack, setSlack, hasSlack, admins, setAdmins }: { emails: string; setEmails: (v: string) => void; slack: string; setSlack: (v: string) => void; hasSlack?: boolean; admins?: boolean; setAdmins?: (v: boolean) => void }) {
  const caps = useOrg().data?.capabilities;
  return (
    <div className="space-y-3">
      {caps && !caps.email && <Callout tone="warning">Email delivery isn't configured on this server (SMTP_HOST), so email notifications will be recorded as skipped. Slack webhooks still work.</Callout>}
      <Field label="Email recipients" hint="Separate addresses with commas.">{(id) => <Input id={id} value={emails} onChange={(e) => setEmails(e.target.value)} placeholder="ops@example.com, cfo@example.com" />}</Field>
      <Field label="Slack incoming webhook (optional)" hint={hasSlack ? "A webhook is saved (encrypted). Leave empty to keep it." : "Stored encrypted. Must start with https://hooks.slack.com/"}>
        {(id) => <Input id={id} type="url" value={slack} onChange={(e) => setSlack(e.target.value)} placeholder="https://hooks.slack.com/services/…" />}
      </Field>
      {setAdmins && <label className="flex items-center justify-between text-[13px]">Also notify all organization admins<Toggle label="Notify admins" checked={!!admins} onChange={setAdmins} /></label>}
    </div>
  );
}

/* ------------------------------------------------------------------ alerts */

function AlertEditor({ alert, onClose }: { alert: Alert | null; onClose: () => void }) {
  const orgId = useOrgId();
  const datasets = useQuery<{ datasets: Dataset[] }>({ queryKey: ["datasets", orgId], queryFn: () => api(`/api/orgs/${orgId}/datasets`) });
  const [name, setName] = useState(alert?.name ?? "");
  const [dsId, setDsId] = useState(alert?.dataset_id ?? "");
  const ds = useQuery<{ dataset: Dataset }>({ queryKey: ["dataset", orgId, dsId], queryFn: () => api(`/api/orgs/${orgId}/datasets/${dsId}`), enabled: !!dsId });
  const [measure, setMeasure] = useState(alert ? (alert.metric.calc ? `calc:${alert.metric.calc}` : alert.metric.field ? `field:${alert.metric.field}` : "count") : "");
  const [agg, setAgg] = useState(alert?.metric.agg ?? "sum");
  const [type, setType] = useState<"threshold" | "change">(alert?.condition.type === "change" ? "change" : "threshold");
  const [op, setOp] = useState(alert?.condition.op ?? "lt");
  const [threshold, setThreshold] = useState(alert?.condition.threshold != null ? String(alert.condition.threshold) : "");
  const [direction, setDirection] = useState(alert?.condition.direction ?? "drop");
  const [pct, setPct] = useState(alert?.condition.pct != null ? String(alert.condition.pct) : "20");
  const [timeField, setTimeField] = useState(alert?.metric.time_field ?? "");
  const [period, setPeriod] = useState(alert?.metric.period ?? "month");
  const [emails, setEmails] = useState((alert?.channels.emails ?? []).join(", "));
  const [slack, setSlack] = useState("");
  const [admins, setAdmins] = useState(alert?.channels.notify_admins ?? false);
  const schema = ds.data?.dataset.current_version?.schema ?? [];
  const calcs = (ds.data?.dataset.calculated_fields ?? []).filter((c) => c.kind === "aggregate");
  const numeric = schema.filter((c) => NUMERIC_TYPES.has(c.type));
  const dates = schema.filter((c) => TIME_TYPES.has(c.type));

  const body = () => {
    const metric: Record<string, unknown> = measure === "count" ? { agg: "count" } : measure.startsWith("calc:") ? { calc: measure.slice(5) } : { field: measure.slice(6), agg };
    if (timeField) Object.assign(metric, { time_field: timeField, period });
    const condition = type === "threshold" ? { type: "threshold", op, threshold: Number(threshold) } : { type: "change", direction, pct: Number(pct) };
    return { name, dataset_id: dsId, metric, condition, channels: { emails: emailList(emails), slack_webhook_url: slack || null, notify_admins: admins }, enabled: alert?.enabled ?? true };
  };
  const save = useMutation({
    mutationFn: () => (alert ? api<{ alert: Alert; evaluation: { message: string; triggered: boolean } }>(`/api/orgs/${orgId}/alerts/${alert.id}`, { method: "PATCH", body: body() }) : api<{ alert: Alert; evaluation: { message: string; triggered: boolean } }>(`/api/orgs/${orgId}/alerts`, { body: body() })),
    onSuccess: (r) => {
      queryClient.invalidateQueries({ queryKey: ["alerts", orgId] });
      toast.success(`Alert saved. Right now: ${r.evaluation.message}`);
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const ready = name.trim() && dsId && measure && (type === "threshold" ? threshold !== "" && !isNaN(Number(threshold)) : timeField && Number(pct) > 0);
  return (
    <Modal open onClose={onClose} title={alert ? "Edit alert" : "New alert"} description="Alerts are checked every time the dataset gets new data, and on a regular schedule." width="max-w-xl" footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" disabled={!ready} loading={save.isPending} onClick={() => save.mutate()}>Save alert</Button>
    </>}>
      <div className="space-y-4">
        <Field label="Name">{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} placeholder="Monthly revenue below target" autoFocus />}</Field>
        <Field label="Dataset">{(id) => (
          <Select id={id} value={dsId} onChange={(e) => { setDsId(e.target.value); setMeasure(""); setTimeField(""); }}>
            <option value="">Choose…</option>
            {datasets.data?.datasets.filter((d) => d.current_version).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
          </Select>
        )}</Field>
        {dsId && (
          <>
            <div className="grid grid-cols-[1fr_140px] gap-2">
              <Field label="Metric">{(id) => (
                <Select id={id} value={measure} onChange={(e) => setMeasure(e.target.value)}>
                  <option value="">Choose…</option>
                  <option value="count">Row count</option>
                  <optgroup label="Columns">{numeric.map((c) => <option key={c.name} value={`field:${c.name}`}>{c.name}</option>)}</optgroup>
                  {calcs.length > 0 && <optgroup label="Calculated metrics">{calcs.map((c) => <option key={c.id} value={`calc:${c.name}`}>{c.name}</option>)}</optgroup>}
                </Select>
              )}</Field>
              {measure.startsWith("field:") && <Field label="Aggregation">{(id) => <Select id={id} value={agg} onChange={(e) => setAgg(e.target.value)}><option value="sum">Sum</option><option value="avg">Average</option><option value="min">Minimum</option><option value="max">Maximum</option><option value="median">Median</option></Select>}</Field>}
            </div>
            <div className="grid grid-cols-2 gap-2">
              <Field label="Evaluate per period (optional)">{(id) => <Select id={id} value={timeField} onChange={(e) => setTimeField(e.target.value)}><option value="">Whole dataset</option>{dates.map((c) => <option key={c.name} value={c.name}>Latest period of {c.name}</option>)}</Select>}</Field>
              {timeField && <Field label="Period">{(id) => <Select id={id} value={period} onChange={(e) => setPeriod(e.target.value)}><option value="day">Day</option><option value="week">Week</option><option value="month">Month</option><option value="quarter">Quarter</option></Select>}</Field>}
            </div>
            <Segmented label="Condition type" value={type} onChange={setType} options={[{ id: "threshold", label: "Crosses a value" }, { id: "change", label: "Changes vs previous period" }]} />
            {type === "threshold" ? (
              <div className="grid grid-cols-[160px_1fr] gap-2">
                <Select aria-label="Comparison" value={op} onChange={(e) => setOp(e.target.value)}><option value="lt">Falls below</option><option value="lte">At or below</option><option value="gt">Rises above</option><option value="gte">At or above</option></Select>
                <Input aria-label="Threshold" type="number" value={threshold} onChange={(e) => setThreshold(e.target.value)} placeholder="100000" />
              </div>
            ) : (
              <>
                <div className="grid grid-cols-[160px_1fr] gap-2">
                  <Select aria-label="Direction" value={direction} onChange={(e) => setDirection(e.target.value)}><option value="drop">Drops by</option><option value="rise">Rises by</option></Select>
                  <div className="flex items-center gap-2"><Input aria-label="Percent change" type="number" min={1} max={1000} value={pct} onChange={(e) => setPct(e.target.value)} /><span className="text-[13px] text-ink-3">%</span></div>
                </div>
                {!timeField && <p className="text-[12px] text-warning">Choose a date field above — change alerts compare the latest period with the previous one.</p>}
              </>
            )}
          </>
        )}
        <ChannelFields emails={emails} setEmails={setEmails} slack={slack} setSlack={setSlack} hasSlack={alert?.channels.slack} admins={admins} setAdmins={setAdmins} />
      </div>
    </Modal>
  );
}

function AlertHistory({ alert, onClose }: { alert: Alert; onClose: () => void }) {
  const orgId = useOrgId();
  const q = useQuery<{ events: { id: string; state: string; value: number | null; comparison_value: number | null; message: string; created_at: string }[]; deliveries: Delivery[] }>({
    queryKey: ["alert-events", alert.id],
    queryFn: () => api(`/api/orgs/${orgId}/alerts/${alert.id}/events`),
  });
  return (
    <Modal open onClose={onClose} title={`History · ${alert.name}`} width="max-w-2xl">
      {q.isLoading ? <SkeletonRows rows={5} /> : q.error ? <ErrorState error={q.error} compact /> : (
        <div className="space-y-5">
          <div>
            <h3 className="mb-2 text-[13px] font-semibold">State changes</h3>
            {!q.data!.events.length ? <p className="text-[13px] text-ink-3">The alert hasn't changed state yet.</p> : (
              <ul className="divide-y divide-line text-[13px]">
                {q.data!.events.map((e) => (
                  <li key={e.id} className="flex items-center gap-3 py-2">
                    <Badge tone={e.state === "triggered" ? "critical" : e.state === "ok" ? "good" : "warning"}>{e.state}</Badge>
                    <span className="flex-1">{e.message}</span>
                    <span className="text-[12px] text-ink-3">{formatDateTime(e.created_at)}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div>
            <h3 className="mb-2 text-[13px] font-semibold">Notifications</h3>
            {!q.data!.deliveries.length ? <p className="text-[13px] text-ink-3">No notifications sent yet.</p> : (
              <ul className="divide-y divide-line text-[13px]">
                {q.data!.deliveries.map((d) => (
                  <li key={d.id} className="flex items-center gap-3 py-2">
                    <DeliveryStatus s={d.status} />
                    <span className="w-14 text-[12px] text-ink-3">{d.channel}</span>
                    <span className="min-w-0 flex-1 truncate" title={d.error ?? d.target}>{d.target}{d.error ? ` — ${d.error}` : ""}</span>
                    <span className="text-[12px] text-ink-3">{timeAgo(d.created_at)}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}
    </Modal>
  );
}

export function AlertsPage() {
  const orgId = useOrgId();
  const p = useOrgPath();
  const { can } = useRole();
  const q = useQuery<{ alerts: Alert[] }>({ queryKey: ["alerts", orgId], queryFn: () => api(`/api/orgs/${orgId}/alerts`) });
  const ds = useQuery<{ datasets: Dataset[] }>({ queryKey: ["datasets", orgId], queryFn: () => api(`/api/orgs/${orgId}/datasets`) });
  const dsName = useMemo(() => Object.fromEntries((ds.data?.datasets ?? []).map((d) => [d.id, d.name])), [ds.data]);
  const [edit, setEdit] = useState<Alert | "new" | null>(null);
  const [history, setHistory] = useState<Alert | null>(null);
  const [del, setDel] = useState<Alert | null>(null);
  const inv = () => queryClient.invalidateQueries({ queryKey: ["alerts", orgId] });
  const toggle = useMutation({
    mutationFn: (a: Alert) => api(`/api/orgs/${orgId}/alerts/${a.id}`, { method: "PATCH", body: { name: a.name, dataset_id: a.dataset_id, dashboard_id: a.dashboard_id, metric: a.metric, condition: a.condition, channels: { emails: a.channels.emails, notify_admins: a.channels.notify_admins }, enabled: !a.enabled } }),
    onSuccess: inv,
    onError: (e) => toast.error(errorMessage(e)),
  });
  const test = useMutation({
    mutationFn: (a: Alert) => api<{ evaluation: { message: string; triggered: boolean }; notifications_queued?: number }>(`/api/orgs/${orgId}/alerts/${a.id}/test`, { body: { send: true } }),
    onSuccess: (r) => { inv(); toast.info(`${r.evaluation.message}${r.notifications_queued != null ? ` · ${r.notifications_queued} test notification${r.notifications_queued === 1 ? "" : "s"} queued` : ""}`); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: (a: Alert) => api(`/api/orgs/${orgId}/alerts/${a.id}`, { method: "DELETE" }),
    onSuccess: () => { setDel(null); inv(); toast.success("Alert deleted."); },
  });
  const describe = (a: Alert) => {
    const m = a.metric.calc ?? (a.metric.field ? `${a.metric.agg ?? "sum"} of ${a.metric.field}` : "Row count");
    const per = a.metric.time_field ? ` (latest ${a.metric.period})` : "";
    const c = a.condition.type === "change" ? `${a.condition.direction === "drop" ? "drops" : "rises"} by ${a.condition.pct}% vs previous ${a.metric.period}` : `${{ lt: "falls below", lte: "is at or below", gt: "rises above", gte: "is at or above" }[a.condition.op ?? "lt"]} ${formatNumber(a.condition.threshold, {})}`;
    return `${m}${per} ${c}`;
  };
  return (
    <PageContainer>
      <PageHeader title="Alerts" description="Get notified when a metric crosses a threshold or changes sharply." actions={can("editor") && <Button variant="primary" icon={<Plus className="size-3.5" />} onClick={() => setEdit("new")}>New alert</Button>} />
      {q.isLoading ? <SkeletonRows rows={5} /> : q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : !q.data!.alerts.length ? (
        <Card><EmptyState icon={<Bell className="size-5" />} title="No alerts yet" description="For example: notify me when monthly revenue falls below $100k." action={can("editor") && <Button variant="primary" onClick={() => setEdit("new")}>Create an alert</Button>} /></Card>
      ) : (
        <Card>
          <ul className="divide-y divide-line">
            {q.data!.alerts.map((a) => (
              <li key={a.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                <Badge tone={!a.enabled ? "neutral" : a.state === "triggered" ? "critical" : a.state === "ok" ? "good" : a.state === "error" ? "warning" : "neutral"}>{!a.enabled ? "Paused" : a.state === "unknown" ? "Not checked" : a.state === "ok" ? "OK" : a.state}</Badge>
                <div className="min-w-0 flex-1">
                  <div className="truncate text-[13px] font-medium">{a.name}</div>
                  <div className="truncate text-[12px] text-ink-3">
                    <Link className="hover:underline" to={p(`/datasets/${a.dataset_id}`)}>{dsName[a.dataset_id] ?? "Dataset"}</Link> · {describe(a)}
                  </div>
                  <div className="text-[12px] text-ink-3">
                    {a.last_value != null && <>Current value {formatNumber(a.last_value, {})} · </>}checked {timeAgo(a.last_evaluated_at)} · {[a.channels.emails.length ? `${a.channels.emails.length} email` : "", a.channels.slack ? "Slack" : "", a.channels.notify_admins ? "admins" : ""].filter(Boolean).join(", ") || "no recipients"}
                  </div>
                </div>
                <div className="flex items-center gap-1.5">
                  <Button size="sm" variant="ghost" onClick={() => setHistory(a)}>History</Button>
                  {can("editor") && <>
                    <Button size="sm" variant="ghost" icon={<Send className="size-3.5" />} loading={test.isPending && test.variables?.id === a.id} onClick={() => test.mutate(a)}>Test</Button>
                    <Button size="sm" variant="ghost" onClick={() => setEdit(a)}>Edit</Button>
                    <Toggle label={a.enabled ? "Pause alert" : "Resume alert"} checked={a.enabled} onChange={() => toggle.mutate(a)} />
                    <IconButton label={`Delete ${a.name}`} onClick={() => setDel(a)}><Trash2 className="size-3.5" /></IconButton>
                  </>}
                </div>
              </li>
            ))}
          </ul>
        </Card>
      )}
      <Notifications kind="alert" />
      {edit && <AlertEditor alert={edit === "new" ? null : edit} onClose={() => setEdit(null)} />}
      {history && <AlertHistory alert={history} onClose={() => setHistory(null)} />}
      <ConfirmDialog open={!!del} onClose={() => setDel(null)} onConfirm={() => del && remove.mutate(del)} loading={remove.isPending} danger title={`Delete “${del?.name}”?`} confirmLabel="Delete alert" />
    </PageContainer>
  );
}

function Notifications({ kind }: { kind: "alert" | "report" }) {
  const orgId = useOrgId();
  const { can } = useRole();
  const q = useQuery<{ deliveries: Delivery[] }>({ queryKey: ["notifications", orgId, kind], queryFn: () => api(`/api/orgs/${orgId}/notifications?kind=${kind}`), enabled: can("editor") });
  if (!can("editor") || !q.data?.deliveries.length) return null;
  return (
    <div className="mt-8">
      <h2 className="mb-3 text-[15px] font-semibold">Recent deliveries</h2>
      <Card>
        <ul className="divide-y divide-line text-[13px]">
          {q.data.deliveries.slice(0, 15).map((d) => (
            <li key={d.id} className="flex items-center gap-3 px-4 py-2">
              <DeliveryStatus s={d.status} />
              <span className="w-14 text-[12px] text-ink-3">{d.channel}</span>
              <span className="min-w-0 flex-1 truncate" title={d.subject}>{d.subject}</span>
              <span className="hidden truncate text-[12px] text-ink-3 sm:block" title={d.error ?? ""}>{d.error ?? d.target}</span>
              <span className="shrink-0 text-[12px] text-ink-3">{timeAgo(d.created_at)}</span>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}

/* ------------------------------------------------------------------ scheduled reports */

const PRESETS = [
  { id: "daily", label: "Every day at 08:00", cron: "0 8 * * *" },
  { id: "weekdays", label: "Weekdays at 08:00", cron: "0 8 * * 1-5" },
  { id: "weekly", label: "Mondays at 08:00", cron: "0 8 * * 1" },
  { id: "monthly", label: "1st of the month at 08:00", cron: "0 8 1 * *" },
];

function describeCron(cron: string) {
  return PRESETS.find((p) => p.cron === cron)?.label ?? `Custom: ${cron}`;
}

function timezones(): string[] {
  try {
    return (Intl as any).supportedValuesOf("timeZone") as string[];
  } catch {
    return ["UTC"];
  }
}

function ScheduleEditor({ schedule, onClose }: { schedule: Schedule | null; onClose: () => void }) {
  const orgId = useOrgId();
  const dashboards = useQuery<{ dashboards: Dashboard[] }>({ queryKey: ["dashboards", orgId], queryFn: () => api(`/api/orgs/${orgId}/dashboards`) });
  const [name, setName] = useState(schedule?.name ?? "");
  const [dash, setDash] = useState(schedule?.dashboard_id ?? "");
  const initialPreset = PRESETS.find((p) => p.cron === schedule?.cron)?.id ?? (schedule ? "custom" : "weekly");
  const [preset, setPreset] = useState(initialPreset);
  const [cron, setCron] = useState(schedule?.cron ?? "0 8 * * 1");
  const [tz, setTz] = useState(schedule?.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone ?? "UTC");
  const [format, setFormat] = useState<"pdf" | "pptx">(schedule?.format === "pptx" ? "pptx" : "pdf");
  const [emails, setEmails] = useState((schedule?.channels.emails ?? []).join(", "));
  const [slack, setSlack] = useState("");
  const tzs = useMemo(timezones, []);
  const effective = preset === "custom" ? cron : PRESETS.find((p) => p.id === preset)!.cron;
  const save = useMutation({
    mutationFn: () => {
      const body = { name, dashboard_id: dash, cron: effective, timezone: tz, format, filters: schedule?.filters ?? [], channels: { emails: emailList(emails), slack_webhook_url: slack || null }, enabled: schedule?.enabled ?? true };
      return schedule ? api(`/api/orgs/${orgId}/schedules/${schedule.id}`, { method: "PATCH", body }) : api(`/api/orgs/${orgId}/schedules`, { body });
    },
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ["schedules", orgId] }); toast.success("Schedule saved."); onClose(); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const published = dashboards.data?.dashboards.filter((d) => d.is_published) ?? [];
  return (
    <Modal open onClose={onClose} title={schedule ? "Edit scheduled report" : "New scheduled report"} width="max-w-xl" footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" disabled={!name.trim() || !dash || !effective.trim() || (!emailList(emails).length && !slack && !schedule?.channels.slack)} loading={save.isPending} onClick={() => save.mutate()}>Save schedule</Button>
    </>}>
      <div className="space-y-4">
        <Field label="Name">{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} placeholder="Weekly sales summary" autoFocus />}</Field>
        <Field label="Dashboard" hint="Only published dashboards can be scheduled.">{(id) => (
          <Select id={id} value={dash} onChange={(e) => setDash(e.target.value)}>
            <option value="">Choose…</option>
            {published.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
          </Select>
        )}</Field>
        <div className="grid grid-cols-2 gap-2">
          <Field label="When">{(id) => (
            <Select id={id} value={preset} onChange={(e) => setPreset(e.target.value)}>
              {PRESETS.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
              <option value="custom">Custom (cron)…</option>
            </Select>
          )}</Field>
          <Field label="Time zone">{(id) => <Select id={id} value={tz} onChange={(e) => setTz(e.target.value)}>{tzs.map((t) => <option key={t} value={t}>{t}</option>)}</Select>}</Field>
        </div>
        {preset === "custom" && <Field label="Cron expression" hint="minute hour day-of-month month day-of-week, e.g. 30 7 * * 1-5">{(id) => <Input id={id} className="font-mono" value={cron} onChange={(e) => setCron(e.target.value)} />}</Field>}
        <Segmented label="Format" value={format} onChange={setFormat} options={[{ id: "pdf", label: "PDF" }, { id: "pptx", label: "PowerPoint" }]} />
        <ChannelFields emails={emails} setEmails={setEmails} slack={slack} setSlack={setSlack} hasSlack={schedule?.channels.slack} />
      </div>
    </Modal>
  );
}

function RunHistory({ s, onClose }: { s: Schedule; onClose: () => void }) {
  const orgId = useOrgId();
  const q = useQuery<{ runs: { id: string; status: string; attempts: number; error: string | null; scheduled_for: string; started_at: string | null; finished_at: string | null }[] }>({
    queryKey: ["schedule-runs", s.id],
    queryFn: () => api(`/api/orgs/${orgId}/schedules/${s.id}/runs`),
    refetchInterval: (qq) => (qq.state.data?.runs.some((r) => r.status === "pending" || r.status === "running") ? 2000 : false),
  });
  return (
    <Modal open onClose={onClose} title={`Runs · ${s.name}`} width="max-w-xl">
      {q.isLoading ? <SkeletonRows rows={4} /> : !q.data?.runs.length ? <p className="text-[13px] text-ink-3">No runs yet.</p> : (
        <ul className="divide-y divide-line text-[13px]">
          {q.data.runs.map((r) => (
            <li key={r.id} className="flex items-center gap-3 py-2">
              <Badge tone={r.status === "success" ? "good" : r.status === "failed" ? "critical" : "accent"}>{r.status}</Badge>
              <span className="flex-1">{formatDateTime(r.scheduled_for)}{r.attempts > 1 ? ` · ${r.attempts} attempts` : ""}</span>
              {r.error && <span className="max-w-[50%] truncate text-[12px] text-critical" title={r.error}>{r.error}</span>}
            </li>
          ))}
        </ul>
      )}
    </Modal>
  );
}

export function ReportsPage() {
  const orgId = useOrgId();
  const p = useOrgPath();
  const { can } = useRole();
  const q = useQuery<{ schedules: Schedule[] }>({ queryKey: ["schedules", orgId], queryFn: () => api(`/api/orgs/${orgId}/schedules`) });
  const dashboards = useQuery<{ dashboards: Dashboard[] }>({ queryKey: ["dashboards", orgId], queryFn: () => api(`/api/orgs/${orgId}/dashboards`) });
  const dName = useMemo(() => Object.fromEntries((dashboards.data?.dashboards ?? []).map((d) => [d.id, d.name])), [dashboards.data]);
  const [edit, setEdit] = useState<Schedule | "new" | null>(null);
  const [runs, setRuns] = useState<Schedule | null>(null);
  const [del, setDel] = useState<Schedule | null>(null);
  const [tab, setTab] = useState<"schedules" | "deliveries">("schedules");
  const inv = () => queryClient.invalidateQueries({ queryKey: ["schedules", orgId] });
  const run = useMutation({
    mutationFn: (s: Schedule) => api(`/api/orgs/${orgId}/schedules/${s.id}/run`, { method: "POST" }),
    onSuccess: (_, s) => { toast.success("Report queued. It will be delivered shortly."); setRuns(s); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const toggle = useMutation({
    mutationFn: (s: Schedule) => api(`/api/orgs/${orgId}/schedules/${s.id}`, { method: "PATCH", body: { name: s.name, dashboard_id: s.dashboard_id, cron: s.cron, timezone: s.timezone, format: s.format, filters: s.filters, channels: { emails: s.channels.emails }, enabled: !s.enabled } }),
    onSuccess: inv,
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: (s: Schedule) => api(`/api/orgs/${orgId}/schedules/${s.id}`, { method: "DELETE" }),
    onSuccess: () => { setDel(null); inv(); },
  });
  return (
    <PageContainer>
      <PageHeader title="Scheduled reports" description="Deliver dashboard snapshots as PDF or PowerPoint by email or Slack." actions={can("editor") && <Button variant="primary" icon={<Plus className="size-3.5" />} onClick={() => setEdit("new")}>New schedule</Button>} />
      {can("editor") && <div className="mb-4"><Tabs tabs={[{ id: "schedules", label: "Schedules" }, { id: "deliveries", label: "Delivery log" }]} value={tab} onChange={setTab} /></div>}
      {tab === "deliveries" ? <Notifications kind="report" /> : q.isLoading ? <SkeletonRows rows={4} /> : q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : !q.data!.schedules.length ? (
        <Card><EmptyState icon={<CalendarClock className="size-5" />} title="No scheduled reports" description="Send a dashboard to your team every Monday morning, or at month end." action={can("editor") && <Button variant="primary" onClick={() => setEdit("new")}>Schedule a report</Button>} /></Card>
      ) : (
        <Card>
          <ul className="divide-y divide-line">
            {q.data!.schedules.map((s) => (
              <li key={s.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                <CalendarClock className="size-4 text-ink-3" aria-hidden />
                <div className="min-w-0 flex-1">
                  <div className="truncate text-[13px] font-medium">{s.name} {!s.enabled && <Badge>Paused</Badge>}</div>
                  <div className="truncate text-[12px] text-ink-3"><Link className="hover:underline" to={p(`/dashboards/${s.dashboard_id}`)}>{dName[s.dashboard_id] ?? "Dashboard"}</Link> · {describeCron(s.cron)} ({s.timezone}) · {s.format.toUpperCase()}</div>
                  <div className="text-[12px] text-ink-3">{s.enabled && s.next_run_at ? `Next ${formatDateTime(s.next_run_at)}` : "Not scheduled"} · last {s.last_run_at ? timeAgo(s.last_run_at) : "never"}</div>
                </div>
                <div className="flex items-center gap-1.5">
                  <Button size="sm" variant="ghost" onClick={() => setRuns(s)}>Runs</Button>
                  {can("editor") && <>
                    <Button size="sm" variant="ghost" icon={<Play className="size-3.5" />} loading={run.isPending && run.variables?.id === s.id} onClick={() => run.mutate(s)}>Send now</Button>
                    <Button size="sm" variant="ghost" onClick={() => setEdit(s)}>Edit</Button>
                    <Toggle label={s.enabled ? "Pause schedule" : "Resume schedule"} checked={s.enabled} onChange={() => toggle.mutate(s)} />
                    <IconButton label={`Delete ${s.name}`} onClick={() => setDel(s)}><Trash2 className="size-3.5" /></IconButton>
                  </>}
                </div>
              </li>
            ))}
          </ul>
        </Card>
      )}
      {edit && <ScheduleEditor schedule={edit === "new" ? null : edit} onClose={() => setEdit(null)} />}
      {runs && <RunHistory s={runs} onClose={() => setRuns(null)} />}
      <ConfirmDialog open={!!del} onClose={() => setDel(null)} onConfirm={() => del && remove.mutate(del)} loading={remove.isPending} danger title={`Delete “${del?.name}”?`} confirmLabel="Delete schedule" />
    </PageContainer>
  );
}
