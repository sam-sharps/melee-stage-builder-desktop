import test from "node:test";
import assert from "node:assert/strict";
import { createRenderer } from "../app/canvas/renderer.js";

test("renderer coalesces redraws and releases pending work on destroy", (t) => {
  const frames = new Map();
  let next = 0;
  const originalRequest = globalThis.requestAnimationFrame;
  const originalCancel = globalThis.cancelAnimationFrame;
  t.after(() => {
    if (originalRequest) globalThis.requestAnimationFrame = originalRequest;
    else delete globalThis.requestAnimationFrame;
    if (originalCancel) globalThis.cancelAnimationFrame = originalCancel;
    else delete globalThis.cancelAnimationFrame;
  });
  globalThis.requestAnimationFrame = (callback) => {
    frames.set(++next, callback);
    return next;
  };
  globalThis.cancelAnimationFrame = (id) => frames.delete(id);
  const renderer = createRenderer({ getContext: () => ({}), getBoundingClientRect: () => assert.fail("closed renderer resized") }, {});
  renderer.requestRender();
  renderer.requestRender();
  assert.equal(frames.size, 1);
  const stale = frames.values().next().value;
  renderer.destroy();
  assert.equal(frames.size, 0);
  renderer.requestRender();
  renderer.resize();
  stale();
  assert.equal(frames.size, 0);
});
