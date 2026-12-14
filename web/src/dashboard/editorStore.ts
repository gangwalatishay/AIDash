import { create } from "zustand";
import type { DashboardConfig, FilterControl, Widget } from "../lib/types";
import { newId } from "./model";

const MAX_HISTORY = 100;

interface EditorState {
  config: DashboardConfig | null;
  past: DashboardConfig[];
  future: DashboardConfig[];
  dirty: boolean;
  selectedId: string | null;
  load: (c: DashboardConfig) => void;
  /** Apply a change; `coalesce` merges rapid edits of the same kind (typing, dragging) into one undo step. */
  apply: (fn: (c: DashboardConfig) => DashboardConfig, coalesce?: string) => void;
  undo: () => void;
  redo: () => void;
  select: (id: string | null) => void;
  markSaved: () => void;
  updateWidget: (id: string, patch: Partial<Widget>, coalesce?: string) => void;
  addWidget: (w: Omit<Widget, "id" | "layout"> & { layout?: Widget["layout"] }) => string;
  removeWidget: (id: string) => void;
  duplicateWidget: (id: string) => void;
  setLayout: (items: { i: string; x: number; y: number; w: number; h: number }[]) => void;
  setFilters: (f: FilterControl[]) => void;
}

let lastCoalesce: { key: string; at: number } | null = null;

export const useEditor = create<EditorState>((set, get) => ({
  config: null,
  past: [],
  future: [],
  dirty: false,
  selectedId: null,
  load: (c) => {
    lastCoalesce = null;
    set({ config: structuredClone(c), past: [], future: [], dirty: false, selectedId: null });
  },
  apply: (fn, coalesce) => {
    const cur = get().config;
    if (!cur) return;
    const next = fn(structuredClone(cur));
    if (JSON.stringify(next) === JSON.stringify(cur)) return;
    const now = Date.now();
    const merge = coalesce && lastCoalesce && lastCoalesce.key === coalesce && now - lastCoalesce.at < 1200;
    lastCoalesce = coalesce ? { key: coalesce, at: now } : null;
    set((s) => ({
      config: next,
      past: merge ? s.past : [...s.past, cur].slice(-MAX_HISTORY),
      future: [],
      dirty: true,
    }));
  },
  undo: () => {
    const { past, config, future } = get();
    if (!past.length || !config) return;
    lastCoalesce = null;
    set({ config: past[past.length - 1], past: past.slice(0, -1), future: [config, ...future], dirty: true });
  },
  redo: () => {
    const { past, config, future } = get();
    if (!future.length || !config) return;
    lastCoalesce = null;
    set({ config: future[0], past: [...past, config], future: future.slice(1), dirty: true });
  },
  select: (id) => set({ selectedId: id }),
  markSaved: () => set({ dirty: false }),
  updateWidget: (id, patch, coalesce) =>
    get().apply((c) => ({ ...c, widgets: c.widgets.map((w) => (w.id === id ? { ...w, ...patch } : w)) }), coalesce ? `${id}:${coalesce}` : undefined),
  addWidget: (w) => {
    const id = newId("w");
    get().apply((c) => {
      const bottom = c.widgets.reduce((m, x) => Math.max(m, x.layout.y + x.layout.h), 0);
      const layout = w.layout ?? { x: 0, y: bottom, w: w.type === "kpi" ? 3 : 6, h: w.type === "kpi" ? 3 : 7 };
      return { ...c, widgets: [...c.widgets, { ...w, id, layout } as Widget] };
    });
    set({ selectedId: id });
    return id;
  },
  removeWidget: (id) => {
    get().apply((c) => ({
      ...c,
      widgets: c.widgets.filter((w) => w.id !== id),
      filters: c.filters.map((f) => (Array.isArray(f.scope) ? { ...f, scope: f.scope.filter((s) => s !== id) } : f)),
    }));
    if (get().selectedId === id) set({ selectedId: null });
  },
  duplicateWidget: (id) => {
    const src = get().config?.widgets.find((w) => w.id === id);
    if (!src) return;
    get().addWidget({ ...structuredClone(src), title: `${src.title} (copy)`, layout: { ...src.layout, y: src.layout.y + src.layout.h } });
  },
  setLayout: (items) =>
    get().apply((c) => {
      const pos = new Map(items.map((i) => [i.i, i]));
      return {
        ...c,
        widgets: c.widgets.map((w) => {
          const p = pos.get(w.id);
          return p ? { ...w, layout: { x: p.x, y: p.y, w: p.w, h: p.h } } : w;
        }),
      };
    }, "layout"),
  setFilters: (f) => get().apply((c) => ({ ...c, filters: f })),
}));
