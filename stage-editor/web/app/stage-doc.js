// The editor document: a normalized, format-preserving view of a saved stage JSON.
//
// Saved stages come in two shapes: the camelCase "editor format" (components[],
// spawnPoints, blastZone, cameraBounds) written by the browser editors, and the
// snake_case "build format" (blocks[], spawns, blast_zone, camera_bounds) used by the
// meta-stage test suite. The document keeps the original format so a save never
// changes a stage's identity (camelCase identity is slug(name); snake_case keeps id).

import { normalizeDeg, round, obbBounds, unionBounds, rotatePoint, boundsOfPoints, motionPoints } from "./geometry.js";
import { nearestTraction, TRACTION_LEVELS } from "./catalog.js";
import { slugify } from "./dom.js";
import { normalizeShape, cloneShape, initialShape, shapeErrors, warpSegment, mapShape, deleteShapePoints, moveShapePoint, setShapeHelpers, shapePointIsHelper, projectShapeBoundary, insertShapeBoundaryPoint } from "./shape.js";
import { prepareShapeSources, prepareShapePreservation, improveShapeTopology, solveShapePreservation } from "./shape-preservation.js";
import { baseSurfacePolicy, basePointEditable, prepareBaseSurfaces, validateBaseSurfaces, projectBaseSurface } from "./base-surfaces.js";
import { cloneCollisionKinds, collisionKindErrors } from "./collision-kinds.js";

export const BASE_STAGES = [
  { id: "battlefield", label: "Battlefield" },
  { id: "dream_land", label: "Dream Land" },
  { id: "yoshis_story", label: "Yoshi's Story" },
  { id: "final_destination", label: "Final Destination" },
  { id: "fountain_of_dreams", label: "Fountain of Dreams" },
];

export const MAX_MOVING_PIECES = 128;
// The app configures this before mounting a view. Keep the exported binding live
// so placement, duplication, validation and the inspector share the same budget.
export let MAX_PIECES = 0;
export function configureComponentBudget(budget) {
  const runtime = budget?.runtime_capacity;
  const palette = budget?.embedded_palette_count;
  if (!Number.isInteger(runtime) || !Number.isInteger(palette) || runtime < 1 || palette < 0 || palette > runtime) {
    throw new Error("The stage component budget is unavailable. Reload the editor.");
  }
  MAX_PIECES = runtime - palette;
}
export const MIN_BOUNDS_SIZE = 25;
export const MAX_PLAYLIST_TRACKS = 16;

const DEFAULT_BLAST = { left: -224, right: 224, top: 200, bottom: -108.8 };
const DEFAULT_CAMERA = { left: -160, right: 160, top: 136, bottom: -47.2 };
const DEFAULT_SPAWNS = [
  { x: -30, y: 10 },
  { x: -10, y: 10 },
  { x: 10, y: 10 },
  { x: 30, y: 10 },
];
const DEFAULT_RESPAWNS = [
  { x: -70, y: 70 },
  { x: 50, y: 70 },
  { x: -25, y: 45 },
  { x: 25, y: 45 },
];

const TOP_LEVEL_HANDLED = new Set([
  "name",
  "baseStage",
  "environment",
  "components",
  "blocks",
  "spawnPoints",
  "respawnPoints",
  "spawns",
  "respawns",
  "blastZone",
  "cameraBounds",
  "blast_zone",
  "camera_bounds",
  "description",
  "music",
]);

const BLOCK_HANDLED = new Set([
  "id",
  "type",
  "x",
  "y",
  "width",
  "height",
  "rotation",
  "dropThrough",
  "ledgeGrab",
  "techable",
  "material",
  "traction",
  "motion",
  "shape",
  "collisionKinds",
  "hidden",
  "slot",
]);

function num(value, fallback = 0) {
  const number = Number(value);
  return Number.isFinite(number) ? number : fallback;
}

function detectFormat(raw) {
  if (raw.spawnPoints !== undefined || raw.blastZone !== undefined || raw.cameraBounds !== undefined) return "editor";
  if (raw.blast_zone !== undefined || raw.spawns !== undefined || raw.camera_bounds !== undefined) return "build";
  return "editor";
}

function normalizeBounds(raw, fallback) {
  if (!raw || typeof raw !== "object") return { ...fallback };
  return {
    left: num(raw.left, fallback.left),
    right: num(raw.right, fallback.right),
    top: num(raw.top, fallback.top),
    bottom: num(raw.bottom, fallback.bottom),
  };
}

function normalizePoints(raw, fallback) {
  const list = Array.isArray(raw) ? raw : [];
  const points = list.slice(0, 4).map((point, index) => ({
    x: num(point?.x, fallback[index]?.x ?? 0),
    y: num(point?.y, fallback[index]?.y ?? 0),
  }));
  while (points.length < 4) points.push({ ...fallback[points.length] });
  return points;
}

function normalizeMotion(raw, origin) {
  if (!raw || typeof raw !== "object") return null;
  const type = String(raw.type || "").toLowerCase();
  const period = Math.min(65535, Math.max(2, Math.round(num(raw.period, 240))));
  const phase = Math.max(0, Math.min(period - 1, Math.round(num(raw.phase, 0))));
  if (type === "linear" && !Array.isArray(raw.points)) {
    let dx = num(raw.dx, NaN);
    let dy = num(raw.dy, NaN);
    if (!Number.isFinite(dx) || !Number.isFinite(dy)) {
      const end = raw.end && typeof raw.end === "object" ? raw.end : null;
      const endX = end ? num(end.x ?? (end.dx !== undefined ? origin.x + num(end.dx) : NaN), NaN) : num(raw.endX ?? raw.x2, NaN);
      const endY = end ? num(end.y ?? (end.dy !== undefined ? origin.y + num(end.dy) : NaN), NaN) : num(raw.endY ?? raw.y2, NaN);
      dx = Number.isFinite(endX) ? endX - origin.x : 0;
      dy = Number.isFinite(endY) ? endY - origin.y : 0;
    }
    return { type: "linear", dx: round(dx), dy: round(dy), period, phase };
  }
  if (type === "path" || type === "linear") {
    const rawPoints = Array.isArray(raw.points) ? raw.points : [];
    let x = origin.x, y = origin.y;
    const points = rawPoints.map((point) => {
      // Saved relative waypoints are successive steps. The document uses
      // offsets from the piece origin so moving the piece moves its route.
      if (point && typeof point === "object") {
        if ("x" in point || "y" in point) {
          x = num(point.x, x);
          y = num(point.y, y);
        } else {
          x += num(point.dx);
          y += num(point.dy);
        }
      }
      return { dx: round(x - origin.x), dy: round(y - origin.y) };
    });
    return { type, period, phase, points: points.slice(0, type === "linear" ? 2 : 4) };
  }
  return null;
}

