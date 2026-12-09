// Physical package capacity and the fresh card's logical stage-select layout are
// separate: hidden copy templates consume package space but never a visible tile.
import { groupStageFolders } from "./stage-folders.js";

export const TOTAL_SSS_SLOTS = 24;
export const GRID_COLUMNS = 6;
export const MAX_CATALOG_ENTRIES = 128;
export const PACKAGE_ENTRY_COUNT = 87;
export const HIDDEN_TEMPLATE_COUNT = 6;
export const EXTERNAL_HIDDEN_TEMPLATE_IDS = ["akaneia_hyrule_castle_64"];

export const ORIGINAL_TILES = [
  { name: "Battlefield", id: "battlefield", editable_copy: true },
  { name: "Dream Land", id: "dream_land", editable_copy: true },
  { name: "Yoshi's Story", id: "yoshis_story", editable_copy: true },
  { name: "Fountain of Dreams", id: "fountain_of_dreams", editable_copy: true },
  { name: "Final Destination", id: "final_destination", editable_copy: true },
  { name: "Pokemon Stadium", id: "pokemon_stadium" },
];

export function capacity({ includeOriginals = false, exactCount = 0, exactStageIds = [], capabilities = {} } = {}) {
  const total = capabilities.package?.capacity ?? PACKAGE_ENTRY_COUNT;
  const originals = includeOriginals ? (capabilities.original_tournament_stages?.count ?? ORIGINAL_TILES.length) : 0;
  const externalTemplates = new Set(capabilities.package?.external_hidden_template_ids ?? EXTERNAL_HIDDEN_TEMPLATE_IDS);
  const parents = new Set([...exactStageIds, ...(includeOriginals ? ORIGINAL_TILES.map((stage) => stage.id) : [])]);
  const installedSkins = (capabilities.package?.stage_skins ?? []).filter((skin) => parents.has(skin.parent));
  const installedIds = new Set([...exactStageIds, ...installedSkins.map((skin) => skin.id)]);
  const externalHidden = [...installedIds].filter((id) => externalTemplates.has(id)).length;
  const skins = installedSkins.filter((skin) => !exactStageIds.includes(skin.id)).length;
  const hidden = (includeOriginals ? (capabilities.package?.hidden_template_count ?? HIDDEN_TEMPLATE_COUNT) : 0) + externalHidden + skins;
  const reserved = originals + hidden;
  return { total, reserved, hidden, skins, exact: exactCount, available: Math.max(0, total - reserved - exactCount) };
}

// Defaults only: a player's saved order and copies take precedence in the game.
export function assignSlots({ customStages = [], exactStages = [], includeOriginals = false, capabilities = {} } = {}) {
  const cap = capacity({ includeOriginals, capabilities, exactStageIds: exactStages.map((stage) => stage.id) });
  const slotsPerPage = capabilities.stage_select?.slots_per_page ?? TOTAL_SSS_SLOTS;
  const maxEntries = capabilities.stage_select?.max_entries ?? MAX_CATALOG_ENTRIES;
  const externalTemplates = new Set(capabilities.package?.external_hidden_template_ids ?? EXTERNAL_HIDDEN_TEMPLATE_IDS);
  const originals = includeOriginals ? ORIGINAL_TILES.map((stage) => ({ kind: "original", label: stage.name, id: stage.id, folder_id: "originals", editable_copy: Boolean(stage.editable_copy) })) : [];
  const queue = [
    ...customStages.map((stage) => ({ kind: "custom", key: stage.slug, label: stage.name, folder_id: "custom" })),
    ...exactStages.map((stage) => ({ kind: "exact", key: stage.id, label: stage.name, folder_id: stage.folder_id || "imported", folder_name: stage.folder_name, editable_copy: externalTemplates.has(stage.id) })),
  ];
  const acceptedCount = Math.min(cap.available, maxEntries - originals.length);
  const accepted = queue.slice(0, acceptedCount);
  const isProtectedImport = (item) => item.kind === "exact" && externalTemplates.has(item.key);
  // Native catalog defaults put every protected original first, sorted by its
  // package entry. The first five dynamic entries interleave the six retail
  // entries; later dynamic entries all follow the last retail entry.
  const protectedOriginals = originals.map((item, index) => ({ item, order: index * 2 }));
  accepted.forEach((item, index) => {
    if (isProtectedImport(item)) protectedOriginals.push({
      item: { ...item, kind: "original" }, order: includeOriginals ? index * 2 + 1 : index,
    });
  });
  protectedOriginals.sort((a, b) => a.order - b.order);
  const visible = [...protectedOriginals.map(({ item }) => item), ...accepted.filter((item) => !isProtectedImport(item))];
  const groups = visible.map((item, logicalIndex) => ({ ...item, logicalIndex }));
  // The in-game Custom tab remains available for newly saved stage copies.
  const folders = groupStageFolders([...groups, { folder_id: "custom", placeholder: true }], { capabilities });
  const pages = [];
  const pageFolders = [];
  const assignments = new Map();
  for (const folder of folders) {
    folder.entries = folder.entries.filter((entry) => !entry.placeholder);
    folder.pages = [];
    for (let offset = 0; offset < Math.max(1, folder.entries.length); offset += slotsPerPage) {
      const page = pages.length;
      const tiles = Array.from({ length: slotsPerPage }, (_, tile) => ({ tile, kind: "empty", label: "" }));
      folder.entries.slice(offset, offset + slotsPerPage).forEach((item, tile) => {
        tiles[tile] = { ...item, tile };
        if (item.key) assignments.set(item.key, { page, tile, logicalIndex: item.logicalIndex });
      });
      pages.push(tiles);
      pageFolders.push({ id: folder.id, name: folder.name, page: folder.pages.length });
      folder.pages.push(page);
    }
  }
  return { pages, pageFolders, folders, assignments, overflow: queue.slice(acceptedCount) };
}
