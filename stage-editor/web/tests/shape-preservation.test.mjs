import test from 'node:test';
import assert from 'node:assert/strict';
import { pieceShapePreservation, pieceShapeVisibleControls, preparePieceShapeMove, movePreparedPieceShape, deletePieceShapePoint } from '../app/stage-doc.js';
import { initialShape, insertShapePoint, moveShapePoint, mapShape, shapeErrors, normalizeShape, setShapeHelpers } from '../app/shape.js';
import { prepareShapePreservation, solveShapePreservation } from '../app/shape-preservation.js';

const piece = { type:'sample', x:0, y:0, width:100, height:10, rotation:0, surface:{} };
const catalog = segments => ({ definition: () => ({
  category:'surface', collisionReference:{width:100,height:10}, collisionSegments:segments,
}) });
const edge = (from,to,direction='floor') => ({from,to,direction});

test('thin policy recognizes a connected original floor chain without component names', () => {
  const definitions = catalog([edge([-50,5],[0,5]),edge([50,5],[0,5])]);
  const policy = pieceShapePreservation(piece,definitions,[.5,1]);
  assert.deepEqual(policy,{metric:[100,10],axis:0,thin:true});
  assert.equal(pieceShapePreservation({...piece,rotation:67},definitions,[.5,1]).thin,true);
  assert.equal(pieceShapePreservation({...piece,height:21},definitions,[.5,1]).thin,false);
});

test('walls, gaps, overlapping floor runs and branches do not receive thin-floor policy', () => {
  for (const segments of [
    [edge([-50,5],[50,5]),edge([50,5],[50,-5],'rwall')],
    [edge([-50,5],[-10,5]),edge([10,5],[50,5])],
    [edge([-50,5],[20,5]),edge([0,5],[50,5])],
    [edge([-50,5],[0,5]),edge([0,5],[50,5]),edge([0,5],[50,0])],
  ]) assert.equal(pieceShapePreservation(piece,catalog(segments),[.5,1]).thin,false);
});

test('general preservation chooses physical source-edge orientation and prefers floor at corner ties', () => {
  const segments = [edge([50,5],[50,-5],'rwall'),edge([-50,5],[50,5]),
    edge([50,-5],[-50,-5],'ceiling'),edge([-50,-5],[-50,5],'lwall')];
  const definitions = catalog(segments);
  assert.equal(pieceShapePreservation(piece,definitions,[1,.5]).axis,1);
  assert.equal(pieceShapePreservation(piece,definitions,[1,1]).axis,0);
  assert.equal(pieceShapePreservation(piece,definitions,[.5,0]).axis,0);
});

test('Preserve retains all boundary grips and hides only interior supports; Stretch exposes every control', () => {
  const definitions = catalog([edge([-50,5],[50,5])]);
  let shape = insertShapePoint(initialShape(),[.5,1]).shape;
  shape = insertShapePoint(shape,[.5,0]).shape;
  shape = insertShapePoint(shape,[.5,.5]).shape;
  assert.deepEqual(pieceShapeVisibleControls({...piece,shape},definitions),[0,1,2,3,4,5]);
  assert.deepEqual(pieceShapeVisibleControls({...piece,shape},definitions,true),[0,1,2,3,4,5,6]);
});

test('a base whose bounding-box corners miss its outline still has usable boundary controls', () => {
  const definitions = catalog([edge([-50,0],[0,5]),edge([0,5],[50,0]),
    edge([50,0],[0,-5],'ceiling'),edge([0,-5],[-50,0],'ceiling')]);
  assert.deepEqual(pieceShapeVisibleControls(piece,definitions),[0,1,2,3]);
});

const close = (a,b,tolerance=1e-7) => a.forEach((value,i) => assert.ok(Math.abs(value-b[i])<tolerance,`${a} != ${b}`));
const makeRest = () => prepareShapePreservation(insertShapePoint(initialShape(),[.5,1]).shape,4,0);

