import test from "node:test";
import assert from "node:assert/strict";
import { fromSaved, toSaved, checkDocument, createPieceFromDefinition, pieceSegments, nextPieceId, stageIdentity } from "../app/stage-doc.js";
import { createCatalog } from "../app/catalog.js";

const definitions = {
  battlefield_base: {
    id: "battlefield_base",
    name: "Battlefield Base",
    kind: "gameplay",
    category: "base",
    common: true,
    reusable: true,
    surfaceEditable: true,
    block: { type: "battlefield_base", width: 171, height: 50, rotation: 0, dropThrough: false, ledgeGrab: true, techable: true, material: "native" },
    collisionSegments: [
      { from: [-85.5, 25], to: [85.5, 25], direction: "floor" },
      { from: [85.5, 25], to: [85.5, -25], direction: "rwall" },
    ],
    collisionReference: { width: 171, height: 50, rotation: 0 },
    hasMesh: false,
  },
  battlefield_top_platform: {
    id: "battlefield_top_platform",
    name: "Battlefield Top Platform",
    kind: "gameplay",
    category: "platform",
    common: true,
    reusable: true,
    surfaceEditable: true,
    block: { type: "battlefield_top_platform", width: 47, height: 2, rotation: 0, dropThrough: true, ledgeGrab: false, techable: true, material: "native" },
    collisionSegments: null,
    collisionReference: { width: 47, height: 2, rotation: 0 },
    hasMesh: false,
  },
};
const catalog = createCatalog(definitions);

for (const wrapped of [false, true]) {
  test(`music ${wrapped ? "object" : "array"} loads as an editable playlist and survives save`, () => {
    const tracks = [
      { track: "terminal:140:gerudo_valley_sr", weight: 100 },
      { track: "terminal:141:gerudo_valley_3ds", weight: 100 },
    ];
    const raw = { ...sampleEditorStage(), music: wrapped ? { playlist: tracks, note: "source" } : tracks };
    const doc = fromSaved(raw, catalog);
    assert.deepEqual(doc.music.playlist, tracks);
    doc.music.playlist[0].weight = 75;
    doc.music.playlist.push({ track: "melee:81:sp_zako", weight: 50 });
    assert.equal(tracks[0].weight, 100);
    assert.equal(tracks.length, 2);
    const saved = toSaved(doc);
    assert.deepEqual(saved.music.playlist, [
      { track: "terminal:140:gerudo_valley_sr", weight: 75 },
      { track: "terminal:141:gerudo_valley_3ds", weight: 100 },
      { track: "melee:81:sp_zako", weight: 50 },
    ]);
    if (wrapped) assert.equal(saved.music.note, "source");
    assert.deepEqual(fromSaved(saved, catalog).music, doc.music);
    doc.music = null;
    assert.equal("music" in toSaved(doc), false);
  });
}

function sampleEditorStage() {
  return {
    name: "Round Trip",
    baseStage: "battlefield",
    environment: { schema: "melee.stage_builder.environment/v1", sourceStage: "battlefield", background: "native", lighting: "native", audio: "native" },
    components: [
      { id: "base", definitionId: "battlefield_base", transform: { x: 0, y: -20, width: 171, height: 50, rotation: 0 }, surface: { material: "native", traction: 1.15, dropThrough: false, ledgeGrab: true, techable: true } },
      { id: "top", definitionId: "battlefield_top_platform", transform: { x: 0, y: 54, width: 47, height: 2, rotation: 0 }, surface: { material: "ice", dropThrough: true, ledgeGrab: false, techable: true }, motion: { type: "path", period: 240, phase: 30, points: [{ x: 0, y: 54 }, { x: 40, y: 54 }, { x: 40, y: 74 }] } },
    ],
    blocks: [{ id: "solid", type: "rot_platform", x: 60, y: 10, width: 52, height: 5, rotation: 15, dropThrough: false, ledgeGrab: true, techable: true, material: "basic", color: "#8a918d" }],
    spawnPoints: [
      { x: -30, y: 10, player: 1 },
      { x: -10, y: 10, player: 2 },
      { x: 10, y: 10, player: 3 },
      { x: 30, y: 10, player: 4 },
    ],
    respawnPoints: [
      { x: -60, y: 70 },
      { x: -20, y: 86 },
      { x: 20, y: 86 },
      { x: 60, y: 70 },
    ],
    blastZone: { left: -230, right: 230, top: 200, bottom: -110 },
    cameraBounds: { left: -170, right: 170, top: 130, bottom: -70 },
    description: "fixture",
    importedStage: { assetId: "demo" },
  };
}

