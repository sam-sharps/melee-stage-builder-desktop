/* Included by camera.c, beside the ordinary ground render passes. The temporary
 * camera never becomes part of gameplay or rollback state. */
#include <pc/stage_photo.h>
#include <melee/gr/grcustomeditcard.h>
#include <melee/gr/grdisplay.h>
#include <stdio.h>

#include <melee/gr/grcustomeditui.h>
#include <melee/mp/types.h>
#include <dolphin/gx/GXAurora.h>

static bool pcStagePhotoFloorBounds(GrCustomMetaBounds* bounds)
{
    MapCollData* map = mpLib_8004D164();
    CollLine* lines = mpGetGroundCollLine();
    CollVtx* vertices = mpGetGroundCollVtx();
    bool found = false;
    float anchorX = 0, anchorY = 0, reach = 120;
    GrCustomMetaSpawn first, second;
    bool anchored = grCustomMetaGetSpawnPoint(false, 0, &first);
    if (anchored) {
        if (!grCustomMetaGetSpawnPoint(false, 1, &second)) second = first;
        anchorX = (first.x + second.x) * 0.5F;
        anchorY = (first.y + second.y) * 0.5F;
        reach = fmaxf(100.0F, fabsf(second.x-first.x)*2.0F + 32.0F);
    }
    if (map == NULL || lines == NULL || vertices == NULL) return false;
    for (int i = 0; i < map->line_count; ++i) {
        CollLine* line = &lines[i];
        if (line->inner == NULL || !(line->flags & CollLine_Floor) ||
            !(line->flags & LINE_FLAG_ENABLED) ||
            (line->flags & (LINE_FLAG_EMPTY | LINE_FLAG_HIDDEN))) continue;
        for (int n = 0; n < 2; ++n) {
            unsigned v = n ? line->inner->v1_idx : line->inner->v0_idx;
            if (v >= (unsigned) map->vert_count) continue;
            Vec2 p = vertices[v].pos;
            if (!isfinite(p.x) || !isfinite(p.y)) continue;
            /* Some engine maps keep an enabled floor thousands of units below
             * play (Yoshi's moving cloud rests at -3500). Only include landing
             * surfaces near the initial two-player area. */
            if (fabsf(p.y-anchorY) > reach || fabsf(p.x-anchorX) > 1.7F*reach) continue;
            if (!found) {
                bounds->left=bounds->right=p.x; bounds->bottom=bounds->top=p.y;
                found=true;
            } else {
                bounds->left=fminf(bounds->left,p.x); bounds->right=fmaxf(bounds->right,p.x);
                bounds->bottom=fminf(bounds->bottom,p.y); bounds->top=fmaxf(bounds->top,p.y);
            }
        }
    }
    return found && bounds->right - bounds->left > 1;
}

void pc_stage_photo_remember_camera(void)
{
    HSD_CObj* c = game_camera.gobj ? GET_COBJ(game_camera.gobj) : NULL;
    if (!c) return;
    Vec3 eye, interest, up;
    HSD_CObjGetEyePosition(c, &eye);
    HSD_CObjGetInterest(c, &interest);
    HSD_CObjGetUpVector(c, &up);
    memcpy(pc_stage_photo_pose.eye, &eye, sizeof(pc_stage_photo_pose.eye));
    memcpy(pc_stage_photo_pose.interest, &interest, sizeof(pc_stage_photo_pose.interest));
    memcpy(pc_stage_photo_pose.up, &up, sizeof(pc_stage_photo_pose.up));
    pc_stage_photo_pose.fov = HSD_CObjGetFov(c);
    pc_stage_photo_pose.available = true;
}