for(const [file,units] of [['fountain_base_outline.json',6],['scuttle_awning_outline.json',4]]) {
  test(`${file}: Stretch escapes only the hidden cap and retains roles after reload`,async()=>{
    const {readFileSync}=await import('node:fs');
    const fixture=JSON.parse(readFileSync(new URL(`../../../tests/fixtures/shapes/${file}`,import.meta.url)));
    const [left,bottom,right,top]=fixture.bounds,width=right-left,height=top-bottom;
    const definitions={definition:()=>({category:'surface',collisionReference:{width,height},collisionSegments:fixture.lines.map(line=>({
      from:[left+line[4]*width,bottom+line[5]*height],to:[left+line[6]*width,bottom+line[7]*height],
      direction:['','floor','ceiling','lwall','rwall'][line[3]],
    }))})};
    const floor=fixture.lines.filter(l=>l[3]===1).sort((a,b)=>Math.abs(b[6]-b[4])-Math.abs(a[6]-a[4]))[0];
    const source=[.5,floor[5]],original=insertShapePoint(initialShape(),source).shape;
    const item={...piece,width,height,shape:original};
    const prepared=preparePieceShapeMove(item,definitions,4,true),target=[.5,source[1]+units/height];
    const visible=pieceShapeVisibleControls(item,definitions,true);
    const direct=movePreparedPieceShape(prepared,4,target,true);
    assert.deepEqual(direct.points[4].slice(2),target);
    assert.equal(direct.version,2);assert.ok(direct.helpers.length);
    for(const i of visible) if(i!==4) assert.deepEqual(direct.points[i],original.points[i]);
    for(const line of fixture.lines) for(const p of [line.slice(4,6),line.slice(6,8)]) close(mapShape(direct,p),p,2e-6);
    const handles=pieceShapeVisibleControls({...item,shape:direct},definitions,true);
    assert.ok(direct.helpers.every(i=>!handles.includes(i)));
    const stepped=preparePieceShapeMove(item,definitions,4,true);let result;
    for(let n=1;n<=units;n++)result=movePreparedPieceShape(stepped,4,[.5,source[1]+n/height],true);
    assert.deepEqual(result,direct);
    for(let n=0;n<3;n++) {
      movePreparedPieceShape(stepped,4,[.5,source[1]+(units-1)/height],true);
      assert.deepEqual(movePreparedPieceShape(stepped,4,target,true),direct);
    }
    const saved=normalizeShape(JSON.parse(JSON.stringify(direct)));
    assert.deepEqual(saved,direct);
    const next=preparePieceShapeMove({...item,shape:saved},definitions,4,true);
    const extended=movePreparedPieceShape(next,4,[.5,source[1]+(units+1)/height],true);
    assert.deepEqual(extended.points[4].slice(2),[.5,source[1]+(units+1)/height]);
    for(const i of handles) if(i!==4) assert.deepEqual(extended.points[i],saved.points[i]);
    const deleted=deletePieceShapePoint({...item,shape:extended},definitions,4,true);
    assert.deepEqual(shapeErrors(deleted),[]);
    // A saved role cannot override an actual collision vertex.
    const corner=direct.points.findIndex(p=>p[0]===floor[4]&&p[1]===floor[5]);
    assert.ok(corner>=0);
    const tagged=setShapeHelpers(structuredClone(direct),[...direct.helpers,corner]);
    assert.ok(pieceShapeVisibleControls({...item,shape:tagged},definitions,true).includes(corner));
    assert.ok(!preparePieceShapeMove({...item,shape:tagged},definitions,4,true).rest.helpers.includes(corner));
  });
}

