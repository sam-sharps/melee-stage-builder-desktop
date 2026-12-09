import test from "node:test";
import assert from "node:assert/strict";
import { collisionKindErrors, cloneCollisionKinds } from "../app/collision-kinds.js";
import { fromSaved, toSaved, checkDocument } from "../app/stage-doc.js";
import { createHistory } from "../app/store.js";
import { createCatalog } from "../app/catalog.js";

const entries = [
  { source: [[0.123456789123, 1], [0.75, -0.125]], kind: "left_wall" },
  { source: [[0, 0], [1, 0]], kind: "ceiling" },
];
const catalog = createCatalog({});

function stage(format) {
  return {
    name: "Imported surface types",
    ...(format === "build" ? { blast_zone: { left: -230, right: 230, top: 200, bottom: -110 } } : { spawnPoints: [] }),
    components: [{ id: "component", definitionId: "fixture", collisionKinds: cloneCollisionKinds(entries) }],
    blocks: [{ id: "block", type: "solid", x: 0, y: 0, width: 100, height: 10, collisionKinds: [] }],
  };
}

for (const format of ["editor", "build"]) {
  test(`${format} import preserves source precision, empty Auto and ownership across save/reload`, () => {
    const raw = stage(format);
    const doc = fromSaved(raw);
    assert.equal(doc.format, format);
    assert.deepEqual(doc.pieces[0].collisionKinds, entries);
    assert.equal("collisionKinds" in doc.pieces[0].extra, false);
    assert.equal("collisionKinds" in doc.pieces[1].extra, false);
    raw.components[0].collisionKinds[0].source[0][0] = 99;
    doc.pieces[0].rotation = 35;
    doc.pieces[0].width = 180;
    doc.pieces[0].surface.material = "ice";
    const saved = toSaved(doc);
    assert.deepEqual(saved.components[0].collisionKinds, entries);
    assert.deepEqual(saved.blocks[0].collisionKinds, []);
    assert.deepEqual(toSaved(fromSaved(saved)).components[0].collisionKinds, entries);
    saved.components[0].collisionKinds[0].source[0][0] = 88;
    assert.deepEqual(doc.pieces[0].collisionKinds, entries);
    assert.equal(checkDocument(doc, catalog).some((issue) => issue.code === "collision_kinds"), false);
  });
}

test("absent overrides remain absent, while malformed imports stay intact and block saving", () => {
  const raw = stage("editor");
  delete raw.components[0].collisionKinds;
  raw.blocks[0].collisionKinds = { source: "bad", kind: "floor" };
  const doc = fromSaved(raw);
  const saved = toSaved(doc);
  assert.equal("collisionKinds" in saved.components[0], false);
  assert.deepEqual(saved.blocks[0].collisionKinds, raw.blocks[0].collisionKinds);
  assert.deepEqual(checkDocument(doc, catalog).filter((issue) => issue.code === "collision_kinds").map((issue) => issue.pieceId), ["block"]);
});

test("history preserves imported fields through independent clone edits, undo/redo and gesture cancellation", () => {
  const history = createHistory();
  history.reset(fromSaved(stage("editor")));
  const source = history.doc.pieces[0];
  const copy = { ...source, id: "copy", collisionKinds: cloneCollisionKinds(source.collisionKinds) };
  copy.collisionKinds[0].kind = "right_wall";
  assert.deepEqual(source.collisionKinds, entries);
  history.commit("Duplicate", { ...history.doc, pieces: [...history.doc.pieces, copy] });
  history.preview({ ...history.doc, pieces: history.doc.pieces.map((piece) => ({ ...piece, x: piece.x + 10 })) });
  history.cancelPreview();
  assert.equal(history.doc.pieces[0].x, source.x);
  assert.ok(history.undo());
  assert.equal(history.doc.pieces.length, 2);
  assert.deepEqual(toSaved(history.doc).components[0].collisionKinds, entries);
  assert.ok(history.redo());
  assert.equal(toSaved(history.doc).components[1].collisionKinds[0].kind, "right_wall");
  assert.deepEqual(toSaved(history.doc).components[0].collisionKinds, entries);
});

test("type schema accepts every explicit kind and exact capacity without clamping coordinates", () => {
  const kinds = ["floor", "ceiling", "left_wall", "right_wall"];
  const atCapacity = Array.from({ length: 64 }, (_, i) => ({ source: [[i / 100, -0.1], [i / 100, 1.1]], kind: kinds[i % 4] }));
  assert.deepEqual(collisionKindErrors(undefined), []);
  assert.deepEqual(collisionKindErrors([]), []);
  assert.deepEqual(collisionKindErrors(atCapacity), []);
  assert.match(collisionKindErrors([...atCapacity, { source: [[2, 0], [2, 1]], kind: "floor" }])[0], /64/);
  // Tolerance matching is compiler-owned; near-equal source identities are not
  // silently merged or rounded in the document layer.
  assert.deepEqual(collisionKindErrors([
    { source: [[0, 0], [1, 1]], kind: "floor" },
    { source: [[0.000001, 0], [1, 1]], kind: "ceiling" },
  ]), []);
});

test("type schema rejects invalid values and reversed duplicates without changing the input", () => {
  const invalid = [null, {}, [null], [{ source: [[0, 0], [1, 1]], kind: "auto" }],
    [{ source: [[0, 0], [1, 1]], kind: "floor", line_id: 3 }],
    [{ source: [[0, 0], [0, 0]], kind: "floor" }],
    [{ source: [[0, "0"], [1, 1]], kind: "floor" }],
    [{ source: [[0, 0], [1, Infinity]], kind: "floor" }],
    [{ source: [[0, 0, 0], [1, 1]], kind: "floor" }],
    [{ source: [[0, 0], [1, 1]], kind: "floor" }, { source: [[1, 1], [0, 0]], kind: "ceiling" }]];
  for (const value of invalid) {
    const before = cloneCollisionKinds(value);
    assert.ok(collisionKindErrors(value).length, `Expected errors for ${JSON.stringify(value)}`);
    assert.deepEqual(value, before);
  }
});
