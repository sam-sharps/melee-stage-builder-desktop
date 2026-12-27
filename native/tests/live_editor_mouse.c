/* Exercise the real editor model with mixed pointer and controller gestures. */
#include <assert.h>
#include <math.h>
#include "grcustomeditmodel.h"

double pc_rank_sqrt(double x) { return sqrt(x); }
double pc_rank_exp(double x) { return exp(x); }

static GrCustomEditModel model;

static void frame(unsigned held, int mouse, float x, float y)
{
    GrCustomEditModelInput in = { 0 };
    GrCustomEditModelResult result;
    in.dt = 1.0f / 60;
    in.units_per_pixel = 0.5f;
    in.pointer_down = mouse == 2;
    in.pointer_moved = mouse != 0;
    in.pointer_x = x;
    in.pointer_y = y;
    in.held = held;
    grCustomEditModelStep(&model, &in, &result);
    assert(result.error == GRCEM_OK);
}

static void tap(unsigned held)
{
    frame(held, 0, 0, 0);
    frame(0, 0, 0, 0);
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
    GrCustomEditModelCatalogEntry piece = {
        .item = {
            .id = 1, .source_index = 1, .owner_base = 0,
            .scale_x = 1, .scale_y = 1, .min_x = -15, .max_x = 15,
            .min_y = -1, .max_y = 1, .flags = GRCEM_PRESENT | GRCEM_SURFACE
        },
        .category = 4, .common = 1, .available = 1
    };
    assert(grCustomEditModelInit(&model, NULL, &base, 1, &blast) == GRCEM_OK);
    assert(grCustomEditModelSetSpawnPoints(&model, spawns, 2, spawns, 2) == GRCEM_OK);
    assert(grCustomEditModelSetCatalog(&model, &piece, 1) == GRCEM_OK);
    model.snap_enabled = 0;

    tap(GRCEM_L | GRCEM_Y);
    assert(model.mode == GRCEM_SPAWNS);
    frame(GRCEM_A, 2, 50, 32);  /* Player 2 badge, above the feet marker. */
    frame(GRCEM_A, 2, 35, 47);
    frame(0, 1, 35, 47);
    assert(model.stage.spawns[0].x == -50 && model.stage.spawns[1].x == 35);
    assert(model.stage.spawns[1].y == 35 && model.stage.respawns[1].y == 20);
    tap(GRCEM_L | GRCEM_B);
    assert(model.stage.spawns[1].x == 50 && model.stage.spawns[1].y == 20);
    tap(GRCEM_B);

    tap(GRCEM_L | GRCEM_A);
    assert(model.mode == GRCEM_BOUNDS);
    frame(0, 2, 240, 210);
    frame(0, 2, 189, 135);
    frame(0, 1, 189, 135);
    assert(model.stage.blast.right == 189 && model.stage.blast.top == 135);
    assert(model.stage.blast.left == -240 && model.stage.blast.bottom == -150);
    tap(GRCEM_L | GRCEM_B);
    assert(model.stage.blast.right == 240 && model.stage.blast.top == 210);
    tap(GRCEM_B);

    tap(GRCEM_R | GRCEM_A);
    assert(model.mode == GRCEM_CATALOG);
    tap(GRCEM_A);
    assert(model.mode == GRCEM_DRAFT);
    frame(0, 1, -78, 30);
    frame(0, 1, -62, 38);
    frame(GRCEM_A, 2, -62, 38);
    frame(0, 1, -62, 38);
    assert(model.mode == GRCEM_CANVAS && model.stage.count == 2);
    assert(model.stage.items[1].x == -62 && model.stage.items[1].y == 38);
    tap(GRCEM_L | GRCEM_B);
    assert(model.stage.count == 1);
    tap(GRCEM_R | GRCEM_B);
    assert(model.stage.count == 2);
    return 0;
}
