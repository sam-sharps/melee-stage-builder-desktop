// The editor: one stage open on a canvas with the library drawer, the inspector, the
// tool strip, and the prompt bar. This module owns editor state, commands, keyboard
// shortcuts, save/validate/play, and the in-game edits sheet.

import { h, replace, icon, iconButton, keycap, dataUrlFromFile, slugify, plural } from "../dom.js";
import { createHistory } from "../store.js";
import {
  fromSaved,
  toSaved,
  checkDocument,
  createPieceFromDefinition,
  pieceDefinition,
  pieceName,
  pieceIsBase,
  pieceIsActor,
  pieceHasFloor,
  activeBaseFor,
  fitBounds,
  selectionBounds,
  nextPieceId,
  MAX_PIECES,
  pieceShapeBounds,
  shapePointToWorld,
  shapeWorldToPoint,
  pieceDeformedBounds,
  pieceShapeVisibleControls,
  preparePieceShapeMove,
  movePreparedPieceShape,
  deletePieceShapePoint,
} from "../stage-doc.js";
import { initialShape, cloneShape } from "../shape.js";
import { cloneCollisionKinds } from "../collision-kinds.js";
import { fitCamera, obbBounds, unionBounds, normalizeDeg, round, boundsCenter, boundsOfPoints } from "../geometry.js";
import { createGeometryCache } from "../canvas/geometry-cache.js";
import { createRenderer } from "../canvas/renderer.js";
import { attachGestures } from "../canvas/gestures.js";
import { createPromptBar, promptsFor } from "../ui/prompts.js";
import { toast, toastError } from "../ui/toast.js";
import { openMenu } from "../ui/menu.js";
import { openDialog, confirmDialog, promptDialog, hasOpenDialog, closeTopDialog } from "../ui/dialog.js";
import { openHelp, isHelpOpen, closeHelp } from "./help.js";
import { createLibrary } from "./library.js";
import { createInspector } from "./inspector.js";
import { refreshStagePhotos } from "../thumbnail.js";
import { createJobPanel, runBuildJob, buildOptionsFromPack, launchOptionsFromPack } from "./build.js";

const TOOLS = [
  { id: "select", label: "Select", key: "v" },
  { id: "reshape", label: "Reshape", key: "r" },
  { id: "add", label: "Add", key: "a" },
  { id: "bounds", label: "Bounds", key: "b" },
  { id: "spawns", label: "Spawns", key: "p" },
];

