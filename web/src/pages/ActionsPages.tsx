import { useMutation, useQuery } from "@tanstack/react-query";
import { ClipboardCheck, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { PageContainer } from "../components/AppShell";
import { Badge, Button, Callout, Card, EmptyState, ErrorState, Field, IconButton, Input, Modal, PageHeader, Select, SkeletonRows, Tabs, toast } from "../components/ui";
import { api, errorMessage } from "../lib/api";
import { formatDateTime, formatNumber, timeAgo } from "../lib/format";
import { queryClient, useOrgId, useOrgPath, useRole } from "../lib/session";
import type { Member } from "../lib/types";

type Status = "draft" | "pending" | "approved" | "rejected" | "done" | "cancelled";
type Kind = "purchase_request" | "collection_followup" | "task";
interface Person { id: string; name: string }
interface Line { product?: string; customer?: string; quantity?: number | null; unit_cost?: number | null; amount?: number | null; line_total?: number | null; note?: string }
interface Source { recommendation_key: string; module: string; title: string; finding: { title: string; detail: string } | null; impact: { summary: string } | null; confidence: { level: string; reasons: string[] } | null; assumptions: string[] | null; dataset_version_id: string | null }
interface Payload { lines?: Line[]; total?: number | null; supplier?: string; description?: string; notes?: string; source?: Source }
export interface Action {
  id: string; kind: Kind; kind_label: string; title: string; status: Status; dataset_id: string | null; recommendation_key: string | null;
  payload: Payload; history: { at: string; by_name: string; event: string; note: string }[]; assignee: Person | null; due_date: string | null;
  created_by: Person | null; created_at: string; updated_at: string; decided_by: Person | null; decided_at: string | null; self_approved: boolean;
}

const STATUS: Record<Status, { label: string; tone: "neutral" | "warning" | "good" | "critical" | "accent" }> = {
  draft: { label: "Draft", tone: "neutral" }, pending: { label: "Awaiting approval", tone: "warning" }, approved: { label: "Approved", tone: "good" },
  rejected: { label: "Rejected", tone: "critical" }, done: { label: "Done", tone: "accent" }, cancelled: { label: "Cancelled", tone: "neutral" },
};
const EVENT: Record<string, string> = { created: "Created", edited: "Edited", submit: "Submitted for approval", approve: "Approved", reject: "Rejected", revise: "Returned to draft", complete: "Marked done", cancel: "Cancelled" };
type TabId = "pending" | "open" | "closed" | "all";
const TAB_STATUSES: Record<TabId, Status[] | null> = { pending: ["pending"], open: ["draft", "approved"], closed: ["done", "rejected", "cancelled"], all: null };
const money = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : "—");

