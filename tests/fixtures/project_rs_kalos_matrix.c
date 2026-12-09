/* The test inserts production matrix/flag/adapter functions at the marker. */
#include <assert.h>
#include <math.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

typedef float f32;
typedef unsigned u32;
typedef int s32;
typedef struct { float x, y, z; } Vec3;
typedef struct { float x, y, z, w; } Quaternion;
typedef float Mtx[3][4];
typedef struct { void *hsd_obj; } AObj;
typedef struct HSD_JObj {
    struct HSD_JObj *parent, *child, *next;
    unsigned flags;
    union { void *dobj; } u;
    Quaternion rotate;
    Vec3 scale, translate;
    Mtx mtx;
    Vec3 *scl;
    AObj *aobj;
} HSD_JObj;
typedef struct { HSD_JObj *hsd_obj; } Ground_GObj;
#define JOBJ_CLASSICAL_SCALE 8
#define JOBJ_HIDDEN 16
#define JOBJ_MTX_DIRTY 64
#define JOBJ_INSTANCE 4096
#define JOBJ_MTX_INDEP_PARENT 0x1000000
#define GR_EXTERNAL_STAGE_MEX_DESCRIPTOR 10
static int grExternalStageRuntimeKind = GR_EXTERNAL_STAGE_MEX_DESCRIPTOR;
static int grExternalStageMexInternalStageId = 73;
static const char *grExternalStageMexCompanionPath = "/MxDtRS.dat";
static const char *grExternalStageMexSourceStageFilename = "/GrKal.dat";

static void HSD_JObjSetupMatrix(HSD_JObj *);
static bool HSD_JObjMtxIsDirty(HSD_JObj *j) { return j->flags & JOBJ_MTX_DIRTY; }
static Vec3 *HSD_VecAlloc(void) { return calloc(1, sizeof(Vec3)); }
static void HSD_VecFree(Vec3 *p) { free(p); }
static void PSMTXConcat(Mtx a, Mtx b, Mtx out)
{
    Mtx result;
    for (int y = 0; y < 3; y++) for (int x = 0; x < 4; x++) {
        result[y][x] = x == 3 ? a[y][3] : 0;
        for (int k = 0; k < 3; k++) result[y][x] += a[y][k] * b[k][x];
    }
    memcpy(out, result, sizeof(result));
}
static void MTXMultVec(Mtx m, Vec3 *v, Vec3 *out)
{
    Vec3 result = {
        m[0][0]*v->x + m[0][1]*v->y + m[0][2]*v->z + m[0][3],
        m[1][0]*v->x + m[1][1]*v->y + m[1][2]*v->z + m[1][3],
        m[2][0]*v->x + m[2][1]*v->y + m[2][2]*v->z + m[2][3],
    };
    *out = result;
}
static void HSD_MtxSRTQuat(Mtx m, Vec3 *s, Quaternion *r, Vec3 *t, Vec3 *p)
{
    assert(!"Kalos does not use quaternion joints");
}

/* PRODUCTION_FUNCTIONS */

static void HSD_JObjSetupMatrix(HSD_JObj *j)
{
    if (j && HSD_JObjMtxIsDirty(j)) {
        HSD_JObjMakeMatrix(j);
        j->flags &= ~JOBJ_MTX_DIRTY;
    }
}
static void calculate_tree(HSD_JObj *j)
{
    if (!j) return;
    HSD_JObjSetupMatrix(j);
    calculate_tree(j->child);
    calculate_tree(j->next);
}
static bool finite_matrix(HSD_JObj *j)
{
    for (int y = 0; y < 3; y++) for (int x = 0; x < 4; x++)
        if (!isfinite(j->mtx[y][x])) return false;
    return true;
}

int main(void)
{
    HSD_JObj joints[6] = {0};
    HSD_JObj *wrapper = &joints[0], *root = &joints[1];
    Ground_GObj object = {wrapper};
    for (int i = 0; i < 6; i++) {
        joints[i].scale = (Vec3){1, 1, 1};
        joints[i].flags = JOBJ_MTX_DIRTY;
    }
    wrapper->scale = (Vec3){0.9f, 0.9f, 0.9f};
    wrapper->child = root;
    root->parent = wrapper;
    root->child = &joints[2];
    root->scale.z = 0;
    joints[2].parent = root;
    joints[2].child = &joints[3];
    joints[2].next = &joints[4];
    joints[2].rotate.y = 2.1565626f;
    joints[3].parent = &joints[2];
    joints[3].translate.y = -46.0824f;
    joints[4].parent = root;
    joints[4].next = &joints[5];
    joints[5].parent = root;
    joints[5].rotate.y = -2.1571493f;

    calculate_tree(wrapper);
    assert(finite_matrix(root));
    for (int i = 2; i < 6; i++) assert(!finite_matrix(&joints[i]));
    Mtx original_collision_matrix;
    memcpy(original_collision_matrix, root->mtx, sizeof(Mtx));
    unsigned original_flags = root->flags;

    grExternalStageNormalizeProjectRsKalosMap(&object, 2);
    assert(root->flags == original_flags);
    grExternalStageMexInternalStageId = 72;
    grExternalStageNormalizeProjectRsKalosMap(&object, 3);
    assert(root->flags == original_flags);
    grExternalStageMexInternalStageId = 73;
    grExternalStageRuntimeKind = 9;
    grExternalStageNormalizeProjectRsKalosMap(&object, 3);
    assert(root->flags == original_flags);
    grExternalStageRuntimeKind = GR_EXTERNAL_STAGE_MEX_DESCRIPTOR;
    grExternalStageMexCompanionPath = "/MxDtBM.dat";
    grExternalStageNormalizeProjectRsKalosMap(&object, 3);
    assert(root->flags == original_flags);
    grExternalStageMexCompanionPath = "/MxDtRS.dat";
    grExternalStageMexSourceStageFilename = "/GrNLa.dat";
    grExternalStageNormalizeProjectRsKalosMap(&object, 3);
    assert(root->flags == original_flags);
    grExternalStageMexSourceStageFilename = "/GrKal.dat";
    root->scale.z = 1;
    grExternalStageNormalizeProjectRsKalosMap(&object, 3);
    assert(root->flags == original_flags);
    root->scale.z = 0;
    root->u.dobj = &object;
    grExternalStageNormalizeProjectRsKalosMap(&object, 3);
    assert(root->flags == original_flags);
    root->u.dobj = NULL;
    grExternalStageNormalizeProjectRsKalosMap(NULL, 3);

    grExternalStageNormalizeProjectRsKalosMap(&object, 3);
    calculate_tree(wrapper);
    assert(root->scale.x == 1 && root->scale.y == 1 && root->scale.z == 0);
    assert(root->rotate.x == 0 && root->rotate.y == 0 && root->rotate.z == 0);
    assert(root->translate.x == 0 && root->translate.y == 0 && root->translate.z == 0);
    assert(memcmp(original_collision_matrix, root->mtx, sizeof(Mtx)) == 0);
    assert(root->flags & JOBJ_CLASSICAL_SCALE);
    assert(!(wrapper->flags & JOBJ_HIDDEN));
    /* mpLib_80055E9C disables the entire collision joint if its JObj is hidden. */
    assert(!(root->flags & JOBJ_HIDDEN));
    for (int i = 1; i < 6; i++) {
        if (i > 1) assert(joints[i].flags & JOBJ_HIDDEN);
        assert(finite_matrix(&joints[i]));
    }
    assert(joints[2].rotate.y == 2.1565626f);
    assert(joints[5].rotate.y == -2.1571493f);
    for (int i = 0; i < 6; i++) free(joints[i].scl);
    return 0;
}
