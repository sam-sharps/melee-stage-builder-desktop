// Edit-time counterpart of grcustomeditpreserve.inc. Results are ordinary
// cages with explicit generated-support roles; render/import never run this solver.
import { cloneShape, initialShape, mapShape, shapeErrors, setShapeHelpers, SHAPE_EPSILON as E, SHAPE_MAX_POINTS } from './shape.js';

const cross = (a,b,c) => (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0]);
const near = (a,b) => Math.abs(a[0]-b[0]) <= E && Math.abs(a[1]-b[1]) <= E;
const finite = x => Number.isFinite(x) && Math.abs(x) <= 3.402823466e38;
function mirrorIndex(shape,index) {
  const source = [1-shape.points[index][0],shape.points[index][1]];
  const exact = shape.points.findIndex(p => near(p,source));
  if (exact >= 0) return exact;
  const matches = shape.points.flatMap((p,i) => Math.abs(p[0]-source[0]) <= 1e-4 && Math.abs(p[1]-source[1]) <= 1e-4 ? [i] : []);
  return matches.length > 1 ? -2 : matches[0] ?? -1;
}
function valid(shape, point, mirror, axis) {
  const errors = shapeErrors(shape);
  if (errors.length) throw new Error(errors[0]);
  if (!Number.isInteger(point) || point < 0 || point >= shape.points.length ||
      !Number.isInteger(mirror) || mirror < -1 || mirror >= shape.points.length || (axis !== 0 && axis !== 1))
    throw new Error('Unknown shape point or preservation axis');
}
function ensureSource(shape, source) {
  if (shape.points.some(p => near(p, source))) return;
  if (shape.points.length === SHAPE_MAX_POINTS) throw new Error('Point limit reached; delete an added point or undo an edit');
  const cell = shape.triangles.findIndex(t => {
    const [a,b,c] = t.map(i => shape.points[i]), area = cross(a,b,c);
    return Math.min(cross(source,b,c)/area,cross(a,source,c)/area,cross(a,b,source)/area) >= -E;
  });
  if (cell < 0) throw new Error('Shape has a gap');
  const original = shape.triangles[cell];
  let edge = null;
  for (let i=0; i<3; i++) {
    const a = original[(i+1)%3], b = original[(i+2)%3];
    if (Math.abs(cross(shape.points[a],shape.points[b],source)) > E) continue;
    const p = shape.points[a], q = shape.points[b];
    const axis = Math.abs(q[0]-p[0]) >= Math.abs(q[1]-p[1]) ? 0 : 1;
    const f = Math.max(0,Math.min(1,(source[axis]-p[axis])/(q[axis]-p[axis])));
    source = [p[0]+f*(q[0]-p[0]),p[1]+f*(q[1]-p[1])];
    edge = [a,b];
    break;
  }
  const target = mapShape(shape,source), index = shape.points.length;
  const triangles = shape.triangles.map(t => [...t]), append = [];
  if (!edge) {
    triangles[cell] = [original[0],original[1],index];
    append.push([original[1],original[2],index],[original[2],original[0],index]);
  } else shape.triangles.forEach((t,i) => {
    const j = t.findIndex((a,j) => (a === edge[0] && t[(j+1)%3] === edge[1]) || (a === edge[1] && t[(j+1)%3] === edge[0]));
    if (j < 0) return;
    triangles[i] = [t[j],index,t[(j+2)%3]];
    append.push([index,t[(j+1)%3],t[(j+2)%3]]);
  });
  shape.points.push([...source,...target]);
  shape.triangles = triangles.concat(append);
  const errors = shapeErrors(shape);
  if (errors.length) throw new Error(errors[0]);
}
// Materialize immutable collision vertices without changing the old field.
// Call only when a real movement starts; selection and mode changes stay lazy.
export function prepareShapeSources(original, sources) {
  const shape = cloneShape(original || initialShape());
  for (const source of sources) ensureSource(shape,source);
  return shape;
}

