import test from "node:test";
import assert from "node:assert/strict";
import { restoreStage, sendQuestion, sentMessage, suggestedName, supportMessage } from "../app/views/desktop.js";
import { folderName, isSelection, selectionFromPack, selectionSize } from "../app/views/desktop-selection.js";

test("controller users get a fresh copy name even with case differences", () => {
  assert.equal(suggestedName("Battlefield", [{ name: "BATTLEFIELD 1" }, { name: "Battlefield 3" }]), "Battlefield 2");
});

test("restoring the editor selection preserves a matching search but clears an outdated name", () => {
  const state = { folder: "all", query: " fIeLD ", slug: "mine/old" };
  restoreStage(state, { name: "Battlefield 1", slug: "mine/01_battlefield" });
  assert.deepEqual(state, { folder: "all", query: " fIeLD ", slug: "mine/01_battlefield", target: "mine" });
  restoreStage(state, { name: "Three platforms", slug: "mine/01_battlefield" });
  assert.equal(state.query, "");
  assert.equal(state.slug, "mine/01_battlefield");
});

test("the returned document takes precedence over the initiating template or stale selection", () => {
  const state = { folder: "templates", query: "Battlefield", slug: "template:melee_battlefield" };
  restoreStage(state, { name: "My layout (recovered)", slug: "friday/recovered" });
  assert.deepEqual(state, { folder: "folder:friday", target: "friday", slug: "friday/recovered", query: "" });
  restoreStage(state, undefined);
  assert.equal(state.slug, "friday/recovered");
});

test("loading a saved pack respects its order and exclusions without editing its manifest", () => {
  const pack = {
    stage_order: ["one/a", "one/b", "two/c"],
    selected_stage_slugs: ["two/c", "one/a"],
    launch_stage_slug: "two/c",
    package_options: { external_stage_ids: ["cookie_land"], include_original_tournament_stages: false },
  };
  const selection = selectionFromPack(pack);
  assert.deepEqual(selection.stages, ["one/a", "two/c"]);
  assert.equal(selection.launch, "two/c");
  assert.equal(selectionSize(selection, {}).count, 3);
  selection.options.external_stage_ids.pop();
  selection.stages.shift();
  assert.deepEqual(pack.stage_order, ["one/a", "one/b", "two/c"]);
  assert.deepEqual(pack.package_options.external_stage_ids, ["cookie_land"]);
});

test("a saved selection cannot hide a folder that owns stages", () => {
  const pack = { managed: true, slug: "iso_selection_friday" };
  assert.equal(isSelection(pack, []), true);
  assert.equal(isSelection(pack, [{ slug: "iso_selection_friday/01_level" }]), false);
  assert.equal(isSelection({ managed: false, slug: pack.slug }, []), false);
  assert.equal(folderName({ slug: "sam_test", name: "Sam Test" }), "Starter stages");
  assert.equal(folderName({ slug: "sam_test", name: "Tournament" }), "Tournament");
});

test("beginning a new disc includes only explicitly chosen stages and accounts for hidden originals", () => {
  const selection = selectionFromPack(null);
  assert.deepEqual(selectionSize(selection, {}), { count: 0, over: 0 });
  selection.options.include_original_tournament_stages = true;
  selection.stages.push("mine/one", "mine/two");
  assert.deepEqual(selectionSize(selection, { package: { capacity: 13 } }), { count: 8, over: 1 });
});

test("sending says where to find the stage, and what is missing from it", () => {
  const whole = { name: "Levels", music_missing: [] }, quiet = { name: "Village", music_missing: ["1 AM", "Opening"] };
  assert.deepEqual(sentMessage([whole]),
    { title: "Levels is in Melee Unlocked", lines: ["Pick Custom stage on its stage select."] });
  const both = sentMessage([whole, { name: "Bent", error: "Too many surfaces." }, quiet]);
  assert.equal(both.title, "2 stages sent to Melee Unlocked");
  assert.equal(both.lines[1], "Music missing from Village: 1 AM, Opening.");
  assert.equal(both.lines[2], "Bent: Too many surfaces.");
  assert.deepEqual(sentMessage([{ name: "Bent", error: "No." }]), { title: "Not sent", lines: ["Bent: No."] });
});

