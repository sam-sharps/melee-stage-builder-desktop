// Base reshape safety is independent of Preserve/Stretch. Keep the source
// policy in sync with the native editor: original walls/underside and a five
// world-unit collar around floor/nonfloor junctions remain unchanged.
import { mapShape, initialShape, SHAPE_EPSILON as E, SHAPE_MAX_TRIANGLES } from './shape.js';
import { prepareShapeSources } from './shape-preservation.js';

const COLLAR = 5;
// Saved fields use float32 in the game. Match its normalized identity guard;
// a fixed world-space tolerance incorrectly rejects large, untouched bases.
const FIXED_TOLERANCE = 16 * E;
const near = (a,b) => [0,1].every(i=>Math.abs(a[i]-b[i])<=E);
const lerp = (a,b,t) => a.map((v,i)=>v+(b[i]-v)*t);
const cross = (a,b,c) => (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0]);

export function pointOnSurface(point,{a,b}) {
  const d=b.map((v,i)=>v-a[i]), length=d[0]**2+d[1]**2;
  if(length<=1e-12) return false;
  const t=Math.max(0,Math.min(1,((point[0]-a[0])*d[0]+(point[1]-a[1])*d[1])/length));
  return near(point,lerp(a,b,t));
}

export function baseSurfacePolicy(lines,metric) {
  const floors=lines.filter(line=>line.kind==='floor'), other=lines.filter(line=>line.kind!=='floor');
  if(!floors.length || !other.length) return null;
  const anchors=[];
  for(const floor of floors) for(const p of [floor.a,floor.b])
    if(other.some(line=>pointOnSurface(p,line)) && !anchors.some(q=>near(p,q))) anchors.push(p);
  const protectedSegments=[...other];
  for(const line of floors) {
    const d=line.b.map((v,i)=>(v-line.a[i])*metric[i]), length=d[0]**2+d[1]**2, spans=[];
    for(const anchor of anchors) {
      const o=line.a.map((v,i)=>(v-anchor[i])*metric[i]);
      const dot=o[0]*d[0]+o[1]*d[1], disc=dot*dot-length*(o[0]**2+o[1]**2-COLLAR**2);
      if(length<=1e-12 || disc<0) continue;
      const from=Math.max(0,(-dot-Math.sqrt(disc))/length), to=Math.min(1,(-dot+Math.sqrt(disc))/length);
      if(to-from>E) spans.push([from,to]);
    }
    spans.sort((a,b)=>a[0]-b[0]);
    const merged=[];
    for(const span of spans) {
      const previous=merged.at(-1);
      if(previous && span[0]<=previous[1]+E) previous[1]=Math.max(previous[1],span[1]);
      else merged.push([...span]);
    }
    for(const [from,to] of merged) protectedSegments.push({...line,a:lerp(line.a,line.b,from),b:lerp(line.a,line.b,to)});
  }
  return {lines,floors,protectedSegments,anchors,metric};
}

export function basePointEditable(policy,point) {
  return policy.floors.some(line=>pointOnSurface(point,line)) &&
    policy.anchors.every(p=>Math.hypot(...p.map((v,i)=>(v-point[i])*policy.metric[i]))>COLLAR+E);
}

// All breakpoints of the piecewise affine field along a source segment. Checking
// only its two original vertices misses bends introduced inside the segment.
export function surfaceBreakpoints(shape,{a,b}) {
  shape ||= initialShape();
  const cuts=[0,1], d=b.map((v,i)=>v-a[i]);
  for(const triangle of shape.triangles) for(let i=0;i<3;i++) {
    const p=shape.points[triangle[i]],q=shape.points[triangle[(i+1)%3]];
    const e=[q[0]-p[0],q[1]-p[1]], den=d[0]*e[1]-d[1]*e[0];
    if(Math.abs(den)<1e-12) continue;
    const t=((p[0]-a[0])*e[1]-(p[1]-a[1])*e[0])/den;
    const u=((p[0]-a[0])*d[1]-(p[1]-a[1])*d[0])/den;
    if(t>E && t<1-E && u>=-E && u<=1+E) cuts.push(t);
  }
  cuts.sort((a,b)=>a-b);
  return cuts.filter((t,i)=>!i || t-cuts[i-1]>E).map(t=>lerp(a,b,t));
}

// Remove a crossing diagonal only when the replacement convex cells represent
// the same old field. Existing bends must instead keep their true intersection.
function flipCrossing(shape,triangle,edge,line) {
  const t=shape.triangles[triangle], a=t[edge],b=t[(edge+1)%3],c=t[(edge+2)%3];
  for(let j=0;j<shape.triangles.length;j++) {
    if(j===triangle) continue;
    const u=shape.triangles[j], k=u.findIndex((id,n)=>id===b && u[(n+1)%3]===a);
    if(k<0) continue;
    const d=u[(k+2)%3],[pa,pb,pc,pd]=[a,b,c,d].map(i=>shape.points[i]);
    const ca=cross(line.a,line.b,pc),da=cross(line.a,line.b,pd);
    if(ca*da<0 && Math.abs(ca)>E && Math.abs(da)>E) return false;
    if(cross(pc,pd,pb)<=E || cross(pd,pc,pa)<=E ||
      cross(pc.slice(2),pd.slice(2),pb.slice(2))<=E || cross(pd.slice(2),pc.slice(2),pa.slice(2))<=E) return false;
    const ab=[pb[0]-pa[0],pb[1]-pa[1]],cd=[pd[0]-pc[0],pd[1]-pc[1]],ac=[pc[0]-pa[0],pc[1]-pa[1]];
    const den=ab[0]*cd[1]-ab[1]*cd[0];
    if(!den) return false;
    const f=(ac[0]*cd[1]-ac[1]*cd[0])/den,g=(ac[0]*ab[1]-ac[1]*ab[0])/den;
    if(f<0 || f>1 || g<0 || g>1 ||
      [2,3].some(i=>Math.abs(pa[i]+f*(pb[i]-pa[i])-pc[i]-g*(pd[i]-pc[i]))>E)) return false;
    shape.triangles[triangle]=[c,d,b];shape.triangles[j]=[d,c,a];
    return true;
  }
  return false;
}

