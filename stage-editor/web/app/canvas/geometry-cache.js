// Piece silhouettes: owned mesh triangles or collision outlines fetched once per
// definition from /api/components/<id>/geometry and kept as Path2D objects in the
// definition's local reference frame (block center at 0,0, Y up, unrotated).

export function createGeometryCache(api, onReady) {
  const cache = new Map();
  const none = Object.freeze({ status: "none" });
  let destroyed = false;

  function build(data) {
    const triangles = Array.isArray(data.triangles) ? data.triangles : [];
    const outline = Array.isArray(data.outline) && data.outline.length >= 3 ? data.outline : null;
    let path = null;
    if (triangles.length) {
      path = new Path2D();
      for (const tri of triangles) {
        if (!Array.isArray(tri) || tri.length < 6) continue;
        // Normalize winding so overlapping faces union under the nonzero fill rule
        // instead of cancelling into slivers.
        const area = (tri[2] - tri[0]) * (tri[5] - tri[1]) - (tri[4] - tri[0]) * (tri[3] - tri[1]);
        if (Math.abs(area) < 1e-9) continue;
        path.moveTo(tri[0], tri[1]);
        if (area > 0) {
          path.lineTo(tri[2], tri[3]);
          path.lineTo(tri[4], tri[5]);
        } else {
          path.lineTo(tri[4], tri[5]);
          path.lineTo(tri[2], tri[3]);
        }
        path.closePath();
      }
    }
    let outlinePath = null;
    if (outline) {
      outlinePath = new Path2D();
      outline.forEach((point, index) => {
        if (index === 0) outlinePath.moveTo(point[0], point[1]);
        else outlinePath.lineTo(point[0], point[1]);
      });
      outlinePath.closePath();
    }
    return {
      status: "ready",
      path,
      outlinePath,
      outline,
      triangleCount: triangles.length,
      triangles,
      bounds: data.bounds || null,
      reference: data.reference || null,
    };
  }

  return {
    // get(def) -> {status: "ready"|"loading"|"none"|"error", path, outlinePath, reference}
    get(def) {
      if (destroyed || !def) return none;
      const wantsGeometry = def.hasMesh || def.category === "base" || (Array.isArray(def.collisionSegments) && def.collisionSegments.length > 4);
      if (!wantsGeometry || def.primitive || def.synthetic) return none;
      const existing = cache.get(def.id);
      if (existing) return existing;
      const record = { status: "loading", path: null, outlinePath: null, reference: null };
      cache.set(def.id, record);
      api
        .geometry(def.id)
        .then((data) => {
          if (destroyed) return;
          Object.assign(record, build(data));
          onReady?.(def.id);
        })
        .catch(() => {
          if (destroyed) return;
          record.status = "error";
          onReady?.(def.id);
        });
      return record;
    },
    has(id) {
      return cache.get(id)?.status === "ready";
    },
    destroy() {
      destroyed = true;
      cache.clear();
    },
  };
}

// Clipping produces piece-local geometry: translation, rotation and camera
// movement only change its draw matrix. Shape edits replace the immutable shape
// object. Keep one variant per shape so resizing does not retain old meshes.
export function createShapeGeometryCache() {
  const cache = new WeakMap();
  return {
    get(piece, source, frame, reference, build) {
      const inputs = [
        source, source.status, source.triangles, source.outline,
        piece.width, piece.height,
        frame.left, frame.right, frame.bottom, frame.top,
        reference.width, reference.height, reference.rotation,
      ];
      const previous = cache.get(piece.shape);
      if (previous && inputs.every((value, index) => value === previous.inputs[index])) {
        return previous.geometry;
      }
      const geometry = build();
      cache.set(piece.shape, { inputs, geometry });
      return geometry;
    },
  };
}
