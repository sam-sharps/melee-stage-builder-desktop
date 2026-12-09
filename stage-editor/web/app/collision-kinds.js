// Imported edge types refer to immutable component-local source endpoints.
// Keep their full precision through edits; package-edge matching belongs to the
// compiler, where missing or ambiguous source edges can be rejected safely.
const KINDS = new Set(["floor", "ceiling", "left_wall", "right_wall"]);
const MAX_ENTRIES = 64;

export function cloneCollisionKinds(value) {
  if (Array.isArray(value)) return value.map(cloneCollisionKinds);
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([key, entry]) => [key, cloneCollisionKinds(entry)]));
  }
  return value;
}

export function collisionKindErrors(value) {
  if (value === undefined) return [];
  if (!Array.isArray(value)) return ["Imported surface types must be a list."];
  if (value.length > MAX_ENTRIES) return [`At most ${MAX_ENTRIES} imported surface types are supported per piece.`];
  const errors = [];
  const sources = new Set();
  for (const [index, entry] of value.entries()) {
    const label = `Imported surface type ${index + 1}`;
    if (!entry || typeof entry !== "object" || Array.isArray(entry) || Object.keys(entry).length !== 2 || !("source" in entry) || !("kind" in entry)) {
      errors.push(`${label} needs source endpoints and a type.`);
      continue;
    }
    if (!KINDS.has(entry.kind)) errors.push(`${label} must be floor, ceiling, left_wall or right_wall.`);
    const source = entry.source;
    if (!Array.isArray(source) || source.length !== 2 || source.some((point) => !Array.isArray(point) || point.length !== 2 || point.some((value) => !Number.isFinite(value)))) {
      errors.push(`${label} needs two finite source coordinates.`);
      continue;
    }
    if (source[0][0] === source[1][0] && source[0][1] === source[1][1]) {
      errors.push(`${label} has identical source endpoints.`);
      continue;
    }
    const key = source.map((point) => JSON.stringify(point)).sort().join("|");
    if (sources.has(key)) errors.push(`${label} repeats a source edge.`);
    sources.add(key);
  }
  return errors;
}
