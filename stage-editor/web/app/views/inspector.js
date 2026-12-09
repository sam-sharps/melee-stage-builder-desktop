// The inspector: titled sheets for the selection (transform, align, surface, motion),
// the draft, the bounds and spawn tools, and the stage itself (base, description,
// budget, music, icon, in-game edits, problems).

import { h, replace, icon, iconButton, fmtFixed, plural, prettyName } from "../dom.js";
import { MATERIALS, TRACTION_LEVELS, stepTraction, nearestTraction } from "../catalog.js";
import { BASE_STAGES, MAX_PIECES, MAX_MOVING_PIECES, MAX_PLAYLIST_TRACKS, pieceDefinition, pieceName, pieceHasSurface, pieceIsGameplay, pieceIsActor, movingPieces, pieceIsBase, createPieceFromDefinition, pieceBaseSurfacePolicy, resetPieceShape } from "../stage-doc.js";
import { round, normalizeDeg, motionPoints } from "../geometry.js";
import { drawStageThumbnail, stagePhoto } from "../thumbnail.js";

function parseNumeric(text, current) {
  const trimmed = String(text).trim().replace(/,/g, ".");
  if (!trimmed) return null;
  const op = trimmed[0];
  if ((op === "+" || op === "-" || op === "*" || op === "/") && trimmed.length > 1 && /^[+\-*/]\s*-?\d*\.?\d+$/.test(trimmed) && current !== null && current !== undefined) {
    const operand = Number(trimmed.slice(1));
    if (!Number.isFinite(operand)) return null;
    if (op === "+") return current + operand;
    if (op === "-") return current - operand;
    if (op === "*") return current * operand;
    if (op === "/") return operand === 0 ? null : current / operand;
  }
  const value = Number(trimmed.replace(/[^\d.+-eE]/g, ""));
  return Number.isFinite(value) ? value : null;
}

// numField({value, mixed, digits, step, min, max, onCommit, testId})
export function numField({ value, mixed = false, digits = 2, step = 1, min = -Infinity, max = Infinity, onCommit, testId, disabled = false, width }) {
  const input = h("input.input.input-num.input-sm", {
    type: "text",
    inputmode: "decimal",
    value: mixed ? "" : fmtFixed(value, digits).replace(/\.?0+$/, (m) => (m.includes(".") ? "" : m)),
    placeholder: mixed ? "Mixed" : "",
    disabled,
    "data-testid": testId,
    style: width ? { width } : undefined,
  });
  const current = () => (mixed ? null : Number(value));
  let committed = false;
  const commit = (next) => {
    if (committed) return;
    if (next === null) {
      input.value = mixed ? "" : fmtFixed(value, digits);
      return;
    }
    committed = true;
    const clamped = Math.min(max, Math.max(min, next));
    onCommit(round(clamped, digits));
  };
  input.addEventListener("change", () => {
    if (committed) return;
    commit(parseNumeric(input.value, current()));
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      commit(parseNumeric(input.value, current()));
      input.blur();
    } else if (event.key === "Escape") {
      committed = true;
      input.value = mixed ? "" : fmtFixed(value, digits);
      input.blur();
    } else if (event.key === "ArrowUp" || event.key === "ArrowDown") {
      event.preventDefault();
      const base = parseNumeric(input.value, current());
      if (base === null) return;
      const factor = event.shiftKey ? 10 : event.altKey ? 0.1 : 1;
      commit(base + (event.key === "ArrowUp" ? 1 : -1) * step * factor);
    }
  });
  input.addEventListener("focus", () => input.select());
  return input;
}

function sheet(kicker, title, ...children) {
  return h("section.sheet.inspector-sheet", null, h("p.kicker", null, kicker), title ? h("h3.title.title-sm", null, title) : null, ...children);
}

function section(title, ...children) {
  return h("div.inspector-section", null, title ? h("div.section-head", null, h("h4.section-title", null, title)) : null, ...children);
}

