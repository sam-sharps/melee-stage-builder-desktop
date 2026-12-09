import test from "node:test";
import assert from "node:assert/strict";
import { groupStageFolders, selectFolderStages } from "../app/stage-folders.js";
import { externalStageList } from "../app/views/build.js";

test("folders follow the shared registry, not source strings or file names", () => {
  const capabilities = { stage_folders: [{ id: "custom", name: "Custom" }, { id: "project_rs", name: "Project RS" }] };
  const entries = [
    { id: "kongo", project: "Beyond Melee", folder_id: "project_rs", folder_name: "stale label" },
    { id: "copy", slug: "project_rs/my_copy" },
    { id: "future", folder_id: "new_mod", folder_name: "Future Mod" },
    { id: "cookie", folder_id: "project_rs" },
  ];
  const folders = groupStageFolders(entries, { capabilities });
  assert.deepEqual(folders.map(({ id, name }) => ({ id, name })), [
    { id: "custom", name: "Custom" }, { id: "project_rs", name: "Project RS" }, { id: "new_mod", name: "Future Mod" },
  ]);
  assert.deepEqual(folders[1].entries.map(({ id }) => id), ["kongo", "cookie"]);
  assert.equal(entries[0].folder_name, "stale label");
});

test("bulk folder selection preserves unrelated selections and never duplicates a stage", () => {
  const stages = [{ id: "cookie" }, { id: "kongo" }];
  const selected = ["hyrule", "kongo", "gerudo"];
  assert.deepEqual(selectFolderStages(selected, stages, true), ["hyrule", "kongo", "gerudo", "cookie"]);
  assert.deepEqual(selectFolderStages(selected, stages, false), ["hyrule", "gerudo"]);
  assert.deepEqual(selected, ["hyrule", "kongo", "gerudo"]);
});

test("external list retains explicit folder identity independently of provenance", () => {
  const list = externalStageList({ external_stages: { stages: [{
    id: "cookie", name: "Cookie Land", project: "project//RS 1.0", folder_id: "project_rs", folder_name: "Project RS",
  }] } });
  assert.deepEqual(list, [{ id: "cookie", name: "Cookie Land", project: "project//RS 1.0", folder_id: "project_rs", folder_name: "Project RS", editable_copy: false }]);
});

test("copy labels follow native duplication support rather than browser templates", () => {
  const list = externalStageList({
    package: { external_hidden_template_ids: ["hyrule"] },
    external_stages: [{ id: "hyrule" }, { id: "cookie", template_available: true }],
  });
  assert.equal(list[0].editable_copy, true);
  assert.equal(list[1].editable_copy, false);
});
