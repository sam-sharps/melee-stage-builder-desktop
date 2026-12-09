// The help overlay: the same pages as the in-game help (BUILD, PLACEMENT, LIBRARY,
// BOUNDS, PLAYER SPAWNS, CAMERA) translated to keyboard and mouse, plus PACKS.

import { h, replace, keycap, icon } from "../dom.js";

export const HELP_PAGES = [
  {
    id: "build",
    label: "Build",
    entries: [
      [["click"], "Select"],
      [["drag"], "Move"],
      [["shift", "click"], "Add to selection"],
      [["drag"], "Box select on empty space"],
      [["a"], "Add piece"],
      [["corner"], "Resize, opposite corner pinned"],
      [["shift", "corner"], "Keep ratio"],
      [["alt", "corner"], "Resize from center"],
      [["handle"], "Rotate with the top handle"],
      [["["], "Rotate left 1°"],
      [["]"], "Rotate right 1°"],
      [["shift", "["], "Rotate 15°"],
      [["l"], "Level"],
      [["up"], "Nudge 1"],
      [["shift", "up"], "Nudge 5"],
      [["inspector"], "Preserve shape and thickness, or choose Stretch"],
      [["alt", "up"], "Nudge 0.25"],
      [["mod", "d"], "Duplicate"],
      [["alt", "drag"], "Drag a copy"],
      [["m"], "Mirror copy about the base"],
      [["h"], "Hide / show"],
      [["backspace"], "Delete"],
      [["mod", "z"], "Undo"],
      [["shift", "mod", "z"], "Redo"],
      [["mod", "a"], "Select all"],
      [["esc"], "Deselect"],
      [["mod", "s"], "Save"],
      [["mod", "enter"], "Test Stage"],
    ],
    footer: ["Hold ⌘ while dragging to suspend snapping.", "Tap Z in the game to open contextual controls."],
  },
  {
    id: "reshape",
    label: "Reshape",
    entries: [
      [["r"], "Reshape tool"],
      [["click"], "Choose one piece, then add a point on its nearest edge"],
      [["drag"], "Move a control point"],
      [["up"], "Nudge the selected point"],
      [["shift", "up"], "Nudge 5"],
      [["backspace"], "Delete the selected added point"],
      [["mod", "z"], "Undo a point edit or insertion"],
      [["inspector"], "Reset the whole shape"],
      [["esc"], "Done reshaping"],
    ],
    footer: ["Bases expose only the top surface. Their ledges and underside stay protected in both modes; slopes that would turn the top into a wall are refused. Reset Shape restores a base's original outline and automatic surface types.", "Other outline points stay fixed in both modes. Preserve keeps thin platforms' thickness; Stretch moves only the selected point. Switching modes leaves existing shapes unchanged.", "The preview shows where a new point snaps to the outline. Preserve deletes a thin platform's whole bend, or associated hidden supports that block deletion. Other points stay in place; original corners are required.", "Artwork and collision reshape together. Up to 64 points; folds are refused. Movement routes stay independent."],
  },
  {
    id: "placement",
    label: "Placement",
    entries: [
      [["move"], "Position the draft"],
      [["click"], "Place"],
      [["shift", "click"], "Place and keep drafting"],
      [["["], "Rotate 1°"],
      [["shift", "["], "Rotate 15°"],
      [["up"], "Nudge"],
      [["inspector"], "Set the surface before placing"],
      [["esc"], "Back to the library"],
    ],
    footer: ["A draft is not part of the stage until it is placed."],
  },
  {
    id: "library",
    label: "Library",
    entries: [
      [["a"], "Open the library"],
      [["type"], "Search"],
      [["tabs"], "Category"],
      [["common"], "Common pieces / all pieces"],
      [["star"], "Favorite"],
      [["enter"], "Start a draft"],
      [["esc"], "Close"],
    ],
    footer: ["Favorites and recents are remembered in this browser."],
  },
  {
    id: "bounds",
    label: "Bounds",
    entries: [
      [["b"], "Bounds tool"],
      [["corner"], "Resize the blast zone or camera"],
      [["edge"], "Move one edge"],
      [["drag"], "Move the whole rectangle"],
      [["x"], "Reset to the template"],
      [["mod", "z"], "Undo"],
      [["esc"], "Back to build"],
    ],
    footer: ["The camera must stay inside the blast zone.", "Blast zones are at least 25 × 25."],
  },
  {
    id: "spawns",
    label: "Player spawns",
    entries: [
      [["p"], "Spawns tool"],
      [["drag"], "Move a spawn (P1–P4)"],
      [["drag"], "Move a respawn (R1–R4)"],
      [["up"], "Nudge the selected point"],
      [["x"], "Reset the point to the template"],
      [["mod", "z"], "Undo"],
      [["esc"], "Back to build"],
    ],
    footer: ["Spawn edits take effect at the next fresh match.", "Respawn edits apply after the next KO."],
  },
  {
    id: "camera",
    label: "Camera",
    entries: [
      [["wheel"], "Pan"],
      [["mod", "wheel"], "Zoom at the pointer"],
      [["space", "drag"], "Pan"],
      [["f"], "Fit the stage"],
      [["shift", "f"], "Fit the selection"],
      [["0"], "100%"],
      [["g"], "Grid"],
      [["1"], "Collision marks"],
      [["2"], "Spawns"],
      [["3"], "Bounds"],
    ],
    footer: ["Pinch on a trackpad also zooms."],
  },
  {
    id: "packs",
    label: "Packs",
    entries: [
      [["drag"], "Reorder stages"],
      [["toggle"], "In build: include in the ISO"],
      [["star"], "Launch first"],
      [["dblclick"], "Open in the editor"],
      [["build"], "Build ISO"],
      [["play"], "Build & launch in Dolphin"],
    ],
    footer: ["The stage select preview shows where each stage lands in the game.", "Your packs are shown by default. Show development library reveals test packs and imported reference stages."],
  },
];

