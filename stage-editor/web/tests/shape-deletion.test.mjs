import test from 'node:test';
import assert from 'node:assert/strict';
import { initialShape, insertShapeBoundaryPoint, insertShapePoint, moveShapePoint, mapShape, shapeErrors, deleteShapePoint, deleteShapePoints } from '../app/shape.js';
import { deletePieceShapePoint, fromSaved, toSaved } from '../app/stage-doc.js';
import { prepareShapePreservation, solveShapePreservation } from '../app/shape-preservation.js';

const close = (a,b) => a.forEach((v,i) => assert.ok(Math.abs(v-b[i]) < 1e-6, `${a} != ${b}`));
const samples = Array.from({length:81},(_,i) => [(i%9)/4-0.5,Math.floor(i/9)/4-0.5]);
const piece = {type:'platform',x:0,y:0,width:100,height:4,rotation:0,surface:{}};
const catalog = {definition:() => null};

function peak(height) {
  const inserted = insertShapeBoundaryPoint(null,[.5,1]).shape;
  const rest = prepareShapePreservation(inserted,4,0);
  return solveShapePreservation(rest,4,[.5,height],{metric:[100,4],axis:0,thin:true});
}

test('deleting a stretched edge point reconnects its neighbors without changing their targets', () => {
  const original = moveShapePoint(initialShape(),2,[1.1,1.2]);
  let shape = insertShapeBoundaryPoint(original,[.5,2]).shape;
  shape = moveShapePoint(shape,4,[.5,1.6]);
  const before = structuredClone(shape), deleted = deleteShapePoint(shape,4);
  assert.deepEqual(shape,before);
  assert.deepEqual(deleted.points,original.points);
  assert.deepEqual(shapeErrors(deleted),[]);
  samples.forEach(p => close(mapShape(deleted,p),mapShape(original,p)));
});

test('interior removal preserves surviving point identities, distant cells and source coverage', () => {
  let shape = insertShapePoint(null,[.25,.25]).shape;
  shape = insertShapePoint(shape,[.8,.7]).shape;
  shape = moveShapePoint(shape,4,[.2,.3]);
  shape = moveShapePoint(shape,5,[.85,.75]);
  const deleted = deleteShapePoint(shape,4);
  assert.deepEqual(deleted.points,[...shape.points.slice(0,4),shape.points[5]]);
  assert.deepEqual(shapeErrors(deleted),[]);
  for (const triangle of shape.triangles.filter(t => !t.includes(4))) {
    assert.ok(deleted.triangles.some(t => JSON.stringify(t) === JSON.stringify(triangle.map(i => i > 4 ? i-1 : i))));
  }
});

test('required corners and invalid requests are refused without mutating the input', () => {
  const shape = peak(3), original = structuredClone(shape);
  for (let i = 0; i < 4; i++) assert.throws(() => deleteShapePoint(shape,i),/original cage corners/);
  for (const i of [-1,64,1.1,null]) assert.throws(() => deleteShapePoint(shape,i),/Select a point/);
  assert.throws(() => deleteShapePoints(shape,[]),/Select a point/);
  assert.deepEqual(shape,original);
});

test('deleting an unsafe point refuses the whole edit instead of flattening other controls', () => {
  const shape = peak(5), original = structuredClone(shape);
  assert.throws(() => deleteShapePoint(shape,4),/fold/);
  assert.deepEqual(shape,original);
});

test('default thin Preserve removes a raised or lowered bend with its thickness supports', () => {
  for (const height of [-3,5]) {
    const shape = peak(height), original = structuredClone(shape);
    const deleted = deletePieceShapePoint({...piece,shape},catalog,4);
    assert.deepEqual(deleted.points,initialShape().points);
    assert.deepEqual(shapeErrors(deleted),[]);
    samples.forEach(p => close(mapShape(deleted,p),p));
    assert.deepEqual(shape,original);
  }
});

test('thin deletion preserves other cross-sections and never silently removes a different bend', () => {
  let shape = peak(3);
  shape = insertShapePoint(shape,mapShape(shape,[.8,1])).shape;
  const other = structuredClone(shape.points.at(-1));
  const deleted = deletePieceShapePoint({...piece,shape},catalog,4);
  assert.deepEqual(deleted.points,[...shape.points.slice(0,4),other]);
  assert.deepEqual(shapeErrors(deleted),[]);
});