function normalizeSurface(raw, fallback = {}) {
  const source = raw && typeof raw === "object" ? raw : {};
  const material = String(source.material ?? fallback.material ?? "native").toLowerCase();
  const tractionRaw = source.traction ?? fallback.traction;
  return {
    material,
    traction: tractionRaw === undefined || tractionRaw === null ? null : nearestTraction(tractionRaw),
    dropThrough: Boolean(source.dropThrough ?? fallback.dropThrough ?? false),
    ledgeGrab: Boolean(source.ledgeGrab ?? fallback.ledgeGrab ?? false),
    techable: source.techable === undefined ? fallback.techable !== undefined ? Boolean(fallback.techable) : true : Boolean(source.techable),
  };
}

let pieceCounter = 0;

export function nextPieceId(doc, base) {
  const taken = new Set(doc.pieces.map((piece) => piece.id));
  const stem = slugify(base) || "piece";
  for (;;) {
    pieceCounter += 1;
    const candidate = `${stem}_${pieceCounter}`;
    if (!taken.has(candidate)) return candidate;
  }
}

// ---- loading ----

export function fromSaved(raw, { definitions = {} } = {}) {
  const source = raw && typeof raw === "object" ? raw : {};
  const format = detectFormat(source);
  const environment = source.environment && typeof source.environment === "object" ? { ...source.environment } : null;
  const baseStage = String(environment?.sourceStage || source.baseStage || "battlefield");
  const pieces = [];
  const components = Array.isArray(source.components) ? source.components : [];
  components.forEach((component, index) => {
    if (!component || typeof component !== "object") return;
    const transform = component.transform && typeof component.transform === "object" ? component.transform : {};
    const definition = definitions[component.definitionId] || null;
    const block = definition?.block || {};
    const origin = { x: num(transform.x, num(block.x)), y: num(transform.y, num(block.y)) };
    const extra = {};
    for (const [key, value] of Object.entries(component)) {
      if (!["id", "definitionId", "transform", "surface", "motion", "shape", "collisionKinds", "hidden", "slot"].includes(key)) extra[key] = value;
    }
    pieces.push({
      id: String(component.id || `component_${index + 1}`),
      kind: "component",
      definitionId: String(component.definitionId || ""),
      type: String(block.type || ""),
      x: origin.x,
      y: origin.y,
      width: Math.max(0.1, num(transform.width, num(block.width, 10))),
      height: Math.max(0.1, num(transform.height, num(block.height, 2))),
      rotation: normalizeDeg(num(transform.rotation, 0)),
      surface: normalizeSurface(component.surface, block),
      motion: normalizeMotion("motion" in component ? component.motion : block.motion, origin),
      shape: normalizeShape(component.shape),
      collisionKinds: cloneCollisionKinds(component.collisionKinds),
      hasDefaultMotion: Boolean(block.motion),
      hidden: Boolean(component.hidden),
      slot: component.slot ? String(component.slot) : null,
      extra,
    });
  });
  const blocks = Array.isArray(source.blocks) ? source.blocks : [];
  blocks.forEach((block, index) => {
    if (!block || typeof block !== "object") return;
    const origin = { x: num(block.x), y: num(block.y) };
    const extra = {};
    for (const [key, value] of Object.entries(block)) {
      if (!BLOCK_HANDLED.has(key)) extra[key] = value;
    }
    const type = String(block.type || "solid");
    const definitionId = String(block.component?.definitionId || block.component?.componentId || type);
    const definition = definitions[definitionId];
    const defaultMotion = definition?.block?.motion;
    pieces.push({
      id: String(block.id || `block_${index + 1}`),
      kind: "block",
      definitionId: definition ? definitionId : "",
      type,
      x: origin.x,
      y: origin.y,
      width: Math.max(0.1, num(block.width, 10)),
      height: Math.max(0.1, num(block.height, 2)),
      rotation: normalizeDeg(num(block.rotation, 0)),
      surface: normalizeSurface(block),
      motion: normalizeMotion("motion" in block ? block.motion : defaultMotion, origin),
      shape: normalizeShape(block.shape),
      collisionKinds: cloneCollisionKinds(block.collisionKinds),
      hasDefaultMotion: Boolean(defaultMotion),
      hidden: Boolean(block.hidden),
      slot: block.slot ? String(block.slot) : null,
      extra,
    });
  });
  const extra = {};
  for (const [key, value] of Object.entries(source)) {
    if (!TOP_LEVEL_HANDLED.has(key)) extra[key] = value;
  }
  const blast = normalizeBounds(source.blastZone ?? source.blast_zone, DEFAULT_BLAST);
  const camera = normalizeBounds(source.cameraBounds ?? source.camera_bounds, DEFAULT_CAMERA);
  const music = source.music && typeof source.music === "object" ? JSON.parse(JSON.stringify(source.music)) : null;
  return {
    format,
    name: String(source.name || "Untitled stage"),
    baseStage,
    environment: environment || {
      schema: "melee.stage_builder.environment/v1",
      sourceStage: baseStage,
      background: "native",
      lighting: "native",
      audio: "native",
    },
    description: typeof source.description === "string" ? source.description : "",
    pieces,
    spawns: normalizePoints(source.spawnPoints ?? source.spawns, DEFAULT_SPAWNS),
    respawns: normalizePoints(source.respawnPoints ?? source.respawns, DEFAULT_RESPAWNS),
    blastZone: blast,
    cameraBounds: camera,
    music: Array.isArray(music) ? { playlist: music } : music,
    extra,
  };
}

