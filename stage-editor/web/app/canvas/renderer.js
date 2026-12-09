// Canvas renderer. Draws the stage the way the in-game editor draws it: silhouettes
// under white collision rails, cyan ledge discs, tech diamonds, amber selection with
// handles, red dashed blast bounds, cyan spawn rings. Rendering is batched with
// requestAnimationFrame; piece silhouettes are cached Path2D objects.

import { worldToScreen, obbCorners, cornerLocal, localToWorld, motionOffset, motionPoints, boundsCenter, rotatePoint } from "../geometry.js";
import { pieceDefinition, pieceSegments, pieceIsGameplay, pieceRenderLayer, pieceLongestFloor, pieceHasSurface, pieceIsBase, activeBaseFor, movingPieces, pieceShapeBounds, shapePointToWorld, shapeWorldToPoint, pieceDeformedBounds, pieceShapeVisibleControls, pieceBaseSurfacePolicy, projectPieceShapePoint } from "../stage-doc.js";
import { initialShape, shapeBoundaryEdges, SHAPE_MAX_POINTS, warpTriangles, warpSegment } from "../shape.js";
import { createShapeGeometryCache } from "./geometry-cache.js";

export const COLORS = {
  ink: "#070c10",
  panel: "#0c1319",
  white: "#f2f7f4",
  muted: "#a5b9bc",
  faint: "#5e7076",
  amber: "#ffd447",
  cyan: "#7eefea",
  green: "#66d68b",
  red: "#ec6465",
  purple: "#9878cb",
  silhouette: "#1a2631",
  silhouetteEdge: "#2d3d4b",
  decor: "#111922",
  decorEdge: "#1b2731",
  grid: "rgba(126, 239, 234, 0.05)",
  gridMajor: "rgba(126, 239, 234, 0.1)",
  axis: "rgba(242, 247, 244, 0.1)",
};

export const HANDLE_RADIUS = 5;
export const ROTATE_HANDLE_OFFSET = 26;
export const SPAWN_RADIUS = 9;

