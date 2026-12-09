import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { initialShape, insertShapePoint, moveShapePoint, mapShape } from '../app/shape.js';
import { prepareShapeSources, prepareShapePreservation, improveShapeTopology, solveShapePreservation } from '../app/shape-preservation.js';
import { pieceBaseSurfacePolicy, pieceShapeVisibleControls, projectPieceShapePoint,
  insertPieceShapePoint, preparePieceShapeMove, movePreparedPieceShape, deletePieceShapePoint, resetPieceShape } from '../app/stage-doc.js';
import { validateBaseSurfaces, basePointEditable, surfaceBreakpoints, prepareBaseSurfaces } from '../app/base-surfaces.js';

const fixture=JSON.parse(readFileSync(new URL('../../../tests/fixtures/shapes/legacy_battlefield_preserve.json',import.meta.url)));
const definition={category:'base',collisionReference:{width:171,height:50},collisionSegments:fixture.outline_segments.map(line=>({
  from:[-85.5+fixture.outline_points[line.a].x*171,-25+fixture.outline_points[line.a].y*50],
  to:[-85.5+fixture.outline_points[line.b].x*171,-25+fixture.outline_points[line.b].y*50],
  direction:['','floor','ceiling','lwall','rwall'][line.kind],
}))};
const catalog={definition:()=>definition};
const piece={type:'arbitrary_name',x:0,y:-25,width:171,height:50,rotation:0,surface:{}};
const close=(a,b)=>a.forEach((v,i)=>assert.ok(Math.abs(v-b[i])<2e-6,`${a} != ${b}`));

test('base category and source collision protect bases without restricting unrelated solids or floor-only platforms',()=>{
  assert.ok(pieceBaseSurfacePolicy(piece,catalog));
  assert.equal(pieceBaseSurfacePolicy(piece,{definition:()=>({...definition,category:'surface'})}),null);
  assert.equal(pieceBaseSurfacePolicy(piece,{definition:()=>({...definition,collisionSegments:definition.collisionSegments.filter(s=>s.direction==='floor')})}),null);
  assert.deepEqual(pieceShapeVisibleControls(piece,catalog),[]);
  assert.deepEqual(pieceShapeVisibleControls(piece,catalog,true),[]);
});

test('ledge collars use physical distance independently of floor tessellation and component scale',()=>{
  const policy=pieceBaseSurfacePolicy(piece,catalog);
  assert.equal(basePointEditable(policy,[4.9/171,1]),false);
  assert.equal(basePointEditable(policy,[5.1/171,1]),true);
  const wider=pieceBaseSurfacePolicy({...piece,width:342},catalog);
  assert.equal(basePointEditable(wider,[4.9/342,1]),false);
  assert.equal(basePointEditable(wider,[5.1/342,1]),true);
  assert.equal(basePointEditable(policy,[fixture.outline_points[5].x,fixture.outline_points[5].y]),false);
  assert.equal(projectPieceShapePoint(piece,catalog,[0,1]),null);
  assert.throws(()=>insertPieceShapePoint(piece,catalog,[0,1]),/ledges are protected/);
});

test('both modes reject the former outward-divot edit and expose only editable top points',()=>{
  const p=fixture.outline_points[5],shape=prepareShapeSources(initialShape(),[[p.x,p.y],[.5,1]]);
  const item={...piece,shape},before=structuredClone(shape);
  for(const stretch of [false,true]) {
    assert.deepEqual(pieceShapeVisibleControls(item,catalog,stretch),[5]);
    assert.throws(()=>preparePieceShapeMove(item,catalog,4,stretch),/Only the top surface/);
    assert.throws(()=>deletePieceShapePoint(item,catalog,4,stretch),/protected/);
  }
  assert.deepEqual(shape,before);
});

test('Battlefield peaks preserve every point on underside and ledge collars, then delete and reload',()=>{
  const inserted=insertPieceShapePoint(piece,catalog,[.5,1]),item={...piece,shape:inserted.shape};
  for(const stretch of [false,true]) {
    const prepared=preparePieceShapeMove(item,catalog,inserted.index,stretch);
    const result=movePreparedPieceShape(prepared,inserted.index,[.5,1.2],stretch);
    close(result.points[inserted.index].slice(2),[.5,1.2]);
    for(const line of prepared.base.protectedSegments) for(let i=0;i<=20;i++) {
      const source=line.a.map((v,j)=>v+(line.b[j]-v)*i/20);
      close(mapShape(result,source),source);
    }
    const saved=JSON.parse(JSON.stringify(result));
    assert.doesNotThrow(()=>preparePieceShapeMove({...piece,shape:saved},catalog,inserted.index,stretch));
    const deleted=deletePieceShapePoint({...piece,shape:saved},catalog,inserted.index,stretch);
    validateBaseSurfaces(deleted,prepared.base);
    close(mapShape(deleted,[.5,1]),[.5,1]);
  }
});

