import test from 'node:test';
import assert from 'node:assert/strict';
import { setImmediate as tick } from 'node:timers/promises';
import { packWrites } from '../app/pack-writes.js';

function fixture() {
  const pack = { slug: 'one', name: 'One', package_options: { ucf: true, stocks: 4 },
    stage_order: ['a', 'b'], selected_stage_slugs: ['a', 'b'], launch_stage_slug: 'a' };
  const ctx = { data: { packs: [pack] } };
  return { pack, ctx, writes: packWrites(ctx) };
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

test('ordered snapshots survive an old reply, and a newer failure restores the successful write', async () => {
  const { pack, writes } = fixture();
  const first = deferred(), second = deferred(), sent = [];
  const one = writes.write(pack, 'options', { package_options: { ucf: false, stocks: 4 } }, snapshot => {
    sent.push(snapshot); return first.promise;
  });
  const two = writes.write(pack, 'options', { package_options: { ucf: false, stocks: 2 } }, snapshot => {
    sent.push(snapshot); return second.promise;
  });
  const rejected = assert.rejects(two, /rejected/);
  await tick();
  assert.equal(sent.length, 1);
  first.resolve({ stage_pack: { package_options: { ucf: false, stocks: 4 }, name: 'unrelated response field' } });
  await one;
  assert.deepEqual(pack.package_options, { ucf: false, stocks: 2 });
  assert.equal(pack.name, 'One');
  await tick();
  assert.equal(sent.length, 2);
  second.reject(new Error('rejected'));
  await rejected;
  assert.deepEqual(pack.package_options, { ucf: false, stocks: 4 });
  assert.equal(writes.pending('one'), false);
});

test('failed predecessors cannot roll back newer intent or poison the queue', async () => {
  const { pack, writes } = fixture();
  const first = deferred(), second = deferred();
  const one = writes.write(pack, 'name', { name: 'First' }, () => first.promise);
  const rejected = assert.rejects(one, /failed/);
  const two = writes.write(pack, 'name', { name: 'Second' }, () => second.promise);
  first.reject(new Error('failed'));
  await rejected;
  assert.equal(pack.name, 'Second');
  second.resolve({ stage_pack: { name: 'Second' } });
  await two;
  assert.equal(pack.name, 'Second');
  await assert.rejects(writes.write(pack, 'name', { name: 'Third' }, async () => { throw new Error('failed'); }));
  assert.equal(pack.name, 'Second');
});

test('different fields share manifest ordering and refreshed objects retain pending edits', async () => {
  const { pack, ctx, writes } = fixture();
  const first = deferred(), sent = [];
  const one = writes.write(pack, 'options', { package_options: { ucf: false, stocks: 4 } }, () => {
    sent.push('options'); return first.promise;
  });
  const two = writes.write(pack, 'composition', { selected_stage_slugs: ['a'], launch_stage_slug: 'a' }, async () => {
    sent.push('composition'); return { stage_pack: { selected_stage_slugs: [], launch_stage_slug: null } };
  });
  ctx.data.packs = [{ ...pack, package_options: { ucf: true, stocks: 4 }, selected_stage_slugs: ['a', 'b'] }];
  writes.restore();
  assert.equal(ctx.data.packs[0].package_options.ucf, false);
  assert.deepEqual(ctx.data.packs[0].selected_stage_slugs, ['a']);
  await tick();
  assert.deepEqual(sent, ['options']);
  first.resolve({});
  await Promise.all([one, two]);
  assert.deepEqual(sent, ['options', 'composition']);
  assert.deepEqual(ctx.data.packs[0].selected_stage_slugs, []);
  assert.equal(ctx.data.packs[0].launch_stage_slug, null);
  assert.equal(ctx.data.packs[0].build_stage_count, 0);
});

test('view replacement keeps writes ordered, detaches listeners, and locks structural actions', async () => {
  const { pack, ctx, writes } = fixture();
  const first = deferred(), started = [];
  let notifications = 0;
  const unsubscribe = writes.subscribe(() => notifications++);
  const one = writes.write(pack, 'name', { name: 'Renamed' }, () => first.promise);
  unsubscribe();
  const count = notifications;
  const replacement = packWrites(ctx);
  assert.equal(writes, replacement);
  const structural = replacement.run('one', async () => { started.push('delete'); });
  assert.equal(writes.locked('one'), true);
  const other = replacement.run('other', async () => { started.push('other'); });
  await other;
  assert.deepEqual(started, ['other']);
  first.resolve({});
  await Promise.all([one, structural]);
  assert.deepEqual(started, ['other', 'delete']);
  assert.equal(notifications, count);
  assert.equal(writes.pending(), false);
  assert.equal(writes.locked('one'), false);
});

test('deleting shared stages waits for every affected manifest and locks those packs together', async () => {
  const { pack, writes } = fixture();
  const other = { slug: 'other', name: 'Other' };
  const first = deferred(), second = deferred(), deletion = deferred(), started = [];
  const one = writes.write(pack, 'name', { name: 'Renamed' }, () => first.promise);
  const two = writes.write(other, 'name', { name: 'Other renamed' }, () => second.promise);
  const deleted = writes.run(['one', 'other'], () => { started.push('delete'); return deletion.promise; });
  assert.equal(writes.locked('one'), true);
  assert.equal(writes.locked('other'), true);
  first.resolve({});
  await one;
  assert.deepEqual(started, []);
  second.resolve({});
  await two;
  await tick();
  assert.deepEqual(started, ['delete']);
  deletion.resolve();
  await deleted;
  assert.equal(writes.pending(), false);
});

test('unsent edits guard page unload only until the final write settles', async () => {
  const events = new EventTarget();
  const originalAdd = Object.getOwnPropertyDescriptor(globalThis, 'addEventListener');
  const originalRemove = Object.getOwnPropertyDescriptor(globalThis, 'removeEventListener');
  let added = 0, removed = 0;
  globalThis.addEventListener = (...args) => { added++; events.addEventListener(...args); };
  globalThis.removeEventListener = (...args) => { removed++; events.removeEventListener(...args); };
  try {
    const { pack, writes } = fixture();
    const gate = deferred();
    const first = writes.write(pack, 'name', { name: 'First' }, () => gate.promise);
    const second = writes.write(pack, 'name', { name: 'Second' }, async () => { throw new Error('failed'); });
    const rejected = assert.rejects(second);
    assert.equal(events.dispatchEvent(new Event('beforeunload', { cancelable: true })), false);
    assert.equal(added, 1);
    gate.resolve({});
    await first;
    assert.equal(removed, 0);
    await rejected;
    assert.equal(removed, 1);
    assert.equal(events.dispatchEvent(new Event('beforeunload', { cancelable: true })), true);
  } finally {
    if (originalAdd) Object.defineProperty(globalThis, 'addEventListener', originalAdd);
    else delete globalThis.addEventListener;
    if (originalRemove) Object.defineProperty(globalThis, 'removeEventListener', originalRemove);
    else delete globalThis.removeEventListener;
  }
});

test('leaving for desktop Home drains all accepted writes, including edits queued during the wait', async () => {
  const { writes } = fixture();
  const first = deferred(), second = deferred();
  const saving = writes.run('one', () => first.promise);
  let home = false;
  const leaving = writes.settled().then(() => { home = true; });
  const later = writes.run('second', () => second.promise);
  first.resolve();
  await saving;
  assert.equal(home, false);
  second.resolve();
  await Promise.all([later, leaving]);
  assert.equal(home, true);
});