let overlay = null;

export function closeHelp() {
  if (!overlay) return;
  overlay.close();
  overlay.remove();
  overlay = null;
  document.removeEventListener("keydown", onKey, true);
}

function onKey(event) {
  if (event.key === "Escape" || event.key === "?") {
    event.preventDefault();
    event.stopPropagation();
    closeHelp();
  }
}

export function openHelp(pageId = "build", native = Boolean(window.StageBuilder?.ctx?.data?.player_setup)) {
  closeHelp();
  let current = HELP_PAGES.find((page) => page.id === pageId) ? pageId : "build";
  const content = h("div.help-content");
  const tabs = h("div.help-tabs", { role: "tablist" });
  function render() {
    const page = HELP_PAGES.find((item) => item.id === current);
    const entries = native && page.id === "packs" ? [
      [["drag"], "Reorder stages in the pack"],
      [["included"], "Include or exclude a stage"],
      [["star"], "Choose the first stage"],
      [["dblclick"], "Open a stage in the editor"],
      [["use for play"], "Set the active pack for local play and netplay"],
      [["export"], "Save a console ISO"],
    ] : page.entries;
    replace(
      tabs,
      HELP_PAGES.map((item) =>
        h(
          "button.help-tab",
          {
            type: "button",
            role: "tab",
            "aria-selected": item.id === current ? "true" : "false",
            onClick: () => {
              current = item.id;
              render();
            },
          },
          item.label,
        ),
      ),
    );
    replace(
      content,
      h(
        "div.help-grid",
        null,
        entries.map(([keys, label]) =>
          h(
            "div.help-entry",
            null,
            h("div.help-keys", null, keys.map((key) => keycap(key, key === "a" || key === "enter" || key === "click" ? "green" : key === "esc" || key === "backspace" ? "red" : key === "mod" || key === "shift" || key === "alt" ? "purple" : ""))),
            h("div.help-label", null, label),
          ),
        ),
      ),
      page.footer?.length ? h("div.help-footer", null, page.footer.map((line) => h("p", null, line))) : null,
    );
  }
  overlay = h(
    "dialog.help-overlay",
    { "aria-label": "All controls", "data-testid": "help-overlay" },
    h(
      "div.help-head",
      null,
      h("h1.title", null, "Controls"),
      h("button.btn", { type: "button", onClick: closeHelp }, keycap("esc", "red"), "Close"),
    ),
    tabs,
    content,
  );
  document.body.appendChild(overlay);
  document.addEventListener("keydown", onKey, true);
  render();
  overlay.showModal();
  return overlay;
}

export function isHelpOpen() {
  return Boolean(overlay);
}