export function createRenderer(canvas, ed) {
  const ctx = canvas.getContext("2d");
  let scheduled = null;
  let destroyed = false;
  const screenPaths = new Map(); // piece id -> Path2D in device pixels (for picking)
  let lastHandles = [];
  let dpr = 1;
  const shapeGeometry = createShapeGeometryCache();

  function requestRender() {
    if (destroyed || scheduled !== null) return;
    scheduled = requestAnimationFrame(() => {
      scheduled = null;
      render();
    });
  }

  function resize() {
    if (destroyed) return;
    const rect = canvas.getBoundingClientRect();
    dpr = window.devicePixelRatio || 1;
    const width = Math.max(1, Math.round(rect.width));
    const height = Math.max(1, Math.round(rect.height));
    if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
    }
    ed.viewport = { width, height, dpr };
    requestRender();
  }

  const w2s = (x, y) => worldToScreen(ed.camera, ed.viewport, x, y);

  function pieceMatrix(piece, geometry) {
    const ref = geometry?.reference || pieceDefinition(piece, ed.catalog)?.collisionReference || { width: piece.width, height: piece.height, rotation: 0 };
    const refWidth = Number(ref.width) || piece.width || 1;
    const refHeight = Number(ref.height) || piece.height || 1;
    const sx = (piece.width / refWidth) * ed.camera.zoom;
    const sy = (piece.height / refHeight) * ed.camera.zoom;
    const rotation = ((piece.rotation || 0) - (Number(ref.rotation) || 0)) * (Math.PI / 180);
    const cos = Math.cos(rotation);
    const sin = Math.sin(rotation);
    const center = w2s(piece.x, piece.y);
    // local (x, y up) -> screen: translate(center) · rotate(-rot) · scale(sx, -sy)
    const a = cos * sx;
    const b = -sin * sx;
    const c = -sin * sy;
    const d = -cos * sy;
    return new DOMMatrix([a, b, c, d, center.x, center.y]);
  }

  function rectPath(piece) {
    const corners = obbCorners(piece).map((p) => w2s(p.x, p.y));
    const path = new Path2D();
    corners.forEach((p, i) => (i === 0 ? path.moveTo(p.x, p.y) : path.lineTo(p.x, p.y)));
    path.closePath();
    return { path, corners };
  }

  function drawPieceBody(piece, isDecor, alpha) {
    const def = pieceDefinition(piece, ed.catalog);
    let geometry = ed.geometry.get(def);
    if (piece.shape) geometry = warpedGeometry(piece, geometry, def);
    const fill = isDecor ? COLORS.decor : COLORS.silhouette;
    const edge = isDecor ? COLORS.decorEdge : COLORS.silhouetteEdge;
    ctx.globalAlpha = alpha;
    let screenPath = null;
    if (geometry.status === "ready" && (geometry.path || geometry.outlinePath)) {
      const matrix = pieceMatrix(piece, geometry);
      screenPath = new Path2D();
      screenPath.addPath(geometry.path || geometry.outlinePath, matrix);
      ctx.fillStyle = fill;
      ctx.fill(screenPath);
      ctx.lineWidth = 1;
      ctx.strokeStyle = fill;
      ctx.lineJoin = "round";
      ctx.stroke(screenPath); // hides anti-aliasing seams between triangles
      if (geometry.outlinePath) {
        const outline = new Path2D();
        outline.addPath(geometry.outlinePath, matrix);
        ctx.strokeStyle = edge;
        ctx.stroke(outline);
      }
    } else {
      const rect = rectPath(piece);
      screenPath = rect.path;
      ctx.fillStyle = fill;
      ctx.fill(screenPath);
      ctx.lineWidth = 1;
      ctx.strokeStyle = edge;
      ctx.stroke(screenPath);
      if (geometry.status === "loading") {
        ctx.setLineDash([3, 3]);
        ctx.strokeStyle = COLORS.faint;
        ctx.stroke(screenPath);
        ctx.setLineDash([]);
      }
    }
    ctx.globalAlpha = 1;
    screenPaths.set(piece.id, screenPath);
  }

  function warpedGeometry(piece, geometry, def) {
    const frame=pieceShapeBounds(piece,ed.catalog);
    const ref=geometry.reference || def?.collisionReference || {width:piece.width,height:piece.height,rotation:0};
    return shapeGeometry.get(piece, geometry, frame, ref, () => buildWarpedGeometry(piece, geometry, frame, ref));
  }

  function buildWarpedGeometry(piece, geometry, frame, ref) {
    const local=p=>{
      const q=rotatePoint(p[0]*piece.width/(ref.width||piece.width),p[1]*piece.height/(ref.height||piece.height),-(ref.rotation||0));
      return [(q.x-frame.left)/(frame.right-frame.left),(q.y-frame.bottom)/(frame.top-frame.bottom)];
    };
    const unpack=p=>[frame.left+p[0]*(frame.right-frame.left),frame.bottom+p[1]*(frame.top-frame.bottom)];
    const triangles=geometry.triangles?.length ? geometry.triangles : (!geometry.outline ? [
      [-ref.width/2,-ref.height/2,ref.width/2,-ref.height/2,ref.width/2,ref.height/2],
      [-ref.width/2,-ref.height/2,ref.width/2,ref.height/2,-ref.width/2,ref.height/2],
    ] : []);
    let path=null,outlinePath=null;
    if(triangles.length) {
      path=new Path2D();
      for(const t of warpTriangles(piece.shape,triangles.map(t=>[local(t.slice(0,2)),local(t.slice(2,4)),local(t.slice(4,6))].flat()))) {
        const a=unpack(t.slice(0,2)),b=unpack(t.slice(2,4)),c=unpack(t.slice(4,6));
        // Source faces may have either winding; normalize for silhouette union.
        const swap=(b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])<0;
        path.moveTo(...a);path.lineTo(...(swap?c:b));path.lineTo(...(swap?b:c));path.closePath();
      }
    }
    if(geometry.outline?.length) {
      outlinePath=new Path2D(); let first=true;
      for(let i=0;i<geometry.outline.length;i++) for(const [a,b] of warpSegment(piece.shape,local(geometry.outline[i]),local(geometry.outline[(i+1)%geometry.outline.length]))) {
        if(first) {outlinePath.moveTo(...unpack(a));first=false;} outlinePath.lineTo(...unpack(b));
      }
      outlinePath.closePath();
    }
    return {...geometry,status:"ready",path,outlinePath,reference:{width:piece.width,height:piece.height,rotation:0}};
  }

  function drawRail(a, b, { dashed = false, width = 3, color = COLORS.white, ticks = false, arrow = false, alpha = 1 }) {
    const sa = w2s(a.x, a.y);
    const sb = w2s(b.x, b.y);
    ctx.globalAlpha = alpha;
    // ink underlay
    ctx.lineCap = "round";
    ctx.strokeStyle = COLORS.ink;
    ctx.lineWidth = width + 3;
    ctx.setLineDash([]);
    ctx.beginPath();
    ctx.moveTo(sa.x, sa.y);
    ctx.lineTo(sb.x, sb.y);
    ctx.stroke();
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    if (dashed) ctx.setLineDash([8, 6]);
    ctx.beginPath();
    ctx.moveTo(sa.x, sa.y);
    ctx.lineTo(sb.x, sb.y);
    ctx.stroke();
    ctx.setLineDash([]);
    const mx = (sa.x + sb.x) / 2;
    const my = (sa.y + sb.y) / 2;
    const length = Math.hypot(sb.x - sa.x, sb.y - sa.y);
    if (ticks && length > 40) {
      const nx = -(sb.y - sa.y) / length;
      const ny = (sb.x - sa.x) / length;
      const tx = (sb.x - sa.x) / length;
      const ty = (sb.y - sa.y) / length;
      ctx.lineWidth = 2;
      for (const offset of [-7, 0, 7]) {
        const cx = mx + tx * offset;
        const cy = my + ty * offset;
        ctx.beginPath();
        ctx.moveTo(cx, cy);
        ctx.lineTo(cx + nx * 5, cy + ny * 5);
        ctx.stroke();
      }
    }
    if (arrow && length > 24) {
      // down-arrow under the middle of a drop-through rail
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.moveTo(mx, my + 11);
      ctx.lineTo(mx - 5, my + 4);
      ctx.lineTo(mx + 5, my + 4);
      ctx.closePath();
      ctx.fill();
      ctx.fillStyle = COLORS.ink;
      ctx.fillRect(mx - 1, my + 1, 2, 5);
    }
    ctx.globalAlpha = 1;
  }

  function drawDisc(x, y, radius, color, { ring = COLORS.ink, ringWidth = 3, hollow = false, dashed = false } = {}) {
    ctx.setLineDash(dashed ? [3, 3] : []);
    ctx.beginPath();
    ctx.arc(x, y, radius + ringWidth / 2, 0, Math.PI * 2);
    ctx.strokeStyle = ring;
    ctx.lineWidth = ringWidth;
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(x, y, radius, 0, Math.PI * 2);
    if (hollow) {
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.stroke();
    } else {
      ctx.fillStyle = color;
      ctx.fill();
    }
    ctx.setLineDash([]);
  }

  function drawDiamond(x, y, size, color, { slash = false } = {}) {
    ctx.beginPath();
    ctx.moveTo(x, y - size - 2);
    ctx.lineTo(x + size + 2, y);
    ctx.lineTo(x, y + size + 2);
    ctx.lineTo(x - size - 2, y);
    ctx.closePath();
    ctx.fillStyle = COLORS.ink;
    ctx.fill();
    ctx.beginPath();
    ctx.moveTo(x, y - size);
    ctx.lineTo(x + size, y);
    ctx.lineTo(x, y + size);
    ctx.lineTo(x - size, y);
    ctx.closePath();
    ctx.fillStyle = color;
    ctx.fill();
    if (slash) {
      ctx.strokeStyle = COLORS.ink;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(x - size * 0.6, y + size * 0.6);
      ctx.lineTo(x + size * 0.6, y - size * 0.6);
      ctx.stroke();
    }
  }

  function drawMarks(piece, alpha) {
    if (!ed.overlays.collision) return;
    if (!pieceIsGameplay(piece, ed.catalog)) return;
    const segments = pieceSegments(piece, ed.catalog);
    const drop = Boolean(piece.surface?.dropThrough);
    for (const segment of segments) {
      if (segment.direction === "floor") {
        drawRail(segment.a, segment.b, { dashed: drop, ticks: !drop, arrow: drop, width: 3, alpha });
      } else if (segment.direction === "ceiling") {
        drawRail(segment.a, segment.b, { width: 1.5, color: COLORS.muted, alpha });
      } else {
        drawRail(segment.a, segment.b, { width: 2, alpha });
      }
    }
    const floor = pieceLongestFloor(segments);
    if (floor && pieceHasSurface(piece, ed.catalog)) {
      ctx.globalAlpha = alpha;
      if (piece.surface?.ledgeGrab) {
        const sa = w2s(floor.a.x, floor.a.y);
        const sb = w2s(floor.b.x, floor.b.y);
        drawDisc(sa.x, sa.y, 4, COLORS.cyan);
        drawDisc(sb.x, sb.y, 4, COLORS.cyan);
      }
      const mid = w2s((floor.a.x + floor.b.x) / 2, (floor.a.y + floor.b.y) / 2);
      const techable = piece.surface?.techable !== false;
      drawDiamond(mid.x, mid.y - 14, 5, techable ? COLORS.amber : COLORS.red, { slash: !techable });
      ctx.globalAlpha = 1;
    }
  }

  function drawSelectionOutline(piece, color, { solid = false, width = 2 } = {}) {
    const corners = obbCorners(piece).map((p) => w2s(p.x, p.y));
    ctx.beginPath();
    corners.forEach((p, i) => (i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
    ctx.closePath();
    ctx.lineJoin = "round";
    ctx.strokeStyle = COLORS.ink;
    ctx.lineWidth = width + 3;
    ctx.setLineDash([]);
    ctx.stroke();
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    if (!solid) ctx.setLineDash([7, 5]);
    ctx.stroke();
    ctx.setLineDash([]);
    return corners;
  }

  function handlePositions(piece) {
    const result = [];
    for (const name of ["tl", "tr", "br", "bl", "t", "r", "b", "l"]) {
      const local = cornerLocal(piece, name);
      const world = localToWorld(piece, local.x, local.y);
      const screen = w2s(world.x, world.y);
      result.push({ name, x: screen.x, y: screen.y, kind: name.length === 2 ? "corner" : "edge" });
    }
    const top = localToWorld(piece, 0, piece.height / 2);
    const topScreen = w2s(top.x, top.y);
    const center = w2s(piece.x, piece.y);
    const dx = topScreen.x - center.x;
    const dy = topScreen.y - center.y;
    const length = Math.hypot(dx, dy) || 1;
    result.push({ name: "rotate", x: topScreen.x + (dx / length) * ROTATE_HANDLE_OFFSET, y: topScreen.y + (dy / length) * ROTATE_HANDLE_OFFSET, kind: "rotate", stemFrom: topScreen });
    return result;
  }

  function drawHandles(frame, { pinned = null, hot = null } = {}) {
    const handles = handlePositions(frame);
    for (const handle of handles) {
      if (handle.kind === "rotate") {
        ctx.strokeStyle = COLORS.ink;
        ctx.lineWidth = 3;
        ctx.beginPath();
        ctx.moveTo(handle.stemFrom.x, handle.stemFrom.y);
        ctx.lineTo(handle.x, handle.y);
        ctx.stroke();
        ctx.strokeStyle = COLORS.amber;
        ctx.lineWidth = 1;
        ctx.stroke();
        drawDisc(handle.x, handle.y, HANDLE_RADIUS, hot === "rotate" ? COLORS.white : COLORS.amber, { hollow: true });
      } else if (handle.kind === "corner") {
        if (pinned === handle.name) drawDisc(handle.x, handle.y, HANDLE_RADIUS + 2, COLORS.amber, { hollow: true });
        else drawDisc(handle.x, handle.y, HANDLE_RADIUS, hot === handle.name ? COLORS.white : COLORS.amber);
      } else {
        drawDisc(handle.x, handle.y, HANDLE_RADIUS - 1.5, hot === handle.name ? COLORS.white : COLORS.amber, { ringWidth: 2 });
      }
    }
    lastHandles = handles;
    return handles;
  }

  function drawBoundsRect(bounds, color, { dashed = true, handles = false, active = false, width = 1.5 } = {}) {
    const a = w2s(bounds.left, bounds.top);
    const b = w2s(bounds.right, bounds.bottom);
    ctx.strokeStyle = COLORS.ink;
    ctx.lineWidth = width + 2;
    ctx.setLineDash([]);
    ctx.strokeRect(a.x, a.y, b.x - a.x, b.y - a.y);
    ctx.strokeStyle = color;
    ctx.lineWidth = active ? width + 0.5 : width;
    ctx.setLineDash(dashed ? [10, 7] : []);
    ctx.strokeRect(a.x, a.y, b.x - a.x, b.y - a.y);
    ctx.setLineDash([]);
    if (!handles) return [];
    const mx = (a.x + b.x) / 2;
    const my = (a.y + b.y) / 2;
    const list = [
      { name: "tl", x: a.x, y: a.y },
      { name: "tr", x: b.x, y: a.y },
      { name: "br", x: b.x, y: b.y },
      { name: "bl", x: a.x, y: b.y },
      { name: "t", x: mx, y: a.y },
      { name: "b", x: mx, y: b.y },
      { name: "l", x: a.x, y: my },
      { name: "r", x: b.x, y: my },
    ];
    for (const handle of list) {
      drawDisc(handle.x, handle.y, handle.name.length === 2 ? HANDLE_RADIUS : HANDLE_RADIUS - 1.5, active ? color : COLORS.panel, { ring: active ? COLORS.ink : color, ringWidth: 2 });
    }
    return list;
  }

  function drawLabel(text, x, y, { color = COLORS.white, align = "center", size = 10, bg = COLORS.ink, mono = true, pad = 3 } = {}) {
    ctx.font = `600 ${size}px ${mono ? '"JetBrains Mono", monospace' : '"Chakra Petch", sans-serif'}`;
    ctx.textAlign = align;
    ctx.textBaseline = "middle";
    const width = ctx.measureText(text).width;
    const left = align === "center" ? x - width / 2 - pad : align === "left" ? x - pad : x - width - pad;
    ctx.fillStyle = bg;
    ctx.fillRect(left, y - size / 2 - pad, width + pad * 2, size + pad * 2);
    ctx.fillStyle = color;
    ctx.fillText(text, x, y + 0.5);
  }

  function drawSpawnMarker(point, label, { hollow = false, selected = false, dim = false }) {
    const s = w2s(point.x, point.y);
    const color = selected ? COLORS.amber : COLORS.cyan;
    ctx.globalAlpha = dim ? 0.55 : 1;
    drawDisc(s.x, s.y, SPAWN_RADIUS, color, { hollow: true, ringWidth: 3, dashed: hollow });
    // small cross below the ring (the in-game marker shows the exact point)
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(s.x - 4, s.y);
    ctx.lineTo(s.x + 4, s.y);
    ctx.moveTo(s.x, s.y - 4);
    ctx.lineTo(s.x, s.y + 4);
    ctx.stroke();
    drawLabel(label, s.x, s.y - SPAWN_RADIUS - 9, { color, size: 9 });
    ctx.globalAlpha = 1;
  }

  function drawGrid() {
    const { width, height } = ed.viewport;
    const zoom = ed.camera.zoom;
    const origin = w2s(0, 0);
    if (ed.overlays.grid) {
      const step = zoom >= 6 ? 5 : zoom >= 2 ? 10 : zoom >= 0.8 ? 25 : 50;
      const major = step * 5;
      const topLeft = { x: ed.camera.cx - width / 2 / zoom, y: ed.camera.cy + height / 2 / zoom };
      const startX = Math.floor(topLeft.x / step) * step;
      const startY = Math.ceil(topLeft.y / step) * step;
      ctx.lineWidth = 1;
      for (let x = startX; x <= topLeft.x + width / zoom; x += step) {
        const sx = Math.round(w2s(x, 0).x) + 0.5;
        ctx.strokeStyle = x % major === 0 ? COLORS.gridMajor : COLORS.grid;
        ctx.beginPath();
        ctx.moveTo(sx, 0);
        ctx.lineTo(sx, height);
        ctx.stroke();
      }
      for (let y = startY; y >= topLeft.y - height / zoom; y -= step) {
        const sy = Math.round(w2s(0, y).y) + 0.5;
        ctx.strokeStyle = y % major === 0 ? COLORS.gridMajor : COLORS.grid;
        ctx.beginPath();
        ctx.moveTo(0, sy);
        ctx.lineTo(width, sy);
        ctx.stroke();
      }
    }
    // origin crosshair
    ctx.strokeStyle = COLORS.axis;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(Math.round(origin.x) + 0.5, 0);
    ctx.lineTo(Math.round(origin.x) + 0.5, height);
    ctx.moveTo(0, Math.round(origin.y) + 0.5);
    ctx.lineTo(width, Math.round(origin.y) + 0.5);
    ctx.stroke();
  }

  function drawMotion(piece, { selected }) {
    const motion = piece.motion;
    if (!motion || motion.type === "static") return;
    const editing = selected && ed.motionEditing === piece.id;
    const points = motionPoints(motion).map((p) => w2s(piece.x + p.dx, piece.y + p.dy));
    ctx.setLineDash([5, 5]);
    ctx.strokeStyle = COLORS.cyan;
    ctx.lineWidth = selected ? 1.5 : 1;
    ctx.globalAlpha = selected ? 1 : 0.6;
    ctx.beginPath();
    points.forEach((p, i) => i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y));
    if (motion.type === "path") ctx.closePath();
    ctx.stroke();
    ctx.setLineDash([]);
    points.forEach((p, i) => {
      drawDisc(p.x, p.y, editing ? 6 : 3, COLORS.cyan, { hollow: !editing });
      drawLabel(String(i + 1), p.x, p.y - 12, { color: COLORS.cyan, size: 9 });
    });
    ctx.globalAlpha = 1;
    ctx.setLineDash([]);
  }

  function drawMotionGhost(piece) {
    const offset = motionOffset(piece.motion, ed.motionPreview.frame);
    const ghost = { ...piece, x: piece.x + offset.x, y: piece.y + offset.y };
    const corners = obbCorners(ghost).map((p) => w2s(p.x, p.y));
    ctx.beginPath();
    corners.forEach((p, i) => (i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
    ctx.closePath();
    ctx.fillStyle = "rgba(126, 239, 234, 0.25)";
    ctx.fill();
    ctx.strokeStyle = COLORS.cyan;
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }

  function render() {
    if (destroyed) return;
    const doc = ed.doc;
    if (!doc || !ed.viewport) return;
    const { width, height } = ed.viewport;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    // background haze
    ctx.fillStyle = COLORS.ink;
    ctx.fillRect(0, 0, width, height);
    const haze = ctx.createRadialGradient(width * 0.5, height * 0.45, 10, width * 0.5, height * 0.45, Math.max(width, height) * 0.7);
    haze.addColorStop(0, "rgba(152, 120, 203, 0.10)");
    haze.addColorStop(0.55, "rgba(60, 40, 110, 0.05)");
    haze.addColorStop(1, "rgba(7, 12, 16, 0)");
    ctx.fillStyle = haze;
    ctx.fillRect(0, 0, width, height);
    drawGrid();

    screenPaths.clear();
    const selection = new Set(ed.selection);
    const pieces = doc.pieces;
    const decor = pieces.filter((piece) => pieceRenderLayer(piece, ed.catalog) === 0);
    const foreground = pieces.filter((piece) => pieceRenderLayer(piece, ed.catalog) === 2);
    const gameplay = pieces.filter((piece) => pieceIsGameplay(piece, ed.catalog));
    // silhouettes are drawn opaque (alpha would reveal triangle seams); hidden pieces
    // are the only translucent bodies
    const bodyAlpha = (piece) => (piece.hidden ? 0.25 : 1);
    for (const piece of decor) drawPieceBody(piece, true, bodyAlpha(piece));
    for (const piece of gameplay) drawPieceBody(piece, false, bodyAlpha(piece));
    for (const piece of gameplay) drawMarks(piece, bodyAlpha(piece));
    for (const piece of foreground) drawPieceBody(piece, false, bodyAlpha(piece));

    // active base diamond
    const base = activeBaseFor(doc, ed.selection.length ? pieces.find((p) => p.id === ed.selection[0]) : null, ed.catalog);
    if (base) {
      const s = w2s(base.x, base.y);
      drawDiamond(s.x, s.y, 5, COLORS.amber);
    }

    // motion routes
    const showMotion = ed.overlays.motion;
    for (const piece of movingPieces(doc)) {
      const isSelected = selection.has(piece.id);
      if (isSelected || showMotion) drawMotion(piece, { selected: isSelected });
      if (ed.motionPreview.playing) drawMotionGhost(piece);
    }

    // bounds
    const boundsTool = ed.tool === "bounds";
    if (ed.overlays.bounds || boundsTool) {
      ed.boundsHandles = { blast: [], camera: [] };
      if (ed.overlays.cameraBounds || boundsTool) {
        ed.boundsHandles.camera = drawBoundsRect(doc.cameraBounds, COLORS.cyan, { handles: boundsTool, active: boundsTool && ed.boundsTarget === "camera", width: 1 });
      }
      ed.boundsHandles.blast = drawBoundsRect(doc.blastZone, COLORS.red, { handles: boundsTool, active: boundsTool && ed.boundsTarget === "blast" });
      if (boundsTool) {
        const blastLabel = w2s(doc.blastZone.left, doc.blastZone.top);
        drawLabel("BLAST ZONE", blastLabel.x + 4, blastLabel.y - 10, { color: COLORS.red, align: "left", mono: false });
        const cameraLabel = w2s(doc.cameraBounds.left, doc.cameraBounds.top);
        drawLabel("CAMERA", cameraLabel.x + 4, cameraLabel.y - 10, { color: COLORS.cyan, align: "left", mono: false });
      }
    }

    // spawns
    const spawnTool = ed.tool === "spawns";
    if (ed.overlays.spawns || spawnTool) {
      const sel = ed.spawnSelection;
      doc.respawns.forEach((point, index) => drawSpawnMarker(point, `R${index + 1}`, { hollow: true, selected: sel?.group === "respawn" && sel.index === index, dim: !spawnTool }));
      doc.spawns.forEach((point, index) => drawSpawnMarker(point, `P${index + 1}`, { selected: sel?.group === "spawn" && sel.index === index, dim: !spawnTool }));
    }

    // hover
    if (ed.hover && !selection.has(ed.hover) && ed.tool === "select" && !ed.gesture) {
      const piece = pieces.find((p) => p.id === ed.hover);
      if (piece) drawSelectionOutline(piece, COLORS.muted, { width: 1 });
    }

    // selection (hidden while the bounds or spawns tool owns the canvas)
    const gestureSolid = Boolean(ed.gesture && ["move", "resize", "rotate"].includes(ed.gesture.kind));
    let primaryFrame = null;
    const showSelection = ed.tool === "select" || ed.tool === "add";
    (showSelection ? ed.selection : []).forEach((id, index) => {
      const piece = pieces.find((p) => p.id === id);
      if (!piece) return;
      drawSelectionOutline(piece, index === 0 ? COLORS.amber : COLORS.cyan, { solid: gestureSolid });
      if (index === 0) primaryFrame = piece;
    });
    if (showSelection && ed.selection.length > 1) {
      const frame = ed.selectionFrame();
      if (frame) {
        drawSelectionOutline(frame, COLORS.amber, { width: 1, solid: gestureSolid });
        primaryFrame = frame;
      }
    }
    lastHandles = [];
    if (primaryFrame && ed.tool === "select" && ed.motionEditing !== primaryFrame.id) {
      drawHandles(primaryFrame, { pinned: ed.gesture?.kind === "resize" ? ed.gesture.pin : null, hot: ed.hotHandle });
    }

    // Explicit path editing keeps the first point from stealing ordinary
    // piece movement when it lies at the piece center.
    ed.motionHandles = [];
    if (ed.selection.length === 1 && ed.tool === "select" && ed.motionEditing === ed.selection[0]) {
      const piece = pieces.find((p) => p.id === ed.selection[0]);
      motionPoints(piece?.motion).forEach((p, index) => {
        const s = w2s(piece.x + p.dx, piece.y + p.dy);
        ed.motionHandles.push({ index, x: s.x, y: s.y });
      });
    }

    ed.shapeHandles=[];
    ed.shapeInsertion=null;
    if(ed.tool==="reshape" && ed.selection.length===1) {
      const piece=pieces.find(p=>p.id===ed.selection[0]);
      if(piece) {
        const shape=piece.shape||initialShape(), frame=pieceShapeBounds(piece,ed.catalog);
        const points=shape.points.map(p=>{const w=shapePointToWorld(piece,frame,p.slice(2));return w2s(w.x,w.y);});
        ctx.strokeStyle=COLORS.amber;ctx.lineWidth=1;ctx.globalAlpha=.55;
        if(pieceBaseSurfacePolicy(piece,ed.catalog)) {
          for(const line of pieceSegments(piece,ed.catalog).filter(line=>line.direction==='floor')) {
            const a=w2s(line.a.x,line.a.y),b=w2s(line.b.x,line.b.y);
            ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);ctx.stroke();
          }
        } else for(const [a,b] of shapeBoundaryEdges(shape)) {ctx.beginPath();ctx.moveTo(points[a].x,points[a].y);ctx.lineTo(points[b].x,points[b].y);ctx.stroke();}
        ctx.globalAlpha=1;
        const visible = new Set(pieceShapeVisibleControls(piece,ed.catalog,ed.shapeStretch));
        if (ed.gesture?.kind === "shape-point") visible.add(ed.gesture.index);
        points.forEach((p,index)=>{if(!visible.has(index)) return;drawDisc(p.x,p.y,index===ed.shapeSelection?7:5,index===ed.shapeSelection?COLORS.white:COLORS.amber);ed.shapeHandles.push({index,x:p.x,y:p.y});});
        if(ed.pointer && !ed.gesture && !shapeHandleAt(ed.pointer.x,ed.pointer.y)) {
          const target=shapeWorldToPoint(piece,frame,ed.screenToWorld(ed.pointer.x,ed.pointer.y));
          const projected=projectPieceShapePoint(piece,ed.catalog,target);
          if(projected && (projected.index!==null || shape.points.length<SHAPE_MAX_POINTS)) {
            const world=shapePointToWorld(piece,frame,projected.target),p=w2s(world.x,world.y);
            ed.shapeInsertion={x:p.x,y:p.y,index:projected.index};
            ctx.strokeStyle=COLORS.cyan;ctx.lineWidth=1;ctx.setLineDash([3,4]);ctx.globalAlpha=.7;
            ctx.beginPath();ctx.moveTo(ed.pointer.x,ed.pointer.y);ctx.lineTo(p.x,p.y);ctx.stroke();
            ctx.setLineDash([]);ctx.globalAlpha=1;ctx.lineWidth=2;
            ctx.beginPath();ctx.arc(p.x,p.y,8,0,Math.PI*2);ctx.stroke();
            if(projected.index===null) {
              ctx.beginPath();ctx.moveTo(p.x-4,p.y);ctx.lineTo(p.x+4,p.y);ctx.moveTo(p.x,p.y-4);ctx.lineTo(p.x,p.y+4);ctx.stroke();
            }
          }
        }
      }
    }

    // draft
    if (ed.draft) {
      const corners = obbCorners(ed.draft.piece).map((p) => w2s(p.x, p.y));
      ctx.beginPath();
      corners.forEach((p, i) => (i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
      ctx.closePath();
      ctx.fillStyle = "rgba(255, 212, 71, 0.16)";
      ctx.fill();
      ctx.strokeStyle = COLORS.amber;
      ctx.lineWidth = 2;
      ctx.stroke();
      const def = pieceDefinition(ed.draft.piece, ed.catalog);
      const geometry = ed.geometry.get(def);
      if (geometry.status === "ready" && (geometry.path || geometry.outlinePath)) {
        const matrix = pieceMatrix(ed.draft.piece, geometry);
        const path = new Path2D();
        path.addPath(geometry.path || geometry.outlinePath, matrix);
        ctx.fillStyle = "rgba(255, 212, 71, 0.22)";
        ctx.fill(path);
      }
      for (const segment of pieceSegments(ed.draft.piece, ed.catalog)) {
        if (segment.direction === "floor") drawRail(segment.a, segment.b, { dashed: Boolean(ed.draft.piece.surface?.dropThrough), color: COLORS.amber, width: 2 });
      }
    }

    // marquee
    if (ed.gesture?.kind === "marquee" && ed.gesture.rect) {
      const a = w2s(ed.gesture.rect.left, ed.gesture.rect.top);
      const b = w2s(ed.gesture.rect.right, ed.gesture.rect.bottom);
      ctx.fillStyle = "rgba(126, 239, 234, 0.14)";
      ctx.fillRect(a.x, a.y, b.x - a.x, b.y - a.y);
      ctx.strokeStyle = COLORS.cyan;
      ctx.lineWidth = 1;
      ctx.setLineDash([6, 4]);
      ctx.strokeRect(a.x + 0.5, a.y + 0.5, b.x - a.x, b.y - a.y);
      ctx.setLineDash([]);
    }

    // snap guides
    if (ed.gesture?.guides?.length) {
      ctx.strokeStyle = COLORS.cyan;
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 4]);
      for (const guide of ed.gesture.guides) {
        ctx.beginPath();
        if (guide.axis === "x") {
          const sx = Math.round(w2s(guide.value, 0).x) + 0.5;
          ctx.moveTo(sx, 0);
          ctx.lineTo(sx, height);
        } else {
          const sy = Math.round(w2s(0, guide.value).y) + 0.5;
          ctx.moveTo(0, sy);
          ctx.lineTo(width, sy);
        }
        ctx.stroke();
      }
      ctx.setLineDash([]);
    }

    // gesture readout
    if (ed.gesture?.readout && ed.pointer) {
      drawLabel(ed.gesture.readout, ed.pointer.x + 16, ed.pointer.y + 18, { align: "left", size: 11, pad: 5, color: COLORS.amber });
    }
  }

  // ---- picking helpers ----

  function pieceAt(sx, sy, { tolerance = 6 } = {}) {
    const doc = ed.doc;
    if (!doc) return null;
    const device = { x: sx * dpr, y: sy * dpr };
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const candidates = [];
    for (const piece of doc.pieces) {
      if (piece.hidden) continue;
      const path = screenPaths.get(piece.id);
      if (!path) continue;
      const layer = pieceRenderLayer(piece, ed.catalog);
      ctx.lineWidth = tolerance * 2;
      const hit = ctx.isPointInPath(path, device.x, device.y) || ctx.isPointInStroke(path, device.x, device.y);
      if (hit) {
        candidates.push({ piece, layer, area: piece.width * piece.height });
      }
    }
    if (!candidates.length) return null;
    candidates.sort((a, b) => b.layer - a.layer || a.area - b.area);
    return candidates[0].piece;
  }

  function piecesInRect(rect) {
    const doc = ed.doc;
    if (!doc) return [];
    return doc.pieces.filter((piece) => {
      if (piece.hidden) return false;
      const b = pieceDeformedBounds(piece,ed.catalog);
      return !(b.right < rect.left || b.left > rect.right || b.top < rect.bottom || b.bottom > rect.top);
    });
  }

  function handleAt(sx, sy, { tolerance = 9 } = {}) {
    for (const handle of lastHandles) {
      if (Math.hypot(handle.x - sx, handle.y - sy) <= tolerance) return handle;
    }
    return null;
  }

  function boundsHandleAt(sx, sy, { tolerance = 9 } = {}) {
    const groups = ed.boundsHandles || {};
    const order = ed.boundsTarget === "camera" ? ["camera", "blast"] : ["blast", "camera"];
    for (const target of order) {
      for (const handle of groups[target] || []) {
        if (Math.hypot(handle.x - sx, handle.y - sy) <= tolerance) return { target, handle: handle.name };
      }
    }
    return null;
  }

  function motionHandleAt(sx, sy, { tolerance = 9 } = {}) {
    for (const handle of ed.motionHandles || []) {
      if (Math.hypot(handle.x - sx, handle.y - sy) <= tolerance) return handle;
    }
    return null;
  }

  function shapeHandleAt(sx,sy,{tolerance=9}={}) {
    return (ed.shapeHandles||[]).find(p=>Math.hypot(p.x-sx,p.y-sy)<=tolerance)||null;
  }

  function spawnAt(sx, sy, { tolerance = SPAWN_RADIUS + 5 } = {}) {
    const doc = ed.doc;
    if (!doc) return null;
    let best = null;
    const check = (group, list) => {
      list.forEach((point, index) => {
        const s = w2s(point.x, point.y);
        const d = Math.hypot(s.x - sx, s.y - sy);
        if (d <= tolerance && (!best || d < best.distance)) best = { group, index, distance: d };
      });
    };
    check("spawn", doc.spawns);
    check("respawn", doc.respawns);
    return best;
  }

  return {
    destroy() {
      destroyed = true;
      if (scheduled !== null) cancelAnimationFrame(scheduled);
      scheduled = null;
      screenPaths.clear();
      lastHandles = [];
    },
    requestRender,
    render,
    resize,
    pieceAt,
    piecesInRect,
    handleAt,
    boundsHandleAt,
    motionHandleAt,
    shapeHandleAt,
    spawnAt,
    get dpr() {
      return dpr;
    },
    worldToScreen: (x, y) => w2s(x, y),
  };
}
