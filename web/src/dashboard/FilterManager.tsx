import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Button, Checkbox, EmptyState, Field, IconButton, Input, Modal, Select } from "../components/ui";
import { NUMERIC_TYPES, TIME_TYPES } from "../lib/format";
import type { FilterControl, Widget } from "../lib/types";
import type { FieldOption } from "./ChartConfigPanel";
import { newId } from "./model";

const TYPE_LABEL: Record<FilterControl["type"], string> = {
  multi_select: "Dropdown (pick values)",
  date_range: "Date range",
  numeric_range: "Number range",
  search: "Text search",
};

function defaultType(f?: FieldOption): FilterControl["type"] {
  if (!f) return "multi_select";
  if (TIME_TYPES.has(f.type)) return "date_range";
  if (NUMERIC_TYPES.has(f.type)) return "numeric_range";
  if (f.type === "text" || f.type === "identifier") return "search";
  return "multi_select";
}

export function FilterManager({ open, onClose, filters, widgets, fields, onSave }: { open: boolean; onClose: () => void; filters: FilterControl[]; widgets: Widget[]; fields: FieldOption[]; onSave: (f: FilterControl[]) => void }) {
  const [draft, setDraft] = useState<FilterControl[]>(filters);
  const usable = fields.filter((f) => f.calcKind !== "aggregate");
  const set = (i: number, patch: Partial<FilterControl>) => setDraft((d) => d.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  const queryable = widgets.filter((w) => w.type !== "text");
  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Dashboard filters"
      description="Filters appear above the dashboard. Each can apply to every widget or only the ones you choose."
      width="max-w-2xl"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={() => { onSave(draft.filter((f) => f.field)); onClose(); }}>
            Apply filters
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        {draft.length === 0 && <EmptyState title="No filters yet" description="Add a filter so viewers can slice the dashboard by region, date, product and more." />}
        {draft.map((f, i) => (
          <div key={f.id} className="space-y-3 rounded-lg border border-line p-3">
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-[1fr_1fr_1fr_auto]">
              <Field label="Field">
                {(id) => (
                  <Select id={id} value={f.field} onChange={(e) => {
                    const nf = usable.find((x) => x.name === e.target.value);
                    set(i, { field: e.target.value, label: f.label && f.label !== f.field ? f.label : e.target.value, type: defaultType(nf) });
                  }}>
                    <option value="">Choose a field…</option>
                    {usable.map((x) => <option key={x.name} value={x.name}>{x.name}</option>)}
                  </Select>
                )}
              </Field>
              <Field label="Control">
                {(id) => (
                  <Select id={id} value={f.type} onChange={(e) => set(i, { type: e.target.value as FilterControl["type"] })}>
                    {Object.entries(TYPE_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                  </Select>
                )}
              </Field>
              <Field label="Label">{(id) => <Input id={id} value={f.label} onChange={(e) => set(i, { label: e.target.value })} />}</Field>
              <div className="flex items-end">
                <IconButton label="Remove filter" onClick={() => setDraft((d) => d.filter((_, j) => j !== i))}>
                  <Trash2 className="size-4" />
                </IconButton>
              </div>
            </div>
            <div className="space-y-2">
              <Checkbox checked={f.scope === "all"} onChange={(v) => set(i, { scope: v ? "all" : queryable.map((w) => w.id) })} label="Apply to all widgets" />
              {f.scope !== "all" && (
                <div className="grid grid-cols-1 gap-1.5 pl-6 sm:grid-cols-2">
                  {queryable.map((w) => (
                    <Checkbox
                      key={w.id}
                      checked={(f.scope as string[]).includes(w.id)}
                      onChange={(v) => set(i, { scope: v ? [...(f.scope as string[]), w.id] : (f.scope as string[]).filter((s) => s !== w.id) })}
                      label={w.title || w.type}
                    />
                  ))}
                </div>
              )}
            </div>
          </div>
        ))}
        <Button icon={<Plus className="size-3.5" />} onClick={() => setDraft((d) => [...d, { id: newId("f"), type: "multi_select", field: "", label: "", scope: "all" }])}>
          Add filter
        </Button>
      </div>
    </Modal>
  );
}
