// The prompt bar: cursor readout, context-sensitive key prompts (the web version of
// the in-game footer), and short refusal messages with a red bar.

import { h, replace, promptItem, fmtFixed, keycap } from "../dom.js";
import { pieceBaseSurfacePolicy } from "../stage-doc.js";

export function createPromptBar(el, { onHelp } = {}) {
  const coords = h("div.promptbar-coords.num");
  const center = h("div.promptbar-prompts");
  const right = h("div.promptbar-right");
  replace(
    el,
    coords,
    center,
    right,
  );
  replace(right, h("button.btn.btn-ghost.btn-sm", { type: "button", onClick: onHelp, "data-testid": "help-button" }, keycap("?"), "All controls"));
  let refusalTimer = 0;
  let lastItems = null;

  function renderItems(items) {
    replace(center, items.map((item) => promptItem(item.keys, item.label, { muted: item.muted })));
  }

  return {
    setCoords({ world, zoom }) {
      replace(
        coords,
        world ? h("span", null, h("span.faint", null, "X "), fmtFixed(world.x, 1), h("span.faint", null, "  Y "), fmtFixed(world.y, 1)) : h("span.faint", null, "X –  Y –"),
        h("span.faint", null, "  "),
        h("span", null, `${Math.round(zoom * 100)}%`),
      );
    },
    setPrompts(items) {
      lastItems = items;
      if (!el.dataset.refusal) renderItems(items);
    },
    refuse(message) {
      clearTimeout(refusalTimer);
      el.dataset.refusal = "true";
      replace(center, h("span.promptbar-refusal", { role: "alert", "data-testid": "refusal" }, message));
      refusalTimer = setTimeout(() => {
        delete el.dataset.refusal;
        if (lastItems) renderItems(lastItems);
      }, 3000);
    },
  };
}

export function promptsFor(ed) {
  const sel = ed.selection.length;
  const g = ed.gesture;
  if (g) {
    switch (g.kind) {
      case "move":
        return g.alt
          ? [{ keys: ["shift"], label: "Axis lock" }, { keys: ["mod"], label: "No snap" }, { keys: [], label: "Dragging a copy", muted: true }]
          : [{ keys: ["shift"], label: "Axis lock" }, { keys: ["mod"], label: "No snap" }];
      case "resize":
        return [{ keys: ["shift"], label: "Keep ratio" }, { keys: ["alt"], label: "From center" }];
      case "rotate":
        return [{ keys: ["shift"], label: "15° steps" }, { keys: ["alt"], label: "1° steps" }];
      case "marquee":
        return [{ keys: ["shift"], label: "Add to selection" }];
      case "motion-point":
        return [{ keys: [], label: "Move route point; piece stays in place", muted: true }];
      case "shape-point":
        return [{ keys: [], label: "Move shape point; folded cells are refused", muted: true }];
      case "bounds-resize":
        return [{ keys: ["alt"], label: "Symmetric" }];
      case "pan":
        return [{ keys: [], label: "Panning", muted: true }];
      default:
        return [];
    }
  }
  if (ed.draft) {
    return [
      { keys: ["click"], label: "Place" },
      { keys: ["shift", "click"], label: "Place and keep" },
      { keys: ["["], label: "Rotate" },
      { keys: ["up"], label: "Nudge" },
      { keys: ["esc"], label: "Back to library" },
    ];
  }
  if (ed.tool === "bounds") {
    return [
      { keys: ["drag"], label: ed.boundsTarget === "camera" ? "Camera bounds" : "Blast zone" },
      { keys: ["alt"], label: "Symmetric" },
      { keys: ["x"], label: "Reset" },
      { keys: ["esc"], label: "Done" },
    ];
  }
  if (ed.tool === "reshape") {
    const piece=sel===1 ? ed.doc.pieces.find(p=>p.id===ed.selection[0]) : null;
    const base=piece && pieceBaseSurfacePolicy(piece,ed.catalog);
    return sel===1 ? [{keys:["click"],label:base?"Add on top surface":"Add on nearest edge"},{keys:["drag"],label:"Move point"},{keys:["up"],label:"Nudge point"},{keys:["backspace"],label:"Delete point"},{keys:["mod","z"],label:"Undo"},{keys:["esc"],label:"Done"}] : [{keys:["click"],label:"Choose one piece to reshape"},{keys:["esc"],label:"Done"}];
  }
  if (ed.tool === "spawns") {
    return [
      { keys: ["drag"], label: "Move point" },
      { keys: ["up"], label: "Nudge" },
      { keys: ["x"], label: "Reset point" },
      { keys: ["esc"], label: "Done" },
    ];
  }
  if (ed.tool === "add") {
    return [
      { keys: ["click"], label: "Choose a piece" },
      { keys: ["esc"], label: "Close library" },
    ];
  }
  if (sel === 1 && ed.motionEditing === ed.selection[0]) {
    return [{ keys: ["drag"], label: "Move route point" }, { keys: ["esc"], label: "Done editing path" }];
  }
  if (sel) {
    return [
      { keys: ["drag"], label: "Move" },
      { keys: ["["], label: "Rotate" },
      { keys: ["mod", "d"], label: "Duplicate" },
      { keys: ["m"], label: "Mirror" },
      { keys: ["backspace"], label: "Delete" },
      { keys: ["esc"], label: "Deselect" },
    ];
  }
  if (ed.hover) {
    return [
      { keys: ["click"], label: "Select" },
      { keys: ["drag"], label: "Move" },
      { keys: ["shift", "click"], label: "Add to selection" },
    ];
  }
  return [
    { keys: ["click"], label: "Select" },
    { keys: ["drag"], label: "Box select" },
    { keys: ["a"], label: "Add piece" },
    { keys: ["space", "drag"], label: "Pan" },
    { keys: ["f"], label: "Fit" },
  ];
}
