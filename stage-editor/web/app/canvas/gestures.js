// Pointer gestures on the canvas: select, move, marquee, resize, rotate, pan, bounds,
// spawns, motion points, and draft placement. One gesture is one undo step.

import {
  screenToWorld,
  zoomAt,
  rectFromDrag,
  resizeByHandle,
  rotateItemsAround,
  scaleItemsAround,
  angleFrom,
  normalizeDeg,
  snapAngle,
  round,
  quantize,
  snapAxis,
  obbBounds,
  boundsEdges,
  cornerLocal,
  localToWorld,
  oppositeHandle,
  motionPoints,
} from "../geometry.js";
import { MIN_BOUNDS_SIZE, pieceName, pieceShapeBounds, shapeWorldToPoint, pieceShapePreservation, preparePieceShapeMove, movePreparedPieceShape, insertPieceShapePoint } from "../stage-doc.js";
import { initialShape } from "../shape.js";
import { fmtFixed } from "../dom.js";

const DRAG_THRESHOLD = 4;

export function attachGestures(canvas, ed) {
  let spaceHeld = false;
  let pressed = null; // pointerdown bookkeeping before the drag threshold

  const toWorld = (sx, sy) => screenToWorld(ed.camera, ed.viewport, sx, sy);

  function localPoint(event) {
    const rect = canvas.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  }

  function gridStep() {
    const zoom = ed.camera.zoom;
    return zoom >= 6 ? 5 : zoom >= 2 ? 10 : zoom >= 0.8 ? 25 : 50;
  }

  function cursorFor(hit) {
    if (!hit) return "";
    if (hit.kind === "rotate") return "grab";
    if (hit.kind === "corner") return hit.name === "tl" || hit.name === "br" ? "nwse-resize" : "nesw-resize";
    if (hit.kind === "edge") return hit.name === "t" || hit.name === "b" ? "ns-resize" : "ew-resize";
    return "";
  }

  // ---- hover ----

  function updateHover(point) {
    const renderer = ed.renderer;
    let cursor = "";
    ed.hotHandle = null;
    if (ed.gesture) return;
    if (spaceHeld) {
      canvas.style.cursor = "grab";
      return;
    }
    if (ed.draft) {
      moveDraft(point, { shift: false });
      canvas.style.cursor = "crosshair";
      return;
    }
    if (ed.tool === "select") {
      const handle = renderer.handleAt(point.x, point.y);
      if (handle) {
        ed.hotHandle = handle.name;
        cursor = cursorFor(handle);
        ed.setHover(null);
      } else if (renderer.motionHandleAt(point.x, point.y)) {
        cursor = "move";
        ed.setHover(null);
      } else {
        const piece = renderer.pieceAt(point.x, point.y);
        ed.setHover(piece ? piece.id : null);
        cursor = piece ? "move" : "default";
      }
    } else if (ed.tool === "reshape") {
      cursor=renderer.shapeHandleAt(point.x,point.y)?"move":"crosshair";
      ed.setHover(ed.selection.length ? null : renderer.pieceAt(point.x,point.y)?.id || null);
    } else if (ed.tool === "bounds") {
      const hit = renderer.boundsHandleAt(point.x, point.y);
      cursor = hit ? cursorFor({ kind: hit.handle.length === 2 ? "corner" : "edge", name: hit.handle }) : "default";
      ed.setHover(null);
    } else if (ed.tool === "spawns") {
      cursor = renderer.spawnAt(point.x, point.y) ? "move" : "default";
      ed.setHover(null);
    }
    canvas.style.cursor = cursor;
    ed.requestRender();
  }

  // ---- gesture start ----

  function onPointerDown(event) {
    if (event.button !== 0 && event.button !== 1) return;
    const point = localPoint(event);
    ed.pointer = point;
    canvas.focus({ preventScroll: true });
    if (event.button === 1 || spaceHeld) {
      startPan(event, point);
      return;
    }
    if (ed.draft) {
      ed.placeDraft({ keep: event.shiftKey });
      return;
    }
    pressed = { point, event, shift: event.shiftKey, alt: event.altKey, mod: event.metaKey || event.ctrlKey };
    const renderer = ed.renderer;
    if(ed.tool === "reshape") {
      if(ed.selection.length!==1) {
        const piece=renderer.pieceAt(point.x,point.y);
        ed.select(piece?[piece.id]:[]);
        return;
      }
      const piece=ed.doc.pieces.find(p=>p.id===ed.selection[0]);
      const handle=renderer.shapeHandleAt(point.x,point.y);
      const frame=pieceShapeBounds(piece,ed.catalog);
      const target=shapeWorldToPoint(piece,frame,toWorld(point.x,point.y));
      try {
        const inserted=handle?{shape:piece.shape||initialShape(),index:handle.index,added:false}:insertPieceShapePoint(piece,ed.catalog,target);
        capture(event);
        const previousSelection=ed.shapeSelection;
        ed.shapeSelection=inserted.index;
        const startDoc={...ed.doc,pieces:ed.doc.pieces.map(p=>p.id===piece.id?{...p,shape:inserted.shape}:p)};
        const promoted=!handle && !inserted.added && JSON.stringify(inserted.shape)!==JSON.stringify(piece.shape||initialShape());
        ed.gesture={kind:"shape-point",index:inserted.index,pieceId:piece.id,startDoc,frame,added:inserted.added,promoted,changed:false,startScreen:point,startTarget:target,pointTarget:inserted.shape.points[inserted.index].slice(2),stretch:ed.shapeStretch,prepared:null,policy:pieceShapePreservation(piece,ed.catalog,inserted.shape.points[inserted.index]),armed:false,readout:null,pointerId:event.pointerId,previousSelection};
        ed.preview(startDoc);ed.refreshPanels();
      } catch(error) {ed.refuse(error.message);}
      return;
    }
    if (ed.tool === "select") {
      const handle = renderer.handleAt(point.x, point.y);
      if (handle && ed.selection.length) {
        if (handle.kind === "rotate") startRotate(event, point);
        else startResize(event, point, handle);
        return;
      }
      const motionHandle = renderer.motionHandleAt(point.x, point.y);
      if (motionHandle && ed.selection.length === 1) {
        startMotionPoint(event, point, motionHandle);
        return;
      }
      const piece = renderer.pieceAt(point.x, point.y);
      if (piece) {
        if (event.shiftKey) {
          if (ed.selection.includes(piece.id)) {
            ed.select(ed.selection.filter((id) => id !== piece.id));
            pressed = null;
            return;
          }
          ed.select([...ed.selection, piece.id]);
        } else if (!ed.selection.includes(piece.id)) {
          ed.select([piece.id]);
        }
        startMove(event, point);
        return;
      }
      startMarquee(event, point);
      return;
    }
    if (ed.tool === "bounds") {
      const hit = renderer.boundsHandleAt(point.x, point.y);
      if (hit) {
        ed.boundsTarget = hit.target;
        startBoundsResize(event, point, hit);
        return;
      }
      const world = toWorld(point.x, point.y);
      const inside = (b) => world.x >= b.left && world.x <= b.right && world.y >= b.bottom && world.y <= b.top;
      const target = inside(ed.doc.cameraBounds) && ed.boundsTarget === "camera" ? "camera" : inside(ed.doc.blastZone) ? (inside(ed.doc.cameraBounds) && ed.boundsTarget === "camera" ? "camera" : "blast") : null;
      if (target) {
        ed.boundsTarget = target;
        startBoundsMove(event, point, target);
      }
      ed.refreshPanels();
      return;
    }
    if (ed.tool === "spawns") {
      const hit = renderer.spawnAt(point.x, point.y);
      if (hit) {
        ed.spawnSelection = { group: hit.group, index: hit.index };
        startSpawnMove(event, point, hit);
      }
      ed.refreshPanels();
      ed.requestRender();
    }
  }

  function capture(event) {
    try {
      canvas.setPointerCapture(event.pointerId);
    } catch {
      // ignore
    }
  }

  function startPan(event, point) {
    capture(event);
    ed.gesture = { kind: "pan", start: point, camera: { ...ed.camera } };
    canvas.style.cursor = "grabbing";
  }

  function startMove(event, point) {
    capture(event);
    const start = toWorld(point.x, point.y);
    ed.gesture = {
      kind: "move",
      armed: false,
      start,
      startScreen: point,
      startDoc: ed.doc,
      pieces: ed.selection.map((id) => ed.doc.pieces.find((p) => p.id === id)).filter(Boolean),
      alt: event.altKey,
      readout: null,
      guides: [],
    };
  }

  function startMarquee(event, point) {
    capture(event);
    const start = toWorld(point.x, point.y);
    ed.gesture = { kind: "marquee", start, startScreen: point, rect: null, keep: event.shiftKey ? [...ed.selection] : [], armed: false };
  }

  function startResize(event, point, handle) {
    capture(event);
    const frame = ed.selection.length > 1 ? ed.selectionFrame() : ed.doc.pieces.find((p) => p.id === ed.selection[0]);
    const pin = oppositeHandle(handle.name);
    const pinLocal = cornerLocal(frame, pin);
    ed.gesture = {
      kind: "resize",
      handle: handle.name,
      pin,
      pinWorld: localToWorld(frame, pinLocal.x, pinLocal.y),
      startFrame: { ...frame },
      startDoc: ed.doc,
      pieces: ed.selection.map((id) => ed.doc.pieces.find((p) => p.id === id)).filter(Boolean),
      readout: null,
    };
  }

  function startRotate(event, point) {
    capture(event);
    const single = ed.selection.length === 1 ? ed.doc.pieces.find((p) => p.id === ed.selection[0]) : null;
    const frame = single || ed.selectionFrame();
    const pivot = single ? { x: single.x, y: single.y } : { x: frame.x, y: frame.y };
    const world = toWorld(point.x, point.y);
    ed.gesture = {
      kind: "rotate",
      pivot,
      startAngle: angleFrom(pivot, world),
      startRotation: single ? single.rotation : 0,
      startDoc: ed.doc,
      pieces: ed.selection.map((id) => ed.doc.pieces.find((p) => p.id === id)).filter(Boolean),
      single: Boolean(single),
      readout: null,
    };
  }

  function startMotionPoint(event, point, handle) {
    capture(event);
    ed.gesture = { kind: "motion-point", index: handle.index, startDoc: ed.doc, pieceId: ed.selection[0], readout: null };
  }

  function startBoundsResize(event, point, hit) {
    capture(event);
    const bounds = hit.target === "camera" ? ed.doc.cameraBounds : ed.doc.blastZone;
    ed.gesture = { kind: "bounds-resize", target: hit.target, handle: hit.handle, start: { ...bounds }, startDoc: ed.doc, readout: null };
  }

  function startBoundsMove(event, point, target) {
    capture(event);
    const bounds = target === "camera" ? ed.doc.cameraBounds : ed.doc.blastZone;
    ed.gesture = { kind: "bounds-move", target, start: { ...bounds }, startWorld: toWorld(point.x, point.y), startDoc: ed.doc, armed: false, startScreen: point, readout: null };
  }

  function startSpawnMove(event, point, hit) {
    capture(event);
    const list = hit.group === "spawn" ? ed.doc.spawns : ed.doc.respawns;
    ed.gesture = { kind: "spawn-move", group: hit.group, index: hit.index, start: { ...list[hit.index] }, startWorld: toWorld(point.x, point.y), startDoc: ed.doc, armed: false, startScreen: point, readout: null };
  }

  // ---- gesture update ----

  function snapDelta(frameBounds, dx, dy, { suspend }) {
    const guides = [];
    if (suspend) return { dx, dy, guides };
    const threshold = 8 / ed.camera.zoom;
    const moved = { left: frameBounds.left + dx, right: frameBounds.right + dx, bottom: frameBounds.bottom + dy, top: frameBounds.top + dy };
    const edges = boundsEdges(moved);
    const xs = [0];
    const ys = [];
    const bz = ed.doc.blastZone;
    xs.push((bz.left + bz.right) / 2);
    const selected = new Set(ed.selection);
    for (const piece of ed.doc.pieces) {
      if (selected.has(piece.id) || piece.hidden) continue;
      const b = obbBounds(piece);
      const e = boundsEdges(b);
      xs.push(...e.xs);
      ys.push(...e.ys);
    }
    const sx = snapAxis(edges.xs, xs, threshold);
    const sy = snapAxis(edges.ys, ys, threshold);
    let outDx = dx;
    let outDy = dy;
    if (sx.matched !== null) {
      outDx = dx + sx.delta;
      guides.push({ axis: "x", value: sx.matched });
    }
    if (sy.matched !== null) {
      outDy = dy + sy.delta;
      guides.push({ axis: "y", value: sy.matched });
    }
    if (ed.overlays.grid && sx.matched === null && sy.matched === null) {
      const step = gridStep();
      const center = { x: (moved.left + moved.right) / 2, y: (moved.bottom + moved.top) / 2 };
      outDx = dx + (quantize(center.x, step) - center.x);
      outDy = dy + (quantize(center.y, step) - center.y);
    }
    return { dx: outDx, dy: outDy, guides };
  }

  function onPointerMove(event) {
    const point = localPoint(event);
    ed.pointer = point;
    ed.updatePointer?.(point);
    const g = ed.gesture;
    if (!g) {
      updateHover(point);
      return;
    }
    const world = toWorld(point.x, point.y);
    const suspendSnap = event.metaKey || event.ctrlKey;
    switch (g.kind) {
      case "pan": {
        ed.camera = {
          ...g.camera,
          cx: g.camera.cx - (point.x - g.start.x) / g.camera.zoom,
          cy: g.camera.cy + (point.y - g.start.y) / g.camera.zoom,
        };
        ed.requestRender();
        break;
      }
      case "move": {
        if (!g.armed) {
          if (Math.hypot(point.x - g.startScreen.x, point.y - g.startScreen.y) < DRAG_THRESHOLD) return;
          g.armed = true;
          if (g.alt) {
            // drag a copy: duplicate first, then move the copies
            const result = ed.duplicateSelection({ offset: { x: 0, y: 0 }, preview: true });
            g.startDoc = result.doc;
            g.pieces = result.pieces;
          }
        }
        let dx = world.x - g.start.x;
        let dy = world.y - g.start.y;
        if (event.shiftKey) {
          if (Math.abs(dx) > Math.abs(dy)) dy = 0;
          else dx = 0;
        }
        const frameBounds = ed.selectionBoundsOf(g.pieces);
        const snapped = frameBounds ? snapDelta(frameBounds, dx, dy, { suspend: suspendSnap }) : { dx, dy, guides: [] };
        g.guides = snapped.guides;
        const moved = new Map(g.pieces.map((piece) => [piece.id, { ...piece, x: round(piece.x + snapped.dx), y: round(piece.y + snapped.dy) }]));
        const next = { ...g.startDoc, pieces: g.startDoc.pieces.map((piece) => moved.get(piece.id) || piece) };
        const primary = moved.get(ed.selection[0]) || [...moved.values()][0];
        g.readout = primary ? `X ${fmtFixed(primary.x, 1)}  Y ${fmtFixed(primary.y, 1)}` : null;
        ed.preview(next);
        break;
      }
      case "marquee": {
        if (!g.armed) {
          if (Math.hypot(point.x - g.startScreen.x, point.y - g.startScreen.y) < DRAG_THRESHOLD) return;
          g.armed = true;
        }
        g.rect = rectFromDrag(g.start, world);
        const inside = ed.renderer.piecesInRect(g.rect).map((piece) => piece.id);
        ed.select([...new Set([...g.keep, ...inside])], { silent: true });
        ed.requestRender();
        break;
      }
      case "resize": {
        const keepAspect = event.shiftKey;
        const fromCenter = event.altKey;
        if (g.pieces.length === 1) {
          const piece = g.pieces[0];
          const resized = resizeByHandle(piece, g.handle, world, { keepAspect, fromCenter });
          resized.width = round(resized.width, 2);
          resized.height = round(resized.height, 2);
          resized.x = round(resized.x);
          resized.y = round(resized.y);
          const next = { ...g.startDoc, pieces: g.startDoc.pieces.map((p) => (p.id === piece.id ? resized : p)) };
          g.readout = `W ${fmtFixed(resized.width, 1)}  H ${fmtFixed(resized.height, 1)}`;
          ed.preview(next);
        } else {
          const frame = resizeByHandle(g.startFrame, g.handle, world, { keepAspect, fromCenter });
          const sx = frame.width / g.startFrame.width;
          const sy = frame.height / g.startFrame.height;
          const pivot = fromCenter ? { x: g.startFrame.x, y: g.startFrame.y } : g.pinWorld;
          const scaled = new Map(scaleItemsAround(g.pieces, pivot, sx, sy).map((piece) => [piece.id, { ...piece, x: round(piece.x), y: round(piece.y), width: round(piece.width, 2), height: round(piece.height, 2) }]));
          const next = { ...g.startDoc, pieces: g.startDoc.pieces.map((p) => scaled.get(p.id) || p) };
          g.readout = `W ${fmtFixed(frame.width, 1)}  H ${fmtFixed(frame.height, 1)}`;
          ed.preview(next);
        }
        break;
      }
      case "rotate": {
        let delta = angleFrom(g.pivot, world) - g.startAngle;
        const step = event.shiftKey ? 15 : event.altKey ? 1 : 0;
        if (g.single) {
          let rotation = normalizeDeg(g.startRotation + delta);
          rotation = step ? snapAngle(rotation, step) : round(rotation, 1);
          const next = { ...g.startDoc, pieces: g.startDoc.pieces.map((p) => (p.id === g.pieces[0].id ? { ...p, rotation } : p)) };
          g.readout = `TURN ${fmtFixed(rotation, 1)} DEG`;
          ed.preview(next);
        } else {
          delta = step ? snapAngle(delta, step) : round(delta, 1);
          const rotated = new Map(rotateItemsAround(g.pieces, g.pivot, delta).map((piece) => [piece.id, { ...piece, x: round(piece.x), y: round(piece.y), rotation: round(piece.rotation, 1) }]));
          const next = { ...g.startDoc, pieces: g.startDoc.pieces.map((p) => rotated.get(p.id) || p) };
          g.readout = `TURN ${fmtFixed(delta, 1)} DEG`;
          ed.preview(next);
        }
        break;
      }
      case "motion-point": {
        const piece = g.startDoc.pieces.find((p) => p.id === g.pieceId);
        if (!piece?.motion) break;
        const dx = Math.max(-20000, Math.min(20000, round(world.x - piece.x)));
        const dy = Math.max(-20000, Math.min(20000, round(world.y - piece.y)));
        const motion = { ...piece.motion, points: motionPoints(piece.motion).map((p, i) => i === g.index ? { dx, dy } : p) };
        g.readout = `DX ${fmtFixed(dx, 1)}  DY ${fmtFixed(dy, 1)}`;
        ed.preview({ ...g.startDoc, pieces: g.startDoc.pieces.map((p) => (p.id === piece.id ? { ...p, motion } : p)) });
        break;
      }
      case "shape-point": {
        const piece=g.startDoc.pieces.find(p=>p.id===g.pieceId);
        if(!g.armed) {
          if(Math.hypot(point.x-g.startScreen.x,point.y-g.startScreen.y)<DRAG_THRESHOLD) return;
          g.armed=true;
        }
        try {
          const cursor=shapeWorldToPoint(piece,g.frame,world);
          // Insertion may snap far from the cursor. Drag relative to the
          // snapped point so the first pointer movement cannot pull it inward.
          const target=cursor.map((value,i)=>g.pointTarget[i]+value-g.startTarget[i]);
          // Bake a result from the same rest shape on every preview. Merely
          // selecting a control never materializes preservation support points.
          let shape;
          if (target.every((v,i) => Math.abs(v-g.pointTarget[i]) <= 1e-6)) shape=piece.shape;
          else {
            g.prepared ||= preparePieceShapeMove(piece,ed.catalog,g.index,g.stretch);
            shape=movePreparedPieceShape(g.prepared,g.index,target,g.stretch);
          }
          g.changed=JSON.stringify(shape)!==JSON.stringify(piece.shape);
          ed.preview({...g.startDoc,pieces:g.startDoc.pieces.map(p=>p.id===piece.id?{...p,shape}:p)});
          g.readout=`${g.stretch ? "STRETCH" : "PRESERVE"} · POINT ${g.index+1}`;
        } catch(error) {g.readout=error.message;}
        break;
      }
      case "bounds-resize": {
        const b = { ...g.start };
        const h = g.handle;
        if (h.includes("l")) b.left = Math.min(round(world.x), b.right - MIN_BOUNDS_SIZE);
        if (h.includes("r")) b.right = Math.max(round(world.x), b.left + MIN_BOUNDS_SIZE);
        if (h.includes("t")) b.top = Math.max(round(world.y), b.bottom + MIN_BOUNDS_SIZE);
        if (h.includes("b")) b.bottom = Math.min(round(world.y), b.top - MIN_BOUNDS_SIZE);
        if (event.altKey) {
          // symmetric about the center
          const cx = (g.start.left + g.start.right) / 2;
          const cy = (g.start.top + g.start.bottom) / 2;
          if (h.includes("l") || h.includes("r")) {
            const half = Math.max(MIN_BOUNDS_SIZE / 2, Math.abs(world.x - cx));
            b.left = round(cx - half);
            b.right = round(cx + half);
          }
          if (h.includes("t") || h.includes("b")) {
            const half = Math.max(MIN_BOUNDS_SIZE / 2, Math.abs(world.y - cy));
            b.top = round(cy + half);
            b.bottom = round(cy - half);
          }
        }
        g.readout = `W ${fmtFixed(b.right - b.left, 0)}  H ${fmtFixed(b.top - b.bottom, 0)}`;
        ed.preview({ ...g.startDoc, [g.target === "camera" ? "cameraBounds" : "blastZone"]: b });
        break;
      }
      case "bounds-move": {
        if (!g.armed) {
          if (Math.hypot(point.x - g.startScreen.x, point.y - g.startScreen.y) < DRAG_THRESHOLD) return;
          g.armed = true;
        }
        const dx = round(world.x - g.startWorld.x);
        const dy = round(world.y - g.startWorld.y);
        const b = { left: g.start.left + dx, right: g.start.right + dx, top: g.start.top + dy, bottom: g.start.bottom + dy };
        g.readout = `X ${fmtFixed((b.left + b.right) / 2, 1)}  Y ${fmtFixed((b.top + b.bottom) / 2, 1)}`;
        ed.preview({ ...g.startDoc, [g.target === "camera" ? "cameraBounds" : "blastZone"]: b });
        break;
      }
      case "spawn-move": {
        if (!g.armed) {
          if (Math.hypot(point.x - g.startScreen.x, point.y - g.startScreen.y) < DRAG_THRESHOLD) return;
          g.armed = true;
        }
        let x = round(g.start.x + (world.x - g.startWorld.x), 1);
        let y = round(g.start.y + (world.y - g.startWorld.y), 1);
        if (ed.overlays.grid && !suspendSnap) {
          const step = gridStep();
          x = quantize(x, step);
          y = quantize(y, step);
        }
        const key = g.group === "spawn" ? "spawns" : "respawns";
        const list = g.startDoc[key].map((p, i) => (i === g.index ? { x, y } : p));
        g.readout = `X ${fmtFixed(x, 1)}  Y ${fmtFixed(y, 1)}`;
        ed.preview({ ...g.startDoc, [key]: list });
        break;
      }
      default:
        break;
    }
  }

  // ---- gesture end ----

  function cancelShapeGesture() {
    const g = ed.gesture;
    if (g?.kind !== "shape-point") return false;
    // Clear ownership before releasing capture so late pointer events cannot
    // restore a canceled preview or commit a newly inserted control.
    ed.gesture = null;
    pressed = null;
    try { canvas.releasePointerCapture(g.pointerId); } catch { /* Already lost. */ }
    canvas.style.cursor = "";
    ed.history.cancelPreview();
    ed.shapeSelection = g.previousSelection;
    ed.refreshPanels();
    ed.refreshPrompts();
    ed.requestRender();
    return true;
  }

  function onPointerCancel(event) {
    if (!cancelShapeGesture()) onPointerUp(event);
  }

  function onPointerUp(event) {
    const g = ed.gesture;
    pressed = null;
    if (!g) return;
    ed.gesture = null;
    try {
      canvas.releasePointerCapture(event.pointerId);
    } catch {
      // ignore
    }
    canvas.style.cursor = "";
    switch (g.kind) {
      case "pan":
        break;
      case "move":
        if (g.armed) ed.commit(g.alt ? "Duplicate" : "Move", ed.doc);
        else if (g.alt) ed.commit("Duplicate", ed.doc);
        break;
      case "marquee":
        if (!g.armed) {
          ed.select(g.keep);
        } else {
          ed.select(ed.selection);
        }
        break;
      case "resize":
        ed.commit("Resize", ed.doc);
        break;
      case "rotate":
        ed.commit("Rotate", ed.doc);
        break;
      case "motion-point":
        ed.commit("Move motion point", ed.doc);
        break;
      case "shape-point":
        if(g.added || g.promoted || g.changed) ed.commit(g.added || g.promoted ? "Add shape point" : "Move shape point",ed.doc);
        else ed.history.cancelPreview();
        break;
      case "bounds-resize":
      case "bounds-move":
        if (g.kind === "bounds-resize" || g.armed) ed.commit(g.target === "camera" ? "Camera bounds" : "Blast zone", ed.doc);
        break;
      case "spawn-move":
        if (g.armed) ed.commit(g.group === "spawn" ? "Move spawn" : "Move respawn", ed.doc);
        break;
      default:
        break;
    }
    ed.refreshPanels();
    ed.requestRender();
    updateHover(localPoint(event));
  }

  function onWheel(event) {
    event.preventDefault();
    const point = localPoint(event);
    if (event.ctrlKey || event.metaKey) {
      const factor = Math.exp(-event.deltaY * (event.ctrlKey && !event.metaKey ? 0.01 : 0.002));
      ed.camera = zoomAt(ed.camera, ed.viewport, point.x, point.y, factor);
    } else {
      const scale = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? ed.viewport.height : 1;
      ed.camera = {
        ...ed.camera,
        cx: ed.camera.cx + (event.deltaX * scale) / ed.camera.zoom,
        cy: ed.camera.cy - (event.deltaY * scale) / ed.camera.zoom,
      };
    }
    ed.requestRender();
    ed.refreshPrompts?.();
    if (ed.draft) moveDraft(point, { shift: false });
  }

  function moveDraft(point, { shift }) {
    const world = toWorld(point.x, point.y);
    let x = round(world.x);
    let y = round(world.y);
    if (!shift) {
      const draft = ed.draft.piece;
      const half = { w: draft.width / 2, h: draft.height / 2 };
      const bounds = { left: x - half.w, right: x + half.w, bottom: y - half.h, top: y + half.h };
      const snapped = snapDelta(bounds, 0, 0, { suspend: false });
      x = round(x + snapped.dx);
      y = round(y + snapped.dy);
      ed.draftGuides = snapped.guides;
    }
    ed.draft.piece = { ...ed.draft.piece, x, y };
    ed.requestRender();
  }

  function onKeyDown(event) {
    if (event.code === "Space" && !spaceHeld) {
      spaceHeld = true;
      if (!ed.gesture) canvas.style.cursor = "grab";
    }
  }

  function onKeyUp(event) {
    if (event.code === "Space") {
      spaceHeld = false;
      if (!ed.gesture) canvas.style.cursor = "";
    }
  }

  function onLeave() {
    if (!ed.gesture) {
      ed.setHover(null);
      ed.pointer = null;
      ed.updatePointer?.(null);
      ed.requestRender();
    }
  }

  function onBlur() {
    spaceHeld = false;
  }

  function onContextMenu(event) {
    event.preventDefault();
  }

  canvas.addEventListener("pointerdown", onPointerDown);
  canvas.addEventListener("pointermove", onPointerMove);
  canvas.addEventListener("pointerup", onPointerUp);
  canvas.addEventListener("pointercancel", onPointerCancel);
  canvas.addEventListener("pointerleave", onLeave);
  canvas.addEventListener("wheel", onWheel, { passive: false });
  canvas.addEventListener("contextmenu", onContextMenu);
  window.addEventListener("keydown", onKeyDown);
  window.addEventListener("keyup", onKeyUp);
  window.addEventListener("blur", onBlur);

  return {
    destroy() {
      canvas.removeEventListener("pointerdown", onPointerDown);
      canvas.removeEventListener("pointermove", onPointerMove);
      canvas.removeEventListener("pointerup", onPointerUp);
      canvas.removeEventListener("pointercancel", onPointerCancel);
      canvas.removeEventListener("pointerleave", onLeave);
      canvas.removeEventListener("wheel", onWheel);
      canvas.removeEventListener("contextmenu", onContextMenu);
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
      window.removeEventListener("blur", onBlur);
      pressed = null;
      spaceHeld = false;
    },
    cancelShapeGesture,
    get spaceHeld() {
      return spaceHeld;
    },
    moveDraft,
  };
}