test('a steep top edit refuses atomically and a later valid target still works',()=>{
  const inserted=insertPieceShapePoint(piece,catalog,[.5,1]),item={...piece,shape:inserted.shape};
  for(const stretch of [false,true]) {
    const prepared=preparePieceShapeMove(item,catalog,inserted.index,stretch);
    const before=JSON.stringify(prepared);
    assert.throws(()=>movePreparedPieceShape(prepared,inserted.index,[.5,4],stretch),/wall|fold/);
    assert.equal(JSON.stringify(prepared),before);
    const valid=movePreparedPieceShape(prepared,inserted.index,[.5,1.1],stretch);
    close(valid.points[inserted.index].slice(2),[.5,1.1]);
  }
});

test('existing unsafe fields remain untouched and require an explicit reset',()=>{
  const unsafe={...piece,shape:fixture.shape},before=JSON.stringify(unsafe);
  assert.throws(()=>insertPieceShapePoint(unsafe,catalog,[.5,1.2]),/Reset Shape/);
  assert.throws(()=>preparePieceShapeMove(unsafe,catalog,fixture.selected),/Reset Shape/);
  assert.equal(JSON.stringify(unsafe),before);
});

test('validation detects a bent protected segment even when both source endpoints stay fixed',()=>{
  const rectangle={definition:()=>({category:'base',collisionReference:{width:100,height:50}})};
  const item={...piece,width:100,height:50};
  let shape=insertShapePoint(initialShape(),[.5,0]).shape;
  shape=moveShapePoint(shape,4,[.5,.1]);
  const policy=pieceBaseSurfacePolicy(item,rectangle);
  assert.throws(()=>validateBaseSurfaces(shape,policy),/protected ledge or underside/);
  assert.ok(policy.protectedSegments.some(line=>surfaceBreakpoints(shape,line).length>2));
});

test('floor guard includes component rotation',()=>{
  const inserted=insertPieceShapePoint(piece,catalog,[.5,1]);
  const item={...piece,rotation:40,shape:inserted.shape};
  const prepared=preparePieceShapeMove(item,catalog,inserted.index,true);
  assert.throws(()=>movePreparedPieceShape(prepared,inserted.index,[.5,1.5],true),/wall/);
});

test('imported surface overrides cannot bypass protected base semantics',()=>{
  const line=pieceBaseSurfacePolicy(piece,catalog).lines.find(line=>line.kind==='lwall');
  const unsafe={...piece,collisionKinds:[{source:[line.a,line.b],kind:'floor'}]};
  assert.throws(()=>insertPieceShapePoint(unsafe,catalog,[.5,1]),/Reset Shape/);
  const same={...piece,collisionKinds:[{source:[line.b,line.a],kind:'left_wall'}]};
  assert.doesNotThrow(()=>insertPieceShapePoint(same,catalog,[.5,1]));
  assert.deepEqual(resetPieceShape(unsafe,catalog),{...unsafe,shape:null,collisionKinds:[]});
  const other={definition:()=>({...definition,category:'surface'})};
  assert.deepEqual(resetPieceShape(unsafe,other),{...unsafe,shape:null});
});

test('paired motion permits an unpaired fixed collision intersection, never an unpaired free control',()=>{
  let shape=insertShapePoint(initialShape(),[.25,1]).shape;
  shape=insertShapePoint(shape,[.75,1]).shape;
  shape=prepareShapePreservation(shape,4,0,5);
  shape=prepareShapeSources(shape,[[.13,.6]]);
  const unpaired=shape.points.length-1;
  const fixed=shape.points.map((p,i)=>i===unpaired || p.slice(0,2).some(v=>v===0 || v===1));
  const policy={metric:[171,50],axis:0,thin:false,fixed};
  const result=solveShapePreservation(shape,4,[.25,1.1],policy,5);
  assert.deepEqual(result.points[unpaired],shape.points[unpaired]);
  close(result.points[4].slice(2),[.25,1.1]);
  close(result.points[5].slice(2),[.75,1.1]);
  assert.throws(()=>solveShapePreservation(shape,4,[.25,1.1],{...policy,fixed:fixed.map((v,i)=>i===unpaired?false:v)},5),/Ambiguous mirrored/);
});

