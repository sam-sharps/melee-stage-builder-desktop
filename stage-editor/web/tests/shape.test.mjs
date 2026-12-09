import test from 'node:test';
import assert from 'node:assert/strict';
import {initialShape,shapeErrors,normalizeShape,setShapeHelpers,deleteShapePoints,shapeBoundaryEdges,projectShapeBoundary,insertShapeBoundaryPoint,insertShapePoint,moveShapePoint,mapShape,warpTriangles,warpSegment} from '../app/shape.js';
import {fromSaved,toSaved,pieceSegments,pieceShapeBounds,shapePointToWorld,shapeWorldToPoint} from '../app/stage-doc.js';
const close=(a,b,e=1e-7)=>assert.ok(a.every((v,i)=>Math.abs(v-b[i])<e),`${a} != ${b}`);
const area=t=>Math.abs((t[2]-t[0])*(t[5]-t[1])-(t[4]-t[0])*(t[3]-t[1]))/2;

test('editor insertion snaps inside and outside cursors to outline, never the diagonal',()=>{
  for(const [cursor,expected] of [[[.4,.6],[.4,1]],[[.4,3],[.4,1]],[[-2,.4],[0,.4]],[[2,.4],[1,.4]],[[.4,-3],[.4,0]]]) {
    const {shape,index,added}=insertShapeBoundaryPoint(null,cursor);
    assert.equal(added,true);assert.equal(index,4);
    close(shape.points[index].slice(0,2),expected);
    close(shape.points[index].slice(2),expected);
    assert.equal(shape.triangles.length,3);
    assert.deepEqual(shapeErrors(shape),[]);
  }
  assert.deepEqual(shapeBoundaryEdges(initialShape()),[[0,1],[1,2],[2,3],[3,0]]);
  close(projectShapeBoundary(null,[.5,.5]).source,[.5,0]); // stable tie
});

test('thin platform projection measures actual distances, including rotation and scale',()=>{
  const piece={x:20,y:30,width:160,height:6,rotation:37,type:'platform',surface:{}};
  const frame=pieceShapeBounds(piece,{definition:()=>({category:'platform'})});
  const cursorWorld=shapePointToWorld(piece,frame,[.1,.6]);
  const cursor=shapeWorldToPoint(piece,frame,cursorWorld);
  const nearest=projectShapeBoundary(null,cursor,[frame.right-frame.left,frame.top-frame.bottom]);
  close(nearest.source,[.1,1]);
  // In normalized coordinates the left edge is nearer; that is wrong for a
  // platform that is 160 units wide and only 6 units tall.
  close(projectShapeBoundary(null,cursor).source,[0,.6]);
  const inserted=insertShapeBoundaryPoint(null,cursor,[160,6]);
  close(inserted.shape.points[4],[.1,1,.1,1]);
});

test('deformed edge projection preserves its field and weights the sloping segment',()=>{
  const shape=moveShapePoint(initialShape(),2,[1.2,1.4]);
  const cursor=[.25,.9],scale=[100,10],projection=projectShapeBoundary(shape,cursor,scale);
  const along=(cursor[0]*120*100+(cursor[1]-1)*4*10)/(120*120+4*4);
  close(projection.source,[along,1]);
  close(projection.target,[1.2*along,1+.4*along]);
  const inserted=insertShapeBoundaryPoint(shape,cursor,scale);
  for(let i=0;i<100;i++) {
    const point=[(i%10)/3-1,Math.floor(i/10)/3-1];
    close(mapShape(inserted.shape,point),mapShape(shape,point));
  }
  assert.deepEqual(shapeErrors(inserted.shape),[]);
});

test('legacy interior controls remain editable but never receive new points',()=>{
  const legacy=insertShapePoint(initialShape(),[.5,.5]).shape;
  const inserted=insertShapeBoundaryPoint(legacy,[.5,.5]);
  assert.equal(inserted.shape.points.length,6);
  assert.deepEqual(inserted.shape.points[4],[.5,.5,.5,.5]);
  close(inserted.shape.points[5],[1,.5,1,.5]);
  assert.deepEqual(shapeErrors(moveShapePoint(inserted.shape,4,[.55,.55])),[]);
});