test('sparse support preparation preserves a legacy field inside and outside the cage', () => {
  let shape = moveShapePoint(initialShape(),2,[1.2,1.3]);
  shape = insertShapePoint(shape,mapShape(shape,[.3,1])).shape;
  const before = structuredClone(shape), rest = prepareShapePreservation(shape,4,0);
  assert.deepEqual(shape,before);
  for(let i=0;i<11;i++) for(let j=0;j<11;j++) close(mapShape(shape,[i/5-.5,j/5-.5]),mapShape(rest,[i/5-.5,j/5-.5]));
  assert.deepEqual(shapeErrors(rest),[]);
});

test('thin preservation transports the full depth of each column and leaves distant ends anchored', () => {
  const rest = makeRest(), before = structuredClone(rest);
  const result = solveShapePreservation(rest,4,[.5,5],{metric:[47,2],axis:0,thin:true});
  assert.deepEqual(rest,before);
  close(result.points[4].slice(2),[.5,5]);
  for (const x of [0,.1,.3,.5,.7,1]) for (const y of [-3,0,1,2]) {
    const low = mapShape(result,[x,y]), high = mapShape(result,[x,y+1]);
    close([high[0]-low[0],high[1]-low[1]],[0,1]);
  }
  for (const i of [0,1,2,3]) assert.deepEqual(result.points[i],rest.points[i]);
});

test('thick preservation fixes every boundary and relaxes only hidden supports', () => {
  const rest = makeRest(), policy = {metric:[100,40],axis:0,thin:false};
  const result = solveShapePreservation(rest,4,[.5,1.5],policy);
  close(result.points[4].slice(2),[.5,1.5]);
  for (const [i,p] of rest.points.entries()) if (i !== 4 && p.slice(0,2).some(v => v === 0 || v === 1))
    assert.deepEqual(result.points[i],p);
  assert.ok(result.points.some((p,i) => i !== 4 && p[3] !== rest.points[i][3]));
  assert.deepEqual(shapeErrors(result),[]);
  for(let i=1;i<=8;i++) solveShapePreservation(rest,4,[.5,1+i/16],policy);
  assert.deepEqual(solveShapePreservation(rest,4,[.5,1.5],policy),result);
});

test('thin columns retain an independent bend when another point is moved', () => {
  let shape=insertShapePoint(initialShape(),[.25,1]).shape;
  shape=insertShapePoint(shape,[.75,1]).shape;
  shape=solveShapePreservation(prepareShapePreservation(shape,4,0,-1,true),4,[.25,3],{metric:[100,4],axis:0,thin:true});
  const rest=prepareShapePreservation(shape,5,0,-1,true);
  const result=solveShapePreservation(rest,5,[.75,2],{metric:[100,4],axis:0,thin:true});
  for (const [i,p] of rest.points.entries()) if (Math.abs(p[0]-.75)>1e-6) assert.deepEqual(result.points[i],p);
});

test('both policies materialize immutable outline vertices before moving the field', () => {
  const definitions=catalog([edge([-50,0],[0,5]),edge([0,5],[50,0]),
    edge([50,0],[0,-5],'ceiling'),edge([0,-5],[-50,0],'ceiling')]);
  const source=insertShapePoint(initialShape(),[.25,1]).shape;
  for (const stretch of [false,true]) {
    const {rest,policy}=preparePieceShapeMove({...piece,height:50,shape:source},definitions,4,stretch);
    const result=stretch ? moveShapePoint(rest,4,[.25,1.1]) : solveShapePreservation(rest,4,[.25,1.1],policy);
    for (const point of [[0,.5],[.5,1],[1,.5],[.5,0]]) {
      close(mapShape(rest,point),mapShape(source,point));
      close(mapShape(result,point),mapShape(source,point));
    }
    assert.deepEqual(source.points[4],[.25,1,.25,1]);
  }
});

