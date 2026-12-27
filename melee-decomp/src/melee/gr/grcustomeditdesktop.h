#ifndef MELEE_GR_CUSTOM_EDIT_DESKTOP_H
#define MELEE_GR_CUSTOM_EDIT_DESKTOP_H

#include <stdbool.h>

/* The desktop editor's panels are drawn by the host. The stage, its handles and
 * every edit stay here: the host reads one snapshot and pushes commands. Both
 * sides run on the game thread, so neither needs a lock. */

#ifdef __cplusplus
extern "C" {
#endif

typedef enum GrDesktopCommandId {
    GR_DESKTOP_NONE,

    /* Session */
    GR_DESKTOP_UNDO, GR_DESKTOP_REDO, GR_DESKTOP_BACK, GR_DESKTOP_SAVE,
    GR_DESKTOP_PLAY, GR_DESKTOP_LIBRARY, GR_DESKTOP_FIGHTER, GR_DESKTOP_PHOTO,
    GR_DESKTOP_RESET_STAGE, GR_DESKTOP_CONFIRM, GR_DESKTOP_CANCEL,
    GR_DESKTOP_SNAP, GR_DESKTOP_FIT, GR_DESKTOP_HELP,
    GR_DESKTOP_INSERT, /* Next click on an edge adds a shape point. */

    /* Model. Everything below is handled by grCustomEditModelCommand. */
    GR_DESKTOP_MODEL,
    GR_DESKTOP_MODE = GR_DESKTOP_MODEL, /* index: GrCustomEditModelMode */
    GR_DESKTOP_SELECT_ALL, GR_DESKTOP_DESELECT,
    GR_DESKTOP_DUPLICATE, GR_DESKTOP_MIRROR, GR_DESKTOP_DELETE,
    GR_DESKTOP_LEVEL, GR_DESKTOP_CENTER,
    GR_DESKTOP_NUDGE_X, GR_DESKTOP_NUDGE_Y, GR_DESKTOP_NUDGE_END, /* A held key is one undo step. */
    GR_DESKTOP_ROTATE, /* value: signed step in degrees */
    GR_DESKTOP_SET_X, GR_DESKTOP_SET_Y, GR_DESKTOP_SET_WIDTH,
    GR_DESKTOP_SET_HEIGHT, GR_DESKTOP_SET_ANGLE,
    GR_DESKTOP_SURFACE,       /* index: GRCEM_* property, value: off/on or a signed step */
    GR_DESKTOP_CATEGORY, GR_DESKTOP_VARIANTS,
    GR_DESKTOP_PLACE, GR_DESKTOP_FAVORITE, /* index: catalog entry */
    GR_DESKTOP_DROP, /* Put the carried piece down where it is. */
    GR_DESKTOP_SPAWN_KIND, GR_DESKTOP_SPAWN_PLAYER, GR_DESKTOP_SPAWN_RESET,
    GR_DESKTOP_BOUND,         /* index: left, right, bottom, top */
    GR_DESKTOP_BOUNDS_RESET,
    GR_DESKTOP_ROUTE_ENABLE, GR_DESKTOP_ROUTE_POINT, GR_DESKTOP_ROUTE_ADD,
    GR_DESKTOP_ROUTE_PERIOD, GR_DESKTOP_ROUTE_PHASE, /* value: seconds */
    GR_DESKTOP_SHAPE_STRETCH, GR_DESKTOP_SHAPE_RESET,
    GR_DESKTOP_SHAPE_SURFACES, GR_DESKTOP_SURFACE_KIND
} GrDesktopCommandId;

typedef enum GrDesktopDialog {
    GR_DESKTOP_DIALOG_NONE,
    GR_DESKTOP_DIALOG_BUSY,
    GR_DESKTOP_DIALOG_ASK /* Confirm / Cancel */
} GrDesktopDialog;

typedef enum GrDesktopPointerHint {
    GR_DESKTOP_POINTER_DEFAULT, GR_DESKTOP_POINTER_MOVE, GR_DESKTOP_POINTER_ROTATE,
    GR_DESKTOP_POINTER_RESIZE_NWSE, GR_DESKTOP_POINTER_RESIZE_NESW, GR_DESKTOP_POINTER_PLACE
} GrDesktopPointerHint;

typedef struct GrDesktopPiece {
    const char* name;
    unsigned int key;  /* Stable identity for its picture. */
    int entry;         /* For PLACE, FAVORITE and WantPicture. */
    unsigned char favorite, available, character;
} GrDesktopPiece;

/* The palette's tile grid. Controller navigation moves through the same grid. */
#define GR_DESKTOP_PALETTE_COLUMNS 2

typedef struct GrDesktopState {
    unsigned char active;    /* The editor, or one of its dialogs, is on screen. */
    unsigned char editing;   /* Commands are accepted. */
    unsigned char saving;    /* Saving in place; editing resumes by itself. */
    unsigned char mode;      /* GrCustomEditModelMode */
    unsigned char dirty, can_undo, can_redo, snap, has_library, can_save;
    unsigned char gesture;   /* A drag or a held key owns the stage. */
    unsigned char gamepad, help, inserting;
    unsigned char pointer_hint;
    const char* stage;

    unsigned char dialog, dialog_warning;
    const char *dialog_title, *dialog_message, *dialog_detail;
    const char *dialog_primary, *dialog_secondary;

    const char* message;     /* Short-lived refusal, or NULL. */

    /* Selection, or the piece about to be placed. */
    int selected;
    unsigned char draft, is_base, can_resize, can_reshape, can_move_on_route;
    const char* piece;
    float x, y, width, height, angle;
    unsigned int surface_mask, surface_values; /* GRCEM_* */
    const char* material;
    float traction;
    int property_row;        /* Controller cursor in the inspector, or -1. */

    unsigned char respawns;
    int spawn_player, spawn_count;
    float blast[4]; /* left, right, bottom, top */

    unsigned char route_on, route_loop;
    int route_point, route_count;
    float route_period, route_phase;

    unsigned char shape_stretch, shape_base, shape_deletable, shape_has_surfaces;
    unsigned char surfaces;  /* Editing surface types rather than points. */
    int surface;             /* Selected edge, or -1. */
    unsigned char surface_kind, surface_effective, surface_kinds; /* kinds: allowed bit per type */

    int category;
    unsigned char variants;
    int piece_cursor; /* Controller cursor in the palette, or -1. */
} GrDesktopState;

const GrDesktopState* grCustomEditDesktopState(void);
bool grCustomEditDesktopPush(int command, int index, float value);
int grCustomEditDesktopPieces(int category, bool variants, const GrDesktopPiece** pieces);

/* The game draws piece pictures itself, off screen. The host names the piece it
 * needs next (-1 for none) and receives RGBA pixels, possibly on another thread. */
void grCustomEditDesktopWantPicture(int entry, unsigned int key);
void pc_editor_picture_ready(unsigned int key, const unsigned char* pixels,
    unsigned int width, unsigned int height, unsigned int stride, bool bgra);
void pc_editor_picture_failed(unsigned int key);

#ifdef __cplusplus
}
#endif

#endif
