import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import ReactGridLayout, { type Layout, useContainerWidth } from "react-grid-layout";
import { DataTable } from "../charts/WidgetBody";
import { Button, ErrorState, Modal, SkeletonRows } from "../components/ui";
import { formatPeriod } from "../lib/format";
import type { DashboardConfig, Filter, Widget } from "../lib/types";
import { type ControlValue, type CrossFilter, type DataSource, type DrillState, filtersForWidget, nextGranularity } from "./model";
import { WidgetCard } from "./WidgetCard";

export interface Interaction {
  controls: Record<string, ControlValue>;
  setControl: (id: string, v: ControlValue | undefined) => void;
  cross: CrossFilter[];
  setCross: (c: CrossFilter[]) => void;
  drill: Record<string, DrillState>;
  setDrill: (d: Record<string, DrillState>) => void;
  reset: () => void;
}

export function useInteraction(initial?: Record<string, ControlValue>): Interaction {
  const [controls, setControls] = useState<Record<string, ControlValue>>(initial ?? {});
  const [cross, setCross] = useState<CrossFilter[]>([]);
  const [drill, setDrill] = useState<Record<string, DrillState>>({});
  return {
    controls,
    setControl: (id, v) =>
      setControls((c) => {
        const n = { ...c };
        if (v === undefined) delete n[id];
        else n[id] = v;
        return n;
      }),
    cross,
    setCross,
    drill,
    setDrill,
    reset: () => {
      setControls({});
      setCross([]);
      setDrill({});
    },
  };
}

export function RecordsDialog({ open, onClose, source, filters, title }: { open: boolean; onClose: () => void; source: DataSource; filters: Filter[]; title: string }) {
  const [limit, setLimit] = useState(200);
  const q = useQuery({
    queryKey: ["records", source.cacheKey, filters, limit],
    queryFn: () => source.records!(filters, limit, 0),
    enabled: open && !!source.records,
    placeholderData: (p) => p,
  });
  return (
    <Modal open={open} onClose={onClose} title={title} description={q.data ? `${q.data.total.toLocaleString()} matching rows` : undefined} width="max-w-5xl">
      {q.isLoading ? (
        <SkeletonRows rows={8} />
      ) : q.error ? (
        <ErrorState error={q.error} onRetry={() => q.refetch()} />
      ) : q.data ? (
        <div className="space-y-3">
          <div className="h-[55vh] rounded-md border border-line">
            <DataTable columns={q.data.columns.filter((c) => c !== "__row")} rows={q.data.rows.map((r) => r.filter((_, i) => q.data!.columns[i] !== "__row"))} />
          </div>
          {q.data.rows.length < q.data.total && limit < 1000 && (
            <Button size="sm" loading={q.isFetching} onClick={() => setLimit((l) => Math.min(1000, l + 200))}>
              Load more ({q.data.rows.length.toLocaleString()} of {q.data.total.toLocaleString()} shown)
            </Button>
          )}
          {q.data.rows.length < q.data.total && limit >= 1000 && <p className="text-[12px] text-ink-3">Showing the first 1,000 rows. Export the dataset to see everything.</p>}
        </div>
      ) : null}
    </Modal>
  );
}