// ---- saving ----

function serializeMotion(motion, origin) {
  if (!motion) return undefined;
  if (motion.type === "linear" && !Array.isArray(motion.points)) {
    return { type: "linear", dx: round(motion.dx), dy: round(motion.dy), period: Math.round(motion.period), phase: Math.round(motion.phase) };
  }
  if (motion.type === "path" || motion.type === "linear") {
    return {
      type: motion.type,
      period: Math.round(motion.period),
      phase: Math.round(motion.phase),
      points: motion.points.map((point) => ({ x: round(origin.x + point.dx), y: round(origin.y + point.dy) })),
    };
  }
  return undefined;
}

function serializeSurface(surface) {
  const result = {
    material: surface.material || "native",
    dropThrough: Boolean(surface.dropThrough),
    ledgeGrab: Boolean(surface.ledgeGrab),
    techable: Boolean(surface.techable),
  };
  if (surface.traction !== null && surface.traction !== undefined) result.traction = surface.traction;
  return result;
}

export function toSaved(doc) {
  const components = [];
  const blocks = [];
  for (const piece of doc.pieces) {
    const origin = { x: round(piece.x), y: round(piece.y) };
    if (piece.kind === "component") {
      const component = {
        id: piece.id,
        definitionId: piece.definitionId,
        transform: { x: origin.x, y: origin.y, width: round(piece.width), height: round(piece.height), rotation: round(piece.rotation) },
        surface: serializeSurface(piece.surface),
      };
      if (piece.slot) component.slot = piece.slot;
      if (piece.shape) component.shape = cloneShape(piece.shape);
      const motion = serializeMotion(piece.motion, origin);
      if (motion) component.motion = motion;
      else if (piece.hasDefaultMotion) component.motion = null;
      if (piece.hidden) component.hidden = true;
      Object.assign(component, piece.extra || {});
      if (piece.collisionKinds !== undefined) component.collisionKinds = cloneCollisionKinds(piece.collisionKinds);
      components.push(component);
    } else {
      const block = {
        id: piece.id,
        type: piece.type,
        x: origin.x,
        y: origin.y,
        width: round(piece.width),
        height: round(piece.height),
        rotation: round(piece.rotation),
        ...serializeSurface(piece.surface),
      };
      if (piece.slot) block.slot = piece.slot;
      if (piece.shape) block.shape = cloneShape(piece.shape);
      const motion = serializeMotion(piece.motion, origin);
      if (motion) block.motion = motion;
      else if (piece.hasDefaultMotion) block.motion = null;
      if (piece.hidden) block.hidden = true;
      Object.assign(block, piece.extra || {});
      if (piece.collisionKinds !== undefined) block.collisionKinds = cloneCollisionKinds(piece.collisionKinds);
      blocks.push(block);
    }
  }
  const spawns = doc.spawns.map((point, index) => ({ x: round(point.x), y: round(point.y), player: index + 1 }));
  const respawns = doc.respawns.map((point) => ({ x: round(point.x), y: round(point.y) }));
  const bounds = (b) => ({ left: round(b.left), right: round(b.right), top: round(b.top), bottom: round(b.bottom) });
  const environment = { ...doc.environment, sourceStage: doc.baseStage };
  const base = { ...(doc.extra || {}) };
  if (doc.format === "build") {
    const saved = {
      ...base,
      name: doc.name,
      baseStage: doc.baseStage,
      environment,
      blocks,
      spawns: doc.spawns.map((point) => ({ x: round(point.x), y: round(point.y) })),
      respawns,
      blast_zone: bounds(doc.blastZone),
      camera_bounds: bounds(doc.cameraBounds),
    };
    if (components.length) saved.components = components;
    if (doc.description) saved.description = doc.description;
    if (doc.music) saved.music = doc.music;
    return saved;
  }
  const saved = {
    ...base,
    name: doc.name,
    baseStage: doc.baseStage,
    environment,
    components,
    blocks,
    spawnPoints: spawns,
    respawnPoints: respawns,
    blastZone: bounds(doc.blastZone),
    cameraBounds: bounds(doc.cameraBounds),
  };
  if (doc.description) saved.description = doc.description;
  if (doc.music) saved.music = doc.music;
  return saved;
}

export function stageIdentity(doc) {
  if (doc.format === "build" && doc.extra?.id) return slugify(doc.extra.id);
  return slugify(doc.name);
}

// ---- definitions and pieces ----

