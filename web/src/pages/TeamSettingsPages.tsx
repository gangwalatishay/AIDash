import { useMutation, useQuery } from "@tanstack/react-query";
import { Laptop, Plus, Trash2, UserPlus } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { PageContainer } from "../components/AppShell";
import { Badge, Button, Callout, Card, CardHeader, ConfirmDialog, CopyField, EmptyState, ErrorState, Field, IconButton, Input, Modal, PageHeader, Select, SkeletonRows, Tabs, Toggle, toast } from "../components/ui";
import { api, errorMessage, qs } from "../lib/api";
import { formatDateTime, timeAgo } from "../lib/format";
import { queryClient, useMe, useOrg, useOrgId, useRole, useTheme } from "../lib/session";
import type { Invitation, Member, Role } from "../lib/types";
import { ConnectionSettings } from "./ConnectionsPages";

const ROLE_HELP: Record<Role, string> = {
  admin: "Manage members, settings, sharing and integrations — plus everything editors can do.",
  editor: "Upload data, build and publish dashboards, set up alerts and reports.",
  viewer: "View published dashboards, filter and export them.",
};

/* ------------------------------------------------------------------ team */

export function TeamPage() {
  const orgId = useOrgId();
  const { can } = useRole();
  const q = useQuery<{ members: Member[]; invitations: Invitation[]; your_role: Role }>({ queryKey: ["members", orgId], queryFn: () => api(`/api/orgs/${orgId}/members`) });
  const [invite, setInvite] = useState(false);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("viewer");
  const [created, setCreated] = useState<{ accept_url: string; email_status: string } | null>(null);
  const [removeM, setRemoveM] = useState<Member | null>(null);
  const caps = useOrg().data?.capabilities;
  const inv = () => queryClient.invalidateQueries({ queryKey: ["members", orgId] });
  const send = useMutation({
    mutationFn: () => api<{ accept_url: string; email_status: string }>(`/api/orgs/${orgId}/invitations`, { body: { email, role } }),
    onSuccess: (r) => { setCreated(r); inv(); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const changeRole = useMutation({
    mutationFn: ({ m, role }: { m: Member; role: Role }) => api(`/api/orgs/${orgId}/members/${m.id}`, { method: "PATCH", body: { role } }),
    onSuccess: () => { inv(); toast.success("Role updated."); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: (m: Member) => api(`/api/orgs/${orgId}/members/${m.id}`, { method: "DELETE" }),
    onSuccess: () => { setRemoveM(null); inv(); toast.success("Member removed. Their sessions lose access immediately."); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const revoke = useMutation({
    mutationFn: (i: Invitation) => api(`/api/orgs/${orgId}/invitations/${i.id}`, { method: "DELETE" }),
    onSuccess: () => { inv(); toast.success("Invitation revoked."); },
  });
  const closeInvite = () => { setInvite(false); setCreated(null); setEmail(""); };
  return (
    <PageContainer>
      <PageHeader title="Team" description="People in this organization and what they can do." actions={can("admin") && <Button variant="primary" icon={<UserPlus className="size-3.5" />} onClick={() => setInvite(true)}>Invite people</Button>} />
      {q.isLoading ? <SkeletonRows rows={5} /> : q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : (
        <div className="space-y-6">
          <Card>
            <CardHeader title={`Members · ${q.data!.members.length}`} />
            <ul className="divide-y divide-line">
              {q.data!.members.map((m) => (
                <li key={m.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                  <div className="flex size-8 shrink-0 items-center justify-center rounded-full bg-subtle text-[12px] font-semibold text-ink-2" aria-hidden>{(m.name || m.email).slice(0, 1).toUpperCase()}</div>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[13px] font-medium">{m.name || m.email} {m.is_you && <span className="text-ink-3">(you)</span>}</div>
                    <div className="truncate text-[12px] text-ink-3">{m.email} · joined {timeAgo(m.joined_at)}</div>
                  </div>
                  {can("admin") && !m.is_you ? (
                    <>
                      <Select aria-label={`Role for ${m.email}`} className="w-28" value={m.role} onChange={(e) => changeRole.mutate({ m, role: e.target.value as Role })}>
                        <option value="admin">Admin</option><option value="editor">Editor</option><option value="viewer">Viewer</option>
                      </Select>
                      <IconButton label={`Remove ${m.email}`} onClick={() => setRemoveM(m)}><Trash2 className="size-3.5" /></IconButton>
                    </>
                  ) : (
                    <Badge tone={m.role === "admin" ? "accent" : "neutral"}>{m.role}</Badge>
                  )}
                </li>
              ))}
            </ul>
          </Card>
          {can("admin") && (
            <Card>
              <CardHeader title={`Pending invitations · ${q.data!.invitations.length}`} />
              {!q.data!.invitations.length ? <p className="px-4 py-4 text-[13px] text-ink-3">No pending invitations.</p> : (
                <ul className="divide-y divide-line">
                  {q.data!.invitations.map((i) => (
                    <li key={i.id} className="flex items-center gap-3 px-4 py-3">
                      <div className="min-w-0 flex-1"><div className="truncate text-[13px]">{i.email}</div><div className="text-[12px] text-ink-3">expires {formatDateTime(i.expires_at)}</div></div>
                      <Badge>{i.role}</Badge>
                      <Button size="sm" variant="ghost" onClick={() => revoke.mutate(i)}>Revoke</Button>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          )}
          <Card className="p-4">
            <h3 className="text-[13px] font-semibold">Roles</h3>
            <dl className="mt-2 space-y-1.5 text-[13px]">
              {(Object.keys(ROLE_HELP) as Role[]).map((r) => <div key={r} className="flex gap-3"><dt className="w-16 shrink-0 font-medium capitalize">{r}</dt><dd className="text-ink-3">{ROLE_HELP[r]}</dd></div>)}
            </dl>
          </Card>
        </div>
      )}
      <Modal open={invite} onClose={closeInvite} title="Invite to organization" footer={created ? <Button variant="primary" onClick={closeInvite}>Done</Button> : <>
        <Button onClick={closeInvite}>Cancel</Button>
        <Button variant="primary" disabled={!email} loading={send.isPending} onClick={() => send.mutate()}>Send invitation</Button>
      </>}>
        {created ? (
          <div className="space-y-3">
            {created.email_status !== "skipped" && created.email_status !== "failed" ? (
              <Callout tone="good" title="Invitation sent">We emailed {email}. You can also share this link directly — it only works for that address.</Callout>
            ) : (
              <Callout tone="warning" title="Email not sent">{caps && !caps.email ? "Email isn't configured on this server." : "The email couldn't be queued."} Share this link with {email} yourself — it only works for that address and expires in 7 days.</Callout>
            )}
            <CopyField value={created.accept_url} label="Invitation link" />
          </div>
        ) : (
          <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); send.mutate(); }}>
            <Field label="Email">{(id) => <Input id={id} type="email" required autoFocus value={email} onChange={(e) => setEmail(e.target.value)} />}</Field>
            <Field label="Role" hint={ROLE_HELP[role]}>{(id) => <Select id={id} value={role} onChange={(e) => setRole(e.target.value as Role)}><option value="viewer">Viewer</option><option value="editor">Editor</option><option value="admin">Admin</option></Select>}</Field>
          </form>
        )}
      </Modal>
      <ConfirmDialog open={!!removeM} onClose={() => setRemoveM(null)} onConfirm={() => removeM && remove.mutate(removeM)} loading={remove.isPending} danger title={`Remove ${removeM?.email}?`} description="They lose access to every dashboard and dataset in this organization. Content they created stays." confirmLabel="Remove member" />
    </PageContainer>
  );
}

/* ------------------------------------------------------------------ settings */

type STab = "general" | "workspaces" | "security" | "integrations" | "connections" | "audit" | "account";

export function SettingsPage() {
  const { can } = useRole();
  const [params, setParams] = useSearchParams();
  useEffect(() => { if (params.get("integration_error")) toast.error("Connecting the integration failed. Please try again."); }, [params]);
  const tabs: { id: STab; label: string }[] = [
    ...(can("admin") ? [{ id: "general" as STab, label: "General" }, { id: "workspaces" as STab, label: "Workspaces" }, { id: "security" as STab, label: "Sharing & AI" }, { id: "integrations" as STab, label: "Integrations" }, { id: "connections" as STab, label: "Data connections" }, { id: "audit" as STab, label: "Audit log" }] : []),
    { id: "account", label: "Your account" },
  ];
  // the tab lives in the URL (?tab=account) so it can be linked to and survives a refresh
  const requested = params.get("integration_error") ? "integrations" : params.get("tab");
  const tab: STab = tabs.find((t) => t.id === requested)?.id ?? tabs[0].id;
  const setTab = (t: STab) => setParams((p) => { const n = new URLSearchParams(p); n.set("tab", t); n.delete("integration_error"); return n; }, { replace: true });
  return (
    <PageContainer>
      <PageHeader title="Settings" />
      <div className="mb-6"><Tabs tabs={tabs} value={tab} onChange={setTab} /></div>
      {tab === "general" ? <GeneralSettings /> : tab === "workspaces" ? <WorkspaceSettings /> : tab === "security" ? <SharingSettings /> : tab === "integrations" ? <IntegrationSettings /> : tab === "connections" ? <ConnectionSettings /> : tab === "audit" ? <AuditLog /> : <AccountSettings />}
    </PageContainer>
  );
}

function usePatchOrg() {
  const orgId = useOrgId();
  return useMutation({
    mutationFn: (body: { name?: string; settings?: Record<string, unknown> }) => api(`/api/orgs/${orgId}`, { method: "PATCH", body }),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ["org", orgId] }); queryClient.invalidateQueries({ queryKey: ["me"] }); toast.success("Settings saved."); },
    onError: (e) => toast.error(errorMessage(e)),
  });
}

function GeneralSettings() {
  const org = useOrg().data?.organization;
  const nav = useNavigate();
  const orgId = useOrgId();
  const patch = usePatchOrg();
  const [name, setName] = useState(org?.name ?? "");
  const [currency, setCurrency] = useState(org?.settings.currency ?? "USD");
  const [timezone, setTimezone] = useState(org?.settings.timezone ?? "UTC");
  const [defaultRole, setDefaultRole] = useState(org?.settings.default_role ?? "viewer");
  const [del, setDel] = useState(false);
  const [confirm, setConfirm] = useState("");
  const remove = useMutation({
    mutationFn: () => api(`/api/orgs/${orgId}${qs({ confirm: org?.slug })}`, { method: "DELETE" }),
    onSuccess: async () => { await queryClient.invalidateQueries({ queryKey: ["me"] }); nav("/app"); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  if (!org) return null;
  return (
    <div className="max-w-2xl space-y-6">
      <Card>
        <CardHeader title="Organization" />
        <form className="space-y-4 p-4" onSubmit={(e) => { e.preventDefault(); patch.mutate({ name, settings: { currency: currency.toUpperCase(), timezone, default_role: defaultRole } }); }}>
          <Field label="Name">{(id) => <Input id={id} required value={name} onChange={(e) => setName(e.target.value)} />}</Field>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Default currency" hint="ISO code, e.g. USD, EUR, INR">{(id) => <Input id={id} maxLength={3} value={currency} onChange={(e) => setCurrency(e.target.value)} />}</Field>
            <Field label="Time zone">{(id) => <Input id={id} value={timezone} onChange={(e) => setTimezone(e.target.value)} />}</Field>
          </div>
          <Field label="Default role for invitations">{(id) => <Select id={id} value={defaultRole} onChange={(e) => setDefaultRole(e.target.value)}><option value="viewer">Viewer</option><option value="editor">Editor</option></Select>}</Field>
          <Button type="submit" variant="primary" loading={patch.isPending}>Save</Button>
        </form>
      </Card>
      <Card className="border-critical/40">
        <CardHeader title="Delete organization" description="Permanently erases all datasets, files, dashboards and members. Audit records are kept, without content." />
        <div className="p-4"><Button variant="danger" onClick={() => setDel(true)}>Delete organization…</Button></div>
      </Card>
      <ConfirmDialog open={del} onClose={() => { setDel(false); setConfirm(""); }} onConfirm={() => remove.mutate()} loading={remove.isPending} danger disabled={confirm !== org.slug} title={`Delete ${org.name}?`} description={`This can't be undone. Type ${org.slug} to confirm.`} confirmLabel="Delete everything">
        <Input aria-label="Organization slug" value={confirm} onChange={(e) => setConfirm(e.target.value)} />
      </ConfirmDialog>
    </div>
  );
}

function WorkspaceSettings() {
  const orgId = useOrgId();
  const ws = useOrg().data?.workspaces ?? [];
  const [name, setName] = useState("");
  const [del, setDel] = useState<string | null>(null);
  const inv = () => queryClient.invalidateQueries({ queryKey: ["org", orgId] });
  const add = useMutation({
    mutationFn: () => api(`/api/orgs/${orgId}/workspaces`, { body: { name } }),
    onSuccess: () => { setName(""); inv(); toast.success("Workspace created."); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const rename = useMutation({
    mutationFn: ({ id, name }: { id: string; name: string }) => api(`/api/orgs/${orgId}/workspaces/${id}`, { method: "PATCH", body: { name } }),
    onSuccess: inv,
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: (id: string) => api(`/api/orgs/${orgId}/workspaces/${id}`, { method: "DELETE" }),
    onSuccess: () => { setDel(null); inv(); },
    onError: (e) => { setDel(null); toast.error(errorMessage(e)); },
  });
  return (
    <div className="max-w-2xl space-y-4">
      <Card>
        <CardHeader title="Workspaces" description="Group datasets and dashboards by team or topic." />
        <ul className="divide-y divide-line">
          {ws.map((w) => (
            <li key={w.id} className="flex items-center gap-3 px-4 py-2.5">
              <Input aria-label={`Name of workspace ${w.name}`} defaultValue={w.name} onBlur={(e) => e.target.value.trim() && e.target.value !== w.name && rename.mutate({ id: w.id, name: e.target.value.trim() })} />
              <IconButton label={`Delete workspace ${w.name}`} disabled={ws.length <= 1} onClick={() => setDel(w.id)}><Trash2 className="size-3.5" /></IconButton>
            </li>
          ))}
        </ul>
        <form className="flex gap-2 border-t border-line p-3" onSubmit={(e) => { e.preventDefault(); add.mutate(); }}>
          <Input aria-label="New workspace name" placeholder="New workspace name" value={name} onChange={(e) => setName(e.target.value)} />
          <Button type="submit" icon={<Plus className="size-3.5" />} disabled={!name.trim()} loading={add.isPending}>Add</Button>
        </form>
      </Card>
      <ConfirmDialog open={!!del} onClose={() => setDel(null)} onConfirm={() => del && remove.mutate(del)} loading={remove.isPending} danger title="Delete workspace?" description="Datasets and dashboards in it are deleted too." confirmLabel="Delete workspace" />
    </div>
  );
}

function SharingSettings() {
  const data = useOrg().data;
  const patch = usePatchOrg();
  const s = data?.organization.settings ?? {};
  const set = (k: string, v: unknown) => patch.mutate({ settings: { [k]: v } });
  return (
    <div className="max-w-2xl space-y-6">
      <Card>
        <CardHeader title="External sharing" />
        <div className="divide-y divide-line">
          <label className="flex items-center justify-between gap-4 px-4 py-3 text-[13px]"><span><span className="font-medium">Allow public links and embeds</span><span className="block text-[12px] text-ink-3">Turning this off stops creating new links. Existing links keep working until revoked.</span></span><Toggle label="Allow public sharing" checked={s.allow_public_sharing !== false} onChange={(v) => set("allow_public_sharing", v)} /></label>
          <label className="flex items-center justify-between gap-4 px-4 py-3 text-[13px]"><span><span className="font-medium">Require a password on new links</span><span className="block text-[12px] text-ink-3">Applies to public links and embeds created from now on.</span></span><Toggle label="Require share passwords" checked={!!s.require_share_passwords} onChange={(v) => set("require_share_passwords", v)} /></label>
        </div>
      </Card>
      <Card>
        <CardHeader title="AI summaries" description="Optional natural-language summaries of the automatically computed insights." />
        <div className="space-y-3 p-4 text-[13px]">
          {data?.capabilities && !data.capabilities.ai_narrative ? (
            <Callout tone="warning" title="Not available on this server">No ANTHROPIC_API_KEY is configured, so insights use the built-in statistical summaries. See docs/DEPLOYMENT.md to enable it.</Callout>
          ) : (
            <label className="flex items-center justify-between gap-4"><span><span className="font-medium">Write insight summaries with Claude</span><span className="block text-[12px] text-ink-3">Only aggregated findings (metric names and totals) are sent — never raw rows. Any number not present in the computed findings is rejected and the statistical summary is shown instead.</span></span><Toggle label="AI summaries" checked={!!s.ai_narrative} onChange={(v) => set("ai_narrative", v)} /></label>
          )}
        </div>
      </Card>
      <Card>
        <CardHeader title={<span className="inline-flex items-center gap-2">AI analyst <Badge tone="warning">Experimental</Badge></span>} description="Let members ask questions about a dataset in plain language." />
        <div className="space-y-3 p-4 text-[13px]">
          {data?.capabilities && !data.capabilities.ai_analyst ? (
            <Callout tone="warning" title="Not available on this server">No ANTHROPIC_API_KEY is configured. See docs/DEPLOYMENT.md to enable it.</Callout>
          ) : (
            <label className="flex items-center justify-between gap-4"><span><span className="font-medium">Allow questions to the AI analyst</span><span className="block text-[12px] text-ink-3">Claude can only run validated, read-only queries on the dataset being asked about. Column names, query results and looked-up values are sent to Anthropic; whole files are not. Answers with any figure that doesn't match a query result are withheld.</span></span><Toggle label="AI analyst" checked={!!s.ai_analyst} onChange={(v) => set("ai_analyst", v)} /></label>
          )}
        </div>
      </Card>
    </div>
  );
}

function IntegrationSettings() {
  const orgId = useOrgId();
  const q = useQuery<{ available: { provider: string; label: string; configured: boolean }[]; connections: { id: string; provider: string; label: string; account_email: string | null; status: string; error: string | null; created_at: string }[] }>({ queryKey: ["integrations", orgId], queryFn: () => api(`/api/orgs/${orgId}/integrations`) });
  const connect = useMutation({
    mutationFn: (p: string) => api<{ url: string }>(`/api/orgs/${orgId}/integrations/${p}/connect`),
    onSuccess: (r) => { window.location.href = r.url; },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const disconnect = useMutation({
    mutationFn: (id: string) => api(`/api/orgs/${orgId}/integrations/${id}`, { method: "DELETE" }),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ["integrations", orgId] }); toast.success("Disconnected."); },
  });
  if (q.isLoading) return <SkeletonRows rows={3} />;
  if (q.error) return <ErrorState error={q.error} />;
  return (
    <div className="max-w-2xl space-y-4">
      {q.data!.available.map((a) => {
        const conns = q.data!.connections.filter((c) => c.provider === a.provider);
        return (
          <Card key={a.provider} className="p-4">
            <div className="flex items-center gap-3">
              <div className="flex-1"><div className="text-[14px] font-medium">{a.label}</div><div className="text-[12px] text-ink-3">{a.configured ? (a.provider === "email" ? "Enable per dataset in its settings." : `${conns.length} connected account${conns.length === 1 ? "" : "s"}`) : "Not configured on this server — the administrator must add credentials (see docs/DEPLOYMENT.md)."}</div></div>
              {!a.configured ? <Badge>Unavailable</Badge> : a.provider !== "email" && <Button size="sm" loading={connect.isPending && connect.variables === a.provider} onClick={() => connect.mutate(a.provider)}>Connect</Button>}
            </div>
            {conns.length > 0 && (
              <ul className="mt-3 divide-y divide-line border-t border-line">
                {conns.map((c) => (
                  <li key={c.id} className="flex items-center gap-3 py-2 text-[13px]">
                    <span className="flex-1 truncate">{c.account_email ?? "Account"} · connected {timeAgo(c.created_at)}</span>
                    {c.status === "error" && <Badge tone="critical" >{c.error ?? "Error"}</Badge>}
                    <Button size="sm" variant="ghost" onClick={() => disconnect.mutate(c.id)}>Disconnect</Button>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        );
      })}
    </div>
  );
}

function AuditLog() {
  const orgId = useOrgId();
  const [action, setAction] = useState("");
  const [pages, setPages] = useState<number[]>([]);
  const before = pages[pages.length - 1];
  const q = useQuery<{ items: { id: number; action: string; actor: string | null; target_type: string | null; target_id: string | null; details: Record<string, unknown> | null; ip: string | null; created_at: string }[] }>({
    queryKey: ["audit", orgId, action, before],
    queryFn: () => api(`/api/orgs/${orgId}/audit-logs${qs({ action: action || undefined, before, limit: 50 })}`),
    placeholderData: (p) => p,
  });
  return (
    <Card>
      <div className="flex flex-wrap items-center gap-3 border-b border-line px-4 py-3">
        <Select aria-label="Filter by action" className="w-56" value={action} onChange={(e) => { setAction(e.target.value); setPages([]); }}>
          <option value="">All activity</option>
          {["auth", "org", "member", "invitation", "upload", "dataset", "dashboard", "share", "alert", "schedule", "export", "integration"].map((a) => <option key={a} value={a}>{a}</option>)}
        </Select>
        <span className="text-[12px] text-ink-3">Append-only. Records can't be edited or deleted.</span>
      </div>
      {q.isLoading ? <div className="p-4"><SkeletonRows rows={8} /></div> : q.error ? <ErrorState error={q.error} /> : !q.data!.items.length ? <EmptyState title="No activity" /> : (
        <div className="overflow-x-auto">
          <table className="w-full text-[13px]">
            <thead className="border-b border-line text-left text-[12px] text-ink-3"><tr><th scope="col" className="px-4 py-2 font-medium">When</th><th scope="col" className="px-4 py-2 font-medium">Who</th><th scope="col" className="px-4 py-2 font-medium">Action</th><th scope="col" className="px-4 py-2 font-medium">Details</th></tr></thead>
            <tbody className="divide-y divide-line">
              {q.data!.items.map((r) => (
                <tr key={r.id}>
                  <td className="whitespace-nowrap px-4 py-2 text-ink-3">{formatDateTime(r.created_at)}</td>
                  <td className="px-4 py-2">{r.actor ?? "System"}</td>
                  <td className="px-4 py-2"><code className="text-[12px]">{r.action}</code></td>
                  <td className="max-w-md truncate px-4 py-2 text-[12px] text-ink-3" title={r.details ? JSON.stringify(r.details) : ""}>{r.details ? Object.entries(r.details).map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`).join(" · ") : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="flex justify-between border-t border-line p-3">
        <Button size="sm" disabled={!pages.length} onClick={() => setPages((p) => p.slice(0, -1))}>Newer</Button>
        <Button size="sm" disabled={(q.data?.items.length ?? 0) < 50} onClick={() => q.data && setPages((p) => [...p, q.data!.items[q.data!.items.length - 1].id])}>Older</Button>
      </div>
    </Card>
  );
}

function AccountSettings() {
  const me = useMe().data;
  const nav = useNavigate();
  const [dark, setDark] = useTheme();
  const [name, setName] = useState(me?.user.name ?? "");
  const [cur, setCur] = useState("");
  const [next, setNext] = useState("");
  const [del, setDel] = useState(false);
  const sessions = useQuery<{ sessions: { id: string; created_at: string; last_seen_at: string; ip: string | null; user_agent: string | null; current: boolean }[] }>({ queryKey: ["sessions"], queryFn: () => api("/api/auth/sessions") });
  const profile = useMutation({
    mutationFn: () => api("/api/auth/me", { method: "PATCH", body: { name } }),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ["me"] }); toast.success("Profile saved."); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const pw = useMutation({
    mutationFn: () => api("/api/auth/change-password", { body: { current_password: cur, new_password: next } }),
    onSuccess: () => { setCur(""); setNext(""); queryClient.invalidateQueries({ queryKey: ["sessions"] }); toast.success("Password changed. Other sessions were signed out."); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const revoke = useMutation({
    mutationFn: (id: string) => api(`/api/auth/sessions/${id}`, { method: "DELETE" }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["sessions"] }),
  });
  const resend = useMutation({
    mutationFn: () => api("/api/auth/resend-verification", { method: "POST" }),
    onSuccess: () => toast.success("Verification email sent."),
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: () => api("/api/auth/me", { method: "DELETE" }),
    onSuccess: () => { queryClient.clear(); nav("/"); },
    onError: (e) => { setDel(false); toast.error(errorMessage(e)); },
  });
  if (!me) return null;
  return (
    <div className="max-w-2xl space-y-6">
      <Card>
        <CardHeader title="Profile" />
        <form className="space-y-4 p-4" onSubmit={(e) => { e.preventDefault(); profile.mutate(); }}>
          <Field label="Name">{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} />}</Field>
          <div className="text-[13px]">
            <span className="text-ink-3">Email:</span> {me.user.email} {me.user.email_verified ? <Badge tone="good">Verified</Badge> : <><Badge tone="warning">Unverified</Badge> <Button size="sm" variant="ghost" loading={resend.isPending} onClick={() => resend.mutate()}>Resend verification</Button></>}
          </div>
          <label className="flex items-center justify-between text-[13px]">Dark mode<Toggle label="Dark mode" checked={dark} onChange={setDark} /></label>
          <Button type="submit" variant="primary" loading={profile.isPending}>Save profile</Button>
        </form>
      </Card>
      <Card>
        <CardHeader title={me.user.has_password ? "Change password" : "Set a password"} description={me.user.has_password ? undefined : "You sign in with a connected provider. Add a password to also sign in with email."} />
        <form className="space-y-4 p-4" onSubmit={(e) => { e.preventDefault(); pw.mutate(); }}>
          {me.user.has_password && <Field label="Current password">{(id) => <Input id={id} type="password" autoComplete="current-password" required value={cur} onChange={(e) => setCur(e.target.value)} />}</Field>}
          <Field label="New password" hint="At least 10 characters.">{(id) => <Input id={id} type="password" autoComplete="new-password" required minLength={10} value={next} onChange={(e) => setNext(e.target.value)} />}</Field>
          <Button type="submit" loading={pw.isPending}>Update password</Button>
        </form>
      </Card>
      {me.user.has_password && <TwoFactorCard enabled={!!me.user.mfa_enabled} />}
      <Card>
        <CardHeader title="Active sessions" />
        {sessions.isLoading ? <div className="p-4"><SkeletonRows rows={2} /></div> : (
          <ul className="divide-y divide-line">
            {sessions.data?.sessions.map((s) => (
              <li key={s.id} className="flex items-center gap-3 px-4 py-3 text-[13px]">
                <Laptop className="size-4 shrink-0 text-ink-3" aria-hidden />
                <div className="min-w-0 flex-1"><div className="truncate" title={s.user_agent ?? ""}>{s.user_agent ?? "Unknown device"}</div><div className="text-[12px] text-ink-3">{s.ip ?? "—"} · active {timeAgo(s.last_seen_at)}</div></div>
                {s.current ? <Badge tone="accent">This device</Badge> : <Button size="sm" variant="ghost" onClick={() => revoke.mutate(s.id)}>Sign out</Button>}
              </li>
            ))}
          </ul>
        )}
      </Card>
      <Card className="border-critical/40">
        <CardHeader title="Delete account" description="Erases your account. Organizations where you are the only member are deleted with it." />
        <div className="p-4"><Button variant="danger" onClick={() => setDel(true)}>Delete my account…</Button></div>
      </Card>
      <ConfirmDialog open={del} onClose={() => setDel(false)} onConfirm={() => remove.mutate()} loading={remove.isPending} danger title="Delete your account?" description="This can't be undone." confirmLabel="Delete account" />
    </div>
  );
}

/* ------------------------------------------------------------------ two-factor authentication */

function RecoveryCodes({ codes }: { codes: string[] }) {
  return (
    <div className="space-y-2">
      <Callout tone="warning" title="Save these recovery codes now">
        Each code signs you in once if you lose your phone. They won't be shown again.
      </Callout>
      <ul className="grid grid-cols-2 gap-1 rounded-md border border-line bg-subtle p-3 font-mono text-[13px]" aria-label="Recovery codes">
        {codes.map((c) => <li key={c}>{c}</li>)}
      </ul>
      <CopyField value={codes.join("\n")} label="Copy all codes" />
    </div>
  );
}

function TwoFactorCard({ enabled }: { enabled: boolean }) {
  const [setup, setSetup] = useState<{ secret: string; otpauth_uri: string } | null>(null);
  const [qr, setQr] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const [disabling, setDisabling] = useState(false);
  const [pw, setPw] = useState("");
  const refreshMe = () => queryClient.invalidateQueries({ queryKey: ["me"] });
  const start = useMutation({
    mutationFn: () => api<{ secret: string; otpauth_uri: string }>("/api/auth/mfa/setup", { method: "POST" }),
    onSuccess: async (r) => {
      setSetup(r);
      setCodes(null);
      // rendered locally: the secret never leaves the browser for a QR service
      const QR = await import("qrcode");
      setQr(await QR.toDataURL(r.otpauth_uri, { margin: 1, width: 176 }));
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const enable = useMutation({
    mutationFn: () => api<{ recovery_codes: string[] }>("/api/auth/mfa/enable", { body: { code } }),
    onSuccess: (r) => { setCodes(r.recovery_codes); setSetup(null); setCode(""); refreshMe(); toast.success("Two-factor authentication is on."); },
  });
  const regen = useMutation({
    mutationFn: () => api<{ recovery_codes: string[] }>("/api/auth/mfa/recovery-codes", { body: { code } }),
    onSuccess: (r) => { setCodes(r.recovery_codes); setCode(""); },
  });
  const disable = useMutation({
    mutationFn: () => api("/api/auth/mfa/disable", { body: { password: pw, code } }),
    onSuccess: () => { setDisabling(false); setPw(""); setCode(""); setCodes(null); refreshMe(); toast.success("Two-factor authentication is off."); },
  });
  return (
    <Card>
      <CardHeader
        title="Two-factor authentication"
        description="Ask for a code from an authenticator app (Google Authenticator, 1Password, Authy…) when signing in with your password."
        actions={enabled ? <Badge tone="good">On</Badge> : <Badge>Off</Badge>}
      />
      <div className="space-y-4 p-4">
        {codes && <RecoveryCodes codes={codes} />}
        {!enabled && !setup && <Button onClick={() => start.mutate()} loading={start.isPending}>Set up two-factor authentication</Button>}
        {!enabled && setup && (
          <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); enable.mutate(); }}>
            <p className="text-[13px] text-ink-2">1. Scan this code with your authenticator app, or enter the key manually.</p>
            <div className="flex flex-wrap items-center gap-4">
              {qr ? <img src={qr} alt="QR code for your authenticator app" width={176} height={176} className="rounded-md border border-line bg-white" /> : <div className="size-44 animate-pulse rounded-md bg-subtle" />}
              <div className="min-w-0 flex-1 space-y-1">
                <div className="text-[12px] text-ink-3">Setup key</div>
                <CopyField value={setup.secret} label="Copy setup key" />
              </div>
            </div>
            <Field label="2. Enter the 6-digit code it shows">
              {(id) => <Input id={id} inputMode="numeric" autoComplete="one-time-code" maxLength={8} required value={code} onChange={(e) => setCode(e.target.value)} className="w-40 tabular tracking-widest" />}
            </Field>
            {enable.error && <Callout tone="critical">{errorMessage(enable.error)}</Callout>}
            <div className="flex gap-2">
              <Button type="submit" variant="primary" loading={enable.isPending}>Turn on</Button>
              <Button type="button" variant="ghost" onClick={() => { setSetup(null); setCode(""); }}>Cancel</Button>
            </div>
          </form>
        )}
        {enabled && !disabling && (
          <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); regen.mutate(); }}>
            <Field label="Current code">{(id) => <Input id={id} inputMode="numeric" maxLength={8} value={code} onChange={(e) => setCode(e.target.value)} className="w-32 tabular" />}</Field>
            <Button type="submit" disabled={!code} loading={regen.isPending}>New recovery codes</Button>
            <Button type="button" variant="ghost" onClick={() => { setDisabling(true); setCode(""); }}>Turn off…</Button>
            {regen.error && <div className="w-full"><Callout tone="critical">{errorMessage(regen.error)}</Callout></div>}
          </form>
        )}
        {enabled && disabling && (
          <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); disable.mutate(); }}>
            <Callout tone="warning">Turning this off makes your password the only thing protecting your account.</Callout>
            <Field label="Password">{(id) => <Input id={id} type="password" autoComplete="current-password" required value={pw} onChange={(e) => setPw(e.target.value)} />}</Field>
            <Field label="Current code from your app">{(id) => <Input id={id} inputMode="numeric" maxLength={8} required value={code} onChange={(e) => setCode(e.target.value)} className="w-32 tabular" />}</Field>
            {disable.error && <Callout tone="critical">{errorMessage(disable.error)}</Callout>}
            <div className="flex gap-2">
              <Button type="submit" variant="danger" loading={disable.isPending}>Turn off two-factor</Button>
              <Button type="button" variant="ghost" onClick={() => setDisabling(false)}>Cancel</Button>
            </div>
          </form>
        )}
      </div>
    </Card>
  );
}
