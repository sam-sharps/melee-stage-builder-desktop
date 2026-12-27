// Exercise the actual launcher polling logic without a physical USB adapter.
#include "native_chrome.h"
#include <cassert>
#include <cstdlib>
#include <cstdint>
enum : unsigned {
    PAD_BUTTON_UP = 1, PAD_BUTTON_DOWN = 2, PAD_BUTTON_LEFT = 4, PAD_BUTTON_RIGHT = 8,
    PAD_BUTTON_A = 16, PAD_BUTTON_B = 32, PAD_BUTTON_START = 64,
    PAD_TRIGGER_L = 128, PAD_TRIGGER_R = 256, SDL_WINDOW_INPUT_FOCUS = 512
};
static unsigned SDL_GetWindowFlags(unsigned flags) { return flags; }
struct PcControllerPreview {
    bool connected = false, raw_connected = false;
    struct { unsigned button = 0; int stickX = 0, stickY = 0, triggerLeft = 0, triggerRight = 0; } status;
};
struct Launcher {
    bool navigation_armed = false, controller_testing = false;
    unsigned navigation_held = 0, window = SDL_WINDOW_INPUT_FOCUS, home = 0;
    uint64_t repeat_at = 0;
    struct {
        bool open = false, starting = false;
        unsigned sent = 0;
        PcStudioAction last = PC_STUDIO_RESUMED;
        bool browsing() const { return open || starting; }
        bool embedded() const { return open; }
        void send_action(PcStudioAction a) { ++sent; last = a; }
    } studio;
    void activate_focus() { ++home; }
    void focus_step(int) { ++home; }
    void horizontal(int) { ++home; }
    void back() { ++home; }
    // NATIVE_ACTIONS
};

int main() {
    Launcher app;
    PcControllerPreview pads[4]{};
    auto& player = pads[2];
    auto& input = player.status;
    player.connected = player.raw_connected = true;
    app.controller_navigation(pads, 0);
    input.button = PAD_BUTTON_A;
    app.controller_navigation(pads, 1);
    assert(app.home == 1);
    app.studio.starting = true;
    app.controller_navigation(pads, 2);
    app.studio.open = true;
    app.controller_navigation(pads, 3);
    assert(app.studio.sent == 0); // Holding A must not open a stage too.
    input.button = 0;
    app.controller_navigation(pads, 4);
    player.raw_connected = false; // an ordinary gamepad in a WebView
    input.stickX = 12;
    app.controller_navigation(pads, 5);
    assert(app.studio.sent == 0);
    input.stickX = -90;
    app.controller_navigation(pads, 6);
    app.controller_navigation(pads, 10);
    assert(app.studio.sent == 1 && app.studio.last == PC_STUDIO_LEFT);
    app.controller_navigation(pads, 400);
    assert(app.studio.sent == 2);
    input.stickX = 0;
    input.triggerRight = 250;
    app.controller_navigation(pads, 401);
    assert(app.studio.last == PC_STUDIO_NEXT);
    input.button = PAD_BUTTON_B;
    app.controller_navigation(pads, 402);
    assert(app.studio.last == PC_STUDIO_BACK && app.home == 1);
    app.studio.starting = app.studio.open = false;
    player.raw_connected = true;
    app.controller_testing = true;
    input.button = PAD_BUTTON_A;
    app.controller_navigation(pads, 403);
    app.controller_testing = false;
    app.controller_navigation(pads, 404);
    assert(app.home == 1);
    input.button = input.triggerRight = 0;
    app.controller_navigation(pads, 405);
    app.window = 0;
    input.button = PAD_BUTTON_START;
    app.controller_navigation(pads, 406);
    assert(app.home == 1 && app.studio.sent == 4);
}
