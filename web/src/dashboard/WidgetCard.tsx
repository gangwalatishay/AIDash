import { useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import { ChevronRight, Copy, GripVertical, MoreHorizontal, Pencil, Table2, Trash2, Rows3, Download } from "lucide-react";
import { Component, type ReactNode, useState } from "react";
import { ChartBody, type CategoryClick, InsightsBody, KpiBody, MapBody, NoData, TableBody, chartTheme } from "../charts/WidgetBody";
import { useTheme } from "../lib/session";
import type { Filter, KpiResult, QueryResult, Widget } from "../lib/types";
import { formatPeriod } from "../lib/format";
import { ErrorState, IconButton, Menu, Skeleton } from "../components/ui";
import { type DataSource, type DrillState, nextGranularity } from "./model";

/** Contains render errors to a single widget (one broken chart never blanks the dashboard). */
class WidgetBoundary extends Component<{ children: ReactNode; resetKey: string }, { error: Error | null; key: string }> {
  state = { error: null as Error | null, key: this.props.resetKey };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  static getDerivedStateFromProps(p: { resetKey: string }, s: { key: string; error: Error | null }) {
    return p.resetKey !== s.key ? { error: null, key: p.resetKey } : null;
  }
  render() {
    return this.state.error ? <ErrorState compact error={new Error("This chart could not be displayed.")} /> : this.props.children;
  }
}

export interface WidgetCardProps {
  widget: Widget;
  source: DataSource;
  filters: Filter[];
  drill?: DrillState;
  activeCross?: unknown[];
  editing?: boolean;
  selected?: boolean;
  onSelect?: () => void;
  onCategoryClick?: (w: Widget, c: CategoryClick) => void;
  onDrillUp?: (w: Widget, depth: number) => void;
  onShowRecords?: (w: Widget, filters: Filter[]) => void;
  onExport?: (w: Widget, fmt: "png" | "csv") => void;
  onDuplicate?: () => void;
  onRemove?: () => void;
}

type WidgetData = Awaited<ReturnType<DataSource["query"]>> | Awaited<ReturnType<DataSource["insights"]>>;

function useWidgetData(w: Widget, source: DataSource, filters: Filter[], drill?: DrillState) {
  return useQuery<WidgetData>({
    queryKey: ["widget", source.cacheKey, w.type, w.query, w.id, filters, drill?.path],
    queryFn: (): Promise<WidgetData> => (w.type === "insights" ? source.insights(filters) : source.query(w, filters, drill)),
    enabled: w.type !== "text",
    placeholderData: (prev) => prev,
    staleTime: 60_000,
  });
}

export function WidgetCard(props: WidgetCardProps) {
  const { widget: w, source, filters, drill, editing, selected } = props;
  const [asTable, setAsTable] = useState(false);
  const [dark] = useTheme();
  const theme = chartTheme(dark);
  const q = useWidgetData(w, source, filters, drill);
  const timeDim = w.query.dimensions?.[0]?.granularity;
  const canDrill = !!timeDim && !editing;

  const onCat = (c: CategoryClick) => {
    if (editing) return;
    props.onCategoryClick?.(w, c);
  };

  let body: ReactNode;
  if (w.type === "text") {
    body = <div className="h-full overflow-y-auto whitespace-pre-wrap text-[13px] leading-relaxed text-ink-2">{String(w.options.text ?? "")}</div>;
  } else if (q.isLoading) {
    body = w.type === "kpi" ? (
      <div className="space-y-2"><Skeleton className="h-8 w-32" /><Skeleton className="h-3 w-40" /></div>
    ) : (
      <Skeleton className="h-full w-full" />
    );
  } else if (q.error) {
    body = <ErrorState compact error={q.error} onRetry={() => q.refetch()} />;
  } else if (q.data) {
    const d: any = q.data;
    if (w.type === "kpi") body = <KpiBody w={w} r={d as KpiResult} theme={theme} />;
    else if (w.type === "insights") body = d.insights?.length ? <InsightsBody insights={d.insights} narrative={d.narrative} /> : <NoData message="No notable findings for this selection." />;
    else if (asTable || w.type === "table") body = <TableBody w={w} r={d as QueryResult} onCategoryClick={onCat} />;
    else if (w.type === "map") body = <MapBody w={w} r={d as QueryResult} theme={theme} onCategoryClick={onCat} />;
    else body = <ChartBody w={w} r={d as QueryResult} theme={theme} onCategoryClick={onCat} activeValues={props.activeCross} />;
  }

  const menu = [
    ...(w.type !== "kpi" && w.type !== "insights" && w.type !== "text" && w.type !== "table"
      ? [{ label: asTable ? "Show chart" : "Show as table", icon: <Table2 className="size-3.5" />, onSelect: () => setAsTable((v) => !v) }]
      : []),
    ...(props.onShowRecords && w.type !== "text" && w.type !== "insights"
      ? [{ label: "View underlying records", icon: <Rows3 className="size-3.5" />, onSelect: () => props.onShowRecords!(w, filters) }]
      : []),
    ...(props.onExport && w.type !== "text" && w.type !== "insights"
      ? [
          { label: "Download PNG", icon: <Download className="size-3.5" />, onSelect: () => props.onExport!(w, "png") },
          { label: "Download CSV", icon: <Download className="size-3.5" />, onSelect: () => props.onExport!(w, "csv") },
        ]
      : []),
    ...(editing
      ? [
          "sep" as const,
          { label: "Configure", icon: <Pencil className="size-3.5" />, onSelect: () => props.onSelect?.() },
          { label: "Duplicate", icon: <Copy className="size-3.5" />, onSelect: () => props.onDuplicate?.() },
          { label: "Remove", icon: <Trash2 className="size-3.5" />, danger: true, onSelect: () => props.onRemove?.() },
        ]
      : []),
  ];

  return (
    <section
      aria-label={w.title}
      aria-busy={q.isFetching || undefined}
      data-state={w.type === "text" ? "ready" : q.isError ? "error" : q.isFetching ? "loading" : q.data ? "ready" : "loading"}
      onClick={editing ? props.onSelect : undefined}
      className={clsx(
        "widget-card",
        "flex h-full flex-col rounded-[var(--radius-card)] border bg-panel p-3.5 transition-shadow",
        selected ? "border-accent ring-2 ring-accent/20" : "border-line",
        editing && "cursor-pointer hover:shadow-sm",
      )}
    >
      <header className="mb-2 flex min-h-6 items-start gap-1.5">
        {editing && <GripVertical className="widget-drag-handle mt-0.5 size-4 shrink-0 cursor-grab text-ink-3" aria-label="Drag to move" />}
        <div className="min-w-0 flex-1">
          <h3 className="truncate text-[13px] font-medium text-ink" title={w.title}>
            {w.title}
          </h3>
          {drill && drill.path.length > 0 && (
            <nav aria-label="Drill path" className="mt-0.5 flex flex-wrap items-center gap-0.5 text-[11px] text-ink-3">
              <button type="button" className="hover:text-ink hover:underline" onClick={() => props.onDrillUp?.(w, 0)}>
                All
              </button>
              {drill.path.map((p, i) => (
                <span key={i} className="inline-flex items-center gap-0.5">
                  <ChevronRight className="size-3" aria-hidden />
                  <button type="button" className="hover:text-ink hover:underline" onClick={() => props.onDrillUp?.(w, i + 1)} disabled={i === drill.path.length - 1}>
                    {p.label}
                  </button>
                </span>
              ))}
            </nav>
          )}
          {canDrill && !drill?.path.length && w.type !== "kpi" && (
            <p className="mt-0.5 text-[11px] text-ink-3">Click a {timeDim} to drill down</p>
          )}
        </div>
        {q.isFetching && !q.isLoading && <span className="mt-1 size-1.5 animate-pulse rounded-full bg-accent" aria-label="Updating" />}
        {menu.length > 0 && (
          <Menu
            trigger={(t) => (
              <IconButton label={`Options for ${w.title}`} {...t} onClick={(e) => { e.stopPropagation(); t.onClick(); }}>
                <MoreHorizontal className="size-4" />
              </IconButton>
            )}
            items={menu}
          />
        )}
      </header>
      <div className="min-h-0 flex-1">
        <WidgetBoundary resetKey={JSON.stringify([w.type, w.query, w.options, asTable])}>{body}</WidgetBoundary>
      </div>
      {(q.data as any)?.truncated && <p className="pt-1 text-[11px] text-ink-3">Showing the top results only.</p>}
    </section>
  );
}

export function drillLabel(granularity: string, value: unknown) {
  return formatPeriod(value, granularity);
}

export { nextGranularity };
