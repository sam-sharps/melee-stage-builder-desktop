/* Panel commands share the controller's limits, ownership and undo history. */
#include <assert.h>
#include <math.h>
#include "grcustomeditdesktop.h"
#include "grcustomeditmodel.h"

double pc_rank_sqrt(double x) { return sqrt(x); }
double pc_rank_exp(double x) { return exp(x); }

static GrCustomEditModel model;
static GrCustomEditModelResult result;
#define NEAR(a, b) (fabsf((a) - (b)) < 0.01f)

static int run(int command, int index, float value)
{
    grCustomEditModelCommand(&model, command, index, value, &result);
    return result.error;
}
static void ok(int command, int index, float value) { assert(run(command, index, value) == GRCEM_OK); }

static void mouse(int down, int moved, float x, float y)
{
    GrCustomEditModelInput in = { 0 };
    in.dt = 1.0f / 60;
    in.units_per_pixel = 0.5f;
    in.pointer_down = down;
    in.pointer_moved = moved;
    in.pointer_x = x;
    in.pointer_y = y;
    in.held = down ? GRCEM_A : 0;
    grCustomEditModelStep(&model, &in, &result);
    assert(result.error == GRCEM_OK);
}

static int undo(void)
{
    grCustomEditModelUndo(&model, 0, &result);
    return result.error == GRCEM_OK;
}