test("camelCase stages round-trip through the document", () => {
  const raw = sampleEditorStage();
  const doc = fromSaved(raw, { definitions });
  assert.equal(doc.format, "editor");
  assert.equal(doc.pieces.length, 3);
  const top = doc.pieces[1];
  assert.equal(top.motion.type, "path");
  assert.deepEqual(top.motion.points, [
    { dx: 0, dy: 0 },
    { dx: 40, dy: 0 },
    { dx: 40, dy: 20 },
  ]);
  const saved = toSaved(doc);
  assert.deepEqual(saved.components[1].motion.points, [
    { x: 0, y: 54 },
    { x: 40, y: 54 },
    { x: 40, y: 74 },
  ]);
  assert.equal(saved.components[0].surface.traction, 1.15);
  assert.equal(saved.blocks[0].color, "#8a918d");
  assert.equal(saved.blocks[0].rotation, 15);
  assert.deepEqual(saved.spawnPoints[2], { x: 10, y: 10, player: 3 });
  assert.deepEqual(saved.blastZone, raw.blastZone);
  assert.deepEqual(saved.importedStage, { assetId: "demo" });
  assert.equal(saved.description, "fixture");
  assert.equal(stageIdentity(doc), "round_trip");
});

test("snake_case build stages keep their format and id", () => {
  const raw = {
    id: "bf_added",
    name: "BF Added",
    baseStage: "battlefield",
    blocks: [{ type: "battlefield_base", x: 0, y: -25, width: 171, height: 50, rotation: 0, dropThrough: false, ledgeGrab: true, techable: true, material: "native" }],
    spawns: [{ x: -30, y: 10 }, { x: -10, y: 10 }, { x: 10, y: 10 }, { x: 30, y: 10 }],
    respawns: [{ x: -70, y: 70 }, { x: 50, y: 70 }, { x: -25, y: 45 }, { x: 25, y: 45 }],
    blast_zone: { left: -224, right: 224, top: 200, bottom: -108.8 },
    camera_bounds: { left: -160, right: 160, top: 136, bottom: -47.2 },
    metaStageTemplate: "battlefield",
  };
  const doc = fromSaved(raw, { definitions });
  assert.equal(doc.format, "build");
  assert.equal(stageIdentity(doc), "bf_added");
  const saved = toSaved(doc);
  assert.equal(saved.id, "bf_added");
  assert.equal(saved.metaStageTemplate, "battlefield");
  assert.ok(saved.blast_zone);
  assert.ok(!("blastZone" in saved));
  assert.equal(saved.spawns.length, 4);
  assert.ok(!("spawnPoints" in saved));
});

test("checkDocument reports camera outside the blast zone and too many movers", () => {
  const doc = fromSaved(sampleEditorStage(), { definitions });
  doc.cameraBounds.left = -300;
  const issues = checkDocument(doc, catalog);
  assert.ok(issues.some((issue) => issue.code === "camera_outside_blast"));
  for (let i = 0; i < 129; i += 1) {
    doc.pieces.push({ ...doc.pieces[1], id: `m${i}`, motion: { type: "linear", dx: 10, dy: 0, period: 100, phase: 0 } });
  }
  assert.ok(checkDocument(doc, catalog).some((issue) => issue.code === "too_many_moving"));
});

test("checkDocument requires a floor", () => {
  const doc = fromSaved(sampleEditorStage(), { definitions });
  doc.pieces = [];
  assert.ok(checkDocument(doc, catalog).some((issue) => issue.code === "no_floor"));
});

