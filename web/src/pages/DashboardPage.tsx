import { useMutation, useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import { Download, Eye, Filter as FilterIcon, MoreHorizontal, Pencil, Plus, Redo2, Share2, Undo2, Wand2, FunctionSquare } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useBlocker, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { Badge, Button, Callout, ConfirmDialog, ErrorState, IconButton, Input, Kbd, Menu, Modal, Skeleton, toast } from "../components/ui";
import { Canvas, useInteraction } from "../dashboard/Canvas";
import { ChartConfigPanel, WidgetPicker, adaptQuery, fieldOptions } from "../dashboard/ChartConfigPanel";
import { useEditor } from "../dashboard/editorStore";
import { FilterBar } from "../dashboard/FilterBar";
import { FilterManager } from "../dashboard/FilterManager";
import { globalFilters, internalSource } from "../dashboard/model";
import { ShareDialog } from "../dashboard/ShareDialog";
import { ApiError, api, errorMessage } from "../lib/api";
import { exportInternal } from "../lib/exports";
import { timeAgo } from "../lib/format";
import { queryClient, useOrgId, useOrgPath, useRole } from "../lib/session";
import type { Dashboard, Dataset, WidgetType } from "../lib/types";

export function useDataset(datasetId: string | undefined) {
  const orgId = useOrgId();
  return useQuery<{ dataset: Dataset }>({
    queryKey: ["dataset", orgId, datasetId],
    queryFn: () => api(`/api/orgs/${orgId}/datasets/${datasetId}`),
    enabled: !!datasetId,
  });
}

export function DashboardPage() {
  const { dashboardId } = useParams();
  const orgId = useOrgId();
  const p = useOrgPath();
  const nav = useNavigate();
  const [params, setParams] = useSearchParams();
  const editing = params.get("edit") === "1";
  const { can } = useRole();

  const dq = useQuery<{ dashboard: Dashboard }>({ queryKey: ["dashboard", orgId, dashboardId], queryFn: () => api(`/api/orgs/${orgId}/dashboards/${dashboardId}`) });
  const d = dq.data?.dashboard;
  const dsq = useDataset(d?.dataset_id);
  const ds = dsq.data?.dataset;
  const source = useMemo(() => internalSource(orgId, d?.dataset_id ?? "", ds?.current_version?.id ?? ""), [orgId, d?.dataset_id, ds?.current_version?.id]);
  const ix = useInteraction();
  const ed = useEditor();
  const [share, setShare] = useState(false);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [picker, setPicker] = useState(false);
  const [discard, setDiscard] = useState(false);
  const [rename, setRename] = useState<string | null>(null);

  // load the draft into the editor when entering edit mode
  useEffect(() => {
    if (editing && d?.draft_config) ed.load(d.draft_config);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editing, d?.id]);

  const cfg = editing ? ed.config ?? d?.draft_config : d?.config;
  const fields = useMemo(() => fieldOptions(ds?.current_version?.schema ?? [], ds?.calculated_fields ?? []), [ds]);

  const save = useMutation({
    mutationFn: (snapshot?: unknown) =>
      api<{ revision: number; has_unpublished_changes: boolean }>(`/api/orgs/${orgId}/dashboards/${dashboardId}/draft`, {
        method: "PUT",
        body: { config: snapshot ?? useEditor.getState().config, revision: d!.revision },
      }),
    onSuccess: (r, snapshot) => {
      // only clear the dirty flag if nothing changed while the request was in flight
      if (!snapshot || snapshot === useEditor.getState().config) ed.markSaved();
      // keep the cached revision current without reloading the draft into the editor
      queryClient.setQueryData(["dashboard", orgId, dashboardId], (old: any) =>
        old ? { dashboard: { ...old.dashboard, revision: r.revision, has_unpublished_changes: r.has_unpublished_changes } } : old,
      );
      queryClient.invalidateQueries({ queryKey: ["dashboards", orgId] });
    },
    onError: (e) => {
      if (e instanceof ApiError && e.status === 409) toast.error("Someone else changed this dashboard. Reload to get the latest version — your unsaved edits are still on screen.");
      else toast.error(`Couldn't save: ${errorMessage(e)}`);
    },
  });
  const publish = useMutation({
    mutationFn: async () => {
      if (ed.dirty) await save.mutateAsync(useEditor.getState().config);
      return api(`/api/orgs/${orgId}/dashboards/${dashboardId}/publish`, { method: "POST" });
    },
    onSuccess: () => {
      toast.success("Published. Viewers and share links now see this version.");
      queryClient.setQueryData(["dashboard", orgId, dashboardId], (old: any) =>
        old ? { dashboard: { ...old.dashboard, has_unpublished_changes: false, is_published: true, config: useEditor.getState().config ?? old.dashboard.config } } : old,
      );
      queryClient.invalidateQueries({ queryKey: ["dashboard", orgId, dashboardId] });
      queryClient.invalidateQueries({ queryKey: ["dashboards", orgId] });
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const discardDraft = useMutation({
    mutationFn: () => api(`/api/orgs/${orgId}/dashboards/${dashboardId}/discard-draft`, { method: "POST" }),
    onSuccess: () => {
      setDiscard(false);
      ed.markSaved();
      queryClient.invalidateQueries({ queryKey: ["dashboard", orgId, dashboardId] });
      toast.success("Draft discarded.");
    },
  });
  const patch = useMutation({
    mutationFn: (body: Record<string, unknown>) => api(`/api/orgs/${orgId}/dashboards/${dashboardId}`, { method: "PATCH", body }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["dashboard", orgId, dashboardId] });
      queryClient.invalidateQueries({ queryKey: ["dashboards", orgId] });
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const duplicate = useMutation({
    mutationFn: () => api<{ dashboard: Dashboard }>(`/api/orgs/${orgId}/dashboards/${dashboardId}/duplicate`, { method: "POST" }),
    onSuccess: (r) => nav(p(`/dashboards/${r.dashboard.id}?edit=1`)),
  });
  const remove = useMutation({
    mutationFn: () => api(`/api/orgs/${orgId}/dashboards/${dashboardId}`, { method: "DELETE" }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["dashboards", orgId] });
      nav(p("/dashboards"));
    },
  });
  const [confirmDelete, setConfirmDelete] = useState(false);

  // autosave the draft shortly after edits stop
  useEffect(() => {
    if (!editing || !ed.dirty || save.isPending) return;
    const t = setTimeout(() => save.mutate(useEditor.getState().config), 1500);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ed.config, editing, ed.dirty]);

  // keyboard shortcuts
  const onKey = useCallback(
    (e: KeyboardEvent) => {
      if (!editing) return;
      const mod = e.metaKey || e.ctrlKey;
      const t = e.target as HTMLElement;
      if (t.closest("input, textarea, select, [contenteditable]")) return;
      if (mod && e.key.toLowerCase() === "z") {
        e.preventDefault();
        if (e.shiftKey) ed.redo();
        else ed.undo();
      } else if (mod && e.key.toLowerCase() === "y") {
        e.preventDefault();
        ed.redo();
      } else if (mod && e.key.toLowerCase() === "s") {
        e.preventDefault();
        save.mutate();
      } else if ((e.key === "Delete" || e.key === "Backspace") && ed.selectedId) {
        ed.removeWidget(ed.selectedId);
      } else if (e.key === "Escape") ed.select(null);
    },
    [editing, ed, save],
  );
  useEffect(() => {
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onKey]);

  // warn before leaving with unsaved edits
  const blocker = useBlocker(({ currentLocation, nextLocation }) => editing && ed.dirty && currentLocation.pathname !== nextLocation.pathname);
  useEffect(() => {
    const h = (e: BeforeUnloadEvent) => {
      if (editing && ed.dirty) e.preventDefault();
    };
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [editing, ed.dirty]);

  if (dq.isLoading)
    return (
      <div className="space-y-4 p-8">
        <Skeleton className="h-7 w-80" />
        <div className="grid grid-cols-4 gap-4">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-28" />)}</div>
        <Skeleton className="h-72" />
      </div>
    );
  if (dq.error || !d) return <div className="p-8"><ErrorState error={dq.error ?? "Dashboard not found"} onRetry={() => dq.refetch()} /></div>;

  const selected = editing ? cfg?.widgets.find((w) => w.id === ed.selectedId) : undefined;
  const filtersForExport = cfg ? globalFilters(cfg, ix.controls, ix.cross) : [];
  const versionNote = ds?.current_version ? `Data v${ds.current_version.version_number} · refreshed ${timeAgo(ds.current_version.completed_at)}` : "";

  const addWidget = (type: WidgetType) => {
    const base = { id: "tmp", type, title: type === "text" ? "Notes" : "New chart", query: {}, options: {}, layout: { x: 0, y: 0, w: 6, h: 7 } } as any;
    ed.addWidget({ type, title: base.title, query: type === "text" || type === "insights" ? {} : adaptQuery(base, type, fields), options: type === "text" ? { text: "" } : {} });
    setPicker(false);
  };

  return (
    <div className="flex h-full min-h-0">
      <div className="min-w-0 flex-1 overflow-y-auto">
        {/* header */}
        <div className="sticky top-0 z-20 border-b border-line bg-bg/90 px-4 py-3 backdrop-blur sm:px-6">
          <div className="flex flex-wrap items-center gap-3">
            <div className="min-w-[16rem] flex-1">
              <div className="text-[12px] text-ink-3">
                <Link to={p("/dashboards")} className="hover:text-ink">Dashboards</Link> /{" "}
                <Link to={p(`/datasets/${d.dataset_id}`)} className="hover:text-ink">{d.dataset_name}</Link>
              </div>
              <div className="flex items-center gap-2">
                <h1 className="truncate text-[17px] font-semibold tracking-tight">{d.name}</h1>
                {can("editor") && (
                  <IconButton label="Rename dashboard" onClick={() => setRename(d.name)}><Pencil className="size-3.5" /></IconButton>
                )}
                {editing ? (
                  <Badge tone={ed.dirty || save.isPending ? "warning" : "neutral"}>{save.isPending ? "Saving…" : ed.dirty ? "Unsaved changes" : "Draft saved"}</Badge>
                ) : d.has_unpublished_changes && can("editor") ? (
                  <Badge tone="warning">Draft has unpublished changes</Badge>
                ) : !d.is_published ? (
                  <Badge>Not published</Badge>
                ) : null}
              </div>
              {versionNote && <div className="text-[12px] text-ink-3">{versionNote}</div>}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {editing ? (
                <>
                  <IconButton label="Undo (Ctrl+Z)" onClick={ed.undo} disabled={!ed.past.length}><Undo2 className="size-4" /></IconButton>
                  <IconButton label="Redo (Ctrl+Shift+Z)" onClick={ed.redo} disabled={!ed.future.length}><Redo2 className="size-4" /></IconButton>
                  <Button icon={<Plus className="size-3.5" />} onClick={() => setPicker(true)}>Add widget</Button>
                  <Button icon={<FilterIcon className="size-3.5" />} onClick={() => setFiltersOpen(true)}>Filters</Button>
                  <Button icon={<FunctionSquare className="size-3.5" />} onClick={() => nav(p(`/datasets/${d.dataset_id}/fields`))}>Fields</Button>
                  <Button onClick={() => save.mutate()} loading={save.isPending} disabled={!ed.dirty}>Save draft</Button>
                  <Button variant="primary" onClick={() => publish.mutate()} loading={publish.isPending}>Publish</Button>
                  <Button variant="ghost" icon={<Eye className="size-3.5" />} onClick={() => {
                    const refresh = () => queryClient.invalidateQueries({ queryKey: ["dashboard", orgId, dashboardId] });
                    if (ed.dirty) save.mutate(undefined, { onSettled: refresh });
                    else refresh();
                    setParams({});
                    ed.select(null);
                  }}>Done</Button>
                </>
              ) : (
                <>
                  <Menu
                    trigger={(t) => <Button {...t} icon={<Download className="size-3.5" />}>Export</Button>}
                    items={[
                      { label: "PDF report", onSelect: () => exportInternal(orgId, { format: "pdf", dashboard_id: d.id, filters: filtersForExport }, "PDF") },
                      { label: "PowerPoint (PPTX)", onSelect: () => exportInternal(orgId, { format: "pptx", dashboard_id: d.id, filters: filtersForExport }, "PowerPoint") },
                      { label: "Dataset as CSV (filtered)", onSelect: () => exportInternal(orgId, { format: "csv", dataset_id: d.dataset_id, filters: filtersForExport }, "CSV") },
                    ]}
                  />
                  {can("editor") && <Button icon={<Share2 className="size-3.5" />} onClick={() => setShare(true)}>Share</Button>}
                  {can("editor") && <Button variant="primary" icon={<Pencil className="size-3.5" />} onClick={() => setParams({ edit: "1" })}>Edit</Button>}
                  {can("editor") && (
                    <Menu
                      trigger={(t) => <IconButton label="More actions" {...t}><MoreHorizontal className="size-4" /></IconButton>}
                      items={[
                        { label: "Duplicate", onSelect: () => duplicate.mutate() },
                        ...(d.has_unpublished_changes ? [{ label: "Discard draft changes", onSelect: () => setDiscard(true) }] : []),
                        { label: "Regenerate from data…", icon: <Wand2 className="size-3.5" />, onSelect: () => nav(p(`/datasets/${d.dataset_id}?regenerate=1`)) },
                        "sep" as const,
                        { label: "Delete dashboard", danger: true, onSelect: () => setConfirmDelete(true) },
                      ]}
                    />
                  )}
                </>
              )}
            </div>
          </div>
          {cfg && (
            <div className="mt-3">
              <FilterBar
                controls={cfg.filters}
                values={ix.controls}
                onChange={ix.setControl}
                cross={ix.cross}
                onClearCross={(i) => ix.setCross(ix.cross.filter((_, j) => j !== i))}
                onReset={ix.reset}
                source={source}
              />
            </div>
          )}
        </div>

        <div className="p-4 sm:p-6">
          {ds?.status === "processing" && <div className="mb-4"><Callout title="A new data version is processing">Charts show the current snapshot until the new one is ready.</Callout></div>}
          {editing && (
            <p className="mb-3 text-[12px] text-ink-3">
              Drag the <span aria-hidden>⋮⋮</span> handle to move, drag corners to resize, click a widget to configure it. <Kbd>Ctrl</Kbd>+<Kbd>Z</Kbd> undo · <Kbd>Ctrl</Kbd>+<Kbd>S</Kbd> save · <Kbd>Del</Kbd> remove
            </p>
          )}
          {cfg && cfg.widgets.length === 0 ? (
            <div className="rounded-xl border border-dashed border-line-strong p-12 text-center">
              <h2 className="text-[15px] font-semibold">This dashboard is empty</h2>
              <p className="mt-1 text-[13px] text-ink-3">{can("editor") ? "Add charts, KPIs and tables from your dataset." : "An editor hasn't added any charts yet."}</p>
              {can("editor") && <Button className="mt-4" variant="primary" icon={<Plus className="size-3.5" />} onClick={() => { if (!editing) setParams({ edit: "1" }); setPicker(true); }}>Add widget</Button>}
            </div>
          ) : cfg && d.dataset_id && ds ? (
            <Canvas
              cfg={cfg}
              source={source}
              ix={ix}
              editing={editing}
              selectedId={ed.selectedId}
              onSelect={(id) => ed.select(id)}
              onLayout={(l) => ed.setLayout(l as any)}
              onDuplicate={(id) => ed.duplicateWidget(id)}
              onRemove={(id) => ed.removeWidget(id)}
              onExport={(w, fmt, filters) => exportInternal(orgId, { format: fmt, dashboard_id: d.id, widget_id: w.id, filters, use_draft: editing }, `${w.title} ${fmt.toUpperCase()}`)}
            />
          ) : dsq.error ? (
            <ErrorState error={dsq.error} onRetry={() => dsq.refetch()} />
          ) : (
            <Skeleton className="h-96 w-full" />
          )}
        </div>
      </div>

      {editing && selected && (
        <div className={clsx("w-80 shrink-0 border-l border-line bg-panel", "fixed inset-y-0 right-0 z-30 shadow-xl lg:static lg:shadow-none")}>
          <ChartConfigPanel
            w={selected}
            fields={fields}
            onChange={(patch, coalesce) => ed.updateWidget(selected.id, patch, coalesce)}
            onRemove={() => ed.removeWidget(selected.id)}
            onClose={() => ed.select(null)}
          />
        </div>
      )}

      <Modal open={picker} onClose={() => setPicker(false)} title="Add a widget" width="max-w-2xl">
        <WidgetPicker onPick={addWidget} />
      </Modal>
      {filtersOpen && cfg && (
        <FilterManager open onClose={() => setFiltersOpen(false)} filters={cfg.filters} widgets={cfg.widgets} fields={fields} onSave={(f) => ed.setFilters(f)} />
      )}
      {share && <ShareDialog open onClose={() => setShare(false)} orgId={orgId} dashboardId={d.id} published={d.is_published} />}
      <ConfirmDialog open={discard} onClose={() => setDiscard(false)} onConfirm={() => discardDraft.mutate()} loading={discardDraft.isPending} danger title="Discard draft changes?" description="The draft goes back to the published version." confirmLabel="Discard" />
      <ConfirmDialog open={confirmDelete} onClose={() => setConfirmDelete(false)} onConfirm={() => remove.mutate()} loading={remove.isPending} danger title={`Delete “${d.name}”?`} description="Share links stop working. The dataset is not deleted." confirmLabel="Delete dashboard" />
      <ConfirmDialog
        open={blocker.state === "blocked"}
        onClose={() => blocker.reset?.()}
        onConfirm={() => blocker.proceed?.()}
        title="Leave without saving?"
        description="Your latest edits haven't been saved to the draft yet."
        confirmLabel="Leave"
        danger
      />
      <Modal
        open={rename !== null}
        onClose={() => setRename(null)}
        title="Rename dashboard"
        footer={<><Button onClick={() => setRename(null)}>Cancel</Button><Button variant="primary" disabled={!rename?.trim()} loading={patch.isPending} onClick={() => patch.mutate({ name: rename!.trim() }, { onSuccess: () => setRename(null) })}>Save</Button></>}
      >
        <Input aria-label="Dashboard name" value={rename ?? ""} onChange={(e) => setRename(e.target.value)} autoFocus />
      </Modal>
    </div>
  );
}