test('boundary insertion selects existing vertices and refuses capacity without mutation',()=>{
  const original=initialShape(),unchanged=structuredClone(original);
  const corner=insertShapeBoundaryPoint(original,[-2,-3],[100,5]);
  assert.equal(corner.added,false);assert.equal(corner.index,0);
  assert.deepEqual(corner.shape,unchanged);assert.deepEqual(original,unchanged);
  let shape=original;
  for(let i=1;i<=60;i++) shape=insertShapeBoundaryPoint(shape,[i/61,2]).shape;
  assert.equal(shape.points.length,64);assert.equal(shape.triangles.length,62);
  assert.deepEqual(shapeErrors(shape),[]);
  const saved=structuredClone(shape);
  assert.throws(()=>insertShapeBoundaryPoint(shape,[.2,-3]),/64 points/);
  assert.deepEqual(shape,saved);
  const selected=insertShapeBoundaryPoint(shape,[2,2]);
  assert.equal(selected.added,false);assert.equal(selected.index,2);
  assert.deepEqual(selected.shape,saved);
  assert.throws(()=>projectShapeBoundary(shape,[NaN,0]),/finite/);
});

test('inserting inside, on shared edge and boundary preserves the entire existing field',()=>{
  let shape=moveShapePoint(initialShape(),2,[1.25,1.1]);
  for(const source of [[.5,.5],[.7,.2],[.4,0],[0,.7]]) {
    const samples=Array.from({length:100},(_,i)=>[(i%10)/9,Math.floor(i/10)/9]);
    const expected=samples.map(p=>mapShape(shape,p));
    shape=insertShapePoint(shape,mapShape(shape,source)).shape;
    samples.forEach((p,i)=>close(mapShape(shape,p),expected[i]));
    assert.deepEqual(shapeErrors(shape),[]);
  }
  assert.equal(shape.points.length,8);
});

test('center-edge topology is deterministic and dragging changes only target values',()=>{
  const added=insertShapePoint(initialShape(),[.5,.5]);
  assert.deepEqual(added.shape.triangles,[[2,4,1],[0,4,3],[4,0,1],[4,2,3]]);
  const moved=moveShapePoint(added.shape,4,[.7,.6]);
  assert.deepEqual(moved.triangles,added.shape.triangles);
  moved.points.forEach((p,i)=>assert.deepEqual(p.slice(0,2),added.shape.points[i].slice(0,2)));
  close(mapShape(moved,[.5,.5]),[.7,.6]);
  assert.throws(()=>moveShapePoint(moved,4,[2,.6]),/fold|cross/);
  assert.throws(()=>insertShapePoint(moved,[0,0]),/already/);
  assert.throws(()=>moveShapePoint(moved,0,[NaN,0]),/finite/);
});

test('64-control stress reaches122 triangles without float edge slivers',()=>{
  let shape=initialShape();
  for(let i=0;i<60;i++) shape=insertShapePoint(shape,[(i%10+1)/11,(Math.floor(i/10)+1)/7]).shape;
  assert.equal(shape.points.length,64);assert.equal(shape.triangles.length,122);
  assert.throws(()=>insertShapePoint(shape,[.01,.01]),/64 points/);
});

test('outside art uses agreed affine extension, including nonzero edge controls',()=>{
  let shape=initialShape();
  shape.points=shape.points.map(([x,y])=>[x,y,2*x+.2,3*y-.1]);
  for(const p of [[-1,.5],[2,2],[.5,-2]]) close(mapShape(shape,p),[2*p[0]+.2,3*p[1]-.1]);
  shape=insertShapePoint(initialShape(),[.5,1]).shape;
  shape=moveShapePoint(shape,4,[.5,1.3]);
  close(mapShape(shape,[.5,2]),[.5,2.3]);
  close(mapShape(shape,[.25,2]),[.25,2.15]);
});

