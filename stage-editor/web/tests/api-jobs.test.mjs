import test from "node:test";
import assert from "node:assert/strict";
import { getEventListeners } from "node:events";
import { api, ApiError, followJob } from "../app/api.js";

function mockFetch(t, fetch) {
  const original = globalThis.fetch;
  globalThis.fetch = fetch;
  t.after(() => { globalThis.fetch = original; });
}

test("aborting a job observer cancels its GET without reporting a network failure", async (t) => {
  const controller = new AbortController();
  const requests = [];
  mockFetch(t, (url, init) => new Promise((resolve, reject) => {
    requests.push({ url, ...init });
    init.signal.addEventListener("abort", () => reject(init.signal.reason), { once: true });
  }));
  let updates = 0;
  const followed = followJob("build / 1", () => { updates++; }, { signal: controller.signal });
  const rejected = assert.rejects(followed, { name: "AbortError" });
  controller.abort();
  await rejected;
  assert.equal(updates, 0);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].method, "GET");
  assert.equal(requests[0].url, "/api/jobs/build%20%2F%201?since=0");
  assert.equal(requests[0].signal, controller.signal);
  await assert.rejects(followJob("already-cancelled", null, { signal: controller.signal }), { name: "AbortError" });
  assert.equal(requests.length, 1);
});

test("an aborted observer ignores a transport that completes after cancellation", async (t) => {
  const controller = new AbortController();
  let finish;
  mockFetch(t, () => new Promise((resolve) => { finish = resolve; }));
  const updates = [];
  const followed = followJob("stale", (job) => updates.push(job), { signal: controller.signal });
  const rejected = assert.rejects(followed, { name: "AbortError" });
  controller.abort();
  finish(Response.json({ status: "done", lines: ["old completion"] }));
  await rejected;
  assert.deepEqual(updates, []);
});

test("aborting the polling delay settles promptly and removes its timer and listener", async (t) => {
  const controller = new AbortController();
  const timers = new Set();
  const originalSet = globalThis.setTimeout;
  const originalClear = globalThis.clearTimeout;
  globalThis.setTimeout = (callback, ms, ...args) => {
    const timer = originalSet(callback, ms, ...args);
    if (ms === 60000) timers.add(timer);
    return timer;
  };
  globalThis.clearTimeout = (timer) => { timers.delete(timer); originalClear(timer); };
  t.after(() => {
    for (const timer of timers) originalClear(timer);
    globalThis.setTimeout = originalSet;
    globalThis.clearTimeout = originalClear;
  });
  let requests = 0;
  mockFetch(t, async () => { requests++; return Response.json({ status: "running", lines: [] }); });
  const followed = followJob("waiting", null, { interval: 60000, signal: controller.signal });
  const rejected = assert.rejects(followed, { name: "AbortError" });
  await new Promise(setImmediate);
  assert.equal(timers.size, 1);
  assert.equal(getEventListeners(controller.signal, "abort").length, 1);
  controller.abort();
  await rejected;
  assert.equal(requests, 1);
  assert.equal(timers.size, 0);
  assert.equal(getEventListeners(controller.signal, "abort").length, 0);
});

test("normal polling advances its log cursor and real failures retain their meaning", async (t) => {
  const urls = [];
  const controller = new AbortController();
  mockFetch(t, async (url) => {
    urls.push(url);
    return Response.json(urls.length === 1
      ? { status: "running", next: 7, lines: ["compiling"] }
      : { status: "failed", error: "compiler failed", lines: ["error detail"] });
  });
  const updates = [];
  const final = await followJob("build", (job) => updates.push(job), { interval: 0, signal: controller.signal });
  assert.deepEqual(urls, ["/api/jobs/build?since=0", "/api/jobs/build?since=7"]);
  assert.equal(final.status, "failed");
  assert.equal(updates.length, 2);
  assert.equal(getEventListeners(controller.signal, "abort").length, 0);
  globalThis.fetch = async () => { throw new TypeError("connection lost"); };
  await assert.rejects(api.jobs.get("build"), (error) => error instanceof ApiError && error.message.includes("connection lost"));
});

test("only an embedded solo test carries the view that requested it", async () => {
  const { runBuildJob } = await import("../app/views/build.js");
  const requests = [];
  const ctx = {
    api: { jobs: { start: async payload => { requests.push(JSON.parse(JSON.stringify(payload))); return { id: "test" }; } } },
    desktopHome: () => {},
    desktopView: "417",
  };
  const panel = { follow: async () => ({ status: "done" }) };
  await runBuildJob(ctx, panel, { kind: "test-stage", stages: ["battlefield"] });
  await runBuildJob(ctx, panel, { kind: "build", stages: ["battlefield"] });
  await runBuildJob({ ...ctx, desktopHome: null }, panel, { kind: "test-stage", stages: ["battlefield"] });
  assert.equal(requests[0].desktop_view, "417");
  assert.ok(!("desktop_view" in requests[1]));
  assert.ok(!("desktop_view" in requests[2]));
});
