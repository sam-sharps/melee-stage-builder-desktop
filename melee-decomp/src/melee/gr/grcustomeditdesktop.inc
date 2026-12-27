/* The desktop side of the editor: commands in, one snapshot out. The host draws
 * the panels; this file never draws and the host never touches the model. */
extern int pc_stage_pointer_read(float* x, float* y, int* down);
extern int pc_stage_pointer_modifiers(void); /* 1: shift, 2: alt */
extern bool pc_live_editor_has_library(void);

typedef struct GrDesktopRequest { int command, index; float value; } GrDesktopRequest;
static GrDesktopRequest grCustomEditDesktopQueue[64];
static unsigned grCustomEditDesktopHead, grCustomEditDesktopCount;
static bool grCustomEditDesktopSaving; /* Stay in the editor after this save. */
static int grCustomEditDesktopPicture = -1;
static u32 grCustomEditDesktopPictureKey;

bool grCustomEditDesktopPush(int command, int index, float value)
{
    unsigned size = sizeof(grCustomEditDesktopQueue) / sizeof(grCustomEditDesktopQueue[0]);
    GrDesktopRequest request = { command, index, value };
    if (grCustomEditDesktopCount == size) return false;
    grCustomEditDesktopQueue[(grCustomEditDesktopHead + grCustomEditDesktopCount++) % size] = request;
    return true;
}

static bool grCustomEditDesktopTake(GrDesktopRequest* out)
{
    unsigned size = sizeof(grCustomEditDesktopQueue) / sizeof(grCustomEditDesktopQueue[0]);
    if (!grCustomEditDesktopCount) return false;
    *out = grCustomEditDesktopQueue[grCustomEditDesktopHead];
    grCustomEditDesktopHead = (grCustomEditDesktopHead + 1) % size;
    grCustomEditDesktopCount--;
    return true;
}

static bool grCustomEditDesktopActive(void)
{
    return grCustomLiveEditorIsActive() && !pc_net_active() && !pc_net_deterministic() &&
           grCustomEditUIWorkspace != NULL;
}

/* Leaving the editor accepts what is on the stage and drops an unplaced piece. */
static void grCustomEditDesktopSettle(GrCustomEditModel* model)
{
    GrCustomEditModelResult result;
    if (model->help_open) model->help_open = grCustomHelpUpdate(&model->help, 0, 0, 1);
    if (model->mode != GRCEM_CANVAS || model->gesture_active)
        grCustomEditModelCommand(model, GR_DESKTOP_MODE, GRCEM_CANVAS, 0, &result);
}

/* Returns a session command for the tick. Model commands and the pointer are
 * left in ws->desktop for this frame's input step. */
static int grCustomEditDesktopPoll(GrCustomEditUIWorkspace* ws)
{
    GrCustomEditDesktopInput* input = &ws->desktop;
    GrCustomEditModel* model = &ws->model;
    GrDesktopRequest request = { 0 };
    int down, modifiers = pc_stage_pointer_modifiers();
    bool editing = grCustomEditUIState == GR_CUSTOM_EDIT_UI_EDITING && !grCustomEditUIResetConfirmPending;
    bool pressed;
    input->moved = false;
    input->held = input->command = 0;
    model->pointer_knob = !pc_stage_using_gamepad();
    model->pointer_add = modifiers & 1;
    model->catalog_columns = GR_DESKTOP_PALETTE_COLUMNS;
    input->free = (modifiers & 2) != 0;
    if (model->mode != GRCEM_SHAPE || model->shape_surface_mode || !editing) input->insert = false;

    /* A drag owns the stage until it is released. */
    if (editing && model->hold != GRCEM_HOLD_NONE)
        while (grCustomEditDesktopTake(&request)) request.command = 0;
    else if (grCustomEditDesktopTake(&request)) {
        input->idle = 0;
        if (!editing) return request.command;
        if (model->help_open && request.command != GR_DESKTOP_HELP && request.command != GR_DESKTOP_BACK)
            return 0;
        switch (request.command) {
        case GR_DESKTOP_BACK:
            if (input->insert) input->insert = false;
            else input->held = GRCEM_B;
            return 0;
        case GR_DESKTOP_HELP:
            model->help_open = grCustomHelpUpdate(&model->help, 1, 0, 0);
            model->help_open = grCustomHelpUpdate(&model->help, 0, 0, 0);
            return 0;
        case GR_DESKTOP_INSERT: input->insert = !input->insert; return 0;
        case GR_DESKTOP_SNAP:
            model->snap_enabled = !model->snap_enabled;
            model->snap_context = model->snap_flags = model->snap_label = 0;
            model->snap_offset.x = model->snap_offset.y = 0;
            return 0;
        case GR_DESKTOP_UNDO:
        case GR_DESKTOP_REDO:
            /* Undo while carrying a piece puts the piece down unplaced. */
            if (model->mode == GRCEM_DRAFT) { input->held = GRCEM_B; return 0; }
            break;
        case GR_DESKTOP_FIT: grCustomEditUICameraFitPending = true; return 0;
        default:
            if (request.command < GR_DESKTOP_MODEL) return request.command;
            break;
        }
        input->command = request.command;
        input->index = request.index;
        input->value = request.value;
        return 0;
    }
    if (!editing) return 0;
    /* A key release can be lost with the window's focus. Close the undo step. */
    if (input->nudging && ++input->idle > 30) {
        input->command = GR_DESKTOP_NUDGE_END;
        return 0;
    }
    input->moved = pc_stage_pointer_read(&input->x, &input->y, &down);
    pressed = down && !input->down;
    input->down = down;
    if (!down) input->captured = false;
    if (pressed && input->insert) {
        input->insert = false;
        input->captured = true;
        input->held = GRCEM_X;
    }
    return 0;
}

