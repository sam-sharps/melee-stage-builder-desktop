// Pure geometry for the stage canvas. World units are Melee stage units, Y up,
// rotation in degrees counter-clockwise. A piece transform is {x, y, width, height,
// rotation} where x/y is the center.

export const DEG = Math.PI / 180;

export function degToRad(deg) {
  return deg * DEG;
}

export function radToDeg(rad) {
  return rad / DEG;
}

export function normalizeDeg(deg) {
  let value = Number(deg) || 0;
  value = ((value + 180) % 360 + 360) % 360 - 180;
  return value === -180 ? 180 : value;
}

export function round(value, digits = 3) {
  const factor = 10 ** digits;
  return Math.round((Number(value) || 0) * factor) / factor;
}

export function quantize(value, step) {
  if (!step) return value;
  return Math.round(value / step) * step;
}

export function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

export function rotatePoint(x, y, deg) {
  const rad = degToRad(deg);
  const cos = Math.cos(rad);
  const sin = Math.sin(rad);
  return { x: x * cos - y * sin, y: x * sin + y * cos };
}

export function localToWorld(item, lx, ly) {
  const rotated = rotatePoint(lx, ly, item.rotation || 0);
  return { x: item.x + rotated.x, y: item.y + rotated.y };
}

export function worldToLocal(item, wx, wy) {
  return rotatePoint(wx - item.x, wy - item.y, -(item.rotation || 0));
}

// Corners in order: top-left, top-right, bottom-right, bottom-left (local Y up).
export const CORNERS = ["tl", "tr", "br", "bl"];
export const EDGES = ["t", "r", "b", "l"];

export function cornerLocal(item, corner) {
  const hw = item.width / 2;
  const hh = item.height / 2;
  switch (corner) {
    case "tl": return { x: -hw, y: hh };
    case "tr": return { x: hw, y: hh };
    case "br": return { x: hw, y: -hh };
    case "bl": return { x: -hw, y: -hh };
    case "t": return { x: 0, y: hh };
    case "b": return { x: 0, y: -hh };
    case "l": return { x: -hw, y: 0 };
    case "r": return { x: hw, y: 0 };
    default: return { x: 0, y: 0 };
  }
}

export function oppositeHandle(handle) {
  const map = { tl: "br", tr: "bl", br: "tl", bl: "tr", t: "b", b: "t", l: "r", r: "l" };
  return map[handle] || handle;
}

export function obbCorners(item) {
  return CORNERS.map((corner) => {
    const local = cornerLocal(item, corner);
    return localToWorld(item, local.x, local.y);
  });
}

export function pointInObb(px, py, item, tolerance = 0) {
  const local = worldToLocal(item, px, py);
  return Math.abs(local.x) <= item.width / 2 + tolerance && Math.abs(local.y) <= item.height / 2 + tolerance;
}

export function boundsOfPoints(points) {
  if (!points.length) return null;
  let left = Infinity;
  let right = -Infinity;
  let bottom = Infinity;
  let top = -Infinity;
  for (const point of points) {
    if (point.x < left) left = point.x;
    if (point.x > right) right = point.x;
    if (point.y < bottom) bottom = point.y;
    if (point.y > top) top = point.y;
  }
  return { left, right, bottom, top };
}

export function obbBounds(item) {
  return boundsOfPoints(obbCorners(item));
}

export function unionBounds(a, b) {
  if (!a) return b ? { ...b } : null;
  if (!b) return { ...a };
  return {
    left: Math.min(a.left, b.left),
    right: Math.max(a.right, b.right),
    bottom: Math.min(a.bottom, b.bottom),
    top: Math.max(a.top, b.top),
  };
}

export function boundsCenter(bounds) {
  return { x: (bounds.left + bounds.right) / 2, y: (bounds.bottom + bounds.top) / 2 };
}

export function boundsSize(bounds) {
  return { width: bounds.right - bounds.left, height: bounds.top - bounds.bottom };
}

export function expandBounds(bounds, pad) {
  return { left: bounds.left - pad, right: bounds.right + pad, bottom: bounds.bottom - pad, top: bounds.top + pad };
}

export function boundsIntersect(a, b) {
  return !(a.right < b.left || a.left > b.right || a.top < b.bottom || a.bottom > b.top);
}

export function pointInBounds(px, py, bounds, tolerance = 0) {
  return px >= bounds.left - tolerance && px <= bounds.right + tolerance && py >= bounds.bottom - tolerance && py <= bounds.top + tolerance;
}

export function rectFromDrag(a, b) {
  return {
    left: Math.min(a.x, b.x),
    right: Math.max(a.x, b.x),
    bottom: Math.min(a.y, b.y),
    top: Math.max(a.y, b.y),
  };
}