int main(void)
{
    const GrCustomEditModelBounds blast = { -240, 240, -150, 210 };
    const GrCustomEditModelPoint spawns[] = { {-50, 20}, {50, 20} };
    GrCustomEditModelItem base = {
        .id = 0, .owner_base = 0, .scale_x = 1, .scale_y = 1,
        .min_x = -60, .max_x = 60, .min_y = -8, .max_y = 0,
        .flags = GRCEM_PRESENT | GRCEM_SURFACE | GRCEM_IS_BASE
    };
    GrCustomEditModelCatalogEntry pieces[2] = { {
        .item = {
            .id = 1, .source_index = 1, .owner_base = 0, .motion_kind = 2,
            .scale_x = 1, .scale_y = 1, .min_x = -15, .max_x = 15,
            .min_y = -1, .max_y = 1, .flags = GRCEM_PRESENT | GRCEM_SURFACE,
            .surface_mask = GRCEM_DROP_THROUGH | GRCEM_MATERIAL
        },
        .category = 4, .common = 1, .available = 1
    } };
    GrCustomEditModelPoint knob;
    int depth, i;
    pieces[1] = pieces[0];
    pieces[1].available = 0;
    assert(grCustomEditModelInit(&model, NULL, &base, 1, &blast) == GRCEM_OK);
    assert(grCustomEditModelSetSpawnPoints(&model, spawns, 2, spawns, 2) == GRCEM_OK);
    assert(grCustomEditModelSetCatalog(&model, pieces, 2) == GRCEM_OK);
    model.snap_enabled = 0;

    /* Nothing selected: refused, and history stays untouched. */
    ok(GR_DESKTOP_DESELECT, 0, 0);
    assert(run(GR_DESKTOP_NUDGE_X, 0, 1) == GRCEM_NO_SELECTION);
    assert(model.history_pos == 0 && !model.dirty);

    /* Place by catalog entry, then edit it by number. */
    assert(run(GR_DESKTOP_PLACE, 1, 0) != GRCEM_OK && model.mode == GRCEM_CANVAS);
    ok(GR_DESKTOP_PLACE, 0, 0);
    assert(model.mode == GRCEM_DRAFT);
    ok(GR_DESKTOP_SET_X, 0, -62);
    ok(GR_DESKTOP_SET_Y, 0, 38);
    ok(GR_DESKTOP_SET_WIDTH, 0, 45);
    mouse(1, 0, 0, 0);
    mouse(0, 0, 0, 0);
    assert(model.stage.count == 2 && model.stage.primary == 1);
    assert(NEAR(model.stage.items[1].x, -62) && NEAR(model.stage.items[1].y, 38));
    assert(NEAR(model.stage.items[1].scale_x, 1.5f) && NEAR(model.stage.items[1].scale_y, 1));
    ok(GR_DESKTOP_SET_X, 0, 10);
    ok(GR_DESKTOP_SET_ANGLE, 0, 30);
    assert(NEAR(model.stage.items[1].x, 10) && NEAR(model.stage.items[1].y, 38));
    assert(NEAR(model.stage.items[1].rotation, 30));
    ok(GR_DESKTOP_ROTATE, 0, 15);
    assert(NEAR(model.stage.items[1].rotation, 45));
    ok(GR_DESKTOP_LEVEL, 0, 0);
    assert(NEAR(model.stage.items[1].rotation, 0));

    /* A held key is one undo step; setting the same value is none. */
    depth = model.history_pos;
    for (i = 0; i < 12; ++i) ok(GR_DESKTOP_NUDGE_X, 0, 1);
    ok(GR_DESKTOP_NUDGE_END, 0, 0);
    assert(NEAR(model.stage.items[1].x, 22) && model.history_pos == depth + 1);
    ok(GR_DESKTOP_SET_X, 0, 22);
    assert(model.history_pos == depth + 1);
    assert(undo() && NEAR(model.stage.items[1].x, 10));

    /* Surfaces */
    ok(GR_DESKTOP_SURFACE, GRCEM_DROP_THROUGH, 1);
    assert(model.stage.items[1].surface_values & GRCEM_DROP_THROUGH);
    ok(GR_DESKTOP_SURFACE, GRCEM_DROP_THROUGH, 0);
    assert(!(model.stage.items[1].surface_values & GRCEM_DROP_THROUGH));
    assert(run(GR_DESKTOP_SURFACE, GRCEM_TRACTION, 1) == GRCEM_UNSUPPORTED);

    /* Rotation knob: a quarter turn, in one step, with shift for even angles. */
    model.pointer_knob = 1;
    assert(grCustomEditModelRotateKnob(&model, 0.5f, &knob));
    depth = model.history_pos;
    mouse(1, 1, knob.x, knob.y);
    assert(model.hold == GRCEM_HOLD_SPIN);
    mouse(1, 1, 60, 38);
    assert(NEAR(fabsf(model.stage.items[1].rotation), 90));
    model.pointer_add = 1;
    mouse(1, 1, 60, 50);
    assert(NEAR(fmodf(fabsf(model.stage.items[1].rotation), 15), 0));
    model.pointer_add = 0;
    mouse(0, 0, 0, 0);
    assert(model.history_pos == depth + 1);
    assert(undo() && NEAR(model.stage.items[1].rotation, 0));

    /* Motion */
    ok(GR_DESKTOP_MODE, GRCEM_ROUTE, 0);
    ok(GR_DESKTOP_ROUTE_ENABLE, 0, 1);
    assert(model.stage.items[1].motion.type);
    ok(GR_DESKTOP_ROUTE_PERIOD, 0, 6.5f);
    ok(GR_DESKTOP_ROUTE_PHASE, 0, 1.5f);
    assert(model.stage.items[1].motion.period == 390 && model.stage.items[1].motion.phase == 90);
    i = model.stage.items[1].motion.count;
    ok(GR_DESKTOP_ROUTE_ADD, 0, 0);
    assert(model.stage.items[1].motion.count == i + 1);
    ok(GR_DESKTOP_DELETE, 0, 0);
    assert(model.stage.items[1].motion.count == i && model.stage.count == 2);
    ok(GR_DESKTOP_ROUTE_ENABLE, 0, 0);
    ok(GR_DESKTOP_MODE, GRCEM_ROUTE, 0); /* Same mode again returns to the stage. */
    assert(model.mode == GRCEM_CANVAS && !model.stage.items[1].motion.type);

    /* Copies, select all, shift-click and delete */
    ok(GR_DESKTOP_DUPLICATE, 0, 0);
    assert(model.stage.count == 3);
    ok(GR_DESKTOP_SELECT_ALL, 0, 0);
    assert(model.stage.selected[0] && model.stage.selected[1] && model.stage.selected[2]);
    model.pointer_add = 1;
    mouse(1, 1, 0, -4);
    mouse(0, 0, 0, 0);
    assert(!model.stage.selected[0] && model.stage.selected[1] && model.stage.selected[2]);
    model.pointer_add = 0;
    ok(GR_DESKTOP_DELETE, 0, 0);
    assert(model.stage.selected[0] || model.stage.primary < 0);
    for (depth = i = 0; i < model.stage.count; ++i)
        depth += !!(model.stage.items[i].flags & GRCEM_PRESENT);
    assert(depth == 1);

    /* Blast zones never cross, and reset in one step. */
    ok(GR_DESKTOP_BOUND, 0, -200);
    assert(NEAR(model.stage.blast.left, -200));
    ok(GR_DESKTOP_BOUND, 0, 9999);
    assert(model.stage.blast.left < model.stage.blast.right);
    ok(GR_DESKTOP_BOUNDS_RESET, 0, 0);
    assert(NEAR(model.stage.blast.left, -240));

    /* Spawns */
    ok(GR_DESKTOP_MODE, GRCEM_SPAWNS, 0);
    ok(GR_DESKTOP_SPAWN_KIND, 1, 0);
    ok(GR_DESKTOP_SPAWN_PLAYER, 1, 0);
    ok(GR_DESKTOP_SET_X, 0, 12);
    assert(NEAR(model.stage.respawns[1].x, 12) && NEAR(model.stage.spawns[1].x, 50));
    ok(GR_DESKTOP_SPAWN_RESET, 0, 0);
    assert(NEAR(model.stage.respawns[1].x, 50));

    assert(run(GR_DESKTOP_SET_X, 0, NAN) == GRCEM_BAD_ARGUMENT);
    assert(run(9999, 0, 0) == GRCEM_BAD_ARGUMENT);
    return 0;
}
