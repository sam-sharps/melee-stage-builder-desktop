// The piece library: categories, the Common/All scope, favorites, recents, search.
// Favorites and recents are per-browser (localStorage), like the in-game card
// favorites are per-card.

const FAVORITES_KEY = "msb.favorites";
const RECENTS_KEY = "msb.recents";
const RECENTS_LIMIT = 24;

export const CATEGORY_TABS = [
  { id: "all", label: "All types" },
  { id: "recent", label: "Recent" },
  { id: "favorites", label: "Favorites" },
  { id: "base", label: "Bases" },
  { id: "platform", label: "Platforms" },
  { id: "wall", label: "Walls" },
  { id: "hazard", label: "Stage characters" },
  { id: "surface", label: "Surfaces" },
  { id: "decor", label: "Decor" },
];

export const PRIMITIVE_SOLID = {
  id: "primitive_solid",
  name: "Solid Surface",
  kind: "gameplay",
  category: "surface",
  common: true,
  reusable: true,
  addable: false,
  surfaceEditable: true,
  proof: "unreviewed",
  primitive: true,
  source: { project: "Stage Builder", stage: "Primitive", stageId: "primitive" },
  block: {
    type: "rot_platform",
    width: 52,
    height: 5,
    rotation: 0,
    dropThrough: false,
    ledgeGrab: true,
    techable: true,
    material: "basic",
    color: "#8a918d",
  },
  collisionSegments: null,
  collisionReference: { width: 52, height: 5, rotation: 0 },
  hasMesh: false,
};

function readList(key) {
  try {
    const value = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(value) ? value.filter((v) => typeof v === "string") : [];
  } catch {
    return [];
  }
}

function writeList(key, list) {
  try {
    localStorage.setItem(key, JSON.stringify(list));
  } catch {
    // storage may be unavailable (private mode); favorites then last for the session only
  }
}

export function createCatalog(definitions) {
  const defs = { ...definitions };
  const serverPrimitive = definitions[PRIMITIVE_SOLID.id];
  defs[PRIMITIVE_SOLID.id] = serverPrimitive
    ? {
        ...PRIMITIVE_SOLID,
        ...serverPrimitive,
        name: PRIMITIVE_SOLID.name,
        primitive: true,
        common: true,
        reusable: true,
        block: { ...(serverPrimitive.block || {}), type: "rot_platform" },
      }
    : PRIMITIVE_SOLID;
  let favorites = readList(FAVORITES_KEY);
  let recents = readList(RECENTS_KEY);
  const entries = Object.values(defs)
    .map((def) => ({
      id: def.id,
      name: def.name || def.id,
      kind: def.kind || "gameplay",
      category: def.category || (def.kind === "decorative" ? "decor" : "surface"),
      common: Boolean(def.common),
      reusable: def.reusable !== false,
      addable: def.addable === true,
      sourceStageId: def.source?.stageId || "",
      sourceName: def.source?.stage || "",
      project: def.source?.project || "",
      proof: def.proof || null,
      def,
      searchText: `${def.name || ""} ${def.id} ${def.source?.stage || ""} ${def.source?.project || ""} ${def.category || ""}`.toLowerCase(),
    }))
    .sort((a, b) => a.name.localeCompare(b.name));
  const byId = new Map(entries.map((entry) => [entry.id, entry]));

  return {
    definitions: defs,
    entries,
    get(id) {
      return byId.get(id) || null;
    },
    definition(id) {
      return defs[id] || null;
    },
    get favorites() {
      return favorites;
    },
    get recents() {
      return recents;
    },
    isFavorite(id) {
      return favorites.includes(id);
    },
    toggleFavorite(id) {
      if (favorites.includes(id)) favorites = favorites.filter((f) => f !== id);
      else favorites = [...favorites, id];
      writeList(FAVORITES_KEY, favorites);
      return favorites.includes(id);
    },
    touchRecent(id) {
      recents = [id, ...recents.filter((r) => r !== id)].slice(0, RECENTS_LIMIT);
      writeList(RECENTS_KEY, recents);
    },
    // filter({tab, scope, query, hostStageId}) -> entries visible in the library
    filter({ tab = "all", scope = "common", query = "", hostStageId = "" } = {}) {
      const q = query.trim().toLowerCase();
      let list = entries.filter((entry) => entry.addable && (entry.reusable || (hostStageId && entry.sourceStageId === hostStageId)));
      if (scope === "common" && !q) {
        list = list.filter((entry) => entry.common || favorites.includes(entry.id) || entry.category === "base" || entry.category === "wall");
      }
      if (tab === "recent") {
        list = recents.map((id) => byId.get(id)).filter((entry) => entry && list.includes(entry));
      } else if (tab === "favorites") {
        list = list.filter((entry) => favorites.includes(entry.id));
      } else if (tab !== "all") {
        list = list.filter((entry) => entry.category === tab);
      }
      if (q) {
        const terms = q.split(/\s+/).filter(Boolean);
        list = list
          .map((entry) => {
            let score = 0;
            for (const term of terms) {
              if (!entry.searchText.includes(term)) return null;
              if (entry.name.toLowerCase().startsWith(term)) score += 3;
              else if (entry.name.toLowerCase().includes(term)) score += 2;
              else score += 1;
            }
            return { entry, score };
          })
          .filter(Boolean)
          .sort((a, b) => b.score - a.score || a.entry.name.localeCompare(b.entry.name))
          .map((hit) => hit.entry);
      }
      return list;
    },
    counts({ scope = "common", hostStageId = "" } = {}) {
      const result = {};
      for (const tab of CATEGORY_TABS) {
        result[tab.id] = this.filter({ tab: tab.id, scope, hostStageId }).length;
      }
      return result;
    },
  };
}

export const MATERIALS = [
  { id: "native", label: "Native" },
  { id: "basic", label: "Basic" },
  { id: "rock", label: "Rock" },
  { id: "grass", label: "Grass" },
  { id: "wood", label: "Wood" },
  { id: "metal", label: "Metal" },
  { id: "ice", label: "Ice" },
  { id: "rubber", label: "Rubber" },
];

export const TRACTION_LEVELS = [0.05, 0.1, 0.2, 0.35, 0.5, 0.7, 0.9, 1.0, 1.15, 1.3, 1.5, 1.75];

export function nearestTraction(value, levels = TRACTION_LEVELS) {
  const number = Number(value);
  if (!Number.isFinite(number)) return 1.0;
  let best = levels[0];
  for (const level of levels) {
    if (Math.abs(level - number) < Math.abs(best - number)) best = level;
  }
  return best;
}

export function stepTraction(value, direction, levels = TRACTION_LEVELS) {
  const current = nearestTraction(value, levels);
  const index = levels.indexOf(current);
  const next = Math.min(levels.length - 1, Math.max(0, index + direction));
  return levels[next];
}