test('Stretch deletes only the selected point while original source corners remain protected', () => {
  const shape = peak(1.25);
  const deleted = deletePieceShapePoint({...piece,shape},catalog,4,true);
  assert.deepEqual(deleted.points,shape.points.filter((_,i) => i !== 4));
  const sourceCornerCatalog = {definition:() => ({category:'platform',collisionReference:{width:100,height:4},collisionSegments:[
    {from:[-50,2],to:[0,2],direction:'floor'},{from:[0,2],to:[50,2],direction:'floor'},
  ]})};
  assert.throws(() => deletePieceShapePoint({...piece,shape},sourceCornerCatalog,4),/Original surface corners/);
});

test('thick Preserve keeps independent controls and deletion survives both saved formats', () => {
  let shape = insertShapePoint(null,[.5,1]).shape;
  shape = insertShapePoint(shape,[.5,.5]).shape;
  shape = moveShapePoint(shape,4,[.5,1.2]);
  const thick = {...piece,type:'solid',height:50,shape};
  const deleted = deletePieceShapePoint(thick,catalog,4);
  assert.deepEqual(deleted.points,shape.points.filter((_,i) => i !== 4));
  for (const stage of [
    {name:'Delete proof',blocks:[{id:'base',...thick,shape:deleted}]},
    {name:'Delete proof',baseStage:'battlefield',components:[{id:'base',definitionId:'battlefield_base',transform:{x:0,y:0,scaleX:1,scaleY:1},shape:deleted}]},
  ]) {
    const saved = toSaved(fromSaved(stage));
    assert.deepEqual([...saved.blocks,...saved.components || []][0].shape,deleted);
  }
});

function supportedThickPeak() {
  let shape = insertShapePoint(null,[.5,1]).shape;
  for (const source of [[.5,.8],[.5,0],[.5,.4],[.8,.6]]) shape = insertShapePoint(shape,source).shape;
  shape = moveShapePoint(shape,4,[.5,1.2]);
  return moveShapePoint(shape,5,[.5,1.05]);
}

test('thick Preserve deletes only the nearest blocking hidden support on the selected section', () => {
  const shape = supportedThickPeak(), before = structuredClone(shape);
  const thick = {...piece,type:'solid',height:50,shape};
  assert.throws(() => deleteShapePoint(shape,4),/fold/);
  const deleted = deletePieceShapePoint(thick,catalog,4);
  assert.deepEqual(deleted.points,shape.points.filter((_,i) => i !== 4 && i !== 5));
  assert.deepEqual(shapeErrors(deleted),[]);
  assert.deepEqual(shape,before);
  assert.throws(() => deletePieceShapePoint(thick,catalog,4,true),/fold/);
  assert.deepEqual(shape,before);
});

test('thick support fallback never consumes another visible boundary handle', () => {
  const shape = peak(5), before = structuredClone(shape);
  assert.throws(() => deletePieceShapePoint({...piece,type:'solid',height:50,shape},catalog,4),/fold/);
  assert.deepEqual(shape,before);
});

test('thick support fallback protects collision-outline controls even when hidden by the browser cage', () => {
  const shape = supportedThickPeak(), before = structuredClone(shape);
  const outlines = {definition:() => ({category:'surface',collisionReference:{width:100,height:50},collisionSegments:[
    {from:[-50,25],to:[50,25],direction:'floor'},
    {from:[50,25],to:[50,-25],direction:'rwall'},
    {from:[50,-25],to:[-50,-25],direction:'ceiling'},
    {from:[-50,-25],to:[-50,25],direction:'lwall'},
    {from:[-30,15],to:[30,15],direction:'floor'},
  ]})};
  assert.throws(() => deletePieceShapePoint({...piece,type:'solid',height:50,shape},outlines,4),/fold/);
  assert.deepEqual(shape,before);
});

test('deletion supports the full 64-control 122-cell mesh without leaving holes', () => {
  let shape = initialShape();
  for (let i = 0; i < 60; i++) shape = insertShapePoint(shape,[(i%10+1)/11,(Math.floor(i/10)+1)/7]).shape;
  assert.equal(shape.triangles.length,122);
  for (let i = 4; i < 64; i++) {
    const deleted = deleteShapePoint(shape,i);
    assert.equal(deleted.points.length,63);
    assert.equal(deleted.triangles.length,120);
    assert.deepEqual(shapeErrors(deleted),[]);
  }
});