// Match grCustomEditShapeImproveTopology: improve physical source-cell angles
// only across an affine region. Old non-affine edges preserve saved bends.
export function improveShapeTopology(original, metric, lockedEdge=null) {
  const errors=shapeErrors(original);
  if (errors.length) throw new Error(errors[0]);
  if (!Array.isArray(metric) || metric.length !== 2 || !metric.every(v => finite(v) && v !== 0))
    throw new Error('Shape dimensions must be finite and nonzero');
  const shape=cloneShape(original), scale=Math.max(...metric.map(Math.abs)), m=metric.map(v=>Math.abs(v)/scale);
  for (let pass=0;pass<16;pass++) {
    let changed=0;
    for (let i=0;i<shape.triangles.length;i++) {
      let flipped=false;
      for (let k=0;k<3 && !flipped;k++) for (let j=i+1;j<shape.triangles.length && !flipped;j++) {
        const t=shape.triangles[i], u=shape.triangles[j], a=t[k], b=t[(k+1)%3], c=t[(k+2)%3];
        const edge=u.findIndex((index,n)=>index===b && u[(n+1)%3]===a);
        if (edge<0) continue;
        const d=u[(edge+2)%3], [pa,pb,pc,pd]=[a,b,c,d].map(index=>shape.points[index]);
        if (lockedEdge?.(pa,pb)) continue;
        if (cross(pc,pd,pb)<=E || cross(pd,pc,pa)<=E) continue;
        const cotangent=p=>{
          const ax=(pa[0]-p[0])*m[0], ay=(pa[1]-p[1])*m[1];
          const bx=(pb[0]-p[0])*m[0], by=(pb[1]-p[1])*m[1];
          return (ax*bx+ay*by)/Math.abs(ax*by-ay*bx);
        };
        const co=cotangent(pc), op=cotangent(pd);
        if (!finite(co+op) || co+op>=-16*E*Math.max(1,Math.abs(co),Math.abs(op))) continue;
        const [ta,tb,tc]=t.map(index=>shape.points[index]), area=cross(ta,tb,tc);
        const wa=cross(pd,tb,tc)/area, wb=cross(ta,pd,tc)/area, wc=1-wa-wb;
        if ([2,3].some(n=>Math.abs(wa*ta[n]+wb*tb[n]+wc*tc[n]-pd[n])>E)) continue;
        if (cross(pc.slice(2),pd.slice(2),pb.slice(2))<=E || cross(pd.slice(2),pc.slice(2),pa.slice(2))<=E) continue;
        shape.triangles[i]=[c,d,b];shape.triangles[j]=[d,c,a];
        changed++;flipped=true;
      }
    }
    if (!changed) break;
  }
  const resultErrors=shapeErrors(shape);
  if (resultErrors.length) throw new Error(resultErrors[0]);
  return shape;
}

function section(shape, tangent, axis) {
  const crossings = [0,1];
  for (const t of shape.triangles) for (let j=0; j<3; j++) {
    const a = shape.points[t[j]], b = shape.points[t[(j+1)%3]], at = a[axis], bt = b[axis];
    if ((at < tangent && bt < tangent) || (at > tangent && bt > tangent) || at === bt) continue;
    const f = (tangent-at)/(bt-at), across = Math.max(0,Math.min(1,a[1-axis]+f*(b[1-axis]-a[1-axis])));
    if (!crossings.some(value => Math.abs(value-across) <= E)) crossings.push(across);
  }
  for (const across of crossings) ensureSource(shape,axis ? [across,tangent] : [tangent,across]);
}

export function prepareShapePreservation(original, point, axis, mirror=-1, thin=false, fixed=null) {
  const rest = original || initialShape();
  valid(rest,point,mirror,axis);
  const shape = cloneShape(rest);
  if (thin && !axis) for (const point of rest.points) section(shape,point[0],0);
  section(shape,rest.points[point][axis],axis);
  if (mirror >= 0 && mirror !== point) section(shape,rest.points[mirror][axis],axis);
  if (mirror >= 0) for (const [i,p] of [...shape.points].entries()) {
    const other = mirrorIndex(shape,i);
    if (other === -2 || (other >= 0 && mirrorIndex(shape,other) !== i)) throw new Error('Ambiguous mirrored shape points');
    if (other >= 0 || (i<rest.points.length && fixed?.[i] && i!==point && i!==mirror)) continue;
    let x = 1-p[0];
    if (!axis) {
      if (Math.abs(x-rest.points[point][0]) <= 1e-4) x=rest.points[point][0];
      else if (Math.abs(x-rest.points[mirror][0]) <= 1e-4) x=rest.points[mirror][0];
    }
    ensureSource(shape,[x,p[1]]);
  }
  setShapeHelpers(shape,[...(rest.helpers || []),...shape.points.flatMap((_,i)=>i>=rest.points.length?[i]:[])]);
  return shape;
}

