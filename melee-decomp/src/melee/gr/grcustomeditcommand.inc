/* Direct edits for the desktop panels and keyboard. Each command is one undo
 * step built from the same operations as the controller, so limits, ownership
 * and refusals cannot drift apart. */
#include "grcustomeditdesktop.h"

static void command_nudge(GrCustomEditModel* m, float dx, float dy,
                          GrCustomEditModelResult* r)
{
    GrCustomEditModelPoint* spawn;
    GrCustomEditModelItem* item;
    GrCustomEditModelBounds b;
    const GrCustomEditModelBounds* w = &m->config.world;
    GrCustomEditModelPoint p;
    snap_clear(m);
    switch (m->mode) {
    case GRCEM_DRAFT:
        m->draft.x = clampf(m->draft.x + dx, w->left, w->right);
        m->draft.y = clampf(m->draft.y + dy, w->bottom, w->top);
        break;
    case GRCEM_SPAWNS:
        if (!(spawn = selected_spawn(m))) return;
        begin(m);
        spawn->x = clampf(spawn->x + dx, w->left, w->right);
        spawn->y = clampf(spawn->y + dy, w->bottom, w->top);
        sync_spawn_cursor(m);
        break;
    case GRCEM_BOUNDS:
        b = m->stage.blast;
        dx = clampf(dx, w->left - b.left, w->right - b.right);
        dy = clampf(dy, w->bottom - b.bottom, w->top - b.top);
        begin(m);
        m->stage.blast.left += dx; m->stage.blast.right += dx;
        m->stage.blast.bottom += dy; m->stage.blast.top += dy;
        break;
    case GRCEM_ROUTE:
        if (!(item = route_item(m)) || !item->motion.type) return;
        begin(m);
        item->motion.points[m->motion_point].x = clampf(item->motion.points[m->motion_point].x + dx,
            -GR_CUSTOM_EDIT_MOTION_LIMIT, GR_CUSTOM_EDIT_MOTION_LIMIT);
        item->motion.points[m->motion_point].y = clampf(item->motion.points[m->motion_point].y + dy,
            -GR_CUSTOM_EDIT_MOTION_LIMIT, GR_CUSTOM_EDIT_MOTION_LIMIT);
        route_cursor(m, item);
        break;
    case GRCEM_SHAPE:
        if (m->shape_surface_mode || !(item = shape_item(m))) return;
        shape_cursor(m);
        p.x = m->cursor.x + dx; p.y = m->cursor.y + dy;
        p = shape_local(item, p);
        shape_move(m, m->shape_point, p.x, p.y, m->shape_mirror_point >= 0, r);
        shape_cursor(m);
        break;
    default:
        if (m->stage.primary < 0) { error(r, GRCEM_NO_SELECTION); return; }
        translate(m, dx, dy, 0, 0, r);
        break;
    }
}

static void command_place(GrCustomEditModel* m, float x, float y, int axis,
                          GrCustomEditModelResult* r)
{
    GrCustomEditModelPoint p = m->cursor;
    GrCustomEditModelItem* item;
    if (m->mode == GRCEM_DRAFT) { p.x = m->draft.x; p.y = m->draft.y; }
    else if (m->mode == GRCEM_SPAWNS) {
        const GrCustomEditModelPoint* spawn = selected_spawn(m);
        if (!spawn) return;
        p = *spawn;
    } else if (m->mode == GRCEM_ROUTE) {
        if (!(item = route_item(m)) || !item->motion.type) return;
        route_cursor(m, item); p = m->cursor;
    } else if (m->mode == GRCEM_SHAPE) { shape_cursor(m); p = m->cursor; }
    else if (m->stage.primary >= 0) p = anchor(m);
    command_nudge(m, axis ? 0 : x - p.x, axis ? y - p.y : 0, r);
}

/* Size one piece about its own origin. A group keeps its proportions through
 * the corner handles instead; a typed size would be ambiguous. */
static void command_size(GrCustomEditModel* m, float size, int vertical,
                         GrCustomEditModelResult* r)
{
    int draft = m->mode == GRCEM_DRAFT;
    GrCustomEditModelItem next;
    float left, right, bottom, top, natural, *scale;
    if (!draft && selection_count(&m->stage) != 1) { error(r, GRCEM_NO_SELECTION); return; }
    next = draft ? m->draft : m->stage.items[m->stage.primary];
    item_bounds(&next, &left, &right, &bottom, &top);
    natural = vertical ? top - bottom : right - left;
    if (natural <= EPS || !(size > 0)) { error(r, GRCEM_OUT_OF_RANGE); return; }
    scale = vertical ? &next.scale_y : &next.scale_x;
    *scale = (*scale < 0 ? -1.0f : 1.0f) *
        clampf(size / natural, m->config.min_scale, m->config.max_scale);
    if (!valid_item(&next, &m->config)) { error(r, GRCEM_OUT_OF_RANGE); return; }
    if (draft) { m->draft = next; return; }
    begin(m);
    m->stage.items[m->stage.primary] = next;
}

