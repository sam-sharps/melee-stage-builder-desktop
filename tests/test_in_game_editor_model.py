from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "melee-decomp/src/melee/gr"

# Exercise the real translation unit, not a Python reimplementation. Keeping the
# fixture here makes the portable C89 compiler contract visible beside its tests.
FIXTURE = r'''
#include "grcustomeditmodel.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static GrCustomEditModel m, other, checkpoint;
static GrCustomEditModelTransaction transaction;
static GrCustomEditModelItem items[GRCEM_MAX_ITEMS];
static GrCustomEditModelCatalogEntry catalog[GRCEM_MAX_CATALOG];
static GrCustomEditModelResult result;
static GrCustomEditModelBounds blast = { -180, 180, -120, 180 };

static int near(float a, float b)
{ return fabs(a - b) < 0.002; }
static GrCustomEditModelItem item(int id, float x, float y)
{
    GrCustomEditModelItem p;
    memset(&p, 0, sizeof(p));
    p.id = id; p.source_index = id; p.owner_base = 0;
    p.flags = GRCEM_PRESENT | GRCEM_SURFACE;
    p.x = x; p.y = y; p.scale_x = p.scale_y = 1;
    p.min_x = -10; p.max_x = 10; p.min_y = -5; p.max_y = 5;
    p.surface_mask = GRCEM_SURFACE_ALL;
    p.surface_values = GRCEM_TECHABLE | GRCEM_LEFT_LEDGE;
    p.material = 2; p.traction = 1.0f;
    return p;
}
static void setup(void)
{
    int i;
    items[0] = item(0, 0, -40); items[0].flags |= GRCEM_IS_BASE;
    items[0].min_x = -50; items[0].max_x = 50;
    items[1] = item(1, -20, 10);
    items[2] = item(2, 30, 25);
    assert(grCustomEditModelInit(&m, NULL, items, 3, &blast) == GRCEM_OK);
    for (i = 0; i < GRCEM_MAX_CATALOG; ++i) {
        catalog[i].item = item(i, 0, 0);
        catalog[i].item.source_index = 1000 + i;
        catalog[i].category = i % 2 ? 4 : 5;
        catalog[i].available = 1;
        catalog[i].common = 1;
        catalog[i].family_key = 0;
        catalog[i].favorite_key = i + 1;
        catalog[i].display_name = NULL;
    }
    assert(grCustomEditModelSetCatalog(&m, catalog, GRCEM_MAX_CATALOG) == GRCEM_OK);
    m.catalog_category = 0; /* Legacy geometry cases exercise the complete fixture. */
}
static GrCustomEditModelResult send(GrCustomEditModel* model, unsigned int held,
    float sx, float sy, float cx, float cy, float dt)
{
    GrCustomEditModelInput input;
    GrCustomEditModelResult r;
    memset(&input, 0, sizeof(input));
    input.held = held; input.stick_x = sx; input.stick_y = sy;
    input.cstick_x = cx; input.cstick_y = cy; input.dt = dt;
    input.units_per_pixel = 0.25f;
    grCustomEditModelStep(model, &input, &r);
    return r;
}
static void step(unsigned int held, float sx, float sy, float cx, float cy)
{
    result = send(&m, held, sx, sy, cx, cy, 1.0f / 60.0f);
    if (result.error != GRCEM_OK) {
        fprintf(stderr, "Unexpected model error %d: %s\n", result.error,
                grCustomEditModelErrorString(result.error));
        abort();
    }
}
static void neutral(void) { step(0, 0, 0, 0, 0); }
static void tap(unsigned int held)
{ step(held, 0, 0, 0, 0); neutral(); }
static void property_row(unsigned int property)
{
    int i;
    assert(m.mode==GRCEM_PROPERTIES);
    for(i=0;i<grCustomEditModelPropertyCount(&m);i++) {
        if(grCustomEditModelPropertyAt(&m,m.property_index)==property) return;
        tap(GRCEM_DOWN);
    }
    assert(0);
}
static void property_toggle(unsigned int property)
{
    tap(GRCEM_Z|GRCEM_A);assert(m.mode==GRCEM_PROPERTIES);
    property_row(property);tap(GRCEM_A);tap(GRCEM_B);
}
static void select_one(int index)
{ assert(grCustomEditModelSelect(&m, &index, 1, index) == GRCEM_OK); }
static void select_group(void)
{
    int group[2]; group[0] = 1; group[1] = 2;
    assert(grCustomEditModelSelect(&m, group, 2, 1) == GRCEM_OK);
}
static void body(void)
{
    m.cursor.x = m.stage.items[m.stage.primary].x;
    m.cursor.y = m.stage.items[m.stage.primary].y;
    step(GRCEM_A, 0, 0, 0, 0);
    assert(m.hold == GRCEM_HOLD_BODY);
}
static void corner(int which)
{
    GrCustomEditModelFrame f;
    assert(grCustomEditModelSelectionFrame(&m, &f));
    grCustomEditModelFrameCorner(&f, which, &m.cursor);
    step(GRCEM_A, 0, 0, 0, 0);
    assert(m.hold == GRCEM_HOLD_CORNER);
    assert(m.corner == which);
}
static void check_pin(void)
{
    GrCustomEditModelFrame f;
    GrCustomEditModelPoint p;
    assert(grCustomEditModelSelectionFrame(&m, &f));
    grCustomEditModelFrameCorner(&f, (m.corner + 2) % 4, &p);
    assert(near(p.x, m.pin.x)); assert(near(p.y, m.pin.y));
}
static void check_same_stage(const GrCustomEditModelStage* a,
                             const GrCustomEditModelStage* b)
{
    int i;
    assert(a->count == b->count);
    for (i = 0; i < a->count; ++i) {
        assert(a->items[i].id == b->items[i].id);
        assert(a->items[i].source_index == b->items[i].source_index);
        assert(a->items[i].flags == b->items[i].flags);
        assert(a->items[i].owner_base == b->items[i].owner_base);
        assert(near(a->items[i].x, b->items[i].x));
        assert(near(a->items[i].y, b->items[i].y));
        assert(near(a->items[i].rotation, b->items[i].rotation));
        assert(near(a->items[i].scale_x, b->items[i].scale_x));
        assert(near(a->items[i].scale_y, b->items[i].scale_y));
    }
}
static void empty_cursor(void)
{
    int i;
    GrCustomEditModelResult regular, unmodified;
    setup(); assert(m.stage.primary == -1); assert(!m.dirty);
    other = checkpoint = m;
    for (i = 0; i < 30; ++i) {
        step(GRCEM_L, 0.4f, 0, 1, 1);
        regular = send(&other, GRCEM_R, 0.4f, 0, 0, 0, 1.0f / 60.0f);
        unmodified = send(&checkpoint, 0, 0.4f, 0, 1, 1, 1.0f / 60.0f);
        assert(regular.error == GRCEM_OK && unmodified.error == GRCEM_OK);
        assert(!(result.events & GRCEM_EVENT_CHANGED));
        assert(!((regular.events | unmodified.events) & GRCEM_EVENT_CHANGED));
    }
    /* L is fine movement even on an empty canvas. R and the C-stick must
     * neither accelerate an unheld cursor nor edit unselected geometry. */
    assert(m.cursor.x > 0); assert(near(m.cursor.x * 4, other.cursor.x));
    assert(near(other.cursor.x, checkpoint.cursor.x));
    assert(near(m.cursor.y, 0) && near(other.cursor.y, 0) && near(checkpoint.cursor.y, 0));
    assert(!m.dirty); assert(m.history_pos == 0);
    check_same_stage(&m.stage, &m.saved);
    check_same_stage(&other.stage, &other.saved);
    check_same_stage(&checkpoint.stage, &checkpoint.saved);
    tap(GRCEM_LEFT); assert(m.stage.primary == -1);
}
static void selection_navigation(void)
{
    int i;
    setup(); m.cursor.x = -20; m.cursor.y = 10;
    tap(GRCEM_A); assert(m.stage.primary == 1);
    assert(!m.dirty); assert(m.history_pos == 0);
    step(GRCEM_B, 0, 0, 0, 0); assert(m.stage.primary == 1);
    neutral(); assert(m.stage.primary == -1);
    assert(!m.dirty); assert(m.history_pos == 0);
    m.cursor.x = -40; m.cursor.y = 0;
    step(GRCEM_A, 0, 0, 0, 0);
    assert(m.hold == GRCEM_HOLD_MARQUEE);
    for (i = 0; i < 35; ++i) step(GRCEM_A, 1, 0.5f, 0, 0);
    neutral();
    assert(m.stage.selected[1] && m.stage.selected[2]);
    assert(!m.stage.selected[0]); assert(!m.dirty); assert(m.history_pos == 0);
    m.cursor.x = 120; m.cursor.y = 100;
    tap(GRCEM_A); assert(m.stage.primary == -1);
}
static void body_history(void)
{
    int i;
    setup(); select_group(); body();
    for (i = 0; i < 40; ++i) step(GRCEM_A, 0.7f, 0.3f, 0, 0);
    assert(m.history_pos == 0); assert(m.gesture_active); assert(m.dirty);
    assert(near(m.stage.items[2].x - m.stage.items[1].x, 50));
    assert(near(m.stage.items[2].y - m.stage.items[1].y, 15));
    assert(near(m.stage.items[0].x, 0));
    neutral(); assert(m.history_pos == 1); other = m;
    tap(GRCEM_L | GRCEM_B); check_same_stage(&m.stage, &m.saved);
    assert(!m.dirty);
    tap(GRCEM_R | GRCEM_B); check_same_stage(&m.stage, &other.stage);
    assert(m.dirty);
}
static void dpad_chords(void)
{
    float x;
    int i;
    setup(); select_one(1); body();
    step(GRCEM_A | GRCEM_RIGHT, 0, 0, 0, 0);
    assert(near(m.stage.items[1].x, -19));
    step(GRCEM_A | GRCEM_RIGHT | GRCEM_L, 0, 0, 0, 0);
    assert(near(m.stage.items[1].x, -19.75f));
    neutral(); assert(m.history_pos == 1);
    tap(GRCEM_L | GRCEM_B); assert(near(m.stage.items[1].x, -20));
    body(); step(GRCEM_A | GRCEM_LEFT, 0, 0, 0, 0);
    step(GRCEM_A | GRCEM_LEFT | GRCEM_R, 0, 0, 0, 0);
    assert(near(m.stage.items[1].x, -25));
    x = m.stage.items[1].x;
    for (i = 0; i < 8; ++i) step(GRCEM_A | GRCEM_LEFT | GRCEM_R, 0, 0, 0, 0);
    assert(near(m.stage.items[1].x, x));
    step(GRCEM_A | GRCEM_LEFT | GRCEM_R, 0, 0, 0, 0);
    assert(near(m.stage.items[1].x, x - 5));
    neutral();
    setup(); select_one(1); body();
    step(GRCEM_A | GRCEM_DOWN, 0, 0, 0, 0);
    step(GRCEM_A | GRCEM_DOWN | GRCEM_Z, 0, 0, 0, 0);
    assert(!m.help_open && m.hold == GRCEM_HOLD_BODY);
    assert(near(m.stage.items[1].y, 10));
    assert(m.history_pos == 0); assert(!m.dirty);
}
static void dpad_repeat(void)
{
    int i;
    setup(); select_one(1); body(); other = m;
    send(&m, GRCEM_A | GRCEM_RIGHT, 0, 0, 0, 0, 0);
    send(&other, GRCEM_A | GRCEM_RIGHT, 0, 0, 0, 0, 0);
    for (i = 0; i < 60; ++i) send(&m, GRCEM_A | GRCEM_RIGHT, 0, 0, 0, 0, 0.01f);
    for (i = 0; i < 6; ++i) send(&other, GRCEM_A | GRCEM_RIGHT, 0, 0, 0, 0, 0.1f);
    assert(near(m.stage.items[1].x, other.stage.items[1].x));
    assert(near(m.stage.items[1].x, -10));
}
static void rotation_chords(void)
{
    int i;
    setup(); select_group(); other = m;
    for (i = 0; i < 7; ++i) step(0, 0, 0, 0.8f, 0.9f);
    assert(m.stage.items[1].rotation > 0);
    step(GRCEM_R, 0, 0, 0.8f, 0.9f);
    send(&other, GRCEM_R, 0, 0, 0.8f, 0.9f, 1.0f / 60.0f);
    check_same_stage(&m.stage, &other.stage);
    assert(near(m.stage.items[1].rotation, 15));
    step(0, 0, 0, 0.8f, 0);
    assert(near(m.stage.items[1].rotation, 15));
    neutral(); assert(m.history_pos == 1);
    tap(GRCEM_L | GRCEM_B); check_same_stage(&m.stage, &m.saved);
    for (i = 0; i < 5; ++i) step(0, 0, 0, 0, 1);
    assert(!m.dirty); assert(m.history_pos == 0);
}
static void frozen_pivot(void)
{
    GrCustomEditModelPoint pivot;
    float x, y, angle, ex, ey;
    int i;
    setup(); select_group(); m.stage.items[2].rotation = 37;
    step(0, 0, 0, 0.6f, 0); pivot = m.pivot;
    for (i = 0; i < 80; ++i) {
        step(0, 0, 0, 0.6f, 0.9f);
        assert(near(m.pivot.x, pivot.x)); assert(near(m.pivot.y, pivot.y));
    }
    angle = m.stage.items[1].rotation * 3.14159265358979323846f / 180;
    x = -20 - pivot.x; y = 10 - pivot.y;
    ex = pivot.x + x * (float) cos(angle) - y * (float) sin(angle);
    ey = pivot.y + x * (float) sin(angle) + y * (float) cos(angle);
    assert(near(m.stage.items[1].x, ex)); assert(near(m.stage.items[1].y, ey));
    assert(near(m.stage.items[2].rotation - m.stage.items[1].rotation, 37));
}
static void rotation_preserves_drag(void)
{
    float dx, dy;
    setup(); select_group(); body();
    step(GRCEM_A, 0, 0, 0.8f, 0);
    step(GRCEM_A | GRCEM_RIGHT, 0, 0, 0.8f, 0);
    dx = m.stage.items[1].x - m.c_delta[1].x;
    dy = m.stage.items[1].y - m.c_delta[1].y;
    step(GRCEM_A | GRCEM_L, 0, 0, 0.8f, 0);
    assert(near(m.stage.items[1].rotation, 1));
    assert(near(m.stage.items[1].x - m.c_delta[1].x, dx));
    assert(near(m.stage.items[1].y - m.c_delta[1].y, dy));
    assert(near(dx, -19));
}
static void corner_resize(void)
{
    int i;
    GrCustomEditModelPoint pin;
    setup(); m.stage.items[1].rotation = 32;
    m.stage.items[1].scale_x = -1.2f;
    m.stage.items[1].min_x = -3; m.stage.items[1].max_x = 17;
    select_one(1); corner(1); pin = m.pin;
    for (i = 0; i < 12; ++i) step(GRCEM_A, 0.6f, 0.4f, 1, 1);
    assert(near(m.stage.items[1].rotation, 32));
    assert(m.stage.items[1].scale_x < 0); check_pin();
    assert(near(m.pin.x, pin.x)); assert(near(m.pin.y, pin.y));
    assert(fabs(m.stage.items[1].scale_x) <= 4.001);
    neutral(); assert(m.history_pos == 1);
    tap(GRCEM_L | GRCEM_B);
    assert(near(m.stage.items[1].scale_x, -1.2f));
    assert(near(m.stage.items[1].rotation, 32));
}
static void corner_orbit(void)
{
    float sx, sy, x, y, radius;
    int i;
    setup(); select_one(1); corner(2);
    sx = m.stage.items[1].scale_x; sy = m.stage.items[1].scale_y;
    x = m.cursor.x - m.pin.x; y = m.cursor.y - m.pin.y;
    radius = x * x + y * y;
    step(GRCEM_A | GRCEM_X | GRCEM_RIGHT, 0, 0, 0, 0);
    assert(near(m.stage.items[1].rotation, 5)); check_pin();
    step(GRCEM_A | GRCEM_X, 0, 0, 0, 0);
    for (i = 0; i < 15; ++i) step(GRCEM_A | GRCEM_X, 0.3f, 0.7f, 1, 0);
    assert(near(m.stage.items[1].scale_x, sx)); assert(near(m.stage.items[1].scale_y, sy));
    x = m.cursor.x - m.pin.x; y = m.cursor.y - m.pin.y;
    assert(fabs(x * x + y * y - radius) < 0.02); check_pin();
    step(GRCEM_A, 0, 0, 0, 0); assert(m.hold == GRCEM_HOLD_CORNER);
    step(GRCEM_A | GRCEM_RIGHT | GRCEM_L, 0, 0, 0, 0); check_pin();
    neutral(); assert(m.history_pos == 1); assert(m.stage.count == 3);
}
static void group_corner(void)
{
    int i;
    setup(); m.stage.items[1].rotation = 23; m.stage.items[2].rotation = -41;
    m.stage.items[2].scale_y = -1;
    select_group(); corner(1);
    for (i = 0; i < 18; ++i) { step(GRCEM_A, 0.9f, 0.4f, 0, 0); check_pin(); }
    assert(m.stage.items[2].scale_y < 0);
    assert(near(m.stage.items[1].rotation, 23)); assert(near(m.stage.items[2].rotation, -41));
    step(GRCEM_A | GRCEM_X | GRCEM_R | GRCEM_LEFT, 0, 0, 0, 0); check_pin();
    assert(near(m.stage.items[1].rotation, 8));
    step(GRCEM_A | GRCEM_X | GRCEM_Z | GRCEM_L, 0, 0, 0, 0); check_pin();
    assert(near(m.stage.items[1].rotation, 0));
    neutral(); assert(m.history_pos == 1);
}
static void duplicate_mirror(void)
{
    setup(); select_group(); tap(GRCEM_X);
    assert(m.stage.count == 5); assert(m.stage.primary == 3);
    assert(m.stage.items[3].source_index == 1);
    assert(near(m.stage.items[3].x, -15)); assert(near(m.stage.items[3].y, 15));
    assert(m.stage.items[4].surface_values == m.stage.items[2].surface_values);
    assert(m.stage.items[3].owner_base == 0);
    tap(GRCEM_L | GRCEM_B); assert(m.stage.count == 3);
    m.stage.items[0].flags |= GRCEM_HIDDEN;
    m.stage.items[1].rotation = 24;
    m.stage.items[1].surface_overrides = GRCEM_LEFT_LEDGE | GRCEM_MATERIAL;
    tap(GRCEM_R | GRCEM_X);
    assert(m.stage.count == 5); assert(near(m.stage.items[3].x, 20));
    assert(near(m.stage.items[3].rotation, -24));
    assert(near(m.stage.items[3].scale_x, -1));
    assert(!(m.stage.items[3].surface_values & GRCEM_LEFT_LEDGE));
    assert(m.stage.items[3].surface_values & GRCEM_RIGHT_LEDGE);
    assert(m.stage.items[3].surface_overrides == (GRCEM_RIGHT_LEDGE | GRCEM_MATERIAL));
    assert(grCustomEditModelHitTest(&m, m.stage.items[3].x, m.stage.items[3].y) == 3);
}
static void duplicate_ownership(void)
{
    int group[2];
    setup(); group[0] = 0; group[1] = 1;
    assert(grCustomEditModelSelect(&m, group, 2, 0) == GRCEM_OK);
    tap(GRCEM_X);
    assert(m.stage.items[3].owner_base == m.stage.items[3].id);
    assert(m.stage.items[4].owner_base == m.stage.items[3].id);
    result = send(&m, GRCEM_R | GRCEM_X, 0, 0, 0, 0, 0.01f);
    assert(result.error == GRCEM_MIRROR_BASE); assert(m.stage.count == 5);
    neutral(); select_group(); m.stage.items[2].owner_base = m.stage.items[3].id;
    result = send(&m, GRCEM_R | GRCEM_X, 0, 0, 0, 0, 0.01f);
    assert(result.error == GRCEM_MIXED_OWNERS); assert(m.stage.count == 5);
    neutral(); select_one(1); m.stage.items[1].owner_base = -1; m.stage.active_base = -1;
    result = send(&m, GRCEM_R | GRCEM_X, 0, 0, 0, 0, 0.01f);
    assert(result.error == GRCEM_NO_OWNER); assert(m.stage.count == 5);
}
static void capacity_transaction(void)
{
    int i;
    setup(); select_group(); m.config.clone_limit = 1;
    grCustomEditModelCheckpoint(&m, &checkpoint);
    result = send(&m, GRCEM_X, 0, 0, 0, 0, 0.01f);
    assert(result.error == GRCEM_CAPACITY); assert(m.stage.count == 3);
    assert(!m.dirty); assert(!m.history_pos);
    grCustomEditModelRestore(&m, &checkpoint, &result);
    assert(!memcmp(&m, &checkpoint, sizeof(m)));
    m.config.clone_limit = 16; select_one(1);
    grCustomEditModelCheckpoint(&m, &checkpoint);
    step(GRCEM_X, 0, 0, 0, 0); assert(result.created_count == 1);
    assert(result.events & GRCEM_EVENT_DUPLICATE);
    grCustomEditModelRestore(&m, &checkpoint, &result);
    assert(!memcmp(&m, &checkpoint, sizeof(m)));
    for (i = 0; i < 16; ++i) tap(GRCEM_X);
    assert(m.stage.count == 19);
    result = send(&m, GRCEM_X, 0, 0, 0, 0, 0.01f);
    assert(result.error == GRCEM_CAPACITY); assert(m.stage.count == 19);
    assert(m.history_pos == GRCEM_HISTORY);
}
static void compact_transaction_history(void)
{
    int i, redo_case;
    for (redo_case = 0; redo_case < 2; ++redo_case) {
        setup(); select_one(1);
        for (i = 0; i < 24; ++i) property_toggle(GRCEM_DROP_THROUGH);
        assert(m.history_pos == GRCEM_HISTORY);
        if (redo_case) {
            grCustomEditModelUndo(&m, 0, &result);
            grCustomEditModelUndo(&m, 0, &result);
        }
        /* Releasing this live drag and duplicating commits twice in one
         * update, overwriting redo or shifting a full history twice. */
        body();step(GRCEM_A|GRCEM_RIGHT,0,0,0,0);
        checkpoint = m;
        grCustomEditModelBeginTransaction(&m, &transaction);
        step(GRCEM_X, 0, 0, 0, 0);
        assert(transaction.count == 2 && !transaction.overflow);
        assert(m.stage.count == checkpoint.stage.count + 1);
        grCustomEditModelRollbackTransaction(&m, &result);
        checkpoint.work = m.work;
        assert(!memcmp(&m, &checkpoint, sizeof(m)));
        assert(m.transaction == NULL);
    }
    setup(); select_one(1);tap(GRCEM_Z|GRCEM_A);
    property_row(GRCEM_DROP_THROUGH);checkpoint=m;
    grCustomEditModelBeginTransaction(&m, &transaction);
    for (i = 0; i < 3; ++i) {
        result = send(&m, GRCEM_A, 0, 0, 0, 0, 0.01f);
        if(i<2) result = send(&m, 0, 0, 0, 0, 0, 0.01f);
    }
    assert(result.error == GRCEM_CAPACITY);
    checkpoint.work = m.work;
    assert(!memcmp(&m, &checkpoint, sizeof(m)));
    tap(GRCEM_B);
    grCustomEditModelBeginTransaction(&m, &transaction);
    tap(GRCEM_X);
    grCustomEditModelAcceptTransaction(&m);
    assert(m.transaction == NULL && m.stage.count == 4);
    assert(sizeof(transaction) + 140000 < sizeof(m));
}
static void shared_visible_budget(void)
{
    GrCustomEditModelConfig config;
    int history;
    setup(); m.config.visible_limit = 4; select_group();
    result = send(&m, GRCEM_X, 0, 0, 0, 0, 0.01f);
    assert(result.error == GRCEM_CAPACITY && m.stage.count == 3);
    assert(!m.dirty && !m.history_pos);
    neutral(); select_one(1); tap(GRCEM_X);
    assert(m.stage.count == 4);
    history = m.history_pos;
    result = send(&m, GRCEM_X, 0, 0, 0, 0, 0.01f);
    assert(result.error == GRCEM_CAPACITY && m.history_pos == history);
    neutral(); tap(GRCEM_Y); select_one(1); tap(GRCEM_X);
    assert(m.stage.count == 4); /* Deleting a clone releases its budget. */
    setup(); m.config.visible_limit = 3;
    m.stage.items[2].flags |= GRCEM_HIDDEN; select_one(1);
    result = send(&m, GRCEM_X, 0, 0, 0, 0, 0.01f);
    assert(result.error == GRCEM_CAPACITY); /* Hidden pieces still serialize. */
    setup(); grCustomEditModelDefaultConfig(&config); config.visible_limit = 2;
    assert(grCustomEditModelInit(&m, &config, items, 3, &blast) == GRCEM_OK);
    select_one(1); body(); step(GRCEM_A | GRCEM_RIGHT, 0, 0, 0, 0); neutral();
    assert(m.stage.items[1].x > items[1].x); /* Older larger saves remain editable. */
    result = send(&m, GRCEM_X, 0, 0, 0, 0, 0.01f);
    assert(result.error == GRCEM_CAPACITY);
    neutral(); select_one(2); tap(GRCEM_Y); select_one(1); tap(GRCEM_Y);
    select_one(0); step(GRCEM_X, 0, 0, 0, 0);
    assert(result.events & GRCEM_EVENT_DUPLICATE);
}
static void replace_deleted_clone(void)
{
    int i, deleted_id, replacement_id;
    setup(); m.config.clone_limit = 1; select_one(1);
    tap(GRCEM_X); deleted_id = m.stage.items[m.stage.primary].id;
    tap(GRCEM_Y); assert(m.stage.count == 3);
    select_one(1); tap(GRCEM_X);
    replacement_id = m.stage.items[m.stage.primary].id;
    assert(replacement_id != deleted_id);
    assert(m.stage.count == 4);
    tap(GRCEM_L | GRCEM_B); assert(m.stage.count == 3);
    tap(GRCEM_L | GRCEM_B);
    assert(m.stage.count == 4 && m.stage.items[3].id == deleted_id);
    tap(GRCEM_R | GRCEM_B); tap(GRCEM_R | GRCEM_B);
    assert(m.stage.count == 4 && m.stage.items[3].id == replacement_id);
    for (i = 0; i < GRCEM_MAX_ITEMS * 2; ++i) {
        tap(GRCEM_Y); assert(m.stage.count == 3);
        select_one(1); tap(GRCEM_X); assert(m.stage.count == 4);
    }
}
static void delete_history(void)
{
    int i, all[3];
    setup(); select_group(); tap(GRCEM_Y);
    assert(m.stage.items[1].flags & GRCEM_DELETED);
    assert(m.stage.items[2].flags & GRCEM_DELETED);
    assert(m.stage.primary == -1);
    tap(GRCEM_L | GRCEM_B); assert(!(m.stage.items[1].flags & GRCEM_DELETED));
    for (i = 0; i < 3; ++i) all[i] = i;
    assert(grCustomEditModelSelect(&m, all, 3, 0) == GRCEM_OK);
    result = send(&m, GRCEM_Y, 0, 0, 0, 0, 0.01f);
    assert(result.error == GRCEM_LAST_ITEM);
    neutral(); select_one(0); tap(GRCEM_Y);
    assert(m.stage.items[1].owner_base == -1);
    assert(m.stage.active_base == -1);
    tap(GRCEM_L | GRCEM_B); assert(m.stage.items[1].owner_base == 0);
}
static void properties(void)
{
    int i, history;
    setup();select_group();checkpoint=m;
    tap(GRCEM_Z|GRCEM_A);
    assert(m.mode==GRCEM_PROPERTIES && m.property_return_mode==GRCEM_CANVAS);
    assert(!m.help_open && !m.dirty && !m.history_pos);
    assert(grCustomEditModelPropertyCount(&m)==6);
    assert(grCustomEditModelPropertyAt(&m,-1)==0);
    assert(grCustomEditModelPropertyAt(&m,6)==0);
    assert(grCustomEditModelPropertiesItem(&m)==&m.stage.items[1]);
    property_row(GRCEM_DROP_THROUGH);tap(GRCEM_A);
    assert(m.stage.items[1].surface_values&GRCEM_DROP_THROUGH);
    assert(m.stage.items[1].surface_overrides==GRCEM_DROP_THROUGH);
    assert(!memcmp(&m.stage.items[2],&checkpoint.stage.items[2],sizeof(m.stage.items[2])));
    assert(m.history_pos==1 && !m.gesture_active);
    tap(GRCEM_RIGHT);assert(m.history_pos==1); /* Already on: no-op. */
    tap(GRCEM_B);tap(GRCEM_L|GRCEM_B);
    assert(!m.stage.items[1].surface_overrides);
    tap(GRCEM_R|GRCEM_B);assert(m.stage.items[1].surface_overrides==GRCEM_DROP_THROUGH);
    tap(GRCEM_Z|GRCEM_A);property_row(GRCEM_DROP_THROUGH);tap(GRCEM_LEFT);
    assert(!(m.stage.items[1].surface_values&GRCEM_DROP_THROUGH));
    assert(m.stage.items[1].surface_overrides==GRCEM_DROP_THROUGH);
    property_row(GRCEM_TECHABLE);tap(GRCEM_A);
    assert(!(m.stage.items[1].surface_values&GRCEM_TECHABLE));
    property_row(GRCEM_LEFT_LEDGE);tap(GRCEM_LEFT);
    assert(!(m.stage.items[1].surface_values&GRCEM_LEFT_LEDGE));
    property_row(GRCEM_RIGHT_LEDGE);tap(GRCEM_RIGHT);
    assert(m.stage.items[1].surface_values&GRCEM_RIGHT_LEDGE);
    property_row(GRCEM_TRACTION);tap(GRCEM_RIGHT);assert(near(m.stage.items[1].traction,1.15f));
    for(i=0;i<5;i++)tap(GRCEM_RIGHT);
    assert(near(m.stage.items[1].traction,1.75f));history=m.history_pos;
    tap(GRCEM_RIGHT);assert(m.history_pos==history);
    for(i=0;i<12;i++)tap(GRCEM_LEFT);
    assert(near(m.stage.items[1].traction,.05f));history=m.history_pos;
    tap(GRCEM_LEFT);assert(m.history_pos==history);
    property_row(GRCEM_MATERIAL);
    for(i=0;i<2;i++)tap(GRCEM_LEFT);
    assert(m.stage.items[1].material==0 && !(m.stage.items[1].surface_overrides&GRCEM_MATERIAL));
    tap(GRCEM_A);assert(m.stage.items[1].material==1 && (m.stage.items[1].surface_overrides&GRCEM_MATERIAL));
    tap(GRCEM_START);assert(m.mode==GRCEM_CANVAS && !(result.events&GRCEM_EVENT_SAVE_PLAY));
    assert(m.dirty);grCustomEditModelMarkSaved(&m);assert(!m.dirty);
    tap(GRCEM_L|GRCEM_B);assert(m.dirty);tap(GRCEM_R|GRCEM_B);assert(!m.dirty);
}
static void properties_navigation_and_ownership(void)
{
    int i, history;
    unsigned int old_chords[4]={GRCEM_B,GRCEM_X,GRCEM_Y,0};
    setup();select_one(1);checkpoint=m;
    for(i=0;i<4;i++) {
        step(GRCEM_Z|old_chords[i],0,0,1,1);neutral();
        assert(!m.help_open && !m.dirty && m.stage.primary==1);
    }
    step(GRCEM_Z,0,0,0,0);assert(m.help_open);
    step(GRCEM_Z|GRCEM_A,0,0,0,0);assert(m.mode==GRCEM_PROPERTIES && !m.help_open);
    step(GRCEM_A,0,0,0,0);neutral();
    assert(!m.dirty && !m.history_pos); /* Opening A cannot edit. */
    step(0,.8f,-.8f,1,1);assert(m.property_index==1 && !m.dirty);
    neutral();step(GRCEM_UP,0,0,0,0);neutral();assert(m.property_index==0);
    for(i=0;i<30;i++)step(GRCEM_A,0,0,0,0);
    assert(m.stage.items[1].material==3 && m.history_pos==1);neutral();
    history=m.history_pos;
    tap(GRCEM_Z);assert(m.help_open);
    step(GRCEM_A|GRCEM_RIGHT,1,1,1,1);neutral();
    assert(m.help_open && m.history_pos==history);
    tap(GRCEM_B);assert(!m.help_open && m.mode==GRCEM_PROPERTIES);
    tap(GRCEM_Z);assert(m.help_open);
    step(GRCEM_START,0,0,0,0);
    assert(m.mode==GRCEM_CANVAS && !m.help_open);
    assert(!(result.events&(GRCEM_EVENT_SAVE_PLAY|GRCEM_EVENT_RESET_STAGE)));
    step(GRCEM_START,0,0,0,0);neutral();assert(m.mode==GRCEM_CANVAS);
    assert(m.stage.count==checkpoint.stage.count && m.stage.primary==1);
    /* Z remains a modifier during a live drag; properties never steal it. */
    body();step(GRCEM_A|GRCEM_RIGHT,0,0,0,0);
    step(GRCEM_A|GRCEM_Z,0,0,0,0);
    assert(m.mode==GRCEM_CANVAS && m.gesture_active && m.history_pos==history);
    neutral();assert(m.history_pos==history+1);
    /* A-first entry is supported after selection, before a drag begins. */
    body();step(GRCEM_A|GRCEM_Z,0,0,0,0);
    assert(m.mode==GRCEM_PROPERTIES && !m.gesture_active && m.history_pos==history+1);
    step(GRCEM_Z,0,0,0,0);neutral();assert(!m.help_open);
    tap(GRCEM_B);assert(m.mode==GRCEM_CANVAS && m.stage.primary==1);
}
static void properties_capabilities_and_draft(void)
{
    GrCustomEditModelItem before;
    setup();select_one(1);
    m.stage.items[1].surface_mask=GRCEM_TECHABLE|GRCEM_MATERIAL;
    m.config.material_count=1;m.stage.items[1].material=0;
    tap(GRCEM_Z|GRCEM_A);assert(grCustomEditModelPropertyCount(&m)==1);
    assert(grCustomEditModelPropertyAt(&m,0)==GRCEM_TECHABLE);
    before=m.stage.items[1];tap(GRCEM_RIGHT);
    assert(!memcmp(&before,&m.stage.items[1],sizeof(before)) && !m.history_pos);
    tap(GRCEM_B);m.stage.items[1].flags|=GRCEM_DECORATIVE;
    tap(GRCEM_Z|GRCEM_A);assert(grCustomEditModelPropertyCount(&m)==0);
    before=m.stage.items[1];tap(GRCEM_A);tap(GRCEM_DOWN);tap(GRCEM_RIGHT);
    assert(!memcmp(&before,&m.stage.items[1],sizeof(before)) && !m.history_pos);
    tap(GRCEM_START);assert(m.mode==GRCEM_CANVAS);
    assert(grCustomEditModelPropertiesItem(&m)==NULL);
    setup();tap(GRCEM_R|GRCEM_A);tap(GRCEM_A);assert(m.mode==GRCEM_DRAFT);
    tap(GRCEM_Z|GRCEM_A);assert(m.property_return_mode==GRCEM_DRAFT);
    property_row(GRCEM_DROP_THROUGH);tap(GRCEM_A);
    assert(m.draft.surface_values&GRCEM_DROP_THROUGH);
    assert(!m.dirty && !m.history_pos && m.stage.count==3);
    tap(GRCEM_B);assert(m.mode==GRCEM_DRAFT);
    tap(GRCEM_A);assert(m.mode==GRCEM_CANVAS && m.stage.count==4 && m.history_pos==1);
    assert(m.stage.items[3].surface_values&GRCEM_DROP_THROUGH);
    assert(m.stage.items[3].surface_overrides&GRCEM_DROP_THROUGH);
}
static void alignment(void)
{
    float diff;
    setup(); select_group(); diff = m.stage.items[2].x - m.stage.items[1].x;
    tap(GRCEM_Z | GRCEM_LEFT);
    assert(near((m.stage.items[1].x + m.stage.items[2].x) * .5f, 0));
    assert(near(m.stage.items[2].x - m.stage.items[1].x, diff));
    assert(near(m.stage.items[1].y, 10));
    m.stage.blast.left = -100; m.stage.blast.right = 200;
    tap(GRCEM_Z | GRCEM_UP);
    assert(near((m.stage.items[1].x + m.stage.items[2].x) * .5f, 50));
    tap(GRCEM_Z | GRCEM_RIGHT);
    assert(near((m.stage.items[1].x + m.stage.items[2].x) * .5f, 0));
    m.stage.items[2].owner_base = -1;
    result = send(&m, GRCEM_Z | GRCEM_RIGHT, 0, 0, 0, 0, .01f);
    assert(result.error == GRCEM_MIXED_OWNERS);
}
static void catalog_draft(void)
{
    int i;
    setup(); tap(GRCEM_R | GRCEM_A); assert(m.mode == GRCEM_CATALOG);
    for (i = 0; i < 25; ++i) tap(GRCEM_RIGHT);
    assert(m.catalog_index == 25); assert(m.catalog_index / 24 == 1);
    tap(GRCEM_X); assert(m.favorites[25]);
    tap(GRCEM_B); assert(m.mode == GRCEM_CANVAS);
    tap(GRCEM_R | GRCEM_A); assert(m.catalog_index == 25);
    tap(GRCEM_A); assert(m.mode == GRCEM_DRAFT);
    assert(m.draft.source_index == 1025); assert(near(m.draft.traction, 1));
    assert(!m.dirty); assert(m.stage.count == 3);
    step(GRCEM_X, .7f, .7f, 0, 0); neutral();
    assert(m.draft.scale_x > 1 && m.draft.scale_y > 1);
    tap(GRCEM_L | GRCEM_RIGHT); assert(near(m.draft.x, .25f));
    property_toggle(GRCEM_DROP_THROUGH); assert(m.draft.surface_values & GRCEM_DROP_THROUGH);
    assert(m.draft.surface_overrides == GRCEM_DROP_THROUGH);
    step(GRCEM_A, 0, 0, 0, 0);
    assert(!(result.events & GRCEM_EVENT_ADD) && m.stage.count == 3);
    neutral();
    assert(result.events & GRCEM_EVENT_ADD); assert(result.created_count == 1);
    assert(m.stage.count == 4 && m.stage.primary == 3 && m.mode == GRCEM_CANVAS);
    assert(m.stage.items[3].source_index == 1025); assert(m.history_pos == 1);
    assert(m.recent_count == 1 && m.recent[0] == 25);
    neutral(); tap(GRCEM_L | GRCEM_B); assert(m.stage.count == 3);
    tap(GRCEM_R | GRCEM_B); assert(m.stage.count == 4);
}
static void catalog_common_and_favorites(void)
{
    int indices[8], n;
    setup();
    catalog[0].category = catalog[1].category = catalog[2].category = 4;
    catalog[0].family_key = catalog[1].family_key = 101;
    catalog[2].common = 0;
    catalog[3].category = 3; catalog[3].item.flags |= GRCEM_IS_BASE;
    assert(grCustomEditModelSetCatalog(&m, catalog, 4) == GRCEM_OK);
    assert(m.catalog_category == 4 && !m.catalog_all);
    n = grCustomEditModelCatalogIndices(&m, indices, 8);
    assert(n == 1 && indices[0] == 0); /* One curated family representative. */
    tap(GRCEM_R | GRCEM_A); tap(GRCEM_Y);
    assert(m.mode == GRCEM_CATALOG && m.catalog_all && m.catalog_index == 0);
    n = grCustomEditModelCatalogIndices(&m, indices, 8);
    assert(n == 3 && indices[2] == 2);
    tap(GRCEM_RIGHT); tap(GRCEM_RIGHT);
    step(GRCEM_X, 0, 0, 0, 0);
    assert(result.events & GRCEM_EVENT_FAVORITES); neutral();
    assert(m.favorites[2] && !m.dirty && m.history_pos == 0);
    tap(GRCEM_Y); n = grCustomEditModelCatalogIndices(&m, indices, 8);
    assert(!m.catalog_all && n == 2 && indices[0] == 0 && indices[1] == 2);
    tap(GRCEM_L); assert(m.catalog_category == 3);
    n = grCustomEditModelCatalogIndices(&m, indices, 8); assert(n == 1 && indices[0] == 3);
    tap(GRCEM_L); assert(m.catalog_category == 2);
    n = grCustomEditModelCatalogIndices(&m, indices, 8); assert(n == 1 && indices[0] == 2);
    tap(GRCEM_X); assert(!grCustomEditModelCatalogIndices(&m, indices, 8));
    assert(m.catalog_index == 0 && !m.favorites[2]);
}
static void catalog_favorite_identity(void)
{
    unsigned int keys[4] = {9001U, 2U, 2U, 4U}, out[4];
    GrCustomEditModelCatalogEntry swap;
    setup();
    assert(grCustomEditModelLoadFavorites(&m, keys, 4) == GRCEM_OK);
    assert(m.favorites[1] && m.favorites[3] && !m.favorites[0]);
    assert(grCustomEditModelFavoriteKeys(&m, NULL, 0) == 3);
    out[1] = 77;
    assert(grCustomEditModelFavoriteKeys(&m, out, 1) == 3);
    assert(out[0] == 9001U && out[1] == 77); /* Unknown keys and output bounds. */
    swap = catalog[0]; catalog[0] = catalog[1]; catalog[1] = swap;
    assert(grCustomEditModelSetCatalog(&m, catalog, 2) == GRCEM_OK);
    assert(m.favorites[0] && !m.favorites[1]);
    assert(grCustomEditModelFavoriteKeys(&m, out, 4) == 3);
    assert(out[0] == 9001U && out[1] == 2U && out[2] == 4U);
    m.catalog_category = 0; tap(GRCEM_R | GRCEM_A); tap(GRCEM_X);
    assert(grCustomEditModelFavoriteKeys(&m, out, 4) == 2);
    assert(out[0] == 9001U && out[1] == 4U); /* Remove only selected identity. */
    assert(!m.dirty && m.history_pos == 0);
    checkpoint = m; keys[0] = 0;
    assert(grCustomEditModelLoadFavorites(&m, keys, 1) == GRCEM_BAD_ARGUMENT);
    assert(!memcmp(&m,&checkpoint,sizeof(m)));
}
static void catalog_favorite_capacity(void)
{
    unsigned int keys[GRCEM_MAX_CATALOG];
    int i;
    setup();
    for (i = 0; i < GRCEM_MAX_CATALOG; i++) keys[i] = 1000U + i;
    assert(grCustomEditModelLoadFavorites(&m, keys, GRCEM_MAX_CATALOG) == GRCEM_OK);
    tap(GRCEM_R | GRCEM_A); checkpoint = m;
    result = send(&m, GRCEM_X, 0, 0, 0, 0, .01f);
    assert(result.error == GRCEM_CAPACITY && !(result.events & GRCEM_EVENT_FAVORITES));
    assert(!m.favorites[0] && m.favorite_count == GRCEM_MAX_CATALOG);
    assert(!memcmp(m.favorite_keys,checkpoint.favorite_keys,sizeof(m.favorite_keys)));
    checkpoint = m;
    assert(grCustomEditModelLoadFavorites(&m, keys, GRCEM_MAX_CATALOG+1) == GRCEM_BAD_ARGUMENT);
    assert(!memcmp(&m,&checkpoint,sizeof(m)));
}
static void help_reset_request(void)
{
    int mode;
    for (mode = GRCEM_CANVAS; mode <= GRCEM_SPAWNS; mode++) {
        setup(); m.mode = (GrCustomEditModelMode) mode;
        tap(GRCEM_Z); assert(m.help_open);
        checkpoint = m;
        step(GRCEM_START, 0, 0, 0, 0);
        assert((result.events & GRCEM_EVENT_RESET_STAGE) && !m.help_open);
        assert(!(result.events & (GRCEM_EVENT_SAVE_PLAY | GRCEM_EVENT_CHANGED)));
        assert(!memcmp(&m.stage,&checkpoint.stage,sizeof(m.stage)));
        assert(m.history_pos == checkpoint.history_pos);
        step(GRCEM_START, 0, 0, 0, 0);
        assert(!(result.events & GRCEM_EVENT_RESET_STAGE)); /* One request per press. */
    }
}
static void help_gestures(void)
{
    int mode, i;
    for (mode=GRCEM_CANVAS;mode<=GRCEM_SHAPE;mode++) {
        setup();select_one(1);
        if(mode==GRCEM_ROUTE) {
            m.stage.items[1].motion_kind=1;m.stage.items[1].motion.type=1;
            m.stage.items[1].motion.count=2;m.stage.items[1].motion.period=240;
            m.history[0]=m.stage;grCustomEditModelMarkSaved(&m);
        }
        m.mode=(GrCustomEditModelMode)mode; checkpoint=m;
        step(GRCEM_Z,0,0,0,0); assert(m.help_open);
        neutral(); assert(m.help_open); /* Short release latches. */
        step(GRCEM_A,1,1,1,1); assert(m.help_open);
        assert(!memcmp(&m.stage,&checkpoint.stage,sizeof(m.stage)));
        neutral(); tap(GRCEM_Z); assert(!m.help_open);
        assert(m.mode==(GrCustomEditModelMode)mode);
        result=send(&m,GRCEM_Z,0,0,0,0,.30f); assert(m.help_open);
        neutral(); assert(!m.help_open); /* Threshold is inclusive. */
        tap(GRCEM_Z); assert(m.help_open);
        for(i=0;i<60;i++) step(GRCEM_Z,0,0,0,0);
        neutral(); assert(!m.help_open); /* Long release also clears an old latch. */
        tap(GRCEM_Z); step(GRCEM_B,0,0,0,0);
        assert(!m.help_open && m.b_consumed);
        step(GRCEM_L|GRCEM_B,0,0,0,0); neutral();
        assert(m.mode==(GrCustomEditModelMode)mode);
        assert(!memcmp(&m.stage,&checkpoint.stage,sizeof(m.stage)));
        assert(!m.dirty && m.history_pos==0);
        tap(GRCEM_Z); grCustomEditModelFinish(&m,&result);
        neutral(); assert(!m.help_open && !grCustomHelpVisible(&m.help));
        step(GRCEM_Z,0,0,0,0);grCustomEditModelFinish(&m,&result);
        step(GRCEM_Z,0,0,0,0);neutral();assert(!m.help_open);
    }
}
static void help_modifier_ownership(void)
{
    unsigned int flags;
    int i;
    setup();select_one(1);flags=m.stage.items[1].surface_values;
    m.stage.items[1].rotation=15;m.saved=m.history[0]=m.stage;
    step(GRCEM_Z,0,0,0,0);assert(m.help_open);
    step(GRCEM_Z|GRCEM_L,0,0,0,0);
    assert(!m.help_open && m.snap_enabled);
    assert(m.stage.items[1].surface_values==flags && near(m.stage.items[1].rotation,0));
    for(i=0;i<30;i++)step(GRCEM_Z|GRCEM_L,0,0,0,0);
    step(GRCEM_Z,0,0,0,0);neutral();
    assert(!m.help_open && m.history_pos==1);
    tap(GRCEM_Z);assert(m.help_open);
    tap(GRCEM_X);assert(m.help_open && !m.snap_enabled);
    assert(m.stage.items[1].surface_values==flags);
    tap(GRCEM_B);assert(!m.help_open && m.history_pos==1);
    body();step(GRCEM_A,1,0,0,0);
    step(GRCEM_A|GRCEM_Z,0,0,0,0);
    assert(!m.help_open && m.hold==GRCEM_HOLD_BODY && m.gesture_active);
    step(GRCEM_A,0,0,0,0);assert(m.hold==GRCEM_HOLD_BODY);
    neutral();assert(m.hold==GRCEM_HOLD_NONE && !m.help_open);
    step(GRCEM_Z,0,0,0,0);step(GRCEM_Z|GRCEM_START,0,0,0,0);
    assert((result.events&GRCEM_EVENT_RESET_STAGE) && !m.help_open);
    step(GRCEM_Z,0,0,0,0);neutral();assert(!m.help_open);
}
static void catalog_help(void)
{
    int i;
    setup(); tap(GRCEM_R | GRCEM_A);
    step(GRCEM_DOWN, 0, 0, 0, 0); assert(m.catalog_index == 6);
    step(GRCEM_DOWN | GRCEM_Z, 0, 0, 0, 0);
    assert(!m.help_open); assert(m.catalog_index == 0);
    neutral(); tap(GRCEM_Z); assert(m.help_open);
    for (i = 0; i < 10; ++i) step(GRCEM_A | GRCEM_X | GRCEM_Y, 1, 1, 1, 1);
    assert(m.help_open && m.stage.count == 3 && m.mode == GRCEM_CATALOG);
    tap(GRCEM_B); assert(!m.help_open && m.mode == GRCEM_CATALOG);
    tap(GRCEM_Z); assert(m.help_open);
    tap(GRCEM_Z); assert(!m.help_open && m.catalog_index == 0);
    tap(GRCEM_R); assert(m.catalog_category == 1);
    result = send(&m, GRCEM_A, 0, 0, 0, 0, .01f);
    assert(result.error == GRCEM_UNSUPPORTED);
}
static void bounds_history(void)
{
    int i;
    float width, height;
    setup(); tap(GRCEM_L | GRCEM_A); assert(m.mode == GRCEM_BOUNDS);
    width = m.stage.blast.right - m.stage.blast.left;
    height = m.stage.blast.top - m.stage.blast.bottom;
    for (i = 0; i < 30; ++i) step(0, .7f, .3f, .8f, .4f);
    assert(m.stage.blast.right - m.stage.blast.left > width);
    assert(near(m.stage.blast.top - m.stage.blast.bottom, height));
    neutral(); assert(m.history_pos == 1);
    tap(GRCEM_L | GRCEM_B); assert(m.mode == GRCEM_BOUNDS);
    assert(near(m.stage.blast.left, blast.left));
    tap(GRCEM_R | GRCEM_B); assert(m.stage.blast.right - m.stage.blast.left > width);
    tap(GRCEM_X); assert(near(m.stage.blast.left, blast.left));
    tap(GRCEM_A); assert(m.mode == GRCEM_CANVAS);
}
static void save_cancel_disconnect(void)
{
    setup(); select_one(1); body(); step(GRCEM_A | GRCEM_RIGHT, 0, 0, 0, 0);
    grCustomEditModelCancel(&m, &result);
    assert(near(m.stage.items[1].x, -20)); assert(!m.dirty); assert(!m.history_pos);
    body(); step(GRCEM_A | GRCEM_RIGHT, 0, 0, 0, 0);
    grCustomEditModelFinish(&m, &result);
    assert(m.history_pos == 1); assert(m.hold == GRCEM_HOLD_NONE); assert(m.previous_held == 0);
    step(GRCEM_START, 0, 0, 0, 0); assert(result.events & GRCEM_EVENT_SAVE_PLAY);
    assert(m.dirty);
    grCustomEditModelMarkSaved(&m); assert(!m.dirty);
    neutral(); tap(GRCEM_L | GRCEM_B); assert(m.dirty);
    tap(GRCEM_R | GRCEM_B); assert(!m.dirty);
}
static void history_chord_orders(void)
{
    setup(); select_one(1); body(); step(GRCEM_A | GRCEM_RIGHT, 0, 0, 0, 0); neutral();
    step(GRCEM_B, 0, 0, 0, 0); assert(m.stage.primary == 1);
    step(GRCEM_B | GRCEM_L, 0, 0, 0, 0); assert(near(m.stage.items[1].x, -20));
    step(GRCEM_B | GRCEM_L, 0, 0, 0, 0); assert(result.error == GRCEM_OK);
    neutral(); assert(m.stage.primary == 1);
    step(GRCEM_B, 0, 0, 0, 0);
    step(GRCEM_B | GRCEM_R, 0, 0, 0, 0); assert(near(m.stage.items[1].x, -19));
    neutral(); assert(m.stage.primary == 1);
    step(GRCEM_B, 0, 0, 0, 0); step(GRCEM_Z | GRCEM_B, 0, 0, 0, 0);
    assert(m.stage.items[1].surface_values & GRCEM_TECHABLE);
    neutral();assert(m.stage.primary==1);
}
static void input_validation(void)
{
    GrCustomEditModelInput in;
    GrCustomEditModelConfig config;
    int i;
    setup(); checkpoint = m;
    memset(&in, 0, sizeof(in)); in.units_per_pixel = 0;
    grCustomEditModelStep(&m, &in, &result); assert(result.error == GRCEM_BAD_ARGUMENT);
    assert(!memcmp(&m, &checkpoint, sizeof(m)));
    in.units_per_pixel = 1; in.stick_x = 2;
    grCustomEditModelStep(&m, &in, &result); assert(result.error == GRCEM_BAD_ARGUMENT);
    assert(!memcmp(&m, &checkpoint, sizeof(m)));
    grCustomEditModelDefaultConfig(&config); config.clone_limit = GRCEM_MAX_CLONES + 1;
    assert(grCustomEditModelInit(&m, &config, items, 3, &blast) == GRCEM_BAD_ARGUMENT);
    assert(!memcmp(&m, &checkpoint, sizeof(m)));
    for (i = 3; i <= GRCEM_MAX_COMPONENTS; ++i) items[i] = item(i, i, i);
    assert(grCustomEditModelInit(&m, NULL, items, GRCEM_MAX_COMPONENTS + 1, &blast) == GRCEM_CAPACITY);
    assert(!memcmp(&m, &checkpoint, sizeof(m)));
    items[1].owner_base = 999;
    assert(grCustomEditModelInit(&m, NULL, items, 3, &blast) == GRCEM_NO_OWNER);
}
static void random_invariants(void)
{
    unsigned long seed = 12345;
    unsigned int keys;
    int i, j, selected, original;
    float sx, sy, cx, cy;
    setup();
    for (i = 0; i < 3000; ++i) {
        seed = seed * 1664525UL + 1013904223UL;
        keys = (unsigned int) ((seed >> 8) & 0x1f7fU);
        sx = (float) ((int) ((seed >> 3) % 3) - 1);
        sy = (float) ((int) ((seed >> 5) % 3) - 1);
        cx = (float) ((int) ((seed >> 7) % 3) - 1);
        cy = (float) ((int) ((seed >> 9) % 3) - 1);
        send(&m, keys, sx, sy, cx, cy, .016f);
        selected = original = 0;
        assert(m.stage.count <= 80);
        assert(m.history_pos >= 0 && m.history_pos < m.history_count);
        assert(m.history_count <= GRCEM_HISTORY + 1);
        assert(m.stage.blast.right > m.stage.blast.left);
        assert(m.stage.blast.top > m.stage.blast.bottom);
        for (j = 0; j < m.stage.count; ++j) {
            if (!(m.stage.items[j].flags & GRCEM_CLONE)) ++original;
            if (m.stage.selected[j]) {
                ++selected;
                assert(!(m.stage.items[j].flags & (GRCEM_DELETED | GRCEM_HIDDEN)));
            }
            assert(fabs(m.stage.items[j].scale_x) >= .199f);
            assert(fabs(m.stage.items[j].scale_y) >= .199f);
            assert(fabs(m.stage.items[j].scale_x) <= 4.001f);
            assert(fabs(m.stage.items[j].scale_y) <= 4.001f);
            assert(m.stage.items[j].x == m.stage.items[j].x);
        }
        assert(original <= GRCEM_MAX_COMPONENTS);
        assert(m.stage.count - original <= GRCEM_MAX_CLONES);
        if (selected) assert(m.stage.primary >= 0 && m.stage.selected[m.stage.primary]);
        else assert(m.stage.primary == -1);
    }
}
static void single_resize_limits(void)
{
    float pin_x, pin_y;
    int i;
    setup(); select_one(1); corner(1);
    pin_x = m.pin.x; pin_y = m.pin.y;
    for (i = 0; i < 50; ++i) step(GRCEM_A, 1, 0, 0, 0);
    assert(near(m.stage.items[1].scale_x, 4));
    assert(near(m.stage.items[1].scale_y, 1));
    step(GRCEM_A, 0, 0, 0, 0);
    for (i = 0; i < 10; ++i) step(GRCEM_A | GRCEM_DOWN, 0, 0, 0, 0);
    assert(m.stage.items[1].scale_y < 1);
    assert(near(m.stage.items[1].scale_x, 4));
    assert(near(m.pin.x, pin_x) && near(m.pin.y, pin_y)); check_pin();
}
static void target_geometry_contract(void)
{
    setup(); checkpoint = m;
    items[1].min_y = items[1].max_y = 0;
    assert(grCustomEditModelInit(&m, NULL, items, 3, &blast) == GRCEM_BAD_ITEM);
    assert(!memcmp(&m, &checkpoint, sizeof(m)));
    items[1].min_y = -.125f; items[1].max_y = .125f;
    assert(grCustomEditModelInit(&m, NULL, items, 3, &blast) == GRCEM_OK);
    select_one(1); corner(1);
    step(GRCEM_A | GRCEM_UP | GRCEM_L, 0, 0, 0, 0);
    assert(near(m.stage.items[1].scale_y, 2)); check_pin();
    assert(near(m.stage.items[1].scale_x, 1));
}
static void draft_chord_orders(void)
{
    setup(); tap(GRCEM_R | GRCEM_A); tap(GRCEM_A);
    step(GRCEM_RIGHT, 0, 0, 0, 0); assert(near(m.draft.x, 1));
    step(GRCEM_RIGHT | GRCEM_R, 0, 0, 0, 0); assert(near(m.draft.x, 5));
    neutral(); step(GRCEM_DOWN, 0, 0, 0, 0); assert(near(m.draft.y, -1));
    step(GRCEM_DOWN | GRCEM_Z, 0, 0, 0, 0);
    assert(!m.help_open && near(m.draft.y, 0));
    neutral(); tap(GRCEM_Z); assert(m.help_open);
    tap(GRCEM_B); step(0, 0, 0, -.8f, 0);
    step(GRCEM_L, 0, 0, -.8f, 0); assert(near(m.draft.rotation, -1));
    neutral(); tap(GRCEM_Z | GRCEM_L); assert(near(m.draft.rotation, 0));
    assert(m.history_pos == 0 && !m.dirty && m.stage.count == 3);
    tap(GRCEM_B); assert(m.mode == GRCEM_CATALOG);
}
static void draft_properties_other_first(void)
{
    int order, i;
    for (order = 0; order < 3; ++order) {
        setup(); tap(GRCEM_R | GRCEM_A); tap(GRCEM_A);
        for (i = 0; i < 30; ++i) step(GRCEM_A, 0, 0, 0, 0);
        assert(m.mode == GRCEM_DRAFT && m.stage.count == 3);
        assert(!m.dirty && !m.history_pos);
        step(GRCEM_A | GRCEM_Z, 0, 0, 0, 0);
        assert(m.mode == GRCEM_PROPERTIES && m.property_return_mode == GRCEM_DRAFT);
        step(order == 0 ? GRCEM_A : order == 1 ? GRCEM_Z : 0, 0, 0, 0, 0);
        neutral();
        assert(!m.help_open && m.stage.count == 3 && !m.history_pos);
        tap(GRCEM_B); assert(m.mode == GRCEM_DRAFT);
        step(GRCEM_A, 0, 0, 0, 0); assert(m.stage.count == 3);
        neutral(); assert(m.stage.count == 4 && m.history_pos == 1);
        assert(result.events & GRCEM_EVENT_ADD);
        neutral(); assert(m.stage.count == 4 && m.history_pos == 1);
    }
    /* Leaving a mode or finishing input cancels an uncommitted bare press. */
    setup(); tap(GRCEM_R | GRCEM_A); tap(GRCEM_A);
    step(GRCEM_A, 0, 0, 0, 0); step(GRCEM_A | GRCEM_B, 0, 0, 0, 0);
    neutral(); assert(m.mode == GRCEM_CATALOG && m.stage.count == 3);
    tap(GRCEM_A); step(GRCEM_A, 0, 0, 0, 0);
    grCustomEditModelFinish(&m, &result); neutral();
    assert(m.mode == GRCEM_DRAFT && m.stage.count == 3 && !m.history_pos);
}
static void independent_history_branch(void)
{
    int first_id;
    setup(); select_one(1); tap(GRCEM_X); first_id = m.stage.items[3].id;
    tap(GRCEM_L | GRCEM_B); assert(m.stage.count == 3);
    tap(GRCEM_X); assert(m.stage.items[3].id > first_id);
    result = send(&m, GRCEM_R | GRCEM_B, 0, 0, 0, 0, .01f);
    assert(result.error == GRCEM_EMPTY_HISTORY);
    neutral(); select_one(1); m.cursor.x = -20; m.cursor.y = 10;
    tap(GRCEM_A); assert(m.history_pos == 1);
    tap(GRCEM_L | GRCEM_B); assert(m.stage.count == 3);
}
static void bounds_minimum(void)
{
    int i;
    setup(); tap(GRCEM_L | GRCEM_A);
    for (i = 0; i < 400; ++i) step(GRCEM_R, 0, 0, -1, 0);
    assert(near(m.stage.blast.right - m.stage.blast.left, m.config.min_blast_width));
    neutral();
    for (i = 0; i < 400; ++i) step(GRCEM_R, 0, 0, 0, -1);
    assert(near(m.stage.blast.top - m.stage.blast.bottom, m.config.min_blast_height));
    tap(GRCEM_Z); assert(m.help_open);
    tap(GRCEM_Z); assert(!m.help_open && m.mode == GRCEM_BOUNDS);
}
static void surface_history_boundaries(void)
{
    setup(); select_one(1);
    property_toggle(GRCEM_TECHABLE); assert(m.history_pos == 1 && !m.gesture_active);
    property_toggle(GRCEM_LEFT_LEDGE); assert(m.history_pos == 2);
    tap(GRCEM_L | GRCEM_B);
    assert(m.stage.items[1].surface_values & GRCEM_LEFT_LEDGE);
    assert(!(m.stage.items[1].surface_values & GRCEM_TECHABLE));
    tap(GRCEM_L | GRCEM_B);
    assert(m.stage.items[1].surface_values & GRCEM_TECHABLE);
}
static void marquee_ignores_rotation(void)
{
    int i;
    setup(); m.cursor.x = -40; m.cursor.y = 0;
    step(GRCEM_A, 0, 0, 0, 0);
    for (i = 0; i < 35; ++i) step(GRCEM_A, 1, .5f, 1, 1);
    assert(m.stage.selected[1] && m.stage.selected[2]);
    assert(m.stage.items[1].rotation == 0 && m.stage.items[2].rotation == 0);
    assert(!m.dirty && m.history_pos == 0);
    neutral(); assert(m.stage.primary >= 0);
}
static void cursor_step(float units, unsigned int held)
{
    GrCustomEditModelInput input;
    memset(&input, 0, sizeof(input));
    input.units_per_pixel = units; input.held = held;
    input.dt = 1.0f / 60.0f;
    grCustomEditModelStep(&m, &input, &result);
    assert(result.error == GRCEM_OK);
}
static void selection_edge_tolerance(void)
{
    int i;
    float units[3] = { .125f, .25f, 1.5f };
    for (i = 0; i < 3; ++i) {
        setup(); m.stage.items[2].x = 100;
        grCustomEditModelMarkSaved(&m);
        m.cursor.x = -10 + 10 * units[i]; m.cursor.y = 10;
        assert(grCustomEditModelHitTest(&m, m.cursor.x, m.cursor.y) == GRCEM_NONE);
        cursor_step(units[i], 0); assert(m.hovered == 1);
        cursor_step(units[i], GRCEM_A);
        assert(m.hold == GRCEM_HOLD_BODY && m.stage.primary == 1);
        assert(near(m.cursor.x, -10 + 10 * units[i]));
        assert(near(m.stage.items[1].x, -20));
        assert(!m.dirty && m.history_pos == 0);
        setup(); m.stage.items[2].x = 100;
        m.cursor.x = -10 + 12 * units[i]; m.cursor.y = 10;
        cursor_step(units[i], 0); assert(m.hovered == GRCEM_NONE);
        cursor_step(units[i], GRCEM_A);
        assert(m.hold == GRCEM_HOLD_MARQUEE && m.stage.primary == GRCEM_NONE);
    }
    /* Rounded corner distance, not an expanded axis-aligned box. */
    setup(); m.cursor.x = -7.5f; m.cursor.y = 17.5f;
    neutral(); assert(m.hovered == GRCEM_NONE);
    m.cursor.x = -8.25f; m.cursor.y = 16.75f;
    neutral(); assert(m.hovered == 1);
}
static void selection_rotated_tolerance(void)
{
    float diagonal = .707106781f;
    setup();
    m.stage.items[1].rotation = 45;
    m.stage.items[1].scale_x = -2; m.stage.items[1].scale_y = .5f;
    m.stage.items[1].min_x = -6;
    /* Mirrored local left edge is +12 world units along the rotated X axis. */
    m.cursor.x = -20 + 14.5f * diagonal;
    m.cursor.y = 10 + 14.5f * diagonal;
    assert(grCustomEditModelHitTest(&m, m.cursor.x, m.cursor.y) == GRCEM_NONE);
    neutral(); assert(m.hovered == 1);
    step(GRCEM_A, 0, 0, 0, 0);
    assert(m.hold == GRCEM_HOLD_BODY && m.stage.primary == 1);
    neutral(); tap(GRCEM_B);
    m.cursor.x = -20 + 15 * diagonal; m.cursor.y = 10 + 15 * diagonal;
    neutral(); assert(m.hovered == GRCEM_NONE);
    step(GRCEM_A, 0, 0, 0, 0);
    assert(m.hold == GRCEM_HOLD_MARQUEE);
}
static void selection_crowded_tolerance(void)
{
    setup(); m.stage.items[2].x = 3; m.stage.items[2].y = 10;
    m.cursor.x = -8.5f; m.cursor.y = 10;
    neutral(); assert(m.hovered == GRCEM_NONE);
    step(GRCEM_A, 0, 0, 0, 0);
    assert(m.hold == GRCEM_HOLD_MARQUEE && m.stage.primary == GRCEM_NONE);
    neutral(); m.cursor.x = -9.25f;
    neutral(); assert(m.hovered == 1);
    step(GRCEM_A, 0, 0, 0, 0);
    assert(m.hold == GRCEM_HOLD_BODY && m.stage.primary == 1);
    /* A nearby runner-up still creates ambiguity just outside the radius. */
    setup(); m.stage.items[2].x = 6; m.stage.items[2].y = 10;
    m.cursor.x = -7.25f; m.cursor.y = 10;
    neutral(); assert(m.hovered == GRCEM_NONE);
    m.stage.items[2].flags |= GRCEM_HIDDEN;
    neutral(); assert(m.hovered == 1);
    m.stage.items[2].flags &= ~GRCEM_HIDDEN;
    m.stage.items[2].flags |= GRCEM_DELETED;
    neutral(); assert(m.hovered == 1);
    /* Exact hits retain their existing topmost ordering even in a crowd. */
    setup(); m.stage.items[2].x = 0; m.stage.items[2].y = 10;
    m.cursor.x = -10.25f; m.cursor.y = 10;
    neutral(); assert(m.hovered == 1);
    step(GRCEM_A, 0, 0, 0, 0);
    assert(m.hold == GRCEM_HOLD_BODY && m.stage.primary == 1);
    setup(); m.stage.items[2].x = -20; m.stage.items[2].y = 10;
    m.cursor.x = -20; m.cursor.y = 10;
    neutral(); assert(m.hovered == 2);
    step(GRCEM_A, 0, 0, 0, 0);
    assert(m.hold == GRCEM_HOLD_BODY && m.stage.primary == 2);
}
static void selection_empty_marquee(void)
{
    setup(); m.cursor.x = -34; m.cursor.y = 0;
    neutral(); assert(m.hovered == GRCEM_NONE);
    step(GRCEM_A, 0, 0, 0, 0);
    assert(m.hold == GRCEM_HOLD_MARQUEE);
    m.cursor.x = -8; m.cursor.y = 20;
    step(GRCEM_A, 0, 0, 0, 0);
    assert(m.stage.selected[1] && !m.stage.selected[0] && !m.stage.selected[2]);
    assert(m.hold == GRCEM_HOLD_MARQUEE);
    neutral(); assert(m.stage.primary == 1);
    assert(!m.dirty && m.history_pos == 0);
}
static void near_deadzone_drag_release_save(void)
{
    GrCustomEditModelInput input;
    int i;
    setup();
    /* This regression isolates the free-motion curve at the deadzone. The
     * separate snapping fixture verifies deliberate center-magnet capture. */
    m.snap_enabled = 0;
    m.stage.items[1].x = 0; m.stage.items[1].y = 67;
    m.stage.items[1].rotation = -1.5102955102920532f;
    grCustomEditModelMarkSaved(&m);
    select_one(1); body();
    memset(&input, 0, sizeof(input));
    /* Exact valid input recovered from the frozen guest's model call. */
    input.held = GRCEM_A;
    input.stick_x = -.15f; input.stick_y = -.10f;
    input.cstick_x = .0125f;
    input.dt = 1.0f / 60.0f;
    input.units_per_pixel = .2991551160812378f;
    for (i = 0; i < 12; ++i) {
        grCustomEditModelStep(&m, &input, &result);
        assert(result.error == GRCEM_OK);
        assert(m.hold == GRCEM_HOLD_BODY);
        assert(m.velocity.x == m.velocity.x && m.velocity.y == m.velocity.y);
    }
    assert(m.stage.items[1].x < 0);
    neutral(); assert(m.hold == GRCEM_HOLD_NONE);
    assert(m.history_pos == 1);
    tap(GRCEM_B); assert(m.stage.primary == GRCEM_NONE);
    step(GRCEM_START, 0, 0, 0, 0);
    assert(result.events & GRCEM_EVENT_SAVE_PLAY);
    assert(m.dirty);
}
static void controller_grid_response(void)
{
    int x, y, near_deadzone = 0;
    float sx, sy, magnitude, base, expected_x, expected_y;
    double curve, response, error_x, error_y;
    setup();
    /* Every normalized ADC pair, including the eight (+/-12,+/-8) and
     * (+/-8,+/-12) vectors that triggered retail expf's infinite loop. */
    for (x = -80; x <= 80; ++x) for (y = -80; y <= 80; ++y) {
        sx = x / 80.0f; sy = y / 80.0f;
        magnitude = (float) sqrt(sx * sx + sy * sy);
        curve = 0.0;
        if (magnitude > .18f) {
            base = (magnitude - .18f) / .82f;
            if (base > 1) base = 1;
            curve = pow((double) base, 1.6);
            if (magnitude < .181f) ++near_deadzone;
        }
        response = 1.0 - exp(-(double) (1.0f / 60.0f) / .045f);
        expected_x = magnitude > .18f ?
            (float) (sx / magnitude * curve * 840 * .25 * response) : 0;
        expected_y = magnitude > .18f ?
            (float) (sy / magnitude * curve * 840 * .25 * response) : 0;
        m.cursor.x = m.cursor.y = m.velocity.x = m.velocity.y = 0;
        step(0, sx, sy, 0, 0);
        error_x = fabs(m.velocity.x - expected_x);
        error_y = fabs(m.velocity.y - expected_y);
        assert(error_x <= 1e-7 + 3e-6 * fabs(expected_x));
        assert(error_y <= 1e-7 + 3e-6 * fabs(expected_y));
    }
    assert(near_deadzone >= 8);
}
static void spawn_setup(int initial_count, int respawn_count)
{
    GrCustomEditModelPoint initial[4], returning[4];
    int i;
    setup();
    /* These cases exercise exact navigation/history; the dedicated spawn
     * snapping harness covers magnetic movement and escape behavior. */
    m.snap_enabled=0;
    for (i = 0; i < 4; ++i) {
        initial[i].x = i * 20.0f; initial[i].y = 30 + i;
        returning[i].x = -30 + i * 20.0f; returning[i].y = 100;
    }
    assert(grCustomEditModelSetSpawnPoints(&m, initial, initial_count,
        returning, respawn_count) == GRCEM_OK);
}
static void spawn_initialization_validation(void)
{
    GrCustomEditModelPoint points[4];
    int i;
    spawn_setup(4, 4); checkpoint = m;
    memcpy(points, m.stage.spawns, sizeof(points));
    assert(grCustomEditModelSetSpawnPoints(&m, points, 5, points, 4) == GRCEM_BAD_ARGUMENT);
    assert(grCustomEditModelSetSpawnPoints(&m, points, -1, points, 4) == GRCEM_BAD_ARGUMENT);
    assert(grCustomEditModelSetSpawnPoints(&m, points, 4, points, 5) == GRCEM_BAD_ARGUMENT);
    assert(grCustomEditModelSetSpawnPoints(&m, NULL, 1, points, 4) == GRCEM_BAD_ARGUMENT);
    assert(grCustomEditModelSetSpawnDefaults(&m, points, NULL) == GRCEM_BAD_ARGUMENT);
    for (i = 0; i < 3; ++i) {
        points[3].x = i == 0 ? 4097.0f : i == 1 ? (float) HUGE_VAL : (float) sqrt(-1.0);
        assert(grCustomEditModelSetSpawnPoints(&m, points, 4, NULL, 0) == GRCEM_BAD_ARGUMENT);
        assert(grCustomEditModelSetSpawnDefaults(&m, points, checkpoint.stage.respawns) == GRCEM_BAD_ARGUMENT);
        assert(!memcmp(&m, &checkpoint, sizeof(m)));
    }
    /* Accept aliases of current arrays without erasing their input. */
    assert(grCustomEditModelSetSpawnPoints(&m, m.stage.spawns, 4,
        m.stage.respawns, 4) == GRCEM_OK);
    assert(!memcmp(m.stage.spawns, checkpoint.stage.spawns, sizeof(m.stage.spawns)));
    assert(!memcmp(m.stage.respawns, m.saved.respawns, sizeof(m.stage.respawns)));
    assert(!m.dirty && m.history_pos == 0 && m.history_count == 1);
    tap(GRCEM_L | GRCEM_Y); step(0, .8f, 0, 0, 0); neutral();
    checkpoint = m;
    assert(grCustomEditModelSetSpawnPoints(&m, NULL, 0, NULL, 0) == GRCEM_BAD_ARGUMENT);
    assert(grCustomEditModelSetSpawnDefaults(&m, m.saved.spawns, m.saved.respawns) == GRCEM_BAD_ARGUMENT);
    assert(!memcmp(&m, &checkpoint, sizeof(m)));
}
static void spawn_navigation_and_motion(void)
{
    float moved;
    spawn_setup(4, 2); checkpoint = m;
    tap(GRCEM_L | GRCEM_Y);
    assert(m.mode == GRCEM_SPAWNS && m.spawn_player == 0);
    assert(m.spawn_kind == GRCEM_SPAWN_INITIAL);
    step(0, .8f, .4f, 0, 0);
    assert(result.events & GRCEM_EVENT_CHANGED);
    assert(m.stage.spawns[0].x > 0 && m.stage.spawns[0].y > 30);
    moved = m.stage.spawns[0].x;
    assert(m.hold == GRCEM_HOLD_NONE);
    tap(GRCEM_RIGHT); assert(m.spawn_player == 1 && m.history_pos == 1);
    step(GRCEM_A, -.15f, -.10f, .0125f, 0); neutral();
    assert(m.stage.spawns[1].x < 20);
    assert(m.stage.spawns[0].x == moved);
    tap(GRCEM_LEFT); assert(m.spawn_player == 0);
    tap(GRCEM_LEFT); assert(m.spawn_player == 3);
    tap(GRCEM_Y);
    assert(m.spawn_kind == GRCEM_SPAWN_RESPAWN && m.spawn_player == 0);
    tap(GRCEM_LEFT); assert(m.spawn_player == 1);
    step(0, 0, 1, 1, 1); neutral();
    assert(m.stage.respawns[1].y > 100 && m.stage.respawns[0].y == 100);
    assert(!memcmp(m.stage.items, checkpoint.stage.items, sizeof(m.stage.items)));
    assert(!memcmp(&m.stage.blast, &checkpoint.stage.blast, sizeof(m.stage.blast)));
    tap(GRCEM_B); assert(m.mode == GRCEM_CANVAS && m.dirty);
    tap(GRCEM_L | GRCEM_Y); step(0, 1, 0, 0, 0);
    step(GRCEM_START, 0, 0, 0, 0);
    assert(result.events & GRCEM_EVENT_SAVE_PLAY);
    assert(m.mode == GRCEM_CANVAS && !m.gesture_active && m.dirty);
}
static void spawn_help_and_history_chords(void)
{
    float moved;
    int i;
    spawn_setup(4, 4); select_one(1);
    step(GRCEM_L, 0, 0, 0, 0);
    step(GRCEM_L | GRCEM_Y, 0, 0, 0, 0);
    assert(m.mode == GRCEM_SPAWNS && m.stage.count == 3);
    assert(!(m.stage.items[1].flags & GRCEM_DELETED));
    for (i = 0; i < 10; i++) step(GRCEM_L | GRCEM_Y, 0, 0, 0, 0);
    assert(m.spawn_kind == GRCEM_SPAWN_INITIAL); /* Entry Y cannot also toggle. */
    neutral(); step(0, 1, 0, 0, 0); moved = m.stage.spawns[0].x;
    step(GRCEM_Z, 1, 1, 1, 1);
    assert(m.help_open && !m.gesture_active && m.history_pos == 1);
    assert(m.stage.spawns[0].x == moved && m.stage.spawns[0].y == 30);
    step(GRCEM_L | GRCEM_Y, 1, 1, 1, 1);
    step(GRCEM_X, 1, 1, 1, 1);
    assert(!(result.events & GRCEM_EVENT_SAVE_PLAY));
    assert(m.help_open && m.spawn_kind == GRCEM_SPAWN_INITIAL);
    step(GRCEM_B, 0, 0, 0, 0);
    step(GRCEM_L | GRCEM_B, 0, 0, 0, 0);
    neutral(); /* B used to close help cannot also back out or undo. */
    assert(!m.help_open && m.mode == GRCEM_SPAWNS && m.history_pos == 1);
    step(GRCEM_B, 0, 0, 0, 0);
    step(GRCEM_L | GRCEM_B, 0, 0, 0, 0); neutral();
    assert(m.mode == GRCEM_SPAWNS && m.stage.spawns[0].x == 0);
    step(GRCEM_R, 0, 0, 0, 0);
    step(GRCEM_R | GRCEM_B, 0, 0, 0, 0); neutral();
    assert(m.mode == GRCEM_SPAWNS && m.stage.spawns[0].x == moved);
    tap(GRCEM_B); assert(m.mode == GRCEM_CANVAS);
}
static void spawn_defaults_history_cancel(void)
{
    GrCustomEditModelPoint defaults[4];
    float moved;
    spawn_setup(4, 4);
    memcpy(defaults, m.stage.spawns, sizeof(defaults));
    defaults[0].x = 12; defaults[0].y = 34;
    assert(grCustomEditModelSetSpawnDefaults(&m, defaults, m.stage.respawns) == GRCEM_OK);
    assert(m.saved.spawns[0].x == 0 && m.default_spawns[0].x == 12);
    tap(GRCEM_L | GRCEM_Y); step(0, 1, 0, 0, 0);
    grCustomEditModelCancel(&m, &result);
    assert(m.stage.spawns[0].x == 0 && !m.dirty && m.history_pos == 0);
    assert(m.cursor.x == 0 && m.mode == GRCEM_SPAWNS);
    tap(GRCEM_X); assert(m.stage.spawns[0].x == 12 && m.dirty);
    tap(GRCEM_L | GRCEM_B);
    assert(m.mode == GRCEM_SPAWNS && m.stage.spawns[0].x == 0 && !m.dirty);
    tap(GRCEM_R | GRCEM_B); assert(m.stage.spawns[0].x == 12);
    grCustomEditModelMarkSaved(&m); assert(!m.dirty);
    step(0, 1, 0, 0, 0); moved = m.stage.spawns[0].x;
    assert(moved > 12);
    grCustomEditModelFinish(&m, &result);
    assert(m.dirty && !m.gesture_active);
    grCustomEditModelUndo(&m, 0, &result);
    assert(m.stage.spawns[0].x == 12 && !m.dirty);
    grCustomEditModelUndo(&m, 1, &result);
    assert(m.stage.spawns[0].x == moved && m.dirty);
}
static void spawn_transaction_rollback(void)
{
    spawn_setup(4, 4); tap(GRCEM_L | GRCEM_Y);
    step(0, 1, 0, 0, 0); checkpoint = m;
    grCustomEditModelBeginTransaction(&m, &transaction);
    step(GRCEM_X, 0, 0, 0, 0);
    assert(transaction.count == 2);
    assert(m.stage.spawns[0].x == 0);
    grCustomEditModelRollbackTransaction(&m, &result);
    assert(result.events & GRCEM_EVENT_ROLLBACK);
    assert(!memcmp(&m.stage, &checkpoint.stage, sizeof(m.stage)));
    assert(!memcmp(m.history, checkpoint.history, sizeof(m.history)));
    assert(m.history_pos == checkpoint.history_pos && m.gesture_active);
    assert(m.spawn_kind == checkpoint.spawn_kind && m.spawn_player == checkpoint.spawn_player);
    assert(!memcmp(m.default_spawns, checkpoint.default_spawns, sizeof(m.default_spawns)));
    neutral();
    grCustomEditModelBeginTransaction(&m, &transaction);
    grCustomEditModelUndo(&m, 0, &result);
    assert(m.stage.spawns[0].x == 0);
    grCustomEditModelRollbackTransaction(&m, &result);
    assert(m.stage.spawns[0].x == checkpoint.stage.spawns[0].x && m.history_pos == 1);
}
static void spawn_counts_and_bounds(void)
{
    GrCustomEditModelInput input;
    int initial, respawn, player;
    float fine, normal, fast;
    for (initial = 0; initial <= 4; ++initial) for (respawn = 0; respawn <= 4; ++respawn) {
        spawn_setup(initial, respawn); tap(GRCEM_L | GRCEM_Y);
        assert(m.spawn_player == (initial ? 0 : GRCEM_NONE));
        for (player = 0; player < 6; ++player) tap(GRCEM_RIGHT);
        assert(m.spawn_player == (initial ? 6 % initial : GRCEM_NONE));
        tap(GRCEM_Y);
        assert(respawn ? m.spawn_player >= 0 && m.spawn_player < respawn : m.spawn_player == GRCEM_NONE);
        for (player = 0; player < 6; ++player) tap(GRCEM_LEFT);
        step(0, 1, 1, 0, 0); neutral(); tap(GRCEM_X);
        assert(m.stage.spawn_count == initial && m.stage.respawn_count == respawn);
    }
    spawn_setup(1, 0); tap(GRCEM_L | GRCEM_Y); checkpoint = m;
    step(0, .8f, 0, 0, 0); normal = m.stage.spawns[0].x;
    m = checkpoint; step(GRCEM_L, .8f, 0, 0, 0); fine = m.stage.spawns[0].x;
    m = checkpoint; step(GRCEM_R, .8f, 0, 0, 0); fast = m.stage.spawns[0].x;
    assert(near(normal, fine * 4) && near(fast, normal * 11 / 7));
    memset(&input, 0, sizeof(input));
    input.dt = 1; input.units_per_pixel = 10000;
    input.stick_x = input.stick_y = 1;
    grCustomEditModelStep(&m, &input, &result);
    assert(result.error == GRCEM_OK);
    assert(m.stage.spawns[0].x == m.config.world.right && m.stage.spawns[0].y == m.config.world.top);
    input.stick_x = input.stick_y = -1;
    grCustomEditModelStep(&m, &input, &result);
    assert(m.stage.spawns[0].x == m.config.world.left && m.stage.spawns[0].y == m.config.world.bottom);
}

static void route_setup(int kind)
{
    GrCustomEditMotion* motion;
    setup();
    items[1].motion_kind = kind;
    motion = &items[1].motion;
    motion->type = (unsigned char) kind; motion->count = kind == 2 ? 4 : 2;
    motion->period = kind == 2 ? 600 : 240;
    motion->points[0].x = 7; motion->points[0].y = 9;
    motion->points[1].x = 80; motion->points[1].y = 30;
    if (kind == 2) { motion->points[2].x = 80; motion->points[2].y = -40; motion->points[3].y = -40; }
    assert(grCustomEditModelInit(&m, NULL, items, 3, &blast) == GRCEM_OK);
    select_one(1); tap(GRCEM_Z | GRCEM_R);
    assert(m.mode == GRCEM_ROUTE && m.motion_point == 0);
    assert(near(m.cursor.x, -13) && near(m.cursor.y, 19));
}
static void route_chords_other_first(void)
{
    int order, i, history;
    GrCustomEditMotion before;
    for (order = 0; order < 3; ++order) {
        route_setup(2); tap(GRCEM_Y); before = m.stage.items[1].motion;
        history = m.history_pos;
        for (i = 0; i < 30; ++i) step(GRCEM_X, 0, 0, 0, 0);
        assert(!memcmp(&before, &m.stage.items[1].motion, sizeof(before)));
        assert(m.history_pos == history);
        step(GRCEM_X | GRCEM_Z, 0, 0, 0, 0);
        assert(!m.stage.items[1].motion.type && m.history_pos == history + 1);
        step(order == 0 ? GRCEM_X : order == 1 ? GRCEM_Z : 0, 0, 0, 0, 0);
        neutral(); assert(!m.help_open && !m.stage.items[1].motion.type);
        assert(m.history_pos == history + 1);
        tap(GRCEM_L | GRCEM_B);
        assert(!memcmp(&before, &m.stage.items[1].motion, sizeof(before)));
        step(GRCEM_X, 0, 0, 0, 0); assert(m.stage.items[1].motion.count == 3);
        neutral(); assert(m.stage.items[1].motion.count == 4);
    }
    route_setup(1);
    step(GRCEM_RIGHT, 0, 0, 0, 0); assert(m.motion_point == 0);
    step(GRCEM_RIGHT | GRCEM_Z, 0, 0, 0, 0);
    assert(m.motion_point == 0 && m.stage.items[1].motion.phase == 10);
    step(GRCEM_RIGHT, 0, 0, 0, 0); neutral();
    assert(m.motion_point == 0 && !m.help_open);
    step(GRCEM_RIGHT, 0, 0, 0, 0); assert(m.motion_point == 0);
    neutral(); assert(m.motion_point == 1);
    step(GRCEM_LEFT, 0, 0, 0, 0); assert(m.motion_point == 1);
    step(GRCEM_LEFT | GRCEM_Z, 0, 0, 0, 0);
    step(GRCEM_Z, 0, 0, 0, 0); neutral();
    assert(m.motion_point == 1 && m.stage.items[1].motion.phase == 0);
    /* R and L may precede Z without a competing bare command. */
    step(GRCEM_R, 0, 0, 0, 0); step(GRCEM_R | GRCEM_Z, 0, 0, 0, 0);
    assert(m.mode == GRCEM_CANVAS); neutral();
    step(GRCEM_R, 0, 0, 0, 0); step(GRCEM_R | GRCEM_Z, 0, 0, 0, 0);
    assert(m.mode == GRCEM_ROUTE); neutral();
    tap(GRCEM_B); m.stage.items[1].rotation = 12;
    step(GRCEM_L, 0, 0, 0, 0); assert(near(m.stage.items[1].rotation, 12));
    step(GRCEM_L | GRCEM_Z, 0, 0, 0, 0); neutral();
    assert(near(m.stage.items[1].rotation, 0) && !m.help_open);
}
static void route_points_and_history(void)
{
    float x, y;
    route_setup(1);
    step(GRCEM_A, 1, 1, 0, 0);
    assert(m.hold == GRCEM_HOLD_ROUTE);
    neutral();
    x=m.stage.items[1].motion.points[0].x; y=m.stage.items[1].motion.points[0].y;
    assert(x>7 && y>9 && m.dirty && m.history_pos==1);
    tap(GRCEM_L | GRCEM_B);
    assert(m.mode==GRCEM_ROUTE && near(m.stage.items[1].motion.points[0].x,7));
    tap(GRCEM_R | GRCEM_B);
    assert(near(m.stage.items[1].motion.points[0].x,x));
    tap(GRCEM_RIGHT); assert(m.motion_point==1);
    assert(near(m.cursor.x,60) && near(m.cursor.y,40));
    step(GRCEM_A, -1, -1, 0, 0); neutral();
    assert(m.stage.items[1].motion.points[1].x<80 && m.stage.items[1].motion.points[1].y<30);
    tap(GRCEM_X); tap(GRCEM_Y); assert(m.stage.items[1].motion.count==2);
    tap(GRCEM_Z | GRCEM_RIGHT); assert(m.stage.items[1].motion.phase==10);
    tap(GRCEM_Z | GRCEM_L | GRCEM_LEFT); assert(m.stage.items[1].motion.phase==9);
    tap(GRCEM_Z | GRCEM_R | GRCEM_RIGHT);
    assert(m.mode==GRCEM_ROUTE && m.stage.items[1].motion.phase==69);
    tap(GRCEM_UP); assert(m.stage.items[1].motion.period==250);
    tap(GRCEM_L | GRCEM_DOWN); assert(m.stage.items[1].motion.period==249);
    tap(GRCEM_R | GRCEM_DOWN); assert(m.stage.items[1].motion.period==189);
    step(GRCEM_START,0,0,0,0);
    assert(m.mode==GRCEM_CANVAS && (result.events&GRCEM_EVENT_SAVE_PLAY));
    grCustomEditModelMarkSaved(&m); assert(!m.dirty);
}
static void route_loop_cancel_and_limits(void)
{
    GrCustomEditMotion original;
    route_setup(2); original=m.stage.items[1].motion;
    tap(GRCEM_X); assert(m.stage.items[1].motion.count==4);
    tap(GRCEM_Y); assert(m.stage.items[1].motion.count==3);
    tap(GRCEM_Y); assert(m.stage.items[1].motion.count==2);
    tap(GRCEM_Y); assert(m.stage.items[1].motion.count==2);
    tap(GRCEM_X); assert(m.stage.items[1].motion.count==3 && m.motion_point==1);
    step(GRCEM_A,1,0,0,0);
    step(GRCEM_A | GRCEM_B,0,0,0,0);
    step(GRCEM_A,0,0,0,0);
    assert(m.mode==GRCEM_ROUTE && !m.gesture_active && m.hold==GRCEM_HOLD_NONE);
    neutral();
    grCustomEditModelUndo(&m,0,&result); grCustomEditModelUndo(&m,0,&result); grCustomEditModelUndo(&m,0,&result);
    assert(!memcmp(&original,&m.stage.items[1].motion,sizeof(original)));
    m.stage.items[1].motion.period=2; tap(GRCEM_DOWN); assert(m.stage.items[1].motion.period==2);
    m.stage.items[1].motion.period=65535; tap(GRCEM_R | GRCEM_UP); assert(m.stage.items[1].motion.period==65535);
    tap(GRCEM_B); assert(m.mode==GRCEM_CANVAS);
}
static void route_geometry_independent(void)
{
    GrCustomEditMotion original;
    float x;
    route_setup(2); original=m.stage.items[1].motion;
    tap(GRCEM_Z | GRCEM_R); assert(m.mode==GRCEM_CANVAS);
    x=m.stage.items[1].x;
    body(); step(GRCEM_A,1,0,0,0); neutral();
    assert(m.stage.items[1].x>x);
    assert(!memcmp(&original,&m.stage.items[1].motion,sizeof(original)));
    corner(2); step(GRCEM_A,1,-1,0,0); neutral();
    assert(m.stage.items[1].scale_x!=1 || m.stage.items[1].scale_y!=1);
    assert(!memcmp(&original,&m.stage.items[1].motion,sizeof(original)));
    tap(GRCEM_X); assert(result.error==GRCEM_OK);
    assert(m.stage.count==4 && !memcmp(&original,&m.stage.items[3].motion,sizeof(original)));
    assert(m.stage.items[3].motion_kind==2);
}
static void route_validation_and_rollback(void)
{
    GrCustomEditMotion original;
    route_setup(1); original=m.stage.items[1].motion;
    grCustomEditModelBeginTransaction(&m,&transaction);
    step(GRCEM_A,1,1,0,0); neutral();
    grCustomEditModelRollbackTransaction(&m,&result);
    assert(!memcmp(&original,&m.stage.items[1].motion,sizeof(original)) && !m.dirty);
    items[1].motion.points[0].x=20001;
    assert(grCustomEditModelInit(&other,NULL,items,3,&blast)==GRCEM_BAD_ITEM);
    items[1].motion.points[0].x=20000; items[1].motion.points[1].y=-20000;
    assert(grCustomEditModelInit(&other,NULL,items,3,&blast)==GRCEM_OK);
    items[1].motion.count=3;
    assert(grCustomEditModelInit(&other,NULL,items,3,&blast)==GRCEM_BAD_ITEM);
    items[1].motion.count=2; items[1].motion.period=1;
    assert(grCustomEditModelInit(&other,NULL,items,3,&blast)==GRCEM_BAD_ITEM);
}
static void route_stop_enable_history(void)
{
    GrCustomEditMotion edited, canonical;
    GrCustomEditModelCatalogEntry entry;
    int kind, history;
    for (kind=1; kind<=2; ++kind) {
        route_setup(kind); edited=m.stage.items[1].motion;
        canonical=edited; canonical.period=kind==2?600:240;
        canonical.points[0].x=-50; canonical.points[1].y=75;
        memset(&entry,0,sizeof(entry)); m.catalog=&entry; m.catalog_count=1;
        entry.item.motion_kind=kind;
        entry.item.motion=canonical;
        step(GRCEM_Z|GRCEM_X,0,0,0,0);
        assert(!m.stage.items[1].motion.type && m.mode==GRCEM_ROUTE);
        assert(!m.stage.items[1].motion.count && !m.stage.items[1].motion.period);
        history=m.history_pos;
        step(GRCEM_Z|GRCEM_X,0,0,0,0);
        assert(!m.stage.items[1].motion.type && m.history_pos==history);
        neutral(); tap(GRCEM_Z|GRCEM_RIGHT); tap(GRCEM_UP);
        assert(!m.stage.items[1].motion.type && m.history_pos==history);
        tap(GRCEM_L|GRCEM_B);
        assert(!memcmp(&edited,&m.stage.items[1].motion,sizeof(edited)));
        tap(GRCEM_R|GRCEM_B); assert(!m.stage.items[1].motion.type);
        tap(GRCEM_Z|GRCEM_R); tap(GRCEM_Z|GRCEM_R);
        assert(m.mode==GRCEM_ROUTE && !m.stage.items[1].motion.type);
        assert(m.history_pos==history); /* Viewing stopped motion is not an edit. */
        tap(GRCEM_Z|GRCEM_X);
        assert(!memcmp(&canonical,&m.stage.items[1].motion,sizeof(canonical)));
        assert(m.motion_point==0 && near(m.cursor.x,m.stage.items[1].x-50));
        tap(GRCEM_L|GRCEM_B); assert(!m.stage.items[1].motion.type);
        step(GRCEM_START,0,0,0,0);
        assert(result.events&GRCEM_EVENT_SAVE_PLAY);
    }
}
static void full_visible_capacity(void)
{
    GrCustomEditModelConfig config;
    int i, history;
    setup(); grCustomEditModelDefaultConfig(&config);
    config.visible_limit=GRCEM_MAX_VISIBLE; config.clone_limit=GRCEM_MAX_CLONES;
    assert(grCustomEditModelInit(&m,&config,items,1,&blast)==GRCEM_OK);
    select_one(0);
    for(i=1;i<GRCEM_MAX_VISIBLE;i++) {
        tap(GRCEM_X); assert(result.error==GRCEM_OK);
    }
    assert(GRCEM_MAX_VISIBLE==33 && m.stage.count==GRCEM_MAX_VISIBLE);
    history=m.history_pos;
    result=send(&m,GRCEM_X,0,0,0,0,1.0f/60.0f);
    assert(result.error==GRCEM_CAPACITY && m.history_pos==history);
    neutral(); tap(GRCEM_Y); select_one(0); tap(GRCEM_X);
    assert(result.error==GRCEM_OK && m.stage.count==GRCEM_MAX_VISIBLE);
}
typedef void (*Test)(void);
static int offscreen_snap_line(void* context, int* cursor, GrCustomEditSnapLine* line)
{
    (void)context;
    if ((*cursor)++) return 0;
    line->owner = 1; line->source_kind = GRCECK_FLOOR;
    line->a.x = line->b.x = -10; line->a.y = 5; line->b.y = 15;
    return 1;
}
static void cursor_viewport_snap_edge(void)
{
    GrCustomEditModelBounds bounds = { -25, -11, 0, 20 };
    int i;
    setup(); select_one(1); tap(GRCEM_R | GRCEM_Y);
    m.snap_next = offscreen_snap_line;
    m.cursor.x = -12; m.cursor.y = 10;
    assert(grCustomEditModelSetCursorBounds(&m, &bounds) == GRCEM_OK);
    for (i = 0; i < 120; ++i) step(0, 1, 0, 0, 0);
    assert(m.cursor.x == -11 && !m.snap_offset.x && !m.velocity.x);
    /* A magnet just outside the viewport must not trap an inward reversal. */
    step(0, -1, 0, 0, 0); assert(m.cursor.x < -11);
    assert(!m.dirty && !m.history_pos);
}
static void cursor_viewport_edges(void)
{
    GrCustomEditModelBounds bounds = { -30, 40, -20, 35 };
    int i, x, y;
    setup();
    assert(grCustomEditModelSetCursorBounds(&m, &bounds) == GRCEM_OK);
    for (x = -1; x <= 1; x += 2) for (y = -1; y <= 1; y += 2) {
        for (i = 0; i < 600; ++i) step(0, (float)x, (float)y, 0, 0);
        assert(m.cursor.x == (x < 0 ? bounds.left : bounds.right));
        assert(m.cursor.y == (y < 0 ? bounds.bottom : bounds.top));
        assert(!m.velocity.x && !m.velocity.y && !m.snap_offset.x && !m.snap_offset.y);
        step(0, (float)-x, (float)-y, 0, 0);
        assert(m.cursor.x > bounds.left && m.cursor.x < bounds.right);
        assert(m.cursor.y > bounds.bottom && m.cursor.y < bounds.top);
    }
    check_same_stage(&m.stage, &m.saved);
    assert(!m.dirty && m.history_pos == 0);
    /* Zoom/pan recovery changes navigation only, including stale snap intent. */
    m.cursor.x = 999; m.cursor.y = -999;
    m.velocity.x = 8; m.velocity.y = -8;
    m.snap_offset.x = 100; m.snap_offset.y = -100;
    assert(grCustomEditModelSetCursorBounds(&m, &bounds) == GRCEM_OK);
    assert(m.cursor.x == bounds.right && m.cursor.y == bounds.bottom);
    assert(!m.velocity.x && !m.velocity.y && !m.snap_offset.x && !m.snap_offset.y);
    check_same_stage(&m.stage, &m.saved);
    bounds.left = bounds.right;
    checkpoint = m;
    assert(grCustomEditModelSetCursorBounds(&m, &bounds) == GRCEM_BAD_BOUNDS);
    assert(!memcmp(&m, &checkpoint, sizeof(m)));
    assert(grCustomEditModelSetCursorBounds(&m, NULL) == GRCEM_OK);
    assert(!m.cursor_bounds_enabled && m.config.world.right == 4096);
}
static void cursor_viewport_drags(void)
{
    GrCustomEditModelBounds bounds = { -35, 10, -10, 30 };
    int i;
    setup(); select_one(1); body(); m.snap_enabled = 0;
    assert(grCustomEditModelSetCursorBounds(&m, &bounds) == GRCEM_OK);
    for (i = 0; i < 200; ++i) step(GRCEM_A, 1, 1, 0, 0);
    assert(m.cursor.x == 10 && m.cursor.y == 30);
    assert(m.stage.items[1].x == 10 && m.stage.items[1].y == 30);
    step(GRCEM_A | GRCEM_RIGHT | GRCEM_UP, 0, 0, 0, 0);
    assert(m.cursor.x == 10 && m.cursor.y == 30);
    assert(m.stage.items[1].x == 10 && m.stage.items[1].y == 30);
    step(GRCEM_A, -1, -1, 0, 0);
    assert(m.stage.items[1].x < 10 && m.stage.items[1].y < 30);
    neutral(); assert(m.history_pos == 1);
    tap(GRCEM_L | GRCEM_B); check_same_stage(&m.stage, &m.saved);

    setup(); select_one(1); corner(1);
    bounds.right = -8; bounds.top = 17;
    assert(grCustomEditModelSetCursorBounds(&m, &bounds) == GRCEM_OK);
    for (i = 0; i < 200; ++i) step(GRCEM_A | GRCEM_RIGHT | GRCEM_UP, 0, 0, 0, 0);
    assert(m.cursor.x <= bounds.right && m.cursor.y <= bounds.top);
    other = m;
    for (i = 0; i < 200; ++i) step(GRCEM_A | GRCEM_RIGHT | GRCEM_UP, 0, 0, 0, 0);
    check_same_stage(&m.stage, &other.stage); check_pin();
}
static void cursor_viewport_shape_route(void)
{
    GrCustomEditModelBounds bounds = { -32, -8, 3, 17 };
    const GrCustomEditShape* shaped;
    int i;
    setup(); select_one(1); m.shape_stretch = 1; m.snap_enabled = 0;
    tap(GRCEM_R | GRCEM_Y);
    assert(m.mode == GRCEM_SHAPE);
    m.shape_point = 0; m.cursor.x = -30; m.cursor.y = 5;
    assert(grCustomEditModelSetCursorBounds(&m, &bounds) == GRCEM_OK);
    step(GRCEM_A, 0, 0, 0, 0); assert(m.hold == GRCEM_HOLD_SHAPE);
    for (i = 0; i < 120; ++i) step(GRCEM_A, -1, -1, 0, 0);
    assert(m.cursor.x == -32 && m.cursor.y == 3);
    shaped = grCustomEditModelGetShape(&m, 1);
    assert(shaped && near(shaped->points[0].target_x, -.1f));
    assert(near(shaped->points[0].target_y, -.2f));
    other = m;
    for (i = 0; i < 100; ++i) step(GRCEM_A | GRCEM_LEFT | GRCEM_DOWN, 0, 0, 0, 0);
    check_same_stage(&m.stage, &other.stage);
    neutral(); checkpoint = m;
    bounds.left = -10; bounds.right = 10;
    assert(grCustomEditModelSetCursorBounds(&m, &bounds) == GRCEM_OK);
    neutral(); check_same_stage(&m.stage, &checkpoint.stage);
    assert(m.cursor.x >= bounds.left && m.cursor.x <= bounds.right);

    route_setup(1); m.snap_enabled = 0;
    bounds.left = m.cursor.x - 2; bounds.right = m.cursor.x + 2;
    bounds.bottom = m.cursor.y - 2; bounds.top = m.cursor.y + 2;
    assert(grCustomEditModelSetCursorBounds(&m, &bounds) == GRCEM_OK);
    step(GRCEM_A, 0, 0, 0, 0); assert(m.hold == GRCEM_HOLD_ROUTE);
    for (i = 0; i < 120; ++i) step(GRCEM_A, 1, 1, 0, 0);
    assert(m.cursor.x == bounds.right && m.cursor.y == bounds.top);
    assert(near(m.stage.items[1].x + m.stage.items[1].motion.points[0].x, m.cursor.x));
    assert(near(m.stage.items[1].y + m.stage.items[1].motion.points[0].y, m.cursor.y));
}
static const struct { const char* name; Test run; } tests[] = {
    { "cursor_viewport_snap_edge", cursor_viewport_snap_edge },
    { "cursor_viewport_edges", cursor_viewport_edges },
    { "cursor_viewport_drags", cursor_viewport_drags },
    { "cursor_viewport_shape_route", cursor_viewport_shape_route },
    { "route_chords_other_first", route_chords_other_first },
    { "draft_properties_other_first", draft_properties_other_first },
    { "route_stop_enable_history", route_stop_enable_history },
    { "full_visible_capacity", full_visible_capacity },
    { "route_points_and_history", route_points_and_history },
    { "route_loop_cancel_and_limits", route_loop_cancel_and_limits },
    { "route_geometry_independent", route_geometry_independent },
    { "route_validation_and_rollback", route_validation_and_rollback },

    { "empty_cursor", empty_cursor },
    { "selection_navigation", selection_navigation },
    { "body_history", body_history },
    { "dpad_chords", dpad_chords },
    { "dpad_repeat", dpad_repeat },
    { "rotation_chords", rotation_chords },
    { "frozen_pivot", frozen_pivot },
    { "rotation_preserves_drag", rotation_preserves_drag },
    { "corner_resize", corner_resize },
    { "corner_orbit", corner_orbit },
    { "group_corner", group_corner },
    { "duplicate_mirror", duplicate_mirror },
    { "duplicate_ownership", duplicate_ownership },
    { "capacity_transaction", capacity_transaction },
    { "shared_visible_budget", shared_visible_budget },
    { "compact_transaction_history", compact_transaction_history },
    { "delete_history", delete_history },
    { "replace_deleted_clone", replace_deleted_clone },
    { "properties", properties },
    { "properties_navigation_and_ownership", properties_navigation_and_ownership },
    { "properties_capabilities_and_draft", properties_capabilities_and_draft },
    { "alignment", alignment },
    { "catalog_draft", catalog_draft },
    { "catalog_help", catalog_help },
    { "help_gestures", help_gestures },
    { "help_modifier_ownership", help_modifier_ownership },
    { "catalog_common_and_favorites", catalog_common_and_favorites },
    { "catalog_favorite_identity", catalog_favorite_identity },
    { "catalog_favorite_capacity", catalog_favorite_capacity },
    { "help_reset_request", help_reset_request },
    { "bounds_history", bounds_history },
    { "save_cancel_disconnect", save_cancel_disconnect },
    { "history_chord_orders", history_chord_orders },
    { "input_validation", input_validation },
    { "random_invariants", random_invariants },
    { "single_resize_limits", single_resize_limits },
    { "target_geometry_contract", target_geometry_contract },
    { "draft_chord_orders", draft_chord_orders },
    { "independent_history_branch", independent_history_branch },
    { "bounds_minimum", bounds_minimum },
    { "surface_history_boundaries", surface_history_boundaries },
    { "marquee_ignores_rotation", marquee_ignores_rotation },
    { "selection_edge_tolerance", selection_edge_tolerance },
    { "selection_rotated_tolerance", selection_rotated_tolerance },
    { "selection_crowded_tolerance", selection_crowded_tolerance },
    { "selection_empty_marquee", selection_empty_marquee },
    { "near_deadzone_drag_release_save", near_deadzone_drag_release_save },
    { "controller_grid_response", controller_grid_response },
    { "spawn_initialization_validation", spawn_initialization_validation },
    { "spawn_navigation_and_motion", spawn_navigation_and_motion },
    { "spawn_help_and_history_chords", spawn_help_and_history_chords },
    { "spawn_defaults_history_cancel", spawn_defaults_history_cancel },
    { "spawn_transaction_rollback", spawn_transaction_rollback },
    { "spawn_counts_and_bounds", spawn_counts_and_bounds }
};
int main(int argc, char** argv)
{
    unsigned int i;
    for (i = 0; i < sizeof(tests) / sizeof(tests[0]); ++i)
        if (argc == 1 || strcmp(argv[1], tests[i].name) == 0) {
            tests[i].run(); printf("PASS %s\n", tests[i].name);
            if (argc > 1) return 0;
        }
    return argc == 1 ? 0 : 2;
}
'''