/* The picture the host asked for, one model at a time, drawn off screen. */
static void grCustomEditDesktopPictures(GrCustomEditUIWorkspace* ws)
{
    GrCustomEditDrawPicture* picture = &ws->view.picture;
    const GrCustomMetaComponent* component;
    const GrCustomEditModelItem* item;
    if (grCustomEditDesktopPicture < 0 || grCustomEditDesktopPicture >= ws->model.catalog_count) {
        grCustomEditUIReleaseCatalogVisual();
        return;
    }
    item = &ws->catalog[grCustomEditDesktopPicture].item;
    component = grCustomMetaGetComponent(grCustomMetaGetActiveStagePackage(), item->source_index);
    if (!component || component->prototype_hash != grCustomEditDesktopPictureKey) {
        grCustomEditDesktopPicture = -1;
        return;
    }
    if (ws->preview_visual && ws->preview_key != component->prototype_hash)
        grCustomEditUIReleaseCatalogVisual();
    if (!ws->preview_visual) {
        ws->preview_key = component->prototype_hash;
        ws->preview_state = GR_PREVIEW_EMPTY;
        if (grCustomMetaEnsureComponentVisual(component)) {
            ws->preview_visual = HSD_JObjGetChild(grCustomEditUIGetComponentWrapper(component));
            if (ws->preview_visual) HSD_JObjRef(ws->preview_visual);
        }
        if (!ws->preview_visual) {
            pc_editor_picture_failed(component->prototype_hash);
            grCustomEditDesktopPicture = -1;
            return;
        }
    }
    picture->visual = ws->preview_visual;
    picture->key = component->prototype_hash;
    picture->state = &ws->preview_state;
    picture->bounds.left = item->min_x;
    picture->bounds.right = item->max_x;
    picture->bounds.top = -item->max_y;
    picture->bounds.bottom = -item->min_y;
}

void grCustomEditDesktopWantPicture(int entry, unsigned int key)
{
    grCustomEditDesktopPicture = entry;
    grCustomEditDesktopPictureKey = key;
}

/* Pieces that came with a stage can carry internal names. Use the palette's
 * name for the same piece when it has one. The host spells out the rest. */
static const char* grCustomEditDesktopName(const GrCustomMetaHeader* package, const GrCustomMetaComponent* component)
{
    const GrCustomEditModel* model = &grCustomEditUIWorkspace->model;
    const char* name = grCustomMetaGetStringByOffset(package, component->name_string);
    int i;
    if (!name || !strchr(name, '_')) return name;
    for (i = 0; i < model->catalog_count; ++i) {
        const GrCustomMetaComponent* other =
            grCustomMetaGetComponent(package, grCustomEditUIWorkspace->catalog[i].item.source_index);
        const char* known = other && other->prototype_hash == component->prototype_hash ?
            grCustomMetaGetStringByOffset(package, other->name_string) : NULL;
        if (known && !strchr(known, '_')) return known;
    }
    return name;
}