test('positive interior triangles do not permit inverted exterior strips',()=>{
  const shape=initialShape();shape.points[3]=[0,1,2,3];
  assert.match(shapeErrors(shape)[0],/outside extension/);
});

test('floor-only collision cage falls back around local origin, not floor height',()=>{
  const piece={type:'platform',x:20,y:30,width:100,height:12,rotation:0,surface:{}};
  const catalog={definition:()=>({category:'platform'})};
  const line=pieceSegments(piece,catalog)[0];
  assert.equal(line.a.y,36);
  assert.deepEqual(pieceShapeBounds(piece,catalog),{left:-50,right:50,bottom:-6,top:6});
});

test('mesh triangles and collision split at field boundaries, including exterior strips',()=>{
  let shape=insertShapePoint(initialShape(),[.5,.5]).shape;
  shape=moveShapePoint(shape,4,[.65,.6]);
  const line=warpSegment(shape,[0,.5],[1,.5]);
  assert.ok(line.length>=2);
  assert.ok(line.flat().some(p=>Math.abs(p[0]-.65)<1e-6 && Math.abs(p[1]-.6)<1e-6));
  const tri=[-1,-1,2,-1,2,2], identity=warpTriangles(initialShape(),[tri]);
  assert.ok(identity.length>1);close([identity.reduce((sum,t)=>sum+area(t),0)],[area(tri)]);
  const warped=warpTriangles(shape,[[0,0,1,0,1,1],[0,0,1,1,0,1]]);
  assert.ok(warped.flat().some(v=>Math.abs(v-.65)<1e-6));
  close([warped.reduce((sum,t)=>sum+area(t),0)],[1]);
});

test('saved components and primitive blocks retain shape without aliasing or motion rebasing',()=>{
  const shape=insertShapePoint(initialShape(),[.5,.5]).shape;
  const source={name:'shaped',blocks:[{id:'base',type:'solid',x:20,y:30,width:100,height:40,rotation:30,shape,motion:{type:'linear',dx:20,dy:0,period:240}}]};
  const doc=fromSaved(source),saved=toSaved(doc);
  assert.deepEqual(saved.blocks[0].shape,shape);
  assert.deepEqual(saved.blocks[0].motion,{...source.blocks[0].motion,phase:0});
  saved.blocks[0].shape.points[0][2]=99;
  assert.equal(doc.pieces[0].shape.points[0][2],0);
  assert.equal(source.blocks[0].shape.points[0][2],0);
  const catalog={definition:()=>null};
  assert.equal(pieceSegments(doc.pieces[0],catalog).length,4);
  assert.deepEqual(pieceShapeBounds(doc.pieces[0],catalog),{left:-50,right:50,bottom:-20,top:20});
});


test('generated roles validate, survive normalization and compact after deletion',()=>{
  let shape=insertShapePoint(initialShape(),[.3,1]).shape;
  shape=insertShapePoint(shape,[.7,1]).shape;
  const legacy=structuredClone(shape);
  setShapeHelpers(shape,[5]);
  assert.equal(shape.version,2);
  assert.deepEqual(normalizeShape(JSON.parse(JSON.stringify(shape))),shape);
  for(const helpers of [[5,5],[-1],[6],[true],null]) {
    assert.throws(()=>normalizeShape({...shape,helpers}),/helper/);
  }
  assert.throws(()=>normalizeShape({...shape,version:1}),/helper/);
  const deleted=deleteShapePoints(shape,[4]);
  assert.deepEqual(deleted.helpers,[4]);
  assert.deepEqual(deleted.points[4],shape.points[5]);
  assert.deepEqual(normalizeShape({...shape,helpers:[]}),legacy);
  const selected=insertShapeBoundaryPoint(shape,[.7,1]);
  assert.equal(selected.index,5);assert.equal(selected.added,false);
  assert.deepEqual(selected.shape,legacy);
  assert.deepEqual(shape.helpers,[5]); // no aliasing
});