static void command_angle(GrCustomEditModel* m, float degrees,
                          GrCustomEditModelResult* r)
{
    GrCustomEditModelFrame f;
    GrCustomEditModelPoint pivot;
    if (m->mode == GRCEM_DRAFT) { m->draft.rotation += degrees; return; }
    if (m->stage.primary < 0) { error(r, GRCEM_NO_SELECTION); return; }
    selection_frame(&m->stage, 0, &f);
    pivot.x = f.x; pivot.y = f.y;
    if (selection_count(&m->stage) == 1) {
        pivot.x = m->stage.items[m->stage.primary].x;
        pivot.y = m->stage.items[m->stage.primary].y;
    }
    rotate_selection(m, degrees, pivot, 0, r);
}

static void command_surface(GrCustomEditModel* m, unsigned int property, float value,
                            GrCustomEditModelResult* r)
{
    int draft = m->mode == GRCEM_DRAFT, i, changed = 0;
    const GrCustomEditModelItem* source;
    GrCustomEditModelItem next, target;
    if (!draft && m->stage.primary < 0) { error(r, GRCEM_NO_SELECTION); return; }
    source = draft ? &m->draft : &m->stage.items[m->stage.primary];
    if (!(source->surface_mask & property)) { error(r, GRCEM_UNSUPPORTED); return; }
    next = *source;
    if (property & (GRCEM_MATERIAL | GRCEM_TRACTION))
        property_step(m, &next, property, value < 0 ? -1 : 1, 1);
    else property_step(m, &next, property, value != 0 ? 1 : -1, 1);
    if (draft) { m->draft = next; return; }
    /* The panel shows the primary piece; matching pieces take its new value. */
    for (i = 0; i < m->stage.count; ++i) {
        if (!m->stage.selected[i] || !(m->stage.items[i].surface_mask & property)) continue;
        target = m->stage.items[i];
        target.surface_values = (target.surface_values & ~property) | (next.surface_values & property);
        target.surface_overrides = (target.surface_overrides & ~property) | (next.surface_overrides & property);
        if (property == GRCEM_MATERIAL) target.material = next.material;
        if (property == GRCEM_TRACTION) target.traction = next.traction;
        if (item_equal(&target, &m->stage.items[i])) continue;
        begin(m); changed = 1;
        m->stage.items[i] = target;
    }
    if (changed) r->events |= GRCEM_EVENT_CHANGED;
}

static void command_bound(GrCustomEditModel* m, int edge, float value,
                          GrCustomEditModelResult* r)
{
    GrCustomEditModelBounds b = m->stage.blast;
    const GrCustomEditModelBounds* w = &m->config.world;
    switch (edge) {
    case 0: b.left = clampf(value, w->left, b.right - m->config.min_blast_width); break;
    case 1: b.right = clampf(value, b.left + m->config.min_blast_width, w->right); break;
    case 2: b.bottom = clampf(value, w->bottom, b.top - m->config.min_blast_height); break;
    case 3: b.top = clampf(value, b.bottom + m->config.min_blast_height, w->top); break;
    default: error(r, GRCEM_BAD_ARGUMENT); return;
    }
    begin(m);
    m->stage.blast = b;
}

static void command_route(GrCustomEditModel* m, int id, int index, float value,
                          GrCustomEditModelResult* r)
{
    GrCustomEditModelItem* p = route_item(m);
    int frames;
    if (!p) { error(r, GRCEM_UNSUPPORTED); return; }
    if (id == GR_DESKTOP_ROUTE_ENABLE) {
        if (!!p->motion.type == (value != 0)) return;
        begin(m);
        if (value != 0) route_enable(m, p);
        else memset(&p->motion, 0, sizeof(p->motion));
        m->motion_point = 0;
        route_cursor(m, p);
        return;
    }
    if (!p->motion.type) { error(r, GRCEM_UNSUPPORTED); return; }
    if (id == GR_DESKTOP_ROUTE_POINT) {
        if (index >= 0 && index < p->motion.count) { m->motion_point = index; route_cursor(m, p); }
    } else if (id == GR_DESKTOP_ROUTE_ADD) {
        route_add(m, p, r);
    } else {
        frames = (int) (value * 60.0f + 0.5f);
        begin(m);
        if (id == GR_DESKTOP_ROUTE_PERIOD) {
            p->motion.period = (unsigned short) (frames < 2 ? 2 : frames > 65535 ? 65535 : frames);
        } else {
            frames %= p->motion.period;
            p->motion.phase = (unsigned short) (frames < 0 ? frames + p->motion.period : frames);
        }
        p->motion.phase = (unsigned short) (p->motion.phase % p->motion.period);
    }
}