// ---- camera ----
// camera = {cx, cy, zoom} : the world point (cx, cy) sits at the viewport center;
// zoom is screen pixels per world unit.

export function worldToScreen(camera, viewport, wx, wy) {
  return {
    x: viewport.width / 2 + (wx - camera.cx) * camera.zoom,
    y: viewport.height / 2 - (wy - camera.cy) * camera.zoom,
  };
}

export function screenToWorld(camera, viewport, sx, sy) {
  return {
    x: camera.cx + (sx - viewport.width / 2) / camera.zoom,
    y: camera.cy - (sy - viewport.height / 2) / camera.zoom,
  };
}

// The in-game fit: union of visible pieces, padded so the pieces fill at most
// about 82% of the width and 68% of the height.
export function fitCamera(bounds, viewport, { fillX = 0.82, fillY = 0.68, minZoom = 0.1, maxZoom = 40 } = {}) {
  const size = boundsSize(bounds);
  const width = Math.max(size.width, 1);
  const height = Math.max(size.height, 1);
  const zoom = clamp(Math.min((viewport.width * fillX) / width, (viewport.height * fillY) / height), minZoom, maxZoom);
  const center = boundsCenter(bounds);
  return { cx: center.x, cy: center.y, zoom };
}

export function zoomAt(camera, viewport, sx, sy, factor, { minZoom = 0.1, maxZoom = 40 } = {}) {
  const before = screenToWorld(camera, viewport, sx, sy);
  const zoom = clamp(camera.zoom * factor, minZoom, maxZoom);
  const next = { ...camera, zoom };
  const after = screenToWorld(next, viewport, sx, sy);
  next.cx += before.x - after.x;
  next.cy += before.y - after.y;
  return next;
}

// ---- resize about a pinned handle ----
// Returns a new transform where the opposite handle stays fixed and the dragged
// handle follows the world point, measured in the item's rotated frame.
export function resizeByHandle(item, handle, worldPoint, { keepAspect = false, fromCenter = false, minSize = 0.5 } = {}) {
  const local = worldToLocal(item, worldPoint.x, worldPoint.y);
  const pin = cornerLocal(item, oppositeHandle(handle));
  const affectsX = handle.includes("l") || handle.includes("r");
  const affectsY = handle.includes("t") || handle.includes("b");
  let width = item.width;
  let height = item.height;
  let centerLocal = { x: 0, y: 0 };
  if (fromCenter) {
    if (affectsX) width = Math.max(minSize, Math.abs(local.x) * 2);
    if (affectsY) height = Math.max(minSize, Math.abs(local.y) * 2);
    if (keepAspect && affectsX && affectsY) {
      const ratio = item.width / item.height;
      if (width / height > ratio) height = width / ratio;
      else width = height * ratio;
    }
  } else {
    if (affectsX) width = Math.max(minSize, Math.abs(local.x - pin.x));
    if (affectsY) height = Math.max(minSize, Math.abs(local.y - pin.y));
    if (keepAspect && affectsX && affectsY) {
      const ratio = item.width / item.height;
      if (width / height > ratio) height = width / ratio;
      else width = height * ratio;
    }
    const signX = handle.includes("l") ? -1 : handle.includes("r") ? 1 : 0;
    const signY = handle.includes("t") ? 1 : handle.includes("b") ? -1 : 0;
    centerLocal = {
      x: signX === 0 ? 0 : pin.x + (signX * width) / 2,
      y: signY === 0 ? 0 : pin.y + (signY * height) / 2,
    };
  }
  const center = localToWorld(item, centerLocal.x, centerLocal.y);
  return { ...item, x: center.x, y: center.y, width, height };
}

export function angleFrom(center, point) {
  return radToDeg(Math.atan2(point.y - center.y, point.x - center.x));
}

export function snapAngle(deg, step) {
  if (!step) return deg;
  return normalizeDeg(Math.round(deg / step) * step);
}

// Rotate a set of items rigidly around a pivot by delta degrees.
export function rotateItemsAround(items, pivot, delta) {
  return items.map((item) => {
    const offset = rotatePoint(item.x - pivot.x, item.y - pivot.y, delta);
    return { ...item, x: pivot.x + offset.x, y: pivot.y + offset.y, rotation: normalizeDeg((item.rotation || 0) + delta) };
  });
}

