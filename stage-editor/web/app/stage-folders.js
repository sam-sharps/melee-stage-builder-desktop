// Folder identities come from the shared catalog, never from saved file paths.
// A user's copy belongs to Custom even when its artwork came from another mod.
const DEFAULT_FOLDERS = [
  { id: "originals", name: "Original Neutrals" },
  { id: "custom", name: "Custom" },
  { id: "akaneia", name: "Akaneia" },
  { id: "beyond_melee", name: "Beyond Melee" },
  { id: "ace_build", name: "ACE Build" },
  { id: "project_rs", name: "Project RS" },
  { id: "terminal", name: "Terminal" },
];

export function stageFolders(capabilities = {}) {
  return Array.isArray(capabilities.stage_folders) ? capabilities.stage_folders : DEFAULT_FOLDERS;
}

export function groupStageFolders(entries, { capabilities = {}, defaultFolder = "custom" } = {}) {
  const registry = stageFolders(capabilities);
  const groups = new Map();
  for (const entry of entries) {
    const id = entry.folder_id || defaultFolder;
    if (!groups.has(id)) groups.set(id, {
      id,
      name: registry.find((folder) => folder.id === id)?.name || entry.folder_name || (id === "imported" ? "Other imports" : id),
      entries: [],
    });
    groups.get(id).entries.push(entry);
  }
  const rank = (id) => {
    const index = registry.findIndex((folder) => folder.id === id);
    return index < 0 ? registry.length : index;
  };
  return [...groups.values()].sort((a, b) => rank(a.id) - rank(b.id));
}

// Folder selection changes only its own members; unrelated options and their
// order survive both individual and whole-folder selection.
export function selectFolderStages(selected, stages, enabled) {
  const members = new Set(stages.map((stage) => stage.id));
  if (!enabled) return selected.filter((id) => !members.has(id));
  return [...new Set([...selected, ...members])];
}
