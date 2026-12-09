// Options and composition both replace fields in the same manifest. Keep their
// requests ordered across view lifetimes, without letting old replies replace
// newer optimistic edits. Abandoning a view must not cancel an accepted write.
const writers = new WeakMap();

export function packWrites(ctx) {
  if (writers.has(ctx)) return writers.get(ctx);
  const queues = new Map();
  const listeners = new Set();
  const copy = value => structuredClone(value);
  let watchingUnload = false;
  const beforeUnload = event => { event.preventDefault(); event.returnValue = ''; };
  const notify = () => {
    const pending = queues.size > 0;
    if (pending !== watchingUnload) {
      globalThis[pending ? 'addEventListener' : 'removeEventListener']?.('beforeunload', beforeUnload);
      watchingUnload = pending;
    }
    for (const listener of listeners) listener();
  };

  function queue(slug) {
    if (!queues.has(slug)) queues.set(slug, { tail: Promise.resolve(), pending: 0, exclusive: 0, fields: new Map() });
    return queues.get(slug);
  }

  function apply(pack, snapshot) {
    const current = ctx.data?.packs?.find(item => item.slug === pack.slug) || pack;
    Object.assign(current, copy(snapshot));
    if ('selected_stage_slugs' in snapshot) current.build_stage_count = current.selected_stage_slugs.length;
  }

  function enqueue(slugOrSlugs, operation, exclusive = false) {
    const slugs = [...new Set(Array.isArray(slugOrSlugs) ? slugOrSlugs : [slugOrSlugs])];
    const states = slugs.map(slug => [slug, queue(slug)]);
    const prior = Promise.all(states.map(([, state]) => state.tail));
    for (const [, state] of states) {
      state.pending++;
      if (exclusive) state.exclusive++;
    }
    const result = prior.then(operation).finally(() => {
      for (const [slug, state] of states) {
        state.pending--;
        if (exclusive) state.exclusive--;
        if (!state.pending) queues.delete(slug);
      }
      notify();
    });
    // A rejected request must not poison the remaining queue.
    for (const [, state] of states) {
      state.tail = result.catch(() => {});
    }
    notify();
    return result;
  }

  const writer = {
    async settled() {
      while (queues.size) await Promise.all([...queues.values()].map(state => state.tail));
    },
    pending(slug) { return slug ? Boolean(queues.get(slug)?.pending) : queues.size > 0; },
    locked(slug) { return Boolean(queues.get(slug)?.exclusive); },
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
    restore() {
      for (const state of queues.values()) {
        for (const field of state.fields.values()) {
          if (field.pending) apply(field.pack, field.desired);
        }
      }
    },
    // Structural actions hold the same queue and lock its controls until their
    // refresh completes, so a queued snapshot cannot undo an added/deleted stage.
    run(slugOrSlugs, operation) { return enqueue(slugOrSlugs, operation, true); },
    write(pack, group, snapshot, send) {
      const state = queue(pack.slug);
      const submitted = copy(snapshot);
      let field = state.fields.get(group);
      if (!field) {
        field = { pack, revision: 0, pending: 0, confirmed: copy(Object.fromEntries(
          Object.keys(snapshot).map(key => [key, pack[key]]),
        )) };
        state.fields.set(group, field);
      }
      const revision = ++field.revision;
      field.pending++;
      field.desired = submitted;
      apply(pack, submitted);
      return enqueue(pack.slug, async () => {
        try {
          const result = await send(copy(submitted));
          const saved = result?.stage_pack || result?.pack || {};
          field.confirmed = Object.fromEntries(Object.keys(submitted).map(key => [
            key, Object.hasOwn(saved, key) ? copy(saved[key]) : submitted[key],
          ]));
          if (revision === field.revision) {
            field.desired = field.confirmed;
            apply(pack, field.confirmed);
          }
          return result;
        } catch (error) {
          if (revision === field.revision) {
            field.desired = field.confirmed;
            apply(pack, field.confirmed);
          }
          throw error;
        } finally {
          field.pending--;
        }
      });
    },
  };
  writers.set(ctx, writer);
  return writer;
}
