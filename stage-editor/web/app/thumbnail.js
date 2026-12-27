import { h } from "./dom.js";
// The installed application uses native stage photos. The source-only authoring
// workspace can still inspect a layout before a native game is configured.
import { fromSaved, pieceDefinition, pieceSegments, pieceIsGameplay, pieceIsActor, pieceRenderLayer } from "./stage-doc.js";
import { boundsSize, boundsCenter, unionBounds, boundsOfPoints } from "./geometry.js";

// A photo may change while Studio is in the background and the player presses
// F4. Refresh mounted cards on return without repainting them during every edit.
let photoRevision = 0;
export function invalidateStagePhotos() {
  photoRevision++;
}
export function refreshStagePhotos() {
  invalidateStagePhotos();
  for (const node of document.querySelectorAll("[data-stage-photo]")) {
    node.replaceWith(stagePhoto(node.dataset.stagePhoto, node.dataset.photoClass));
  }
}
// The embedded library gets a dedicated resume event *after* the game saves.
// Reloading on focus as well can occupy both render slots with obsolete photos.
if (new URLSearchParams(globalThis.location?.search).get("desktop") !== "1")
  globalThis.window?.addEventListener?.("focus", refreshStagePhotos);

// A first-time draft render can occupy a local HTTP connection for a while.
// Keep connections available for editing and only start work on visible cards.
const waitingPhotos = new Map();
let loadingPhotos = 0;
let scheduledPhotos = false;

function schedulePhotos() {
  if (!waitingPhotos.size || scheduledPhotos) return;
  scheduledPhotos = true;
  // Card creation and insertion are synchronous. Drain the queue as soon as
  // they finish, including when an occluded WKWebView suspends animation frames.
  queueMicrotask(() => {
    scheduledPhotos = false;
    for (const [box, start] of waitingPhotos) {
      if (!box.isConnected) {
        waitingPhotos.delete(box);
        continue;
      }
      if (loadingPhotos >= 2) break;
      const r = box.getBoundingClientRect();
      if (!r.width || !r.height || r.bottom < 0 || r.right < 0 ||
          r.top > window.innerHeight || r.left > window.innerWidth) continue;
      waitingPhotos.delete(box);
      loadingPhotos++;
      start();
    }
  });
}
globalThis.window?.addEventListener?.("scroll", schedulePhotos, { capture: true, passive: true });
globalThis.window?.addEventListener?.("resize", schedulePhotos);
globalThis.document?.addEventListener?.("visibilitychange", schedulePhotos);

export function stagePhoto(src, cssClass = "") {
  const box = h("span.stage-photo", { class: cssClass, dataset: { stagePhoto: src || "", photoClass: cssClass } });
  const status = h("span.stage-photo-status", null, src ? "Preparing photo…" : "No photo yet");
  box.append(status);
  if (src) {
    const url = new URL(src, location.href);
    if (url.origin !== location.origin) return box;
    url.searchParams.set("view", String(photoRevision));
    waitingPhotos.set(box, () => {
      const finish = () => { loadingPhotos--; schedulePhotos(); };
      const image = h("img", { alt: "", decoding: "async",
        onLoad: () => { status.remove(); finish(); },
        onError: () => { image.remove(); status.textContent = "Photo unavailable"; finish(); },
      });
      image.src = url.href;
      box.append(image);
    });
    schedulePhotos();
  }
  return box;
}

const COLORS = {
  ink: "#081418",
  floor: "#e7f7ff",
  platform: "#84dfe7",
  wall: "#5a928c",
  actor: "#294347",
};

const docCache = new Map();
const meshCaches = new WeakMap();
const canvasDraws = new WeakMap();

// Use the same owned triangles and reference frame as the full editor. An
// actor's selection rectangle must never become a pretend platform in a card.
export function pieceMeshTriangles(piece, geometry) {
  const ref = geometry?.reference || {};
  const scaleX = piece.width / (Number(ref.width) || piece.width || 1);
  const scaleY = piece.height / (Number(ref.height) || piece.height || 1);
  const angle = ((piece.rotation || 0) - (Number(ref.rotation) || 0)) * Math.PI / 180;
  const c = Math.cos(angle), s = Math.sin(angle);
  return (geometry?.triangles || []).filter((tri) => tri.length >= 6).map((tri) => {
    const points = [0, 2, 4].map((i) => {
      const x = tri[i] * scaleX, y = tri[i + 1] * scaleY;
      return { x: piece.x + x * c - y * s, y: piece.y + x * s + y * c };
    });
    const [a, b, d] = points;
    if ((b.x - a.x) * (d.y - a.y) - (d.x - a.x) * (b.y - a.y) < 0) points.reverse();
    return points;
  });
}