test("pieceSegments scales definition segments and synthesizes platform rails", () => {
  const doc = fromSaved(sampleEditorStage(), { definitions });
  const base = pieceSegments(doc.pieces[0], catalog);
  assert.equal(base.length, 2);
  assert.ok(Math.abs(base[0].a.x - -85.5) < 1e-6);
  assert.ok(Math.abs(base[0].a.y - 5) < 1e-6);
  const top = pieceSegments(doc.pieces[1], catalog);
  assert.equal(top.length, 1);
  assert.equal(top[0].direction, "floor");
  assert.ok(Math.abs(top[0].a.y - 55) < 1e-6);
});

test("createPieceFromDefinition yields unique ids and definition defaults", () => {
  const doc = fromSaved(sampleEditorStage(), { definitions });
  const piece = createPieceFromDefinition(definitions.battlefield_top_platform, doc, { x: 5, y: 6 });
  assert.equal(piece.kind, "component");
  assert.equal(piece.width, 47);
  assert.equal(piece.surface.dropThrough, true);
  doc.pieces.push(piece);
  const next = nextPieceId(doc, "battlefield_top_platform");
  assert.notEqual(next, piece.id);
  assert.ok(!doc.pieces.some((p) => p.id === next));
});

// Motion serialization only needs the platform definition. Donor meshes are installed by Get Assets.
const randall = {
  id: "yoshis_story_randall", kind: "gameplay",
  block: {
    type: "rot_platform", x: -100, y: -20, width: 17, height: 26,
    motion: { type: "path", period: 600, phase: 0, points: [
      { dx: 0, dy: 0 }, { dx: 200, dy: 0 }, { dx: 0, dy: -50 }, { dx: -200, dy: 0 },
    ] },
  },
};
const randallDefinitions = { ...definitions, [randall.id]: randall };
const randallPath = [
  { x: 30, y: 80 }, { x: 230, y: 80 },
  { x: 230, y: 30 }, { x: 30, y: 30 },
];

test("adding Randall preserves its cumulative relative default loop", () => {
  const doc = fromSaved(sampleEditorStage(), { definitions: randallDefinitions });
  doc.pieces.push(createPieceFromDefinition(randall, doc, { x: 30, y: 80 }));
  const saved = toSaved(doc);
  assert.deepEqual(saved.components.at(-1).motion.points, randallPath);
  const reopened = fromSaved(saved, { definitions: randallDefinitions });
  assert.deepEqual(toSaved(reopened).components.at(-1).motion.points, randallPath);
});

test("loading Randall inherits absent motion and retains explicit motion disabling", () => {
  const stage = { components: [{ id: "cloud", definitionId: randall.id, transform: { x: 30, y: 80 } }] };
  const doc = fromSaved(stage, { definitions: randallDefinitions });
  assert.deepEqual(toSaved(doc).components[0].motion?.points, randallPath);
  doc.pieces[0].motion = null;
  assert.equal(toSaved(doc).components[0].motion, null);
  const reopened = fromSaved(toSaved(doc), { definitions: randallDefinitions });
  assert.equal(reopened.pieces[0].motion, null);
  assert.equal(toSaved(reopened).components[0].motion, null);
});

test("loading Randall without a transform uses its definition origin", () => {
  const doc = fromSaved({ components: [{ definitionId: randall.id }] }, { definitions: randallDefinitions });
  assert.equal(doc.pieces[0].x, -100);
  assert.equal(doc.pieces[0].y, -20);
  assert.deepEqual(toSaved(doc).components[0].motion.points, [
    { x: -100, y: -20 }, { x: 100, y: -20 },
    { x: 100, y: -70 }, { x: -100, y: -70 },
  ]);
});

