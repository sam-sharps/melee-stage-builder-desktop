#include <stddef.h>

#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#define TARGET_PC 1
#define MELEE_STAGE_BUILDER_MOD 1
typedef uint32_t u32;
typedef int GameModeState;
typedef struct { int slot_type, ckind, color; } PlayerInitData;
typedef struct {
    int pending_scene_change;
    struct { struct { PlayerInitData players[6]; } start; } vs;
} CSSData;
enum { Gm_PKind_Human = 0, OUTCOME_NO_CONTEST = 7, CSSPendingSceneChange_2 = 2,
       CKind_Playable_Count = 26, gmVsMode_State_Sss = 3, GR_CUSTOM_TEST_CAMERA_WHOLE_STAGE = 1 };
static CSSData css;
static bool live_editor_active, live_editor_pending, live_editor_choose_stage, live_editor_fighter_select;
static unsigned live_editor_preferred_id, live_editor_character = 2, live_editor_color;
static bool online, solo, free_view, fit_succeeds;
static int exits, ordinary_css, relaunches, next_scene, fixed_mode, fit_invalidations;
static bool pc_net_active(void) { return online; }
static void fn_8016CF4C(int port, int reason) { assert(port == 0 && reason == OUTCOME_NO_CONTEST); ++exits; }
static void* gm_GetGameModeStateExitData(GameModeState* state) { (void)state; return &css; }
static void* gmVsMelee_GetVsData(void) { return NULL; }
static void gmVsMelee_ExitCss(GameModeState* state, void* data) { (void)state; (void)data; ++ordinary_css; }
static void grCustomTestLaunchBeginVs(void) { assert(live_editor_pending); ++relaunches; }
static void gm_SetNextGameModeStateId(int id) { next_scene = id; }
typedef struct { float x, y, z; } Vec3;
static struct { Vec3 free_int_pos, free_eye_pos; float free_fov; } cm_80453004;
static struct { Vec3 translation; } game_camera;
static Vec3 grCustomCameraInterest, grCustomCameraEye;
static float grCustomCameraZoom, grCustomCameraFixedFov;
static bool Camera_80030178(void) { return free_view; }
static bool grCustomCameraCanToggleMode(void) { return solo; }
static void grCustomTestLaunchSetCameraMode(int mode) { fixed_mode = mode; }
static void grCustomCameraInvalidateFit(void) { ++fit_invalidations; }
static bool grCustomCameraUpdateWholeStage(void) { return fit_succeeds; }

/* IMPLEMENTATION */

int main(void) {
    const unsigned battlefield_copy = 0x452aa656;
    live_editor_active = live_editor_choose_stage = true;
    online = true;
    grCustomLiveEditorChooseFighter(battlefield_copy);
    onExitCss(NULL);
    assert(!exits && !live_editor_preferred_id && ordinary_css == 1);
    online = false;
    grCustomLiveEditorChooseFighter(battlefield_copy);
    assert(live_editor_fighter_select && live_editor_preferred_id == battlefield_copy && !live_editor_choose_stage);
    css.vs.start.players[0] = (PlayerInitData){ Gm_PKind_Human, 9, 2 };
    onExitCss(NULL);
    assert(!live_editor_fighter_select && live_editor_character == 9 && live_editor_color == 2);
    assert(exits == 1 && relaunches == 1 && next_scene == gmVsMode_State_Sss);
    grCustomLiveEditorChooseFighter(battlefield_copy);
    css.pending_scene_change = CSSPendingSceneChange_2;
    css.vs.start.players[0].ckind = 21;
    onExitCss(NULL);
    assert(live_editor_character == 9 && live_editor_color == 2 && relaunches == 2);
    assert(live_editor_preferred_id == battlefield_copy);

    free_view = true;
    assert(!grCustomCameraUseEditorView() && !fit_invalidations);
    solo = fit_succeeds = true;
    cm_80453004.free_int_pos = (Vec3){ 25, 40, 0 };
    cm_80453004.free_eye_pos = (Vec3){ 25, 40, 210 };
    cm_80453004.free_fov = 41;
    game_camera.translation = (Vec3){ 7, 9, 0 };
    assert(grCustomCameraUseEditorView());
    assert(fixed_mode == GR_CUSTOM_TEST_CAMERA_WHOLE_STAGE && fit_invalidations == 1);
    assert(grCustomCameraInterest.x == 18 && grCustomCameraInterest.y == 31 && grCustomCameraEye.z == 210);
    assert(grCustomCameraZoom == 1 && grCustomCameraFixedFov == 41);
    return 0;
}