export function createInspector(container, ed) {
  let previewAudio = null;
  let destroyed = false;

  function stopMusicPreview() {
    const audio = previewAudio;
    previewAudio = null;
    if (!audio) return;
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
  }

  function previewMusic(id) {
    if (destroyed) return;
    const wasPlaying = previewAudio?.dataset.id === id;
    stopMusicPreview();
    if (wasPlaying) return;
    const audio = h("audio", { src: ed.ctx.api.musicPreviewUrl(id), dataset: { id } });
    previewAudio = audio;
    const finish = () => {
      if (previewAudio === audio) stopMusicPreview();
    };
    const fail = () => {
      if (previewAudio !== audio) return;
      stopMusicPreview();
      ed.refuse("Could not play this music preview.");
    };
    audio.addEventListener("ended", finish, { once: true });
    audio.addEventListener("error", fail, { once: true });
    audio.play().catch(fail);
  }

  function pieces() {
    const set = new Set(ed.selection);
    return ed.doc.pieces.filter((piece) => set.has(piece.id));
  }

  function mixedValue(list, getter) {
    if (!list.length) return { value: null, mixed: false };
    const first = getter(list[0]);
    const mixed = list.some((item) => Math.abs((getter(item) ?? 0) - (first ?? 0)) > 0.0001);
    return { value: first, mixed };
  }

  function mixedBool(list, getter) {
    if (!list.length) return "false";
    const first = Boolean(getter(list[0]));
    const mixed = list.some((item) => Boolean(getter(item)) !== first);
    return mixed ? "mixed" : first ? "true" : "false";
  }

  // ---- transform section ----

  function transformSection(list) {
    const single = list.length === 1;
    const frame = single ? list[0] : ed.selectionFrame();
    const x = single ? { value: list[0].x, mixed: false } : { value: frame.x, mixed: false };
    const y = single ? { value: list[0].y, mixed: false } : { value: frame.y, mixed: false };
    const w = single ? { value: list[0].width, mixed: false } : mixedValue(list, (p) => p.width);
    const hgt = single ? { value: list[0].height, mixed: false } : mixedValue(list, (p) => p.height);
    const rot = mixedValue(list, (p) => p.rotation);
    const setAll = (fn, label) => ed.updatePieces(ed.selection, fn, label, { merge: true });
    const moveFrame = (dx, dy) => setAll((p) => ({ ...p, x: round(p.x + dx), y: round(p.y + dy) }), "Move");
    const setX = (v) => (single ? setAll((p) => ({ ...p, x: v }), "Move") : moveFrame(v - x.value, 0));
    const setY = (v) => (single ? setAll((p) => ({ ...p, y: v }), "Move") : moveFrame(0, v - y.value));
    return section(
      "Transform",
      h(
        "div.field-grid",
        null,
        h("label.field-inline", null, h("span.label", null, "X"), numField({ value: x.value, step: 1, onCommit: setX, testId: "field-x" })),
        h("label.field-inline", null, h("span.label", null, "Y"), numField({ value: y.value, step: 1, onCommit: setY, testId: "field-y" })),
        h(
          "label.field-inline",
          null,
          h("span.label", null, "W"),
          numField({ value: w.value, mixed: w.mixed, min: 0.5, step: 1, onCommit: (v) => setAll((p) => ({ ...p, width: v }), "Resize"), testId: "field-w" }),
        ),
        h(
          "label.field-inline",
          null,
          h("span.label", null, "H"),
          numField({ value: hgt.value, mixed: hgt.mixed, min: 0.5, step: 1, onCommit: (v) => setAll((p) => ({ ...p, height: v }), "Resize"), testId: "field-h" }),
        ),
        h(
          "label.field-inline",
          null,
          h("span.label", null, "Rot"),
          numField({ value: rot.value, mixed: rot.mixed, digits: 1, step: 1, onCommit: (v) => setAll((p) => ({ ...p, rotation: round(normalizeDeg(v), 1) }), "Rotate"), testId: "field-rot" }),
        ),
        h("div.field-inline", null, h("span"), h("button.btn.btn-sm", { type: "button", title: "Set rotation to 0 (L)", onClick: () => ed.level(), disabled: !rot.mixed && Math.abs(rot.value || 0) < 0.01 }, icon("level"), "Level")),
      ),
      h(
        "div.row.row-wrap",
        { style: { gap: "4px" } },
        h("span.label", { style: { marginRight: "4px" } }, "Center on"),
        h("button.btn.btn-sm", { type: "button", onClick: () => ed.alignTo("stage") }, "Stage"),
        h("button.btn.btn-sm", { type: "button", onClick: () => ed.alignTo("blast") }, "Blast zone"),
        h("button.btn.btn-sm", { type: "button", onClick: () => ed.alignTo("base") }, "Base"),
      ),
      list.length > 1
        ? h(
            "div.row.row-wrap",
            { style: { gap: "4px" } },
            h("span.label", { style: { marginRight: "4px" } }, "Align"),
            [
              ["left", "Left", "⇤"],
              ["hcenter", "Horizontal centers", "⇹"],
              ["right", "Right", "⇥"],
              ["top", "Top", "⤒"],
              ["vcenter", "Vertical centers", "⇳"],
              ["bottom", "Bottom", "⤓"],
              ["hdistribute", "Distribute horizontally", "⫼"],
              ["vdistribute", "Distribute vertically", "☰"],
            ].map(([how, title, glyph]) => h("button.btn.btn-sm.btn-icon", { type: "button", title, "aria-label": title, onClick: () => ed.alignSelection(how) }, glyph)),
          )
        : null,
    );
  }

  // ---- surface section ----

  function surfaceSection(list, { draft = false } = {}) {
    const importedCount = list.reduce((count, piece) => count + (Array.isArray(piece.collisionKinds) ? piece.collisionKinds.length : 0), 0);
    const importedNote = importedCount ? h("p.section-note", { "data-testid": "imported-surface-types" }, `${plural(importedCount, "imported surface type")}. Preserved when saving; change types in-game.`) : null;
    const editable = list.filter((piece) => pieceHasSurface(piece, ed.catalog));
    if (!editable.length) {
      const decor = list.every((piece) => !pieceIsGameplay(piece, ed.catalog));
      const actors = list.every((piece) => pieceIsActor(piece, ed.catalog));
      return section("Surface", h("p.body", null, actors ? "Stage characters have effects, but no solid surface." : decor ? "These pieces have no solid surface." : "This piece keeps its native surface behavior."), importedNote);
    }
    const update = (fn, label) => (draft ? ed.updateDraft((piece) => ({ ...piece, surface: fn({ ...piece.surface }) })) : ed.updatePieces(editable.map((p) => p.id), (piece) => ({ ...piece, surface: fn({ ...piece.surface }) }), label));
    const toggle = (key, label, testId) => {
      const state = mixedBool(editable, (p) => p.surface?.[key]);
      return h(
        "button.toggle",
        {
          type: "button",
          role: "switch",
          "aria-checked": state,
          "data-testid": testId,
          onClick: () => {
            const next = state !== "true";
            update((surface) => ({ ...surface, [key]: next }), label);
          },
        },
        h("span", null, label),
        h("span.toggle-value", null, state === "mixed" ? "MIXED" : state === "true" ? "ON" : "OFF"),
      );
    };
    const material = mixedValue(editable, (p) => MATERIALS.findIndex((m) => m.id === (p.surface?.material || "native")));
    const materialSelect = h(
      "select.select.input-sm",
      {
        "data-testid": "field-material",
        onChange: (event) => update((surface) => ({ ...surface, material: event.target.value }), "Material"),
      },
      material.mixed ? h("option", { value: "", selected: true, disabled: true }, "Mixed") : null,
      MATERIALS.map((m) => h("option", { value: m.id, selected: !material.mixed && m.id === (editable[0].surface?.material || "native") }, m.label)),
    );
    const traction = mixedValue(editable, (p) => nearestTraction(p.surface?.traction ?? 1));
    const tractionValue = traction.mixed ? null : nearestTraction(traction.value ?? 1);
    const index = tractionValue === null ? -1 : TRACTION_LEVELS.indexOf(tractionValue);
    const meterWidth = tractionValue === null ? 0 : (index / (TRACTION_LEVELS.length - 1)) * 100;
    const setTraction = (value) => update((surface) => ({ ...surface, traction: value }), "Traction");
    return section(
      "Surface",
      importedNote,
      h("div.toggle-grid", null, toggle("dropThrough", "Drop-through", "toggle-drop"), toggle("techable", "Techable", "toggle-tech"), toggle("ledgeGrab", "Ledges", "toggle-ledges")),
      h("label.field-row", null, h("span.label", null, "Material"), materialSelect),
      h(
        "div.field-row",
        null,
        h("span.label", null, "Traction"),
        h(
          "div.traction",
          null,
          h("button.btn.btn-sm.btn-icon", { type: "button", "aria-label": "Lower traction", "data-testid": "traction-down", disabled: index <= 0, onClick: () => setTraction(stepTraction(tractionValue ?? 1, -1)) }, icon("minus")),
          h("span.traction-value.num", { "data-testid": "traction-value" }, tractionValue === null ? "Mixed" : `${fmtFixed(tractionValue, 2)}×`),
          h("button.btn.btn-sm.btn-icon", { type: "button", "aria-label": "Raise traction", "data-testid": "traction-up", disabled: index >= TRACTION_LEVELS.length - 1, onClick: () => setTraction(stepTraction(tractionValue ?? 1, 1)) }, icon("plus")),
        ),
      ),
      h("div.meter", null, h("span", { style: { width: `${meterWidth}%` } })),
      editable.length !== list.length ? h("p.section-note", null, `${list.length - editable.length} selected ${list.length - editable.length === 1 ? "piece has" : "pieces have"} no editable surface.`) : null,
    );
  }

  // ---- motion section ----

  function motionSection(piece) {
    const def = pieceDefinition(piece, ed.catalog);
    const editor = def?.motionEditor;
    if (!pieceIsGameplay(piece, ed.catalog) && !editor) return null;
    const motion = piece.motion;
    // Older documents keep their motion, but new routes belong to the
    // supported moving pieces instead of turning any library part into a mover.
    if (!editor && !motion) return null;
    const type = motion?.type || editor?.type;
    const points = motionPoints(motion);
    const editing = ed.motionEditing === piece.id;
    const setMotion = (next, label = "Motion") => ed.updatePieces([piece.id], (p) => ({ ...p, motion: next }), label);
    const patch = (fields, label = "Motion") => setMotion({ ...motion, ...fields }, label);
    const setPoint = (index, key, value) => patch({ points: points.map((p, i) => i === index ? { ...p, [key]: value } : p) }, "Route point");
    const pointFields = motion ? h("div.stack", { style: { gap: "4px" } },
      h("div.path-point", null, h("span.label", null, "Point"), h("span.label", null, "X offset"), h("span.label", null, "Y offset")),
      points.map((point, index) => h("div.path-point", null,
        h("span.label", null, String(index + 1)),
        numField({ value: point.dx, step: 1, min: -20000, max: 20000, onCommit: (v) => setPoint(index, "dx", v), testId: `path-${index}-dx` }),
        numField({ value: point.dy, step: 1, min: -20000, max: 20000, onCommit: (v) => setPoint(index, "dy", v), testId: `path-${index}-dy` }),
        type === "path" ? h("button.btn.btn-sm.btn-icon.btn-ghost", { type: "button", "aria-label": `Remove point ${index + 1}`, disabled: points.length <= 2, onClick: () => patch({ points: points.filter((_, i) => i !== index) }, "Remove route point") }, icon("close")) : null,
      )),
      type === "path" ? h("button.btn.btn-sm", {
        type: "button", disabled: points.length >= 4, "data-testid": "path-add",
        onClick: () => {
          const last = points.at(-1) || { dx: 0, dy: 0 };
          patch({ points: [...points, { dx: Math.min(20000, round(last.dx + 20)), dy: Math.min(20000, round(last.dy + 10)) }] }, "Add route point");
        },
      }, icon("plus"), "Add point") : null,
    ) : null;
    return section("Motion",
      h("div.row.row-between", null,
        h("span.label", null, type === "linear" ? "Two-point shuttle" : "Closed loop"),
        h("span.section-note.num", null, `${movingPieces(ed.doc).length} / ${MAX_MOVING_PIECES}`),
      ),
      !editor ? h("p.section-note", null, "Saved legacy motion. New moving pieces are Randall and Smashville Platform.") : null,
      h("button.btn.btn-sm", {
        type: "button", "data-testid": motion ? "motion-static" : "motion-enable",
        onClick: () => {
          ed.motionEditing = null;
          setMotion(motion ? null : createPieceFromDefinition(def, ed.doc, { x: piece.x, y: piece.y }).motion, motion ? "Stop motion" : "Enable motion");
        },
      }, motion ? "Stop motion" : "Enable motion"),
      pointFields,
      motion ? h("div.motion-timing", null,
        h("label.field-inline.field-inline-wide", null, h("span.label", null, "Cycle (seconds)"), numField({ value: motion.period / 60, digits: 3, step: 0.5, min: 2 / 60, max: 65535 / 60, onCommit: (v) => { const period = Math.max(2, Math.min(65535, Math.round(v * 60))); patch({ period, phase: Math.min(motion.phase, period - 1) }, "Cycle duration"); }, testId: "field-cycle" })),
        h("label.field-inline.field-inline-wide", null, h("span.label", null, "Start offset (s)"), numField({ value: motion.phase / 60, digits: 3, step: 0.5, min: 0, max: (motion.period - 1) / 60, onCommit: (v) => patch({ phase: Math.min(motion.period - 1, Math.round(v * 60)) }, "Start offset"), testId: "field-phase-seconds" })),
      ) : null,
      motion ? h("p.section-note", { "data-testid": "motion-start-offset-help" }, `Start offset skips that many seconds into the cycle when play begins.${type === "linear" ? " In a 4-second cycle, 1 second and 3 seconds both start halfway across, moving in opposite directions." : " Zero starts at point 1."}`) : null,
      motion ? h("div.row.wrap", null,
        h("button.btn.btn-sm", { type: "button", "aria-pressed": editing ? "true" : "false", "data-testid": "motion-edit-path", onClick: () => { ed.motionEditing = editing ? null : piece.id; ed.requestRender(); ed.refreshPanels(); ed.refreshPrompts(); } }, editing ? "Done editing path" : "Edit path on canvas"),
        h("button.btn.btn-sm", { type: "button", "aria-pressed": ed.motionPreview.playing ? "true" : "false", "data-testid": "motion-preview", onClick: () => ed.setMotionPreview(!ed.motionPreview.playing) }, icon(ed.motionPreview.playing ? "pause" : "play"), ed.motionPreview.playing ? "Stop preview" : "Preview motion"),
      ) : null,
      motion ? h("p.section-note", null, `${type === "linear" ? "One cycle goes from point 1 to point 2 and back." : "One cycle visits every point, then returns to point 1."} 60 frames = 1 second. Offsets use stage units from the piece's position. Move the piece to move its entire route; resizing changes only the piece.`) : null,
      editing ? h("p.section-note", { "data-testid": "motion-drag-hint" }, "Drag any numbered point. Choose Done editing path to move or resize the piece.") : null,
    );
  }

  // ---- selection sheet ----

  function selectionSheet(list) {
    const single = list.length === 1;
    const piece = list[0];
    const def = single ? pieceDefinition(piece, ed.catalog) : null;
    const anyHidden = list.some((p) => p.hidden);
    const kicker = single ? `${prettyName(def?.source?.stage || def?.source?.stageId || def?.source?.project || "Piece")} · ${def?.category || "surface"}` : "Selection";
    const title = single ? pieceName(piece, ed.catalog) : `${list.length} pieces`;
    return [
      sheet(
        kicker,
        title,
        h(
          "div.row.row-wrap",
          { style: { gap: "4px" } },
          single && def?.review ? h("span.badge", null, def.review.label) : null,
          single && pieceIsBase(piece, ed.catalog) ? h("span.badge.badge-amber", null, "Base") : null,
          anyHidden ? h("span.badge", null, "Hidden") : null,
          single && piece.kind === "block" && !def?.synthetic ? null : single && def?.synthetic ? h("span.badge", null, "Block") : null,
        ),
        single && def?.kind === "actor" ? h("p.section-note", null,
          def.id === "dream_land_whispy" ? "Background character. Whispy's breeze reaches the whole stage; moving him changes where he appears."
          : "Foreground hazard. Fighters caught in the tornado are lifted into the air. Edit its two-point route below.") :
          single && def?.hasMesh ? h("p.section-note", null, "Visual and collision move together.") : null,
        h(
          "div.row.action-row",
          null,
          h("button.btn.btn-sm", { type: "button", title: "Duplicate (⌘D)", "data-testid": "action-duplicate", onClick: () => ed.duplicateSelection() }, icon("copy"), "Duplicate"),
          h("button.btn.btn-sm", { type: "button", title: "Mirror copy about the base (M)", "data-testid": "action-mirror", onClick: () => ed.mirrorSelection() }, icon("mirror"), "Mirror"),
          h("button.btn.btn-sm", { type: "button", title: "Hide / show (H)", "data-testid": "action-hide", onClick: () => ed.toggleHidden() }, icon(anyHidden ? "eye" : "eyeOff"), anyHidden ? "Show" : "Hide"),
          h("button.btn.btn-sm.btn-danger", { type: "button", title: "Delete (⌫)", "data-testid": "action-delete", onClick: () => ed.deleteSelection() }, icon("trash")),
        ),
      ),
      transformSection(list),
      single && def?.kind !== "actor" ? section("Shape",
        h("p.section-note",{"data-testid":"shape-surface-note"},pieceBaseSurfacePolicy(piece,ed.catalog)
          ? "Reshape the top surface. The ledges and underside stay protected in both modes. Click along the top to add a point, then drag it."
          : "Reshape the whole piece. Click to add a point on the nearest outside edge, then drag it; artwork and collision stay together."),
        h("div.seg.seg-stretch", { role: "group", "aria-label": "Deformation behavior" },
          h("button", { type: "button", "data-testid": "shape-preserve", "aria-pressed": String(!ed.shapeStretch), class: !ed.shapeStretch ? "active" : "", onClick: () => ed.setShapeStretch(false) }, "Preserve"),
          h("button", { type: "button", "data-testid": "shape-stretch", "aria-pressed": String(ed.shapeStretch), class: ed.shapeStretch ? "active" : "", onClick: () => ed.setShapeStretch(true) }, "Stretch")),
        h("p.section-note", { "data-testid": "shape-behavior-note" }, ed.shapeStretch
          ? "Move only the selected point for intentional stretching. Protected base surfaces stay fixed."
          : "Other outline points stay fixed. Thin platforms keep their thickness as you bend them."),
        h("div.row",null,
          h("button.btn.btn-sm",{type:"button","data-testid":"shape-edit","aria-pressed":ed.tool==="reshape"?"true":"false",onClick:()=>ed.setTool(ed.tool==="reshape"?"select":"reshape")},ed.tool==="reshape"?"Done reshaping":"Reshape on canvas"),
          h("button.btn.btn-sm",{type:"button","data-testid":"shape-reset",disabled:!piece.shape && !(pieceBaseSurfacePolicy(piece,ed.catalog) && piece.collisionKinds?.length),onClick:()=>{ed.updatePieces([piece.id],p=>resetPieceShape(p,ed.catalog),"Reset shape");ed.shapeSelection=null;}},"Reset shape")),
        pieceBaseSurfacePolicy(piece,ed.catalog) ? h("p.section-note",null,"Reset Shape restores the original outline and automatic surface types.") : null,
        ed.tool === "reshape" ? h("button.btn.btn-sm", {
          type: "button", "data-testid": "shape-delete", title: "Delete selected point (⌫)",
          disabled: !Number.isInteger(ed.shapeSelection) || ed.shapeSelection < 4 || !piece.shape?.points[ed.shapeSelection],
          onClick: () => ed.deleteShapePoint(),
        }, icon("trash"), "Delete point") : null,
        ed.tool === "reshape" ? h("p.section-note", { "data-testid": "shape-delete-help" },
          ed.shapeSelection !== null && ed.shapeSelection < 4
            ? "The four original cage corners are required; move them or reset the shape."
            : "Select an added point, then Delete. Preserve removes a thin platform's whole bend, or hidden supports that block deletion. Undo restores it.") : null,
        h("p.section-note",{"data-testid":"shape-count"},`${piece.shape?.points.length||4} / 64 points · Motion stays separate.`),
      ) : null,
      surfaceSection(list),
      single ? motionSection(piece) : null,
    ];
  }

  // ---- draft sheet ----

  function draftSheet() {
    const draft = ed.draft;
    const def = draft.def;
    const piece = draft.piece;
    return [
      sheet(
        `Placing · ${prettyName(def.source?.stage || def.source?.stageId || def.source?.project || "Piece")}`,
        def.name,
        h("p.body", null, "Click on the canvas to place. Hold Shift to keep placing copies."),
        h("div.row", null, h("button.btn.btn-sm", { type: "button", onClick: () => ed.cancelDraft() }, "Back to library")),
      ),
      section(
        "Size",
        h(
          "div.field-grid",
          null,
          h("label.field-inline", null, h("span.label", null, "W"), numField({ value: piece.width, min: 0.5, onCommit: (v) => ed.updateDraft((p) => ({ ...p, width: v })), testId: "draft-w" })),
          h("label.field-inline", null, h("span.label", null, "H"), numField({ value: piece.height, min: 0.5, onCommit: (v) => ed.updateDraft((p) => ({ ...p, height: v })), testId: "draft-h" })),
          h("label.field-inline", null, h("span.label", null, "Rot"), numField({ value: piece.rotation, digits: 1, onCommit: (v) => ed.updateDraft((p) => ({ ...p, rotation: round(normalizeDeg(v), 1) })), testId: "draft-rot" })),
        ),
      ),
      surfaceSection([piece], { draft: true }),
    ];
  }

  // ---- bounds sheet ----

  function boundsSheet() {
    const doc = ed.doc;
    const target = ed.boundsTarget;
    const key = target === "camera" ? "cameraBounds" : "blastZone";
    const bounds = doc[key];
    const set = (patch) => ed.updateDoc((d) => ({ ...d, [key]: { ...d[key], ...patch } }), target === "camera" ? "Camera bounds" : "Blast zone", { merge: true });
    const cameraOutside = doc.cameraBounds.left < doc.blastZone.left || doc.cameraBounds.right > doc.blastZone.right || doc.cameraBounds.top > doc.blastZone.top || doc.cameraBounds.bottom < doc.blastZone.bottom;
    return [
      sheet(
        "Bounds",
        target === "camera" ? "Camera bounds" : "Blast zone",
        h(
          "div.seg.seg-stretch",
          { role: "group", "aria-label": "Bounds target" },
          [
            ["blast", "Blast zone"],
            ["camera", "Camera"],
          ].map(([id, label]) => h("button", { type: "button", "aria-pressed": target === id ? "true" : "false", "data-testid": `bounds-${id}`, onClick: () => { ed.boundsTarget = id; ed.refreshPanels(); ed.requestRender(); } }, label)),
        ),
        h("p.body", null, target === "camera" ? "How far the camera may travel. It must stay inside the blast zone." : "Fighters beyond this rectangle are KO'd. At least 25 × 25."),
      ),
      section(
        "Edges",
        h(
          "div.field-grid",
          null,
          h("label.field-inline", null, h("span.label", null, "L"), numField({ value: bounds.left, digits: 1, max: bounds.right - 25, onCommit: (v) => set({ left: v }), testId: "bounds-left" })),
          h("label.field-inline", null, h("span.label", null, "R"), numField({ value: bounds.right, digits: 1, min: bounds.left + 25, onCommit: (v) => set({ right: v }), testId: "bounds-right" })),
          h("label.field-inline", null, h("span.label", null, "T"), numField({ value: bounds.top, digits: 1, min: bounds.bottom + 25, onCommit: (v) => set({ top: v }), testId: "bounds-top" })),
          h("label.field-inline", null, h("span.label", null, "B"), numField({ value: bounds.bottom, digits: 1, max: bounds.top - 25, onCommit: (v) => set({ bottom: v }), testId: "bounds-bottom" })),
        ),
        h("dl.kv", null, h("dt", null, "Size"), h("dd", null, `${fmtFixed(bounds.right - bounds.left, 1)} × ${fmtFixed(bounds.top - bounds.bottom, 1)}`), h("dt", null, "Center"), h("dd", null, `${fmtFixed((bounds.left + bounds.right) / 2, 1)}, ${fmtFixed((bounds.top + bounds.bottom) / 2, 1)}`)),
        h("div.row", null, h("button.btn.btn-sm", { type: "button", "data-testid": "bounds-reset", onClick: () => ed.resetBounds(target) }, "Reset to saved"), h("button.btn.btn-sm.btn-ghost", { type: "button", onClick: () => ed.fitBlast() }, icon("fit"), "Fit blast zone")),
        cameraOutside ? h("div.status-strip.status-strip-error", { "data-testid": "camera-warning" }, icon("warn"), "Camera bounds extend outside the blast zone.") : null,
      ),
    ];
  }

  // ---- spawns sheet ----

  function spawnsSheet() {
    const doc = ed.doc;
    const sel = ed.spawnSelection;
    const rows = (group, list, prefix) =>
      list.map((point, index) =>
        h(
          "div.spawn-row",
          {
            "aria-selected": sel?.group === group && sel.index === index ? "true" : "false",
            "data-testid": `spawn-row-${prefix}${index + 1}`,
            onClick: (event) => {
              if (event.target.closest("input, button")) return;
              ed.spawnSelection = { group, index };
              ed.refreshPanels();
              ed.requestRender();
            },
          },
          h("span.spawn-label", null, `${prefix}${index + 1}`),
          numField({ value: point.x, digits: 1, onCommit: (v) => ed.updateDoc((d) => ({ ...d, [group === "spawn" ? "spawns" : "respawns"]: d[group === "spawn" ? "spawns" : "respawns"].map((p, i) => (i === index ? { ...p, x: v } : p)) }), "Move point", { merge: true }), testId: `${prefix}${index + 1}-x` }),
          numField({ value: point.y, digits: 1, onCommit: (v) => ed.updateDoc((d) => ({ ...d, [group === "spawn" ? "spawns" : "respawns"]: d[group === "spawn" ? "spawns" : "respawns"].map((p, i) => (i === index ? { ...p, y: v } : p)) }), "Move point", { merge: true }), testId: `${prefix}${index + 1}-y` }),
          h("button.btn.btn-sm.btn-icon.btn-ghost", { type: "button", title: "Reset to saved", "aria-label": `Reset ${prefix}${index + 1}`, onClick: () => ed.resetSpawn(group, index) }, icon("rotate")),
        ),
      );
    return [
      sheet("Player spawns", "Spawns and respawns", h("p.body", null, "Drag the markers on the canvas or edit the numbers. Initial spawns apply at the next fresh match; respawns after the next KO.")),
      section("Initial spawns", h("div.spawn-list", null, rows("spawn", doc.spawns, "P"))),
      section("Respawn points", h("div.spawn-list", null, rows("respawn", doc.respawns, "R"))),
    ];
  }

  // ---- stage sheet ----

  function musicSection() {
    const doc = ed.doc;
    const tracks = ed.ctx.data.music?.tracks || [];
    const playlist = Array.isArray(doc.music?.playlist) ? doc.music.playlist : [];
    const total = playlist.reduce((sum, item) => sum + (Number(item.weight) || 0), 0) || 1;
    const setPlaylist = (list) => ed.updateDoc((d) => ({ ...d, music: list.length ? { ...(d.music || {}), playlist: list } : null }), "Music");
    const trackName = (id) => tracks.find((track) => (track.id || track.track_id) === id)?.name || tracks.find((track) => (track.id || track.track_id) === id)?.title || id;
    return section(
      "Music",
      playlist.length
        ? h(
            "div.stack",
            { style: { gap: "4px" } },
            playlist.map((item, index) =>
              h(
                "div.track-row",
                null,
                h(
                  "select.select.input-sm",
                  { "aria-label": "Track", onChange: (event) => setPlaylist(playlist.map((t, i) => (i === index ? { ...t, track: event.target.value } : t))) },
                  tracks.map((track) => h("option", { value: track.id || track.track_id, selected: (track.id || track.track_id) === item.track }, track.name || track.title || track.id)),
                ),
                numField({ value: item.weight ?? 100, digits: 0, min: 1, max: 1000, step: 10, width: "56px", onCommit: (v) => setPlaylist(playlist.map((t, i) => (i === index ? { ...t, weight: Math.round(v) } : t))) }),
                h("span.num.faint", { style: { fontSize: "var(--fs-2xs)", width: "34px", textAlign: "right" } }, `${Math.round(((Number(item.weight) || 0) / total) * 100)}%`),
                h("button.btn.btn-sm.btn-icon.btn-ghost", { type: "button", title: "Preview", "aria-label": `Preview ${trackName(item.track)}`, onClick: () => previewMusic(item.track) }, icon("play")),
                h("button.btn.btn-sm.btn-icon.btn-ghost", { type: "button", "aria-label": "Remove track", onClick: () => setPlaylist(playlist.filter((_, i) => i !== index)) }, icon("close")),
              ),
            ),
          )
        : h("p.body", null, "Stage default music."),
      h(
        "div.row",
        null,
        h(
          "button.btn.btn-sm",
          { type: "button", disabled: !tracks.length || playlist.length >= MAX_PLAYLIST_TRACKS, "data-testid": "music-add", onClick: () => setPlaylist([...playlist, { track: tracks[0].id || tracks[0].track_id, weight: 100 }]) },
          icon("plus"),
          "Add track",
        ),
        playlist.length ? h("button.btn.btn-sm.btn-ghost", { type: "button", onClick: () => setPlaylist([]) }, "Use stage default") : null,
      ),
    );
  }

  function stageSheet() {
    const doc = ed.doc;
    const moving = movingPieces(doc).length;
    const issues = [...ed.issues, ...(ed.serverIssues || [])];
    const runtime = ed.runtime;
    return [
      sheet(
        "Stage",
        doc.name,
        h("p.body", null, "Nothing selected. Click a piece to edit it, or press A to add one."),
      ),
      section(
        "Setup",
        h(
          "label.field-row",
          null,
          h("span.label", null, "Base"),
          h(
            "select.select.input-sm",
            { "data-testid": "field-base", onChange: (event) => ed.updateDoc((d) => ({ ...d, baseStage: event.target.value, environment: { ...d.environment, sourceStage: event.target.value } }), "Base stage") },
            BASE_STAGES.map((base) => h("option", { value: base.id, selected: base.id === doc.baseStage }, base.label)),
          ),
        ),
        h(
          "label.field",
          null,
          h("span.label", null, "Notes"),
          h("textarea.textarea", { rows: 2, placeholder: "Notes for yourself", value: doc.description, onChange: (event) => ed.updateDoc((d) => ({ ...d, description: event.target.value }), "Notes", { merge: true }) }),
        ),
        h(
          "div.stats-row",
          null,
          h("div.stat", null, h("span.stat-value", { "data-testid": "stat-pieces" }, `${doc.pieces.length} / ${MAX_PIECES}`), h("span.stat-label", null, "Pieces")),
          h("div.stat", null, h("span.stat-value", null, `${moving} / ${MAX_MOVING_PIECES}`), h("span.stat-label", null, "Moving")),
          h("div.stat", null, h("span.stat-value", null, `${fmtFixed(doc.blastZone.right - doc.blastZone.left, 0)}×${fmtFixed(doc.blastZone.top - doc.blastZone.bottom, 0)}`), h("span.stat-label", null, "Blast zone")),
        ),
        h(
          "div.row",
          null,
          h("button.btn.btn-sm", { type: "button", onClick: () => ed.setTool("bounds") }, icon("bounds"), "Bounds"),
          h("button.btn.btn-sm", { type: "button", onClick: () => ed.setTool("spawns") }, icon("spawn"), "Spawns"),
          h("button.btn.btn-sm", { type: "button", onClick: () => ed.setTool("add") }, icon("plus"), "Add piece"),
        ),
      ),
      issues.length
        ? section(
            "Problems",
            h(
              "div.stack",
              { style: { gap: "2px" } },
              issues.map((issue) =>
                h(
                  "button.issue",
                  {
                    type: "button",
                    onClick: () => {
                      if (issue.pieceId) {
                        ed.setTool("select");
                        ed.select([issue.pieceId]);
                      } else if (issue.target === "bounds") ed.setTool("bounds");
                      else if (issue.target === "spawns") ed.setTool("spawns");
                    },
                  },
                  h("span.issue-code", null, issue.code || "issue"),
                  h("span", null, issue.message),
                ),
              ),
            ),
          )
        : null,
      musicSection(),
      section(
        "Icon",
        h(
          "div.icon-row",
          null,
          ed.entry.stage_photo ? stagePhoto(ed.entry.stage_photo, "icon-preview") : ed.entry.custom_icon && ed.entry.thumbnail
            ? h("img.icon-preview", { src: `${ed.entry.thumbnail}${ed.entry.thumbnail.includes("?") ? "&" : "?"}t=${Date.now()}`, alt: "" })
            : drawStageThumbnail(h("canvas.icon-preview", { "aria-hidden": "true" }), doc, ed.catalog, { width: 112, height: 84, api: ed.ctx.api }),
          h("div.stack", { style: { gap: "4px" } },
            ed.entry.stage_photo ? h("button.btn.btn-sm", { type: "button", onClick: () => ed.takePhoto() }, icon("image"), "Take photo…") : null,
            h("button.btn.btn-sm", { type: "button", onClick: () => ed.pickIcon?.() }, "Upload image…"),
            h("button.btn.btn-sm.btn-ghost", { type: "button", disabled: !ed.entry.custom_icon && !ed.entry.stage_photo, onClick: () => ed.resetIcon?.() }, ed.entry.stage_photo ? "Use automatic photo" : "Use generated")),
        ),
        h("p.section-note", null, ed.entry.stage_photo ? "The automatic photo frames the playable platforms. Take a photo in-game to choose your own view." : ed.entry.custom_icon ? "Custom icon, shown on the stage select screen." : "The stage select icon is generated from the stage layout when it builds."),
      ),
      section(
        "In-game edits",
        h(
          "p.body",
          { "data-testid": "runtime-status" },
          runtime?.management_supported === false ? runtime.management_note : runtime?.card_present
            ? runtime.has_saved_edits
              ? `${plural(runtime.record_count ?? 0, "saved edit")} on the memory card.`
              : "No saved edits on the memory card for this stage."
            : "No memory card found yet.",
        ),
        h("div.row", null, h("button.btn.btn-sm", { type: "button", "data-testid": "runtime-review", disabled: runtime?.management_supported === false, onClick: () => ed.openRuntimeEdits() }, icon("card"), "Review"), h("button.btn.btn-sm.btn-ghost", { type: "button", onClick: () => ed.loadRuntimeStatus() }, icon("rotate"), "Refresh")),
      ),
    ];
  }

  function syncMusicPreview() {
    if (!previewAudio) return;
    const showingStage = !ed.draft && ed.tool !== "bounds" && ed.tool !== "spawns" && !pieces().length;
    if (!showingStage || !ed.doc.music?.playlist?.some((item) => item.track === previewAudio.dataset.id)) stopMusicPreview();
  }

  function render() {
    if (destroyed) return;
    const list = pieces();
    let content;
    if (ed.draft) content = draftSheet();
    else if (ed.tool === "bounds") content = boundsSheet();
    else if (ed.tool === "spawns") content = spawnsSheet();
    else {
      content = list.length ? selectionSheet(list) : stageSheet();
    }
    replace(container, h("div.inspector-scroll", null, content));
  }

  return { render, syncMusicPreview, destroy() { destroyed = true; stopMusicPreview(); } };
}