test('zero movement keeps the prepared rest and invalid edits never mutate it', () => {
  const rest = makeRest(), before = structuredClone(rest), policy = {metric:[100,40],axis:0,thin:false};
  assert.deepEqual(solveShapePreservation(rest,4,rest.points[4].slice(2),policy),rest);
  assert.throws(()=>solveShapePreservation(rest,4,[NaN,1],policy),/finite/);
  assert.throws(()=>solveShapePreservation(rest,4,[2,1],{...policy,thin:true}),/fold|cross/);
  assert.deepEqual(rest,before);
});

test('full-cage preparation fails atomically instead of silently falling back to stretching', () => {
  let shape = initialShape();
  for(let i=0;i<60;i++) shape=insertShapePoint(shape,[(i%10+1)/11,(Math.floor(i/10)+1)/7]).shape;
  const before = structuredClone(shape);
  assert.throws(()=>prepareShapePreservation(shape,4,0),/Point limit reached/);
  assert.deepEqual(shape,before);
});

test('dense legacy base keeps every original and visible control fixed in both modes', async () => {
  const {readFileSync}=await import('node:fs');
  const fixture=JSON.parse(readFileSync(new URL('../../../tests/fixtures/shapes/legacy_battlefield_preserve.json',import.meta.url)));
  const definition={category:'surface',collisionReference:{width:171,height:50},collisionSegments:fixture.outline_segments.map(line=>({
    from:[-85.5+fixture.outline_points[line.a].x*171,-25+fixture.outline_points[line.a].y*50],
    to:[-85.5+fixture.outline_points[line.b].x*171,-25+fixture.outline_points[line.b].y*50],
    direction:['','floor','ceiling','lwall','rwall'][line.kind],
  }))};
  const definitions={definition:()=>definition};
  const item={...piece,width:171,height:50,shape:fixture.shape};
  for (const stretch of [false,true]) for (const delta of [-.03,.03]) {
    const {rest,policy}=preparePieceShapeMove(item,definitions,fixture.selected,stretch);
    const target=[...rest.points[fixture.selected].slice(2)];target[1]+=delta;
    const result=stretch ? moveShapePoint(rest,fixture.selected,target) : solveShapePreservation(rest,fixture.selected,target,policy);
    for (const point of fixture.outline_points) close(mapShape(result,[point.x,point.y]),mapShape(item.shape,[point.x,point.y]),2e-6);
    for (const [i,p] of rest.points.entries()) if (i!==fixture.selected && (stretch || policy.fixed[i])) assert.deepEqual(result.points[i],p);
    assert.deepEqual(shapeErrors(result),[]);
  }
});

test('fresh Battlefield base reaches an 8 or 10 unit peak with every other original fixed', async () => {
  const {readFileSync}=await import('node:fs');
  const fixture=JSON.parse(readFileSync(new URL('../../../tests/fixtures/shapes/legacy_battlefield_preserve.json',import.meta.url)));
  const definition={category:'surface',collisionReference:{width:171,height:50},collisionSegments:fixture.outline_segments.map(line=>({
    from:[-85.5+fixture.outline_points[line.a].x*171,-25+fixture.outline_points[line.a].y*50],
    to:[-85.5+fixture.outline_points[line.b].x*171,-25+fixture.outline_points[line.b].y*50],
    direction:['','floor','ceiling','lwall','rwall'][line.kind],
  }))};
  const definitions={definition:()=>definition}, source=insertShapePoint(initialShape(),[.5,1]).shape;
  for (const stretch of [false,true]) for (const height of [8,10]) {
    const item={...piece,width:171,height:50,shape:source};
    const {rest,policy}=preparePieceShapeMove(item,definitions,4,stretch), target=[.5,1+height/50];
    const result=stretch ? moveShapePoint(rest,4,target) : solveShapePreservation(rest,4,target,policy);
    assert.deepEqual(result.points[4].slice(2),target);
    for (const point of fixture.outline_points) close(mapShape(result,[point.x,point.y]),mapShape(source,[point.x,point.y]),2e-6);
    for (const [i,p] of rest.points.entries()) if (i!==4 && (stretch || policy.fixed[i])) assert.deepEqual(result.points[i],p);
    for (let x=-2;x<=12;x++) for (let y=-2;y<=12;y++) close(mapShape(rest,[x/10,y/10]),mapShape(source,[x/10,y/10]),2e-6);
  }
});