export function invalidateThumbnail(slug) {
  docCache.delete(slug);
}

export async function stageDocument(api, catalog, slug) {
  if (!docCache.has(slug)) {
    docCache.set(
      slug,
      api
        .stage(slug)
        .then((result) => fromSaved(result.stage, { definitions: catalog.definitions }))
        .catch((error) => {
          docCache.delete(slug);
          throw error;
        }),
    );
  }
  return docCache.get(slug);
}

export function drawStageThumbnail(canvas, doc, catalog, options = {}) {
  const { width = 320, height = 240, api = null, actorGeometry = {} } = options;
  const drawToken = {};
  canvasDraws.set(canvas, drawToken);
  const actors = doc.pieces.filter((piece) => !piece.hidden && pieceIsActor(piece, catalog));
  const geometry = { ...actorGeometry };
  const pending = [];
  if (api) {
    if (!meshCaches.has(api)) meshCaches.set(api, new Map());
    const cache = meshCaches.get(api);
    for (const piece of actors) {
      const id = pieceDefinition(piece, catalog).id;
      if (!cache.has(id)) {
        const record = {};
        record.promise = api.geometry(id).then((data) => { record.data = data; }, () => { record.data = null; });
        cache.set(id, record);
      }
      const record = cache.get(id);
      if (record.data === undefined) pending.push(record.promise);
      else geometry[id] = record.data;
    }
    if (pending.length) Promise.all(pending).then(() => {
      if (canvas.isConnected && canvasDraws.get(canvas) === drawToken) drawStageThumbnail(canvas, doc, catalog, options);
    });
  }
  const meshes = actors.map((piece) => ({ piece, triangles: pieceMeshTriangles(piece, geometry[pieceDefinition(piece, catalog).id]) }));
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = COLORS.ink;
  ctx.fillRect(0, 0, width, height);
  const terrain = doc.pieces.filter((piece) => !piece.hidden && pieceIsGameplay(piece, catalog))
    .map((piece) => ({ piece, segments: pieceSegments(piece, catalog) }));
  // Frame the actual segments. An imported piece’s selection rectangle can be
  // much bigger than its playable outline, especially on uneven or rotated terrain.
  let bounds = boundsOfPoints(terrain.flatMap(({ segments }) => segments.flatMap(({ a, b }) => [a, b])));
  for (const mesh of meshes) {
    if (mesh.triangles.length) bounds = unionBounds(bounds, boundsOfPoints(mesh.triangles.flat()));
  }
  if (!bounds) return canvas;
  const size = boundsSize(bounds);
  const zoom = Math.min(width * 0.82 / Math.max(size.width, 1), height * 0.72 / Math.max(size.height, 1));
  const center = boundsCenter(bounds);
  const sx = (x) => width / 2 + (x - center.x) * zoom;
  const sy = (y) => height / 2 - (y - center.y) * zoom;

  function drawActors(layer) {
    for (const { piece, triangles } of meshes) {
      if (!triangles.length || pieceRenderLayer(piece, catalog) !== layer) continue;
      ctx.beginPath();
      for (const points of triangles) {
        points.forEach((p, i) => i === 0 ? ctx.moveTo(sx(p.x), sy(p.y)) : ctx.lineTo(sx(p.x), sy(p.y)));
        ctx.closePath();
      }
      ctx.fillStyle = COLORS.actor;
      ctx.fill();
    }
  }
  drawActors(0);
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  for (const { piece, segments } of terrain) {
    for (const { a, b, direction } of segments) {
      const floor = direction === "floor";
      ctx.strokeStyle = floor ? (piece.surface?.dropThrough ? COLORS.platform : COLORS.floor) : COLORS.wall;
      ctx.lineWidth = Math.max(1, width / (floor ? 100 : 170));
      ctx.beginPath();
      ctx.moveTo(sx(a.x), sy(a.y));
      ctx.lineTo(sx(b.x), sy(b.y));
      ctx.stroke();
    }
  }
  drawActors(2);
  return canvas;
}

// Documents resolve after their cards are mounted. A dismissed chooser must
// never paint into a later view.
export function mountDocumentThumbnail(canvas, api, catalog, document, options) {
  document.then((doc) => {
    if (canvas.isConnected) drawStageThumbnail(canvas, doc, catalog, { ...options, api });
  }).catch(() => {
    if (!canvas.isConnected) return;
    const caption = window.document.createElement("span");
    caption.className = "preview-unavailable";
    caption.textContent = "Preview unavailable";
    canvas.replaceWith(caption);
  });
  return canvas;
}

export function mountThumbnail(canvas, api, catalog, slug, options) {
  return mountDocumentThumbnail(canvas, api, catalog, stageDocument(api, catalog, slug), options);
}
