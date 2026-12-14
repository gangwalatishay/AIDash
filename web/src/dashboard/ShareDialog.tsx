import { useMutation, useQuery } from "@tanstack/react-query";
import { Code2, Globe, Link2, Lock } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Callout, Checkbox, ConfirmDialog, CopyField, EmptyState, Field, Input, Modal, Segmented, SkeletonRows, Tabs, toast } from "../components/ui";
import { api, errorMessage } from "../lib/api";
import { formatDateTime, timeAgo } from "../lib/format";
import { queryClient, useOrg } from "../lib/session";
import type { Share } from "../lib/types";

function statusTone(s: Share["status"]) {
  return s === "active" ? "good" : s === "expired" ? "warning" : "neutral";
}

function AccessLog({ base, share }: { base: string; share: Share }) {
  const q = useQuery<{ items: { at: string; outcome: string; user_agent: string; visitor: string }[] }>({
    queryKey: ["share-access", share.id],
    queryFn: () => api(`${base}/${share.id}/access`),
  });
  if (q.isLoading) return <SkeletonRows rows={3} />;
  if (!q.data?.items.length) return <p className="text-[12px] text-ink-3">No visits yet.</p>;
  return (
    <ul className="max-h-48 divide-y divide-line overflow-y-auto text-[12px]">
      {q.data.items.map((i, k) => (
        <li key={k} className="flex items-center justify-between gap-3 py-1.5">
          <Badge tone={i.outcome === "granted" ? "good" : "warning"}>{i.outcome.replace("_", " ")}</Badge>
          <span className="min-w-0 flex-1 truncate text-ink-3" title={i.user_agent}>{i.user_agent || "Unknown browser"}</span>
          <span className="shrink-0 text-ink-3">{timeAgo(i.at)}</span>
        </li>
      ))}
    </ul>
  );
}

