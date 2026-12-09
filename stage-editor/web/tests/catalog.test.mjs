import test from "node:test";
import assert from "node:assert/strict";
import { createCatalog, nearestTraction, stepTraction, TRACTION_LEVELS, PRIMITIVE_SOLID } from "../app/catalog.js";

const definitions = {
  primitive_solid: { ...PRIMITIVE_SOLID, addable: true, proof: "verified" },
  a_base: { id: "a_base", name: "Alpha Base", kind: "gameplay", addable: true, category: "base", common: true, reusable: true, source: { stage: "Alpha", stageId: "alpha" }, block: {} },
  a_plat: { id: "a_plat", name: "Alpha Platform", kind: "gameplay", addable: true, category: "platform", common: true, reusable: true, source: { stage: "Alpha", stageId: "alpha" }, block: {} },
  b_plat: { id: "b_plat", name: "Beta Platform", kind: "gameplay", addable: true, category: "platform", common: false, reusable: true, source: { stage: "Beta", stageId: "beta" }, block: {} },
  b_only: { id: "b_only", name: "Beta Floor", kind: "gameplay", addable: true, category: "surface", common: false, reusable: false, source: { stage: "Beta", stageId: "beta" }, block: {} },
  c_decor: { id: "c_decor", name: "Gamma Tree", kind: "decorative", addable: true, category: "decor", common: false, reusable: true, source: { stage: "Gamma", stageId: "gamma" }, block: {} },
};

test("common scope hides uncommon pieces, all scope shows them", () => {
  const catalog = createCatalog(definitions);
  const common = catalog.filter({ tab: "all", scope: "common" }).map((e) => e.id);
  assert.ok(common.includes("a_plat"));
  assert.ok(!common.includes("b_plat"));
  assert.ok(common.includes(PRIMITIVE_SOLID.id));
  const all = catalog.filter({ tab: "all", scope: "all" }).map((e) => e.id);
  assert.ok(all.includes("b_plat"));
  assert.ok(!all.includes("b_only"));
});

test("source-only pieces appear only on their host stage", () => {
  const catalog = createCatalog(definitions);
  const ids = catalog.filter({ tab: "all", scope: "all", hostStageId: "beta" }).map((e) => e.id);
  assert.ok(ids.includes("b_only"));
});

test("category tabs, search and favorites filter", () => {
  const catalog = createCatalog(definitions);
  assert.deepEqual(catalog.filter({ tab: "base", scope: "all" }).map((e) => e.id), ["a_base"]);
  assert.deepEqual(catalog.filter({ tab: "decor", scope: "all" }).map((e) => e.id), ["c_decor"]);
  assert.deepEqual(catalog.filter({ tab: "all", scope: "common", query: "beta plat" }).map((e) => e.id), ["b_plat"]);
  assert.equal(catalog.filter({ tab: "favorites", scope: "all" }).length, 0);
  catalog.toggleFavorite("b_plat");
  assert.deepEqual(catalog.filter({ tab: "favorites", scope: "common" }).map((e) => e.id), ["b_plat"]);
  catalog.touchRecent("c_decor");
  assert.deepEqual(catalog.filter({ tab: "recent", scope: "all" }).map((e) => e.id), ["c_decor"]);
});

test("traction snaps to the twelve levels", () => {
  assert.equal(TRACTION_LEVELS.length, 12);
  assert.equal(nearestTraction(1.1), 1.15);
  assert.equal(nearestTraction(0.04), 0.05);
  assert.equal(stepTraction(1.0, 1), 1.15);
  assert.equal(stepTraction(1.75, 1), 1.75);
  assert.equal(stepTraction(0.05, -1), 0.05);
});


test("unreviewed definitions remain readable but cannot reenter Add via search, host, favorites or recents", () => {
  const catalog = createCatalog({ ...definitions, unreviewed: { ...definitions.b_only, id: "unreviewed", name: "Bad piece", addable: false } });
  catalog.toggleFavorite("unreviewed");
  catalog.touchRecent("unreviewed");
  assert.ok(catalog.definition("unreviewed"));
  for (const tab of ["all", "favorites", "recent"]) {
    for (const scope of ["common", "all"]) {
      assert.ok(!catalog.filter({ tab, scope, query: "bad", hostStageId: "beta" }).some((entry) => entry.id === "unreviewed"));
    }
  }
});


test("missing server approval never creates an addable fallback primitive", () => {
  const catalog = createCatalog({});
  assert.ok(catalog.definition("primitive_solid"));
  assert.equal(catalog.filter({ scope: "all" }).length, 0);
});