int grCustomEditDesktopPieces(int category, bool variants, const GrDesktopPiece** out)
{
    static GrDesktopPiece pieces[GRCEM_MAX_CATALOG];
    static int indices[GRCEM_MAX_CATALOG];
    GrCustomEditUIWorkspace* ws = grCustomEditUIWorkspace;
    const GrCustomMetaHeader* package = grCustomMetaGetActiveStagePackage();
    GrCustomEditModel* model;
    int i, count = 0, found, was_category, was_all, was_index;
    *out = pieces;
    if (!ws || !package || !grCustomEditDesktopActive()) return 0;
    model = &ws->model;
    was_category = model->catalog_category;
    was_all = model->catalog_all;
    was_index = model->catalog_index;
    model->catalog_category = category;
    model->catalog_all = variants;
    found = grCustomEditModelCatalogIndices(model, indices, GRCEM_MAX_CATALOG);
    model->catalog_category = was_category;
    model->catalog_all = was_all;
    model->catalog_index = was_index;
    for (i = 0; i < found; ++i) {
        const GrCustomEditModelCatalogEntry* entry = &ws->catalog[indices[i]];
        const GrCustomMetaComponent* component = grCustomMetaGetComponent(package, entry->item.source_index);
        GrDesktopPiece* piece;
        if (!component) continue;
        piece = &pieces[count++];
        piece->name = !variants && entry->display_name ? entry->display_name :
            grCustomEditDesktopName(package, component);
        piece->key = component->prototype_hash;
        piece->entry = indices[i];
        piece->favorite = model->favorites[indices[i]];
        piece->available = entry->available;
        piece->character = (component->flags & GR_CUSTOM_META_COMPONENT_FLAG_EDITOR_HAZARD) != 0;
    }
    return count;
}

/* Desktop wording for the shared save states. There is no memory card here. */
static void grCustomEditDesktopDialogCopy(GrCustomEditDrawView* view)
{
    view->dialog_detail = NULL;
    if (grCustomEditUIResetConfirmPending) {
        view->dialog_title = "Reset this stage?";
        view->dialog_message = "Every edit to this stage is removed, including saved ones.";
        view->dialog_primary = "Reset stage";
        view->dialog_secondary = "Cancel";
        return;
    }
    if (view->dialog_busy) {
        view->dialog_message = NULL;
        view->dialog_title = grCustomEditUIState == GR_CUSTOM_EDIT_UI_SAVING_CARD ? "Saving" :
            grCustomEditUIState == GR_CUSTOM_EDIT_UI_RESETTING_STAGE ? "Resetting stage" :
            grCustomEditUIState == GR_CUSTOM_EDIT_UI_SHUTTING_DOWN_CARD ? "Starting" : "Loading stage";
        return;
    }
    if (grCustomEditUIDiscardPending) {
        view->dialog_busy = 1;
        view->dialog_title = "Starting";
        view->dialog_message = NULL;
        return;
    }
    view->dialog_secondary = "Play without saving";
    if (grCustomEditUIBaseReplaceConfirmPending) {
        view->dialog_title = "This stage has changed";
        view->dialog_message = "Your saved edits belong to an earlier version. They stay on disk until you save again.";
        view->dialog_primary = "Use this version";
    } else if (grCustomEditUICardNeedsRecovery(grCustomEditUILastCardResult)) {
        view->dialog_title = grCustomEditUIEraseConfirmPending ? "Erase every saved edit?" : "Saved edits could not be read";
        view->dialog_message = grCustomEditUIEraseConfirmPending ?
            "Edits to all of your stages will be removed. The stages themselves are kept." :
            "Nothing has been erased.";
        view->dialog_primary = grCustomEditUIEraseConfirmPending ? "Erase edits" : "Erase options";
    } else {
        view->dialog_title = grCustomEditUIRetryPreservesEdits ? "Your edits were not saved" : "Saved edits could not be loaded";
        view->dialog_message = grCustomEditUIRetryPreservesEdits ? "They are still on the stage." : NULL;
        view->dialog_primary = "Try again";
    }
}