// Scale a group about a pivot without shear: positions scale, sizes scale by the
// same factors measured in the group's frame (used for multi-select corner handles).
export function scaleItemsAround(items, pivot, sx, sy) {
  return items.map((item) => ({
    ...item,
    x: pivot.x + (item.x - pivot.x) * sx,
    y: pivot.y + (item.y - pivot.y) * sy,
    width: Math.max(0.5, item.width * Math.abs(sx)),
    height: Math.max(0.5, item.height * Math.abs(sy)),
  }));
}

// ---- segments ----

export function distancePointToSegment(px, py, ax, ay, bx, by) {
  const dx = bx - ax;
  const dy = by - ay;
  const lengthSq = dx * dx + dy * dy;
  let t = 0;
  if (lengthSq > 0) {
    t = clamp(((px - ax) * dx + (py - ay) * dy) / lengthSq, 0, 1);
  }
  const cx = ax + t * dx;
  const cy = ay + t * dy;
  return Math.hypot(px - cx, py - cy);
}

export function segmentDirection(ax, ay, bx, by) {
  const dx = bx - ax;
  const dy = by - ay;
  if (Math.abs(dx) >= Math.abs(dy)) return "floor";
  return dy > 0 ? "rwall" : "lwall";
}

// ---- snapping ----
// candidates: numbers on an axis. Returns the delta to apply (or 0) and the matched value.
export function snapAxis(values, candidates, threshold) {
  let best = { delta: 0, matched: null, distance: Infinity };
  for (const value of values) {
    for (const candidate of candidates) {
      const distance = Math.abs(candidate - value);
      if (distance <= threshold && distance < best.distance) {
        best = { delta: candidate - value, matched: candidate, distance };
      }
    }
  }
  return best;
}

export function boundsEdges(bounds) {
  const center = boundsCenter(bounds);
  return { xs: [bounds.left, center.x, bounds.right], ys: [bounds.bottom, center.y, bounds.top] };
}

export function polygonBounds(points) {
  return boundsOfPoints(points.map((p) => ({ x: p[0], y: p[1] })));
}

export function pointInPolygon(px, py, polygon) {
  let inside = false;
  for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i++) {
    const xi = polygon[i][0];
    const yi = polygon[i][1];
    const xj = polygon[j][0];
    const yj = polygon[j][1];
    const intersect = yi > py !== yj > py && px < ((xj - xi) * (py - yi)) / (yj - yi + 0) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

export function pointInTriangle(px, py, ax, ay, bx, by, cx, cy) {
  const d1 = (px - bx) * (ay - by) - (ax - bx) * (py - by);
  const d2 = (px - cx) * (by - cy) - (bx - cx) * (py - cy);
  const d3 = (px - ax) * (cy - ay) - (cx - ax) * (py - ay);
  const hasNeg = d1 < 0 || d2 < 0 || d3 < 0;
  const hasPos = d1 > 0 || d2 > 0 || d3 > 0;
  return !(hasNeg && hasPos);
}

export function lerp(a, b, t) {
  return a + (b - a) * t;
}

// Editable offsets from the authored piece origin. Keep old dx/dy documents
// readable while explicit points let either endpoint move independently.
export function motionPoints(motion) {
  if (Array.isArray(motion?.points)) return motion.points;
  if (motion?.type === "linear") return [{ dx: 0, dy: 0 }, { dx: Number(motion.dx) || 0, dy: Number(motion.dy) || 0 }];
  return [];
}

// Position of a moving piece along its route at a given frame.
export function motionOffset(motion, frame) {
  if (!motion || motion.type === "static") return { x: 0, y: 0 };
  const period = Math.max(2, Number(motion.period) || 2);
  const phase = Number(motion.phase) || 0;
  const t = (((frame + phase) % period) + period) % period;
  const u = t / period;
  if (motion.type === "linear") {
    // One cycle travels between both editable endpoints and back.
    const k = u < 0.5 ? u * 2 : (1 - u) * 2;
    const [a, b] = motionPoints(motion);
    if (!a || !b) return { x: 0, y: 0 };
    return { x: lerp(a.dx, b.dx, k), y: lerp(a.dy, b.dy, k) };
  }
  if (motion.type === "path") {
    // Every point is an independent offset from the piece origin.
    // The runtime loops through the points and back to the first.
    const points = (motion.points || []).map((p) => ({ x: Number(p.dx ?? p.x) || 0, y: Number(p.dy ?? p.y) || 0 }));
    if (points.length < 2) return { x: 0, y: 0 };
    const count = points.length;
    const scaled = u * count;
    const index = Math.min(count - 1, Math.floor(scaled));
    const next = (index + 1) % count;
    const local = scaled - index;
    const a = points[index];
    const b = points[next];
    return { x: lerp(a.x, b.x, local), y: lerp(a.y, b.y, local) };
  }
  return { x: 0, y: 0 };
}