test("legacy mover blocks retain explicit stopped motion and preview definition defaults", () => {
  for (const identity of [
    { type: randall.id },
    { type: "rot_platform", component: { definitionId: randall.id } },
    { type: "rot_platform", component: { componentId: randall.id } },
  ]) {
    const raw = { blocks: [{ ...identity, x: 30, y: 80, width: 17, height: 26, motion: null }] };
    const stopped = fromSaved(raw, { definitions: randallDefinitions });
    assert.equal(stopped.pieces[0].definitionId, randall.id);
    assert.equal(stopped.pieces[0].motion, null);
    assert.equal(toSaved(stopped).blocks[0].motion, null);
    assert.equal(toSaved(stopped).blocks[0].type, identity.type);
    assert.deepEqual(toSaved(stopped).blocks[0].component, identity.component);
    delete raw.blocks[0].motion;
    const moving = fromSaved(raw, { definitions: randallDefinitions });
    assert.equal(moving.pieces[0].motion.type, "path");
    assert.deepEqual(toSaved(moving).blocks[0].motion.points, [
      { x: 30, y: 80 }, { x: 230, y: 80 }, { x: 230, y: 30 }, { x: 30, y: 30 },
    ]);
    moving.pieces[0].motion = null;
    assert.equal(toSaved(moving).blocks[0].motion, null);
    assert.equal(fromSaved(toSaved(moving), { definitions: randallDefinitions }).pieces[0].motion, null);
  }
});

test("path loading preserves mixed relative and partial absolute waypoints", () => {
  const raw = sampleEditorStage();
  raw.components[1].transform = { x: 30, y: 80 };
  raw.components[1].motion.points = [{ dx: 10, dy: 5 }, { x: 50 }, { dy: -12 }, { x: -10, y: 3 }];
  const saved = toSaved(fromSaved(raw, { definitions }));
  assert.deepEqual(saved.components[1].motion.points, [
    { x: 40, y: 85 }, { x: 50, y: 85 }, { x: 50, y: 73 }, { x: -10, y: 3 },
  ]);
});

test("Smashville keeps both endpoints editable across placement, translation and resizing", () => {
  const smashville = {
    id: "beyond_melee_smashville_moving_platform", kind: "gameplay",
    block: { type: "rot_platform", x: 0, y: 35, width: 50, height: 3.5,
      motion: { type: "linear", period: 240, phase: 0, points: [{ dx: -40, dy: 0 }, { dx: 80, dy: 0 }] },
    },
  };
  const defs = { ...definitions, [smashville.id]: smashville };
  const doc = fromSaved({}, { definitions: defs });
  const piece = createPieceFromDefinition(smashville, doc, { x: 30, y: 80 });
  assert.deepEqual(piece.motion.points, [{ dx: -40, dy: 0 }, { dx: 40, dy: 0 }]);
  piece.motion.points = [{ dx: -25, dy: -15 }, { dx: 65, dy: 20 }];
  piece.x += 10;
  piece.y += 5;
  piece.width *= 2;
  piece.height *= 2;
  piece.rotation = 35;
  doc.pieces.push(piece);
  const saved = toSaved(doc);
  assert.deepEqual(saved.components[0].motion.points, [{ x: 15, y: 70 }, { x: 105, y: 105 }]);
  assert.equal(saved.components[0].motion.period, 240);
  assert.deepEqual(fromSaved(saved, { definitions: defs }).pieces[0].motion, piece.motion);
  assert.ok(!checkDocument(doc, createCatalog(defs)).some((issue) => issue.code.startsWith("motion_")));
});

test("legacy linear dx/dy documents round-trip until their endpoints are edited", () => {
  const raw = sampleEditorStage();
  raw.components[1].motion = { type: "linear", dx: 55, dy: -25, period: 300, phase: 20 };
  const saved = toSaved(fromSaved(raw, { definitions }));
  assert.deepEqual(saved.components[1].motion, raw.components[1].motion);
});

test("route offsets use the card bounds and permit overlapping points", () => {
  const doc = fromSaved(sampleEditorStage(), { definitions });
  for (const type of ["linear", "path"]) {
    doc.pieces[1].motion = { type, period: 65535, phase: 65534, points: [{ dx: 20000, dy: -20000 }, { dx: 20000, dy: -20000 }] };
    assert.ok(!checkDocument(doc, catalog).some((issue) => issue.code.startsWith("motion_")));
    doc.pieces[1].motion.points[0].dx = 20000.01;
    assert.ok(checkDocument(doc, catalog).some((issue) => issue.code === "motion_point_bounds"));
  }
});