test("a full stage folder is one line, however many stages did not fit", () => {
  const sent = { name: "Levels", music_missing: [] }, full = { full: true };
  assert.deepEqual(sentMessage([full]), { title: "Not sent", lines: ["Melee Unlocked holds 32 stages."] });
  assert.equal(sentMessage([sent, full]).lines[1], "Melee Unlocked holds 32 stages. 1 was not sent.");
  assert.equal(sentMessage([sent, full, full, full]).lines[1], "Melee Unlocked holds 32 stages. 3 were not sent.");
});

test("a send that needs something asks once and says what to send again with", async () => {
  const { ApiError } = await import("../app/api.js");
  const refused = (error, code) => new ApiError(error, { status: 409, payload: { error, error_code: code } });
  const add = sendQuestion(refused("Add stage support to Melee Unlocked?", "melee_unlocked_needs_patch"));
  assert.equal(add.title, "Add stage support to Melee Unlocked?");
  assert.match(add.text, /friend needs it too/);
  assert.deepEqual([add.confirm, add.options], ["Add", { patch: true }]);
  const update = sendQuestion(refused("Update stage support in Melee Unlocked?", "melee_unlocked_needs_patch"));
  assert.deepEqual([update.confirm, update.text], ["Update", ""]);
  assert.deepEqual(sendQuestion(refused("Melee Unlocked was not found", "melee_unlocked_not_found")).options, { choose: true });
  // Adding goes on once the game is closed.
  const open = sendQuestion(refused("Close Melee Unlocked first.", "melee_unlocked_is_open"), add.options);
  assert.deepEqual([open.title, open.confirm, open.options], ["Close Melee Unlocked first.", "Try again", { patch: true }]);
  assert.equal(sendQuestion(refused("Your Melee disc is not where it was.", null)), null);
});

test("on a Mac the game has to be opened from here", () => {
  const { lines } = sentMessage([{ name: "Levels", music_missing: [] }], true);
  assert.match(lines[0], /^Always open Melee Unlocked from here/);
});

test("whole numbers keep their zeros", async () => {
  const { fmt } = await import("../app/dom.js");
  assert.deepEqual([fmt(0, 0), fmt(10, 0), fmt(100, 0), fmt(10), fmt(1.25, 2), fmt(1.5, 2)], ["0", "10", "100", "10", "1.25", "1.5"]);
});

test("a request waits while the launcher checks a new pack", async () => {
  const { api } = await import("../app/api.js");
  const real = globalThis.fetch;
  let calls = 0;
  globalThis.fetch = async () => ++calls < 3
    ? new Response(JSON.stringify({ success: false, error: "Finish asset setup", error_code: "checking_assets" }), { status: 409 })
    : new Response(JSON.stringify({ success: true, status: "done" }));
  try { assert.equal((await api.jobs.get("job", 0)).status, "done"); }
  finally { globalThis.fetch = real; }
  assert.equal(calls, 3);
});

test("the stage support dialog says what is the matter and offers to fix it", () => {
  const on = { found: true, on: true, problem: "", opponents: true };
  assert.equal(supportMessage(on).retry, undefined);
  assert.match(supportMessage(on).lines[0], /work there/);
  assert.match(supportMessage({ ...on, on: false }).lines[0], /Turn it on/);
  assert.equal(supportMessage({ ...on, opponents: false }).retry, "Turn them on");
  assert.equal(supportMessage({ ...on, on: false, problem: "Close Melee Unlocked first." }).retry, "Try again");
  assert.equal(supportMessage({ ...on, on: false, problem: "This version is newer." }).retry, "");
  assert.match(supportMessage({ found: false }).lines[0], /not found/);
});
