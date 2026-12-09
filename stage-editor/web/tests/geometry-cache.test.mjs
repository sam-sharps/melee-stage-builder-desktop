import test from "node:test";
import assert from "node:assert/strict";
import { createGeometryCache, createShapeGeometryCache } from "../app/canvas/geometry-cache.js";
import { initialShape, moveShapePoint, insertShapeBoundaryPoint, warpTriangles } from "../app/shape.js";

test("moving and rotating a shaped piece reuse its clipped local mesh", () => {
  const cache = createShapeGeometryCache();
  const source = { status: "ready", triangles: [[0, 0, 1, 0, 1, 1]] };
  const frame = { left: -50, right: 50, bottom: -5, top: 5 };
  const reference = { width: 100, height: 10, rotation: 0 };
  let piece = { x: 0, y: 0, rotation: 0, width: 100, height: 10, shape: initialShape() };
  let builds = 0;
  const get = () => cache.get(piece, source, frame, reference, () => {
    builds++;
    return warpTriangles(piece.shape, source.triangles);
  });
  const original = get();
  for (let i = 1; i <= 100; i++) {
    piece = { ...piece, x: i, y: i / 2, rotation: i };
    assert.strictEqual(get(), original);
  }
  assert.equal(builds, 1);

  const beforeDrag = piece.shape;
  piece = { ...piece, shape: moveShapePoint(piece.shape, 2, [1.2, 1.3]) };
  const deformed = get();
  assert.notStrictEqual(piece.shape, beforeDrag);
  assert.notDeepEqual(deformed, original);
  assert.deepEqual(beforeDrag, initialShape());
  assert.equal(builds, 2);
  piece = { ...piece, shape: insertShapeBoundaryPoint(piece.shape, [.4, -1]).shape };
  get();
  assert.equal(builds, 3);
});

test("local size, collision frame, source load and reference changes invalidate clipped geometry", () => {
  const cache = createShapeGeometryCache();
  let piece = { width: 100, height: 10, shape: initialShape() };
  let source = { status: "loading" };
  const frame = { left: -50, right: 50, bottom: -5, top: 5 };
  const reference = { width: 100, height: 10, rotation: 0 };
  let builds = 0;
  const get = () => cache.get(piece, source, frame, reference, () => ({ build: ++builds }));
  let previous = get();
  const expectRebuilt = () => {
    const next = get();
    assert.notStrictEqual(next, previous);
    assert.strictEqual(get(), next);
    previous = next;
  };
  source.status = "ready";
  source.triangles = [[0, 0, 1, 0, 1, 1]];
  expectRebuilt();
  for (const dimension of ["width", "height"]) {
    piece = { ...piece, [dimension]: piece[dimension] + 1 };
    expectRebuilt();
  }
  for (const bound of ["left", "right", "bottom", "top"]) {
    frame[bound] += 1;
    expectRebuilt();
  }
  for (const input of ["width", "height", "rotation"]) {
    reference[input] += 1;
    expectRebuilt();
  }
  source.triangles = [[0, 0, 2, 0, 2, 1]];
  expectRebuilt();
  source.outline = [[0, 0], [1, 0], [1, 1]];
  expectRebuilt();
  source = { ...source };
  expectRebuilt();
  assert.equal(builds, 14);
});

test("primitive geometry has a stable no-mesh identity without fetching", () => {
  const geometry = createGeometryCache({ geometry: () => assert.fail("must not fetch") });
  const source = geometry.get({ id: "primitive", primitive: true, category: "base" });
  assert.equal(source.status, "none");
  assert.strictEqual(geometry.get({ id: "primitive", primitive: true, category: "base" }), source);
  assert.strictEqual(geometry.get(null), source);
});

test("closed editors do not decode or announce late geometry responses", async () => {
  for (const failed of [false, true]) {
    let finish;
    let calls = 0;
    const source = new Promise((resolve, reject) => { finish = failed ? reject : resolve; });
    const geometry = createGeometryCache({ geometry: () => { calls++; return source; } }, () => assert.fail("closed editor notified"));
    geometry.get({ id: "base", category: "base" });
    geometry.destroy();
    // Successful late data would require Path2D if decoded; no DOM shim needed.
    finish(failed ? new Error("late failure") : { triangles: [[0, 0, 1, 0, 1, 1]] });
    await source.catch(() => {});
    await Promise.resolve();
    assert.equal(geometry.has("base"), false);
    assert.equal(geometry.get({ id: "other", category: "base" }).status, "none");
    assert.equal(calls, 1);
  }
});