// The Python contract supplies current production catalog rows, including the
// reviewed portable bases. Standalone Node still runs the small geometry cases.
if(process.env.MELEE_BASE_CATALOG) {
  const rows=JSON.parse(readFileSync(process.env.MELEE_BASE_CATALOG));
  for(const row of rows) for(const stretch of [false,true]) for(const scale of [.5,1,1.75]) {
    test(`${row.id} top editing preserves recovery boundary (${stretch?'Stretch':'Preserve'}, scale ${scale})`,()=>{
      const catalog={definition:()=>row.definition};
      let item={...row.piece,width:row.piece.width*scale,height:row.piece.height*scale};
      const policy=pieceBaseSurfacePolicy(item,catalog);
      assert.ok(policy,'Reviewed base must have a protected source outline');
      const length=line=>Math.hypot(...line.a.map((v,i)=>(v-line.b[i])*policy.metric[i]));
      const line=[...policy.floors].sort((a,b)=>length(b)-length(a))[0];
      const source=line.a.map((v,i)=>(v+line.b[i])/2);
      const inserted=insertPieceShapePoint(item,catalog,source);
      item={...item,shape:inserted.shape};
      let prepared=preparePieceShapeMove(item,catalog,inserted.index,stretch);
      item.shape=movePreparedPieceShape(prepared,inserted.index,[source[0],source[1]+4/policy.metric[1]],stretch);
      // Reopening a saved edit and moving it again must not consume a fresh set
      // of hidden constraints, nor lose protection on intermediate line bends.
      item.shape=JSON.parse(JSON.stringify(item.shape));
      item.shape.points=item.shape.points.map(point=>point.map(Math.fround));
      prepared=preparePieceShapeMove(item,catalog,inserted.index,stretch);
      const count=prepared.rest.points.length;
      item.shape=movePreparedPieceShape(prepared,inserted.index,[source[0],source[1]+5/policy.metric[1]],stretch);
      assert.ok(item.shape.points.length<=count+4,'Repeated edit unexpectedly multiplies constraints');
      validateBaseSurfaces(item.shape,policy);
      close(item.shape.points[inserted.index].slice(2),[source[0],source[1]+5/policy.metric[1]]);
      for(const protectedLine of policy.protectedSegments) for(let i=0;i<=32;i++) {
        const p=protectedLine.a.map((v,n)=>v+(protectedLine.b[n]-v)*i/32);
        close(mapShape(item.shape,p),p);
      }
    });
  }
}

test('Battlefield center peak then both quarter peaks stays editable after save and mode changes',()=>{
  for(const stretch of [false,true]) {
    let item={...piece};
    const handles=[];
    for(const [x,y] of [[.5,1.16],[.25,1.18],[.75,1.18]]) {
      const inserted=insertPieceShapePoint(item,catalog,mapShape(item.shape,[x,1]));
      item={...item,shape:inserted.shape};handles.push(inserted.index);
      const prepared=preparePieceShapeMove(item,catalog,inserted.index,stretch);
      item.shape=movePreparedPieceShape(prepared,inserted.index,[x,y],stretch);
    }
    item.shape=JSON.parse(JSON.stringify(item.shape));
    for(const mode of [stretch,!stretch]) {
      const index=handles[1],prepared=preparePieceShapeMove(item,catalog,index,mode);
      item.shape=movePreparedPieceShape(prepared,index,[.25,1.2],mode);
      close(item.shape.points[handles[0]].slice(2),[.5,1.16]);
      close(item.shape.points[handles[2]].slice(2),[.75,1.18]);
      validateBaseSurfaces(item.shape,prepared.base);
    }
  }
});

test('protected identity tolerance accepts float32 reload error independently of piece scale',()=>{
  const shape=initialShape();
  for(const p of shape.points) p[2]+=2e-6;
  for(const scale of [.5,1,3]) {
    const policy=pieceBaseSurfacePolicy({...piece,width:piece.width*scale,height:piece.height*scale},catalog);
    assert.doesNotThrow(()=>validateBaseSurfaces(shape,policy,{existing:true}));
    const moved=structuredClone(shape);
    for(const p of moved.points) p[2]+=.0001;
    assert.throws(()=>validateBaseSurfaces(moved,policy,{existing:true}),/Reset Shape/);
  }
});

test('center then symmetric quarter edits keep fixed constraints sparse and preserve the saved center bend',()=>{
  for(const x of [.25,.7410597801]) {
    let item={...piece};
    const center=insertPieceShapePoint(item,catalog,[.5,1]);item.shape=center.shape;
    let prepared=preparePieceShapeMove(item,catalog,center.index);
    item.shape=movePreparedPieceShape(prepared,center.index,[.5,1.16]);
    const selected=insertPieceShapePoint(item,catalog,mapShape(item.shape,[x,1]));item.shape=selected.shape;
    const mirror=insertPieceShapePoint(item,catalog,mapShape(item.shape,[1-x,1]));item.shape=mirror.shape;
    prepared=preparePieceShapeMove(item,catalog,selected.index);
    const old=prepared.rest;
    let rest=prepareShapePreservation(old,selected.index,0,mirror.index,false,prepared.policy.fixed);
    rest=improveShapeTopology(rest,prepared.policy.metric,prepared.lockedEdge);
    rest=prepareBaseSurfaces(rest,prepared.base);
    // Preparation can only change the mesh partition, including at the old
    // center bend; it must not reshape the already edited surface or body.
    for(let ix=0;ix<=20;ix++) for(let iy=0;iy<=10;iy++) {
      const source=[ix/20,iy/10];close(mapShape(rest,source),mapShape(old,source));
    }
    const target=rest.points[selected.index].slice(2);target[1]+=.08;
    const result=solveShapePreservation(rest,selected.index,target,
      {...prepared.policy,fixed:prepared.fixed(rest)},mirror.index);
    assert.ok(result.points.length<=48,'Fixed asymmetric intersections exhausted the cage budget');
    close(result.points[selected.index].slice(2),target);
    close(result.points[mirror.index].slice(2),[rest.points[mirror.index][2],rest.points[mirror.index][3]+.08]);
    close(mapShape(result,[.5,1]),[.5,1.16]);
    validateBaseSurfaces(result,prepared.base);
  }
});