export function ActionsPage() {
  const orgId = useOrgId();
  const { can } = useRole();
  const [params, setParams] = useSearchParams();
  const [tab, setTab] = useState<TabId>(params.get("open") ? "all" : "pending");
  const [creating, setCreating] = useState(false);
  const openId = params.get("open");
  const q = useQuery<{ actions: Action[]; counts: Partial<Record<Status, number>>; note: string }>({ queryKey: ["actions", orgId], queryFn: () => api(`/api/orgs/${orgId}/actions`) });
  const counts = q.data?.counts ?? {};
  const sum = (ss: Status[] | null) => (ss ?? (Object.keys(STATUS) as Status[])).reduce((n, s) => n + (counts[s] ?? 0), 0);
  const rows = (q.data?.actions ?? []).filter((a) => !TAB_STATUSES[tab] || TAB_STATUSES[tab]!.includes(a.status));
  const setOpen = (id: string | null) => setParams((p) => { const n = new URLSearchParams(p); if (id) n.set("open", id); else n.delete("open"); return n; });
  return (
    <PageContainer>
      <PageHeader title="Actions" description="Purchase requests, follow-ups and tasks your team proposes and approves." actions={can("editor") ? <Button onClick={() => setCreating(true)}><Plus className="size-4" /> New action</Button> : undefined} />
      <Callout tone="info" title="Nothing is executed automatically">Approving an action records the decision. It does not place orders, make payments, send messages or change other systems. Approved purchase requests can be exported for your purchasing process.</Callout>
      <div className="my-5"><Tabs tabs={[{ id: "pending" as TabId, label: "Awaiting approval", count: sum(["pending"]) }, { id: "open" as TabId, label: "Open", count: sum(["draft", "approved"]) }, { id: "closed" as TabId, label: "Closed", count: sum(["done", "rejected", "cancelled"]) }, { id: "all" as TabId, label: "All", count: sum(null) }]} value={tab} onChange={setTab} /></div>
      <Card>
        {q.isLoading ? <div className="p-4"><SkeletonRows rows={4} /></div> : q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : !rows.length ? (
          <EmptyState icon={<ClipboardCheck className="size-5" />} title={tab === "pending" ? "Nothing awaiting approval" : "No actions here"} description="Draft one from a recommendation on a dataset's Intelligence tab, or create one here." />
        ) : (
          <ul className="divide-y divide-line">
            {rows.map((a) => (
              <li key={a.id}>
                <button type="button" onClick={() => setOpen(a.id)} className="flex w-full flex-wrap items-center gap-3 px-4 py-3 text-left text-[13px] hover:bg-subtle" data-testid="action-row">
                  <span className="min-w-0 flex-1">
                    <span className="block font-medium text-ink">{a.title}</span>
                    <span className="block text-[12px] text-ink-3">{a.kind_label} · {a.created_by?.name ?? "—"} · updated {timeAgo(a.updated_at)}{a.assignee ? ` · assigned to ${a.assignee.name}` : ""}</span>
                  </span>
                  {a.payload.total != null && <span className="tabular-nums text-ink-2">{money(a.payload.total)}</span>}
                  <Badge tone={STATUS[a.status].tone}>{STATUS[a.status].label}</Badge>
                </button>
              </li>
            ))}
          </ul>
        )}
      </Card>
      {openId && <ActionDetail id={openId} onClose={() => setOpen(null)} />}
      {creating && <NewAction onClose={() => setCreating(false)} onCreated={(id) => { setCreating(false); setTab("open"); setOpen(id); }} />}
    </PageContainer>
  );
}

function useMembers() {
  const orgId = useOrgId();
  return useQuery<{ members: Member[] }>({ queryKey: ["members", orgId], queryFn: () => api(`/api/orgs/${orgId}/members`), staleTime: 60_000 });
}

