// Minimal observable store and an undo history for the editor document.

export function createStore(initial = {}) {
  let state = { ...initial };
  const listeners = new Set();
  const notify = (changed) => {
    for (const listener of listeners) listener(state, changed);
  };
  return {
    get: () => state,
    set(patch) {
      const changed = [];
      for (const [key, value] of Object.entries(patch)) {
        if (state[key] !== value) changed.push(key);
      }
      if (!changed.length) return state;
      state = { ...state, ...patch };
      notify(changed);
      return state;
    },
    update(fn) {
      return this.set(fn(state) || {});
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}

// History keeps full document snapshots. Documents are small (tens of pieces), so
// cloning is cheap and makes every gesture exactly one step.
export function createHistory({ limit = 200 } = {}) {
  let past = [];
  let future = [];
  let present = null;
  let previewBase = null;
  let savedFingerprint = "";
  const listeners = new Set();
  const notify = () => {
    for (const listener of listeners) listener(history);
  };
  const clone = (value) => (typeof structuredClone === "function" ? structuredClone(value) : JSON.parse(JSON.stringify(value)));
  const history = {
    reset(doc, { saved = true } = {}) {
      present = { doc: clone(doc), label: "open" };
      previewBase = null;
      past = [];
      future = [];
      if (saved) savedFingerprint = history.fingerprint(doc);
      notify();
    },
    get doc() {
      return present ? present.doc : null;
    },
    get labels() {
      return { undo: past.length ? past[past.length - 1].label : null, redo: future.length ? future[future.length - 1].label : null };
    },
    // commit(label, nextDoc) records one undo step. Pass {merge:true} to fold into the
    // previous step with the same label (used by numeric field typing).
    commit(label, nextDoc, { merge = false } = {}) {
      if (!present) {
        present = { doc: clone(nextDoc), label };
        notify();
        return;
      }
      // A gesture previews many intermediate documents; the step records the
      // document from before the first preview.
      const before = previewBase || present;
      previewBase = null;
      if (!(merge && before.label === label && past.length)) {
        past.push(before);
        if (past.length > limit) past.shift();
      }
      present = { doc: clone(nextDoc), label };
      future = [];
      notify();
    },
    // Replace the present document without creating a step (live gesture previews).
    preview(nextDoc) {
      if (!present) return;
      if (!previewBase) previewBase = present;
      present = { doc: nextDoc, label: present.label };
      notify();
    },
    // Drop any preview and return to the last committed document.
    cancelPreview() {
      if (!previewBase) return false;
      present = previewBase;
      previewBase = null;
      notify();
      return true;
    },
    undo() {
      if (previewBase) history.cancelPreview();
      if (!past.length) return false;
      future.push(present);
      present = past.pop();
      notify();
      return true;
    },
    redo() {
      if (previewBase) history.cancelPreview();
      if (!future.length) return false;
      past.push(present);
      present = future.pop();
      notify();
      return true;
    },
    get canUndo() {
      return past.length > 0;
    },
    get canRedo() {
      return future.length > 0;
    },
    fingerprint(doc) {
      return JSON.stringify(doc);
    },
    markSaved(doc) {
      savedFingerprint = history.fingerprint(doc ?? present?.doc ?? null);
      notify();
    },
    get dirty() {
      if (!present) return false;
      return history.fingerprint(present.doc) !== savedFingerprint;
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    clone,
  };
  return history;
}
