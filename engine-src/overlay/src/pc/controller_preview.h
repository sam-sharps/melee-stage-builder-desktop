/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef PC_CONTROLLER_PREVIEW_H
#define PC_CONTROLLER_PREVIEW_H

#include <stdbool.h>
#include <stdint.h>
#include <dolphin/pad.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct PcControllerPreview {
    bool connected;
    bool sdl_connected;
    bool raw_connected;
    bool raw_adapter_open;
    bool wireless;
    bool haybox_profile;
    uint32_t sdl_instance;
    char name[160];
    PADStatus status; /* Same mapped/merged physical values as the game; no keyboard. */
    uint8_t raw_axes[6]; /* Raw GC bytes, valid only when raw_connected. */
} PcControllerPreview;

/* Launcher/main thread only. SDL's ordinary event pump owns discovery and
 * updates; call read after aurora_update. No PADInit or generic poll worker. */
void pc_controller_preview_begin(void);
void pc_controller_preview_read(PcControllerPreview out[4]);
/* On game launch, retain the one raw reader and its calibrated origins for
 * pc_input_poll_init. On cancel, join it before the normal SDL shutdown. */
void pc_controller_preview_end(bool entering_game);

#ifdef __cplusplus
}
#endif
#endif