function NewAction({ onClose, onCreated }: { onClose: () => void; onCreated: (id: string) => void }) {
  const orgId = useOrgId();
  const [kind, setKind] = useState<Kind>("task");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const create = useMutation({
    mutationFn: () => api<{ action: Action }>(`/api/orgs/${orgId}/actions`, {
      body: { kind, title, payload: kind === "task" ? { description } : { lines: kind === "purchase_request" ? [{ product: "Item", quantity: 1 }] : [{ customer: "Customer", amount: 0 }] } },
    }),
    onSuccess: (r) => { queryClient.invalidateQueries({ queryKey: ["actions", orgId] }); onCreated(r.action.id); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <Modal open onClose={onClose} title="New action" width="max-w-lg">
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
        <Field label="Type">{(id) => (
          <Select id={id} value={kind} onChange={(e) => setKind(e.target.value as Kind)}>
            <option value="task">Task</option><option value="purchase_request">Purchase request</option><option value="collection_followup">Collection follow-up</option>
          </Select>
        )}</Field>
        <Field label="Title">{(id) => <Input id={id} value={title} onChange={(e) => setTitle(e.target.value)} required maxLength={300} />}</Field>
        {kind === "task" ? (
          <Field label="Description">{(id) => <textarea id={id} className="min-h-24 w-full rounded-md border border-line bg-panel px-3 py-2 text-[13px]" value={description} onChange={(e) => setDescription(e.target.value)} required maxLength={5000} />}</Field>
        ) : <p className="text-[12px] text-ink-3">You can add the lines after creating the draft.</p>}
        <div className="flex justify-end gap-2 pt-2"><Button type="button" variant="ghost" onClick={onClose}>Cancel</Button><Button type="submit" loading={create.isPending}>Create draft</Button></div>
      </form>
    </Modal>
  );
}

function ActionDetail({ id, onClose }: { id: string; onClose: () => void }) {
  const orgId = useOrgId();
  const q = useQuery<{ action: Action }>({ queryKey: ["action", orgId, id], queryFn: () => api(`/api/orgs/${orgId}/actions/${id}`) });
  const a = q.data?.action;
  return (
    <Modal open onClose={onClose} title={a ? a.title : "Action"} width="max-w-3xl">
      {q.isLoading ? <SkeletonRows rows={5} /> : q.error ? <ErrorState error={q.error} compact onRetry={() => q.refetch()} /> : a ? <ActionBody key={a.updated_at} a={a} /> : null}
    </Modal>
  );
}

function ActionBody({ a }: { a: Action }) {
  const orgId = useOrgId();
  const p = useOrgPath();
  const { can } = useRole();
  const members = useMembers();
  const editable = a.status === "draft" && can("editor");
  const [title, setTitle] = useState(a.title);
  const [lines, setLines] = useState<Line[]>(a.payload.lines ?? []);
  const [supplier, setSupplier] = useState(a.payload.supplier ?? "");
  const [description, setDescription] = useState(a.payload.description ?? "");
  const [notes, setNotes] = useState(a.payload.notes ?? "");
  const [assignee, setAssignee] = useState(a.assignee?.id ?? "");
  const [due, setDue] = useState(a.due_date ?? "");
  const [note, setNote] = useState("");
  const refresh = () => { queryClient.invalidateQueries({ queryKey: ["actions", orgId] }); queryClient.invalidateQueries({ queryKey: ["action", orgId, a.id] }); };
  const save = useMutation({
    mutationFn: () => api(`/api/orgs/${orgId}/actions/${a.id}`, {
      method: "PATCH",
      body: { title, payload: { lines, supplier, description, notes }, ...(assignee ? { assignee_id: assignee } : { clear_assignee: true }), ...(due ? { due_date: due } : { clear_due_date: true }) },
    }),
    onSuccess: () => { toast.success("Saved"); refresh(); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const move = useMutation({
    mutationFn: (event: string) => api(`/api/orgs/${orgId}/actions/${a.id}/${event}`, { body: { note } }),
    onSuccess: (_r, event) => { toast.success(EVENT[event] ?? "Updated"); setNote(""); refresh(); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const isPurchase = a.kind === "purchase_request";
  const hasLines = a.kind !== "task";
  const total = isPurchase ? lines.reduce((n, l) => n + (l.quantity && l.unit_cost ? l.quantity * l.unit_cost : 0), 0) : lines.reduce((n, l) => n + (l.amount ?? 0), 0);
  const setLine = (i: number, patch: Partial<Line>) => setLines(lines.map((l, k) => (k === i ? { ...l, ...patch } : l)));
  const num = (v: string) => (v === "" ? null : Number(v));
  const src = a.payload.source;
  const btn = (event: string, label: string, variant: "primary" | "secondary" | "ghost" = "secondary") => (
    <Button key={event} size="sm" variant={variant} loading={move.isPending && move.variables === event} onClick={() => move.mutate(event)}>{label}</Button>
  );
  return (
    <div className="space-y-5 text-[13px]" data-testid="action-detail">
      <div className="flex flex-wrap items-center gap-2">
        <Badge>{a.kind_label}</Badge>
        <Badge tone={STATUS[a.status].tone}>{STATUS[a.status].label}</Badge>
        {a.self_approved && <Badge tone="warning">Self-approved (only admin)</Badge>}
        <span className="text-[12px] text-ink-3">Created by {a.created_by?.name ?? "—"} {timeAgo(a.created_at)}</span>
      </div>

      {src && (
        <div className="rounded-lg border border-line bg-subtle p-3">
          <div className="text-[12px] font-medium text-ink-3">Based on the recommendation</div>
          <div className="font-medium">{src.title}</div>
          {src.finding && <div className="text-ink-2">{src.finding.title}. {src.finding.detail}</div>}
          {src.impact?.summary && <div className="mt-1 text-ink-2">{src.impact.summary}</div>}
          {src.confidence && <div className="mt-1 text-[12px] text-ink-3">Confidence: {src.confidence.level}. {src.confidence.reasons.join(" ")}</div>}
          {src.assumptions && src.assumptions.length > 0 && (
            <details className="mt-1 text-[12px] text-ink-3"><summary className="cursor-pointer hover:text-ink">Assumptions and limitations ({src.assumptions.length})</summary>
              <ul className="mt-1 list-disc pl-5">{src.assumptions.map((x) => <li key={x}>{x}</li>)}</ul>
            </details>
          )}
          {a.dataset_id && <Link className="mt-1 inline-block text-[12px] text-accent hover:underline" to={p(`/datasets/${a.dataset_id}/intelligence`)}>Open the dataset's intelligence</Link>}
        </div>
      )}

      {editable ? (
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Title" className="sm:col-span-2">{(id) => <Input id={id} value={title} onChange={(e) => setTitle(e.target.value)} maxLength={300} />}</Field>
          {isPurchase && <Field label="Supplier (optional)">{(id) => <Input id={id} value={supplier} onChange={(e) => setSupplier(e.target.value)} maxLength={200} />}</Field>}
          <Field label="Assignee (optional)">{(id) => (
            <Select id={id} value={assignee} onChange={(e) => setAssignee(e.target.value)}>
              <option value="">Nobody</option>
              {(members.data?.members ?? []).map((m) => <option key={m.user_id} value={m.user_id}>{m.name || m.email}</option>)}
            </Select>
          )}</Field>
          <Field label="Due date (optional)">{(id) => <Input id={id} type="date" value={due} onChange={(e) => setDue(e.target.value)} />}</Field>
        </div>
      ) : (
        <div className="flex flex-wrap gap-x-6 gap-y-1 text-[12px] text-ink-2">
          {a.payload.supplier && <span>Supplier: {a.payload.supplier}</span>}
          {a.assignee && <span>Assigned to {a.assignee.name}</span>}
          {a.due_date && <span>Due {a.due_date}</span>}
          {a.decided_by && <span>{a.status === "rejected" ? "Rejected" : "Approved"} by {a.decided_by.name} {formatDateTime(a.decided_at)}</span>}
        </div>
      )}

      {hasLines && (
        <div className="overflow-x-auto rounded-lg border border-line">
          <table className="w-full text-[13px]">
            <thead className="bg-subtle text-left text-[12px] text-ink-3">
              <tr>
                <th className="px-3 py-2 font-medium">{isPurchase ? "Product" : "Customer"}</th>
                {isPurchase ? <><th className="px-3 py-2 text-right font-medium">Quantity</th><th className="px-3 py-2 text-right font-medium">Unit cost</th><th className="px-3 py-2 text-right font-medium">Total</th></> : <th className="px-3 py-2 text-right font-medium">Amount</th>}
                <th className="px-3 py-2 font-medium">Note</th>
                {editable && <th className="w-10" />}
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {lines.map((l, i) => (
                <tr key={i}>
                  {editable ? (
                    <>
                      <td className="px-2 py-1"><Input aria-label={`Line ${i + 1} ${isPurchase ? "product" : "customer"}`} value={(isPurchase ? l.product : l.customer) ?? ""} onChange={(e) => setLine(i, isPurchase ? { product: e.target.value } : { customer: e.target.value })} /></td>
                      {isPurchase ? (
                        <>
                          <td className="px-2 py-1"><Input aria-label={`Line ${i + 1} quantity`} type="number" min={0} step="any" className="text-right" value={l.quantity ?? ""} onChange={(e) => setLine(i, { quantity: num(e.target.value) })} /></td>
                          <td className="px-2 py-1"><Input aria-label={`Line ${i + 1} unit cost`} type="number" min={0} step="any" className="text-right" value={l.unit_cost ?? ""} onChange={(e) => setLine(i, { unit_cost: num(e.target.value) })} /></td>
                          <td className="px-3 py-1 text-right tabular-nums">{l.quantity && l.unit_cost ? money(l.quantity * l.unit_cost) : "—"}</td>
                        </>
                      ) : <td className="px-2 py-1"><Input aria-label={`Line ${i + 1} amount`} type="number" min={0} step="any" className="text-right" value={l.amount ?? ""} onChange={(e) => setLine(i, { amount: num(e.target.value) })} /></td>}
                      <td className="px-2 py-1"><Input aria-label={`Line ${i + 1} note`} value={l.note ?? ""} onChange={(e) => setLine(i, { note: e.target.value })} /></td>
                      <td className="px-1"><IconButton label={`Remove line ${i + 1}`} onClick={() => setLines(lines.filter((_, k) => k !== i))}><Trash2 className="size-4" /></IconButton></td>
                    </>
                  ) : (
                    <>
                      <td className="px-3 py-2">{isPurchase ? l.product : l.customer}</td>
                      {isPurchase ? <><td className="px-3 py-2 text-right tabular-nums">{formatNumber(l.quantity)}</td><td className="px-3 py-2 text-right tabular-nums">{l.unit_cost == null ? "—" : money(l.unit_cost)}</td><td className="px-3 py-2 text-right tabular-nums">{l.line_total == null ? "—" : money(l.line_total)}</td></> : <td className="px-3 py-2 text-right tabular-nums">{money(l.amount)}</td>}
                      <td className="px-3 py-2 text-ink-2">{l.note}</td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
            <tfoot>
              <tr className="border-t border-line font-medium">
                <td className="px-3 py-2">{editable ? <Button size="sm" variant="ghost" onClick={() => setLines([...lines, isPurchase ? { product: "", quantity: 1, unit_cost: null, note: "" } : { customer: "", amount: 0, note: "" }])}><Plus className="size-4" /> Add line</Button> : "Total"}</td>
                {isPurchase && <><td /><td /></>}
                <td className="px-3 py-2 text-right tabular-nums" data-testid="action-total">{money(editable ? total : a.payload.total)}</td>
                <td colSpan={editable ? 2 : 1} />
              </tr>
            </tfoot>
          </table>
        </div>
      )}
      {a.kind === "task" && (editable ? (
        <Field label="Description">{(id) => <textarea id={id} className="min-h-24 w-full rounded-md border border-line bg-panel px-3 py-2 text-[13px]" value={description} onChange={(e) => setDescription(e.target.value)} maxLength={5000} />}</Field>
      ) : <p className="whitespace-pre-line">{a.payload.description}</p>)}
      {editable ? (
        <Field label="Notes (optional)">{(id) => <textarea id={id} className="min-h-16 w-full rounded-md border border-line bg-panel px-3 py-2 text-[13px]" value={notes} onChange={(e) => setNotes(e.target.value)} maxLength={5000} />}</Field>
      ) : a.payload.notes ? <p className="whitespace-pre-line text-ink-2">{a.payload.notes}</p> : null}

      {(can("editor") && !["done", "cancelled"].includes(a.status)) && (
        <div className="space-y-2 border-t border-line pt-4">
          {a.status !== "draft" && <Input aria-label="Comment" placeholder={a.status === "pending" && can("admin") ? "Comment (required to reject)" : "Comment (optional)"} value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} />}
          <div className="flex flex-wrap justify-end gap-2">
            {a.status === "draft" && <><Button size="sm" variant="ghost" loading={save.isPending} onClick={() => save.mutate()}>Save draft</Button>{btn("cancel", "Cancel action", "ghost")}<Button size="sm" variant="primary" loading={move.isPending && move.variables === "submit"} onClick={async () => { await save.mutateAsync(); move.mutate("submit"); }}>Submit for approval</Button></>}
            {a.status === "pending" && <>{btn("cancel", "Withdraw", "ghost")}{can("admin") && <>{btn("reject", "Reject")}{btn("approve", "Approve", "primary")}</>}</>}
            {a.status === "pending" && !can("admin") && <span className="self-center text-[12px] text-ink-3">An admin needs to approve this.</span>}
            {a.status === "approved" && <>{btn("cancel", "Cancel action", "ghost")}{hasLines && <a className="inline-flex h-8 items-center rounded-md border border-line px-3 text-[13px] font-medium hover:bg-subtle" href={`/api/orgs/${orgId}/actions/${a.id}/export.csv`} download>Export CSV</a>}{btn("complete", "Mark done", "primary")}</>}
            {a.status === "rejected" && <>{btn("cancel", "Cancel action", "ghost")}{btn("revise", "Revise", "primary")}</>}
          </div>
        </div>
      )}
      {a.status === "done" && hasLines && <a className="inline-flex h-8 items-center rounded-md border border-line px-3 text-[13px] font-medium hover:bg-subtle" href={`/api/orgs/${orgId}/actions/${a.id}/export.csv`} download>Export CSV</a>}

      <div>
        <div className="mb-1 text-[12px] font-medium text-ink-3">History</div>
        <ol className="space-y-1 text-[12px]" data-testid="action-history">
          {a.history.map((h, i) => (
            <li key={i} className="flex gap-2"><span className="w-36 shrink-0 text-ink-3">{formatDateTime(h.at)}</span><span><span className="font-medium">{EVENT[h.event] ?? h.event}</span> by {h.by_name}{h.note ? <span className="text-ink-2"> · {h.note}</span> : null}</span></li>
          ))}
        </ol>
      </div>
    </div>
  );
}