function transport(rest,point,mirror,dx,dy,result) {
  const a = rest.points[point][0], b = mirror >= 0 ? rest.points[mirror][0] : a;
  rest.points.forEach((p,i) => {
    const sign = Math.abs(p[0]-a) <= E ? 1 : mirror >= 0 && Math.abs(p[0]-b) <= E ? -1 : 0;
    if (!sign) return;
    result.points[i][2] = p[2]+dx*sign;
    result.points[i][3] = p[3]+dy;
  });
}

// A single owned rest-system cache. No references to a caller's mutable cage,
// current target, local rotations or right-hand side survive here.
let preparedArap = null;
const sameRows = (a,b) => a.length === b.length && a.every((row,i) =>
  row.length === b[i].length && row.every((value,j) => value === b[i][j]));

function factorArap(rest,point,mirror,axis,metric,fixed) {
  const previous = preparedArap;
  if (previous && previous.point === point && previous.mirror === mirror &&
      previous.axis === axis && previous.metric.every((v,i) => v === metric[i]) &&
      previous.fixed.every((v,i) => v === fixed[i]) &&
      previous.fixed.length === fixed.length && sameRows(previous.rest.points,rest.points) &&
      sameRows(previous.rest.triangles,rest.triangles) &&
      sameRows([previous.rest.helpers || []],[rest.helpers || []])) return previous;
  preparedArap = null;
  const count = rest.points.length;
  const p = rest.points.map(v => [v[2]*metric[0],v[3]*metric[1]]);
  const edges = [], seen = new Set(), diagonal = Array(count).fill(0);
  for (const t of rest.triangles) for (let i=0; i<3; i++) {
    const a = Math.min(t[i],t[(i+1)%3]), b = Math.max(t[i],t[(i+1)%3]), key = `${a}:${b}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const length2 = (p[a][0]-p[b][0])**2+(p[a][1]-p[b][1])**2;
    if (!finite(length2) || length2 <= 1e-10) throw new Error('Shape edges are too small to preserve');
    const weight = 1/length2, edge = {a,b,weight};
    edges.push(edge);
    diagonal[a] += weight; diagonal[b] += weight;
  }
  const a = rest.points[point][axis], b = mirror >= 0 ? rest.points[mirror][axis] : a;
  const distances = rest.points.map(p => Math.min(Math.abs(p[axis]-a),Math.abs(p[axis]-b)));
  const farthest = Math.max(...distances);
  const tether = distances.map((d,i) => diagonal[i]*(.0025+.5*(farthest > E ? d/farthest : 0)**4));
  const pairs = mirror >= 0 ? rest.points.map((_,i) => mirrorIndex(rest,i)) : [];
  pairs.forEach((j,i)=>{
    if(j>=0 && mirrorIndex(rest,j)===i) return;
    // Protected collision intersections need not be symmetric. An unpaired
    // fixed anchor has zero displacement and is not a free symmetry variable.
    if(!fixed[i] || i===point || i===mirror) throw new Error('Ambiguous mirrored shape points');
    pairs[i]=-1;
  });
  const denominator = diagonal.map((v,i) => v+tether[i]);
  const systems = [];
  for (let dim=0;dim<2;dim++) {
    const group=Array(count).fill(-1), sign=Array(count).fill(0), vertices=[];
    let n=0;
    for (let i=0;i<count;i++) {
      const pair=mirror>=0 ? pairs[i] : -1;
      if (fixed[i] || i===point || i===mirror || group[i]>=0 || (dim===0 && pair===i)) continue;
      group[i]=n;sign[i]=1;vertices.push(i);
      if (pair>i && !fixed[pair] && pair!==point && pair!==mirror) {
        group[pair]=n;sign[pair]=dim===0 ? -1 : 1;
      }
      n++;
    }
    const constant=Array(n).fill(0), selected=[Array(n).fill(0),Array(n).fill(0)];
    const matrix=Array.from({length:n},()=>Array(n).fill(0));
    for (let i=0;i<count;i++) if (group[i]>=0) {
      matrix[group[i]][group[i]]+=denominator[i];
      if (mirror>=0) constant[group[i]]-=sign[i]*denominator[i]*p[i][dim];
    }
    for (const {a,b,weight} of edges) {
      for (const [vertex,other] of [[a,b],[b,a]]) {
        const g=group[vertex];
        if (g<0) continue;
        if (mirror>=0 || group[other]<0) constant[g]+=sign[vertex]*weight*p[other][dim];
        if (other===point || other===mirror) selected[other===point?0:1][g]+=sign[vertex]*weight;
      }
      const u=group[a],v=group[b],coefficient=weight*sign[a]*sign[b];
      if (u<0 || v<0) continue;
      if (u===v) matrix[u][u]-=2*coefficient;
      else matrix[Math.max(u,v)][Math.min(u,v)]-=coefficient;
    }
    if (dim===1 && mirror<0) {
      systems.push({...systems[0],constant,selected});
      continue;
    }
    const scale=matrix.map((row,i)=>1/Math.sqrt(row[i])),inverse=[];
    if (scale.some(v=>!finite(v) || v<=0)) throw new Error('Shape is too distorted to preserve');
    for (let i=0;i<n;i++) for (let j=0;j<=i;j++) matrix[i][j]=(matrix[i][j]*scale[i])*scale[j];
    for (let i=0;i<n;i++) {
      let pivot=matrix[i][i];
      for (let j=0;j<i;j++) {
        let value=matrix[i][j];
        for (let k=0;k<j;k++) value-=matrix[i][k]*matrix[k][k]*matrix[j][k];
        matrix[i][j]=value*inverse[j];
        pivot-=matrix[i][j]*matrix[i][j]*matrix[j][j];
      }
      matrix[i][i]=pivot;inverse[i]=1/pivot;
      if (!finite(pivot) || pivot<=0 || !finite(inverse[i]) || inverse[i]<=0)
        throw new Error('Shape is too distorted to preserve');
    }
    systems.push({group,sign,vertices,constant,selected,matrix,scale,inverse,n});
  }
  preparedArap={rest:cloneShape(rest),point,mirror,axis,metric:[...metric],fixed:[...fixed],p,edges,tether,pairs,systems};
  return preparedArap;
}

function solveGlobal(system,rhs,q) {
  const {p,point,mirror,systems,fixed}=system;
  for (let dim=0;dim<2;dim++) {
    const {group,sign,vertices,constant,selected,matrix,scale,inverse,n}=systems[dim];
    const delta=q[point][dim]-p[point][dim],other=mirror>=0 ? q[mirror][dim]-p[mirror][dim] : 0;
    const reduced=constant.map((v,i)=>v+selected[0][i]*delta+selected[1][i]*other);
    if (mirror<0) vertices.forEach((vertex,i)=>{reduced[i]+=rhs[vertex][dim];});
    else group.forEach((g,i)=>{if(g>=0) reduced[g]+=sign[i]*rhs[i][dim];});
    const work=reduced.map((v,i)=>v*scale[i]),solution=Array(n).fill(0);
    for (let i=0;i<n;i++) for (let j=0;j<i;j++) work[i]-=matrix[i][j]*work[j];
    for (let i=n-1;i>=0;i--) {
      let value=work[i]*inverse[i];
      for (let j=i+1;j<n;j++) value-=matrix[j][i]*solution[j];
      solution[i]=value;
      if (!finite(value)) throw new Error('Shape is too distorted to preserve');
    }
    if (mirror<0) vertices.forEach((vertex,i)=>{q[vertex][dim]=solution[i]*scale[i];});
    else group.forEach((g,i)=>{
      if (g>=0) q[i][dim]=p[i][dim]+sign[i]*solution[g]*scale[g];
      else if (!fixed[i] && i!==point && i!==mirror) q[i][dim]=p[i][dim];
    });
  }
}

function solveArap(rest,point,mirror,dx,dy,metric,axis,fixed,result) {
  const system=factorArap(rest,point,mirror,axis,metric,fixed);
  const {p,edges,tether,pairs}=system,count=p.length;
  const q=result.points.map(v=>[v[2]*metric[0],v[3]*metric[1]]);
  dx *= metric[0]; dy *= metric[1];
  function constrain() {
    if (mirror >= 0) pairs.forEach((j,i) => {
      if (fixed[i] || fixed[j]) return;
      if (j === i) q[i][0] = p[i][0];
      else if (j > i) {
        const dx = ((q[i][0]-p[i][0])-(q[j][0]-p[j][0]))*.5;
        const dy = ((q[i][1]-p[i][1])+(q[j][1]-p[j][1]))*.5;
        q[i] = [p[i][0]+dx,p[i][1]+dy]; q[j] = [p[j][0]-dx,p[j][1]+dy];
      }
    });
    fixed.forEach((anchor,i) => {if (anchor) q[i] = [...p[i]];});
    q[point] = [p[point][0]+(mirror === point ? 0 : dx),p[point][1]+dy];
    if (mirror >= 0 && mirror !== point) q[mirror] = [p[mirror][0]-dx,p[mirror][1]+dy];
  }
  constrain();
  for (let iteration=0; iteration<5; iteration++) {
    const rotation = Array.from({length:count},() => [0,0]);
    for (const {a,b,weight} of edges) {
      const px = p[a][0]-p[b][0], py = p[a][1]-p[b][1], qx = q[a][0]-q[b][0], qy = q[a][1]-q[b][1];
      const c = weight*(qx*px+qy*py), s = weight*(qy*px-qx*py);
      rotation[a][0] += c; rotation[b][0] += c; rotation[a][1] += s; rotation[b][1] += s;
    }
    const rhs = p.map((v,i) => [tether[i]*v[0],tether[i]*v[1]]);
    for (const r of rotation) {
      const length = Math.hypot(...r), [c,s] = r;
      r[0] = length > 1e-6 ? c/length : 1; r[1] = length > 1e-6 ? s/length : 0;
    }
    for (const {a,b,weight} of edges) {
      const c = (rotation[a][0]+rotation[b][0])*.5, s = (rotation[a][1]+rotation[b][1])*.5;
      const px = p[a][0]-p[b][0], py = p[a][1]-p[b][1];
      const x = weight*(c*px-s*py), y = weight*(s*px+c*py);
      rhs[a][0] += x; rhs[a][1] += y; rhs[b][0] -= x; rhs[b][1] -= y;
    }
    solveGlobal(system,rhs,q);
  }
  result.points.forEach((v,i) => {
    v[2] = fixed[i] ? rest.points[i][2] : q[i][0]/metric[0];
    v[3] = fixed[i] ? rest.points[i][3] : q[i][1]/metric[1];
  });
}

export function solveShapePreservation(rest, point, target, {metric,axis,thin,fixed}, mirror=-1) {
  valid(rest,point,mirror,axis);
  if (!Array.isArray(target) || target.length !== 2 || !target.every(finite) ||
      !Array.isArray(metric) || metric.length !== 2 || !metric.every(v => finite(v) && v !== 0))
    throw new Error('Shape dimensions and point position must be finite');
  const dx = mirror === point ? 0 : target[0]-rest.points[point][2], dy = target[1]-rest.points[point][3];
  const result = cloneShape(rest);
  if (dx === 0 && dy === 0) return result;
  fixed ||= rest.points.map(p => p.slice(0,2).some(v => v <= E || v >= 1-E));
  if (fixed.length !== rest.points.length) throw new Error('Invalid fixed shape controls');
  if (thin && !axis) transport(rest,point,mirror,dx,dy,result);
  else solveArap(rest,point,mirror,dx,dy,metric.map(Math.abs),axis,fixed,result);
  result.points[point][2] = mirror === point ? rest.points[point][2] : target[0];
  result.points[point][3] = target[1];
  if (mirror >= 0 && mirror !== point) {
    result.points[mirror][2] = rest.points[mirror][2]-dx;
    result.points[mirror][3] = rest.points[mirror][3]+dy;
  }
  const errors = shapeErrors(result);
  if (errors.length) throw new Error(errors[0]);
  return result;
}
