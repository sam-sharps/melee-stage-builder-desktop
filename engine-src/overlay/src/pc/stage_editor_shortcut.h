#pragma once
#include <SDL3/SDL_keyboard.h>

enum { PC_HISTORY_PASS, PC_HISTORY_CONSUME, PC_HISTORY_UNDO, PC_HISTORY_REDO };

/* Reserve the desktop editing modifier only while the editable canvas owns
 * keyboard input. The caller consumes the key before game-pad sampling. */
static inline int pc_stage_history_shortcut(SDL_Scancode key, SDL_Keymod mods, bool mac)
{
    if (mac ? (key == SDL_SCANCODE_LGUI || key == SDL_SCANCODE_RGUI)
            : (key == SDL_SCANCODE_LCTRL || key == SDL_SCANCODE_RCTRL)) return PC_HISTORY_CONSUME;
    if (!(mods & (mac ? SDL_KMOD_GUI : SDL_KMOD_CTRL)) || (mods & SDL_KMOD_ALT)) return PC_HISTORY_PASS;
    if (key == SDL_SCANCODE_LSHIFT || key == SDL_SCANCODE_RSHIFT) return PC_HISTORY_CONSUME;
    if (key == SDL_SCANCODE_Z) return (mods & SDL_KMOD_SHIFT) ? PC_HISTORY_REDO : PC_HISTORY_UNDO;
    if (!mac && key == SDL_SCANCODE_Y) return PC_HISTORY_REDO;
    return PC_HISTORY_PASS;
}
