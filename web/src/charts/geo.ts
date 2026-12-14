/** Lazy-loaded map geometries (TopoJSON -> GeoJSON) registered with ECharts on first use. */
import type { FeatureCollection } from "geojson";

const ALIASES: Record<string, string> = {
  "united states": "United States of America", usa: "United States of America", us: "United States of America",
  "u.s.": "United States of America", "u.s.a.": "United States of America", america: "United States of America",
  uk: "United Kingdom", "great britain": "United Kingdom", britain: "United Kingdom", england: "United Kingdom",
  "south korea": "South Korea", "republic of korea": "South Korea", korea: "South Korea",
  "north korea": "North Korea", russia: "Russia", "russian federation": "Russia", "czech republic": "Czechia",
  "ivory coast": "Côte d'Ivoire", "cote d'ivoire": "Côte d'Ivoire", "democratic republic of the congo": "Dem. Rep. Congo",
  drc: "Dem. Rep. Congo", "republic of the congo": "Congo", "dominican republic": "Dominican Rep.",
  "bosnia and herzegovina": "Bosnia and Herz.", uae: "United Arab Emirates", "central african republic": "Central African Rep.",
  "south sudan": "S. Sudan", "equatorial guinea": "Eq. Guinea", "solomon islands": "Solomon Is.", "western sahara": "W. Sahara",
  eswatini: "eSwatini", swaziland: "eSwatini", "north macedonia": "Macedonia", burma: "Myanmar", "viet nam": "Vietnam",
  "lao pdr": "Laos", "falkland islands": "Falkland Is.", "east timor": "Timor-Leste",
};

const US_ABBR: Record<string, string> = {
  AL: "Alabama", AK: "Alaska", AZ: "Arizona", AR: "Arkansas", CA: "California", CO: "Colorado", CT: "Connecticut",
  DE: "Delaware", DC: "District of Columbia", FL: "Florida", GA: "Georgia", HI: "Hawaii", ID: "Idaho", IL: "Illinois",
  IN: "Indiana", IA: "Iowa", KS: "Kansas", KY: "Kentucky", LA: "Louisiana", ME: "Maine", MD: "Maryland",
  MA: "Massachusetts", MI: "Michigan", MN: "Minnesota", MS: "Mississippi", MO: "Missouri", MT: "Montana",
  NE: "Nebraska", NV: "Nevada", NH: "New Hampshire", NJ: "New Jersey", NM: "New Mexico", NY: "New York",
  NC: "North Carolina", ND: "North Dakota", OH: "Ohio", OK: "Oklahoma", OR: "Oregon", PA: "Pennsylvania",
  RI: "Rhode Island", SC: "South Carolina", SD: "South Dakota", TN: "Tennessee", TX: "Texas", UT: "Utah",
  VT: "Vermont", VA: "Virginia", WA: "Washington", WV: "West Virginia", WI: "Wisconsin", WY: "Wyoming", PR: "Puerto Rico",
};

export type MapScope = "world" | "us";

const loaded = new Map<MapScope, Promise<Set<string>>>();

export function loadMap(scope: MapScope, register: (name: string, geo: FeatureCollection) => void): Promise<Set<string>> {
  if (!loaded.has(scope)) {
    loaded.set(
      scope,
      (async () => {
        const { feature } = await import("topojson-client");
        if (scope === "world") {
          const topo: any = (await import("world-atlas/countries-110m.json")).default;
          const fc = feature(topo, topo.objects.countries) as unknown as FeatureCollection;
          fc.features = fc.features.filter((f) => f.properties?.name !== "Antarctica");
          register("world", fc);
          return new Set(fc.features.map((f) => String(f.properties?.name)));
        }
        const topo: any = (await import("us-atlas/states-albers-10m.json")).default;
        const fc = feature(topo, topo.objects.states) as unknown as FeatureCollection;
        register("us", fc);
        return new Set(fc.features.map((f) => String(f.properties?.name)));
      })(),
    );
  }
  return loaded.get(scope)!;
}

/** Map a data value to a feature name; returns null when unmatched (reported to the user). */
export function matchRegion(value: unknown, scope: MapScope, names: Set<string>): string | null {
  if (value === null || value === undefined) return null;
  const raw = String(value).trim();
  if (names.has(raw)) return raw;
  if (scope === "us") {
    const full = US_ABBR[raw.toUpperCase()];
    if (full) return full;
  } else {
    const alias = ALIASES[raw.toLowerCase()];
    if (alias && names.has(alias)) return alias;
  }
  const lower = raw.toLowerCase();
  for (const n of names) if (n.toLowerCase() === lower) return n;
  return null;
}

export function guessScope(values: unknown[]): MapScope {
  const names = new Set(Object.values(US_ABBR).map((s) => s.toLowerCase()));
  const hits = values.filter((v) => typeof v === "string" && (names.has(v.toLowerCase()) || US_ABBR[v.toUpperCase()])).length;
  return hits > values.length / 2 ? "us" : "world";
}