export function Canvas({
  cfg,
  source,
  ix,
  editing,
  selectedId,
  onSelect,
  onLayout,
  onDuplicate,
  onRemove,
  onExport,
}: {
  cfg: DashboardConfig;
  source: DataSource;
  ix: Interaction;
  editing?: boolean;
  selectedId?: string | null;
  onSelect?: (id: string) => void;
  onLayout?: (layout: Layout) => void;
  onDuplicate?: (id: string) => void;
  onRemove?: (id: string) => void;
  onExport?: (w: Widget, fmt: "png" | "csv", filters: Filter[]) => void;
}) {
  const { width, containerRef, mounted } = useContainerWidth();
  const [records, setRecords] = useState<{ title: string; filters: Filter[] } | null>(null);
  const mobile = width > 0 && width < 640;
  const layout = useMemo(
    () =>
      mobile
        ? [...cfg.widgets]
            .sort((a, b) => a.layout.y - b.layout.y || a.layout.x - b.layout.x)
            .reduce<{ items: Layout[number][]; y: number }>(
              (acc, w) => {
                const h = w.type === "kpi" ? 3 : Math.max(5, w.layout.h);
                acc.items.push({ i: w.id, x: 0, y: acc.y, w: 12, h, static: true });
                acc.y += h;
                return acc;
              },
              { items: [], y: 0 },
            ).items
        : cfg.widgets.map((w) => ({ i: w.id, ...w.layout, minW: 2, minH: 2, static: !editing })),
    [cfg.widgets, editing, mobile],
  );

  const handleCategory = (w: Widget, c: { field: string; value: unknown; granularity: string | null }) => {
    // time dimension -> drill down (year -> quarter -> month -> day -> records)
    if (c.granularity) {
      const cur = ix.drill[w.id]?.path ?? [];
      const g = cur.length ? nextGranularity(cur[cur.length - 1].granularity) : c.granularity;
      const value = String(c.value).slice(0, 10);
      if (g === "day" || !nextGranularity(g ?? "")) {
        const filters = filtersForWidget(w, cfg, ix.controls, ix.cross, ix.drill[w.id]);
        if (source.records) setRecords({ title: `${w.title} · ${formatPeriod(value, "day")}`, filters: [...filters, { field: c.field, op: "period", granularity: "day", value }] });
        return;
      }
      ix.setDrill({ ...ix.drill, [w.id]: { path: [...cur, { granularity: g!, value, label: formatPeriod(value, g) }] } });
      return;
    }
    // categorical -> toggle cross filter on every other widget
    const existing = ix.cross.findIndex((x) => x.sourceWidget === w.id && x.field === c.field);
    if (existing >= 0 && ix.cross[existing].values.length === 1 && ix.cross[existing].values[0] === c.value) {
      ix.setCross(ix.cross.filter((_, i) => i !== existing));
    } else {
      ix.setCross([...ix.cross.filter((x) => x.sourceWidget !== w.id), { sourceWidget: w.id, field: c.field, values: [c.value] }]);
    }
  };

  return (
    <div ref={containerRef} className="w-full">
      {mounted && width > 0 && (
        <ReactGridLayout
          layout={layout}
          width={width}
          gridConfig={{ cols: 12, rowHeight: 44, margin: [14, 14], containerPadding: [0, 0] }}
          dragConfig={{ enabled: !!editing && !mobile, handle: ".widget-drag-handle" }}
          resizeConfig={{ enabled: !!editing && !mobile }}
          // commit only user gestures: onLayoutChange also fires on mount/compaction, which would
          // otherwise mark an untouched draft as changed
          onDragStop={(l) => editing && !mobile && onLayout?.(l)}
          onResizeStop={(l) => editing && !mobile && onLayout?.(l)}
        >
          {cfg.widgets.map((w) => {
            const filters = filtersForWidget(w, cfg, ix.controls, ix.cross, ix.drill[w.id]);
            const ownCross = ix.cross.find((x) => x.sourceWidget === w.id)?.values;
            return (
              <div key={w.id}>
                <WidgetCard
                  widget={w}
                  source={source}
                  filters={filters}
                  drill={ix.drill[w.id]}
                  activeCross={ownCross}
                  editing={editing}
                  selected={selectedId === w.id}
                  onSelect={() => onSelect?.(w.id)}
                  onCategoryClick={handleCategory}
                  onDrillUp={(_, depth) => {
                    const cur = ix.drill[w.id]?.path ?? [];
                    const n = { ...ix.drill };
                    if (depth === 0) delete n[w.id];
                    else n[w.id] = { path: cur.slice(0, depth) };
                    ix.setDrill(n);
                  }}
                  onShowRecords={source.records ? (_, f) => setRecords({ title: `${w.title} · underlying records`, filters: f }) : undefined}
                  onExport={onExport ? (ww, fmt) => onExport(ww, fmt, filters) : undefined}
                  onDuplicate={() => onDuplicate?.(w.id)}
                  onRemove={() => onRemove?.(w.id)}
                />
              </div>
            );
          })}
        </ReactGridLayout>
      )}
      {records && <RecordsDialog open onClose={() => setRecords(null)} source={source} filters={records.filters} title={records.title} />}
    </div>
  );
}