static void command_mode(GrCustomEditModel* m, int mode, GrCustomEditModelResult* r)
{
    if (mode == (int) m->mode) mode = GRCEM_CANVAS;
    if (mode == GRCEM_SHAPE) { grCustomEditModelEnterShape(m, r); return; }
    if (mode == GRCEM_ROUTE && !route_item(m)) { error(r, GRCEM_UNSUPPORTED); return; }
    if (mode != GRCEM_CANVAS && mode != GRCEM_BOUNDS && mode != GRCEM_SPAWNS && mode != GRCEM_ROUTE) {
        error(r, GRCEM_BAD_ARGUMENT); return;
    }
    change_mode(m, (GrCustomEditModelMode) mode, r);
    if (mode == GRCEM_SPAWNS) sync_spawn_cursor(m);
    if (mode == GRCEM_ROUTE) { m->motion_point = 0; route_cursor(m, route_item(m)); }
}

static void command_run(GrCustomEditModel* m, int id, int index, float value,
                        GrCustomEditModelResult* r)
{
    int i, first = GRCEM_NONE, canvas = m->mode == GRCEM_CANVAS;
    /* A run of held nudges stays one gesture; anything else finishes it. */
    if (id == GR_DESKTOP_NUDGE_X || id == GR_DESKTOP_NUDGE_Y) {
        command_nudge(m, id == GR_DESKTOP_NUDGE_X ? value : 0, id == GR_DESKTOP_NUDGE_Y ? value : 0, r);
        return;
    }
    if (m->mode == GRCEM_CATALOG || m->mode == GRCEM_PROPERTIES) {
        if (id != GR_DESKTOP_PLACE && id != GR_DESKTOP_FAVORITE &&
            id != GR_DESKTOP_CATEGORY && id != GR_DESKTOP_VARIANTS)
            change_mode(m, m->mode == GRCEM_PROPERTIES ? m->property_return_mode : GRCEM_CANVAS, r);
        canvas = m->mode == GRCEM_CANVAS;
    }
    commit(m, r);
    switch (id) {
    case GR_DESKTOP_NUDGE_END: return;
    case GR_DESKTOP_MODE: command_mode(m, index, r); return;
    case GR_DESKTOP_SELECT_ALL:
        change_mode(m, GRCEM_CANVAS, r);
        for (i = 0; i < m->stage.count; ++i) {
            m->stage.selected[i] = (unsigned char) visible(&m->stage.items[i]);
            if (m->stage.selected[i] && first < 0) first = i;
        }
        select_primary(m, m->stage.primary >= 0 && m->stage.selected[m->stage.primary] ? m->stage.primary : first);
        return;
    case GR_DESKTOP_DESELECT:
        change_mode(m, GRCEM_CANVAS, r);
        memset(m->stage.selected, 0, sizeof(m->stage.selected));
        select_primary(m, GRCEM_NONE);
        return;
    case GR_DESKTOP_DUPLICATE:
    case GR_DESKTOP_MIRROR:
        if (canvas) duplicate(m, id == GR_DESKTOP_MIRROR, r);
        return;
    case GR_DESKTOP_DELETE:
        if (canvas) delete_selection(m, r);
        else if (m->mode == GRCEM_ROUTE && route_item(m)) route_remove(m, route_item(m), r);
        else if (m->mode == GRCEM_SHAPE && !m->shape_surface_mode)
            grCustomEditModelDeleteShapePoint(m, m->shape_mirror_point >= 0, r);
        return;
    case GR_DESKTOP_LEVEL: if (canvas || m->mode == GRCEM_DRAFT) level(m, r); break;
    case GR_DESKTOP_CENTER: if (canvas || m->mode == GRCEM_DRAFT) align(m, 0, r); break;
    case GR_DESKTOP_ROTATE:
        if (!canvas && m->mode != GRCEM_DRAFT) return;
        if (canvas && m->stage.primary < 0) { error(r, GRCEM_NO_SELECTION); return; }
        {
            float current = canvas ? m->stage.items[m->stage.primary].rotation : m->draft.rotation;
            command_angle(m, next_boundary(current, signf(value), absf(value)) - current, r);
        }
        break;
    case GR_DESKTOP_SET_X: command_place(m, value, 0, 0, r); break;
    case GR_DESKTOP_SET_Y: command_place(m, 0, value, 1, r); break;
    case GR_DESKTOP_SET_WIDTH: command_size(m, value, 0, r); break;
    case GR_DESKTOP_SET_HEIGHT: command_size(m, value, 1, r); break;
    case GR_DESKTOP_SET_ANGLE:
        if (m->mode == GRCEM_DRAFT) m->draft.rotation = value;
        else if (m->stage.primary >= 0)
            command_angle(m, value - m->stage.items[m->stage.primary].rotation, r);
        break;
    case GR_DESKTOP_SURFACE: command_surface(m, (unsigned int) index, value, r); break;
    case GR_DESKTOP_CATEGORY:
        if (index >= 0 && index < 7) { m->catalog_category = index; m->catalog_index = 0; }
        return;
    case GR_DESKTOP_VARIANTS: m->catalog_all = value != 0; m->catalog_index = 0; return;
    case GR_DESKTOP_PLACE:
        if (index < 0 || index >= m->catalog_count) { error(r, GRCEM_BAD_ARGUMENT); return; }
        draft_from(m, index, r);
        return;
    case GR_DESKTOP_DROP:
        if (m->mode == GRCEM_DRAFT) draft_place(m, r);
        return;
    case GR_DESKTOP_FAVORITE:
        if (index < 0 || index >= m->catalog_count) { error(r, GRCEM_BAD_ARGUMENT); return; }
        catalog_favorite(m, index, r);
        return;
    case GR_DESKTOP_SPAWN_KIND:
        m->spawn_kind = index ? GRCEM_SPAWN_RESPAWN : GRCEM_SPAWN_INITIAL;
        snap_clear(m); sync_spawn_cursor(m);
        return;
    case GR_DESKTOP_SPAWN_PLAYER:
        if (index >= 0 && index < spawn_count(m)) m->spawn_player = index;
        snap_clear(m); sync_spawn_cursor(m);
        return;
    case GR_DESKTOP_SPAWN_RESET:
        /* The whole group, matching the blast zone reset beside it. */
        begin(m);
        if (m->spawn_kind == GRCEM_SPAWN_RESPAWN)
            memcpy(m->stage.respawns, m->default_respawns, sizeof(m->stage.respawns));
        else memcpy(m->stage.spawns, m->default_spawns, sizeof(m->stage.spawns));
        sync_spawn_cursor(m);
        break;
    case GR_DESKTOP_BOUND: command_bound(m, index, value, r); break;
    case GR_DESKTOP_BOUNDS_RESET: begin(m); m->stage.blast = m->default_blast; break;
    case GR_DESKTOP_ROUTE_ENABLE: case GR_DESKTOP_ROUTE_POINT: case GR_DESKTOP_ROUTE_ADD:
    case GR_DESKTOP_ROUTE_PERIOD: case GR_DESKTOP_ROUTE_PHASE:
        command_route(m, id, index, value, r);
        break;
    case GR_DESKTOP_SHAPE_STRETCH: grCustomEditModelSetShapeStretch(m, value != 0, r); return;
    case GR_DESKTOP_SHAPE_RESET: shape_reset(m, r); return;
    case GR_DESKTOP_SHAPE_SURFACES:
        if (m->mode != GRCEM_SHAPE) return;
        if (value != 0 && (!outline_active(m) || !m->outline.segment_count)) { error(r, GRCEM_UNSUPPORTED); return; }
        reset_transient(m);
        m->shape_surface_mode = value != 0;
        m->shape_segment = GRCEM_NONE;
        if (!m->shape_surface_mode) shape_cursor(m);
        return;
    case GR_DESKTOP_SURFACE_KIND:
        if (m->shape_segment >= 0 && m->shape_segment < m->outline.segment_count)
            grCustomEditModelSetCollisionKind(m, m->outline.segments[m->shape_segment].line_id,
                                             (unsigned int) index, r);
        return;
    default: error(r, GRCEM_BAD_ARGUMENT); return;
    }
    commit(m, r);
}

void grCustomEditModelCommand(GrCustomEditModel* m, int id, int index, float value,
                              GrCustomEditModelResult* r)
{
    StepStart start;
    if (!r) return;
    result_init(r);
    if (!m || !finitef(value)) { r->error = GRCEM_BAD_ARGUMENT; return; }
    step_begin(m, &start);
    command_run(m, id, index, value, r);
    if (!transaction_overflow(m, r)) step_end(m, &start, r);
    r->events |= GRCEM_EVENT_VIEW;
}

unsigned int grCustomEditModelSurfaceKinds(const GrCustomEditModel* m)
{
    unsigned int kinds = 0, kind;
    if (!m || !outline_active(m) || m->shape_segment < 0 ||
        m->shape_segment >= m->outline.segment_count) return 0;
    for (kind = 0; kind <= GRCECK_RIGHT_WALL; ++kind)
        if (collision_kind_allowed(m, m->shape_segment, kind)) kinds |= 1U << kind;
    return kinds;
}
