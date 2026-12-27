/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef PC_STAGE_EDITOR_UI_H
#define PC_STAGE_EDITOR_UI_H
#include <SDL3/SDL_events.h>
#include <filesystem>

/* The desktop stage editor's panels. They draw over the stage and send the same
 * commands as the keyboard; the game owns every edit (grcustomeditdesktop.h). */
namespace stage_editor_ui {
void init(SDL_Window* window, const std::filesystem::path& resources);
/* True when a panel or a shortcut used the event. */
bool event(const SDL_Event& event);
struct Layout {
    float density;        // Pixels per point, including the user's interface size.
    float top;            // Pixels already covered by the window's own toolbar.
    bool hidden;          // Another screen covers the stage.
    bool library_button;  // The window has no toolbar of its own to go back with.
};
void update(const Layout& layout);
void toggle_help();
void notify(const char* message);
void hide();
}  // namespace stage_editor_ui
#endif
