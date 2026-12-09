/* Inject the actual catalog, decoder and callbacks at the markers below. */
#define _POSIX_C_SOURCE 200112L
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
/* @HEADER@ */
/* @DECODER@ */
static bool costume_pack_present;
static bool gmCustomSettings_HasCostumePack(void) { return costume_pack_present; }
enum { GX_TF_RGBA8 = 6, GX_TF_C8 = 9, GX_TL_RGB5A3 = 2 };
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;
#define HSD_ASSERT(line, condition) assert(condition)
typedef struct { void* image_ptr; unsigned short width, height;
    int format, mipmap; float minLOD, maxLOD; } HSD_ImageDesc;
typedef struct { void* lut; int fmt; unsigned int tlut_name;
    unsigned short n_entries; } HSD_Tlut;
typedef struct { HSD_ImageDesc* imagedesc; HSD_Tlut* tlut;
    HSD_ImageDesc** imagetbl; void* tluttbl; unsigned char tlut_no; } HSD_TObj;
typedef struct { HSD_TObj* tobj; } HSD_MObj;
typedef struct { HSD_MObj* mobj; } HSD_DObj;
typedef struct { HSD_DObj* dobj; } HSD_JObj;
typedef struct { struct { u32 file_size, data_size; } header; u8* data; int live; } HSD_Archive;
typedef struct { int sel_icon, costume, costume_joint, emblem_joint; } CSSDoor;
static struct { CSSDoor doors[4]; } mnCharSel_803F0DFC;
static struct { int char_kind; } icons[25];
static HSD_ImageDesc retail[2];
static HSD_ImageDesc* images[] = { &retail[0], &retail[1] };
static HSD_Tlut retail_tluts[4];
static HSD_TObj textures[4];
static HSD_MObj materials[4];
static HSD_DObj objects[4];
static HSD_JObj joints[4], emblem, root, cpu_root;
static HSD_JObj* mnCharSel_804D6CC0 = &root;
static HSD_JObj* mnCharSel_804D6CC4 = &cpu_root;
static int mnCharSel_804D6CF5 = 4;
static struct { u8 xf0[5]; } data2;
enum { TOBJ_MASK = 1 };
#define MELEE_STAGE_BUILDER_MOD 1
static HSD_Archive archive;
static int interactive, loads, frees, allocations, releases, flushes, invalidations;
static void* allocated[4];
static HSD_DObj* HSD_JObjGetDObj(HSD_JObj* joint) { return joint->dobj; }
static HSD_Archive* lbArchive_LoadArchive(const char* name);
static void* HSD_ArchiveGetPublicAddress(HSD_Archive* a, const char* name);
static void lbArchive_80016EFC(HSD_Archive* a);
static void* lbHeap_80015BD0(int heap, size_t bytes) {
    int i; void* ptr; assert(!interactive && heap==0 && bytes==MN_CSS_PORTRAIT_BUFFER_BYTES);
    assert(!posix_memalign(&ptr,32,bytes));
    for(i=0;i<4;i++) if(!allocated[i]) break;
    assert(i<4); allocated[i]=ptr; allocations++; return ptr;
}
static void lbHeap_80015CA8(int heap, void* pointer) {
    int i,door; assert(heap==0);
    /* Teardown restores each card before freeing its buffer. */
    for(door=0;door<4;door++) if(textures[door].imagedesc &&
        textures[door].imagedesc!=&retail[0] && textures[door].imagedesc!=&retail[1])
        assert(textures[door].imagedesc->image_ptr!=pointer);
    for(i=0;i<4;i++) if(allocated[i]==pointer) break;
    assert(i<4); allocated[i]=NULL; releases++; free(pointer);
}
static u32 OSGetTick(void) { static u32 tick; return ++tick; }
static int HSD_GetHeap(void) { return 0; }
static s32 OSCheckHeap(int heap) { assert(heap==0); return 4000000; }
static void DCFlushRange(void* data, u32 size) {
    assert(((uintptr_t)data&31)==0 && (size==25568 || size==102272)); flushes++;
}
static void GXInvalidateTexAll(void) { invalidations++; }
static HSD_JObj* animateJoint(HSD_JObj* r, int index, int mask, float frame) {
    int door = -1; assert(mask == TOBJ_MASK);
    if (mnCharSel_804D6CF5 == 1) {
        if (r == &root && index == 0x2D) door = 0;
        if (r == &cpu_root && index == 6) door = 1;
    } else if (index >= 0x33 && index <= 0x36) door = index - 0x33;
    if (door < 0) return &emblem;
    textures[door].imagedesc = &retail[(int)frame % 2];
    textures[door].tlut_no = (int)frame % 2;
    return &joints[door];
}
static void sethidden(HSD_JObj* joint, bool hidden) { (void)joint; (void)hidden; }
static void mnCharSel_8025C020(bool hidden) { (void)hidden; }
/* @FUNCTIONS@ */
/* @UPDATE@ */
#define PACKS (sizeof(ftSkinPacks)/sizeof(ftSkinPacks[0]))
static struct {
    CSSSkinPortraitBank header;
    CSSSkinPortrait portraits[PACKS][6];
    u8 encoded[PACKS][6][2500];
    u8 palettes[PACKS][6][512];
} bank;
static void prepare_bank(void) {
    unsigned int i, color;
    memset(&bank,0,sizeof(bank));
    bank.header.magic=0x43535042;bank.header.version=1;
    bank.header.bytes=sizeof(bank)+32;
    for(i=0;i<PACKS;i++) for(color=0;color<(u32)ftSkinPacks[i].color_count;color++) {
        CSSSkinPortrait* p=&bank.portraits[i][color];
        u8* out=bank.encoded[i][color];
        u32 remaining,n=0,count;u8 value=(i*6+color)%251;
        if(!ftSkinPacks[i].portrait_symbol) continue;
        p->data=out;p->width=136;p->height=188;
        p->format=strchr(ftSkinPacks[i].portrait_symbol,'%')?9:6;
        p->decoded_size=136*188*(p->format==6?4:1);
        p->palette=p->format==9?bank.palettes[i][color]:NULL;
        out[n++]=0;out[n++]=value;remaining=p->decoded_size-1;
        while(remaining>=3) {
            count=remaining>130?130:remaining;
            out[n++]=128|(count-3);out[n++]=0;out[n++]=1;remaining-=count;
        }
        if(remaining) {out[n++]=remaining-1;while(remaining--) out[n++]=value;}
        p->encoded_size=n;assert(n<=2500);bank.header.count++;
    }
}
static HSD_Archive* lbArchive_LoadArchive(const char* name) {
    assert(!interactive && !archive.live && !strcmp(name,"MnPortraits.dat"));
    archive.data=(u8*)&bank;archive.header.data_size=sizeof(bank);
    archive.header.file_size=bank.header.bytes;archive.live=1;loads++;return &archive;
}
static void* HSD_ArchiveGetPublicAddress(HSD_Archive* a,const char* name) {
    unsigned int i;int color;char symbol[40];assert(!interactive && a==&archive && a->live);
    if(!strcmp(name,"css_portrait_bank")) return &bank.header;
    for(i=0;i<PACKS;i++) for(color=0;color<ftSkinPacks[i].color_count;color++) {
        if(!ftSkinPacks[i].portrait_symbol) continue;
        sprintf(symbol,ftSkinPacks[i].portrait_symbol,ftSkinPacks[i].base_color+color);
        if(!strcmp(symbol,name)) return &bank.portraits[i][color];
    }
    assert(0);return NULL;
}
static void lbArchive_80016EFC(HSD_Archive* a) {
    int i;assert(a==&archive && a->live);
    for(i=0;i<4;i++) {assert(!allocated[i]);assert(textures[i].tlut==&retail_tluts[i]);}
    a->live=0;frees++;
}
static void select_card(int door,int character,int costume,int color,bool hidden) {
    icons[door].char_kind=character;
    mnCharSel_803F0DFC.doors[door].sel_icon=door;
    mnCharSel_803F0DFC.doors[door].costume=costume;
    mnCharSel_8025D5AC(door,color,hidden);
}
static void check_descriptor_bounds(void) {
    CSSSkinPortrait* p=&bank.portraits[0][0];
    CSSSkinPortrait saved=*p;
    assert(mnCharSel_ValidSkinPortrait(p));
    assert(!mnCharSel_ValidSkinPortrait(NULL));
    assert(!mnCharSel_ValidSkinPortrait((void*)((u8*)&bank+sizeof(bank)-1)));
    assert(!mnCharSel_PortraitSpan((void*)((uintptr_t)&bank-1),1));
    assert(!mnCharSel_PortraitSpan(&bank,0xFFFFFFFFU));
    p->encoded_size=0;assert(!mnCharSel_ValidSkinPortrait(p));*p=saved;
    p->encoded_size=0xFFFFFFFFU;assert(!mnCharSel_ValidSkinPortrait(p));*p=saved;
    p->data=(void*)((u8*)&bank+sizeof(bank));assert(!mnCharSel_ValidSkinPortrait(p));*p=saved;
    p->width=135;assert(!mnCharSel_ValidSkinPortrait(p));*p=saved;
    p->height=189;assert(!mnCharSel_ValidSkinPortrait(p));*p=saved;
    p->format=255;assert(!mnCharSel_ValidSkinPortrait(p));*p=saved;
    p->decoded_size++;assert(!mnCharSel_ValidSkinPortrait(p));*p=saved;
    p->format=GX_TF_C8;p->decoded_size=25568;
    p->palette=(u8*)&bank+sizeof(bank)-511;assert(!mnCharSel_ValidSkinPortrait(p));
    p->palette=bank.palettes[0][0];assert(mnCharSel_ValidSkinPortrait(p));
    p->format=GX_TF_RGBA8;p->decoded_size=102272;
    assert(!mnCharSel_ValidSkinPortrait(p));*p=saved;
}
int main(void) {
    unsigned int i,color;int door,pass;u32 count;
    mnCharSel_LoadSkinPortraits();
    assert(loads==0 && mnCharSel_SkinPortraitArchive==NULL);
    costume_pack_present=true;
    prepare_bank();
    for(door=0;door<4;door++) {
        mnCharSel_803F0DFC.doors[door].costume_joint=0x33+door;
        mnCharSel_803F0DFC.doors[door].emblem_joint=0x2E + door;
        textures[door].imagedesc=&retail[0];textures[door].tlut=&retail_tluts[door];
        textures[door].imagetbl=images;textures[door].tluttbl=&archive;
        materials[door].tobj=&textures[door];objects[door].mobj=&materials[door];joints[door].dobj=&objects[door];
    }
    mnCharSel_LoadSkinPortraits();interactive=1;
    check_descriptor_bounds();
    assert(loads==1 && allocations==4 && mnCharSel_PortraitDecodeCount==0);
    assert(mnCharSel_PortraitBankLoads==1 && mnCharSel_PortraitBufferBytes==409088);
    /* First display is immediately correct for every pack/color. Four cards
       remain active; there is no tick/poll or file API available to this test. */
    for(pass=0;pass<3;pass++) for(i=0;i<PACKS;i++) {
        const FtSkinPack* pack=&ftSkinPacks[i];
        if(pack->character<0 || !pack->portrait_symbol) continue;
        for(color=0;color<(u32)pack->color_count;color++) {
            const CSSSkinPortrait* expected=mnCharSel_SkinPortraits[i][color];
            door=(i+color)%4;
            select_card(door,pack->character,pack->first_costume+color,color%2,false);
            assert(textures[door].imagedesc==&mnCharSel_PortraitImage[door]);
            assert(mnCharSel_DecodedPortrait[door]==expected);
            assert(mnCharSel_PortraitRequested[door]==i*6+color+1);
            assert(mnCharSel_PortraitRequested[door]==mnCharSel_PortraitPublished[door]);
            assert(((u8*)textures[door].imagedesc->image_ptr)[0]==expected->data[1]);
            assert(((u8*)textures[door].imagedesc->image_ptr)[expected->decoded_size-1]==expected->data[1]);
            if(expected->format==9) {
                assert(textures[door].tlut==&mnCharSel_PortraitTlut[door]);
                assert(textures[door].tlut->lut==expected->palette);
                assert(textures[door].tlut_no==255);
            } else assert(textures[door].tlut==&retail_tluts[door]);
            count=mnCharSel_PortraitDecodeCount;
            select_card(door,pack->character,pack->first_costume+color,0,true);
            assert(!mnCharSel_SkinPortraitImage[door]);
            select_card(door,pack->character,pack->first_costume+color,0,false);
            assert(mnCharSel_PortraitDecodeCount==count);
        }
    }
    /* Same pack, four colors: independent buffers and mutable palette state. */
    for(door=0;door<4;door++) select_card(door,CKind_Captain,6+door,door%2,false);
    for(door=0;door<4;door++) {
        int other;textures[door].tlut->tlut_name=100+door;
        for(other=0;other<door;other++) {
            assert(textures[door].imagedesc->image_ptr!=textures[other].imagedesc->image_ptr);
            assert(textures[door].tlut!=textures[other].tlut);
            assert(textures[other].tlut->tlut_name==(u32)(100+other));
        }
        assert(textures[door].imagetbl==images && textures[door].tluttbl==&archive);
    }
    count=mnCharSel_PortraitDecodeCount;
    for(pass=0;pass<100;pass++) for(door=0;door<4;door++)
        select_card(door,CKind_Captain,6+door,door%2,false);
    assert(mnCharSel_PortraitDecodeCount==count && loads==1 && allocations==4);
    assert(flushes==(int)count && invalidations==(int)count && !mnCharSel_PortraitDecodeFailures);
    for(door=0;door<4;door++) select_card(door,CKind_Captain,door,door%2,false);
    for(door=0;door<4;door++) {
        assert(textures[door].imagedesc==&retail[door%2]);
        assert(textures[door].tlut==&retail_tluts[door]);
        assert(!mnCharSel_PortraitRequested[door] && !mnCharSel_PortraitPublished[door]);
    }
    mnCharSel_UnloadSkinPortraits();mnCharSel_UnloadSkinPortraits();
    assert(frees==1 && releases==4 && !mnCharSel_PortraitBufferBytes);
    interactive=0;mnCharSel_LoadSkinPortraits();interactive=1;
    mnCharSel_804D6CF5=1;
    select_card(0,CKind_Mars,5,0,false);select_card(1,CKind_Falco,4,0,false);
    assert(mnCharSel_SkinPortraitImage[0] && mnCharSel_SkinPortraitImage[1]);
    mnCharSel_UnloadSkinPortraits();
    assert(loads==2 && frees==2 && allocations==8 && releases==8);
    /* Simulate reset reclaiming the old heap without OnExit. Poisoned scene
       pointers must be replaced on entry without dereference/free. */
    mnCharSel_SkinPortraitArchive=(void*)1;
    for(door=0;door<4;door++) {
        mnCharSel_SkinPortraitTObj[door]=(void*)1;mnCharSel_SkinPortraitImage[door]=(void*)1;
        mnCharSel_PortraitBuffer[door]=(void*)1;
    }
    interactive=0;mnCharSel_LoadSkinPortraits();interactive=1;
    assert(loads==3 && allocations==12 && releases==8);
    mnCharSel_UnloadSkinPortraits();
    assert(frees==3 && releases==12);
    return 0;
}
