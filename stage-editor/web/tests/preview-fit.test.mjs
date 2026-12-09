import test from "node:test";
import assert from "node:assert/strict";
import { fitBounds, fromSaved, selectionBounds, toSaved } from "../app/stage-doc.js";

test("stage fit frames gameplay while scenery remains selectable and saved", () => {
  const raw = { blocks: [
    { id: "floor", x: 0, y: 0, width: 180, height: 6 },
    { id: "scenery", x: 300, y: 500, width: 2000, height: 2000, visualOnly: true },
    { id: "hidden", x: 3000, y: 5000, width: 100, height: 100, hidden: true },
  ] };
  const doc = fromSaved(raw);
  const saved = toSaved(doc);
  assert.deepEqual(fitBounds(doc), { left: -90, right: 90, top: 30, bottom: -30 });
  assert.deepEqual(selectionBounds(doc, ["scenery"]), { left: -700, right: 1300, top: 1500, bottom: -500 });
  assert.deepEqual(toSaved(doc), saved);
});

test("stage fit keeps a scenery-only document accessible", () => {
  const doc = fromSaved({ blocks: [
    { id: "scenery", x: 300, y: 500, width: 2000, height: 2000, collision: false },
  ] });
  assert.deepEqual(fitBounds(doc), { left: -700, right: 1300, top: 1500, bottom: -500 });
});
