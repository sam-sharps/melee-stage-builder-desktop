import test from "node:test";
import assert from "node:assert/strict";
import { restoreStage, suggestedName } from "../app/views/desktop.js";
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
