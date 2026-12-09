// The library drawer: piece tiles (cyan silhouettes on ink, like the in-game catalog)
// with search, Common/All scope, categories, favorites, recents, and a fact strip;
// plus the Pieces tab listing the stage's pieces in draw order.

import { h, replace, icon, iconButton, fmtFixed, prettyName } from "../dom.js";
import { CATEGORY_TABS } from "../catalog.js";
import { pieceDefinition, pieceName, pieceIsGameplay, pieceIsActor, pieceRenderLayer } from "../stage-doc.js";

const TILE_W = 104;
const TILE_H = 60;

export function createLibrary(container, ed, { onToggle } = {}) {
  const state = { tab: "all", scope: "common", query: "", focus: null };
  let searchInput = null;
  let tilesEl = null;
  let factEl = null;
  const tileCanvases = new Map();

  function hostStageId() {
    const imported = ed.doc.extra?.importedStage;
    return imported?.assetId || imported?.stageId || ed.doc.extra?.sourceManifest?.stageId || "";
  }

  // ---- silhouettes ----

  function drawTile(canvas, def) {
    const ctx = canvas.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    canvas.width = TILE_W * dpr;
    canvas.height = TILE_H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, TILE_W, TILE_H);
    const block = def.block || {};
    const refWidth = Number(def.collisionReference?.width) || Number(block.width) || 10;
    const refHeight = Number(def.collisionReference?.height) || Number(block.height) || 2;
    const geometry = ed.geometry.get(def);
    const segments = Array.isArray(def.collisionSegments) ? def.collisionSegments : [];
    // bounds in reference units
    let left = -refWidth / 2;
    let right = refWidth / 2;
    let bottom = -refHeight / 2;
    let top = refHeight / 2;
    const include = (x, y) => {
      if (x < left) left = x;
      if (x > right) right = x;
      if (y < bottom) bottom = y;
      if (y > top) top = y;
    };
    for (const segment of segments) {
      const from = Array.isArray(segment.from) ? segment.from : [segment.from?.x, segment.from?.y];
      const to = Array.isArray(segment.to) ? segment.to : [segment.to?.x, segment.to?.y];
      include(Number(from[0]) || 0, Number(from[1]) || 0);
      include(Number(to[0]) || 0, Number(to[1]) || 0);
    }
    if (geometry.status === "ready" && geometry.bounds) {
      include(geometry.bounds.left, geometry.bounds.bottom);
      include(geometry.bounds.right, geometry.bounds.top);
    }
    const pad = 8;
    const scale = Math.min((TILE_W - pad * 2) / Math.max(right - left, 0.5), (TILE_H - pad * 2) / Math.max(top - bottom, 0.5));
    const cx = (left + right) / 2;
    const cy = (bottom + top) / 2;
    const sx = (x) => TILE_W / 2 + (x - cx) * scale;
    const sy = (y) => TILE_H / 2 - (y - cy) * scale;
    const matrix = new DOMMatrix([scale, 0, 0, -scale, TILE_W / 2 - cx * scale, TILE_H / 2 + cy * scale]);
    if (geometry.status === "ready" && (geometry.path || geometry.outlinePath)) {
      const path = new Path2D();
      path.addPath(geometry.path || geometry.outlinePath, matrix);
      ctx.fillStyle = "rgba(126, 239, 234, 0.28)";
      ctx.fill(path);
      if (geometry.outlinePath) {
        const outline = new Path2D();
        outline.addPath(geometry.outlinePath, matrix);
        ctx.strokeStyle = "#7eefea";
        ctx.lineWidth = 1.5;
        ctx.lineJoin = "round";
        ctx.stroke(outline);
      }
    } else if (!segments.length) {
      ctx.fillStyle = "rgba(126, 239, 234, 0.18)";
      ctx.fillRect(sx(-refWidth / 2), sy(refHeight / 2), refWidth * scale, refHeight * scale);
    }
    ctx.strokeStyle = "#7eefea";
    ctx.lineWidth = 2;
    ctx.lineCap = "round";
    if (segments.length) {
      for (const segment of segments) {
        const from = Array.isArray(segment.from) ? segment.from : [segment.from?.x, segment.from?.y];
        const to = Array.isArray(segment.to) ? segment.to : [segment.to?.x, segment.to?.y];
        ctx.beginPath();
        ctx.moveTo(sx(Number(from[0]) || 0), sy(Number(from[1]) || 0));
        ctx.lineTo(sx(Number(to[0]) || 0), sy(Number(to[1]) || 0));
        ctx.stroke();
      }
    } else if (def.kind === "gameplay") {
      const category = def.category || "surface";
      ctx.beginPath();
      if (category === "wall") {
        ctx.moveTo(sx(0), sy(-refHeight / 2));
        ctx.lineTo(sx(0), sy(refHeight / 2));
      } else {
        ctx.moveTo(sx(-refWidth / 2), sy(refHeight / 2));
        ctx.lineTo(sx(refWidth / 2), sy(refHeight / 2));
      }
      ctx.stroke();
      if (block.dropThrough) {
        ctx.setLineDash([4, 4]);
        ctx.strokeStyle = "#0c1319";
        ctx.stroke();
        ctx.setLineDash([]);
      }
    }
  }

  function refreshTiles() {
    for (const [id, canvas] of tileCanvases) {
      const def = ed.catalog.definition(id);
      if (def && canvas.isConnected) drawTile(canvas, def);
    }
  }

  // ---- facts ----

  function factsFor(def) {
    if (!def) return null;
    const block = def.block || {};
    const gameplay = def.kind === "gameplay";
    const type = def.kind === "actor" ? "Stage character" : !gameplay ? "Decor" : block.dropThrough ? "Drop" : "Solid";
    const ledges = gameplay && block.ledgeGrab ? "2 ledges" : gameplay ? "No ledges" : "";
    const traction = block.traction !== undefined && block.traction !== null ? `${fmtFixed(block.traction, 2)}×` : "1.00×";
    return { type, ledges, material: gameplay ? String(block.material || "native") : "", traction: gameplay ? traction : "", source: prettyName(def.source?.stage || def.source?.stageId || def.source?.project || ""), review: def.review };
  }

  function renderFacts(def) {
    const facts = factsFor(def);
    if (!facts) {
      replace(factEl, h("span.faint", null, "Hover a piece for details"));
      return;
    }
    replace(
      factEl,
      h("div.fact-name.truncate", null, def.name),
      h(
        "div.fact-row",
        null,
        h("span.cyan", null, facts.type),
        facts.ledges ? h("span", null, facts.ledges) : null,
        h("span", null, facts.material),
        h("span.num", null, facts.traction),
      ),
      h(
        "div.fact-row.fact-row-muted",
        null,
        h("span.truncate", null, facts.source),
        facts.review ? h("span.badge", null, facts.review.label) : null,
      ),
    );
  }

  // ---- library tab ----

  function renderLibraryTab(body) {
    const catalog = ed.catalog;
    searchInput = h("input.input.input-sm", {
      type: "search",
      placeholder: "Search pieces",
      value: state.query,
      "aria-label": "Search pieces",
      "data-testid": "library-search",
      onInput: (event) => {
        state.query = event.target.value;
        renderTiles();
      },
      onKeydown: (event) => {
        if (event.key === "Escape") {
          event.target.value = "";
          state.query = "";
          renderTiles();
          event.target.blur();
        }
      },
    });
    const scope = h(
      "div.seg.seg-stretch",
      { role: "group", "aria-label": "Scope" },
      ["common", "all"].map((id) =>
        h(
          "button",
          { type: "button", "aria-pressed": state.scope === id ? "true" : "false", "data-testid": `scope-${id}`, onClick: () => { state.scope = id; render(); } },
          id === "common" ? "Common" : "All pieces",
        ),
      ),
    );
    const counts = catalog.counts({ scope: state.scope, hostStageId: hostStageId() });
    const tabs = h(
      "div.cat-tabs",
      { role: "tablist" },
      CATEGORY_TABS.filter((tab) => counts[tab.id] || ["all", "recent", "favorites", state.tab].includes(tab.id)).map((tab) =>
        h(
          "button.cat-tab",
          { type: "button", role: "tab", "aria-selected": state.tab === tab.id ? "true" : "false", "data-testid": `cat-${tab.id}`, onClick: () => { state.tab = tab.id; render(); } },
          tab.label,
          h("span.cat-count", null, String(counts[tab.id] ?? 0)),
        ),
      ),
    );
    tilesEl = h("div.tiles", { "data-testid": "library-tiles" });
    factEl = h("div.fact-strip", { "data-testid": "fact-strip" });
    replace(body, h("div.library-controls", null, searchInput, scope), tabs, tilesEl, factEl);
    renderTiles();
    renderFacts(state.focus ? catalog.definition(state.focus) : null);
  }

  function renderTiles() {
    const catalog = ed.catalog;
    const entries = catalog.filter({ tab: state.tab, scope: state.scope, query: state.query, hostStageId: hostStageId() });
    tileCanvases.clear();
    if (!entries.length) {
      replace(
        tilesEl,
        h(
          "div.empty",
          null,
          h("p.title.title-sm", null, state.tab === "favorites" ? "No favorites yet" : state.tab === "recent" ? "Nothing used yet" : "No pieces match"),
          h("p", null, state.tab === "favorites" ? "Hover a tile and press the star." : state.query ? "Try another search." : "Switch to all pieces."),
        ),
      );
      return;
    }
    replace(
      tilesEl,
      entries.map((entry) => {
        const def = entry.def;
        const canvas = h("canvas.tile-canvas", { width: TILE_W, height: TILE_H, "aria-hidden": "true" });
        tileCanvases.set(def.id, canvas);
        drawTile(canvas, def);
        const favorite = catalog.isFavorite(def.id);
        const tile = h(
          "div.tile",
          {
            "data-id": def.id,
            "data-testid": `tile-${def.id}`,
            onMouseenter: () => {
              state.focus = def.id;
              renderFacts(def);
            },
          },
          h(
            "button.tile-body",
            {
              type: "button",
              title: def.name,
              "aria-label": `Add ${def.name}`,
              onFocus: () => {
                state.focus = def.id;
                renderFacts(def);
              },
              onClick: () => ed.startDraft(def),
            },
            canvas,
            h("span.tile-name", null, def.name.replace(/ \(Portable\)$/i, "")),
          ),
          h(
            `button.tile-fav${favorite ? ".tile-fav-on" : ""}`,
            {
              type: "button",
              title: favorite ? "Remove from favorites" : "Add to favorites",
              "aria-pressed": favorite ? "true" : "false",
              "data-testid": "tile-fav",
              onClick: (event) => {
                event.stopPropagation();
                const on = catalog.toggleFavorite(def.id);
                event.currentTarget.classList.toggle("tile-fav-on", on);
                event.currentTarget.setAttribute("aria-pressed", on ? "true" : "false");
                if (state.tab === "favorites") renderTiles();
              },
            },
            icon("star"),
          ),
        );
        return tile;
      }),
    );
  }

  // ---- pieces tab ----

  let dragState = null;

  function renderPiecesTab(body) {
    const doc = ed.doc;
    const selected = new Set(ed.selection);
    const rows = [...doc.pieces].sort((a, b) => pieceRenderLayer(a, ed.catalog) - pieceRenderLayer(b, ed.catalog)).reverse().map((piece) => {
      const def = pieceDefinition(piece, ed.catalog);
      const gameplay = pieceIsGameplay(piece, ed.catalog);
      return h(
        "div.piece-row",
        {
          "data-id": piece.id,
          "data-testid": `piece-row-${piece.id}`,
          "aria-selected": selected.has(piece.id) ? "true" : "false",
          "data-hidden": piece.hidden ? "true" : "false",
          onPointerdown: (event) => startRowDrag(event, piece.id),
          onClick: (event) => {
            if (event.target.closest("button")) return;
            ed.setTool("select");
            if (event.shiftKey) ed.select(selected.has(piece.id) ? ed.selection.filter((id) => id !== piece.id) : [...ed.selection, piece.id]);
            else ed.select([piece.id]);
          },
          onDblclick: () => {
            ed.select([piece.id]);
            ed.fitSelection();
          },
        },
        h(
          "button.piece-eye",
          {
            type: "button",
            title: piece.hidden ? "Show" : "Hide",
            "aria-pressed": piece.hidden ? "true" : "false",
            onClick: () => {
              const keep = ed.selection;
              ed.selection = [piece.id];
              ed.toggleHidden();
              ed.select(keep);
            },
          },
          icon(piece.hidden ? "eyeOff" : "eye"),
        ),
        h("span.piece-name.truncate", null, pieceName(piece, ed.catalog)),
        h(
          "span.piece-glyphs",
          null,
          pieceIsActor(piece, ed.catalog) ? h("span.piece-glyph.cyan", { title: "Stage character", "aria-label": "Stage character" }, "★") : !gameplay ? h("span.piece-glyph.faint", { title: "Decorative" }, "D") : null,
          gameplay && piece.surface?.dropThrough ? h("span.piece-glyph", { title: "Drop-through" }, "↓") : null,
          gameplay && piece.surface?.ledgeGrab ? h("span.piece-glyph.cyan", { title: "Ledges" }, "●") : null,
          gameplay && piece.surface?.techable === false ? h("span.piece-glyph.red", { title: "Not techable" }, "◆") : null,
          piece.motion ? h("span.piece-glyph.cyan", { title: "Moving" }, "↔") : null,
          def?.category === "base" ? h("span.piece-glyph.amber", { title: "Base" }, "◆") : null,
        ),
      );
    });
    replace(
      body,
      h("div.pieces-head", null, h("span.label", null, `${doc.pieces.length} pieces`), h("span.faint", { style: { fontSize: "var(--fs-2xs)" } }, "Top draws on top · reorder within a layer")),
      h("div.pieces-list", { "data-testid": "pieces-list" }, rows.length ? rows : h("div.empty", null, "No pieces yet. Open the library to add some.")),
    );
  }

  function startRowDrag(event, id) {
    if (event.button !== 0 || event.target.closest("button")) return;
    const startY = event.clientY;
    dragState = { id, active: false, target: null, after: false };
    const list = container.querySelector(".pieces-list");
    const onMove = (moveEvent) => {
      if (!dragState) return;
      if (!dragState.active) {
        if (Math.abs(moveEvent.clientY - startY) < 5) return;
        dragState.active = true;
      }
      const under = document.elementFromPoint(moveEvent.clientX, moveEvent.clientY)?.closest?.(".piece-row");
      list?.querySelectorAll(".piece-row[data-drop]").forEach((row) => delete row.dataset.drop);
      const source = ed.doc.pieces.find((piece) => piece.id === id);
      const target = ed.doc.pieces.find((piece) => piece.id === under?.dataset.id);
      if (under && source && target && under.dataset.id !== id && pieceRenderLayer(source, ed.catalog) === pieceRenderLayer(target, ed.catalog)) {
        const rect = under.getBoundingClientRect();
        dragState.target = under.dataset.id;
        dragState.after = moveEvent.clientY > rect.top + rect.height / 2;
        under.dataset.drop = dragState.after ? "after" : "before";
      } else dragState.target = null;
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      const stateNow = dragState;
      dragState = null;
      list?.querySelectorAll(".piece-row[data-drop]").forEach((row) => delete row.dataset.drop);
      if (!stateNow?.active || !stateNow.target) return;
      // Within a render layer, the list is reversed (top = last drawn).
      const order = ed.doc.pieces.map((piece) => piece.id);
      const from = order.indexOf(id);
      if (from < 0) return;
      order.splice(from, 1);
      let to = order.indexOf(stateNow.target);
      if (to < 0) return;
      // "after" in the reversed list means before in draw order
      if (!stateNow.after) to += 1;
      order.splice(to, 0, id);
      const byId = new Map(ed.doc.pieces.map((piece) => [piece.id, piece]));
      ed.commit("Reorder pieces", { ...ed.doc, pieces: order.map((pid) => byId.get(pid)) });
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  }

  // ---- shell ----

  function render() {
    const body = h("div.drawer-body");
    replace(
      container,
      h(
        "div.drawer-head",
        null,
        h(
          "div.tabs",
          { role: "tablist" },
          [
            ["library", "Library"],
            ["pieces", "Pieces"],
          ].map(([id, label]) =>
            h(
              "button.tab",
              { type: "button", role: "tab", "aria-selected": ed.drawerTab === id ? "true" : "false", "data-testid": `drawer-tab-${id}`, onClick: () => { ed.drawerTab = id; render(); } },
              label,
            ),
          ),
        ),
        iconButton("close", { title: "Hide library", small: true, onClick: onToggle }),
      ),
      body,
    );
    if (ed.drawerTab === "library") renderLibraryTab(body);
    else renderPiecesTab(body);
  }

  return {
    render,
    refreshTiles,
    focusSearch() {
      if (ed.drawerTab !== "library") {
        ed.drawerTab = "library";
        render();
      }
      requestAnimationFrame(() => searchInput?.focus());
    },
  };
}