export function ShareDialog({ open, onClose, orgId, dashboardId, published }: { open: boolean; onClose: () => void; orgId: string; dashboardId: string; published: boolean }) {
  const base = `/api/orgs/${orgId}/dashboards/${dashboardId}/shares`;
  const org = useOrg().data?.organization;
  const [tab, setTab] = useState<"links" | "new">("links");
  const [kind, setKind] = useState<"public" | "embed">("public");
  const [password, setPassword] = useState("");
  const [expires, setExpires] = useState("");
  const [origins, setOrigins] = useState("");
  const [allowExport, setAllowExport] = useState(false);
  const [allowData, setAllowData] = useState(false);
  const [created, setCreated] = useState<Share | null>(null);
  const [revoke, setRevoke] = useState<Share | null>(null);
  const [logFor, setLogFor] = useState<string | null>(null);
  const list = useQuery<{ shares: Share[]; workspace_link: string }>({ queryKey: ["shares", dashboardId], queryFn: () => api(base), enabled: open });
  const publicAllowed = org?.settings?.allow_public_sharing !== false;
  const passwordRequired = !!org?.settings?.require_share_passwords;

  const create = useMutation({
    mutationFn: () =>
      api<{ share: Share }>(base, {
        body: {
          kind,
          password: password || undefined,
          expires_in_days: expires ? Number(expires) : undefined,
          allowed_origins: kind === "embed" ? origins.split(/[\s,]+/).filter(Boolean) : [],
          allow_export: allowExport,
          allow_underlying_data: allowData,
        },
      }),
    onSuccess: (r) => {
      setCreated(r.share);
      setPassword("");
      queryClient.invalidateQueries({ queryKey: ["shares", dashboardId] });
      toast.success(kind === "embed" ? "Embed created." : "Link created.");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const doRevoke = useMutation({
    mutationFn: (s: Share) => api(`${base}/${s.id}`, { method: "DELETE" }),
    onSuccess: () => {
      setRevoke(null);
      queryClient.invalidateQueries({ queryKey: ["shares", dashboardId] });
      toast.success("Access revoked. The link stops working immediately.");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  return (
    <Modal open={open} onClose={onClose} title="Share & embed" description="Control who can see this dashboard outside your workspace." width="max-w-2xl">
      <div className="space-y-4">
        {list.data && (
          <div>
            <div className="mb-1.5 text-[12px] font-medium text-ink-2">Workspace link (members only)</div>
            <CopyField value={list.data.workspace_link} label="Workspace link" />
          </div>
        )}
        {!published && <Callout tone="warning" title="Not published yet">External links show the published version. Publish the dashboard first so viewers see your changes.</Callout>}
        <Tabs tabs={[{ id: "links", label: "Active links", count: list.data?.shares.filter((s) => s.status === "active").length }, { id: "new", label: "Create link" }]} value={tab} onChange={(t) => { setTab(t); setCreated(null); }} />
        {tab === "links" ? (
          list.isLoading ? (
            <SkeletonRows rows={3} />
          ) : !list.data?.shares.length ? (
            <EmptyState icon={<Link2 className="size-5" />} title="No external links" description="Create a public link or an embed to share outside your organization." action={<Button onClick={() => setTab("new")}>Create link</Button>} />
          ) : (
            <ul className="space-y-2">
              {list.data.shares.map((s) => (
                <li key={s.id} className="rounded-lg border border-line p-3">
                  <div className="flex flex-wrap items-center gap-2">
                    {s.kind === "embed" ? <Code2 className="size-4 text-ink-3" aria-hidden /> : <Globe className="size-4 text-ink-3" aria-hidden />}
                    <span className="text-[13px] font-medium">{s.kind === "embed" ? "Embed" : "Public link"}</span>
                    <Badge tone={statusTone(s.status)}>{s.status}</Badge>
                    {s.password_protected && <Badge><Lock className="size-3" aria-hidden />Password</Badge>}
                    {s.allow_export && <Badge>Exports on</Badge>}
                    {s.allow_underlying_data && <Badge>Raw data on</Badge>}
                    <span className="ml-auto text-[12px] text-ink-3 tabular">{s.access_count} views · last {timeAgo(s.last_accessed_at)}</span>
                  </div>
                  <div className="mt-2 text-[12px] text-ink-3">
                    Created {formatDateTime(s.created_at)} · {s.expires_at ? `expires ${formatDateTime(s.expires_at)}` : "never expires"}
                    {s.allowed_origins.length > 0 && <> · allowed on {s.allowed_origins.join(", ")}</>}
                  </div>
                  <div className="mt-2 flex gap-2">
                    <Button size="sm" variant="ghost" onClick={() => setLogFor(logFor === s.id ? null : s.id)}>{logFor === s.id ? "Hide" : "Access log"}</Button>
                    {s.status === "active" && <Button size="sm" variant="ghost" className="text-critical" onClick={() => setRevoke(s)}>Revoke</Button>}
                  </div>
                  {logFor === s.id && <div className="mt-2"><AccessLog base={base} share={s} /></div>}
                </li>
              ))}
            </ul>
          )
        ) : created ? (
          <div className="space-y-3">
            <Callout tone="good" title="Copy it now">For security we store only a fingerprint of this link — it can't be shown again. Revoke and recreate it if it's lost.</Callout>
            <Field label={created.kind === "embed" ? "Embed URL" : "Public link"}>{() => <CopyField value={created.url} label="Share URL" />}</Field>
            {created.embed_code && <Field label="Embed code">{() => <CopyField value={created.embed_code!} label="Embed code" />}</Field>}
            <Button onClick={() => { setCreated(null); setTab("links"); }}>Done</Button>
          </div>
        ) : (
          <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
            {!publicAllowed && <Callout tone="warning">An admin has disabled public sharing for this organization.</Callout>}
            <Segmented label="Link type" value={kind} onChange={setKind} options={[{ id: "public", label: "Public link" }, { id: "embed", label: "Embed in a website" }]} />
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label={passwordRequired ? "Password (required by your org)" : "Password (optional)"} hint="At least 8 characters.">
                {(id) => <Input id={id} type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} required={passwordRequired} minLength={8} />}
              </Field>
              <Field label="Expires after (days)" hint="Leave empty for no expiry.">
                {(id) => <Input id={id} type="number" min={1} max={365} value={expires} onChange={(e) => setExpires(e.target.value)} />}
              </Field>
            </div>
            {kind === "embed" && (
              <Field label="Allowed website origins" hint="Only these sites may embed the dashboard, e.g. https://intranet.example.com">
                {(id) => <Input id={id} required value={origins} onChange={(e) => setOrigins(e.target.value)} placeholder="https://example.com" />}
              </Field>
            )}
            <div className="space-y-2">
              <Checkbox checked={allowExport} onChange={setAllowExport} label="Allow PDF/PPTX/CSV exports" description="Viewers can download what they see." />
              <Checkbox checked={allowData} onChange={setAllowData} label="Allow viewing underlying rows" description="Off by default — viewers only see aggregated charts." />
            </div>
            <Button type="submit" variant="primary" loading={create.isPending} disabled={!publicAllowed}>Create {kind === "embed" ? "embed" : "link"}</Button>
          </form>
        )}
      </div>
      <ConfirmDialog
        open={!!revoke}
        onClose={() => setRevoke(null)}
        onConfirm={() => revoke && doRevoke.mutate(revoke)}
        loading={doRevoke.isPending}
        danger
        title="Revoke this link?"
        description="Anyone using it — including embedded pages — loses access immediately. This can't be undone."
        confirmLabel="Revoke access"
      />
    </Modal>
  );
}
