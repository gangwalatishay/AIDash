import { useMutation, useQuery } from "@tanstack/react-query";
import { Database, Plug, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Badge, Button, Callout, Card, CardHeader, Checkbox, ConfirmDialog, EmptyState, ErrorState, Field, IconButton, Input, Modal, Select, SkeletonRows, toast } from "../components/ui";
import { api, errorMessage } from "../lib/api";
import { timeAgo } from "../lib/format";
import { queryClient, useOrgId, useOrgPath, useRole } from "../lib/session";
import type { Upload } from "../lib/types";

export interface ConnectorField { name: string; label: string; type: string; required: boolean; secret: boolean; help?: string; options?: string[]; default?: unknown }
export interface Connector { key: string; label: string; category: string; status: "implemented" | "experimental" | "planned"; description: string; fields: ConnectorField[]; supports_incremental: boolean }
export interface Connection { id: string; connector: string; label: string; name: string; config: Record<string, unknown>; secrets_set: string[]; status: "untested" | "connected" | "error"; last_error: string | null; last_tested_at: string | null }
interface Stream { name: string; label: string; sample_fields: string[]; columns?: string[] }

const CATEGORY: Record<string, string> = { api: "API", database: "Database", pos: "Point of sale", accounting: "Accounting", crm: "CRM", erp: "ERP", inventory: "Inventory" };

function useConnectors() {
  const orgId = useOrgId();
  return useQuery<{ connectors: Connector[] }>({ queryKey: ["connectors", orgId], queryFn: () => api(`/api/orgs/${orgId}/connectors`), staleTime: 300_000 });
}
function useConnections() {
  const orgId = useOrgId();
  return useQuery<{ connections: Connection[] }>({ queryKey: ["connections", orgId], queryFn: () => api(`/api/orgs/${orgId}/connections`) });
}

function StatusBadge({ c }: { c: Connection }) {
  return c.status === "connected" ? <Badge tone="good">Connected</Badge> : c.status === "error" ? <Badge tone="critical">Failing</Badge> : <Badge>Not tested</Badge>;
}

/* ------------------------------------------------------------------ settings tab (admins) */

