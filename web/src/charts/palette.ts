/** Validated chart palette (light & dark are separately stepped, not flipped). Fixed order, never cycled:
 * series beyond 8 are folded into "Other" by the query layer (breakdown limit). */
export const CATEGORICAL = {
  light: ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"],
  dark: ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"],
};

/** Single-hue blue ramp for magnitude (choropleths). Near-zero recedes toward the surface. */
export const SEQUENTIAL = {
  light: ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"],
  dark: ["#0e3d7e", "#1757ac", "#2370cd", "#338ced", "#6aabf1", "#9dc8f7", "#cce3fd"],
};

/** Reserved for state, never used as a series colour. Always shipped with an icon/label. */
export const STATUS = { good: "#0aac23", warning: "#fbb315", serious: "#f18a59", critical: "#dc3c3d" };

export const OTHER_COLOR = { light: "#a1a1aa", dark: "#71717a" };

export interface ChartTheme {
  dark: boolean;
  series: string[];
  sequential: string[];
  surface: string;
  text: string;
  textMuted: string;
  grid: string;
  axis: string;
  other: string;
}

export function chartTheme(dark: boolean): ChartTheme {
  return dark
    ? { dark, series: CATEGORICAL.dark, sequential: SEQUENTIAL.dark, surface: "#131315", text: "#f2f2f3", textMuted: "#9a9aa1", grid: "#26262a", axis: "#34343a", other: OTHER_COLOR.dark }
    : { dark, series: CATEGORICAL.light, sequential: SEQUENTIAL.light, surface: "#ffffff", text: "#191919", textMuted: "#666666", grid: "#ececee", axis: "#d4d4d8", other: OTHER_COLOR.light };
}

/** Colour follows the entity, not its rank: a stable assignment per series name within a widget. */
export function colorFor(name: string, order: string[], theme: ChartTheme): string {
  if (name === "Other") return theme.other;
  const i = order.indexOf(name);
  return theme.series[(i < 0 ? 0 : i) % theme.series.length];
}
