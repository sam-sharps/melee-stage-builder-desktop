import test from "node:test";
import assert from "node:assert/strict";
import { createHistory } from "../app/store.js";

test("a previewed gesture commits one step whose undo restores the pre-gesture document", () => {
  const history = createHistory();
  history.reset({ value: 0 });
  history.preview({ value: 1 });
  history.preview({ value: 2 });
  history.commit("Move", { value: 2 });
  assert.equal(history.doc.value, 2);
  assert.ok(history.dirty);
  assert.ok(history.undo());
  assert.equal(history.doc.value, 0);
  assert.ok(!history.dirty);
  assert.ok(history.redo());
  assert.equal(history.doc.value, 2);
});

test("merge folds repeated steps with the same label", () => {
  const history = createHistory();
  history.reset({ value: 0 });
  history.commit("Nudge", { value: 1 }, { merge: true });
  history.commit("Nudge", { value: 2 }, { merge: true });
  history.commit("Nudge", { value: 3 }, { merge: true });
  assert.ok(history.undo());
  assert.equal(history.doc.value, 0);
});

test("cancelPreview discards uncommitted previews", () => {
  const history = createHistory();
  history.reset({ value: 0 });
  history.preview({ value: 5 });
  assert.ok(history.cancelPreview());
  assert.equal(history.doc.value, 0);
  assert.ok(!history.canUndo);
});

test("saving an earlier snapshot keeps later edits dirty and undo finds the saved version", () => {
  const history = createHistory();
  history.reset({ value: 0 });
  history.commit("First edit", { value: 1 });
  const submitted = history.doc;
  history.commit("Edit during save", { value: 2 });
  history.markSaved(submitted);
  assert.equal(history.doc.value, 2);
  assert.ok(history.dirty);
  assert.ok(history.undo());
  assert.equal(history.doc.value, 1);
  assert.ok(!history.dirty);
  assert.ok(history.redo());
  assert.ok(history.dirty);
});