function prepareSurface(shape,line) {
  let rest=prepareShapeSources(shape,[line.a,line.b]);
  const delta=line.b.map((v,i)=>v-line.a[i]),length=Math.hypot(...delta);
  for(let pass=0;pass<SHAPE_MAX_TRIANGLES*3;pass++) {
    let changed=false;
    for(let i=0;i<rest.triangles.length && !changed;i++) for(let k=0;k<3 && !changed;k++) {
      const t=rest.triangles[i],p=rest.points[t[k]],q=rest.points[t[(k+1)%3]];
      const pa=cross(line.a,line.b,p),qa=cross(line.a,line.b,q);
      // Nearly collinear edges already have endpoints fixing their interval.
      // Dividing their tiny cross products invents arbitrary extra controls.
      if(!((pa>E*length && qa<-E*length) || (qa>E*length && pa<-E*length))) continue;
      const u=pa/(pa-qa),point=lerp(p.slice(0,2),q.slice(0,2),u);
      const at=((point[0]-line.a[0])*delta[0]+(point[1]-line.a[1])*delta[1])/(length*length);
      if(at<=E || at>=1-E) continue;
      if(!flipCrossing(rest,i,k,line)) {
        const count=rest.points.length;
        rest=prepareShapeSources(rest,[point]);
        if(rest.points.length===count) throw new Error('Cannot preserve this protected surface');
      }
      changed=true;
    }
    if(!changed) return rest;
  }
  throw new Error('Point limit reached; delete an added point or undo an edit');
}

export function prepareBaseSurfaces(shape,policy) {
  let rest=shape;
  for(const line of policy.protectedSegments) rest=prepareSurface(rest,line);
  return rest;
}

export function validateBaseSurfaces(shape,policy,{existing=false}={}) {
  if(!policy) return shape;
  if(policy.conflictingKinds) throw new Error('This base has changed surface types. Reset Shape restores its original outline and automatic types.');
  if(!shape) return shape;
  for(const line of policy.protectedSegments) for(const source of surfaceBreakpoints(shape,line)) {
    const target=mapShape(shape,source);
    if(target.some((v,i)=>Math.abs(v-source[i])>FIXED_TOLERANCE))
      throw new Error(existing ? 'This base has reshaped ledges or underside. Reset Shape before reshaping its top.' : 'This would change a protected ledge or underside.');
  }
  for(const line of policy.floors) {
    const points=surfaceBreakpoints(shape,line);
    for(let i=1;i<points.length;i++) {
      const source=lerp(points[i-1],points[i],.5);
      for(const triangle of shape.triangles) {
        const [a,b,c]=triangle.map(index=>shape.points[index]), area=cross(a,b,c);
        if(Math.min(cross(source,b,c)/area,cross(a,source,c)/area,cross(a,b,source)/area)<-E) continue;
        const localX=-((b[3]-a[3])*(c[1]-a[1])-(c[3]-a[3])*(b[1]-a[1]))/area*policy.metric[1]/policy.metric[0];
        const localY=((b[2]-a[2])*(c[1]-a[1])-(c[2]-a[2])*(b[1]-a[1]))/area;
        const angle=(policy.rotation || 0)*Math.PI/180;
        const nx=localX*Math.cos(angle)-localY*Math.sin(angle), ny=localX*Math.sin(angle)+localY*Math.cos(angle);
        if(ny<=0 || Math.abs(nx)>ny+E)
          throw new Error(existing ? 'The top is too steep to remain a floor. Reduce the piece rotation or reset its shape.' : 'This slope would turn the top surface into a wall.');
        break;
      }
    }
  }
  return shape;
}

export function projectBaseSurface(shape,policy,target) {
  let best=null;
  for(const line of policy.floors) {
    const sources=surfaceBreakpoints(shape,line);
    for(let i=1;i<sources.length;i++) {
      const a=mapShape(shape,sources[i-1]),b=mapShape(shape,sources[i]);
      const delta=b.map((v,n)=>(v-a[n])*policy.metric[n]), offset=target.map((v,n)=>(v-a[n])*policy.metric[n]);
      const length=delta[0]**2+delta[1]**2;
      if(length<=1e-12) continue;
      const t=Math.max(0,Math.min(1,(offset[0]*delta[0]+offset[1]*delta[1])/length));
      const distance=Math.hypot(offset[0]-t*delta[0],offset[1]-t*delta[1]);
      if(best && distance>=best.distance) continue;
      const source=lerp(sources[i-1],sources[i],t), projected=lerp(a,b,t);
      const index=(shape || initialShape()).points.findIndex(p=>near(p,source));
      best={source,target:projected,index:index<0?null:index,distance};
    }
  }
  return best && basePointEditable(policy,best.source) ? best : null;
}