test('topology conditioning preserves a saved non-affine field and all control targets', async () => {
  const {readFileSync}=await import('node:fs');
  const {improveShapeTopology,prepareShapeSources}=await import('../app/shape-preservation.js');
  const fixture=JSON.parse(readFileSync(new URL('../../../tests/fixtures/shapes/legacy_battlefield_preserve.json',import.meta.url)));
  const source=prepareShapeSources(fixture.shape,fixture.outline_points.map(p=>[p.x,p.y]));
  const result=improveShapeTopology(source,[171,50]);
  assert.deepEqual(result.points,source.points);
  assert.notDeepEqual(result.triangles,source.triangles);
  assert.equal(result.triangles.length,source.triangles.length);
  for (let x=-2;x<=12;x++) for (let y=-2;y<=12;y++) close(mapShape(result,[x/10,y/10]),mapShape(source,[x/10,y/10]),2e-6);
});

test('successive underside edits retain earlier bends when a top peak is added', async () => {
  const {readFileSync}=await import('node:fs');
  const {prepareShapeSources}=await import('../app/shape-preservation.js');
  const fixture=JSON.parse(readFileSync(new URL('../../../tests/fixtures/shapes/legacy_battlefield_preserve.json',import.meta.url)));
  const definition={category:'surface',collisionReference:{width:171,height:50},collisionSegments:fixture.outline_segments.map(line=>({
    from:[-85.5+fixture.outline_points[line.a].x*171,-25+fixture.outline_points[line.a].y*50],
    to:[-85.5+fixture.outline_points[line.b].x*171,-25+fixture.outline_points[line.b].y*50],
    direction:['','floor','ceiling','lwall','rwall'][line.kind],
  }))};
  const definitions={definition:()=>definition};
  let shape=initialShape();
  for (const vertex of [4,13,19,14,-1]) {
    const source=vertex<0?[.5,1]:[fixture.outline_points[vertex].x,fixture.outline_points[vertex].y];
    shape=prepareShapeSources(shape,[source]);
    const index=shape.points.findIndex(p=>Math.abs(p[0]-source[0])<1e-6&&Math.abs(p[1]-source[1])<1e-6);
    const before=structuredClone(shape), target=mapShape(shape,source);
    target[1]+=(vertex<0?8:vertex===4||vertex===13?4:2)/50;
    const {rest,policy}=preparePieceShapeMove({...piece,width:171,height:50,shape},definitions,index);
    shape=solveShapePreservation(rest,index,target,policy);
    assert.deepEqual(shape.points[index].slice(2),target);
    assert.deepEqual(shapeErrors(shape),[]);
    for (const [i,p] of rest.points.entries()) if(i!==index&&policy.fixed[i]) assert.deepEqual(shape.points[i],p);
    for (const p of fixture.outline_points) {
      if(Math.abs(p.x-source[0])<1e-6&&Math.abs(p.y-source[1])<1e-6) continue;
      close(mapShape(shape,[p.x,p.y]),mapShape(before,[p.x,p.y]),2e-6);
    }
    // Preparation may retriangulate affine regions, never flatten prior work.
    for(let x=-2;x<=12;x++)for(let y=-2;y<=12;y++)
      close(mapShape(rest,[x/10,y/10]),mapShape(before,[x/10,y/10]),2e-6);
  }
  close(mapShape(shape,[.5,1]),[.5,1.16]);
  for(const vertex of [4,13,19,14]) {
    const p=fixture.outline_points[vertex];
    close(mapShape(shape,[p.x,p.y]),[p.x,p.y+(vertex===4||vertex===13?4:2)/50],2e-6);
  }
});