static void grCustomEditDesktopDialog(GrDesktopState* s)
{
    const GrCustomEditDrawView* view = &grCustomEditUIWorkspace->view;
    if (view->mode != GR_CUSTOM_EDIT_DRAW_DIALOG || !view->visible) return;
    s->dialog = view->dialog_busy ? GR_DESKTOP_DIALOG_BUSY : GR_DESKTOP_DIALOG_ASK;
    s->dialog_warning = view->dialog_warning;
    s->dialog_title = view->dialog_title;
    s->dialog_message = view->dialog_message;
    s->dialog_detail = view->dialog_detail;
    s->dialog_primary = view->dialog_primary;
    s->dialog_secondary = view->dialog_secondary;
}

static void grCustomEditDesktopItem(GrDesktopState* s, const GrCustomEditModel* model,
                                    const GrCustomEditModelItem* item)
{
    static const char* materials[8] = {
        "Original", "Basic", "Rock", "Grass", "Wood", "Metal", "Ice", "Rubber"
    };
    const GrCustomMetaHeader* package = grCustomMetaGetActiveStagePackage();
    const GrCustomMetaComponent* component = grCustomMetaGetComponent(package, item->source_index);
    s->piece = component ? grCustomEditDesktopName(package, component) : NULL;
    s->is_base = (item->flags & GRCEM_IS_BASE) != 0;
    s->x = item->x;
    s->y = item->y;
    s->angle = item->rotation;
    s->width = (item->max_x - item->min_x) * grCustomEditUIAbs(item->scale_x);
    s->height = (item->max_y - item->min_y) * grCustomEditUIAbs(item->scale_y);
    s->can_resize = s->width > 0 && s->height > 0;
    s->surface_mask = item->surface_mask;
    s->surface_values = item->surface_values;
    s->traction = item->traction;
    s->material = materials[item->material >= 0 && item->material < 8 ? item->material : 0];
    s->can_reshape = !s->draft && s->selected == 1 && (item->flags & GRCEM_SURFACE) != 0;
    s->can_move_on_route = !s->draft && s->selected == 1 && item->motion_kind != 0;
    s->route_on = item->motion.type != 0;
    s->route_loop = item->motion_kind == 2;
    s->route_count = item->motion.count;
    s->route_point = model->motion_point;
    if (model->mode == GRCEM_ROUTE && model->motion_point < item->motion.count) {
        s->x += item->motion.points[model->motion_point].x;
        s->y += item->motion.points[model->motion_point].y;
    }
    s->route_period = item->motion.period / 60.0F;
    s->route_phase = item->motion.phase / 60.0F;
}

static u8 grCustomEditDesktopHint(const GrCustomEditUIWorkspace* ws)
{
    const GrCustomEditModel* model = &ws->model;
    const GrCustomEditDrawView* view = &ws->view;
    f32 dx, dy;
    int corner;
    if (model->mode == GRCEM_DRAFT || ws->desktop.insert) return GR_DESKTOP_POINTER_PLACE;
    if (model->hold == GRCEM_HOLD_SPIN || view->knob_hot) return GR_DESKTOP_POINTER_ROTATE;
    if (model->hold == GRCEM_HOLD_BODY) return GR_DESKTOP_POINTER_MOVE;
    corner = model->hold == GRCEM_HOLD_CORNER ? model->corner : view->hot_handle;
    if (view->handles_visible && corner >= 0) {
        dx = view->handles[corner].x - view->handles[(corner + 2) & 3].x;
        dy = view->handles[corner].y - view->handles[(corner + 2) & 3].y;
        return dx * dy > 0 ? GR_DESKTOP_POINTER_RESIZE_NWSE : GR_DESKTOP_POINTER_RESIZE_NESW;
    }
    if (model->mode == GRCEM_CANVAS && model->hold == GRCEM_HOLD_NONE &&
        model->hovered >= 0 && model->stage.selected[model->hovered]) return GR_DESKTOP_POINTER_MOVE;
    return GR_DESKTOP_POINTER_DEFAULT;
}