CASES = [
    "route_chords_other_first", "draft_properties_other_first",
    "cursor_viewport_snap_edge",
    "cursor_viewport_edges", "cursor_viewport_drags", "cursor_viewport_shape_route",
    "route_stop_enable_history", "full_visible_capacity",
    "route_points_and_history",
    "route_loop_cancel_and_limits",
    "route_geometry_independent",
    "route_validation_and_rollback",

    "empty_cursor", "selection_navigation", "body_history", "dpad_chords",
    "dpad_repeat", "rotation_chords", "frozen_pivot", "rotation_preserves_drag",
    "corner_resize", "corner_orbit", "group_corner", "duplicate_mirror",
    "duplicate_ownership", "capacity_transaction", "shared_visible_budget", "compact_transaction_history", "delete_history", "replace_deleted_clone", "properties",
    "properties_navigation_and_ownership", "properties_capabilities_and_draft",
    "alignment", "catalog_draft", "catalog_help", "help_gestures", "help_modifier_ownership", "bounds_history",
    "catalog_common_and_favorites", "catalog_favorite_identity", "catalog_favorite_capacity", "help_reset_request",
    "save_cancel_disconnect", "history_chord_orders", "input_validation",
    "random_invariants",
    "single_resize_limits", "target_geometry_contract", "draft_chord_orders",
    "independent_history_branch", "bounds_minimum",
    "surface_history_boundaries", "marquee_ignores_rotation",
    "selection_edge_tolerance", "selection_rotated_tolerance",
    "selection_crowded_tolerance", "selection_empty_marquee",
    "near_deadzone_drag_release_save", "controller_grid_response",
    "spawn_initialization_validation", "spawn_navigation_and_motion",
    "spawn_help_and_history_chords",
    "spawn_defaults_history_cancel", "spawn_transaction_rollback",
    "spawn_counts_and_bounds",
]