export async function mountEditor(mount, ctx, route, { signal } = {}) {
  const slug = route.slug;
  const entry = (ctx.data.stages || []).find((stage) => stage.slug === slug);
  if (!entry) throw new Error(`There is no saved stage called "${slug}".`);
  const loaded = await ctx.api.stage(slug, { signal });
  signal?.throwIfAborted();
  let destroyed = false;
  let shapeNudge = null;
  const catalog = ctx.catalog;
  const history = createHistory();
  const baseline = fromSaved(loaded.stage, { definitions: catalog.definitions });
  history.reset(baseline);

  // ---- DOM ----
  const compactEditor = window.matchMedia("(max-width: 980px)");
  const nameInput = h("input.input.input-title", { type: "text", value: baseline.name, "aria-label": "Stage name", "data-testid": "stage-name" });
  const unsaved = h("span.unsaved-dot.hidden", { "data-testid": "unsaved" }, h("span.dot"), "Unsaved");
  const toolStrip = h("div.seg.tool-strip", { role: "toolbar", "aria-label": "Tools" });
  const undoBtn = iconButton("undo", { title: "Undo (⌘Z)", onClick: () => undo() });
  const redoBtn = iconButton("redo", { title: "Redo (⇧⌘Z)", onClick: () => redo() });
  const runtimeChip = h("button.btn.btn-ghost.btn-sm.hidden", { type: "button", "data-testid": "runtime-chip", onClick: () => openRuntimeEdits() });
  const validateBtn = h("button.btn", { type: "button", "data-testid": "validate", onClick: () => validate() }, icon("check"), "Validate");
  const saveBtn = h("button.btn", { type: "button", "data-testid": "save", onClick: () => save() }, "Save");
  const playBtn = h("button.btn.btn-primary", { type: "button", "data-testid": "play", onClick: () => play() }, icon("play"), "Test stage");
  const moreBtn = iconButton("more", { title: "Stage actions", onClick: (event) => openStageMenu(event.currentTarget) });
  const viewBtn = h("button.btn.btn-ghost", { type: "button", "data-testid": "view-menu", onClick: (event) => openViewMenu(event.currentTarget) }, icon("eye"), "View");
  const packName = packFor()?.name || entry.folder || "Stages";
  const topbar = h(
    "header.topbar.editor-topbar",
    null,
    h(
      "div.topbar-group.editor-identity",
      null,
      h("a.btn.btn-ghost", { href: packFor() ? `#/packs/${encodeURIComponent(packFor().slug)}` : "#/packs", "data-testid": "back" }, icon("back"), "Packs"),
      h("div.crumbs", null, h("span.truncate", null, packName), h("span.crumbs-sep", null, "/")),
      nameInput,
      unsaved,
    ),
    h("div.topbar-group.topbar-group-grow.topbar-group-center.editor-tools", null, toolStrip, h("span.topbar-sep"), undoBtn, redoBtn),
    h("div.topbar-group.editor-actions", null, runtimeChip, viewBtn, validateBtn, saveBtn, playBtn, moreBtn),
  );
  const drawer = h("aside.drawer", { "aria-label": "Library" });
  const canvas = h("canvas.stage-canvas", { id: "stage-canvas", tabindex: 0, "aria-label": "Stage canvas" });
  const canvasHost = h("div.canvas-host", null, canvas);
  const inspectorEl = h("aside.inspector", { "aria-label": "Inspector" });
  const promptEl = h("footer.promptbar");
  replace(mount, topbar, h("div.workspace.editor-workspace", null, drawer, canvasHost, inspectorEl), promptEl);

  // ---- state ----
  const ed = {
    ctx,
    catalog,
    slug,
    entry,
    history,
    baseline,
    get doc() {
      return history.doc;
    },
    selection: [],
    hover: null,
    hotHandle: null,
    tool: "select",
    camera: { cx: 0, cy: 20, zoom: 2.4 },
    viewport: null,
    overlays: { collision: true, spawns: true, bounds: true, cameraBounds: false, grid: false, motion: true },
    draft: null,
    draftGuides: [],
    gesture: null,
    pointer: null,
    boundsTarget: "blast",
    boundsHandles: {},
    motionHandles: [],
    motionEditing: null,
    shapeSelection: null,
    shapeHandles: [],
    shapeStretch: false, // Editing preference; never changes a saved shape by itself.
    spawnSelection: null,
    motionPreview: { playing: false, frame: 0 },
    drawerOpen: !compactEditor.matches,
    drawerTab: "library",
    runtime: null,
    issues: [],
    serverIssues: null,
    renderer: null,
    geometry: null,
  };
  ed.geometry = createGeometryCache(ctx.api, () => {
    ed.renderer?.requestRender();
    library?.refreshTiles?.();
  });
  const renderer = createRenderer(canvas, ed);
  ed.renderer = renderer;
  const promptBar = createPromptBar(promptEl, { onHelp: () => openHelp(helpPageFor()) });

  // ---- helpers ----

  function packFor() {
    const packs = ctx.data.packs || [];
    const containsStage = (pack) => (pack.stage_order || []).includes(slug);
    return packs.find((pack) => pack.slug === route.pack && containsStage(pack))
      || packs.find((pack) => pack.slug === entry.folder && containsStage(pack))
      || packs.find((pack) => pack.managed && containsStage(pack))
      || null;
  }

  function helpPageFor() {
    if (ed.draft) return "placement";
    if (ed.tool === "add") return "library";
    if (ed.tool === "reshape") return "reshape";
    if (ed.tool === "bounds") return "bounds";
    if (ed.tool === "spawns") return "spawns";
    return "build";
  }

  function pieces(ids = ed.selection) {
    const set = new Set(ids);
    return ed.doc.pieces.filter((piece) => set.has(piece.id));
  }

  function primaryPiece() {
    return ed.doc.pieces.find((piece) => piece.id === ed.selection[0]) || null;
  }

  ed.requestRender = () => renderer.requestRender();
  ed.refreshPanels = () => schedulePanels();
  ed.refreshPrompts = () => refreshPrompts();
  ed.refuse = (message) => promptBar.refuse(message);
  ed.setShapeStretch = (stretch) => {
    if (ed.gesture) return;
    ed.shapeStretch = Boolean(stretch);
    shapeNudge = null;
    const piece = primaryPiece();
    if (piece && !pieceShapeVisibleControls(piece, catalog, ed.shapeStretch).includes(ed.shapeSelection)) ed.shapeSelection = null;
    schedulePanels();
    refreshPrompts();
    renderer.requestRender();
  };
  ed.screenToWorld = (sx, sy) => ({ x: ed.camera.cx + (sx - ed.viewport.width / 2) / ed.camera.zoom, y: ed.camera.cy - (sy - ed.viewport.height / 2) / ed.camera.zoom });

  ed.selectionBoundsOf = (list) => {
    let bounds = null;
    for (const piece of list) bounds = unionBounds(bounds, pieceDeformedBounds(piece,catalog));
    return bounds;
  };
  ed.selectionFrame = () => {
    const bounds = ed.selectionBoundsOf(pieces());
    if (!bounds) return null;
    const center = boundsCenter(bounds);
    return { id: "__frame", x: center.x, y: center.y, width: Math.max(0.5, bounds.right - bounds.left), height: Math.max(0.5, bounds.top - bounds.bottom), rotation: 0 };
  };

  ed.commit = (label, doc, options) => {
    history.commit(label, doc, options);
    afterChange();
  };
  ed.preview = (doc) => {
    history.preview(doc);
    renderer.requestRender();
  };
  ed.select = (ids, { silent = false } = {}) => {
    const existing = new Set(ed.doc.pieces.map((piece) => piece.id));
    const next = [...new Set(ids)].filter((id) => existing.has(id));
    const changed = next.length !== ed.selection.length || next.some((id, index) => ed.selection[index] !== id);
    ed.selection = next;
    if (ed.tool === "reshape" && pieces().some((piece) => pieceIsActor(piece, catalog))) {
      ed.setTool("select");
      ed.refuse("Stage characters can be moved and resized, but not reshaped.");
    }
    if (changed) ed.motionEditing = null;
    if (changed) ed.shapeSelection = null;
    if (changed || !silent) {
      if (!silent) schedulePanels();
      refreshPrompts();
      renderer.requestRender();
    }
  };
  ed.setHover = (id) => {
    if (ed.hover === id) return;
    ed.hover = id;
    refreshPrompts();
    renderer.requestRender();
  };
  ed.setTool = (tool) => {
    if (!TOOLS.some((item) => item.id === tool)) return;
    if (tool === "reshape" && pieces().some((piece) => pieceIsActor(piece, catalog))) {
      ed.refuse("Stage characters can be moved and resized, but not reshaped.");
      return;
    }
    if (ed.tool === "add" && tool !== "add") ed.cancelDraft({ silent: true });
    ed.tool = tool;
    ed.motionEditing = null;
    if (tool === "add") {
      ed.drawerOpen = true;
      ed.drawerTab = "library";
    }
    if (tool !== "spawns") ed.spawnSelection = null;
    if (tool === "spawns" && !ed.spawnSelection) ed.spawnSelection = { group: "spawn", index: 0 };
    renderToolStrip();
    syncLayout();
    schedulePanels();
    refreshPrompts();
    renderer.requestRender();
    if (tool === "add") library.focusSearch();
  };
  ed.updatePointer = (point) => {
    promptBar.setCoords({ world: point && ed.viewport ? ed.screenToWorld(point.x, point.y) : null, zoom: ed.camera.zoom });
  };

  // ---- drafts ----

  ed.startDraft = (def) => {
    if (def.addable !== true) {
      promptBar.refuse("This piece is retained for existing stages and cannot be added");
      return;
    }
    if (ed.doc.pieces.length >= MAX_PIECES) {
      promptBar.refuse(`Stages hold up to ${MAX_PIECES} pieces`);
      return;
    }
    const world = ed.pointer && ed.viewport && ed.pointer.inCanvas ? ed.screenToWorld(ed.pointer.x, ed.pointer.y) : { x: ed.camera.cx, y: ed.camera.cy };
    const piece = createPieceFromDefinition(def, ed.doc, world);
    ed.tool = "add";
    ed.draft = { def, piece };
    ed.select([], { silent: true });
    catalog.touchRecent(def.id);
    renderToolStrip();
    schedulePanels();
    refreshPrompts();
    renderer.requestRender();
    canvas.focus({ preventScroll: true });
  };
  ed.placeDraft = ({ keep = false } = {}) => {
    if (!ed.draft) return;
    const piece = { ...ed.draft.piece, id: nextPieceId(ed.doc, ed.draft.def.primitive ? "solid" : ed.draft.def.id) };
    const next = { ...ed.doc, pieces: [...ed.doc.pieces, piece] };
    ed.commit("Add piece", next);
    if (keep && next.pieces.length < MAX_PIECES) {
      ed.draft = { def: ed.draft.def, piece: { ...ed.draft.piece } };
      ed.select([], { silent: true });
    } else {
      ed.draft = null;
      ed.tool = "select";
      ed.select([piece.id]);
    }
    renderToolStrip();
    schedulePanels();
    refreshPrompts();
    renderer.requestRender();
  };
  ed.cancelDraft = ({ silent = false } = {}) => {
    if (!ed.draft) return;
    ed.draft = null;
    if (!silent) {
      schedulePanels();
      refreshPrompts();
      renderer.requestRender();
    }
  };
  ed.updateDraft = (fn) => {
    if (!ed.draft) return;
    ed.draft = { ...ed.draft, piece: fn({ ...ed.draft.piece }) };
    renderer.requestRender();
    schedulePanels();
  };

  // ---- piece commands ----

  ed.updatePieces = (ids, fn, label, options = {}) => {
    const set = new Set(ids);
    const next = { ...ed.doc, pieces: ed.doc.pieces.map((piece) => (set.has(piece.id) ? fn({ ...piece, shape:cloneShape(piece.shape), collisionKinds:cloneCollisionKinds(piece.collisionKinds), surface: { ...piece.surface }, motion: piece.motion ? { ...piece.motion, points: piece.motion.points ? piece.motion.points.map((p) => ({ ...p })) : undefined } : null }) : piece)) };
    ed.commit(label, next, options);
  };
  ed.updateDoc = (fn, label, options = {}) => {
    ed.commit(label, fn({ ...ed.doc }), options);
  };

  ed.duplicateSelection = ({ offset = { x: 5, y: 5 }, preview = false } = {}) => {
    const selected = pieces();
    if (!selected.length) return { doc: ed.doc, pieces: [] };
    if (ed.doc.pieces.length + selected.length > MAX_PIECES) {
      promptBar.refuse(`Stages hold up to ${MAX_PIECES} pieces`);
      return { doc: ed.doc, pieces: [] };
    }
    const copies = [];
    let doc = ed.doc;
    for (const piece of selected) {
      const id = nextPieceId({ pieces: [...doc.pieces, ...copies] }, piece.definitionId || piece.type || "piece");
      copies.push({ ...piece, id, shape:cloneShape(piece.shape), collisionKinds:cloneCollisionKinds(piece.collisionKinds), x: round(piece.x + offset.x), y: round(piece.y + offset.y), slot: null, extra: { ...(piece.extra || {}) } });
    }
    doc = { ...doc, pieces: [...doc.pieces, ...copies] };
    if (preview) {
      history.preview(doc);
      ed.selection = copies.map((piece) => piece.id);
      renderer.requestRender();
    } else {
      ed.commit("Duplicate", doc);
      ed.select(copies.map((piece) => piece.id));
    }
    return { doc, pieces: copies };
  };

  ed.mirrorSelection = () => {
    const selected = pieces();
    if (!selected.length) return;
    if (selected.some((piece) => pieceIsBase(piece, catalog))) {
      promptBar.refuse("Bases cannot be mirrored");
      return;
    }
    const bases = new Set(selected.map((piece) => activeBaseFor(ed.doc, piece, catalog)?.id || "none"));
    if (bases.size > 1) {
      promptBar.refuse("Selection has mixed owners");
      return;
    }
    const base = activeBaseFor(ed.doc, selected[0], catalog);
    const axis = base ? base.x : 0;
    if (selected.every((piece) => Math.abs(piece.x - axis) < 0.01)) {
      promptBar.refuse("Selection is already on the mirror axis");
      return;
    }
    if (ed.doc.pieces.length + selected.length > MAX_PIECES) {
      promptBar.refuse(`Stages hold up to ${MAX_PIECES} pieces`);
      return;
    }
    const copies = [];
    for (const piece of selected) {
      const id = nextPieceId({ pieces: [...ed.doc.pieces, ...copies] }, piece.definitionId || piece.type || "piece");
      const motion = piece.motion
        ? piece.motion.type === "linear" && !Array.isArray(piece.motion.points)
          ? { ...piece.motion, dx: -piece.motion.dx }
          : { ...piece.motion, points: piece.motion.points.map((p) => ({ dx: -p.dx, dy: p.dy })) }
        : null;
      copies.push({ ...piece, id, shape:cloneShape(piece.shape), collisionKinds:cloneCollisionKinds(piece.collisionKinds), x: round(2 * axis - piece.x), rotation: normalizeDeg(-piece.rotation), slot: null, motion, extra: { ...(piece.extra || {}) } });
    }
    ed.commit("Mirror copy", { ...ed.doc, pieces: [...ed.doc.pieces, ...copies] });
    ed.select(copies.map((piece) => piece.id));
  };

  ed.deleteSelection = () => {
    const selected = pieces();
    if (!selected.length) return;
    const remaining = ed.doc.pieces.filter((piece) => !ed.selection.includes(piece.id));
    if (!remaining.some((piece) => pieceHasFloor(piece, catalog))) {
      promptBar.refuse("Deleting the last floor is not allowed");
      return;
    }
    ed.commit(selected.length === 1 ? "Delete piece" : "Delete pieces", { ...ed.doc, pieces: remaining });
    ed.select([]);
  };

  ed.deleteShapePoint = () => {
    if (ed.gesture) { ed.refuse("Finish moving the point before deleting it"); return; }
    const piece = ed.selection.length === 1 ? primaryPiece() : null;
    if (!piece || ed.shapeSelection === null) { ed.refuse("Select a point to delete"); return; }
    try {
      const shape = deletePieceShapePoint(piece, catalog, ed.shapeSelection, ed.shapeStretch);
      // Removing a control shifts later indices. Clear the selected handle and
      // its gesture-rest cache before exposing the new topology to the canvas.
      ed.shapeSelection = null;
      shapeNudge = null;
      ed.updatePieces([piece.id], p => ({ ...p, shape }), "Delete shape point");
    } catch (error) { ed.refuse(error.message); }
  };

  ed.nudge = (dx, dy, {repeat=false} = {}) => {
    if(ed.tool==="reshape") {
      const piece=primaryPiece(); if(!piece || ed.shapeSelection===null) return;
      const shape=piece.shape||initialShape(), frame=pieceShapeBounds(piece,catalog);
      const p=shapePointToWorld(piece,frame,shape.points[ed.shapeSelection].slice(2));
      try {
        const target=shapeWorldToPoint(piece,frame,{x:p.x+dx,y:p.y+dy});
        if(!repeat || !shapeNudge || shapeNudge.pieceId!==piece.id || shapeNudge.index!==ed.shapeSelection || shapeNudge.latest!==piece.shape || shapeNudge.stretch!==ed.shapeStretch) {
          shapeNudge={pieceId:piece.id,index:ed.shapeSelection,stretch:ed.shapeStretch,...preparePieceShapeMove(piece,catalog,ed.shapeSelection,ed.shapeStretch)};
        }
        const next=movePreparedPieceShape(shapeNudge,ed.shapeSelection,target,ed.shapeStretch);
        ed.updatePieces([piece.id],p=>({...p,shape:next}),"Nudge shape point",{merge:true});
        if(shapeNudge) shapeNudge.latest=primaryPiece()?.shape;
      } catch(error) {ed.refuse(error.message);}
      return;
    }
    if (ed.draft) {
      ed.updateDraft((piece) => ({ ...piece, x: round(piece.x + dx), y: round(piece.y + dy) }));
      return;
    }
    if (ed.tool === "spawns" && ed.spawnSelection) {
      const key = ed.spawnSelection.group === "spawn" ? "spawns" : "respawns";
      const index = ed.spawnSelection.index;
      ed.updateDoc((doc) => ({ ...doc, [key]: doc[key].map((p, i) => (i === index ? { x: round(p.x + dx, 2), y: round(p.y + dy, 2) } : p)) }), "Nudge point", { merge: true });
      return;
    }
    if (ed.tool === "bounds") {
      const key = ed.boundsTarget === "camera" ? "cameraBounds" : "blastZone";
      ed.updateDoc((doc) => ({ ...doc, [key]: { left: doc[key].left + dx, right: doc[key].right + dx, top: doc[key].top + dy, bottom: doc[key].bottom + dy } }), "Nudge bounds", { merge: true });
      return;
    }
    if (!ed.selection.length) return;
    ed.updatePieces(ed.selection, (piece) => ({ ...piece, x: round(piece.x + dx), y: round(piece.y + dy) }), "Nudge", { merge: true });
  };

  ed.rotateBy = (delta) => {
    if (ed.draft) {
      ed.updateDraft((piece) => ({ ...piece, rotation: normalizeDeg(piece.rotation + delta) }));
      return;
    }
    if (!ed.selection.length) return;
    if (ed.selection.length === 1) {
      ed.updatePieces(ed.selection, (piece) => ({ ...piece, rotation: round(normalizeDeg(piece.rotation + delta), 1) }), "Rotate", { merge: true });
    } else {
      const frame = ed.selectionFrame();
      const pivot = { x: frame.x, y: frame.y };
      const rad = (delta * Math.PI) / 180;
      ed.updatePieces(
        ed.selection,
        (piece) => {
          const ox = piece.x - pivot.x;
          const oy = piece.y - pivot.y;
          return { ...piece, x: round(pivot.x + ox * Math.cos(rad) - oy * Math.sin(rad)), y: round(pivot.y + ox * Math.sin(rad) + oy * Math.cos(rad)), rotation: round(normalizeDeg(piece.rotation + delta), 1) };
        },
        "Rotate",
        { merge: true },
      );
    }
  };

  ed.level = () => {
    if (ed.draft) {
      ed.updateDraft((piece) => ({ ...piece, rotation: 0 }));
      return;
    }
    if (!ed.selection.length) return;
    const primary = primaryPiece();
    const delta = -primary.rotation;
    if (Math.abs(delta) < 0.01) return;
    ed.rotateBy(delta);
  };

  ed.toggleHidden = () => {
    if (!ed.selection.length) return;
    const anyVisible = pieces().some((piece) => !piece.hidden);
    const remaining = ed.doc.pieces.filter((piece) => (ed.selection.includes(piece.id) ? !anyVisible : !piece.hidden));
    if (anyVisible && !remaining.some((piece) => pieceHasFloor(piece, catalog))) {
      promptBar.refuse("Hiding the last floor is not allowed");
      return;
    }
    ed.updatePieces(ed.selection, (piece) => ({ ...piece, hidden: anyVisible }), anyVisible ? "Hide" : "Show");
  };

  ed.alignTo = (kind) => {
    const selected = pieces();
    if (!selected.length) return;
    const frame = ed.selectionFrame();
    let targetX = 0;
    if (kind === "blast") targetX = (ed.doc.blastZone.left + ed.doc.blastZone.right) / 2;
    if (kind === "base") {
      const base = activeBaseFor(ed.doc, selected[0], catalog);
      if (!base) {
        promptBar.refuse("No base to center on");
        return;
      }
      targetX = base.x;
    }
    const dx = targetX - frame.x;
    if (Math.abs(dx) < 0.001) return;
    ed.updatePieces(ed.selection, (piece) => ({ ...piece, x: round(piece.x + dx) }), "Center");
  };

  ed.alignSelection = (how) => {
    const selected = pieces();
    if (selected.length < 2) return;
    const boundsList = selected.map((piece) => ({ piece, b: obbBounds(piece) }));
    const frame = ed.selectionBoundsOf(selected);
    const moves = new Map();
    if (how === "left") boundsList.forEach(({ piece, b }) => moves.set(piece.id, { dx: frame.left - b.left, dy: 0 }));
    if (how === "right") boundsList.forEach(({ piece, b }) => moves.set(piece.id, { dx: frame.right - b.right, dy: 0 }));
    if (how === "hcenter") boundsList.forEach(({ piece, b }) => moves.set(piece.id, { dx: (frame.left + frame.right) / 2 - (b.left + b.right) / 2, dy: 0 }));
    if (how === "top") boundsList.forEach(({ piece, b }) => moves.set(piece.id, { dx: 0, dy: frame.top - b.top }));
    if (how === "bottom") boundsList.forEach(({ piece, b }) => moves.set(piece.id, { dx: 0, dy: frame.bottom - b.bottom }));
    if (how === "vcenter") boundsList.forEach(({ piece, b }) => moves.set(piece.id, { dx: 0, dy: (frame.top + frame.bottom) / 2 - (b.top + b.bottom) / 2 }));
    if (how === "hdistribute" || how === "vdistribute") {
      const horizontal = how === "hdistribute";
      const sorted = [...boundsList].sort((a, b) => (horizontal ? a.b.left - b.b.left : a.b.bottom - b.b.bottom));
      const total = horizontal ? frame.right - frame.left : frame.top - frame.bottom;
      const sizes = sorted.reduce((sum, { b }) => sum + (horizontal ? b.right - b.left : b.top - b.bottom), 0);
      const gap = (total - sizes) / (sorted.length - 1);
      let cursor = horizontal ? frame.left : frame.bottom;
      for (const { piece, b } of sorted) {
        const size = horizontal ? b.right - b.left : b.top - b.bottom;
        moves.set(piece.id, horizontal ? { dx: cursor - b.left, dy: 0 } : { dx: 0, dy: cursor - b.bottom });
        cursor += size + gap;
      }
    }
    ed.updatePieces(ed.selection, (piece) => {
      const move = moves.get(piece.id) || { dx: 0, dy: 0 };
      return { ...piece, x: round(piece.x + move.dx), y: round(piece.y + move.dy) };
    }, "Align");
  };

  ed.resetBounds = (target) => {
    const key = target === "camera" ? "cameraBounds" : "blastZone";
    ed.updateDoc((doc) => ({ ...doc, [key]: { ...baseline[key] } }), target === "camera" ? "Reset camera bounds" : "Reset blast zone");
  };
  ed.resetSpawn = (group, index) => {
    const key = group === "spawn" ? "spawns" : "respawns";
    ed.updateDoc((doc) => ({ ...doc, [key]: doc[key].map((p, i) => (i === index ? { ...baseline[key][index] } : p)) }), "Reset point");
  };

  ed.setMotionPreview = (playing) => {
    ed.motionPreview.playing = playing;
    if (playing) tickMotion();
    renderer.requestRender();
    schedulePanels();
  };

  // ---- camera ----

  ed.fit = () => {
    if (!ed.viewport) return;
    ed.camera = fitCamera(fitBounds(ed.doc,catalog), ed.viewport);
    renderer.requestRender();
    ed.updatePointer(ed.pointer);
  };
  ed.fitSelection = () => {
    const bounds = selectionBounds(ed.doc, ed.selection,catalog);
    if (!bounds || !ed.viewport) return ed.fit();
    ed.camera = fitCamera({ left: bounds.left - 20, right: bounds.right + 20, bottom: bounds.bottom - 20, top: bounds.top + 20 }, ed.viewport);
    renderer.requestRender();
    ed.updatePointer(ed.pointer);
  };
  ed.fitBlast = () => {
    if (!ed.viewport) return;
    ed.camera = fitCamera(ed.doc.blastZone, ed.viewport, { fillX: 0.8, fillY: 0.65 });
    renderer.requestRender();
  };
  ed.zoomTo = (zoom) => {
    ed.camera = { ...ed.camera, zoom };
    renderer.requestRender();
    ed.updatePointer(ed.pointer);
  };

  // ---- change propagation ----

  let panelsScheduled = false;
  function schedulePanels() {
    if (destroyed) return;
    // Stop audio when the track or selection changes, even if painting is paused.
    inspector.syncMusicPreview();
    if (panelsScheduled) return;
    panelsScheduled = true;
    requestAnimationFrame(() => {
      panelsScheduled = false;
      if (destroyed) return;
      inspector.render();
      library.render();
      renderHistoryButtons();
    });
  }

  function afterChange() {
    const existing = new Set(ed.doc.pieces.map((piece) => piece.id));
    ed.selection = ed.selection.filter((id) => existing.has(id));
    if (ed.tool === "reshape" && pieces().some((piece) => pieceIsActor(piece, catalog))) ed.setTool("select");
    // Undo can remove the selected control without changing the piece ID.
    const shapePiece = ed.selection.length === 1 ? primaryPiece() : null;
    const shapePointCount = shapePiece ? (shapePiece.shape?.points.length ?? 4) : 0;
    if (!Number.isInteger(ed.shapeSelection) || ed.shapeSelection < 0 || ed.shapeSelection >= shapePointCount) {
      ed.shapeSelection = null;
    }
    ed.issues = checkDocument(ed.doc, catalog);
    ed.serverIssues = null;
    syncDirty();
    renderer.requestRender();
    schedulePanels();
    refreshPrompts();
  }

  function syncDirty() {
    const dirty = history.dirty;
    unsaved.classList.toggle("hidden", !dirty);
    saveBtn.classList.toggle("btn-primary", dirty);
    playBtn.classList.toggle("btn-primary", !dirty);
    if (nameInput.value !== ed.doc.name && document.activeElement !== nameInput) nameInput.value = ed.doc.name;
  }

  function renderHistoryButtons() {
    undoBtn.disabled = !history.canUndo;
    redoBtn.disabled = !history.canRedo;
    undoBtn.title = history.canUndo ? `Undo ${history.labels.undo} (⌘Z)` : "Nothing to undo";
    redoBtn.title = history.canRedo ? `Redo ${history.labels.redo} (⇧⌘Z)` : "Nothing to redo";
  }

  function refreshPrompts() {
    promptBar.setPrompts(promptsFor(ed));
  }

  function undo() {
    moveHistory("undo");
  }

  function redo() {
    moveHistory("redo");
  }

  function moveHistory(direction) {
    if (gestures.cancelShapeGesture()) return;
    const piece = primaryPiece();
    const source = (piece?.shape || initialShape()).points[ed.shapeSelection]?.slice(0, 2);
    if (!history[direction]()) return;
    if (source) {
      const shape = primaryPiece()?.shape || initialShape();
      const index = shape.points.findIndex(p => p[0] === source[0] && p[1] === source[1]);
      ed.shapeSelection = index < 0 ? null : index;
    }
    shapeNudge = null;
    afterChange();
  }

  function renderToolStrip() {
    replace(
      toolStrip,
      TOOLS.map((tool) =>
        h(
          "button",
          {
            type: "button",
            "aria-pressed": ed.tool === tool.id ? "true" : "false",
            "data-tool": tool.id,
            title: `${tool.label} (${tool.key.toUpperCase()})`,
            onClick: () => ed.setTool(tool.id),
          },
          tool.label,
          h("span.tool-key", null, tool.key),
        ),
      ),
    );
  }

  function syncLayout() {
    drawer.classList.toggle("drawer-closed", !ed.drawerOpen);
    mount.dataset.tool = ed.tool;
    requestAnimationFrame(() => renderer.resize());
  }

  // ---- motion preview loop ----

  let motionRaf = 0;
  function tickMotion() {
    cancelAnimationFrame(motionRaf);
    let previous = performance.now();
    const step = (now) => {
      if (!ed.motionPreview.playing) return;
      ed.motionPreview.frame += (now - previous) * 60 / 1000;
      previous = now;
      renderer.requestRender();
      motionRaf = requestAnimationFrame(step);
    };
    motionRaf = requestAnimationFrame(step);
  }

  // ---- save / validate / play ----

  function showIssues(issues, { title = "Problems", ok = false } = {}) {
    canvasHost.querySelector(".issues")?.remove();
    const popover = h(
      `div.issues${ok ? ".issues-ok" : ""}`,
      { "data-testid": "issues" },
      h(
        "div.row.row-between",
        null,
        h("div", null, h("p.kicker", null, ok ? "Validation" : "Fix these before building"), h("h3.title.title-sm", null, title)),
        h("button.btn.btn-icon.btn-ghost.btn-sm", { type: "button", "aria-label": "Close", onClick: () => popover.remove() }, icon("close")),
      ),
      ok
        ? h("p.body", null, "The stage passes every check.")
        : h(
            "div.stack",
            { style: { gap: "2px", marginTop: "8px" } },
            issues.map((issue) =>
              h(
                "button.issue",
                {
                  type: "button",
                  onClick: () => {
                    if (issue.pieceId) {
                      ed.setTool("select");
                      ed.select([issue.pieceId]);
                      ed.fitSelection();
                    } else if (issue.target === "bounds") ed.setTool("bounds");
                    else if (issue.target === "spawns") ed.setTool("spawns");
                    popover.remove();
                  },
                },
                h("span.issue-code", null, issue.code || "issue"),
                h("span", null, issue.message),
              ),
            ),
          ),
    );
    canvasHost.appendChild(popover);
  }

  function mapServerErrors(errors) {
    return errors.map((error) => {
      const issue = { code: error.code || "error", message: error.message || String(error) };
      const match = /\/blocks\/(\d+)/.exec(error.path || "");
      if (match) {
        const index = Number(match[1]);
        const piece = ed.doc.pieces[index];
        if (piece) {
          issue.pieceId = piece.id;
          issue.message = `${pieceName(piece, catalog)}: ${issue.message}`;
        }
      } else if (/blast|camera/.test(error.path || "")) issue.target = "bounds";
      else if (/spawn|respawn/.test(error.path || "")) issue.target = "spawns";
      return issue;
    });
  }

  let validationSeq = 0;
  async function validate() {
    const seq = ++validationSeq;
    const submittedDoc = ed.doc;
    const local = checkDocument(submittedDoc, catalog);
    try {
      const result = await ctx.api.validate(toSaved(submittedDoc));
      if (destroyed || seq !== validationSeq || submittedDoc !== ed.doc) return;
      const server = result.ok ? [] : mapServerErrors(result.errors || []);
      const all = [...local, ...server.filter((issue) => !local.some((l) => l.message === issue.message))];
      ed.serverIssues = server;
      showIssues(all, { title: all.length ? plural(all.length, "problem") : "All good", ok: !all.length });
      schedulePanels();
    } catch (error) {
      if (!destroyed && seq === validationSeq && submittedDoc === ed.doc) toastError(error, "Validation failed");
    }
  }

  let saving = false;
  async function save({ quiet = false } = {}) {
    // Keyboard shortcuts and actions can request another save while the button
    // is disabled. Keep writes ordered and let those actions retry when ready.
    if (saving) return false;
    const submittedDoc = history.doc;
    if (!submittedDoc.name.trim()) {
      promptBar.refuse("Give the stage a name first");
      nameInput.focus();
      return false;
    }
    const local = checkDocument(submittedDoc, catalog);
    if (local.length) {
      showIssues(local, { title: plural(local.length, "problem") });
      promptBar.refuse("Fix the listed problems to save");
      return false;
    }
    saving = true;
    saveBtn.disabled = true;
    try {
      await ctx.api.saveStage(toSaved(submittedDoc), entry.relative_path);
      history.markSaved(submittedDoc);
      syncDirty();
      if (!quiet) toast("Saved", { tone: "ok", detail: submittedDoc.name });
      ctx.refresh().catch(() => {});
      // A newer edit must be saved before Test Stage, Duplicate, or leaving.
      return !history.dirty;
    } catch (error) {
      if (error.errors?.length) {
        showIssues(mapServerErrors(error.errors), { title: plural(error.errors.length, "problem") });
        promptBar.refuse("The server rejected the stage; see the list");
      } else {
        toastError(error, "Could not save");
      }
      return false;
    } finally {
      saving = false;
      saveBtn.disabled = false;
    }
  }

  let playPanel = null;
  async function play(photo = false) {
    if (playPanel?.running || saving) return;
    const spec = ctx.data.capabilities.test_stage;
    if (!spec) { toast("Restart the Stage Builder server to enable Test Stage", { tone: "error" }); return; }
    let choices = { ...spec.defaults };
    try { choices = { ...choices, ...JSON.parse(localStorage.getItem("msb.testStage") || "{}") }; } catch { /* optional preferences */ }
    if (!spec.characters.some((item) => item.id === choices.character)) choices.character = spec.defaults.character;
    if (!spec.cameras.some((item) => item.id === choices.camera)) choices.camera = spec.defaults.camera;
    const character = h("select.input", { "aria-label": "Character", "data-testid": "test-character" },
      spec.characters.map((item) => h("option", { value: item.id, selected: item.id === choices.character }, item.name)));
    const camera = h("select.input", { "aria-label": "Camera", "data-testid": "test-camera" },
      spec.cameras.map((item) => h("option", { value: item.id, selected: item.id === choices.camera }, item.name)));
    if (!playPanel) playPanel = createJobPanel({ compact: true });
    canvasHost.querySelector(".play-panel")?.remove();
    const start = h("button.btn.btn-primary", { type: "button", "data-testid": "test-stage-start", onClick: startTest }, icon("play"), photo ? "Open game camera" : "Start test");
    const stop = h("button.btn", { type: "button", onClick: async () => {
      try { await ctx.api.stopPlaytest(); stop.hidden = true; }
      catch (error) { toastError(error, "Could not end the test"); }
    } }, "End test");
    stop.hidden = true;
    let starting = false;
    async function startTest() {
      if (starting || playPanel.running || saving) return;
      starting = true;
      start.disabled = character.disabled = camera.disabled = true;
      try {
        if (history.dirty && !await save({ quiet: true })) return;
        const testOptions = { character: Number(character.value), camera: camera.value };
        try { localStorage.setItem("msb.testStage", JSON.stringify(testOptions)); } catch { /* optional preferences */ }
        const pack = packFor();
        const result = await runBuildJob(ctx, playPanel, {
          kind: "test-stage", stages: [slug], launchStageSlug: slug,
          options: buildOptionsFromPack(pack?.package_options || {}),
          launchOptions: launchOptionsFromPack(pack?.package_options || {}, ctx.data.capabilities),
          contentProfile: ctx.data.player_setup ? "curated" : undefined,
          testOptions, title: `Test ${ed.doc.name}`,
        });
        if (ctx.desktopHome && result?.result?.native_test) {
          panelEl.remove();
          return;
        }
        stop.hidden = !result?.result?.native_test;
        if (photo && !stop.hidden) toast("Take Stage Photo in the Game menu", { detail: "Use the pause camera to frame your shot, then press F4." });
      } finally {
        starting = false;
        start.disabled = character.disabled = camera.disabled = false;
      }
    }
    const panelEl = h(
      "div.play-panel",
      { "data-testid": "play-panel" },
      h(
        "div.play-panel-head",
        null,
        h("div", null, h("p.kicker", null, photo ? "Stage photo" : "Test Stage"), h("h3.title.title-sm", null, ed.doc.name)),
        h("button.btn.btn-icon.btn-ghost.btn-sm", { type: "button", "aria-label": "Close", onClick: () => panelEl.remove() }, icon("close")),
      ),
      h("div.test-stage-options", null,
        h("label", null, h("span.label", null, "Character"), character),
        h("label", null, h("span.label", null, "Camera"), camera), start, stop),
      h("p.section-note", null, photo ? "Use the pause camera to frame the platforms, then choose Game → Take Stage Photo (F4). Return here to see your icon." : ctx.desktopHome ? "Starting a test saves your stage. Press F2 in the game to return to this edit." : "Starting a test saves your stage. Edits made during solo play are temporary. Restart with L + R + Start."),
      playPanel.el,
    );
    canvasHost.appendChild(panelEl);
  }

  // ---- stage menu ----

  function openStageMenu(anchor) {
    openMenu(
      anchor,
      [
        { label: "Rename", onClick: () => nameInput.focus() },
        { label: "Duplicate stage", onClick: duplicateStage },
        { sep: true },
        { label: "Export JSON", onClick: exportJson },
        { label: "Replace from JSON…", onClick: importJson },
        { label: "Upload icon…", onClick: pickIcon },
        entry.stage_photo ? { label: "Take stage photo…", onClick: () => play(true) } : null,
        { label: "Use automatic photo", onClick: resetIcon, disabled: !entry.custom_icon && !entry.stage_photo },
        { sep: true },
        { label: "Fit stage", keys: ["f"], onClick: () => ed.fit() },
        { label: "Fit blast zone", onClick: () => ed.fitBlast() },
        { sep: true },
        { label: "In-game edits…", onClick: openRuntimeEdits },
        { sep: true },
        { label: "Delete stage", danger: true, onClick: deleteStage },
      ],
      { align: "end" },
    );
  }

  function openViewMenu(anchor) {
    const item = (key, label, keys) => ({
      label,
      keys,
      checked: Boolean(ed.overlays[key]),
      onClick: () => {
        ed.overlays[key] = !ed.overlays[key];
        renderer.requestRender();
      },
    });
    openMenu(
      anchor,
      [
        { head: "Overlays" },
        item("collision", "Collision marks", ["1"]),
        item("spawns", "Spawns", ["2"]),
        item("bounds", "Blast zone", ["3"]),
        item("cameraBounds", "Camera bounds"),
        item("motion", "Motion routes"),
        item("grid", "Grid", ["g"]),
        { sep: true },
        { label: "Fit stage", keys: ["f"], onClick: () => ed.fit() },
        { label: "Fit selection", keys: ["shift", "f"], onClick: () => ed.fitSelection() },
        { label: "Zoom 100%", keys: ["0"], onClick: () => ed.zoomTo(1) },
        { sep: true },
        { label: ed.drawerOpen ? "Hide library" : "Show library", onClick: () => toggleDrawer() },
      ],
      { align: "end" },
    );
  }

  function toggleDrawer() {
    ed.drawerOpen = !ed.drawerOpen;
    syncLayout();
  }

  async function duplicateStage() {
    const name = await promptDialog({ kicker: "Duplicate stage", title: ed.doc.name, label: "New name", value: `${ed.doc.name} Copy`, confirmLabel: "Duplicate" });
    if (!name) return;
    try {
      if (saving || (history.dirty && !await save({ quiet: true }))) return;
      const result = await ctx.api.duplicateStage({ slug, name, pack: packFor()?.slug });
      await ctx.refresh();
      const next = result?.stage?.slug;
      toast("Stage duplicated", { tone: "ok", detail: name });
      if (next) ctx.navigate({ view: "editor", slug: next });
    } catch (error) {
      toastError(error, "Could not duplicate the stage");
    }
  }

  function exportJson() {
    const blob = new Blob([JSON.stringify(toSaved(ed.doc), null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = h("a", { href: url, download: `${slugify(ed.doc.name) || "stage"}.json` });
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function importJson() {
    const input = h("input", { type: "file", accept: "application/json,.json", style: "display:none" });
    document.body.appendChild(input);
    input.addEventListener("change", async () => {
      const file = input.files?.[0];
      input.remove();
      if (!file) return;
      try {
        const raw = JSON.parse(await file.text());
        const next = fromSaved(raw, { definitions: catalog.definitions });
        next.name = ed.doc.name;
        next.format = ed.doc.format;
        ed.commit("Replace from JSON", next);
        ed.select([]);
        ed.fit();
        toast("Stage replaced from file", { tone: "ok", detail: file.name });
      } catch (error) {
        toast("Could not read that file", { tone: "error", detail: error.message });
      }
    });
    input.click();
  }

  async function pickIcon() {
    const input = h("input", { type: "file", accept: "image/png,image/jpeg,image/webp", style: "display:none" });
    document.body.appendChild(input);
    input.addEventListener("change", async () => {
      const file = input.files?.[0];
      input.remove();
      if (!file) return;
      try {
        await ctx.api.setIcon(slug, await dataUrlFromFile(file));
        refreshStagePhotos();
        await ctx.refresh();
        Object.assign(entry, (ctx.data.stages || []).find((stage) => stage.slug === slug) || {});
        schedulePanels();
        toast("Icon updated", { tone: "ok" });
      } catch (error) {
        toastError(error, "Could not set the icon");
      }
    });
    input.click();
  }

  async function resetIcon() {
    try {
      await ctx.api.resetIcon(slug);
      refreshStagePhotos();
      await ctx.refresh();
      Object.assign(entry, (ctx.data.stages || []).find((stage) => stage.slug === slug) || {});
      schedulePanels();
      toast("Icon reset", { tone: "ok" });
    } catch (error) {
      toastError(error, "Could not reset the icon");
    }
  }

  async function deleteStage() {
    const ok = await confirmDialog({ kicker: "Delete stage", title: ed.doc.name, message: "This permanently deletes the saved stage JSON and its icon, and removes it from every pack.", confirmLabel: "Delete stage", tone: "red", danger: true });
    if (!ok) return;
    try {
      await ctx.api.deleteStage(slug);
      history.markSaved();
      await ctx.refresh();
      toast("Stage deleted", { tone: "ok" });
      ctx.navigate({ view: "packs", pack: packFor()?.slug || "" });
    } catch (error) {
      toastError(error, "Could not delete the stage");
    }
  }

  // ---- in-game edits ----

  async function loadRuntimeStatus() {
    try {
      const result = await ctx.api.runtime.status(slug);
      ed.runtime = result.runtime_editor || null;
    } catch {
      ed.runtime = null;
    }
    if (destroyed) return;
    const has = Boolean(ed.runtime?.has_saved_edits);
    runtimeChip.classList.toggle("hidden", !has);
    replace(runtimeChip, icon("card"), `In-game edits · ${ed.runtime?.record_count ?? 0}`);
    schedulePanels();
  }
  ed.loadRuntimeStatus = loadRuntimeStatus;

  async function openRuntimeEdits() {
    let data = null;
    try {
      data = await ctx.api.runtime.edits(slug);
    } catch (error) {
      if (!destroyed) toastError(error, "Could not read the memory card");
      return;
    }
    if (destroyed) return;
    const changes = Array.isArray(data.changes) ? data.changes : [];
    const stale = data.stale === true;
    const discardMatchesCurrent = data.stage_id_hash === ed.runtime?.stage_id_hash;
    const body = h(
      "div.stack",
      null,
      h(
        "p.body",
        null,
        data.management_supported === false ? data.management_note : data.card_present
          ? data.has_saved_edits
            ? `The memory card in slot A holds ${plural(data.record_count ?? changes.length, "saved edit")} for this stage${stale ? ", made against an older build" : ""}.`
            : "The memory card has no saved edits for this stage."
          : "No memory card was found. Play the stage in Dolphin and save from the in-game editor first.",
      ),
      stale ? h("div.status-strip.status-strip-warn", null, icon("warn"), "These edits were saved against a different build of this stage. Review them carefully before applying.") : null,
      data.warnings?.length ? h("p.faint", { style: { fontSize: "var(--fs-xs)" } }, data.warnings.join(" ")) : null,
      data.card_copies?.length ? h("p.body", null, `${plural(data.card_copies.length, "in-game copy", "in-game copies")} stored separately on this card. Their edits and names remain in the game; this review covers the authored stage only.`) : null,
      data.has_saved_edits && !discardMatchesCurrent ? h("p.faint", null, "Discard is unavailable because these edits belong to a previous stage identity.") : null,
      changes.length
        ? h(
            "div.changes",
            { "data-testid": "runtime-changes" },
            changes.map((change) =>
              h(
                "div.change",
                null,
                h("span.change-kind", null, change.kind || "piece"),
                h("div", null, h("div", null, change.component_name || change.component_id || "Stage"), h("div.change-summary", null, change.summary || "")),
              ),
            ),
          )
        : null,
    );
    openDialog({
      kicker: "Memory card / slot A",
      title: "In-game edits",
      body,
      wide: true,
      tone: stale ? "amber" : "",
      testId: "runtime-dialog",
      actions: [
        {
          label: "Discard in-game edits",
          tone: "danger",
          left: true,
          testId: "discard-runtime-edits",
          disabled: !data.has_saved_edits || !discardMatchesCurrent,
          onClick: async (entryDialog) => {
            if (!data.has_saved_edits || !discardMatchesCurrent) return false;
            const ok = await confirmDialog({
              kicker: "Memory card / slot A",
              title: "Discard in-game edits?",
              message: "Dolphin is closed, the card is backed up, and only this stage's saved edits are removed. Your authored stage is untouched.",
              confirmLabel: "Discard edits",
              tone: "red",
              danger: true,
            });
            if (!ok) return false;
            try {
              await ctx.api.runtime.reset({ slug, expectedStageIdHash: data.stage_id_hash });
              toast("In-game edits discarded", { tone: "ok" });
              loadRuntimeStatus();
              return true;
            } catch (error) {
              toastError(error, "Could not discard the edits");
              return false;
            }
          },
        },
        { label: "Close", ghost: true },
        {
          label: "Apply to stage",
          primary: true,
          disabled: !data.rehydrated_stage || data.import_supported === false,
          testId: "apply-runtime-edits",
          onClick: () => {
            if (!data.rehydrated_stage || data.import_supported === false) return false;
            const next = fromSaved(data.rehydrated_stage, { definitions: catalog.definitions });
            next.name = ed.doc.name;
            next.format = ed.doc.format;
            next.extra = { ...ed.doc.extra, ...next.extra };
            ed.commit("Apply in-game edits", next);
            ed.select([]);
            toast("In-game edits applied", { tone: "ok", detail: "Save to keep them." });
            return true;
          },
        },
      ],
    });
  }
  ed.openRuntimeEdits = openRuntimeEdits;
  ed.takePhoto = () => play(true);
  ed.pickIcon = pickIcon;
  ed.resetIcon = resetIcon;

  // ---- name field ----

  nameInput.addEventListener("change", () => {
    const name = nameInput.value.trim();
    if (!name) {
      nameInput.value = ed.doc.name;
      return;
    }
    if (name === ed.doc.name) return;
    ed.commit("Rename", { ...ed.doc, name });
  });
  nameInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") nameInput.blur();
    if (event.key === "Escape") {
      nameInput.value = ed.doc.name;
      nameInput.blur();
    }
  });

  // ---- keyboard ----

  function isTyping(event) {
    const target = event.target;
    if (!(target instanceof Element)) return false;
    return target.closest("input, textarea, select, [contenteditable='true']") !== null;
  }

  function onKeyDown(event) {
    if (hasOpenDialog() || isHelpOpen()) return;
    const mod = event.metaKey || event.ctrlKey;
    const key = event.key;
    if (isTyping(event)) {
      if (key === "Escape") event.target.blur();
      return;
    }
    if (mod && !event.shiftKey && key.toLowerCase() === "z") {
      event.preventDefault();
      undo();
      return;
    }
    if (mod && (key.toLowerCase() === "y" || (event.shiftKey && key.toLowerCase() === "z"))) {
      event.preventDefault();
      redo();
      return;
    }
    if (mod && key.toLowerCase() === "s") {
      event.preventDefault();
      save();
      return;
    }
    if (mod && key === "Enter") {
      event.preventDefault();
      play();
      return;
    }
    if (mod && key.toLowerCase() === "d") {
      event.preventDefault();
      ed.duplicateSelection();
      return;
    }
    if (mod && key.toLowerCase() === "a") {
      event.preventDefault();
      ed.setTool("select");
      ed.select(ed.doc.pieces.filter((piece) => !piece.hidden).map((piece) => piece.id));
      return;
    }
    if (mod) return;
    const step = event.shiftKey ? 5 : event.altKey ? 0.25 : 1;
    switch (key) {
      case "Escape":
        event.preventDefault();
        if (gestures.cancelShapeGesture()) return;
        if (canvasHost.querySelector(".issues")) canvasHost.querySelector(".issues").remove();
        else if (canvasHost.querySelector(".play-panel") && !playPanel?.running) canvasHost.querySelector(".play-panel").remove();
        else if (ed.draft) ed.cancelDraft();
        else if (ed.tool !== "select") ed.setTool("select");
        else if (ed.motionEditing) {
          ed.motionEditing = null;
          renderer.requestRender();
          schedulePanels();
          refreshPrompts();
        }
        else if (ed.selection.length) ed.select([]);
        else if (ed.drawerOpen && ed.tool === "add") toggleDrawer();
        return;
      case "ArrowLeft":
        event.preventDefault();
        ed.nudge(-step, 0, {repeat:event.repeat});
        return;
      case "ArrowRight":
        event.preventDefault();
        ed.nudge(step, 0, {repeat:event.repeat});
        return;
      case "ArrowUp":
        event.preventDefault();
        ed.nudge(0, step, {repeat:event.repeat});
        return;
      case "ArrowDown":
        event.preventDefault();
        ed.nudge(0, -step, {repeat:event.repeat});
        return;
      case "Backspace":
      case "Delete":
        event.preventDefault();
        if(ed.tool==="reshape") {ed.deleteShapePoint();return;}
        ed.deleteSelection();
        return;
      case "[":
        event.preventDefault();
        ed.rotateBy(event.shiftKey ? 15 : 1);
        return;
      case "]":
        event.preventDefault();
        ed.rotateBy(event.shiftKey ? -15 : -1);
        return;
      case "?":
        event.preventDefault();
        openHelp(helpPageFor());
        return;
      default:
        break;
    }
    switch (key.toLowerCase()) {
      case "v":
        ed.setTool("select");
        break;
      case "r":
        ed.setTool(ed.tool==="reshape"?"select":"reshape");
        break;
      case "a":
        if (ed.tool === "add" && !ed.draft) toggleDrawer();
        else ed.setTool("add");
        break;
      case "b":
        ed.setTool(ed.tool === "bounds" ? "select" : "bounds");
        break;
      case "p":
        ed.setTool(ed.tool === "spawns" ? "select" : "spawns");
        break;
      case "f":
        if (event.shiftKey) ed.fitSelection();
        else ed.fit();
        break;
      case "0":
        ed.zoomTo(1);
        break;
      case "g":
        ed.overlays.grid = !ed.overlays.grid;
        renderer.requestRender();
        break;
      case "1":
        ed.overlays.collision = !ed.overlays.collision;
        renderer.requestRender();
        break;
      case "2":
        ed.overlays.spawns = !ed.overlays.spawns;
        renderer.requestRender();
        break;
      case "3":
        ed.overlays.bounds = !ed.overlays.bounds;
        renderer.requestRender();
        break;
      case "l":
        ed.level();
        break;
      case "h":
        ed.toggleHidden();
        break;
      case "m":
        ed.mirrorSelection();
        break;
      case "x":
        if (ed.tool === "bounds") ed.resetBounds(ed.boundsTarget);
        else if (ed.tool === "spawns" && ed.spawnSelection) ed.resetSpawn(ed.spawnSelection.group, ed.spawnSelection.index);
        break;
      case "tab":
        break;
      default:
        return;
    }
    event.preventDefault();
  }

  window.addEventListener("keydown", onKeyDown);
  const onBeforeUnload = (event) => {
    if (history.dirty) {
      event.preventDefault();
      event.returnValue = "";
    }
  };
  window.addEventListener("beforeunload", onBeforeUnload);

  // ---- panels ----

  const library = createLibrary(drawer, ed, { onToggle: toggleDrawer });
  const inspector = createInspector(inspectorEl, ed);
  const gestures = attachGestures(canvas, ed);
  canvas.addEventListener("pointerenter", () => {
    if (ed.pointer) ed.pointer.inCanvas = true;
  });
  canvas.addEventListener("pointermove", () => {
    if (ed.pointer) ed.pointer.inCanvas = true;
  });

  const resizeObserver = new ResizeObserver(() => renderer.resize());
  resizeObserver.observe(canvasHost);
  function compactLayoutChanged(event) {
    if (event.matches && ed.tool !== "add") {
      ed.drawerOpen = false;
      syncLayout();
    }
  }
  compactEditor.addEventListener("change", compactLayoutChanged);

  // ---- initial render ----

  renderToolStrip();
  renderer.resize();
  ed.issues = checkDocument(ed.doc, catalog);
  const initialRender = requestAnimationFrame(() => {
    renderer.resize();
    ed.fit();
    syncLayout();
    inspector.render();
    library.render();
    renderHistoryButtons();
    refreshPrompts();
    ed.updatePointer(null);
    mount.dataset.ready = "true";
  });
  loadRuntimeStatus();
  // warm the geometry cache for pieces in this stage
  for (const piece of ed.doc.pieces) ed.geometry.get(pieceDefinition(piece, catalog));

  window.StageBuilder.editor = ed;

  return {
    async beforeLeave() {
      if (saving) {
        promptBar.refuse("Wait for the current save to finish");
        return false;
      }
      if (!history.dirty) return true;
      return new Promise((resolve) => {
        openDialog({
          kicker: "Unsaved changes",
          title: ed.doc.name,
          tone: "amber",
          body: h("p.body", null, "Save this stage before leaving?"),
          actions: [
            { label: "Stay", ghost: true, value: "stay" },
            { label: "Discard", tone: "danger", value: "discard" },
            {
              label: "Save & leave",
              primary: true,
              autofocus: true,
              onClick: async () => (await save({ quiet: true })) !== false ? true : false,
              value: "save",
            },
          ],
          onClose: (result) => resolve(result === "discard" || result === "save"),
        });
      });
    },
    destroy() {
      destroyed = true;
      cancelAnimationFrame(initialRender);
      inspector.destroy();
      ed.geometry.destroy();
      renderer.destroy();
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("beforeunload", onBeforeUnload);
      resizeObserver.disconnect();
      compactEditor.removeEventListener("change", compactLayoutChanged);
      gestures.destroy();
      cancelAnimationFrame(motionRaf);
      closeHelp();
      playPanel?.destroy?.();
      if (window.StageBuilder.editor === ed) delete window.StageBuilder.editor;
    },
    onData() {
      const fresh = (ctx.data.stages || []).find((stage) => stage.slug === slug);
      if (!fresh || JSON.stringify(fresh) === JSON.stringify(entry)) return;
      Object.assign(entry, fresh);
      // never replace the inspector while the user is typing in it
      if (inspectorEl.contains(document.activeElement)) {
        inspectorEl.addEventListener("focusout", () => schedulePanels(), { once: true });
        return;
      }
      schedulePanels();
    },
    ed,
  };
}
