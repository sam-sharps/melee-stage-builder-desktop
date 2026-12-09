/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "pc/controller_preview.h"
#include "pc/input_poll.h"
#include "pc/pc.h"

#include <aurora/pad.hpp>
#include <SDL3/SDL_gamepad.h>
#include <cstdio>

namespace {
bool active = false;
}

void pc_controller_preview_begin(void) {
    if (active || pc_input_poll_is_running()) return;
    active = true;
    // Reuse the normal report reader. Starting the generic polling worker
    // here would initialize gameplay history and add unnecessary idle work.
    pc_gcadapter_start();
}

void pc_controller_preview_read(PcControllerPreview out[4]) {
    if (out == nullptr) return;
    PcGCAdapterConnection adapter{};
    if (active) pc_gcadapter_connection(&adapter);
    for (unsigned port = 0; port < 4; ++port) {
        auto& pad = out[port];
        pad = {};
        pad.status.err = PAD_ERR_NO_CONTROLLER;
        if (!active || pc_input_poll_is_running()) continue;
        pad.raw_adapter_open = adapter.opened;
        PADStatus raw{};
        pad.raw_connected = pc_gcadapter_status(port, &raw);
        if (pad.raw_connected) pc_gcadapter_raw(port, pad.raw_axes, &pad.wireless);
        const auto index = PADGetIndexForPort(port);
        auto* device = index < 0 ? nullptr : PADGetSDLGamepadForIndex(index);
        pad.sdl_connected = device != nullptr && SDL_GamepadConnected(device);
        pad.connected = aurora::pad::read_controller_preview(port, pad.status,
                                                             pad.raw_connected ? &raw : nullptr);
        const char* name = nullptr;
        if (pad.sdl_connected) {
            pad.sdl_instance = SDL_GetGamepadID(device);
            pad.haybox_profile = PADIsHayBoxProfile(port);
            name = SDL_GetGamepadName(device);
        }
        const char* raw_name = pad.wireless ? "Wireless GameCube controller" : "GameCube controller";
        if (pad.raw_connected && pad.sdl_connected) {
            std::snprintf(pad.name, sizeof pad.name, "%s + %s", raw_name, name ? name : "Controller");
        } else if (pad.raw_connected) {
            std::snprintf(pad.name, sizeof pad.name, "%s", raw_name);
        } else if (pad.sdl_connected) {
            std::snprintf(pad.name, sizeof pad.name, "%s", name ? name : "Controller");
        }
    }
}

void pc_controller_preview_end(bool entering_game) {
    if (!active) return;
    active = false;
    // Preserve raw origins across the launcher/game transition, including a
    // stick held while Play is selected. pc_input_poll_init's start is
    // idempotent and pc_input_poll_shutdown owns the eventual join.
    if (!entering_game && !pc_input_poll_is_running()) pc_gcadapter_shutdown();
}
