import { useEditor } from "./editorStore";
import type { DashboardConfig } from "../lib/types";

const cfg = (): DashboardConfig =>
  ({ version: 1, widgets: [{ id: "a", type: "kpi", title: "A", layout: { x: 0, y: 0, w: 3, h: 3 }, query: {}, options: {} }], filters: [{ id: "f", field: "Region", type: "multi_select", label: "Region", scope: ["a"] }] }) as unknown as DashboardConfig;

describe("editor store", () => {
  beforeEach(() => useEditor.getState().load(cfg()));

  it("undoes and redoes edits", () => {
    const s = useEditor.getState();
    s.updateWidget("a", { title: "B" });
    expect(useEditor.getState().config!.widgets[0].title).toBe("B");
    expect(useEditor.getState().dirty).toBe(true);
    useEditor.getState().undo();
    expect(useEditor.getState().config!.widgets[0].title).toBe("A");
    useEditor.getState().redo();
    expect(useEditor.getState().config!.widgets[0].title).toBe("B");
  });

  it("coalesces rapid typing into a single undo step", () => {
    const s = useEditor.getState();
    s.updateWidget("a", { title: "A1" }, "title");
    s.updateWidget("a", { title: "A12" }, "title");
    s.updateWidget("a", { title: "A123" }, "title");
    expect(useEditor.getState().past).toHaveLength(1);
    useEditor.getState().undo();
    expect(useEditor.getState().config!.widgets[0].title).toBe("A");
  });

  it("ignores no-op changes (e.g. a layout callback with identical positions)", () => {
    useEditor.getState().setLayout([{ i: "a", x: 0, y: 0, w: 3, h: 3 }]);
    expect(useEditor.getState().dirty).toBe(false);
    expect(useEditor.getState().past).toHaveLength(0);
  });

  it("removing a widget also drops it from filter scopes", () => {
    useEditor.getState().removeWidget("a");
    const c = useEditor.getState().config!;
    expect(c.widgets).toHaveLength(0);
    expect(c.filters[0].scope).toEqual([]);
  });

  it("adds widgets below the existing ones and selects them", () => {
    const id = useEditor.getState().addWidget({ type: "line", title: "L", query: {}, options: {} } as never);
    const added = useEditor.getState().config!.widgets.find((w) => w.id === id)!;
    expect(added.layout.y).toBe(3);
    expect(useEditor.getState().selectedId).toBe(id);
  });
});