@pytest.fixture(
    scope="module",
    params=[False, pytest.param(True, marks=pytest.mark.slow)],
    ids=["c89", "sanitized"],
)
def model_executable(tmp_path_factory: pytest.TempPathFactory, request: pytest.FixtureRequest) -> Path:
    compiler = shutil.which(os.environ.get("CC", "cc"))
    if compiler is None:
        pytest.skip("A host C compiler is required")
    directory = tmp_path_factory.mktemp("in-game-editor-model")
    fixture = directory / "fixture.c"
    fixture.write_text(FIXTURE, encoding="ascii")
    executable = directory / "model-tests"
    flags = ["-std=c89", "-pedantic", "-Wall", "-Wextra", "-Werror", "-O1", "-g"]
    if request.param:
        flags += ["-fsanitize=address,undefined", "-fno-omit-frame-pointer"]
    completed = subprocess.run(
        [compiler, *flags, "-I", str(MODEL), str(fixture),
         str(MODEL / "grcustomeditmodel.c"), str(MODEL / "grcustomeditshape.c"), "-lm", "-o", str(executable)],
        capture_output=True, text=True, check=False, timeout=90,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return executable


@pytest.mark.parametrize("case", CASES)
def test_in_game_editor_model(model_executable: Path, case: str) -> None:
    completed = subprocess.run(
        [str(model_executable), case], capture_output=True, text=True, check=False,
        timeout=30, env={**os.environ, "ASAN_OPTIONS": "detect_leaks=0"},
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert f"PASS {case}" in completed.stdout


def test_cursor_curve_matches_libm_through_subnormal_inputs(tmp_path: Path) -> None:
    compiler = shutil.which(os.environ.get("CC", "cc"))
    if compiler is None:
        pytest.skip("A host C compiler is required")
    fixture = tmp_path / "curve.c"
    # Include the real translation unit to inspect its private curve without
    # exporting a test-only runtime API. The oracle is independent host libm.
    fixture.write_text(r'''
#include "grcustomeditmodel.c"
#include <assert.h>
#include <stdio.h>

static void check(float input)
{
    float actual = cursor_speed_curve(input);
    double expected = pow((double) input, 1.6);
    double error = fabs((double) actual - expected);
    if (!(actual >= 0 && actual <= 1 &&
          error <= 2e-44 + 3e-6 * expected)) {
        fprintf(stderr, "curve(%g)=%g expected %.12g error %.12g\n",
                (double) input, (double) actual, expected, error);
        assert(0);
    }
}
int main(void)
{
    int i, exponent;
    float input, previous = 0, actual;
    static const double factors[] = { 1, 1.000001, 1.5, 1.999999 };
    assert(cursor_speed_curve(0) == 0);
    assert(cursor_speed_curve(1) == 1);
    check(.0003384925948921591f);
    for (i = 0; i <= 10000; ++i) {
        input = i / 10000.0f;
        check(input);
        actual = cursor_speed_curve(input);
        assert(actual >= previous);
        previous = actual;
    }
    /* Test tiny inputs and both sides of binary range boundaries, including
     * subnormal inputs/results; absolute tolerance covers float underflow. */
    for (exponent = -149; exponent <= -1; ++exponent)
        for (i = 0; i < 4; ++i)
            check((float) ldexp(factors[i], exponent));
    puts("PASS curve accuracy");
    return 0;
}
''', encoding="ascii")
    executable = tmp_path / "curve-tests"
    compiled = subprocess.run(
        [compiler, "-std=c89", "-pedantic", "-Wall", "-Wextra", "-Werror",
         "-O1", "-I", str(MODEL), str(fixture), str(MODEL / "grcustomeditshape.c"), "-lm", "-o", str(executable)],
        capture_output=True, text=True, check=False, timeout=90,
    )
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    completed = subprocess.run(
        [str(executable)], capture_output=True, text=True, check=False, timeout=10,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "PASS curve accuracy" in completed.stdout


def test_target_math_model_object_does_not_reference_power_functions(tmp_path: Path) -> None:
    compiler, nm = shutil.which(os.environ.get("CC", "cc")), shutil.which("nm")
    if compiler is None or nm is None:
        pytest.skip("A host C compiler and nm are required")
    # LINT selects the same single-precision math aliases as MWERKS. Supply
    # declarations only, so nm reveals what the target path would link against.
    (tmp_path / "math_ppc.h").write_text(
        "float sqrtf(float);\nfloat cosf(float);\nfloat sinf(float);\n"
        "float atan2f(float, float);\n", encoding="ascii",
    )
    model_object = tmp_path / "model-target-math.o"
    compiled = subprocess.run(
        [compiler, "-std=c89", "-pedantic", "-Wall", "-Wextra", "-Werror",
         "-O1", "-DLINT", "-fno-builtin", "-I", str(tmp_path), "-I", str(MODEL),
         "-c", str(MODEL / "grcustomeditmodel.c"), "-o", str(model_object)],
        capture_output=True, text=True, check=False, timeout=90,
    )
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    symbols = subprocess.run(
        [nm, "-u", str(model_object)], capture_output=True, text=True,
        check=False, timeout=10,
    )
    assert symbols.returncode == 0, symbols.stdout + symbols.stderr
    assert re.search(r"\b_?expf\b", symbols.stdout), symbols.stdout
    assert not re.search(r"\b_?powf?\b", symbols.stdout), symbols.stdout


def test_native_mouse_picks_at_press_and_drags_in_stage_coordinates(tmp_path):
    compiler = shutil.which(os.environ.get("CC", "cc"))
    if not compiler:
        pytest.skip("C compiler unavailable")
    fixture = tmp_path / "mouse.c"
    fixture.write_text(FIXTURE[:FIXTURE.index("int main(int argc")] + r"""
double pc_rank_exp(double x) { return exp(x); }
double pc_rank_sqrt(double x) { return sqrt(x); }
static void pointer(float x, float y, unsigned int held) {
    GrCustomEditModelInput input;
    memset(&input, 0, sizeof(input));
    input.dt = 1.0f / 60;
    input.units_per_pixel = .25f;
    input.held = held;
    input.pointer_moved = 1;
    input.pointer_x = x;
    input.pointer_y = y;
    grCustomEditModelStep(&m, &input, &result);
    assert(result.error == GRCEM_OK);
}
int main(void) {
    setup();
    m.snap_enabled = 0;
    /* Press without a preceding hover. The previous controller cursor is elsewhere. */
    pointer(-20, 10, GRCEM_A);
    assert(m.stage.selected[1] && m.hold == GRCEM_HOLD_BODY);
    pointer(-7, 19, GRCEM_A);
    pointer(-7, 19, 0);
    assert(near(m.stage.items[1].x, -7) && near(m.stage.items[1].y, 19));
    neutral();
    assert(near(m.stage.items[1].x, -7) && near(m.cursor.y, 19));
    pointer(30, 25, GRCEM_A);
    assert(m.stage.selected[2] && !m.stage.selected[1]);
    return 0;
}
""")
    binary = tmp_path / "mouse"
    subprocess.run([compiler, "-std=c99", "-DTARGET_PC", "-I", str(MODEL), str(fixture),
                    str(MODEL / "grcustomeditmodel.c"), str(MODEL / "grcustomeditshape.c"),
                    "-lm", "-o", str(binary)], check=True)
    subprocess.run([binary], check=True)
