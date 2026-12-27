#include "match_health.h"
#include <cassert>
#include <string>

namespace Rml {
enum class ModalFlag { None };
enum class FocusFlag { None };
}
struct Counter {
    std::string text, details;
    bool visible = false;
    bool IsVisible() const { return visible; }
    void Show(Rml::ModalFlag, Rml::FocusFlag) { visible = true; }
    void Hide() { visible = false; }
    Counter* GetElementById(std::string id) { assert(id == "health-count"); return this; }
    void SetInnerRML(const std::string& value) { details = value; }
} counter;
struct {
    void* window = nullptr;
    float chrome_density = 1;
    bool chrome_visible = false;
    bool open = false, diagnostics_open = false, quality_interacting = false, pad_devices_changed = false;
    Counter* counter = &::counter;
    Counter* document = nullptr;
    uint64_t last_fps = 0, last_network_status = 0;
    void native_actions() {}
    void update_chrome() {}
    void update_quality() {}
    void refresh_bindings() {}
    void refresh_sidebar() {}
    void poll_binding() {}
} port_menu;
namespace stage_editor_ui {
struct Layout { float density, top; bool hidden, library_button; };
void update(const Layout&) {}
}
bool window_fullscreen(void*) { return false; }
struct { bool fps = false, match_health_hud = false; } prefs;
PcMatchHealthSnapshot local{};
bool connected = false;
int ping = 125;
uint64_t now = 10;
uint64_t SDL_GetTicks() { return now; }
unsigned pending_pipelines() { return 0; }
float aurora_get_fps() { return 60.0f; }
void pc_match_health_get(PcMatchHealthSnapshot* out) { *out = local; }
bool pc_match_health_peer(PcMatchHealthSnapshot*, uint64_t*) { return false; }
bool pc_net_stats(int* ms, int*, unsigned*) { *ms = ping; return connected; }
void refresh_network_status(Counter*) {}
void document_text(Counter* c, std::string id, const std::string& value) {
    assert(id == "count"); c->text = value;
}

// INSTALLED MENU UPDATE

int main() {
    local.flags = PC_MATCH_HEALTH_ACTIVE | PC_MATCH_HEALTH_HAS_MATCH;
    pc_menu_update();
    assert(!counter.visible); // Local play
    connected = true;
    pc_menu_update();
    assert(counter.visible && counter.text == "Ping 125 ms" && counter.details.empty());
    now += 600; ping = 137;
    pc_menu_update();
    assert(counter.text == "Ping 137 ms");
    local.flags = PC_MATCH_HEALTH_HAS_MATCH;
    pc_menu_update();
    assert(!counter.visible); // Results and next stage picker
    local.flags |= PC_MATCH_HEALTH_ACTIVE;
    port_menu.quality_interacting = true;
    pc_menu_update();
    assert(!counter.visible);
    port_menu.quality_interacting = false;
    prefs.fps = prefs.match_health_hud = true;
    pc_menu_update();
    assert(counter.visible && counter.text == "Ping 137 ms · 60 FPS");
    assert(counter.details.find("rollbacks") != std::string::npos);
}