test('prepared global systems own their rest and remain stable across selection, metric and pin changes', () => {
  const rest=makeRest(), before=structuredClone(rest), target=[.53,1.15];
  const fixed=rest.points.map(p=>p.slice(0,2).some(v=>v===0||v===1));
  const policy={metric:[100,40],axis:0,thin:false,fixed};
  const expected=solveShapePreservation(rest,4,target,policy);
  const cases=[{...policy,metric:[200,40]},{...policy,metric:[100,80]},
    {...policy,axis:1},{...policy,fixed:fixed.map(()=>true)}];
  for(const different of cases) {
    const changed=structuredClone(rest);
    solveShapePreservation(changed,4,target,different);
    changed.points[0][2]=999; // The cache must not retain this borrowed object.
    assert.deepEqual(solveShapePreservation(rest,4,target,policy),expected);
  }
  const allFixed={...policy,fixed:fixed.map(()=>true)};
  const constrained=solveShapePreservation(rest,4,[.5,1.01],allFixed);
  constrained.points.forEach((p,i)=>{if(i!==4)assert.deepEqual(p,rest.points[i]);});
  assert.throws(()=>solveShapePreservation(rest,4,[3,-2],allFixed));
  assert.deepEqual(rest,before);
  assert.deepEqual(solveShapePreservation(rest,4,target,policy),expected);
});

test('below-ledge original controls can pass the source cage edge with other grips fixed', async () => {
  const {readFileSync}=await import('node:fs');
  const {prepareShapeSources}=await import('../app/shape-preservation.js');
  const fixture=JSON.parse(readFileSync(new URL('../../../tests/fixtures/shapes/legacy_battlefield_preserve.json',import.meta.url)));
  const definition={category:'surface',collisionReference:{width:171,height:50},collisionSegments:fixture.outline_segments.map(line=>({
    from:[-85.5+fixture.outline_points[line.a].x*171,-25+fixture.outline_points[line.a].y*50],
    to:[-85.5+fixture.outline_points[line.b].x*171,-25+fixture.outline_points[line.b].y*50],
    direction:['','floor','ceiling','lwall','rwall'][line.kind],
  }))};
  const definitions={definition:()=>definition};
  for(const stretch of [false,true]) for(const vertex of [5,12]) {
    const point=fixture.outline_points[vertex], sign=vertex===5?-1:1;
    const shape=prepareShapeSources(initialShape(),[[point.x,point.y]]), index=shape.points.length-1;
    const prepared=preparePieceShapeMove({...piece,width:171,height:50,shape},definitions,index,stretch);
    const original=structuredClone(prepared.rest);
    let moved;
    for(let units=1;units<=8;units++) {
      const target=[point.x+sign*units/171,point.y];
      moved=movePreparedPieceShape(prepared,index,target,stretch);
      assert.deepEqual(moved.points[index].slice(2),target);
      assert.deepEqual(shapeErrors(moved),[]);
      for(const p of fixture.outline_points) if(p!==point) close(mapShape(moved,[p.x,p.y]),[p.x,p.y],2e-6);
      for(const i of pieceShapeVisibleControls({...piece,width:171,height:50,shape},definitions,stretch))
        if(i!==index) assert.deepEqual(moved.points[i],shape.points[i]);
    }
    assert(moved.points[index][2]<0 || moved.points[index][2]>1);
    assert(moved.points.length>original.points.length);
    const before=structuredClone({rest:prepared.rest,policy:prepared.policy,helperAdapt:prepared.helperAdapt});
    const opposite=fixture.outline_points[vertex===5?12:5];
    assert.throws(()=>movePreparedPieceShape(prepared,index,[opposite.x,opposite.y],stretch),/fold|cross/);
    assert.deepEqual({rest:prepared.rest,policy:prepared.policy,helperAdapt:prepared.helperAdapt},before);
  }
});
