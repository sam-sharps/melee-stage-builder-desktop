import test from "node:test";
import assert from "node:assert/strict";
import { getEventListeners } from "node:events";
import { attachGestures } from "../app/canvas/gestures.js";

function dispatch(target, type, properties = {}) {
  const event = new Event(type, { cancelable: true });
  Object.assign(event, properties);
  target.dispatchEvent(event);
  return event;
}

test("gesture teardown removes owned listeners and permits a clean remount", (t) => {
  const originalWindow = globalThis.window;
  const windowTarget = new EventTarget();
  const mounted = [];
  globalThis.window = windowTarget;
  t.after(() => {
    for (const gestures of mounted) gestures.destroy();
    if (originalWindow === undefined) delete globalThis.window;
    else globalThis.window = originalWindow;
  });
  const canvas = Object.assign(new EventTarget(), {
    style: {},
    getBoundingClientRect: () => ({ left: 0, top: 0 }),
  });
  const canvasEvents = ["pointerdown", "pointermove", "pointerup", "pointercancel", "pointerleave", "wheel", "contextmenu"];
  const windowEvents = ["keydown", "keyup", "blur"];

  for (let mount = 0; mount < 3; mount++) {
    let renders = 0;
    let hoverChanges = 0;
    const ed = {
      camera: { cx: 0, cy: 0, zoom: 1 }, viewport: { width: 100, height: 100 },
      requestRender: () => renders++, setHover: () => hoverChanges++,
    };
    const gestures = attachGestures(canvas, ed);
    mounted.push(gestures);
    for (const type of canvasEvents) assert.equal(getEventListeners(canvas, type).length, 1, type);
    for (const type of windowEvents) assert.equal(getEventListeners(windowTarget, type).length, 1, type);

    dispatch(windowTarget, "keydown", { code: "Space" });
    assert.equal(gestures.spaceHeld, true);
    assert.equal(canvas.style.cursor, "grab");
    dispatch(windowTarget, "blur");
    assert.equal(gestures.spaceHeld, false);
    assert.equal(dispatch(canvas, "contextmenu").defaultPrevented, true);
    dispatch(canvas, "pointerleave");
    assert.equal(hoverChanges, 1);
    dispatch(canvas, "wheel", { clientX: 20, clientY: 20, deltaX: 5, deltaY: 10, deltaMode: 0 });
    assert.deepEqual(ed.camera, { cx: 5, cy: -10, zoom: 1 });
    const beforeClose = { renders, hoverChanges, camera: ed.camera };

    gestures.destroy();
    gestures.destroy(); // Teardown is safe when the view is closed more than once.
    for (const type of canvasEvents) assert.equal(getEventListeners(canvas, type).length, 0, type);
    for (const type of windowEvents) assert.equal(getEventListeners(windowTarget, type).length, 0, type);
    canvas.style.cursor = "closed";
    dispatch(windowTarget, "keydown", { code: "Space" });
    dispatch(windowTarget, "keyup", { code: "Space" });
    dispatch(windowTarget, "blur");
    dispatch(canvas, "pointerleave");
    const wheel = dispatch(canvas, "wheel", { clientX: 20, clientY: 20, deltaX: 100, deltaY: 100, deltaMode: 0 });
    assert.equal(wheel.defaultPrevented, false);
    assert.equal(dispatch(canvas, "contextmenu").defaultPrevented, false);
    assert.equal(canvas.style.cursor, "closed");
    assert.deepEqual({ renders, hoverChanges, camera: ed.camera }, beforeClose);
  }
});
