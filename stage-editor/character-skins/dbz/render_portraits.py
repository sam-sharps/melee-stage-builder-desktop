#!/usr/bin/env -S uv run python
"""Render qualified DBZ models with recorded native idle joint matrices."""
from pathlib import Path
import sys,json,struct,importlib.util,math,base64,io,hashlib
from PIL import Image
ROOT=Path(__file__).resolve().parents[3];sys.path[:0]=[str(ROOT),str(ROOT/'stage-editor')]
from dat_parser import DatFile
from texture_extractor import extract_texture_from_tobj
from hyrule64_visuals import _vtx_attr_entries,_direct_size,_position_scalar,_matrix_multiply,_primitive_triangle_vertices,_transform_point_matrix
HERE=Path(__file__).resolve().parent
OUT=HERE/'portraits/generated'

def info(path):
    data=Path(path).read_bytes()
    return {'path':str(path),'size':len(data),'sha256':hashlib.sha256(data).hexdigest()}

def pose(kind, directory):
    return json.loads((directory/('pose-'+str(kind)+'.json')).read_text())

def make_model(asset, pose_dir=OUT):
 d=DatFile(ROOT/asset['source_path']);joints=d.walk_jobj_tree(d.roots[0][0],100);pose_data=pose(asset['fighter'], pose_dir);assert len(joints)==len(pose_data['matrices'])
 worlds={j.offset:pose_data['matrices'][i]for i,j in enumerate(joints)};hidden={j.offset for i,j in enumerate(joints)if pose_data['hidden'][i]};dobj_visible={}
 for i,j in enumerate(joints):
  sd=j.dobj_ptr;k=0
  while sd:
   vs=pose_data['dobj_visibility'][i];dobj_visible[sd]=vs[k]if k<len(vs)else True;k+=1;sd=d.ptr(sd+4)
 def envelope(q):
  arr=d.ptr(q+20);out=[]
  for i in range(100):
   e=d.ptr(arr+4*i)
   if not e:return out
   ws=[]
   for j in range(100):
    bone=d.ptr(e+8*j)
    if not bone:break
    ws.append((bone,d.f32(e+8*j+4)))
   assert ws and abs(sum(w for b,w in ws)-1)<1e-5
   if ws[0][1]>1-1.2e-7:out.append(worlds[ws[0][0]]);continue
   mat=[[0]*4 for r in range(4)]
   for bone,w in ws:
    bind=d.ptr(bone+56);assert bind;bmat=[[d.f32(bind+16*r+4*c)for c in range(4)]for r in range(3)]+[[0,0,0,1]];weighted=_matrix_multiply(worlds[bone],bmat)
    for r in range(4):
     for c in range(4):mat[r][c]+=weighted[r][c]*w
   out.append(mat)
  raise ValueError('unterminated envelope')
 def texture(t):
  b=extract_texture_from_tobj(d.raw,t);w,h,fmt=b.image_width,b.image_height,b.image_format;blocks={0:(8,8,32),4:(4,4,32),9:(8,4,32),14:(8,8,32)};bw,bh,bs=blocks[fmt];size=((w+bw-1)//bw)*((h+bh-1)//bh)*bs;image=d.ptr(t+0x4c);at=d.ptr(image);assert at+size<=d.data_block_size;b.image_data=d.raw[at+32:at+32+size];im=Image.new('RGBA',(w,h));px=im.load();o=0
  def rgb(v):return ((v>>11&31)*255//31,(v>>5&63)*255//63,(v&31)*255//31,255)
  def pal(v):return (((v>>10)&31)*255//31,((v>>5)&31)*255//31,(v&31)*255//31,255)if v&0x8000 else (((v>>8)&15)*17,((v>>4)&15)*17,(v&15)*17,((v>>12)&7)*255//7)
  def put(x,y,c):
   if x<w and y<h:px[x,y]=c
  if fmt==14:
   for y in range(0,h,8):
    for x in range(0,w,8):
     for dy,dx in((0,0),(0,4),(4,0),(4,4)):
      c0,c1=struct.unpack_from('>HH',b.image_data,o);a,z=rgb(c0),rgb(c1);cs=[a,z,tuple((2*a[k]+z[k])//3 for k in range(4)),tuple((a[k]+2*z[k])//3 for k in range(4))]if c0>c1 else[a,z,tuple((a[k]+z[k])//2 for k in range(4)),(0,0,0,0)]
      for yy in range(4):
       for xx in range(4):put(x+dx+xx,y+dy+yy,cs[b.image_data[o+4+yy]>>(6-xx*2)&3])
      o+=8
  elif fmt==4:
   for y in range(0,h,4):
    for x in range(0,w,4):
     for yy in range(4):
      for xx in range(4):put(x+xx,y+yy,rgb(struct.unpack_from('>H',b.image_data,o)[0]));o+=2
  elif fmt==0:
   for y in range(0,h,8):
    for x in range(0,w,8):
     for yy in range(8):
      for xx in range(0,8,2):
       v=b.image_data[o];o+=1
       for dx,n in((0,v>>4),(1,v&15)):put(x+xx+dx,y+yy,(n*17,n*17,n*17,255))
  elif fmt==9:
   colors=[pal(v)if b.tlut_format==2 else rgb(v)if b.tlut_format==1 else(v&255,v&255,v&255,v>>8)for(v,)in struct.iter_unpack('>H',b.tlut_data)]
   for y in range(0,h,4):
    for x in range(0,w,8):
     for yy in range(4):
      for xx in range(8):put(x+xx,y+yy,colors[b.image_data[o]]);o+=1
  else:raise ValueError('textureformat'+str(fmt))
  out=io.BytesIO();im.save(out,format='PNG');return 'data:image/png;base64,'+base64.b64encode(out.getvalue()).decode()
 def value(a,index,count):
  off=32+a['buffer']+a['stride']*index;size={0:1,1:1,2:2,3:2,4:4}[a['format']];return[_position_scalar(d.raw,off+k*size,component_format=a['format'],fractional_bits=a['frac'])for k in range(count)]
 meshes=[];textures={}
 for j in joints:
  if j.offset in hidden:continue
  sd=j.dobj_ptr
  while sd:
   if not dobj_visible.get(sd,False):sd=d.ptr(sd+4);continue
   mat=d.ptr(sd+8);t=d.ptr(mat+8);params=d.ptr(mat+12);diffuse=[d.u8(params+4+i)/255 for i in range(3)]
   if t and t not in textures:textures[t]=texture(t)
   vsout=[];q=d.ptr(sd+12)
   while q:
    attrs=_vtx_attr_entries(d,d.ptr(q+8));by={a['attr']:a for a in attrs};mats=envelope(q)if d.u16(q+12)&0x3000==0x2000 else[worlds[d.ptr(q+20) or j.offset]];cursor=32+d.ptr(q+16);end=cursor+d.u16(q+14)*32
    while cursor<end:
     if not d.raw[cursor]:cursor+=1;continue
     command,count=struct.unpack_from('>BH',d.raw,cursor);cursor+=3;vs=[]
     for n in range(count):
      idx={}
      for a in attrs:
       if a['attr']==255:break
       if a['type']in(2,3):size=a['type']-1;idx[a['attr']]=int.from_bytes(d.raw[cursor:cursor+size],'big');cursor+=size
       elif a['type']==1:size=_direct_size(a);idx[a['attr']]=d.raw[cursor];cursor+=size
      trans=mats[idx.get(0,0)//3];pos=_transform_point_matrix(trans,value(by[9],idx[9],3));normal=value(by[10],idx[10],3);norm=[sum(trans[r][c]*normal[c]for c in range(3))for r in range(3)];uv=value(by[13],idx[13],2)if 13 in idx else[0,0];vs.append([*pos,*norm,*uv])
     for tri in _primitive_triangle_vertices(vs,command&0xf8):vsout.extend(x for v in tri for x in v)
    q=d.ptr(q+4)
   if vsout:meshes.append({'vertices':vsout,'texture':textures.get(t),'diffuse':diffuse,'dobj':hex(sd),'cull':d.u16(d.ptr(sd+12)+12)&0xC000,'wrap_s':d.u32(t+0x34)if t else 0,'wrap_t':d.u32(t+0x38)if t else 0})
   sd=d.ptr(sd+4)
 positions=[m['vertices'][i:i+3]for m in meshes for i in range(0,len(m['vertices']),8)];bounds=[[min(v[i]for v in positions),max(v[i]for v in positions)]for i in range(3)]
 return {'meshes':meshes,'bounds':bounds,'source':info(ROOT/asset['source_path']),'pose_state':pose_data.get('state',{}),'source_joint_count':len(worlds),'method':'Qualified target bone ordinals mapped to recorded native world matrices; static source mesh and texture rendering, not gameplay screenshot or AI art.'}


def portrait_camera(asset,model):
    bounds=model['bounds'];height=(bounds[1][1]-bounds[1][0])*(1.05 if asset['fighter']==8 else .95 if asset['fighter']==15 else .8)
    return {'yaw':245 if asset['fighter'] in (1,8) else 230 if asset['fighter']==22 else 320 if asset['fighter']==18 else 205,
            'centerY':bounds[1][1]-height*.45,'height':height,
            'centerX':57 if asset['fighter']==1 else 60 if asset['fighter']==18 else -23.5 if asset['fighter']==7 else None,'centerZ':0 if asset['fighter']==18 else None}


def render_portrait(page,model,camera):
    data=page.evaluate('async data=>await render(data.model,data.camera)',{'model':model,'camera':camera})
    return base64.b64decode(data.split(',')[1])


def main():
    from playwright.sync_api import sync_playwright
    manifest=json.loads((HERE/'manifest.json').read_text())
    OUT.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as runtime:
        browser=runtime.chromium.launch(headless=True,args=['--use-angle=swiftshader','--enable-webgl','--enable-unsafe-swiftshader'])
        page=browser.new_page(viewport={'width':544,'height':752})
        page.goto((HERE/'render_portraits.html').as_uri())
        for asset in manifest['assets']:
            model=make_model(asset)
            camera=portrait_camera(asset,model)
            raw=render_portrait(page,model,camera)
            high=OUT/(asset['id']+'-render.png')
            high.write_bytes(raw)
            final=OUT/(asset['id']+'.png')
            Image.open(high).resize((136,188),Image.Resampling.LANCZOS).save(final)
            receipt={k:model[k]for k in ('source','pose_state','source_joint_count','method')}
            receipt.update(camera=camera,render_png=str(high),image=info(final))
            final.with_suffix('.json').write_text(json.dumps(receipt,indent=2)+'\n')
            print(asset['id'],flush=True)
        browser.close()

if __name__=='__main__':main()