export function ConnectionSettings() {
  const orgId = useOrgId();
  const connectors = useConnectors();
  const conns = useConnections();
  const [form, setForm] = useState<{ connector: Connector; existing?: Connection } | null>(null);
  const [del, setDel] = useState<Connection | null>(null);
  const test = useMutation({
    mutationFn: (id: string) => api<{ ok: boolean; message: string }>(`/api/orgs/${orgId}/connections/${id}/test`, { method: "POST" }),
    onSuccess: (r) => { (r.ok ? toast.success : toast.error)(r.message); queryClient.invalidateQueries({ queryKey: ["connections", orgId] }); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: (id: string) => api(`/api/orgs/${orgId}/connections/${id}`, { method: "DELETE" }),
    onSuccess: () => { setDel(null); toast.success("Connection deleted"); queryClient.invalidateQueries({ queryKey: ["connections", orgId] }); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const all = connectors.data?.connectors ?? [];
  const available = all.filter((c) => c.status !== "planned");
  const planned = all.filter((c) => c.status === "planned");
  return (
    <div className="space-y-6" data-testid="connection-settings">
      <Card>
        <CardHeader title="Data connections" description="Read data from APIs and databases. Imported data goes through the same checks as uploaded files. Connections only read; they never write to the source." />
        <div className="space-y-2 p-4">
          {conns.isLoading ? <SkeletonRows rows={2} /> : conns.error ? <ErrorState error={conns.error} compact onRetry={() => conns.refetch()} /> : !conns.data?.connections.length ? (
            <EmptyState icon={<Plug className="size-5" />} title="No data connections yet" description="Add one below to import from an API or a database." />
          ) : (
            conns.data.connections.map((c) => (
              <div key={c.id} className="flex flex-wrap items-center gap-3 rounded-lg border border-line p-3" data-testid="connection-row">
                <Database className="size-4 shrink-0 text-ink-3" aria-hidden />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2 text-[13px] font-medium">{c.name} <StatusBadge c={c} /></div>
                  <div className="text-[12px] text-ink-3">{c.label}{c.last_tested_at ? ` · tested ${timeAgo(c.last_tested_at)}` : ""}</div>
                  {c.status === "error" && c.last_error && <div className="mt-1 text-[12px] text-critical">{c.last_error}</div>}
                </div>
                <Button size="sm" variant="secondary" loading={test.isPending && test.variables === c.id} onClick={() => test.mutate(c.id)}>Test</Button>
                <Button size="sm" variant="ghost" onClick={() => { const k = all.find((x) => x.key === c.connector); if (k) setForm({ connector: k, existing: c }); }}>Edit</Button>
                <IconButton label={`Delete ${c.name}`} onClick={() => setDel(c)}><Trash2 className="size-4" /></IconButton>
              </div>
            ))
          )}
        </div>
      </Card>
      <Card>
        <CardHeader title="Add a connection" />
        <div className="grid gap-3 p-4 sm:grid-cols-2">
          {connectors.isLoading && <SkeletonRows rows={2} />}
          {available.map((k) => (
            <div key={k.key} className="flex flex-col rounded-lg border border-line p-3">
              <div className="flex items-center gap-2 text-[13px] font-medium">{k.label} {k.status === "experimental" && <Badge tone="warning">Experimental</Badge>}</div>
              <p className="mt-1 flex-1 text-[12px] text-ink-3">{k.description}</p>
              <div className="mt-3"><Button size="sm" onClick={() => setForm({ connector: k })}>Add {k.label}</Button></div>
            </div>
          ))}
        </div>
      </Card>
      {planned.length > 0 && (
        <Card>
          <CardHeader title="Planned connectors" description="Not built yet, so they can't be connected. Until then, the REST API connector can often read these systems' APIs." />
          <ul className="divide-y divide-line">
            {planned.map((k) => (
              <li key={k.key} className="flex items-center gap-3 px-4 py-2.5 text-[13px]">
                <span className="w-40 shrink-0 font-medium">{k.label}</span>
                <span className="w-28 shrink-0 text-[12px] text-ink-3">{CATEGORY[k.category] ?? k.category}</span>
                <span className="min-w-0 flex-1 text-[12px] text-ink-3">{k.description}</span>
                <Badge>Planned</Badge>
              </li>
            ))}
          </ul>
        </Card>
      )}
      {form && <ConnectionForm connector={form.connector} existing={form.existing} onClose={() => setForm(null)} />}
      <ConfirmDialog open={!!del} onClose={() => setDel(null)} title={`Delete “${del?.name}”?`} description="Datasets that refresh from this connection stop refreshing. Their data stays." confirmLabel="Delete" danger loading={remove.isPending} onConfirm={() => del && remove.mutate(del.id)} />
    </div>
  );
}

function ConnectionForm({ connector, existing, onClose }: { connector: Connector; existing?: Connection; onClose: () => void }) {
  const orgId = useOrgId();
  const [name, setName] = useState(existing?.name ?? connector.label);
  const [values, setValues] = useState<Record<string, string>>(() => {
    const v: Record<string, string> = {};
    for (const f of connector.fields) {
      const cur = existing?.config[f.name];
      v[f.name] = f.secret ? "" : cur !== undefined && cur !== null ? String(cur) : f.default !== undefined && f.default !== null ? String(f.default) : "";
    }
    return v;
  });
  const save = useMutation({
    mutationFn: () => {
      const settings: Record<string, unknown> = {};
      for (const f of connector.fields) {
        const raw = values[f.name];
        if (f.secret && existing && raw === "") continue; // keep the stored secret
        if (raw === "" && !f.required) { if (existing) settings[f.name] = ""; continue; }
        settings[f.name] = f.type === "number" && raw !== "" ? Number(raw) : raw;
      }
      return existing
        ? api<{ connection: Connection }>(`/api/orgs/${orgId}/connections/${existing.id}`, { method: "PATCH", body: { name, settings } })
        : api<{ connection: Connection }>(`/api/orgs/${orgId}/connections`, { body: { connector: connector.key, name, settings } });
    },
    onSuccess: async (r) => {
      const t = await api<{ ok: boolean; message: string }>(`/api/orgs/${orgId}/connections/${r.connection.id}/test`, { method: "POST" }).catch(() => null);
      queryClient.invalidateQueries({ queryKey: ["connections", orgId] });
      if (t?.ok) toast.success(`Saved. ${t.message}`);
      else toast.error(`Saved, but the connection test failed${t ? `: ${t.message}` : "."}`);
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <Modal open onClose={onClose} title={existing ? `Edit ${existing.name}` : `Add ${connector.label}`} width="max-w-lg">
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        <Field label="Name">{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} required />}</Field>
        {connector.fields.map((f) => (
          <Field key={f.name} label={`${f.label}${f.required ? "" : " (optional)"}`}
                 hint={f.secret && existing?.secrets_set.includes(f.name) ? "Stored encrypted. Leave empty to keep it." : f.help}>
            {(id) => f.type === "select" ? (
              <Select id={id} value={values[f.name]} onChange={(e) => setValues({ ...values, [f.name]: e.target.value })}>
                {(f.options ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
              </Select>
            ) : (
              <Input id={id} type={f.secret ? "password" : f.type === "number" ? "number" : "text"} autoComplete={f.secret ? "new-password" : "off"}
                     value={values[f.name]} onChange={(e) => setValues({ ...values, [f.name]: e.target.value })} />
            )}
          </Field>
        ))}
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" loading={save.isPending}>Save and test</Button>
        </div>
      </form>
    </Modal>
  );
}

/* ------------------------------------------------------------------ upload page: import from a connection */

export function ConnectionImportCard({ workspace, targetId }: { workspace: string; targetId: string | null }) {
  const conns = useConnections();
  const { can } = useRole();
  const p = useOrgPath();
  const [open, setOpen] = useState<Connection | null>(null);
  const list = conns.data?.connections ?? [];
  return (
    <Card>
      <CardHeader title="Import from a data connection" description="Copy an API endpoint or a database table, and optionally refresh it on a schedule." />
      <div className="space-y-2 p-4">
        {conns.isLoading ? <SkeletonRows rows={1} /> : !list.length ? (
          <p className="text-[12px] text-ink-3">
            No data connections yet.{" "}
            {can("admin") ? <Link className="text-accent underline-offset-2 hover:underline" to={p("/settings?tab=connections")}>Add one in Settings</Link> : "Ask an admin to add one."}
          </p>
        ) : (
          list.map((c) => (
            <div key={c.id} className="flex items-center gap-2 text-[13px]">
              <Database className="size-4 text-ink-3" aria-hidden />
              <span className="min-w-0 flex-1 truncate">{c.name} <span className="text-[12px] text-ink-3">· {c.label}</span></span>
              <StatusBadge c={c} />
              <Button size="sm" onClick={() => setOpen(c)}>Choose data</Button>
            </div>
          ))
        )}
      </div>
      {open && <ImportFromConnection c={open} workspace={workspace} targetId={targetId} onClose={() => setOpen(null)} />}
    </Card>
  );
}

function ImportFromConnection({ c, workspace, targetId, onClose }: { c: Connection; workspace: string; targetId: string | null; onClose: () => void }) {
  const orgId = useOrgId();
  const p = useOrgPath();
  const nav = useNavigate();
  const streams = useQuery<{ streams: Stream[] }>({ queryKey: ["connection-streams", c.id], queryFn: () => api(`/api/orgs/${orgId}/connections/${c.id}/streams`), retry: false });
  const [stream, setStream] = useState("");
  const [sync, setSync] = useState(false);
  const [interval, setIntervalMin] = useState("60");
  const [mode, setMode] = useState("replace");
  const [cursor, setCursor] = useState("");
  const list = streams.data?.streams ?? [];
  const chosen = list.find((s) => s.name === stream) ?? (list.length === 1 ? list[0] : undefined);
  const apiCursor = c.connector === "rest_json" ? String(c.config.cursor_field ?? "") : "";
  const imp = useMutation({
    mutationFn: () => api<{ upload: Upload; rows: number }>(`/api/orgs/${orgId}/connections/${c.id}/import`, {
      body: { stream: chosen?.name, workspace_id: workspace, sync, interval_minutes: Number(interval), mode, cursor_column: cursor || undefined, target_dataset_id: targetId ?? undefined },
    }),
    onSuccess: (r) => {
      toast.success(`Read ${r.rows.toLocaleString()} rows`);
      queryClient.invalidateQueries({ queryKey: ["uploads", orgId] });
      nav(p(`/uploads/${r.upload.id}`));
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const needsCursor = sync && mode === "append" && !cursor && !apiCursor;
  return (
    <Modal open onClose={onClose} title={`Import from ${c.name}`} width="max-w-lg">
      {streams.isLoading ? <SkeletonRows rows={3} /> : streams.error ? <ErrorState error={streams.error} compact onRetry={() => streams.refetch()} /> : (
        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); imp.mutate(); }}>
          {list.length > 1 ? (
            <Field label="Table or endpoint">{(id) => (
              <Select id={id} value={stream} onChange={(e) => { setStream(e.target.value); setCursor(""); }} required>
                <option value="">Choose…</option>
                {list.map((s) => <option key={s.name} value={s.name}>{s.label}</option>)}
              </Select>
            )}</Field>
          ) : chosen ? <p className="text-[13px]">Endpoint: <span className="font-medium">{chosen.label}</span></p> : <EmptyState title="Nothing to import" description="The connection returned no tables or endpoints." />}
          {chosen && chosen.sample_fields.length > 0 && <p className="text-[12px] text-ink-3">Fields: {chosen.sample_fields.slice(0, 12).join(", ")}{chosen.sample_fields.length > 12 ? "…" : ""}</p>}
          <Checkbox checked={sync} onChange={setSync} label="Refresh on a schedule" description="Read the source again regularly and create a new dataset version." />
          {sync && (
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Every">{(id) => (
                <Select id={id} value={interval} onChange={(e) => setIntervalMin(e.target.value)}>
                  <option value="15">15 minutes</option><option value="60">hour</option><option value="360">6 hours</option><option value="1440">day</option>
                </Select>
              )}</Field>
              <Field label="Each refresh">{(id) => (
                <Select id={id} value={mode} onChange={(e) => setMode(e.target.value)}>
                  <option value="replace">Replaces all rows</option><option value="append">Adds new rows only</option>
                </Select>
              )}</Field>
              {mode === "append" && (chosen?.columns ? (
                <Field label="New rows are those with a higher" className="sm:col-span-2">{(id) => (
                  <Select id={id} value={cursor} onChange={(e) => setCursor(e.target.value)}>
                    <option value="">Choose a column…</option>
                    {chosen.columns!.map((col) => <option key={col} value={col}>{col}</option>)}
                  </Select>
                )}</Field>
              ) : apiCursor ? (
                <p className="text-[12px] text-ink-3 sm:col-span-2">New rows are detected with the connection's cursor field “{apiCursor}”.</p>
              ) : null)}
            </div>
          )}
          {needsCursor && <Callout tone="warning" title="Choose how to detect new rows">Without a cursor, every refresh would add the same rows again.</Callout>}
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
            <Button type="submit" loading={imp.isPending} disabled={!chosen || needsCursor}>Import</Button>
          </div>
        </form>
      )}
    </Modal>
  );
}