function prettify(id) {
  return String(id || "")
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export function pieceDefinition(piece, catalog) {
  const def = piece.definitionId ? catalog?.definition(piece.definitionId) : null;
  if (def) return def;
  const typeDef = piece.type ? catalog?.definition(piece.type) : null;
  if (typeDef) return typeDef;
  const extra = piece.extra || {};
  const visualOnly = Boolean(extra.visualOnly) || extra.collision === false;
  return {
    id: piece.type || "block",
    name: prettify(piece.type || "block"),
    kind: visualOnly ? "decorative" : "gameplay",
    category: visualOnly ? "decor" : piece.type?.includes("wall") ? "wall" : piece.type?.includes("platform") || piece.type === "platform" ? "platform" : "surface",
    source: { project: "Stage", stage: "Block", stageId: "" },
    reusable: true,
    surfaceEditable: !visualOnly,
    proof: null,
    block: { type: piece.type, width: piece.width, height: piece.height, rotation: 0 },
    collisionSegments: Array.isArray(extra.collisionSegments) ? extra.collisionSegments : null,
    collisionReference: {
      width: num(extra.collisionReferenceWidth, piece.width),
      height: num(extra.collisionReferenceHeight, piece.height),
      rotation: num(extra.collisionReferenceRotation, 0),
    },
    hasMesh: false,
    synthetic: true,
  };
}

export function pieceName(piece, catalog) {
  return pieceDefinition(piece, catalog)?.name || prettify(piece.type || piece.id);
}

export function pieceIsGameplay(piece, catalog) {
  const def = pieceDefinition(piece, catalog);
  if (def?.kind === "decorative" || def?.kind === "actor") return false;
  const extra = piece.extra || {};
  if (extra.visualOnly || extra.collision === false) return false;
  return true;
}

export function pieceIsActor(piece, catalog) {
  return pieceDefinition(piece, catalog)?.kind === "actor";
}

export function pieceRenderLayer(piece, catalog) {
  const def = pieceDefinition(piece, catalog);
  if (def?.kind === "actor" && def.renderLayer === "foreground") return 2;
  return pieceIsGameplay(piece, catalog) ? 1 : 0;
}

export function pieceHasSurface(piece, catalog) {
  if (!pieceIsGameplay(piece, catalog)) return false;
  const def = pieceDefinition(piece, catalog);
  return def?.surfaceEditable !== false;
}

export function pieceIsBase(piece, catalog) {
  const def = pieceDefinition(piece, catalog);
  return def?.category === "base";
}

export function pieceSourceStageId(piece, catalog) {
  return pieceDefinition(piece, catalog)?.source?.stageId || "";
}

// Collision segments in world coordinates: [{a:{x,y}, b:{x,y}, direction, ledge}]
export function pieceSegments(piece, catalog) {
  if (!pieceIsGameplay(piece, catalog)) return [];
  if (piece.shape) {
    const frame = pieceShapeBounds(piece, catalog);
    return pieceSegments({ ...piece, shape: null }, catalog).flatMap(segment => {
      const a = shapeWorldToPoint(piece, frame, segment.a);
      const b = shapeWorldToPoint(piece, frame, segment.b);
      return warpSegment(piece.shape, a, b).map(([p,q]) => ({ ...segment, a: shapePointToWorld(piece,frame,p), b: shapePointToWorld(piece,frame,q) }));
    });
  }
  const def = pieceDefinition(piece, catalog);
  const ref = def?.collisionReference || { width: piece.width, height: piece.height, rotation: 0 };
  const segments = Array.isArray(def?.collisionSegments) && def.collisionSegments.length ? def.collisionSegments : null;
  const sx = piece.width / (num(ref.width, piece.width) || piece.width || 1);
  const sy = piece.height / (num(ref.height, piece.height) || piece.height || 1);
  const rotation = piece.rotation - num(ref.rotation, 0);
  const toWorld = (lx, ly) => {
    const r = rotatePoint(lx * sx, ly * sy, rotation);
    return { x: piece.x + r.x, y: piece.y + r.y };
  };
  if (segments) {
    return segments.map((segment) => {
      const from = Array.isArray(segment.from) ? segment.from : [segment.from?.x ?? 0, segment.from?.y ?? 0];
      const to = Array.isArray(segment.to) ? segment.to : [segment.to?.x ?? 0, segment.to?.y ?? 0];
      const a = toWorld(num(from[0]), num(from[1]));
      const b = toWorld(num(to[0]), num(to[1]));
      return { a, b, direction: segment.direction || directionOf(a, b), ledge: segment.ledge ?? null, local: { from, to } };
    });
  }
  // synthesized: platforms have a top floor; walls a vertical line; everything else a box
  const hw = piece.width / 2;
  const hh = piece.height / 2;
  const category = def?.category || "surface";
  const toWorldLocal = (lx, ly) => {
    const r = rotatePoint(lx, ly, piece.rotation);
    return { x: piece.x + r.x, y: piece.y + r.y };
  };
  if (category === "platform" || piece.surface?.dropThrough) {
    return [{ a: toWorldLocal(-hw, hh), b: toWorldLocal(hw, hh), direction: "floor", ledge: null }];
  }
  if (category === "wall") {
    const side = /right/.test(def?.id || piece.type || "") ? "rwall" : "lwall";
    return [{ a: toWorldLocal(0, -hh), b: toWorldLocal(0, hh), direction: side, ledge: null }];
  }
  return [
    { a: toWorldLocal(-hw, hh), b: toWorldLocal(hw, hh), direction: "floor", ledge: null },
    { a: toWorldLocal(hw, hh), b: toWorldLocal(hw, -hh), direction: "rwall", ledge: null },
    { a: toWorldLocal(hw, -hh), b: toWorldLocal(-hw, -hh), direction: "ceiling", ledge: null },
    { a: toWorldLocal(-hw, -hh), b: toWorldLocal(-hw, hh), direction: "lwall", ledge: null },
  ];
}

// Bounds are in pre-rotation piece-local coordinates. A one-line platform uses
// its visual thickness in the collapsed axis, centered at the component origin,
// matching grCustomMetaGetComponentLocalBounds.
export function pieceShapeBounds(piece, catalog) {
  const plain = { ...piece, shape: null, x: 0, y: 0, rotation: 0 };
  const segments = pieceSegments(plain, catalog);
  const b = boundsOfPoints(segments.flatMap(s => [s.a,s.b])) || { left:-piece.width/2,right:piece.width/2,bottom:-piece.height/2,top:piece.height/2 };
  if (b.right-b.left < 1e-4) { b.left=-piece.width/2; b.right=piece.width/2; }
  if (b.top-b.bottom < 1e-4) { b.bottom=-piece.height/2; b.top=piece.height/2; }
  return b;
}

// The policy uses immutable collision directions and actual scaled dimensions,
// never the component's name or its deformed appearance.
function pieceShapeSourceLines(piece, catalog, frame) {
  const plain = { ...piece, shape: null, x: 0, y: 0, rotation: 0 };
  return pieceSegments(plain, catalog).map(line => ({
    a: shapeWorldToPoint(plain, frame, line.a),
    b: shapeWorldToPoint(plain, frame, line.b),
    kind: line.direction,
  }));
}

export function pieceBaseSurfacePolicy(piece,catalog) {
  if(!pieceIsBase(piece,catalog)) return null;
  const frame=pieceShapeBounds(piece,catalog);
  const policy=baseSurfacePolicy(pieceShapeSourceLines(piece,catalog,frame),[frame.right-frame.left,frame.top-frame.bottom]);
  if(!policy) return null;
  const near=(a,b)=>[0,1].every(i=>Math.abs(a[i]-b[i])<=1e-5);
  const names={lwall:'left_wall',rwall:'right_wall'};
  const conflictingKinds=collisionKindErrors(piece.collisionKinds).length>0 || (piece.collisionKinds || []).some(entry=>{
    const matches=policy.lines.filter(line=>(near(line.a,entry.source[0]) && near(line.b,entry.source[1])) ||
      (near(line.a,entry.source[1]) && near(line.b,entry.source[0])));
    return matches.length!==1 || (names[matches[0].kind] || matches[0].kind)!==entry.kind;
  });
  return {...policy,rotation:piece.rotation || 0,conflictingKinds};
}

export function resetPieceShape(piece,catalog) {
  return {...piece,shape:null,...(pieceBaseSurfacePolicy(piece,catalog)?{collisionKinds:[]}: {})};
}

export function projectPieceShapePoint(piece,catalog,target) {
  const base=pieceBaseSurfacePolicy(piece,catalog);
  if(base) return projectBaseSurface(piece.shape,base,target);
  const frame=pieceShapeBounds(piece,catalog);
  return projectShapeBoundary(piece.shape,target,[frame.right-frame.left,frame.top-frame.bottom]);
}

export function insertPieceShapePoint(piece,catalog,target) {
  const base=pieceBaseSurfacePolicy(piece,catalog);
  if(!base) {
    const frame=pieceShapeBounds(piece,catalog);
    return insertShapeBoundaryPoint(piece.shape,target,[frame.right-frame.left,frame.top-frame.bottom]);
  }
  validateBaseSurfaces(piece.shape,base,{existing:true});
  const projected=projectBaseSurface(piece.shape,base,target);
  if(!projected) throw new Error('The ledges are protected. Add a point farther along the top surface.');
  const original=piece.shape || initialShape(), shape=prepareShapeSources(original,[projected.source]);
  const index=shape.points.findIndex(p=>p.slice(0,2).every((v,i)=>Math.abs(v-projected.source[i])<=1e-6));
  setShapeHelpers(shape,(shape.helpers || []).filter(i=>i!==index));
  return {shape,index,added:shape.points.length>original.points.length};
}

export function pieceShapePreservation(piece, catalog, source) {
  const frame = pieceShapeBounds(piece, catalog);
  const metric = [frame.right-frame.left, frame.top-frame.bottom];
  const lines = pieceShapeSourceLines(piece, catalog, frame);
  const near = (a, b) => Math.abs(a[0]-b[0]) <= 1e-6 && Math.abs(a[1]-b[1]) <= 1e-6;
  const floors = lines.map(line => line.a[0] < line.b[0] ? line : { ...line, a: line.b, b: line.a });
  floors.sort((a, b) => a.a[0]-b.a[0]);
  const thin = metric[1] <= metric[0]*0.2 && floors.length > 0 && floors.every((line, i) =>
    line.kind === "floor" && line.b[0]-line.a[0] > 1e-6 &&
    (!i || near(floors[i-1].b, line.a)));
  let axis = 0, best = Infinity, bestPreferred = false;
  for (const line of lines) {
    const delta = line.b.map((v, i) => (v-line.a[i])*metric[i]);
    const offset = source.map((v, i) => (v-line.a[i])*metric[i]);
    const length = delta[0]**2+delta[1]**2;
    if (length <= 1e-12) continue;
    const t = Math.max(0, Math.min(1, (offset[0]*delta[0]+offset[1]*delta[1])/length));
    const distance = (offset[0]-t*delta[0])**2+(offset[1]-t*delta[1])**2;
    const preferred = line.kind === "floor" || line.kind === "ceiling";
    if (distance < best-1e-6 || (Math.abs(distance-best) <= 1e-6 && preferred && !bestPreferred)) {
      best = distance;
      bestPreferred = preferred;
      axis = Math.abs(delta[0]) >= Math.abs(delta[1]) ? 0 : 1;
    }
  }
  return { metric, axis: thin ? 0 : axis, thin };
}

function shapePointOnSourceLine(point, {a,b}) {
  const dx=b[0]-a[0], dy=b[1]-a[1], length=dx*dx+dy*dy;
  if (length <= 1e-12) return false;
  const t=Math.max(0,Math.min(1,((point[0]-a[0])*dx+(point[1]-a[1])*dy)/length));
  return Math.abs(point[0]-a[0]-t*dx) <= 1e-6 && Math.abs(point[1]-a[1]-t*dy) <= 1e-6;
}

export function preparePieceShapeMove(piece, catalog, index, stretch = false) {
  const original=piece.shape || initialShape();
  const base=pieceBaseSurfacePolicy(piece,catalog);
  if(base) {
    validateBaseSurfaces(original,base,{existing:true});
    if(!original.points[index] || !basePointEditable(base,original.points[index]))
      throw new Error('Only the top surface can be reshaped. The ledges and underside are protected.');
  }
  const policy=pieceShapePreservation(piece,catalog,original.points[index]);
  const frame=pieceShapeBounds(piece,catalog), lines=pieceShapeSourceLines(piece,catalog,frame);
  let rest=prepareShapeSources(original,lines.flatMap(line => [line.a,line.b]));
  const lockedEdge=base ? (a,b)=>[a,b,a.slice(0,2).map((v,i)=>(v+b[i])/2)]
    .every(p=>lines.some(line=>shapePointOnSourceLine(p,line))) : null;
  if(base) rest=prepareBaseSurfaces(rest,base);
  // Remove redundant affine diagonals before their section intersections
  // consume controls; condition new support edges again afterward.
  if (!stretch) {
    rest=improveShapeTopology(rest,policy.metric,lockedEdge);
    rest=prepareShapePreservation(rest,index,policy.axis,-1,policy.thin);
  }
  rest=improveShapeTopology(rest,policy.metric,lockedEdge);
  if(base) rest=prepareBaseSurfaces(rest,base);
  setShapeHelpers(rest,(rest.helpers || []).filter(i=>!lines.some(line=>shapePointOnSourceLine(rest.points[i],line))));
  const visible=pieceShapeVisibleControls(piece,catalog,stretch).map(i=>original.points[i].slice(0,2));
  const fixed=shape=>shape.points.map((point,i)=>(base && i<4) || (stretch && !shapePointIsHelper(shape,i)) ||
    lines.some(line=>shapePointOnSourceLine(point,line)) ||
    visible.some(source=>source.every((v,n)=>Math.abs(v-point[n])<=1e-6)));
  policy.fixed=fixed(rest);
  return {rest,policy,lines,fixed,base,lockedEdge,helperAdapt:false};
}

// Keep the old direct Stretch field when it is valid. Only a refused edit may
// add movable, explicitly hidden supports; retain that rest for repeat previews.
export function movePreparedPieceShape(prepared,index,target,stretch=false) {
  const validated=shape=>validateBaseSurfaces(shape,prepared.base);
  try {
    return validated(stretch && !prepared.helperAdapt ? moveShapePoint(prepared.rest,index,target) :
      solveShapePreservation(prepared.rest,index,target,prepared.policy));
  }
  catch (originalError) {
    if (!prepared.lines.length) throw originalError;
    let rest=prepared.rest, policy=prepared.policy;
    const support=axis=>{
      rest=prepareShapePreservation(rest,index,axis,-1,false);
      setShapeHelpers(rest,(rest.helpers || []).filter(i=>!prepared.lines.some(line=>shapePointOnSourceLine(rest.points[i],line))));
      rest=improveShapeTopology(rest,policy.metric,prepared.lockedEdge);
      if(prepared.base) rest=prepareBaseSurfaces(rest,prepared.base);
      policy={...policy,thin:false,fixed:prepared.fixed(rest)};
    };
    const solve=()=>{
      const result=validated(solveShapePreservation(rest,index,target,policy));
      prepared.rest=rest;prepared.policy=policy;prepared.helperAdapt=true;
      return result;
    };
    if (stretch && !prepared.helperAdapt) {
      support(policy.axis);
      try { return solve(); } catch { /* Try the other hidden support section. */ }
    }
    if (policy.thin) throw originalError;
    // A section chosen along a slope can leave the perpendicular cage edge
    // unable to follow an outward drag. Add only hidden supports after refusal;
    // original/visible controls and the strict fold checks still apply.
    support(1-policy.axis);
    return solve();
  }
}

export function deletePieceShapePoint(piece, catalog, index, stretch = false) {
  const shape = piece.shape || initialShape(), selected = shape.points[index];
  if (!Number.isInteger(index) || !selected) throw new Error("Select a point to delete");
  const base=pieceBaseSurfacePolicy(piece,catalog);
  validateBaseSurfaces(shape,base,{existing:true});
  if(base && !basePointEditable(base,selected)) throw new Error('The ledges and underside are protected.');
  const remove=indices=>validateBaseSurfaces(deleteShapePoints(shape,indices),base);
  if (index < 4) throw new Error("The four original cage corners are required; move them or reset the shape");
  const frame = pieceShapeBounds(piece, catalog);
  const lines = pieceShapeSourceLines(piece, catalog, frame);
  const sourceVertices = lines.flatMap(line => [line.a,line.b]);
  const original = point => sourceVertices.some(p => Math.abs(p[0]-point[0]) <= 1e-6 && Math.abs(p[1]-point[1]) <= 1e-6);
  if (original(selected)) throw new Error("Original surface corners are required; move them or reset the shape");
  const policy = pieceShapePreservation(piece, catalog, selected);
  const column = !stretch && policy.thin;
  const indices = column ? shape.points.flatMap((point, i) =>
    i >= 4 && !original(point) && Math.abs(point[0]-selected[0]) <= 1e-6 ? [i] : []) : [index];
  try { return remove(indices); }
  catch (error) {
    if (column) throw error;
    // A raised hidden support can sit beyond the edge that replaces a deleted
    // handle. Remove the nearest associated supports only as needed; visible
    // controls, original collision points and unrelated sections stay intact.
    const visible = new Set(pieceShapeVisibleControls(piece, catalog,stretch));
    const onOutline = point => lines.some(({a,b}) => {
      const dx=b[0]-a[0], dy=b[1]-a[1], length=dx*dx+dy*dy;
      if (length <= 1e-12) return false;
      const t=((point[0]-a[0])*dx+(point[1]-a[1])*dy)/length;
      return t >= -1e-6 && t <= 1+1e-6 && Math.abs(dx*(point[1]-a[1])-dy*(point[0]-a[0])) <= 1e-6;
    });
    const axis=policy.axis, across=1-axis;
    const supports=shape.points.flatMap((point,i) => i >= 4 && i !== index &&
      !visible.has(i) && (!stretch || shapePointIsHelper(shape,i)) && !original(point) && !onOutline(point) &&
      Math.abs(point[axis]-selected[axis]) <= 1e-6
      ? [{index:i,distance:Math.abs((point[across]-selected[across])*policy.metric[across])}] : []);
    supports.sort((a,b) => a.distance-b.distance || a.index-b.index);
    for (const support of supports) {
      indices.push(support.index);
      try { return remove(indices); } catch { /* Try the next support from the unchanged shape. */ }
    }
    throw error;
  }
}

// Authored boundary and source-outline controls stay visible. Explicitly marked
// solver supports stay hidden in both modes; Stretch also exposes unmarked
// legacy interior controls.
export function pieceShapeVisibleControls(piece, catalog, stretch = false) {
  const shape = piece.shape || initialShape();
  const base=pieceBaseSurfacePolicy(piece,catalog);
  if(base) return shape.points.flatMap((point,i)=>basePointEditable(base,point) && !shapePointIsHelper(shape,i) ? [i] : []);
  const lines=pieceShapeSourceLines(piece,catalog,pieceShapeBounds(piece,catalog));
  const logical=i=>lines.some(line=>shapePointOnSourceLine(shape.points[i],line));
  const all = shape.points.flatMap((_,i)=>!shapePointIsHelper(shape,i) || logical(i) ? [i] : []);
  return stretch ? all : all.filter(i => logical(i) || shape.points[i].slice(0,2).some(v => v <= 1e-6 || v >= 1-1e-6));
}

export function shapeWorldToPoint(piece, frame, world) {
  const p=rotatePoint(world.x-piece.x,world.y-piece.y,-piece.rotation);
  return [(p.x-frame.left)/(frame.right-frame.left),(p.y-frame.bottom)/(frame.top-frame.bottom)];
}

export function shapePointToWorld(piece, frame, point) {
  const p=rotatePoint(frame.left+point[0]*(frame.right-frame.left),frame.bottom+point[1]*(frame.top-frame.bottom),piece.rotation);
  return {x:piece.x+p.x,y:piece.y+p.y};
}

function directionOf(a, b) {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  if (Math.abs(dx) >= Math.abs(dy)) return "floor";
  return dy > 0 ? "rwall" : "lwall";
}

export function pieceLongestFloor(segments) {
  let best = null;
  let bestLength = -1;
  for (const segment of segments) {
    if (segment.direction !== "floor") continue;
    const length = Math.hypot(segment.b.x - segment.a.x, segment.b.y - segment.a.y);
    if (length > bestLength) {
      best = segment;
      bestLength = length;
    }
  }
  return best;
}

export function pieceHasFloor(piece, catalog) {
  if (!pieceIsGameplay(piece, catalog)) return false;
  return pieceSegments(piece, catalog).some((segment) => segment.direction === "floor");
}

export function createPieceFromDefinition(def, doc, position) {
  const block = def.block || {};
  const width = Math.max(0.5, num(block.width, 20));
  const height = Math.max(0.5, num(block.height, 2));
  const kind = def.primitive ? "block" : "component";
  const id = nextPieceId(doc, def.primitive ? "solid" : def.id);
  const piece = {
    id,
    kind,
    definitionId: def.primitive ? "" : def.id,
    type: String(block.type || ""),
    x: round(position.x),
    y: round(position.y),
    width,
    height,
    rotation: 0,
    surface: normalizeSurface(null, block),
    motion: normalizeMotion(block.motion, { x: num(block.x), y: num(block.y) }),
    hasDefaultMotion: Boolean(block.motion),
    shape: null,
    hidden: false,
    slot: null,
    extra: def.primitive ? { color: block.color || "#8a918d" } : {},
  };
  return piece;
}

// ---- document geometry ----

export function pieceDeformedBounds(piece, catalog = null) {
  if (!piece.shape) return obbBounds(piece);
  const frame=catalog?pieceShapeBounds(piece,catalog):{left:-piece.width/2,right:piece.width/2,bottom:-piece.height/2,top:piece.height/2};
  const points=piece.shape.points.map(p=>shapePointToWorld(piece,frame,p.slice(2)));
  for(const x of [-piece.width/2,piece.width/2]) for(const y of [-piece.height/2,piece.height/2]) {
    points.push(shapePointToWorld(piece,frame,mapShape(piece.shape,[(x-frame.left)/(frame.right-frame.left),(y-frame.bottom)/(frame.top-frame.bottom)])));
  }
  return boundsOfPoints(points);
}

export function visiblePieceBounds(doc, { includeHidden = false, catalog = null } = {}) {
  let bounds = null;
  for (const piece of doc.pieces) {
    if (piece.hidden && !includeHidden) continue;
    bounds = unionBounds(bounds, pieceDeformedBounds(piece,catalog));
  }
  return bounds;
}

export function fitBounds(doc, catalog = null) {
  // Fit the playable layout. Imported scenery bounds may span thousands of
  // units; they are selection handles, not a useful stage overview. Scenery
  // can still be framed with Fit Selection, or here in a scenery-only stage.
  const gameplay = doc.pieces.filter((piece) => !piece.hidden && pieceIsGameplay(piece, catalog));
  let bounds = { left: -40, right: 40, top: 30, bottom: -30 };
  bounds = unionBounds(bounds, visiblePieceBounds(gameplay.length ? { ...doc, pieces: gameplay } : doc,{catalog}));
  return bounds;
}

export function selectionBounds(doc, ids, catalog = null) {
  const points = [];
  for (const piece of doc.pieces) {
    if (!ids.includes(piece.id)) continue;
    const b = pieceDeformedBounds(piece,catalog);
    points.push({ x: b.left, y: b.bottom }, { x: b.right, y: b.top });
  }
  return boundsOfPoints(points);
}

export function activeBaseFor(doc, piece, catalog) {
  // The owning base: the first base piece whose bounds contain the piece center,
  // otherwise the first base piece in the stage.
  const bases = doc.pieces.filter((candidate) => pieceIsBase(candidate, catalog));
  if (!bases.length) return null;
  if (piece) {
    const inside = bases.find((base) => {
      const b = obbBounds(base);
      return piece.x >= b.left && piece.x <= b.right && piece.y >= b.bottom - 50 && piece.y <= b.top + 200;
    });
    if (inside) return inside;
  }
  return bases[0];
}

export function movingPieces(doc) {
  return doc.pieces.filter((piece) => piece.motion && piece.motion.type !== "static");
}

// ---- client checks (the server validates again on save) ----

export function checkDocument(doc, catalog) {
  const issues = [];
  const bz = doc.blastZone;
  const cb = doc.cameraBounds;
  if (bz.left >= bz.right || bz.bottom >= bz.top) {
    issues.push({ code: "blast_bounds_order", message: "Blast zone edges are reversed.", target: "bounds" });
  }
  if (bz.right - bz.left < MIN_BOUNDS_SIZE || bz.top - bz.bottom < MIN_BOUNDS_SIZE) {
    issues.push({ code: "blast_bounds_small", message: `Blast zone must be at least ${MIN_BOUNDS_SIZE} x ${MIN_BOUNDS_SIZE}.`, target: "bounds" });
  }
  if (cb.left >= cb.right || cb.bottom >= cb.top) {
    issues.push({ code: "camera_bounds_order", message: "Camera bounds edges are reversed.", target: "bounds" });
  }
  if (cb.left < bz.left || cb.right > bz.right || cb.top > bz.top || cb.bottom < bz.bottom) {
    issues.push({ code: "camera_outside_blast", message: "Camera bounds must sit inside the blast zone.", target: "bounds" });
  }
  doc.spawns.forEach((point, index) => {
    if (point.x < bz.left || point.x > bz.right || point.y < bz.bottom || point.y > bz.top) {
      issues.push({ code: "spawn_outside", message: `P${index + 1} spawn is outside the blast zone.`, target: "spawns" });
    }
  });
  doc.respawns.forEach((point, index) => {
    if (point.x < bz.left || point.x > bz.right || point.y < bz.bottom || point.y > bz.top) {
      issues.push({ code: "respawn_outside", message: `R${index + 1} respawn is outside the blast zone.`, target: "spawns" });
    }
  });
  const moving = movingPieces(doc);
  if (moving.length > MAX_MOVING_PIECES) {
    issues.push({ code: "too_many_moving", message: `At most ${MAX_MOVING_PIECES} pieces can move (${moving.length} do).`, target: "pieces" });
  }
  if (doc.pieces.length > MAX_PIECES) {
    issues.push({ code: "too_many_pieces", message: `Stages hold up to ${MAX_PIECES} pieces (${doc.pieces.length} placed).`, target: "pieces" });
  }
  for (const piece of moving) {
    const motion = piece.motion;
    if (!Number.isInteger(motion.period) || motion.period < 2 || motion.period > 65535) {
      issues.push({ code: "motion_period", message: `${pieceName(piece, catalog)}: period must be 2 to 65535 frames.`, pieceId: piece.id });
    }
    if (motion.phase < 0 || motion.phase >= motion.period) {
      issues.push({ code: "motion_phase", message: `${pieceName(piece, catalog)}: phase must be less than the period.`, pieceId: piece.id });
    }
    const points = motionPoints(motion);
    if ((motion.type === "path" && (points.length < 2 || points.length > 4)) || (motion.type === "linear" && points.length !== 2)) {
      issues.push({ code: "motion_path_points", message: `${pieceName(piece, catalog)}: a path needs 2 to 4 points.`, pieceId: piece.id });
    }
    if (points.some((point) => !Number.isFinite(point.dx) || !Number.isFinite(point.dy) || Math.abs(point.dx) > 20000 || Math.abs(point.dy) > 20000)) {
      issues.push({ code: "motion_point_bounds", message: `${pieceName(piece, catalog)}: route offsets must be within -20000 to 20000 stage units.`, pieceId: piece.id });
    }
    if (!pieceIsGameplay(piece, catalog) && !pieceDefinition(piece, catalog)?.motionEditor) {
      issues.push({ code: "motion_decor", message: `${pieceName(piece, catalog)}: this piece does not support a movement path.`, pieceId: piece.id });
    }
  }
  for (const piece of doc.pieces) {
    if (piece.surface?.traction !== null && piece.surface?.traction !== undefined && !TRACTION_LEVELS.includes(piece.surface.traction)) {
      issues.push({ code: "traction_level", message: `${pieceName(piece, catalog)}: traction must be one of the twelve levels.`, pieceId: piece.id });
    }
    if (piece.shape) for (const message of shapeErrors(piece.shape)) issues.push({ code:"shape", message:`${pieceName(piece,catalog)}: ${message}`, pieceId:piece.id });
    for (const message of collisionKindErrors(piece.collisionKinds)) issues.push({ code: "collision_kinds", message: `${pieceName(piece, catalog)}: ${message}`, pieceId: piece.id });
  }
  if (!doc.pieces.some((piece) => !piece.hidden && pieceHasFloor(piece, catalog))) {
    issues.push({ code: "no_floor", message: "The stage needs at least one floor to stand on.", target: "pieces" });
  }
  if (!doc.name.trim()) {
    issues.push({ code: "name", message: "Give the stage a name.", target: "stage" });
  }
  return issues;
}

export function stageLabel(name) {
  // The stage select label: alphanumeric words, at most 23 characters.
  return String(name || "")
    .replace(/[^A-Za-z0-9 ]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 23);
}
