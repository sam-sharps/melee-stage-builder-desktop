// Component-local piecewise affine shapes. Keep this contract in sync with
// component_shape.py and grcustomeditshape.c; source topology never retessellates
// while a target is dragged.
export const SHAPE_EPSILON = 1e-6;
export const SHAPE_MAX_POINTS = 64;
export const SHAPE_MAX_TRIANGLES = 122;
const E = SHAPE_EPSILON;
const cross = (a, b, c) => (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
const near = (a, b) => Math.abs(a[0]-b[0])<=E && Math.abs(a[1]-b[1])<=E;
const finite32 = x => Number.isFinite(x) && Math.abs(x)<=3.4028234663852886e38;
const corners = [[0, 0], [1, 0], [1, 1], [0, 1]];

export function initialShape() {
  return { version: 1, points: corners.map(([x, y]) => [x, y, x, y]), triangles: [[0, 1, 2], [0, 2, 3]] };
}

export function cloneShape(shape) {
  return shape ? { version: shape.version, points: shape.points.map(p => [...p]), triangles: shape.triangles.map(t => [...t]),
    ...(shape.helpers === undefined ? {} : {helpers:[...shape.helpers]}) } : null;
}

export function setShapeHelpers(shape, helpers) {
  const indices=[...new Set(helpers)].sort((a,b)=>a-b);
  shape.version=indices.length ? 2 : 1;
  if (indices.length) shape.helpers=indices;
  else delete shape.helpers;
  return shape;
}
export function shapePointIsHelper(shape,index) { return !!shape?.helpers?.includes(index); }
function authorShapePoint(shape,index) {
  return setShapeHelpers(shape,(shape.helpers || []).filter(i=>i!==index));
}

function intersects(a, b, c, d) {
  const on = (p, q, r) => Math.abs(cross(p, q, r)) <= E && r[0] >= Math.min(p[0], q[0]) - E && r[0] <= Math.max(p[0], q[0]) + E && r[1] >= Math.min(p[1], q[1]) - E && r[1] <= Math.max(p[1], q[1]) + E;
  return (cross(a,b,c) * cross(a,b,d) < 0 && cross(c,d,a) * cross(c,d,b) < 0) || on(a,b,c) || on(a,b,d) || on(c,d,a) || on(c,d,b);
}

export function shapeErrors(shape) {
  if (!shape || ![1,2].includes(shape.version) || !Array.isArray(shape.points) || !Array.isArray(shape.triangles)) return ["Invalid shape format"];
  const { points: p, triangles: ts } = shape;
  const helpers=shape.helpers === undefined ? [] : shape.helpers;
  if (!Array.isArray(helpers) || (shape.version===2 && shape.helpers===undefined) ||
      helpers.some(i=>!Number.isInteger(i) || i<0 || i>=p.length) || new Set(helpers).size!==helpers.length ||
      (shape.version===1 && helpers.length)) return ["Invalid shape helper controls"];
  if (p.length < 4 || p.length > SHAPE_MAX_POINTS || ts.length < 2 || ts.length > SHAPE_MAX_TRIANGLES) return ["Shape exceeds its point or triangle limit"];
  if (p.some(v => !Array.isArray(v) || v.length !== 4 || v.some(x => typeof x !== "number" || !finite32(x)) || v[0] < 0 || v[0] > 1 || v[1] < 0 || v[1] > 1)) return ["Shape points must be finite and source points inside the original cage"];
  if (corners.some((c,i) => c[0]!==p[i][0] || c[1]!==p[i][1])) return ["The four original source corners must remain unchanged"];
  const ax=[p[1][2]-p[0][2],p[1][3]-p[0][3]],ay=[p[2][2]-p[1][2],p[2][3]-p[1][3]];
  const det=(a,b)=>a[0]*b[1]-a[1]*b[0];
  if(!finite32(det(ax,ay)) || det(ax,ay)<=E) return ["The shape's outside extension would fold or collapse"];
  for (let i=0;i<p.length;i++) for (let j=i+1;j<p.length;j++) if (near(p[i],p[j])) return ["Duplicate shape source point"];
  const edges = new Map(), used = new Set();
  let area = 0;
  for (const t of ts) {
    if (!Array.isArray(t) || t.length !== 3 || t.some(i => !Number.isInteger(i) || i<0 || i>=p.length) || new Set(t).size!==3) return ["Invalid shape triangle index"];
    const a=cross(...t.map(i=>p[i]));
    const targetArea=cross(...t.map(i=>p[i].slice(2)));
    if (a <= E || !finite32(targetArea) || targetArea <= E) return ["A shape cell would fold or collapse"];
    area += a;
    t.forEach(i=>used.add(i));
    for (let i=0;i<3;i++) {
      const a=t[i],b=t[(i+1)%3],key=[Math.min(a,b),Math.max(a,b)].join(":");
      const v=edges.get(key)||[]; v.push([a,b]); edges.set(key,v);
    }
  }
  if (used.size!==p.length || Math.abs(area-2)>1e-5) return ["Shape triangles must cover the original cage"];
  const unique=[];
  for (const v of edges.values()) {
    if (v.length>2 || (v.length===2 && v[0][0]!==v[1][1])) return ["Shape triangles must form one consistent mesh"];
    const [a,b]=v[0]; unique.push([a,b]);
    if (v.length===1 && !([0,1].some(axis=>[0,1].some(side=>p[a][axis]===side && p[b][axis]===side)))) return ["Shape has an internal hole"];
    if(v.length===1) {
      const dx=p[b][0]-p[a][0],dy=p[b][1]-p[a][1],delta=[p[b][2]-p[a][2],p[b][3]-p[a][3]];
      const determinant=Math.abs(dx)<=E ? det(ax,delta.map(v=>v/dy)) : det(delta.map(v=>v/dx),ay);
      if(!finite32(determinant) || determinant<=E) return ["The shape's outside extension would fold or collapse"];
    }
  }
  for (let i=0;i<unique.length;i++) for (let j=i+1;j<unique.length;j++) {
    const [a,b]=unique[i],[c,d]=unique[j];
    if (a===c || a===d || b===c || b===d) continue;
    if (intersects(p[a],p[b],p[c],p[d]) || intersects(p[a].slice(2),p[b].slice(2),p[c].slice(2),p[d].slice(2))) return ["Shape edges must not cross"];
  }
  return [];
}

export function normalizeShape(raw) {
  if (raw === undefined || raw === null) return null;
  const errors=shapeErrors(raw);
  if (errors.length) throw new Error(errors[0]);
  return setShapeHelpers(cloneShape(raw),raw.helpers || []);
}

function weights(p,a,b,c) {
  const area=cross(a,b,c);
  return [cross(p,b,c)/area,cross(a,p,c)/area,cross(a,b,p)/area];
}
function interpolate(v,w) { return [0,1].map(axis=>v.reduce((sum,p,i)=>sum+p[axis]*w[i],0)); }
function inside(w) { return w.every(x=>x>=-E); }
function affine(shape,p) { return interpolate([0,1,2].map(i=>shape.points[i].slice(2)),weights(p,...corners.slice(0,3))); }

export function mapShape(shape, p) {
  if (!shape) return [...p];
  const q=p.map(x=>Math.max(0,Math.min(1,x)));
  for (const t of shape.triangles) {
    const w=weights(q,...t.map(i=>shape.points[i]));
    if (!inside(w)) continue;
    const mapped=interpolate(t.map(i=>shape.points[i].slice(2)),w);
    const ap=affine(shape,p), aq=affine(shape,q);
    return mapped.map((v,i)=>v+ap[i]-aq[i]);
  }
  throw new Error("Shape has a gap");
}

// A control cage's editable outline excludes all shared triangulation edges.
// Keep first-seen triangle/edge order so equidistant projections are stable.
export function shapeBoundaryEdges(shape) {
  const edges=new Map();
  for(const triangle of shape.triangles) for(let i=0;i<3;i++) {
    const a=triangle[i],b=triangle[(i+1)%3],key=[Math.min(a,b),Math.max(a,b)].join(":");
    const entry=edges.get(key);
    if(entry) entry.count++;
    else edges.set(key,{edge:[a,b],count:1});
  }
  return [...edges.values()].filter(entry=>entry.count===1).map(entry=>entry.edge);
}

// `scale` is the size of the normalized cage in world units. Rotation does not
// change Euclidean distances, but width/height and nonuniform scaling do.
export function projectShapeBoundary(original,target,scale=[1,1]) {
  const shape=original || initialShape();
  if(!Array.isArray(target) || target.length!==2 || target.some(x=>!Number.isFinite(x))) throw new Error("Point position must be finite");
  if(!Array.isArray(scale) || scale.length!==2 || scale.some(x=>!Number.isFinite(x) || x===0)) throw new Error("Shape dimensions must be finite and nonzero");
  const maxScale=Math.max(...scale.map(Math.abs)),s=scale.map(x=>Math.abs(x)/maxScale);
  let best=null;
  for(const edge of shapeBoundaryEdges(shape)) {
    const [a,b]=edge.map(index=>shape.points[index]);
    const d=[(b[2]-a[2])*s[0],(b[3]-a[3])*s[1]];
    const offset=[(target[0]-a[2])*s[0],(target[1]-a[3])*s[1]];
    const denominator=d[0]*d[0]+d[1]*d[1];
    if(denominator===0) continue;
    const fraction=Math.max(0,Math.min(1,(offset[0]*d[0]+offset[1]*d[1])/denominator));
    const distance=Math.hypot(offset[0]-fraction*d[0],offset[1]-fraction*d[1]);
    if(best && distance>=best.distance) continue;
    const source=[a[0]+fraction*(b[0]-a[0]),a[1]+fraction*(b[1]-a[1])];
    const projected=[a[2]+fraction*(b[2]-a[2]),a[3]+fraction*(b[3]-a[3])];
    const index=near(source,a)?edge[0]:near(source,b)?edge[1]:null;
    best={source:index===null?source:shape.points[index].slice(0,2),target:index===null?projected:shape.points[index].slice(2),edge,fraction,index,distance};
  }
  if(!best) throw new Error("Shape has no outside edge");
  return best;
}

// Editor insertion always snaps to the outline. Retain the lower-level cell
// insertion for imported legacy meshes and authored/test fixtures.
export function insertShapeBoundaryPoint(original,target,scale=[1,1]) {
  const shape=cloneShape(original || initialShape()),projection=projectShapeBoundary(shape,target,scale);
  if(projection.index!==null) return {shape:authorShapePoint(shape,projection.index),index:projection.index,added:false};
  if(shape.points.length>=SHAPE_MAX_POINTS) throw new Error(`Shapes hold up to ${SHAPE_MAX_POINTS} points`);
  const index=shape.points.length,[a,b]=projection.edge;
  const cell=shape.triangles.findIndex(t=>t.some((v,i)=>v===a && t[(i+1)%3]===b));
  if(cell<0) throw new Error("Shape has no outside edge");
  const triangle=shape.triangles[cell],opposite=triangle[(triangle.indexOf(a)+2)%3];
  shape.points.push([...projection.source,...projection.target]);
  shape.triangles[cell]=[a,index,opposite];
  shape.triangles.push([index,b,opposite]);
  const errors=shapeErrors(shape);if(errors.length) throw new Error(errors[0]);
  return {shape,index,added:true};
}

export function insertShapePoint(original, target) {
  const shape=cloneShape(original || initialShape());
  if (shape.points.length>=SHAPE_MAX_POINTS) throw new Error(`Shapes hold up to ${SHAPE_MAX_POINTS} points`);
  let source=null;
  for (const t of shape.triangles) {
    const w=weights(target,...t.map(i=>shape.points[i].slice(2)));
    if (inside(w)) { source=interpolate(t.map(i=>shape.points[i]),w).map(v=>Math.max(0,Math.min(1,v))); break; }
  }
  if (!source) throw new Error("Add a point inside the shape cage");
  // Detect tiny edge distances in source-area units, not barycentric weights:
  // the latter amplify float noise in narrow cells and create slivers.
  let sourceCell=-1, edge=null;
  for(let cell=0;cell<shape.triangles.length;cell++) {
    const t=shape.triangles[cell];
    if(!inside(weights(source,...t.map(i=>shape.points[i])))) continue;
    sourceCell=cell;
    for(let j=0;j<3;j++) {
      const a=shape.points[t[(j+1)%3]],b=shape.points[t[(j+2)%3]];
      if(Math.abs(cross(a,b,source))>E) continue;
      const axis=Math.abs(b[0]-a[0])>=Math.abs(b[1]-a[1])?0:1;
      const f=Math.max(0,Math.min(1,(source[axis]-a[axis])/(b[axis]-a[axis])));
      source=[a[0]+f*(b[0]-a[0]),a[1]+f*(b[1]-a[1])];edge=[t[(j+1)%3],t[(j+2)%3]];break;
    }
    break;
  }
  if (shape.points.some(p=>near(source,p))) throw new Error("There is already a point here");
  const id=shape.points.length;
  shape.points.push([...source,...mapShape(shape,source)]);
  const append=[];
  shape.triangles=shape.triangles.map((t,cell)=>{
    if(edge) {
      const j=t.findIndex((a,j)=>(a===edge[0] && t[(j+1)%3]===edge[1]) || (a===edge[1] && t[(j+1)%3]===edge[0]));
      if(j<0) return t;
      const a=t[j],b=t[(j+1)%3],c=t[(j+2)%3];
      append.push([id,b,c]); return [a,id,c];
    }
    if(cell!==sourceCell) return t;
    append.push([t[1],t[2],id],[t[2],t[0],id]); return [t[0],t[1],id];
  }).concat(append);
  const errors=shapeErrors(shape); if(errors.length) throw new Error(errors[0]);
  return {shape,index:id};
}

export function moveShapePoint(original,index,target) {
  const shape=cloneShape(original || initialShape());
  if (!shape.points[index]) throw new Error("Unknown shape point");
  shape.points[index]=[...shape.points[index].slice(0,2),...target];
  const errors=shapeErrors(shape); if(errors.length) throw new Error(errors[0]);
  return shape;
}

// Delete only the affected cells, preserving all surviving control positions
// and survivor-to-survivor edges. A common triangulation must be valid in both
// source and deformed space, otherwise the whole edit is refused.
export function deleteShapePoints(original, indices) {
  const shape = cloneShape(original || initialShape());
  const errors = shapeErrors(shape);
  if (errors.length) throw new Error(errors[0]);
  const remove = new Set(indices);
  if (!remove.size || [...remove].some(i => !Number.isInteger(i) || i < 0 || i >= shape.points.length))
    throw new Error("Select a point to delete");
  if ([...remove].some(i => i < 4)) throw new Error("The four original cage corners are required; move them or reset the shape");
  const fail = () => { throw new Error("Deleting this point would fold the shape; move nearby points first"); };
  const affected = shape.triangles.filter(t => t.some(i => remove.has(i)));
  const parent = affected.map((_, i) => i);
  const root = i => { while (parent[i] !== i) i = parent[i]; return i; };
  const edges = new Map();
  for (const [cell, triangle] of affected.entries()) for (let i = 0; i < 3; i++) {
    const a = triangle[i], b = triangle[(i+1)%3], key = [Math.min(a,b),Math.max(a,b)].join(":");
    const other = edges.get(key);
    if (other !== undefined && (remove.has(a) || remove.has(b))) parent[root(cell)] = root(other);
    else edges.set(key, cell);
  }
  const components = new Map();
  affected.forEach((t, i) => {
    const key = root(i);
    if (!components.has(key)) components.set(key, []);
    components.get(key).push(t);
  });
  const replacements = [];
  for (const cells of components.values()) {
    const boundary = new Map();
    for (const triangle of cells) for (let i = 0; i < 3; i++) {
      const a = triangle[i], b = triangle[(i+1)%3], key = [Math.min(a,b),Math.max(a,b)].join(":");
      if (boundary.has(key)) boundary.delete(key);
      else boundary.set(key, [a,b]);
    }
    const next = new Map(), previous = new Set();
    for (const [a,b] of boundary.values()) {
      if (next.has(a) || previous.has(b)) fail();
      next.set(a,b); previous.add(b);
    }
    const start = Math.min(...next.keys()), loop = [];
    let point = start;
    do {
      if (point === undefined || loop.includes(point) || loop.length >= boundary.size) fail();
      loop.push(point); point = next.get(point);
    } while (point !== start);
    if (loop.length !== boundary.size) fail();
    let polygon = loop.filter(i => !remove.has(i));
    if (polygon.length < 3) fail();
    const first = polygon.indexOf(Math.min(...polygon));
    polygon = polygon.slice(first).concat(polygon.slice(0,first));
    replacements.push(...triangulateDeletion(shape.points, polygon, fail));
  }
  const remap = new Map();
  shape.points = shape.points.filter((_, i) => {
    if (remove.has(i)) return false;
    remap.set(i, remap.size); return true;
  });
  setShapeHelpers(shape,(shape.helpers || []).filter(i=>!remove.has(i)).map(i=>remap.get(i)));
  shape.triangles = shape.triangles.filter(t => !t.some(i => remove.has(i)))
    .concat(replacements).map(t => t.map(i => remap.get(i)));
  const invalid = shapeErrors(shape);
  if (invalid.length) fail();
  return shape;
}

export function deleteShapePoint(original, index) {
  return deleteShapePoints(original, [index]);
}

function triangulateDeletion(points, polygon, fail) {
  const n = polygon.length;
  const source = polygon.map(i => points[i].slice(0,2));
  const target = polygon.map(i => points[i].slice(2));
  const adjacent = (i,j) => j === i+1 || (i === 0 && j === n-1);
  function diagonal(poly, i, j) {
    const a = poly[i], b = poly[j];
    for (let k = 0; k < n; k++) {
      const l = (k+1)%n;
      if (k === i || k === j || l === i || l === j) continue;
      if (intersects(a,b,poly[k],poly[l])) return false;
    }
    const p = [(a[0]+b[0])/2,(a[1]+b[1])/2];
    let inside = false;
    for (let k = 0; k < n; k++) {
      const c = poly[k], d = poly[(k+1)%n];
      if (Math.abs(cross(c,d,p)) <= E && p[0] >= Math.min(c[0],d[0])-E && p[0] <= Math.max(c[0],d[0])+E && p[1] >= Math.min(c[1],d[1])-E && p[1] <= Math.max(c[1],d[1])+E) return false;
      if ((c[1] > p[1]) !== (d[1] > p[1]) && p[0] < (d[0]-c[0])*(p[1]-c[1])/(d[1]-c[1])+c[0]) inside = !inside;
    }
    return inside;
  }
  const allowed = Array.from({length:n}, () => Array(n).fill(false));
  const split = Array.from({length:n}, () => Array(n).fill(-1));
  for (let i = 0; i < n; i++) for (let j = i+1; j < n; j++) {
    allowed[i][j] = adjacent(i,j) || (diagonal(source,i,j) && diagonal(target,i,j));
    if (j === i+1) split[i][j] = i;
  }
  for (let span = 2; span < n; span++) for (let i = 0; i+span < n; i++) {
    const j = i+span;
    if (!allowed[i][j]) continue;
    for (let k = i+1; k < j; k++) {
      if (split[i][k] < 0 || split[k][j] < 0 || !allowed[i][k] || !allowed[k][j]) continue;
      if (cross(source[i],source[k],source[j]) <= E || cross(target[i],target[k],target[j]) <= E) continue;
      split[i][j] = k; break;
    }
  }
  if (split[0][n-1] < 0) fail();
  const triangles = [];
  function emit(i,j) {
    if (j <= i+1) return;
    const k = split[i][j];
    triangles.push([polygon[i],polygon[k],polygon[j]]);
    emit(i,k); emit(k,j);
  }
  emit(0,n-1);
  return triangles;
}

// Every region of the outside extension is affine too. These convex cells
// partition the inside cage, four boundary strips and four corner quadrants.
function cells(shape, bounds) {
  const {left:l,right:r,bottom:b,top:t}=bounds;
  const cells=shape.triangles.map(tri=>tri.map(i=>shape.points[i].slice(0,2)));
  const edges=new Map();
  for(const tri of shape.triangles) for(let i=0;i<3;i++) {
    const a=tri[i],b=tri[(i+1)%3],k=[Math.min(a,b),Math.max(a,b)].join(":");
    if(edges.has(k)) edges.delete(k); else edges.set(k,[shape.points[a],shape.points[b]]);
  }
  for(const [a,z] of edges.values()) {
    if(Math.abs(a[1])<=E && Math.abs(z[1])<=E) cells.push([[a[0],b],[z[0],b],[z[0],0],[a[0],0]]);
    else if(Math.abs(a[0]-1)<=E && Math.abs(z[0]-1)<=E) cells.push([[1,a[1]],[r,a[1]],[r,z[1]],[1,z[1]]]);
    else if(Math.abs(a[1]-1)<=E && Math.abs(z[1]-1)<=E) cells.push([[z[0],1],[a[0],1],[a[0],t],[z[0],t]]);
    else if(Math.abs(a[0])<=E && Math.abs(z[0])<=E) cells.push([[l,z[1]],[0,z[1]],[0,a[1]],[l,a[1]]]);
  }
  cells.push([[l,b],[0,b],[0,0],[l,0]],[[1,b],[r,b],[r,0],[1,0]],[[1,1],[r,1],[r,t],[1,t]],[[l,1],[0,1],[0,t],[l,t]]);
  return cells.filter(c=>Math.abs(c.reduce((sum,p,i)=>sum+p[0]*c[(i+1)%c.length][1]-p[1]*c[(i+1)%c.length][0],0))>1e-12);
}
function clip(poly,a,b) {
  const out=[];
  for(let i=0;i<poly.length;i++) {
    const p=poly[i],q=poly[(i+1)%poly.length],dp=cross(a,b,p),dq=cross(a,b,q);
    if(dp>=-1e-10) out.push(p);
    if((dp>=0)!==(dq>=0)) {const f=dp/(dp-dq);out.push([p[0]+(q[0]-p[0])*f,p[1]+(q[1]-p[1])*f]);}
  }
  return out;
}
export function warpTriangles(shape, triangles) {
  if(!shape) return triangles;
  const coords=triangles.flat();
  const xs=coords.filter((_,i)=>i%2===0),ys=coords.filter((_,i)=>i%2===1);
  const regions=cells(shape,{left:Math.min(0,...xs),right:Math.max(1,...xs),bottom:Math.min(0,...ys),top:Math.max(1,...ys)});
  const result=[];
  for(const tri of triangles) for(const region of regions) {
    let poly=[[tri[0],tri[1]],[tri[2],tri[3]],[tri[4],tri[5]]];
    for(let i=0;i<region.length && poly.length;i++) poly=clip(poly,region[i],region[(i+1)%region.length]);
    for(let i=1;i+1<poly.length;i++) {
      if(Math.abs(cross(poly[0],poly[i],poly[i+1]))<1e-12) continue;
      result.push([poly[0],poly[i],poly[i+1]].flatMap(p=>mapShape(shape,p)));
    }
  }
  return result;
}

export function warpSegment(shape,a,b) {
  if(!shape) return [[a,b]];
  const regions=cells(shape,{left:Math.min(0,a[0],b[0])-1,right:Math.max(1,a[0],b[0])+1,bottom:Math.min(0,a[1],b[1])-1,top:Math.max(1,a[1],b[1])+1});
  const cuts=[0,1],d=[b[0]-a[0],b[1]-a[1]];
  for(const region of regions) for(let i=0;i<region.length;i++) {
    const p=region[i],q=region[(i+1)%region.length],e=[q[0]-p[0],q[1]-p[1]],den=d[0]*e[1]-d[1]*e[0];
    if(Math.abs(den)<1e-12) continue;
    const f=((p[0]-a[0])*e[1]-(p[1]-a[1])*e[0])/den,g=((p[0]-a[0])*d[1]-(p[1]-a[1])*d[0])/den;
    if(f>E && f<1-E && g>=-E && g<=1+E) cuts.push(f);
  }
  cuts.sort((a,b)=>a-b);
  const unique=cuts.filter((f,i)=>!i || f-cuts[i-1]>E);
  const pts=unique.map(f=>mapShape(shape,[a[0]+d[0]*f,a[1]+d[1]*f]));
  return pts.slice(1).map((p,i)=>[pts[i],p]);
}
