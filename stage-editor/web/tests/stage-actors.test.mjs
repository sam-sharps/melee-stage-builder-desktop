import test from "node:test";
import assert from "node:assert/strict";
import { configureComponentBudget, MAX_PIECES, fromSaved, toSaved, pieceSegments, pieceHasSurface, pieceRenderLayer, checkDocument } from "../app/stage-doc.js";
import { pieceMeshTriangles } from "../app/thumbnail.js";

const definitions = {
  tree: { id: "tree", kind: "actor", renderLayer: "background", block: { width: 40, height: 80 } },
  tornado: { id: "tornado", kind: "actor", renderLayer: "foreground", motionEditor: { type: "linear" }, block: { width: 20, height: 40 } },
  floor: { id: "floor", kind: "gameplay", block: { width: 100, height: 5 } },
};
const catalog = { definition: (id) => definitions[id] };

test("reviewed palette growth updates the shared authored capacity", () => {
  configureComponentBudget({ runtime_capacity: 128, embedded_palette_count: 95 });
  assert.equal(MAX_PIECES, 33);
  configureComponentBudget({ runtime_capacity: 128, embedded_palette_count: 103 });
  assert.equal(MAX_PIECES, 25);
  configureComponentBudget({ runtime_capacity: 256, embedded_palette_count: 103 });
  assert.equal(MAX_PIECES, 153, "The client must not independently hardcode the runtime limit");
  assert.throws(() => configureComponentBudget({ runtime_capacity: 128, embedded_palette_count: 129 }));
  assert.throws(() => configureComponentBudget({ runtime_capacity: 128 }));
});

test("actors preserve transforms on save and never gain a fake solid surface", () => {
  const stage = { name: "Actors", components: [
    { id: "tree", definitionId: "tree", transform: { x: 15, y: 25, width: 30, height: 90, rotation: 20 } },
    { id: "tornado", definitionId: "tornado", transform: { x: -10, y: 0, width: 20, height: 40, rotation: 0 } },
    { id: "floor", definitionId: "floor" },
  ] };
  const doc = fromSaved(stage, { definitions });
  assert.deepEqual(toSaved(doc).components[0].transform, stage.components[0].transform);
  assert.deepEqual(doc.pieces.map((p) => pieceRenderLayer(p, catalog)), [0, 2, 1]);
  for (const actor of doc.pieces.slice(0, 2)) {
    assert.deepEqual(pieceSegments(actor, catalog), []);
    assert.equal(pieceHasSurface(actor, catalog), false);
  }
  doc.pieces = doc.pieces.filter((piece) => piece.id !== "tree");
  assert.deepEqual(toSaved(doc).components.map((p) => p.definitionId), ["tornado", "floor"]);
});

test("actor thumbnail meshes scale, rotate and translate in the editor reference frame", () => {
  const geometry = { reference: { width: 10, height: 20, rotation: 0 }, triangles: [[0, 0, 5, 0, 0, 10]] };
  const mesh = pieceMeshTriangles({ x: 10, y: 20, width: 20, height: 60, rotation: 90 }, geometry)[0];
  const rounded = mesh.map((p) => [Math.round(p.x), Math.round(p.y)]);
  assert.deepEqual(rounded, [[10, 20], [10, 30], [-20, 20]]);
  assert.deepEqual(pieceMeshTriangles({ x: 0, y: 0, width: 50, height: 80 }, null), [], "Missing actor meshes never become rectangles");
});

test("supported tornado paths validate without enabling routes on stationary actors", () => {
  const motion = { type: "linear", points: [{ dx: -25, dy: 0 }, { dx: 50, dy: 10 }], period: 360, phase: 0 };
  const doc = fromSaved({ name: "Actor paths", components: [
    { id: "tornado", definitionId: "tornado", motion },
    { id: "tree", definitionId: "tree", motion },
  ] }, { definitions });
  const issues = checkDocument(doc, catalog).filter((issue) => issue.code === "motion_decor");
  assert.deepEqual(issues.map((issue) => issue.pieceId), ["tree"]);
});
