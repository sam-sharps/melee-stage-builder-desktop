import test from "node:test";
import assert from "node:assert/strict";
import { assignSlots, capacity, ORIGINAL_TILES, PACKAGE_ENTRY_COUNT } from "../app/slots.js";
import { buildOptionsFromPack, launchOptionsFromPack } from "../app/views/build.js";

test("physical capacity reserves originals and hidden templates separately from visible tiles", () => {
  assert.equal(capacity().available, PACKAGE_ENTRY_COUNT);
  assert.equal(capacity({ includeOriginals: true }).available, 75);
  assert.equal(capacity({ includeOriginals: true, exactCount: 22 }).available, 53);
  assert.equal(capacity({ includeOriginals: true, exactCount: 22, capabilities: {
    package: { capacity: 60, hidden_template_count: 7 }, original_tournament_stages: { count: 6 },
  } }).available, 25);
});

test("folder pages retain logical identities while separating original, custom, and imported tiles", () => {
  const customStages = [{ slug: "mine", name: "My Battlefield", folder_id: "project_rs" }];
  const exactStages = [
    { id: "cookie", name: "Cookie Land", folder_id: "project_rs" },
    { id: "hyrule", name: "Hyrule", folder_id: "akaneia" },
  ];
  const layout = assignSlots({ customStages, exactStages, includeOriginals: true });
  assert.deepEqual(layout.folders.map((folder) => folder.id), ["originals", "custom", "akaneia", "project_rs"]);
  assert.ok(layout.pages.every((page) => page.length === 24));
  assert.deepEqual(layout.pages[0].slice(0, 6).map((entry) => entry.id), ORIGINAL_TILES.map((entry) => entry.id));
  assert.deepEqual(layout.assignments.get("mine"), { page: 1, tile: 0, logicalIndex: 6 });
  assert.deepEqual(layout.assignments.get("cookie"), { page: 3, tile: 0, logicalIndex: 7 });
  assert.deepEqual(layout.assignments.get("hyrule"), { page: 2, tile: 0, logicalIndex: 8 });
  assert.equal(layout.overflow.length, 0);
});

test("protected imports stay in their source folder and still reserve editable backing", () => {
  const exactStages = [{ id: "akaneia_hyrule_castle_64", name: "Hyrule Castle 64", folder_id: "akaneia" }];
  assert.equal(capacity({ includeOriginals: true, exactCount: 1, exactStageIds: exactStages.map((stage) => stage.id) }).available, 73);
  assert.equal(capacity({ exactCount: 1, exactStageIds: exactStages.map((stage) => stage.id) }).available, 85);
  const layout = assignSlots({ customStages: [{ slug: "s0", name: "Custom" }], exactStages, includeOriginals: true });
  assert.deepEqual(layout.folders.map((folder) => folder.id), ["originals", "custom", "akaneia"]);
  assert.equal(layout.folders[0].entries.length, 6);
  assert.equal(layout.folders[2].entries[0].key, "akaneia_hyrule_castle_64");
  assert.equal(layout.folders[2].entries[0].kind, "original");
  assert.equal(layout.assignments.get("akaneia_hyrule_castle_64").logicalIndex, 2);
});

test("folder overflow creates more pages of that folder without mixing another source", () => {
  const exactStages = Array.from({ length: 25 }, (_, i) => ({ id: `rs${i}`, name: `RS ${i}`, folder_id: "project_rs" }));
  const layout = assignSlots({ exactStages });
  assert.deepEqual(layout.pageFolders.map((folder) => [folder.id, folder.page]), [["custom", 0], ["project_rs", 0], ["project_rs", 1]]);
  assert.ok(layout.pages[0].every((tile) => tile.kind === "empty"));
  assert.equal(layout.pages[2][0].key, "rs24");
  assert.deepEqual(layout.assignments.get("rs24"), { page: 2, tile: 0, logicalIndex: 24 });
});

test("preview never allocates hidden templates and flags physical package overflow", () => {
  const customStages = Array.from({ length: 90 }, (_, i) => ({ slug: `s${i}`, name: `S${i}` }));
  const layout = assignSlots({ customStages, includeOriginals: true });
  assert.equal(layout.overflow.length, 15);
  assert.equal(layout.pages.length, 5);
  assert.equal(layout.assignments.size, 75);
  assert.equal(layout.pages.flat().filter((entry) => entry.kind === "original").length, 6);
  assert.equal(assignSlots({ customStages }).overflow.length, 3);
  assert.equal(assignSlots().folders[0].id, "custom");
});

