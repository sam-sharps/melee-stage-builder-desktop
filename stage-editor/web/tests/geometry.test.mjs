import test from "node:test";
import assert from "node:assert/strict";
import {
  rotatePoint,
  obbCorners,
  resizeByHandle,
  fitCamera,
  zoomAt,
  screenToWorld,
  snapAxis,
  motionOffset,
  normalizeDeg,
  pointInObb,
  rotateItemsAround,
} from "../app/geometry.js";

const close = (a, b, eps = 1e-6) => assert.ok(Math.abs(a - b) < eps, `${a} != ${b}`);

test("rotatePoint rotates counter-clockwise", () => {
  const p = rotatePoint(1, 0, 90);
  close(p.x, 0);
  close(p.y, 1);
});

test("normalizeDeg wraps into (-180, 180]", () => {
  assert.equal(normalizeDeg(190), -170);
  assert.equal(normalizeDeg(-190), 170);
  assert.equal(normalizeDeg(180), 180);
  assert.equal(normalizeDeg(-180), 180);
});

test("obbCorners of an unrotated piece", () => {
  const corners = obbCorners({ x: 10, y: 5, width: 4, height: 2, rotation: 0 });
  assert.deepEqual(corners.map((c) => [c.x, c.y]), [
    [8, 6],
    [12, 6],
    [12, 4],
    [8, 4],
  ]);
});

test("pointInObb respects rotation", () => {
  const piece = { x: 0, y: 0, width: 10, height: 2, rotation: 90 };
  assert.ok(pointInObb(0, 4, piece));
  assert.ok(!pointInObb(4, 0, piece));
});

test("resizeByHandle pins the opposite corner", () => {
  const piece = { x: 0, y: 0, width: 10, height: 4, rotation: 0 };
  const resized = resizeByHandle(piece, "tr", { x: 8, y: 4 });
  // bottom-left stays at (-5, -2)
  close(resized.x - resized.width / 2, -5);
  close(resized.y - resized.height / 2, -2);
  close(resized.width, 13);
  close(resized.height, 6);
});

test("resizeByHandle keeps aspect and resizes from center", () => {
  const piece = { x: 0, y: 0, width: 10, height: 5, rotation: 0 };
  const kept = resizeByHandle(piece, "br", { x: 10, y: -2 }, { keepAspect: true });
  close(kept.width / kept.height, 2);
  const centered = resizeByHandle(piece, "r", { x: 8, y: 0 }, { fromCenter: true });
  close(centered.x, 0);
  close(centered.width, 16);
});

test("fitCamera centers the bounds and leaves padding", () => {
  const camera = fitCamera({ left: -100, right: 100, bottom: -50, top: 50 }, { width: 1000, height: 500 });
  close(camera.cx, 0);
  close(camera.cy, 0);
  close(camera.zoom, Math.min((1000 * 0.82) / 200, (500 * 0.68) / 100));
});

test("zoomAt keeps the world point under the cursor fixed", () => {
  const viewport = { width: 800, height: 600 };
  const camera = { cx: 12, cy: -3, zoom: 2 };
  const before = screenToWorld(camera, viewport, 100, 50);
  const zoomed = zoomAt(camera, viewport, 100, 50, 1.5);
  const after = screenToWorld(zoomed, viewport, 100, 50);
  close(before.x, after.x);
  close(before.y, after.y);
  close(zoomed.zoom, 3);
});

test("snapAxis picks the closest candidate within the threshold", () => {
  const result = snapAxis([10.4, 20], [10, 25], 1);
  close(result.delta, -0.4);
  assert.equal(result.matched, 10);
  const none = snapAxis([10.4], [15], 1);
  assert.equal(none.matched, null);
});

test("linear motion ping-pongs over one period", () => {
  const motion = { type: "linear", dx: 100, dy: 0, period: 200, phase: 0 };
  close(motionOffset(motion, 0).x, 0);
  close(motionOffset(motion, 100).x, 100);
  close(motionOffset(motion, 50).x, 50);
  close(motionOffset(motion, 150).x, 50);
  close(motionOffset(motion, 200).x, 0);
});

test("path motion loops through its points and back", () => {
  const motion = { type: "path", period: 300, phase: 0, points: [{ dx: 0, dy: 0 }, { dx: 30, dy: 0 }, { dx: 30, dy: 30 }] };
  close(motionOffset(motion, 0).x, 0);
  close(motionOffset(motion, 100).x, 30);
  close(motionOffset(motion, 100).y, 0);
  close(motionOffset(motion, 200).y, 30);
  // last leg returns to the origin
  const back = motionOffset(motion, 250);
  close(back.x, 15);
  close(back.y, 15);
});

test("rotateItemsAround keeps the group rigid", () => {
  const items = [
    { id: "a", x: 10, y: 0, rotation: 0 },
    { id: "b", x: -10, y: 0, rotation: 0 },
  ];
  const rotated = rotateItemsAround(items, { x: 0, y: 0 }, 90);
  close(rotated[0].x, 0);
  close(rotated[0].y, 10);
  close(rotated[1].y, -10);
  assert.equal(rotated[0].rotation, 90);
});

test("linear motion supports independent arbitrary 2D endpoints and a phase", () => {
  const motion = { type: "linear", period: 240, phase: 0, points: [{ dx: -40, dy: 15 }, { dx: 65, dy: -20 }] };
  assert.deepEqual(motionOffset(motion, 0), { x: -40, y: 15 });
  assert.deepEqual(motionOffset(motion, 120), { x: 65, y: -20 });
  assert.deepEqual(motionOffset(motion, 240), { x: -40, y: 15 });
  assert.deepEqual(motionOffset(motion, 60), { x: 12.5, y: -2.5 });
  assert.deepEqual(motionOffset(motion, 180), { x: 12.5, y: -2.5 });
  assert.deepEqual(motionOffset({ ...motion, phase: 120 }, 0), { x: 65, y: -20 });
});

test("closed routes return to a movable first point", () => {
  const motion = { type: "path", period: 600, points: [{ dx: 12, dy: -7 }, { dx: 80, dy: 20 }, { dx: 15, dy: 40 }] };
  assert.deepEqual(motionOffset(motion, 0), { x: 12, y: -7 });
  assert.deepEqual(motionOffset(motion, 200), { x: 80, y: 20 });
  assert.deepEqual(motionOffset(motion, 600), { x: 12, y: -7 });
});