static void pcStagePhotoDraw(HSD_GObj* gobj, HSD_CObj* current)
{
    if (!grCustomMetaRuntimeStageActive || !pc_stage_photo_needs_scene(grCustomEditCardGetGeneration())) return;
    const GrCustomMetaBundleStage* entry = grCustomMetaGetActiveBundleStage();
    const GrCustomMetaHeader* package = grCustomMetaGetActiveStagePackage();
    if (entry == NULL || package == NULL) return;
    int mode = pc_stage_photo_prepare(grCustomMetaSelectedStageIdentity(),
        grCustomMetaGetMetadata(package)->stage_id_hash, entry->package_sha1, grCustomEditCardGetGeneration(),
        grCustomEditUIState != GR_CUSTOM_EDIT_UI_PLAYING && grCustomEditUIState != GR_CUSTOM_EDIT_UI_IDLE);
    if (!mode) return;

    HSD_CObj* camera = current;
    if (mode == PC_PHOTO_CURRENT && pc_stage_photo_pose.available) {
        Vec3 photoEye, photoInterest, photoUp;
        memcpy(&photoEye, pc_stage_photo_pose.eye, sizeof(photoEye));
        memcpy(&photoInterest, pc_stage_photo_pose.interest, sizeof(photoInterest));
        memcpy(&photoUp, pc_stage_photo_pose.up, sizeof(photoUp));
        camera = lb_80013B14(&cm_803BCB64);
        HSD_CObjSetEyePosition(camera,&photoEye);
        HSD_CObjSetInterest(camera,&photoInterest);
        HSD_CObjSetUpVector(camera,&photoUp);
        HSD_CObjSetFov(camera,pc_stage_photo_pose.fov);
        HSD_CObjSetNear(camera,0.1F);
        HSD_CObjSetFar(camera,grCustomCameraFarForEye(0,&photoEye,&photoInterest));
    }
    pc_stage_photo_forget_camera();
    if (mode == PC_PHOTO_FRAMED) {
        GrCustomMetaBounds bounds;
        if (pcStagePhotoFloorBounds(&bounds)) {
            // The bottom of Yoshi's island and blast zones have no bearing on
            // this frame. Give landing surfaces breathing space and show the
            // upper part of their supporting terrain.
            f32 width = bounds.right - bounds.left;
            fprintf(stderr, "Stage photo ground bounds: x %.2f..%.2f, y %.2f..%.2f\n",
                bounds.left,bounds.right,bounds.bottom,bounds.top);
            bounds.bottom -= width * 0.16F;
            bounds.top += width * 0.08F;
            Vec3 target, eye;
            if (grCustomCameraFitWholeStage(&bounds, 256.0F/224.0F, &target, &eye)) {
                camera = lb_80013B14(&cm_803BCB64);
                HSD_CObjSetEyePosition(camera,&eye);
                HSD_CObjSetInterest(camera,&target);
                HSD_CObjSetFov(camera,35);
                HSD_CObjSetNear(camera,0.1F);
                HSD_CObjSetFar(camera,grCustomCameraFarForEye(HSD_CObjGetFar(current),&eye,&target));
            }
        }
    }
    // Run the real camera's complete sequence (including refraction and
    // translucent passes). Several stages also have their own camera GObjs:
    // their ground callbacks deliberately reject an unrelated current CObj.
    HSD_GObj* saved = HSD_GObj_804D7818;
    pcStagePhotoRendering = true;
    gobj->hsd_obj = camera;
    HSD_GObj_804D7818 = gobj;
    if (HSD_CObjSetCurrent(camera)) {
        HSD_CObjEraseScreen(camera,0,0,1);
        HSD_CObjEndCurrent();
    }
    fn_800301D0(gobj, 0);
    for (HSD_GObj* other = HSD_GObjGXLinkHead[HSD_GObjLibInitData.gx_link_max+1];
         other != NULL; other = other->next_gx) {
        if (other->render_cb == grDisplay_801C5F60) {
            HSD_GObj_804D7818 = other;
            other->render_cb(other,0);
        }
    }
    HSD_GObj_804D7818 = saved;
    gobj->hsd_obj = current;
    pcStagePhotoRendering = false;
    AuroraGXSync();
    pc_stage_photo_read();
    if (HSD_CObjSetCurrent(current)) {
        HSD_CObjEraseScreen(current,0,0,1);
        HSD_CObjEndCurrent();
    }
    if (camera != current) hsdDelete(camera);
}