test("build defaults retain trophies and launch sound stays a separate preference", () => {
  assert.equal(buildOptionsFromPack().unlock_all_trophies, true);
  assert.equal(buildOptionsFromPack().include_original_tournament_stages, true);
  assert.deepEqual(launchOptionsFromPack(), { play_with_sound: false });
  assert.deepEqual(launchOptionsFromPack({ play_with_sound: true }), { play_with_sound: true });
  assert.deepEqual(launchOptionsFromPack({ play_with_sound: false }, { desktop_launch: { preserves_profile: true } }), {});
  assert.equal("play_with_sound" in buildOptionsFromPack({ play_with_sound: true }), false);
});

test("skins reserve physical assets only when their parent is installed", () => {
  const capabilities = { package: { stage_skins: [
    { id: "battlefield_skin", parent: "battlefield" },
    { id: "another_battlefield_skin", parent: "battlefield" },
    { id: "import_skin", parent: "import_parent" },
  ] } };
  assert.equal(capacity({ capabilities }).skins, 0);
  assert.equal(capacity({ capabilities }).available, 87);
  const originals = capacity({ capabilities, includeOriginals: true });
  assert.equal(originals.skins, 2);
  assert.equal(originals.hidden, 8);
  assert.equal(originals.available, 73);
  const allParents = capacity({ capabilities, includeOriginals: true,
    exactCount: 1, exactStageIds: ["import_parent", "import_parent"] });
  assert.equal(allParents.skins, 3);
  assert.equal(allParents.hidden, 9);
  assert.equal(allParents.available, 71);
});

test("skin assets consume capacity without creating tiles or extra pages", () => {
  const capabilities = { package: { stage_skins: [
    { id: "battlefield_skin", parent: "battlefield" },
  ] } };
  const customStages = Array.from({ length: 75 }, (_, i) => ({ slug: `skin-test-${i}`, name: `Custom ${i}` }));
  const boundary = assignSlots({ customStages: customStages.slice(0, 18), includeOriginals: true, capabilities });
  assert.equal(boundary.pages.length, 2);
  assert.equal(boundary.pages.flat().filter((entry) => entry.kind !== "empty").length, 24);
  assert.equal(boundary.pages[0][0].id, "battlefield");
  assert.ok(!boundary.pages.flat().some((entry) => entry.id === "battlefield_skin" || entry.key === "battlefield_skin"));
  const full = assignSlots({ customStages, includeOriginals: true, capabilities });
  assert.equal(full.assignments.size, 74);
  assert.equal(full.overflow.length, 1);
  assert.equal(full.overflow[0].key, "skin-test-74");
});

test("an imported parent skin does not duplicate its parent in the preview", () => {
  const capabilities = { package: { stage_skins: [{ id: "variant", parent: "parent" }] } };
  const exactStages = [{ id: "parent", name: "Source stage" }];
  const layout = assignSlots({ exactStages, capabilities });
  assert.equal(layout.assignments.size, 1);
  assert.equal(layout.pages.length, 2);
  assert.equal(layout.pages[1][0].key, "parent");
  assert.ok(layout.pages[1].slice(1).every((entry) => entry.kind === "empty"));
  assert.equal(capacity({ exactCount: 1, exactStageIds: ["parent"], capabilities }).available, 85);
});

test("automatically installed skins reserve their own editable backing exactly once", () => {
  const capabilities = { package: {
    stage_skins: [{ id: "terminal_battlefield", parent: "battlefield" }],
    external_hidden_template_ids: ["terminal_battlefield", "terminal_gerudo_valley", "terminal_vaporwave"],
  } };
  const selection = { includeOriginals: true, exactCount: 2,
    exactStageIds: ["terminal_gerudo_valley", "terminal_vaporwave"], capabilities };
  assert.equal(capacity(selection).available, 69);
  assert.equal(capacity(selection).hidden, 10);
  assert.equal(capacity({ ...selection, exactCount: 3,
    exactStageIds: [...selection.exactStageIds, "terminal_battlefield"] }).available, 69);
  const layout = assignSlots({ ...selection, exactStages: selection.exactStageIds.map((id) => ({ id, name: id })) });
  assert.equal(layout.pages.flat().filter((tile) => tile.kind !== "empty").length, 8);
  assert.equal(layout.assignments.has("terminal_battlefield"), false);
});