const GrDesktopState* grCustomEditDesktopState(void)
{
    static GrDesktopState s;
    GrCustomEditUIWorkspace* ws = grCustomEditUIWorkspace;
    const GrCustomEditModel* model;
    const GrCustomMetaHeader* package;
    const GrCustomEditModelItem* item = NULL;
    const GrCustomEditModelPoint* points;
    static char name[GR_CUSTOM_EDIT_NAME_LENGTH];
    int i;
    memset(&s, 0, sizeof(s));
    s.property_row = s.surface = s.piece_cursor = -1;
    if (!grCustomEditDesktopActive() || !grCustomEditUIIsEditing()) return &s;
    model = &ws->model;
    package = grCustomMetaGetActiveStagePackage();
    s.active = 1;
    s.has_library = pc_live_editor_has_library();
    s.gamepad = pc_stage_using_gamepad();
    s.saving = grCustomEditUIState == GR_CUSTOM_EDIT_UI_SAVING_FAVORITES ||
        (grCustomEditUIState == GR_CUSTOM_EDIT_UI_SAVING_CARD && grCustomEditDesktopSaving);
    if (!s.saving) grCustomEditDesktopDialog(&s);
    if (!package || !grCustomMetaGetMetadata(package) || !model->catalog_count || s.dialog) return &s;
    s.editing = grCustomEditUIState == GR_CUSTOM_EDIT_UI_EDITING;
    s.stage = grCustomEditCardGetStageName(grCustomMetaSelectedStageIdentity(), name) ? name :
        grCustomMetaGetStringByOffset(package, grCustomMetaGetMetadata(package)->stage_name_string);
    s.can_save = grCustomTestLaunchCanWriteStage();
    s.mode = model->mode;
    s.dirty = model->dirty;
    s.can_undo = model->history_pos > 0;
    s.can_redo = model->history_pos + 1 < model->history_count;
    s.snap = model->snap_enabled != 0;
    s.gesture = model->hold != GRCEM_HOLD_NONE;
    s.help = model->help_open;
    s.inserting = ws->desktop.insert;
    s.message = ws->view.status && ws->view.status[0] ? ws->view.status : NULL;
    s.pointer_hint = grCustomEditDesktopHint(ws);

    for (i = 0; i < model->stage.count; ++i)
        s.selected += model->stage.selected[i] &&
            (model->stage.items[i].flags & (GRCEM_PRESENT | GRCEM_DELETED | GRCEM_HIDDEN)) == GRCEM_PRESENT;
    s.draft = model->mode == GRCEM_DRAFT ||
        (model->mode == GRCEM_PROPERTIES && model->property_return_mode == GRCEM_DRAFT);
    if (s.draft) item = &model->draft;
    else if (model->stage.primary >= 0 && model->stage.primary < model->stage.count)
        item = &model->stage.items[model->stage.primary];
    if (item) grCustomEditDesktopItem(&s, model, item);
    if (model->mode == GRCEM_PROPERTIES) s.property_row = model->property_index;

    s.respawns = model->spawn_kind == GRCEM_SPAWN_RESPAWN;
    s.spawn_player = model->spawn_player;
    s.spawn_count = s.respawns ? model->stage.respawn_count : model->stage.spawn_count;
    points = s.respawns ? model->stage.respawns : model->stage.spawns;
    if (model->mode == GRCEM_SPAWNS && s.spawn_player >= 0 && s.spawn_player < s.spawn_count) {
        s.x = points[s.spawn_player].x;
        s.y = points[s.spawn_player].y;
    }
    s.blast[0] = model->stage.blast.left;
    s.blast[1] = model->stage.blast.right;
    s.blast[2] = model->stage.blast.bottom;
    s.blast[3] = model->stage.blast.top;

    if (model->mode == GRCEM_SHAPE && item) {
        s.shape_stretch = model->shape_stretch != 0;
        s.shape_base = ws->view.shape_base_protected;
        s.shape_deletable = ws->view.shape_deletable;
        s.shape_has_surfaces = ws->view.shape_has_outline;
        s.surfaces = model->shape_surface_mode != 0;
        s.surface = model->shape_segment;
        s.surface_kind = ws->view.shape_surface_kind;
        s.surface_effective = ws->view.shape_effective_kind;
        s.surface_kinds = grCustomEditModelSurfaceKinds(model);
    }
    s.category = model->catalog_category;
    s.variants = model->catalog_all != 0;
    if (model->mode == GRCEM_CATALOG) s.piece_cursor = model->catalog_index;
    return &s;
}
