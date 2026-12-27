/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "launcher.h"
#include "controller_preview.h"
#include "textures.h"
#include "widescreen.h"
#include "launcher_data.hpp"
#include "discfont.h"
#include "version.hpp"
#include "net_match.h"
#include "net.h"
#include "port_mapping.h"
#include "custom_stage.h"
#include "pc.h"
#include "flight_recorder.h"
#include "match_health.h"
#include "quality_ui.hpp"
#include "native_chrome.h"
#include "stage_photo.h"
#include "stage_photo_jobs.h"
#include "android_hooks.h"
#include <RmlUi/Core/Elements/ElementFormControl.h>
#include <RmlUi/Core/Elements/ElementFormControlSelect.h>
#include <charconv>
#include <aurora/dvd.h>
#include <aurora/event.h>
#include <aurora/gfx.h>
#include <aurora/rmlui.hpp>
#include <aurora/input.hpp>
/* TargetConditionals.h defines TARGET_OS_IPHONE on macOS too, as 0, so this
 * has to test its value: defined() alone pulled the iOS-only dialog into the
 * macOS build and left the link short a symbol. */
#if defined(__APPLE__)
#include <TargetConditionals.h>
#endif
#if defined(__APPLE__) && TARGET_OS_IPHONE
#include "ios_dialog.h"
#endif
#include <RmlUi/Core.h>
#include <SDL3/SDL.h>
#include <algorithm>
#include <atomic>
#include <chrono>
#include <random>
#include <cstdlib>
#include <future>
#include <memory>
#include <mutex>
#include <sys/stat.h>
#include <vector>
#include <thread>
#include <cerrno>
#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <shlobj.h>
#elif defined(__APPLE__)
#include <mach-o/dyld.h>
#include <signal.h>
#include <unistd.h>
#elif defined(__linux__)
#include <signal.h>
#include <unistd.h>
#else
#include <unistd.h>
#endif

#include <utility>
#include "stage_studio.hpp"
#include "stage_editor_ui.h"
#include <melee/gr/grcustomeditdesktop.h>
#include "pc/file_cache.h"
#include "pc/input_poll.h"

extern "C" void grCustomLiveEditorRequest(uint32_t preferred_id, bool choose_stage);
extern "C" bool grCustomLiveEditorIsActive(void);
extern "C" void grCustomLiveEditorClear(void);
extern "C" void pc_stage_note_device(const SDL_Event* event);
static bool load_stage_graphics(const std::filesystem::path& profile) {
    const auto retail = stage_studio::read_line(profile / "retail-iso.txt");
    const char* path = retail.empty() ? SDL_getenv("MELEE_STAGE_BUILDER_ISO") : retail.c_str();
    const auto cache = stage_studio::utf8(profile / "retail-graphics-v1.bin");
    return pc_load_disc_fonts(path, cache.c_str());
}

namespace {
std::atomic_bool live_edit_toggle{false};
std::atomic_bool live_edit_fighter{false};
std::atomic_bool live_edit_library{false};
launcher::Preferences prefs;
std::filesystem::path config_path;
std::string requested_asset_pack;
SDL_Window* app_window = nullptr;
bool return_to_connect = false;
bool return_home = false;
std::string preview_stage;
std::filesystem::path library_scratch;
int library_stage_index = -1;
bool library_play_first = false;
bool library_launch_failed = false;
bool preview_return_requested = false;
bool valid_editor_route(const std::string& route) {
    return !route.empty() && route.size() <= 1024 && route.find_first_not_of(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789/_-.~%") == std::string::npos;
}
bool fullscreen_key_held[2] = {};

bool window_fullscreen(SDL_Window* window) {
#ifdef __ANDROID__
    return prefs.fullscreen;
#else
    return window && (SDL_GetWindowFlags(window) & SDL_WINDOW_FULLSCREEN) != 0;
#endif
}
float host_chrome_scale(float display_scale, float ui_scale) {
    return (display_scale > 0.f ? display_scale : 1.f) *
        (ui_scale > 0.f ? ui_scale : 1.f);
}


void size_diagnostics_documents(Rml::ElementDocument* quality, Rml::ElementDocument* diagnostics,
                                float density, float toolbar_height, int view_width, int view_height) {
    // Launcher dp is the user's UI scale, not the monitor's pixel density.
    // New host overlays use em units, anchored to the same physical scale as
    // the toolbar, so Retina/Windows scaling enlarges text and hit targets.
    if (quality) {
        quality->SetProperty("font-size", std::to_string(12.f * density) + "px");
        quality->SetProperty("top", std::to_string(toolbar_height + 8.f * density) + "px");
        quality->SetProperty("right", std::to_string(8.f * density) + "px");
        quality->SetProperty("max-height", std::to_string(std::max(40.f, view_height - toolbar_height - 16.f * density)) + "px");
    }
    if (diagnostics) {
        diagnostics->SetProperty("font-size", std::to_string(14.f * density) + "px");
        if (auto* panel = diagnostics->GetElementById("diagnostics-panel")) {
            panel->SetProperty("top", std::to_string(toolbar_height + 4.f * density) + "px");
            panel->SetProperty("left", std::to_string(std::max(8.f * density,
                std::min(104.f * density, view_width - 300.f * density))) + "px");
        }
    }
}

bool set_fullscreen(SDL_Window* window, bool fullscreen) {
#ifdef __ANDROID__
    return pc_android_set_fullscreen(fullscreen);
#else
    return SDL_SetWindowFullscreen(window, fullscreen);
#endif
}
bool toggle_fullscreen(SDL_Window* window) {
    const bool next = !window_fullscreen(window);
    if (!set_fullscreen(window, next))
        return false;
    prefs.fullscreen = next;
    std::string error;
    if (!launcher::save_preferences(config_path, prefs, error))
        SDL_Log("Display preference: %s", error.c_str());
    return true;
}
void observe_display_event(const SDL_Event& event) {
    if (event.type != SDL_EVENT_WINDOW_ENTER_FULLSCREEN &&
        event.type != SDL_EVENT_WINDOW_LEAVE_FULLSCREEN)
        return;
    if (SDL_GetWindowFromEvent(&event) != app_window)
        return;
    const bool actual = window_fullscreen(app_window);
    if (prefs.fullscreen != actual) {
        prefs.fullscreen = actual;
        std::string error;
        if (!launcher::save_preferences(config_path, prefs, error))
            SDL_Log("Display preference: %s", error.c_str());
    }
}
bool fullscreen_shortcut(const aurora::input::InputEvent& event) {
    if (event.source.kind == aurora::input::InputSource::Kind::Keyboard &&
        event.payload.get_if<aurora::input::InputEvent::Cancelled>()) {
        fullscreen_key_held[0] = fullscreen_key_held[1] = false;
        return false;
    }
    const auto* key = event.payload.get_if<aurora::input::InputEvent::KeyChanged>();
    if (!key || (key->scancode != SDL_SCANCODE_RETURN && key->scancode != SDL_SCANCODE_KP_ENTER))
        return false;
    bool& held = fullscreen_key_held[key->scancode == SDL_SCANCODE_KP_ENTER];
    if (!key->pressed) {
        const bool consumed = held;
        held = false;
        return consumed;
    }
    int shortcut_modifiers = SDL_KMOD_ALT;
#if defined(__APPLE__) && !TARGET_OS_IPHONE
    shortcut_modifiers |= SDL_KMOD_GUI;
#endif
    if (!(key->modifiers & shortcut_modifiers) && !held)
        return false;
    pc_keyboard_suppress_key(key->scancode);
    if (!held && !key->repeat && !toggle_fullscreen(app_window))
        SDL_Log("Could not change display mode: %s", SDL_GetError());
    held = true;
    return true;
}
bool text_input_shortcut(const aurora::input::InputEvent& event) {
#if defined(__APPLE__) && !TARGET_OS_IPHONE
    static unsigned held = 0;
    if (event.source.kind == aurora::input::InputSource::Kind::Keyboard &&
        event.payload.get_if<aurora::input::InputEvent::Cancelled>()) {
        held = 0;
        return false;
    }
    const auto* key = event.payload.get_if<aurora::input::InputEvent::KeyChanged>();
    if (!key) return false;
    Rml::Input::KeyIdentifier identifier;
    unsigned bit;
    switch (key->scancode) {
    case SDL_SCANCODE_A: identifier = Rml::Input::KI_A; bit = 1; break;
    case SDL_SCANCODE_C: identifier = Rml::Input::KI_C; bit = 2; break;
    case SDL_SCANCODE_X: identifier = Rml::Input::KI_X; bit = 4; break;
    case SDL_SCANCODE_V: identifier = Rml::Input::KI_V; bit = 8; break;
    default: return false;
    }
    auto* context = aurora::rmlui::get_context();
    if (!key->pressed) {
        if (!(held & bit)) return false;
        held &= ~bit;
        if (context) context->ProcessKeyUp(identifier, Rml::Input::KM_CTRL);
        return true;
    }
    auto* focus = context ? context->GetFocusElement() : nullptr;
    const bool text = focus && focus->IsVisible(true) &&
        (focus->GetTagName() == "textarea" || (focus->GetTagName() == "input" &&
         (focus->GetAttribute<Rml::String>("type", "text") == "text" ||
          focus->GetAttribute<Rml::String>("type", "text") == "password")));
    if (!(key->modifiers & SDL_KMOD_GUI) || !text) return (held & bit) != 0;
    // RmlUi's text widget uses Ctrl for editing even on macOS. Translate
    // only these focused text actions, before UI/game input sees the key.
    held |= bit;
    pc_keyboard_suppress_key(key->scancode);
    context->ProcessKeyDown(identifier, Rml::Input::KM_CTRL |
        ((key->modifiers & SDL_KMOD_SHIFT) ? Rml::Input::KM_SHIFT : 0));
    return true;
#else
    (void)event;
    return false;
#endif
}

// A new process gives the console runtime a clean heap, globals and session.
// Its entry point waits for this process to finish the ordinary shutdown path.
std::string executable_path() {
#if defined(_WIN32)
    std::vector<wchar_t> path(32768);
    const DWORD size = GetModuleFileNameW(nullptr, path.data(), DWORD(path.size()));
    if (!size || size >= path.size()) return {};
    const auto utf8 = std::filesystem::path(path.data()).u8string();
    return {utf8.begin(), utf8.end()};
#elif defined(__APPLE__) && !TARGET_OS_IPHONE
    uint32_t size = 0;
    _NSGetExecutablePath(nullptr, &size);
    std::vector<char> path(size);
    if (_NSGetExecutablePath(path.data(), &size) != 0) return {};
    return std::filesystem::canonical(path.data()).string();
#elif defined(__linux__) && !defined(__ANDROID__)
    std::vector<char> path(32768);
    const auto size = readlink("/proc/self/exe", path.data(), path.size() - 1);
    return size > 0 ? std::string(path.data(), size) : std::string();
#else
    return {};
#endif
}
bool restart_environment_key(const std::string& key) {
    return key == "MELEE_NET" || key == "MELEE_SEED" ||
        key.rfind("MELEE_NET_", 0) == 0 || key.rfind("MELEE_LAN_", 0) == 0 ||
        key == "MELEE_BOOT_SCENE" || key == "MELEE_DEBUG_VS" ||
        key.rfind("MELEE_DEBUG_VS_", 0) == 0 || key == "MELEE_INSTANT_WIN" ||
        key == "MELEE_CLASSIC_STAGE_OVERRIDE" || key == "MELEE_CLASSIC_TEAM" ||
        key == "MELEE_ENV_FILE" || key == "MELEE_KEY_FIFO" ||
        key == "MELEE_EXIT_AFTER_FRAMES" || key == "MELEE_EXIT_AFTER_PRESENTS" ||
        key == "MELEE_INPUT_TRACE" || key == "MELEE_EVENT_PROBE" ||
        key == "MELEE_GENERIC_IDLE_POLL";
}
bool reopen_launcher(std::string& error, bool connect) {
    try {
        const auto executable = executable_path();
        if (executable.empty()) {
            error = "Returning to Home is unavailable on this platform.";
            return false;
        }
#if defined(_WIN32)
        const auto parent = std::to_string(GetCurrentProcessId());
#else
        const auto parent = std::to_string(getpid());
#endif
        SDL_Environment* environment = SDL_CreateEnvironment(true);
        if (!environment) { error = SDL_GetError(); return false; }
        if (char** entries = SDL_GetEnvironmentVariables(environment)) {
            for (char** entry = entries; *entry; ++entry) {
                const std::string value(*entry);
                const auto key = value.substr(0, value.find('='));
                if (restart_environment_key(key))
                    SDL_UnsetEnvironmentVariable(environment, key.c_str());
            }
            SDL_free(entries);
        }
        SDL_UnsetEnvironmentVariable(environment, "MELEE_STUDIO_RETURN_STAGE");
        const char* args[] = {executable.c_str(), "--no-card", connect ? "--return-to-connect" : "--return-home",
            "--wait-for-parent", parent.c_str(), nullptr};
        const auto properties = SDL_CreateProperties();
        SDL_SetPointerProperty(properties, SDL_PROP_PROCESS_CREATE_ARGS_POINTER, const_cast<char**>(args));
        SDL_SetPointerProperty(properties, SDL_PROP_PROCESS_CREATE_ENVIRONMENT_POINTER, environment);
        SDL_SetBooleanProperty(properties, SDL_PROP_PROCESS_CREATE_BACKGROUND_BOOLEAN, true);
        SDL_Process* process = SDL_CreateProcessWithProperties(properties);
        if (!process) error = SDL_GetError();
        SDL_DestroyProperties(properties);
        SDL_DestroyEnvironment(environment);
        if (!process) return false;
        SDL_DestroyProcess(process); // detached child; never terminates it
        return true;
    } catch (const std::exception& exception) {
        error = exception.what();
        return false;
    }
}
bool reopen_connect(std::string& error) { return reopen_launcher(error, true); }
bool reopen_home(std::string& error) { return reopen_launcher(error, false); }
const char* display_mode() {
#ifdef __ANDROID__
    return prefs.fullscreen ? "Fullscreen" : "System bars shown";
#else
    return prefs.fullscreen ? "Fullscreen" : "Windowed";
#endif
}

/* Global host shortcuts precede focused UI controls. Aurora owns the sole
 * RmlUi dispatch layer; forwarding here again would deliver ordinary input
 * twice and let a focused control consume Alt+Enter before the host sees it. */
void ensure_host_shortcut_layer() {
    static aurora::input::LayerId layer = aurora::input::kInvalidLayerId;
    if (layer != aurora::input::kInvalidLayerId)
        return;
    layer = aurora::input::register_layer({
        .label = "melee.shortcuts",
        .priority = aurora::input::kImGuiLayerPriority + 1,
        .onEvent =
            [](const aurora::input::InputEvent& event, void*) {
                return (fullscreen_shortcut(event) || text_input_shortcut(event)) ?
                           aurora::input::EventResult::Consume :
                           aurora::input::EventResult::Pass;
            },
    });
}

void document_text(Rml::ElementDocument* doc, const char* id, const std::string& value) {
    if (auto* e = doc->GetElementById(id)) {
        e->SetInnerRML("");
        e->AppendChild(doc->CreateTextNode(value));
    }
}
bool focus_connection_port(Rml::ElementDocument* doc) {
    // Show/SetClass do not lay out newly visible settings immediately.
    doc->GetContext()->Update();
    auto* port = doc->GetElementById("direct-local-port");
    if (!port || !port->IsVisible(true)) return false;
    port->Focus();
    port->ScrollIntoView();
    return doc->GetContext()->GetFocusElement() == port;
}
std::string health_ms(uint64_t ns) {
    char text[48];
    std::snprintf(text, sizeof(text), "%.1f ms", double(ns)/1000000.0);
    return text;
}
void refresh_health_player(Rml::ElementDocument* doc, const char* prefix,
                          const PcMatchHealthSnapshot& s) {
    const auto text = [&](const char* suffix, const std::string& value) {
        const std::string id = std::string(prefix) + suffix;
        document_text(doc, id.c_str(), value);
    };
    text("pauses", "Pauses " + std::to_string(s.pauses) + " · " + health_ms(s.pause_ns) + " total" +
        ((s.flags & PC_MATCH_HEALTH_PAUSED) ? " · PAUSED" : ""));
    text("rollbacks", "Rollbacks " + std::to_string(s.rollbacks) + " · depth " + std::to_string(s.max_depth) +
        " · catch-up " + std::to_string(s.catchup_ticks));
    text("images", "Late frames " + std::to_string(s.late_images) + " · skipped slots ~" + std::to_string(s.missed_slots));
    text("work", (s.work_frames && !s.max_cpu_ns ? "CPU timing unavailable" :
        "CPU overruns " + std::to_string(s.cpu_overruns) + " (max " + health_ms(s.max_cpu_ns) + ")") +
        " · slow work " + std::to_string(s.wall_overruns) + " (max " + health_ms(s.max_work_ns) + ")");
    text("input", "Input gaps " + std::to_string(s.input_gaps) + " · history overflows " +
        std::to_string(s.history_overflows) + " · diagnostic drops " + std::to_string(s.diagnostic_drops));
    if (!(s.flags & PC_MATCH_HEALTH_PROBE_ENABLED)) {
        text("probe", "Internet check: off"); text("probe-loss", "");
    } else if (!s.probe_successes) {
        text("probe", "Internet check: waiting");
        text("probe-loss", "Timeouts " + std::to_string(s.probe_timeouts) + " · errors " + std::to_string(s.probe_errors));
    } else {
        text("probe", "Internet latency " + health_ms(uint64_t(s.probe_last_us)*1000) +
            " · baseline " + health_ms(uint64_t(s.probe_baseline_us)*1000));
        text("probe-loss", "Spikes " + std::to_string(s.probe_spikes) + " · timeouts " +
            std::to_string(s.probe_timeouts) + "/" + std::to_string(s.probe_attempts) +
            " · errors " + std::to_string(s.probe_errors) +
            (s.probe_age_ns > 6000000000ull ? " · stale" : ""));
    }
}
void refresh_match_health(Rml::ElementDocument* doc) {
    PcMatchHealthSnapshot local{}, remote{};
    pc_match_health_get(&local);
    const bool has_match = local.flags & PC_MATCH_HEALTH_HAS_MATCH;
    std::string state = !has_match ? "Start a match to record its health." :
        (local.flags & PC_MATCH_HEALTH_ACTIVE) ? "Current match" : "Last match";
    if (local.flags & PC_MATCH_HEALTH_PAUSED)
        state += " · Paused: " + std::string(pc_match_health_pause_name(local.pause_reason));
    if (local.input_gaps || local.history_overflows || local.diagnostic_drops)
        state += " · Timing evidence incomplete";
    if (local.flags & PC_MATCH_HEALTH_REPORT_FAILED) state += " · Summary recording unavailable";
    document_text(doc, "health-state", state);
    refresh_health_player(doc, "health-local-", local);
    uint64_t age = 0;
    if (pc_match_health_peer(&remote, &age)) {
        refresh_health_player(doc, "health-peer-", remote);
        document_text(doc, "health-peer-age", age > 5000000000ull ?
            "Friend statistics are stale (" + std::to_string(age/1000000000ull) + " seconds old)." :
            "Friend statistics received recently.");
    } else {
        for (const char* suffix : {"pauses", "rollbacks", "images", "work", "input", "probe", "probe-loss"}) {
            const std::string id = std::string("health-peer-") + suffix;
            document_text(doc, id.c_str(), "—");
        }
        document_text(doc, "health-peer-age", "Waiting for this match's friend statistics.");
    }
    PcHealthQualitySnapshot quality{}, peer_quality{};
    uint64_t quality_peer_age = 0;
    pc_match_health_quality(prefs.quality_window, &quality);
    const bool has_quality_peer = pc_match_health_quality_peer(prefs.quality_window, &peer_quality, &quality_peer_age);
    const auto quality_view = quality_ui::make(quality, peer_quality, has_quality_peer, quality_peer_age);
    document_text(doc, "quality-history-summary", quality_view.summary);
    document_text(doc, "quality-pause-association", quality_view.association);
    document_text(doc, "quality-sample-coverage", quality_view.coverage);
    document_text(doc, "connection-quality-hud", prefs.connection_quality_hud ? "On" : "Off");
    document_text(doc, "quality-window", quality_ui::window_name(prefs.quality_window));
    document_text(doc, "match-health-hud", prefs.match_health_hud ? "On" : "Off");
    document_text(doc, "google-probe", pc_match_health_probe_enabled() ? "On" : "Off");
}
void refresh_recorder(Rml::ElementDocument* doc) {
    char status[256];
    pc_flight_recorder_status(status, sizeof(status));
    document_text(doc, "flight-recorder", pc_flight_recorder_enabled() ? "On" : "Off");
    document_text(doc, "recorder-status", status);
}
bool open_recordings() {
    const char* directory = pc_flight_recorder_directory();
    if (!directory || !*directory)
        return false;
    std::string path = std::filesystem::path(directory).generic_string();
    std::string uri = path.front() == '/' ? "file://" : "file:///";
    static constexpr char hex[] = "0123456789ABCDEF";
    for (unsigned char c : path) {
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
            (c >= '0' && c <= '9') || c == '/' || c == ':' ||
            c == '.' || c == '_' || c == '-' || c == '~')
            uri += char(c);
        else {
            uri += '%'; uri += hex[c >> 4]; uri += hex[c & 15];
        }
    }
    return SDL_OpenURL(uri.c_str());
}
std::string adapter_status_text(const PcGCAdapterConnection& adapter, bool game_running) {
    if (!adapter.enabled || !game_running) return "";
    if (!adapter.opened) return "GameCube adapter not connected";
    std::string ports;
    for (int port = 0; port < 4; ++port) {
        if (adapter.connected[port]) {
            if (!ports.empty())
                ports += ", ";
            ports += std::to_string(port + 1);
        }
    }
    return ports.empty() ? "GameCube adapter: no controllers" :
        "GameCube adapter: ports " + ports;
}
void refresh_host_mapping(Rml::ElementDocument* doc) {
    PcPortMappingStatus mapping{};
    pc_port_mapping_get(&mapping);
    PcNetStatus net{};
    pc_net_get_status(&net);
    const bool active = mapping.state != PC_PORT_MAPPING_IDLE;
    const bool failed = mapping.state == PC_PORT_MAPPING_FAILED;
    if (auto* card = doc->GetElementById("host-mapping")) {
        card->SetClass("visible", active);
        card->SetClass("failed", failed);
        card->SetClass("mapped", mapping.state == PC_PORT_MAPPING_MAPPED);
    }
    const char* title = "Opening port with UPnP…";
    if (failed) title = "UPnP could not open the port";
    else if (mapping.state == PC_PORT_MAPPING_MAPPED)
        title = net.connected ? "Port opened" : "Port opened · Waiting for friend";
    document_text(doc, "host-mapping-state", title);
    document_text(doc, "host-mapping-message", failed ? mapping.message :
        mapping.state == PC_PORT_MAPPING_MAPPED ? "Share this address with your friend." :
        "Looking for your router…");
    document_text(doc, "host-mapping-help", failed ?
        (doc->IsClassSet("port-menu") ? "Choose Change port to use your manually forwarded port." :
         "Enter your manually forwarded port below, then host again.") : "");
    const bool shareable = active && mapping.public_address && mapping.address[0];
    const std::string address = shareable ? mapping.address : "Public address unavailable";
    document_text(doc, "host-public-address", address);
    if (auto* button = doc->GetElementById("host-copy-address")) {
        if (button->GetAttribute<Rml::String>("data-address", "") != address) {
            button->SetAttribute("data-address", address);
            document_text(doc, "host-copy-address", "Copy");
        }
        button->SetPseudoClass("disabled", !shareable);
        button->SetProperty("focus", shareable ? "auto" : "none");
        button->SetProperty("tab-index", shareable ? "auto" : "none");
        if (!shareable) button->Blur();
    }
    document_text(doc, "host-local-port", std::to_string(net.local_port > 0 ? net.local_port : prefs.direct_local_port));
}
bool copy_host_address(Rml::ElementDocument* doc, const Rml::String& id) {
    if (id != "host-copy-address") return false;
    // Re-read the snapshot: an expired/canceled mapping must not leave a stale
    // address available through keyboard or controller activation.
    PcPortMappingStatus mapping{};
    pc_port_mapping_get(&mapping);
    if (mapping.state != PC_PORT_MAPPING_IDLE && mapping.public_address && mapping.address[0])
        document_text(doc, "host-copy-address", SDL_SetClipboardText(mapping.address) ? "Copied" : "Copy failed");
    return true;
}
bool configure_direct_connection(Rml::ElementDocument* doc, bool host, std::string& error) {
    const auto value = [doc](const char* id) {
        auto* e = dynamic_cast<Rml::ElementFormControl*>(doc->GetElementById(id));
        return e ? e->GetValue() : Rml::String();
    };
    int local_port, remote_port = 0;
    if (!launcher::parse_direct_port(value("direct-local-port"), local_port)) {
        error = "Enter a local UDP port from 1 to 65535.";
        doc->GetElementById("direct-local-port")->Focus();
        return false;
    }
    auto peer = value("direct-host");
    auto remote_text = value("direct-remote-port");
    if (!host) {
        const auto separator = peer.rfind(':');
        if (separator != Rml::String::npos) {
            remote_text = peer.substr(separator + 1);
            peer.resize(separator);
        }
    }
    if (!host && (!launcher::valid_direct_host(peer) ||
            !launcher::parse_direct_port(remote_text, remote_port))) {
        error = "Paste your friend's address, or enter an IPv4 address / hostname and port from 1 to 65535.";
        doc->GetElementById("direct-host")->Focus();
        return false;
    }
    const bool ready = host ? pc_net_host(local_port, prefs.net_delay) :
        pc_net_join(peer.c_str(), remote_port, local_port, prefs.net_delay);
    if (!ready) {
        error = "Could not configure the connection. Check the address and ports.";
        return false;
    }
    prefs.direct_local_port = local_port;
    if (!host) {
        prefs.direct_host = peer;
        prefs.direct_remote_port = remote_port;
        if (auto* e = dynamic_cast<Rml::ElementFormControl*>(doc->GetElementById("direct-host")))
            e->SetValue(peer);
        if (auto* e = dynamic_cast<Rml::ElementFormControl*>(doc->GetElementById("direct-remote-port")))
            e->SetValue(std::to_string(remote_port));
    }
    return true;
}
void refresh_network_status(Rml::ElementDocument* doc) {
    refresh_host_mapping(doc);
    refresh_recorder(doc);
    refresh_match_health(doc);
    PcGCAdapterConnection adapter{};
    pc_gcadapter_connection(&adapter);
    document_text(doc, "gc-adapter-status", adapter_status_text(adapter, doc->IsClassSet("port-menu")));

    PcNetStatus state{};
    pc_net_get_status(&state);
    for (const char* id : {"net-status", "debug-status"})
        document_text(doc, id, state.status[0] ? state.status : "Offline");
    document_text(doc, "net-peer", state.peer[0] ? state.peer : "No peer connected");
    document_text(doc, "net-ping", state.connected ? std::to_string(state.ping_ms) + " ms" : "—");
    document_text(doc, "net-current-delay", state.active ? std::to_string(state.input_delay) + " frames" : "—");
    document_text(doc, "net-fight-delay", state.active ? std::to_string(state.fixed_fight_delay) + " frames" : "—");
    document_text(doc, "net-rollbacks", std::to_string(state.rollbacks));
    document_text(doc, "net-depth", std::to_string(state.max_rollback_depth) + " frames");
}
void refresh_online(Rml::ElementDocument* doc) {
    for (const auto& pair : {std::pair{"direct-host", prefs.direct_host},
             std::pair{"direct-local-port", std::to_string(prefs.direct_local_port)},
             std::pair{"direct-remote-port", std::to_string(prefs.direct_remote_port)}}) {
        if (auto* e = dynamic_cast<Rml::ElementFormControl*>(doc->GetElementById(pair.first)))
            e->SetValue(pair.second);
    }
    document_text(doc, "net-delay", std::to_string(prefs.net_delay) + " frames");
    for (const auto& pair : {std::pair{"net-latency", prefs.simulated_latency_ms},
             std::pair{"net-jitter", prefs.simulated_jitter_ms}}) {
        if (auto* e = doc->GetElementById(pair.first))
            e->SetAttribute("value", pair.second);
        document_text(doc, (std::string(pair.first) + "-val").c_str(), std::to_string(pair.second) + " ms");
    }
    refresh_network_status(doc);
}
bool change_online(Rml::Event& event) {
    auto* target = event.GetTargetElement();
    if (!target)
        return false;
    const auto id = target->GetId();
    const auto value = event.GetParameter<Rml::String>("value", "");
    if (id == "direct-host") {
        if (launcher::valid_direct_host(value))
            prefs.direct_host = value;
        return true;
    }
    if (id == "direct-local-port" || id == "direct-remote-port") {
        int port;
        if (launcher::parse_direct_port(value, port))
            (id == "direct-local-port" ? prefs.direct_local_port : prefs.direct_remote_port) = port;
        return true;
    }
    return false;
}
bool set_network_simulation(const Rml::String& id, int value) {
    if (id == "net-latency")
        prefs.simulated_latency_ms = std::clamp(value, 0, 250);
    else if (id == "net-jitter")
        prefs.simulated_jitter_ms = std::clamp(value, 0, 100);
    else
        return false;
    pc_net_set_simulated_latency(prefs.simulated_latency_ms, prefs.simulated_jitter_ms);
    return true;
}
bool network_preset(const Rml::String& id) {
    if (id != "latency-off" && id != "latency-50" && id != "latency-100")
        return false;
    prefs.simulated_jitter_ms = 0;
    set_network_simulation("net-latency", id == "latency-off" ? 0 : id == "latency-50" ? 50 : 100);
    return true;
}

const char* filter_name(int mode) {
    // Mode 0 is the plain present blit -- no effect at all, so it is the
    // "off" setting; the bilinear filter it uses is just the scaler.
    static const char* const names[] = {"Off", "Area sampling", "CRT scanlines", "Vibrant"};
    return names[mode & 3];
}

const char* backend_name(int mode) {
#if defined(__APPLE__)
    return "Metal";
#else
    static const char* const names[] = {"Auto", "Direct3D 12", "Vulkan", "Direct3D 11"};
    if (mode < 0 || mode > 3)
        return "Auto";
    return names[mode];
#endif
}

bool load_menu_fonts(const std::filesystem::path& resources) {
    if (!Rml::LoadFontFace((resources / "font.ttf").string(), true)) {
        SDL_Log("Menus: could not load font from %s", resources.c_str());
        return false;
    }
    Rml::LoadFontFace((resources / "font-bold.ttf").string());
    /* The menus' face (Noto Sans SemiCondensed, cut to Latin), with its
     * ExtraBold for the plates' names. Liberation covers what it lacks. */
    for (const char* face : {"menu.ttf", "menu-bold.ttf"})
        if (!Rml::LoadFontFace((resources / face).string()))
            SDL_Log("Menus: could not load %s", face);
    if (!Rml::LoadFontFace((resources / "menu-heavy.ttf").string(), false,
            static_cast<Rml::Style::FontWeight>(800)))
        SDL_Log("Menus: could not load menu-heavy.ttf");
    return true;
}

/* The two Direct3D entries only exist on Windows, so elsewhere the cycle goes
 * straight from Auto to Vulkan: offering a backend that can only ever fail
 * over leaves the button showing a label for something the run is not using.
 * ponytail: indices stay identical on every platform so the prefs file and
 * the BACKEND_* mapping below need no per-platform cases. */
int backend_next(int mode, int direction = 1) {
#if defined(_WIN32)
    return (mode + direction + 4) % 4;
#else
    return mode == 0 ? 2 : 0;
#endif
}

constexpr const char* tab_ids[] = {
    "tab-graphics", "tab-audio", "tab-cheats", "tab-controls", "tab-online", "tab-debug", "tab-launcher"};

template <size_t N>
int index_of(const char* const (&ids)[N], const Rml::String& id) {
    const auto it = std::find(std::begin(ids), std::end(ids), id);
    return it == std::end(ids) ? -1 : static_cast<int>(it - std::begin(ids));
}
std::string resolution_name(float scale) {
    return scale == 0 ? std::string("Auto") : std::to_string(int(scale)) + "x";
}

std::string identity(const std::string& path) {
    if (path.rfind("content://", 0) == 0)
        return path;
    struct stat s = {};
    if (stat(path.c_str(), &s) != 0)
        return {};
#ifdef _WIN32
    return std::to_string(s.st_dev) + ":" + std::to_string(s.st_ino) + ":" +
           std::to_string(s.st_size) + ":" + std::to_string(s.st_mtime) + ":" +
           std::to_string(s.st_ctime);
#elif defined(__APPLE__)
    return std::to_string(s.st_dev) + ":" + std::to_string(s.st_ino) + ":" +
           std::to_string(s.st_size) + ":" + std::to_string(s.st_mtimespec.tv_sec) + ":" +
           std::to_string(s.st_mtimespec.tv_nsec) + ":" + std::to_string(s.st_ctimespec.tv_sec) +
           ":" + std::to_string(s.st_ctimespec.tv_nsec);
#else
    return std::to_string(s.st_dev) + ":" + std::to_string(s.st_ino) + ":" +
           std::to_string(s.st_size) + ":" + std::to_string(s.st_mtim.tv_sec) + ":" +
           std::to_string(s.st_mtim.tv_nsec) + ":" + std::to_string(s.st_ctim.tv_sec) + ":" +
           std::to_string(s.st_ctim.tv_nsec);
#endif
}

// The native dialog can finish after the window closes. Its callback owns a
// shared state reference and never touches the document or SDL window.
struct DialogResult {
    std::mutex mutex;
    bool ready = false;
    std::string path, error;
};
void dialog_done(void* userdata, const char* const* files, int) {
    std::unique_ptr<std::shared_ptr<DialogResult>> owner(
        static_cast<std::shared_ptr<DialogResult>*>(userdata));
    std::lock_guard lock((*owner)->mutex);
    if (!files)
        (*owner)->error = SDL_GetError();
    else if (files[0])
        (*owner)->path = files[0];
    (*owner)->ready = true;
}

/* Build the known portable pipeline inventory before gameplay. Driver
 * programs remain device-specific; new, previously unseen effects can still
 * add configurations. Keep event handling responsive during preparation. */
static uint32_t pending_pipelines() {
    return aurora_wait_pipelines(0);
}

static std::string shader_preparation_text(uint32_t pending) {
    const char* action;
    switch (aurora_shader_preparation()) {
    case AURORA_SHADER_PREPARATION_FIRST_TIME:
#ifdef _WIN32
        action = "Preparing graphics for this PC (one-time setup)";
#else
        action = "Preparing graphics for this Mac (one-time setup)";
#endif
        break;
    case AURORA_SHADER_PREPARATION_RESTORE: action = "Loading saved graphics"; break;
    default: action = "Preparing graphics"; break;
    }
    return std::string(action) + " · " + std::to_string(pending) + " left";
}

/* The platform, as a class on the launcher's <body>: launcher.rcss hides
 * what it has no use for (.no-mobile: the window mode, the keyboard). */
#if defined(__ANDROID__) || (defined(__APPLE__) && TARGET_OS_IPHONE)
constexpr bool is_mobile = true;
#else
constexpr bool is_mobile = false;
#endif
/* Melee colours the menu frame after the entry under the cursor. */
constexpr const char* main_ids[] = {"setup-first", "library", "play", "connect", "open-pack", "show-pack", "asset-details", "asset-retry", "asset-next", "asset-back", "browse-stages", "pack-library", "settings", "quit", "controller-port-0", "controller-port-1", "controller-port-2", "controller-port-3", "controller-test", "repair-files"};

class Launcher final : public Rml::EventListener {
    SDL_Window* window;
    Rml::ElementDocument* document;
    std::shared_ptr<DialogResult> dialog;
    stage_studio::Session studio{config_path.parent_path(), window};
    std::string dialog_action;
    bool needs_iso_picker = false;
    std::string setup_action = "assets", setup_input, setup_iso;
    std::filesystem::path checking_dir, checked_dir;
    bool checking_install = false, play_after_check = false;
    size_t setup_issue_index = 0;
    uint64_t last_pack_check = 0, next_preview_check = 0;
    std::future<launcher::DiscInfo> inspection;
    std::future<launcher::Verification> verification;
    std::atomic_bool cancel{false};
    std::atomic_uint progress{0};
    std::string pending_path, verification_identity, selected_identity;
    bool supported = false, settings = false, quiet = false;
    bool connect_port_focus_pending = false;
    bool controller_testing = false, online_flow = false;
    int controller_port = 0;
    std::string controller_return_focus = "controller-test";
    std::string last_status;
    uint64_t last_identity_check = 0, last_axis = 0, last_axis_x = 0;
    unsigned last_progress = 101;
    std::vector<std::string> focus_ids;
    int result = -2, tab = 0;
    uint64_t last_network_status = 0;
    // Set once the player asks to play while the pipeline queue is still
    // draining: the game starts by itself when the queue empties, and a second
    // press starts it immediately.
    bool shaders_waited = false;
    bool console_view = false;
    uint32_t last_pending = 0, last_shader_pending = 0;
    // The settings row holding the focus, lit as Melee lights its options.
    Rml::Element* current_row = nullptr;
    // Where the pointer last moved, so only a real move steers the cursor.
    int pointer_x = -1, pointer_y = -1;

    Rml::Element* element(const char* id) {
        if (std::strcmp(id, "fullscreen") == 0) {
            auto* e = document->GetElementById("display");
            if (e)
                return e;
        }
        if (std::strcmp(id, "vsync") == 0) {
            auto* e = document->GetElementById("sync");
            if (e)
                return e;
        }
        return document->GetElementById(id);
    }
    void text(const char* id, const std::string& value) {
        auto* e = element(id);
        if (!e)
            return;
        e->SetInnerRML("");
        auto node = document->CreateTextNode(value);
        e->AppendChild(std::move(node));
    }
    // Poll the same mapped controller values the editor uses. USB GameCube
    // adapters bypass SDL's button events, including when a web view has focus.
    unsigned navigation_held = 0;
    uint64_t repeat_at = 0;
    bool navigation_armed = false;
    void controller_navigation(const PcControllerPreview pads[4], uint64_t now) {
        unsigned down = 0;
        for (unsigned port = 0; port < 4; ++port) {
            const auto& pad = pads[port];
            if (!pad.connected || (!studio.embedded() && !pad.raw_connected)) continue;
            const auto& input = pad.status;
            down |= input.button;
            if (std::abs(input.stickX) > std::abs(input.stickY)) {
                if (input.stickX > 42) down |= PAD_BUTTON_RIGHT;
                if (input.stickX < -42) down |= PAD_BUTTON_LEFT;
            } else {
                if (input.stickY > 42) down |= PAD_BUTTON_UP;
                if (input.stickY < -42) down |= PAD_BUTTON_DOWN;
            }
            if (input.triggerLeft > 165) down |= PAD_TRIGGER_L;
            if (input.triggerRight > 165) down |= PAD_TRIGGER_R;
        }
        const unsigned directions = PAD_BUTTON_LEFT | PAD_BUTTON_RIGHT | PAD_BUTTON_UP | PAD_BUTTON_DOWN;
        unsigned pressed = down & ~navigation_held;
        navigation_held = down;
        if (!navigation_armed || controller_testing || (studio.browsing() && !studio.embedded())) {
            navigation_armed = !down && !controller_testing && (!studio.browsing() || studio.embedded());
            return;
        }
        if (pressed & directions) repeat_at = now + 360;
        else if ((down & directions) && now >= repeat_at) {
            pressed |= down & directions;
            repeat_at = now + 110;
        }
        if (!pressed) return;
        if (studio.embedded()) {
            if (pressed & PAD_BUTTON_B) studio.send_action(PC_STUDIO_BACK);
            else if (pressed & (PAD_BUTTON_A | PAD_BUTTON_START)) studio.send_action(PC_STUDIO_ACCEPT);
            else if (pressed & PAD_TRIGGER_L) studio.send_action(PC_STUDIO_PREVIOUS);
            else if (pressed & PAD_TRIGGER_R) studio.send_action(PC_STUDIO_NEXT);
            else if (pressed & PAD_BUTTON_UP) studio.send_action(PC_STUDIO_UP);
            else if (pressed & PAD_BUTTON_DOWN) studio.send_action(PC_STUDIO_DOWN);
            else if (pressed & PAD_BUTTON_LEFT) studio.send_action(PC_STUDIO_LEFT);
            else if (pressed & PAD_BUTTON_RIGHT) studio.send_action(PC_STUDIO_RIGHT);
            return;
        }
        if (!(SDL_GetWindowFlags(window) & SDL_WINDOW_INPUT_FOCUS)) return;
        if (pressed & PAD_BUTTON_B) back();
        else if (pressed & (PAD_BUTTON_A | PAD_BUTTON_START)) activate_focus();
        else if (pressed & PAD_BUTTON_UP) focus_step(-1);
        else if (pressed & PAD_BUTTON_DOWN) focus_step(1);
        else if (pressed & PAD_BUTTON_LEFT) horizontal(-1);
        else if (pressed & PAD_BUTTON_RIGHT) horizontal(1);
    }
    uint64_t last_controller_summary = 0;
    void refresh_controller() {
        // Home only displays connection status. Live axes and buttons belong to the tester.
        const auto now = SDL_GetTicks();
        PcControllerPreview pads[4]{};
        pc_controller_preview_read(pads);
        controller_navigation(pads, now);
        if (studio.browsing() || (!controller_testing && last_controller_summary && now - last_controller_summary < 200)) return;
        last_controller_summary = now;
        const auto& pad = pads[controller_port];
        auto label = [&](const char* id, const std::string& value) {
            auto* e = element(id);
            if (e && e->GetInnerRML() != value) text(id, value);
        };
        for (int i = 0; i < 4; ++i) {
            auto* e = element(("controller-port-" + std::to_string(i)).c_str());
            if (e) { e->SetClass("selected", i == controller_port); e->SetClass("connected", pads[i].connected); }
        }
        element("controller-panel")->SetClass("connected", pad.connected);
        label("controller-name", pad.connected ? pad.name : "Not connected");
        label("controller-help", !pad.connected && pad.raw_adapter_open ? "GameCube adapter connected" : "");
        if (!controller_testing) return;
        const auto& input = pad.status;
        const struct { const char* id; unsigned mask; } buttons[] = {
            {"controller-a", PAD_BUTTON_A}, {"controller-b", PAD_BUTTON_B}, {"controller-x", PAD_BUTTON_X},
            {"controller-y", PAD_BUTTON_Y}, {"controller-z", PAD_TRIGGER_Z}, {"controller-start", PAD_BUTTON_START},
            {"controller-l", PAD_TRIGGER_L}, {"controller-r", PAD_TRIGGER_R}};
        for (const auto& b : buttons) element(b.id)->SetClass("pressed", pad.connected && (input.button & b.mask));
        auto stick = [&](const char* dot, const char* value, int x, int y) {
            element(dot)->SetProperty("left", std::to_string(50.f + std::clamp(x / 80.f, -1.f, 1.f) * 42.f) + "%");
            element(dot)->SetProperty("top", std::to_string(50.f - std::clamp(y / 80.f, -1.f, 1.f) * 42.f) + "%");
            label(value, std::to_string(x) + ", " + std::to_string(y));
        };
        stick("controller-main-dot", "controller-main-value", input.stickX, input.stickY);
        stick("controller-c-dot", "controller-c-value", input.substickX, input.substickY);
        label("controller-l-value", std::to_string(input.triggerLeft));
        label("controller-r-value", std::to_string(input.triggerRight));
        element("controller-l-fill")->SetProperty("width", std::to_string(input.triggerLeft * 100.f / 255.f) + "%");
        element("controller-r-fill")->SetProperty("width", std::to_string(input.triggerRight * 100.f / 255.f) + "%");
        std::string dpad;
        if (input.button & PAD_BUTTON_UP) dpad += "Up ";
        if (input.button & PAD_BUTTON_DOWN) dpad += "Down ";
        if (input.button & PAD_BUTTON_LEFT) dpad += "Left ";
        if (input.button & PAD_BUTTON_RIGHT) dpad += "Right ";
        label("controller-dpad", "D-pad: " + (dpad.empty() ? std::string("—") : dpad));
    }
    void enabled(const char* id, bool value) {
        auto* e = element(id);
        if (!e)
            return;
        e->SetPseudoClass("disabled", !value);
        e->SetProperty("focus", value ? "auto" : "none");
        e->SetProperty("tab-index", value ? "auto" : "none");
        if (!value)
            e->Blur();
    }
    bool busy() const { return dialog || inspection.valid() || verification.valid() || studio.working(); }
    void status(const std::string& value, bool error = false, bool warning = false, bool relay_to_settings = true) {
        last_status = value;
        text("status", value);
        auto* e = element("status");
        if (e) {
            e->SetProperty("display", value.empty() ? "none" : "block");
            e->SetClass("error", error);
            e->SetClass("warning", warning);
        }
        // The disc panel is hidden behind the settings; say it there too.
        if (settings && relay_to_settings)
            note(value);
    }
    void show_setup_status() {
        const auto& p = studio.setup_progress();
        const bool failed = p.state == stage_studio::SetupState::Error;
        if (p.state == stage_studio::SetupState::Ready && !checking_install) return status("");
        status(checking_install && !failed ? "Checking installed assets…" : p.phase,
               failed, p.state == stage_studio::SetupState::Warning, false);
    }
    void render_setup() {
        using stage_studio::SetupState;
        const auto& p = studio.setup_progress();
        auto* panel = element("asset-panel");
        const bool working = p.state == SetupState::Working && !checking_install;
        const bool failed = p.state == SetupState::Error;
        const bool retryable = failed || p.state == SetupState::Warning;
        document->SetClass("asset-has-details", working || retryable);
        document->SetClass("asset-working", working);
        text("setup-heading", working ? "Preparing your stage pack" : "Set up your stage pack");
        panel->SetClass("working", working);
        panel->SetClass("unknown", working && !p.total);
        panel->SetClass("problem", failed);
        panel->SetClass("retryable", retryable && !studio.working());
        text("asset-phase", p.phase);
        text("asset-item", p.item);
        const auto measure = working ? stage_studio::setup_measure(p) : "";
        text("asset-measure", measure);
        text("home-transfer-item", working ? p.item : "");
        text("home-measure", measure);
        element("home-transfer")->SetClass("unknown", working && !p.total);
        const auto percent = p.total ? 100.0 * double(p.completed) / double(p.total) : 28.0;
        const auto width = std::to_string(percent) + "%";
        element("asset-fill")->SetProperty("width", width);
        element("home-fill")->SetProperty("width", width);
        text("asset-details", working ? "View setup progress" : "Review setup issues");
        const auto n = p.issues.size();
        if (setup_issue_index >= n) setup_issue_index = 0;
        panel->SetClass("multiple-issues", n > 1);
        auto prefix = n > 1 ? std::to_string(setup_issue_index + 1) + " / " + std::to_string(n) + " · " : "";
        text("asset-issue", n ? prefix + p.issues[setup_issue_index] : "");
    }
    void open_setup() {
        document->SetClass("asset-open", true);
        const auto state = studio.setup_progress().state;
        focus_after_work(!studio.working() && (state == stage_studio::SetupState::Error ||
            state == stage_studio::SetupState::Warning) ? "asset-retry" : "asset-back");
    }
    void check_install(bool play) {
        checking_dir = stage_studio::active_dir(config_path.parent_path());
        checking_install = true;
        play_after_check = play;
        supported = false;
        studio.run("verify-assets");
        if (!studio.working()) checking_install = play_after_check = false;
        render_setup();
        show_setup_status();
        controls();
    }
    void run_setup(const std::string& action, const std::string& input = {}, const std::string& iso = {}) {
        if (studio.working()) return;
        setup_issue_index = 0;
        setup_action = action;
        setup_input = input;
        setup_iso = iso;
        checking_install = play_after_check = supported = shaders_waited = false;
        checked_dir.clear();
        stage_studio::active.clear();
        studio.run(action.c_str(), input, iso);
        render_setup();
        show_setup_status();
        controls();
        if (!settings && !document->IsClassSet("asset-open")) focus_after_work("asset-details");
    }
    void save() {
        std::string error;
        if (!launcher::save_preferences(config_path, prefs, error))
            status(error, true);
    }
    std::vector<std::string> page_focus() const {
        switch (tab) {
        case 0:
            return {"display", "sync", "resolution", "display-more", "aspect", "hud-mode", "aa", "filter",
                "filter-mode", "fps", "custom-textures", "backend", "performance"};
        case 1:
            return {"volume", "music-volume", "sfx-volume", "mute", "reverb"};
        case 2:
            return {"unlock-all", "frozen-stadium", "free-camera", "ucf"};
        case 4:
            return {"direct-host-game", "direct-host", "direct-join-game", "online-host", "online-join", "host-copy-address", "online-port-toggle", "direct-local-port", "direct-remote-port", "online-back"};
        case 5:
            return {"connection-quality-hud", "quality-window", "match-health-hud", "google-probe", "flight-recorder", "mark-hitch", "open-recordings", "net-delay", "net-latency", "net-jitter", "latency-off", "latency-50", "latency-100"};
        case 6:
            return {"prepare-game", "import-assets", "advanced-gameplay", "advanced-diagnostics", "choose", "verify", "scale", "export-logs"};
        default:
            return {};
        }
    }
    static bool shown(Rml::Element* e) { return e && e->IsVisible(true); }
    static bool typing(Rml::Element* e) {
        return e && e->GetTagName() == "input" && !is_slider(e->GetId());
    }
    bool within(Rml::Element* e, const char* id) const {
        for (; e && e != document; e = e->GetParentNode())
            if (e->GetId() == id)
                return true;
        return false;
    }
    bool in_rows(Rml::Element* e) const { return within(e, "settings-content"); }
    /* What Up and Down walk through: the main menu's plates, or in the
     * settings whichever column holds the focus, the categories or the rows
     * of the open page. */
    std::vector<std::string> column() {
        if (controller_testing) return {"controller-port-0", "controller-port-1", "controller-port-2", "controller-port-3", "controller-done"};
        if (online_flow) return page_focus();
        if (!settings)
            return focus_ids;
        if (in_rows(document->GetContext()->GetFocusElement()))
            return page_focus();
        std::vector<std::string> ids(std::begin(tab_ids), std::end(tab_ids));
        ids.push_back("back");
        return ids;
    }
    void set_theme(const char* name) {
        for (const char* t : main_ids)
            document->SetClass(std::string("theme-") + t, std::strcmp(t, name) == 0);
    }
    /* The description bar says what the focused thing does, as Melee's does,
     * and its row lights up. */
    void describe(Rml::Element* e) {
        Rml::Element* row = nullptr;
        Rml::String desc;
        for (auto* p = e; p && p != document; p = p->GetParentNode()) {
            if (!row && p->IsClassSet("row"))
                row = p;
            if (desc.empty())
                desc = p->GetAttribute<Rml::String>("data-desc", "");
        }
        if (row != current_row) {
            if (current_row)
                current_row->SetClass("current", false);
            if (row)
                row->SetClass("current", true);
            current_row = row;
        }
        // Keep the footer's space stable as focus moves, but only draw its
        // frame when it has a hint for the selected control.
        if (auto* bar = element("descbar"))
            bar->SetProperty("visibility", desc.empty() ? "hidden" : "visible");
        text("desc", desc);
        if (!e)
            return;
        // Only one plate lit: the open page's gives way to Back's.
        document->SetClass("on-back", e->GetId() == "back");
        if (!settings) {
            for (const char* t : main_ids)
                if (e->GetId() == t)
                    set_theme(t);
        } else if (const int i = index_of(tab_ids, e->GetId()); i >= 0 && i != tab)
            select_tab(i);  // the cursor on a category opens it, as Melee previews
    }
    /* A pointer moving onto a control moves the cursor there, so the mouse,
     * the Quest's laser and the pad share one highlight. Only a move: when the
     * layout shifts under a resting pointer (a fullscreen toggle, a page
     * change) RmlUi hovers whatever is now beneath it, and taking that as
     * pointing pulled the focus away from the keys. Not while a text field
     * holds the focus either: that would pull it out from under the typing.
     * Not onto the settings categories: focusing one opens its page, so the
     * pointer crossing them on its way to the rows flipped pages. They only
     * light up under it (launcher.rcss), and a click opens one. */
    void hover(Rml::Event& event) {
        const int x = event.GetParameter<int>("mouse_x", -1);
        const int y = event.GetParameter<int>("mouse_y", -1);
        const bool first_position = pointer_x == -1 && pointer_y == -1;
        if (x == pointer_x && y == pointer_y)
            return;
        pointer_x = x;
        pointer_y = y;
        if (first_position) return;  // A resting pointer is not a navigation request.
        auto* e = event.GetTargetElement();
        while (e && e != document && e->GetTagName() != "button" &&
               !(e->GetTagName() == "input" && is_slider(e->GetId())))
            e = e->GetParentNode();
        if (!e || e == document || e->IsPseudoClassSet("disabled"))
            return;
        if (settings && within(e, "categories"))
            return;
        auto* focus = document->GetContext()->GetFocusElement();
        if (e != focus && !typing(focus))
            e->Focus();
    }
    void controls() {
        // Keep the installed Home layout while the local pack and disc are
        // being checked. Play becomes available only after both checks pass.
        const bool needs_setup = !supported && !checking_install;
        document->SetClass("needs-repair", needs_setup && !prefs.disc.empty());
        document->SetClass("needs-setup", needs_setup);
        const bool idle = !busy();
        enabled("setup-first", needs_setup && idle);
        enabled("library", supported && !busy());
        enabled("browse-stages", true);
        enabled("open-pack", !busy());
        if (auto* e = element("open-pack")) e->SetProperty("display", supported ? "none" : "inline-block");
        enabled("show-pack", supported);
        enabled("pack-library", true);
        enabled("play", supported && !busy());
        enabled("choose", !busy());
        for (const auto* id : {"prepare-game", "import-assets"}) enabled(id, needs_setup && idle);
        enabled("verify", verification.valid() || (supported && !busy()));
        enabled("settings", true);
        enabled("connect", supported || document->IsClassSet("asset-working"));
        enabled("direct-host-game", supported && !busy());
        enabled("direct-join-game", supported && !busy());
        text("verify-label", verification.valid() ? "Cancel verification" : "Verify game files");
        focus_ids.assign(std::begin(main_ids), std::end(main_ids));

    }
    // Opens a page without moving the focus (describe() calls it whenever a
    // category takes the focus, by keys or by pointer).
    void select_tab(int next) {
        const int count = std::size(tab_ids);
        tab = (next + count) % count;
        for (int i = 0; i < count; ++i) {
            if (auto* e = element(tab_ids[i]))
                e->SetClass("selected", i == tab);
            const auto page_id = "page-" + Rml::String(tab_ids[i]).substr(4);
            if (auto* e = element(page_id.c_str()))
                e->SetClass("selected", i == tab);
        }
        document->SetClass("advanced-open", tab == 2 || tab == 5);
        if (auto* e = element("settings-content"))
            e->SetScrollTop(0);
    }
    void show_tab(int next) {
        select_tab(next);
        if (online_flow) { enter_rows(); return; }
        if (auto* e = element(tab_ids[tab])) {
            e->Focus();
            e->ScrollIntoView();
        }
    }
    // Into the open page's first row (Right or A on a category).
    void enter_rows() {
        document->UpdateDocument();  // the page's display just changed
        for (const auto& id : page_focus()) {
            auto* e = element(id.c_str());
            if (shown(e) && !e->IsPseudoClassSet("disabled")) {
                e->Focus();
                e->ScrollIntoView();
                return;
            }
        }
    }
    // B or Escape: rows to categories, categories to the main menu.
    void back() {
        if (controller_testing) { action("controller-done"); return; }
        if (online_flow) { show_settings(false); return; }
        if (!settings && document->IsClassSet("asset-open")) { action("asset-back"); return; }
        if (!settings) {
            if (verification.valid())
                cancel = true;
        } else if (in_rows(document->GetContext()->GetFocusElement()))
            show_tab(tab);
        else
            show_settings(false);
    }
    void focus_step(int direction) {
        auto* focus = document->GetContext()->GetFocusElement();
        const auto ids = column();
        const int count = static_cast<int>(ids.size());
        int index = direction > 0 ? -1 : 0;
        for (int i = 0; i < count; ++i)
            if (element(ids[i].c_str()) == focus)
                index = i;
        for (int i = 0; i < count; ++i) {
            index = (index + direction + count) % count;
            auto* e = element(ids[index].c_str());
            if (shown(e) && !e->IsPseudoClassSet("disabled")) {
                e->Focus();
                e->ScrollIntoView();
                break;
            }
        }
    }
    void activate_focus() {
        auto* e = document->GetContext()->GetFocusElement();
        if (!e || e == document || e->IsPseudoClassSet("disabled"))
            return;
        const auto id = e->GetId();
        if (settings && index_of(tab_ids, id) >= 0) {
            show_tab(index_of(tab_ids, id));
            enter_rows();
        } else if (e->GetTagName() == "button" || is_slider(id))
            action(id);
    }
    /* Left and Right: Melee's arrows. They step a value either way, move a
     * slider, or cross between the categories and the rows. */
    void horizontal(int direction) {
        auto* focus = document->GetContext()->GetFocusElement();
        if (!focus || focus->IsPseudoClassSet("disabled"))
            return;
        const auto id = focus->GetId();
        if (settings && index_of(tab_ids, id) >= 0) {
            if (direction > 0)
                enter_rows();
        } else if (is_slider(id))
            step_slider(direction);
        else if (focus->IsClassSet("value") && !focus->IsClassSet("action")) {
            if (!cycle(id, direction))
                action(id);  // two states: either arrow flips it
        } else if (settings && direction < 0)
            show_tab(tab);
    }
    /* The settings with more than two values, stepped either way. */
    bool cycle(const std::string& id, int direction) {
        auto wrap = [](int value, int count) { return (value % count + count) % count; };
        if (id == "backend") {
            action(id, direction);
            return true;
        } else if (id == "aspect") {
#if MELEE_STAGE_BUILDER_MOD
            prefs.widescreen = 0;
#else
            prefs.widescreen = wrap(prefs.widescreen + direction, 3);
#endif
        }
        else if (id == "filter") {
            int power = 0;
            while (power < 4 && (1 << power) < prefs.anisotropy)
                ++power;
            prefs.anisotropy = 1 << wrap(power + direction, 5);
        } else if (id == "filter-mode") {
            prefs.filter_mode = wrap(prefs.filter_mode + direction, 4);
            aurora_set_resampler(static_cast<AuroraSampler>(prefs.filter_mode));
        } else if (id == "net-delay")
            prefs.net_delay = wrap(prefs.net_delay + direction, 5);
        else
            return false;
        save();
        refresh_settings();
        return true;
    }
    void slider(const char* id, float value) {
        auto* e = document->GetElementById(id);
        if (e)
            e->SetAttribute("value", value);
    }
    static bool is_slider(const Rml::String& id) {
        return id == "volume" || id == "resolution" || id == "scale" || id == "music-volume" ||
               id == "sfx-volume" || id == "net-latency" || id == "net-jitter";
    }
    // Writing a slider's value fires Change; `quiet` keeps that from looping
    // back into another save.
    void refresh_settings() {
        if (!settings)
            return;
        quiet = true;
        refresh_online(document);
        text("display", display_mode());
        const char* override = std::getenv("MELEE_VSYNC");
        const bool effective_vsync = override ? override[0] != '0' : prefs.vsync;
        text("sync",
            std::string(effective_vsync ? "On" : "Off") + (override ? " (environment)" : ""));
        slider("resolution", prefs.render_scale);
        text("resolution-val", resolution_name(prefs.render_scale));
#if MELEE_STAGE_BUILDER_MOD
        text("aspect", "Original (shared editor)");
#else
        text("aspect", prefs.widescreen == 0 ? "Original (73:60)" :
                       prefs.widescreen == 1 ? "Widescreen 16:9" :
                                               "Auto (window aspect)");
#endif
        text("aa", prefs.msaa == 1 ? "Off" : std::to_string(prefs.msaa) + "x MSAA");
        text("filter", std::to_string(prefs.anisotropy) + "x");
        text("filter-mode", filter_name(prefs.filter_mode));
        text("custom-textures", prefs.custom_textures ? "Enabled" : "Disabled");
        text("hud-mode", prefs.hud_mode == 0 ? "Classic (4:3)" : "Wide (16:9)");
        text("frozen-stadium", prefs.frozen_stadium ? "Hazardless" : "Normal");
        text("free-camera", prefs.free_camera ? "Free" : "Normal");
        text("ucf", std::getenv("MELEE_UCF") ? "Environment override" : prefs.ucf ? "On" : "Off");
        text("unlock-all", prefs.unlock_all ? "Unlocked" : "Normal");
        text("backend", backend_name(prefs.backend));
        slider("volume", prefs.volume * 100.0f);
        text("volume-val", std::to_string(int(prefs.volume * 100 + 0.5f)) + "%");
        slider("music-volume", prefs.music_volume * 100.0f);
        text("music-volume-val", std::to_string(int(prefs.music_volume * 100 + 0.5f)) + "%");
        slider("sfx-volume", prefs.sfx_volume * 100.0f);
        text("sfx-volume-val", std::to_string(int(prefs.sfx_volume * 100 + 0.5f)) + "%");
        text("mute", prefs.mute ? "On" : "Off");
        text("reverb", prefs.reverb ? "On" : "Off");
        text("fps", prefs.fps ? "On" : "Off");
        slider("scale", prefs.scale * 100.0f);
        text("scale-val", std::to_string(int(prefs.scale * 100 + 0.5f)) + "%");
        notice();
        quiet = false;
    }
    // The line under the settings rows, shown only while it has something
    // to say (settings save as they change, so that goes without saying).
    void note(const std::string& value) {
        text("settings-status", value);
        if (auto* e = element("settings-status"))
            e->SetProperty("display", value.empty() ? "none" : "block");
    }
    void notice() {
        note(prefs.render_scale >= 6 ?
                 resolution_name(prefs.render_scale) +
                     " native needs a lot of video memory; drop it if the game stutters." :
                 std::string());
    }
    void show_settings(bool show, bool online = false) {
        const bool from_online = online_flow;
        settings = show;
        online_flow = online;
        document->SetClass("online-flow", online);
        document->SetClass("in-settings", show);
        refresh_settings();
        if (show) {
            set_theme("settings");
            show_tab(online ? 4 : tab);
            return;
        }
        controls();
        element(from_online ? "connect" : "settings")->Focus();
    }
    // Left/right on a slider.
    void step_slider(int direction) {
        auto* focus = document->GetContext()->GetFocusElement();
        if (!focus)
            return;
        auto id = focus->GetId();
        if (id == "volume")
            prefs.volume = std::clamp(prefs.volume + direction * 0.05f, 0.0f, 1.0f);
        else if (id == "music-volume")
            prefs.music_volume = std::clamp(prefs.music_volume + direction * 0.05f, 0.0f, 1.0f);
        else if (id == "sfx-volume")
            prefs.sfx_volume = std::clamp(prefs.sfx_volume + direction * 0.05f, 0.0f, 1.0f);
        else if (id == "net-latency" || id == "net-jitter")
            set_network_simulation(id, (id == "net-latency" ? prefs.simulated_latency_ms : prefs.simulated_jitter_ms) + direction * 5);
        else if (id == "resolution")
            prefs.render_scale = std::clamp(prefs.render_scale + direction, 0.0f, 10.0f);
        else if (id == "scale") {
            prefs.scale = std::clamp(prefs.scale + direction * 0.25f, 0.75f, 1.5f);
            aurora::rmlui::set_ui_scale(host_chrome_scale(SDL_GetWindowDisplayScale(app_window), prefs.scale));
        } else
            return;
        refresh_settings();
        save();
    }
    /* Open the selected disc and leave for the game. False when the disc will
     * not open, in which case the status line says why and we stay here. */
    bool begin_game() {
        if (!supported || checked_dir.empty() || checked_dir != stage_studio::active_dir(config_path.parent_path()) ||
            !stage_studio::has_install(config_path.parent_path()) || !stage_studio::regular(stage_studio::share_file(config_path.parent_path()))) {
            supported = false;
            status("Open a complete asset pack or choose Get assets to play.", true);
            controls();
            return false;
        }
        auto check = launcher::inspect_disc_header(prefs.disc);
        if (!check.supported) {
            supported = false;
            status(check.message, true);
            controls();
            return false;
        }
        if (!aurora_dvd_open(prefs.disc.c_str())) {
            aurora_dvd_close();
            status("Could not load this disc. Choose another image or verify it.", true);
            return false;
        }
        if (!load_stage_graphics(config_path.parent_path())) {
            aurora_dvd_close();
            status("Could not read the original Melee ISO. Select it again in asset setup.", true);
            return false;
        }
        save();
        result = 1;
        return true;
    }
    void check_studio_preview() {
        const auto now = SDL_GetTicks();
        if (!studio.embedded() || now < next_preview_check) return;
        next_preview_check = now + 150;
        const auto request = studio.test_request();
        if (!stage_studio::regular(request)) return;
        auto payload = stage_studio::read_setup_report(request);
        std::erase(payload, '\r');
        std::istringstream record(std::move(payload));
        std::error_code ec;
        if (!std::filesystem::remove(request, ec)) return;
        std::string name, selection, catalog, route, source, mode, extra;
        const auto profile = config_path.parent_path();
        // A five-field request is the original, read-only standalone preview.
        // An authored document always uses the live editor for both entry modes.
        const bool parsed = std::getline(record, name) && std::getline(record, selection) &&
            std::getline(record, catalog) && std::getline(record, route) && std::getline(record, source) &&
            (source == "installed" || source == "scratch") &&
            (!std::getline(record, mode) || ((mode == "edit" || mode == "play") && !std::getline(record, extra)));
        const bool safe_name = name.starts_with(".stage-test-") && name.size() > 12 && name.size() <= 64 &&
            name.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789_", 12) == std::string::npos;
        bool valid = parsed && safe_name && valid_editor_route(route) && supported && !pc_net_active() &&
            !checking_install && !studio.working() && !checked_dir.empty() && checked_dir == stage_studio::active_dir(profile) &&
            !catalog.empty() && catalog == studio.verified_catalog(checked_dir);
        std::string disc;
        if (valid) {
            const auto scratch = profile / name, user = scratch / "user";
            const auto& selection_profile = source == "installed" ? profile : user;
            const auto dir = stage_studio::active_dir(selection_profile);
            PcStageTest test;
            valid = !std::filesystem::is_symlink(scratch, ec) && !std::filesystem::is_symlink(user, ec) &&
                !dir.empty() && selection == "packs/" + stage_studio::utf8(dir.filename()) &&
                std::filesystem::is_directory(user, ec) &&
                pc_read_stage_test(stage_studio::utf8(scratch / "test.bin").c_str(), &test) &&
                stage_studio::has_install(selection_profile) && stage_studio::regular(stage_studio::share_file(selection_profile)) && load_stage_graphics(profile) &&
                stage_studio::use_pack(dir, catalog, disc) && launcher::inspect_disc_header(disc).supported &&
                aurora_dvd_open(disc.c_str()) && studio.suspend_library();
            if (valid) {
                if (mode.empty()) {
                    pc_apply_stage_test(&test);
                } else {
                    const auto* bytes = test.record;
                    const uint32_t stage_id = (uint32_t(bytes[8]) << 24) | (uint32_t(bytes[9]) << 16) |
                        (uint32_t(bytes[10]) << 8) | bytes[11];
                    library_scratch = scratch;
                    library_stage_index = bytes[12] * 256 + bytes[13];
                    library_play_first = mode == "play";
                    library_launch_failed = false;
                    live_edit_toggle = live_edit_fighter = live_edit_library = false;
                    grCustomLiveEditorRequest(stage_id, false);
                }
                preview_stage = route;
                SDL_setenv_unsafe("MELEE_USER_DIR", stage_studio::utf8(user).c_str(), 1);
                document->Hide();
                pc_controller_preview_end(true);
                result = 1;
                return;
            }
            aurora_dvd_close();
            if (!stage_studio::use_pack(checked_dir, catalog, disc)) supported = false;
        }
        if (safe_name && !mode.empty()) {
            stage_studio::finish_session(profile / name, true);
            studio.send_action(PC_STUDIO_RESUMED);
        }
        SDL_ShowSimpleMessageBox(SDL_MESSAGEBOX_ERROR, "Could not open stage",
            "Check your installed assets and reopen the stage from the library.", window);
    }
    void inspect(const std::string& path) {
        pending_path =
            (path.rfind("content://", 0) == 0) ? path : stage_studio::utf8(std::filesystem::absolute(std::filesystem::u8path(path)));
        const auto state = studio.setup_progress().state;
        if (state != stage_studio::SetupState::Error && state != stage_studio::SetupState::Warning)
            status("Checking game files…");
        text("disc-name", "Checking game files…");
        inspection =
            std::async(std::launch::async, [path] { return launcher::inspect_disc_header(path); });
        controls();
    }
    void finish_inspection() {
        auto info = inspection.get();
        checking_install = false;
        std::error_code ec;
        const bool pack_selected = !checked_dir.empty() && checked_dir == stage_studio::active &&
            std::filesystem::equivalent(std::filesystem::u8path(pending_path), checked_dir / "game.iso", ec);
        if (info.supported && pack_selected) {
            prefs.disc = pending_path;
            supported = true;
            selected_identity = identity(prefs.disc);
            std::string display_name;
            if (prefs.disc.rfind("content://", 0) == 0) {
                auto last_slash = prefs.disc.find_last_of('/');
                display_name = (last_slash != std::string::npos) ?
                                   prefs.disc.substr(last_slash + 1) :
                                   prefs.disc;
                if (auto col = display_name.find_last_of("%3A"); col != std::string::npos)
                    display_name = display_name.substr(col + 1);
                if (auto col = display_name.find_last_of(':'); col != std::string::npos)
                    display_name = display_name.substr(col + 1);
            } else {
                display_name = stage_studio::utf8(std::filesystem::u8path(prefs.disc).filename());
            }
            text("disc-name", display_name);
            text("disc-path", prefs.disc);
            text("disc-info", info.message);
            using stage_studio::SetupState;
            const auto state = studio.setup_progress().state;
            if (state == SetupState::Error || studio.working() || state == SetupState::Ready)
                show_setup_status();
            else
                status("");
            save();
        } else {
            if (prefs.disc == pending_path) {
                supported = false;
                prefs.disc.clear();
                save();
            }
            if (!supported) {
                text("disc-name", "Game files unavailable");
                text("disc-info", info.message);
                text("disc-path", pending_path);
            } else {
                text("disc-name", std::filesystem::path(prefs.disc).filename().string());
            }
            status(info.supported ? "Open a complete asset pack or choose Get assets to play." : info.message, true);
        }
    }
    static bool tester_action_allowed(bool testing, const std::string& id) {
        return !testing || id == "controller-done" ||
            (id.size() == 17 && id.rfind("controller-port-", 0) == 0 && id.back() >= '0' && id.back() <= '3');
    }
    void focus_after_work(const char* id) {
        if (!controller_testing) {
            document->UpdateDocument();
            auto* e = element(id);
            if (e && e->IsVisible(true)) e->Focus();
        }
    }
    void restore_launch_focus() {
        if (controller_testing) return;
        document->UpdateDocument();
        auto* current = document->GetContext()->GetFocusElement();
        if (shown(current) && !current->IsPseudoClassSet("disabled") &&
            (current->GetTagName() == "button" || current->GetTagName() == "input") &&
            current != element("setup-first")) return;
        if (settings) show_tab(tab);
        else focus_after_work(supported ? "library" : "setup-first");
    }
    void action(const std::string& id, int direction = 1) {
        // RmlUi can retain focus on hidden elements. The tester is an input
        // boundary even if an asynchronous task or synthetic click targets Home.
        if (!tester_action_allowed(controller_testing, id)) return;
        if (id == "display-more") {
            const bool more = !document->IsClassSet("more-display");
            document->SetClass("more-display", more);
            text("display-more", more ? "Fewer display options" : "More display options");
            return;
        }
        if (id == "export-logs") {
            pc_android_export_logs();
            return;
        }
        if (id == "net-delay" || id == "aspect" || id == "filter" || id == "filter-mode") {
            cycle(id, 1);
            return;
        }
        if (id == "quit") {
            result = 0;
            cancel = true;
            return;
        }
        if (id == "controller-test" || id == "controller-done") {
            controller_testing = id == "controller-test";
            if (controller_testing) {
                if (shaders_waited) {
                    shaders_waited = false;
                    status("Choose Play when you have finished testing inputs.");
                }
                auto* f = document->GetContext()->GetFocusElement();
                controller_return_focus = f ? f->GetId() : "controller-test";
            }
            document->SetClass("testing-controller", controller_testing);
            auto* next = element(controller_testing ? "controller-done" : controller_return_focus.c_str());
            if (next) next->Focus();
            else element("play")->Focus();
            return;
        }
        if (id.rfind("controller-port-", 0) == 0) {
            controller_port = std::clamp(int(id.back() - '0'), 0, 3);
            return;
        }
        if (id == "connect") {
            if (!supported && !document->IsClassSet("asset-working")) return;
            text("title-sub", "/ Play online");
            show_settings(true, true);
            return;
        }
        if (id == "online-back") { show_settings(false); return; }
        if (id == "online-host" || id == "online-join") {
            const bool join = id == "online-join";
            document->SetClass("joining", join);
            element("online-host")->SetClass("selected", !join);
            element("online-join")->SetClass("selected", join);
            document->UpdateDocument();
            element(join ? "direct-host" : "direct-host-game")->Focus();
            return;
        }
        if (id == "online-port-toggle") {
            document->SetClass("show-ports", !document->IsClassSet("show-ports"));
            return;
        }
        if (id == "repair-files") { show_settings(true); show_tab(6); note(last_status); enter_rows(); return; }
        if (id == "advanced-gameplay" || id == "advanced-diagnostics") {
            show_tab(id == "advanced-gameplay" ? 2 : 5); enter_rows(); return;
        }
        if (id == "settings" || id == "back") {
            if (id == "settings") { tab = 0; text("title-sub", "/ Settings"); }
            show_settings(id == "settings");
            return;
        }
        if (id == "setup-first") {
            if (!supported && !busy()) run_setup("assets");
            return;
        }
        if (network_preset(id)) {
            save();
            refresh_settings();
            return;
        }
        if (id == "direct-host-game" || id == "direct-join-game") {
            if (!supported || busy()) {
                note("Open a complete asset pack before connecting.");
                return;
            }
            std::string error;
            const bool ready = configure_direct_connection(document, id == "direct-host-game", error);
            refresh_network_status(document);
            if (!ready) {
                note(error);
                return;
            }
            save();
            action("start-configured");
            return;
        }
        if (copy_host_address(document, id)) return;
        if (index_of(tab_ids, id) >= 0) {
            show_tab(index_of(tab_ids, id));
            return;
        }
        if (id == "verify" && verification.valid()) {
            cancel = true;
            status("Canceling verification...");
            return;
        }
        if (id == "asset-details") { open_setup(); return; }
        if (id == "asset-next") {
            if (const auto n = studio.setup_progress().issues.size()) {
                setup_issue_index = (setup_issue_index + 1) % n;
                render_setup();
            }
            return;
        }
        if (id == "asset-back") {
            document->SetClass("asset-open", false);
            focus_after_work(document->IsClassSet("asset-has-details") ? "asset-details" :
                (supported ? "library" : "setup-first"));
            return;
        }
        if (id == "asset-retry") {
            if (busy() || supported) return;
            run_setup(setup_action, setup_input, setup_iso);
            return;
        }
        if (id == "show-pack") {
            if (supported && !stage_studio::reveal_share_file(config_path.parent_path()))
                status("Could not reveal the asset pack in its folder.", true);
            return;
        }
        if (id == "library" || id == "browse-stages" || id == "pack-library") {
            navigation_armed = false;
            console_view = id == "pack-library";
            status(studio.library(console_view));
            return;
        }
        if (id == "choose" || id == "prepare-game" || id == "import-assets" || id == "asset-iso" || id == "open-pack") {
            if (busy() || (supported && (id == "prepare-game" || id == "import-assets"))) return;
            dialog_action = id;
            static const SDL_DialogFileFilter retail_filter[] = {{"US Melee 1.02 disc image", "iso;gcm"}};
            static const SDL_DialogFileFilter asset_filter[] = {{"Stage Builder asset pack", "msbpack"}};
            dialog = std::make_shared<DialogResult>();
#if defined(__APPLE__) && TARGET_OS_IPHONE
            ios_show_open_file_dialog(
                dialog_done, new std::shared_ptr<DialogResult>(dialog), window);
#else
            if (id == "import-assets")
                SDL_ShowOpenFolderDialog(dialog_done, new std::shared_ptr<DialogResult>(dialog), window, nullptr, false);
            else
                SDL_ShowOpenFileDialog(dialog_done, new std::shared_ptr<DialogResult>(dialog), window,
                    dialog_action == "open-pack" ? asset_filter : retail_filter, 1, nullptr, false);
#endif
            controls();
        } else if ((id == "play" || id == "start-configured") && supported && !busy()) {
            if (id != "start-configured" && !pc_net_local()) {
                status("Could not start local play while a network session is active.", true);
                return;
            }
            /* Repeated Play/Host/Join presses must not bypass preparation. */
            if (const uint32_t pending = pending_pipelines(); pending > 0) {
                if (!shaders_waited)
                    SDL_Log("Launcher: Play waits for %u pipelines", pending);
                shaders_waited = true;
                last_pending = 0;
                return;
            }
            SDL_Log("Launcher: starting the game");
            check_install(true);
        } else if (id == "verify" && supported && !busy()) {
            cancel = false;
            progress = 0;
            last_progress = 101;
            verification_identity = identity(prefs.disc);
            auto path = prefs.disc;
            verification = std::async(std::launch::async,
                [this, path] { return launcher::verify_disc(path, cancel, progress); });
            controls();
            element("verify")->Focus();
        } else if (id == "display" || id == "fullscreen") {
            if (!toggle_fullscreen(window))
                status(std::string("Could not change display mode: ") + SDL_GetError(), true);
            save();
            refresh_settings();
            element("display")->Focus();
        } else if (id == "sync" || id == "vsync") {
            if (!std::getenv("MELEE_VSYNC")) {
                prefs.vsync = !prefs.vsync;
                aurora_enable_vsync(prefs.vsync);
                save();
            }
            refresh_settings();
            if (std::getenv("MELEE_VSYNC"))
                status("VSync is controlled by the MELEE_VSYNC environment setting.");
            element("sync")->Focus();
        } else if (id == "resolution") {
            prefs.render_scale = prefs.render_scale >= 10 ? 0 : int(prefs.render_scale) + 1;
            save();
            refresh_settings();
            element("resolution")->Focus();
        } else if (id == "aa") {
            prefs.msaa = prefs.msaa == 1 ? 4 : 1;
            save();
            refresh_settings();
            element("aa")->Focus();
        } else if (id == "backend") {
#if defined(__APPLE__)
            status("Graphics backend is Metal (hardware accelerated).");
#else
            if (std::getenv("MELEE_BACKEND")) {
                status("Backend is controlled by the MELEE_BACKEND environment setting.");
            } else {
                prefs.backend = backend_next(prefs.backend, direction);
                save();
                refresh_settings();
                status("Graphics backend set to " + std::string(backend_name(prefs.backend)) +
                       " (takes effect on restart).");
            }
#endif
            element("backend")->Focus();
        } else if (id == "custom-textures") {
            prefs.custom_textures = !prefs.custom_textures;
            save();
            refresh_settings();
            element("custom-textures")->Focus();
        } else if (id == "hud-mode") {
            prefs.hud_mode = (prefs.hud_mode + 1) % 2;
            save();
            refresh_settings();
            element("hud-mode")->Focus();
        } else if (id == "frozen-stadium") {
            prefs.frozen_stadium = !prefs.frozen_stadium;
            save();
            refresh_settings();
            element("frozen-stadium")->Focus();
        } else if (id == "free-camera") {
            prefs.free_camera = !prefs.free_camera;
            save();
            refresh_settings();
            element("free-camera")->Focus();
        } else if (id == "ucf") {
            prefs.ucf = !prefs.ucf;
            save();
            refresh_settings();
            element("ucf")->Focus();
        } else if (id == "unlock-all") {
            prefs.unlock_all = !prefs.unlock_all;
            save();
            refresh_settings();
            element("unlock-all")->Focus();
        } else if (id == "volume") {
            int step = int(prefs.volume * 10 + 0.5f);
            prefs.volume = (step >= 10 ? 0 : step + 1) / 10.0f;
            save();
            refresh_settings();
            element("volume")->Focus();
        } else if (id == "music-volume") {
            int step = int(prefs.music_volume * 10 + 0.5f);
            prefs.music_volume = (step >= 10 ? 0 : step + 1) / 10.0f;
            save();
            refresh_settings();
            element("music-volume")->Focus();
        } else if (id == "sfx-volume") {
            int step = int(prefs.sfx_volume * 10 + 0.5f);
            prefs.sfx_volume = (step >= 10 ? 0 : step + 1) / 10.0f;
            save();
            refresh_settings();
            element("sfx-volume")->Focus();
        } else if (id == "mute") {
            prefs.mute = !prefs.mute;
            save();
            refresh_settings();
            element("mute")->Focus();
        } else if (id == "reverb") {
            prefs.reverb = !prefs.reverb;
            save();
            refresh_settings();
            element("reverb")->Focus();
        } else if (id == "performance") {
            // The cheapest settings for a slow GPU or CPU, in one press.
            prefs.render_scale = 1;
            prefs.msaa = 1;
            prefs.anisotropy = 1;
            prefs.reverb = false;
#if defined(__ANDROID__)
            // Mailbox reduces presentation stalls; simulation still paces to 60 Hz.
            if (!std::getenv("MELEE_VSYNC")) {
                prefs.vsync = false;
                aurora_enable_vsync(false);
            }
#endif
            save();
            refresh_settings();
            note("Performance preset: internal resolution 1x, anti-aliasing off, filtering 1x "
                 "and reverb off. Anti-aliasing and filtering apply after a restart.");
            element("performance")->Focus();
        } else if (id == "fps") {
            prefs.fps = !prefs.fps;
            save();
            refresh_settings();
            element("fps")->Focus();
        } else if (id == "match-health-hud" || id == "google-probe" || id == "connection-quality-hud" || id == "quality-window") {
            if (id == "connection-quality-hud") prefs.connection_quality_hud = !prefs.connection_quality_hud;
            else if (id == "quality-window") prefs.quality_window = (prefs.quality_window + 1) % PC_HEALTH_WINDOW_COUNT;
            else if (id == "match-health-hud") prefs.match_health_hud = !prefs.match_health_hud;
            else { prefs.google_probe = !prefs.google_probe; pc_match_health_set_probe(prefs.google_probe); }
            save();
            refresh_match_health(document);
            element(id.c_str())->Focus();
        } else if (id == "flight-recorder") {
            prefs.flight_recorder = !prefs.flight_recorder;
            pc_flight_recorder_set_enabled(prefs.flight_recorder);
            save();
            refresh_recorder(document);
            element("flight-recorder")->Focus();
        } else if (id == "mark-hitch") {
            pc_flight_recorder_mark();
            refresh_recorder(document);
            note(pc_flight_recorder_enabled() ? "Hitch marked in the recording." : "Turn on the flight recorder to mark a hitch.");
        } else if (id == "open-recordings") {
            if (!open_recordings())
                note("The recordings folder is not available yet.");
        } else if (id == "scale") {
            prefs.scale = prefs.scale >= 1.5f ? 0.75f : prefs.scale + 0.25f;
            aurora::rmlui::set_ui_scale(host_chrome_scale(SDL_GetWindowDisplayScale(app_window), prefs.scale));
            save();
            refresh_settings();
            element("scale")->Focus();
        }
    }

public:
    Launcher(SDL_Window* w, Rml::ElementDocument* d) : window(w), document(d) {
        document->AddEventListener(Rml::EventId::Click, this);
        document->AddEventListener(Rml::EventId::Keydown, this);
        document->AddEventListener(Rml::EventId::Change, this);
        // Focus does not bubble; the capture pass still reaches the document.
        document->AddEventListener(Rml::EventId::Focus, this, true);
        document->AddEventListener(Rml::EventId::Mousemove, this);
        /* MELEE_LAUNCHER_PLATFORM=mobile lays the launcher out as
         * another platform does, to check a phone's from a desktop. Only the
         * layout follows it. */
        const char* platform = std::getenv("MELEE_LAUNCHER_PLATFORM");
        if (is_mobile || (platform && std::strcmp(platform, "mobile") == 0))
            document->SetClass("mobile", true);
#if defined(__ANDROID__)
        document->SetClass("android", true);
#endif
        pc_controller_preview_begin();
        document->Show();
        text("app-version", pc::get_app_version());
        refresh_network_status(document);
        controls();
        connect_port_focus_pending = return_to_connect;
    }
    ~Launcher() override {
        pc_controller_preview_end(result == 1);
        cancel = true;
        if (verification.valid())
            verification.wait();
        if (inspection.valid())
            inspection.wait();
        document->RemoveEventListener(Rml::EventId::Click, this);
        document->RemoveEventListener(Rml::EventId::Keydown, this);
        document->RemoveEventListener(Rml::EventId::Change, this);
        document->RemoveEventListener(Rml::EventId::Focus, this, true);
        document->RemoveEventListener(Rml::EventId::Mousemove, this);
        auto* context = document->GetContext();
        document->Close();
        context->Update();
    }
    void ProcessEvent(Rml::Event& event) override {
        if (studio.browsing()) return;
        if (event.GetId() == Rml::EventId::Focus) {
            describe(event.GetTargetElement());
        } else if (event.GetId() == Rml::EventId::Mousemove) {
            hover(event);
        } else if (event.GetId() == Rml::EventId::Click) {
            auto* target = event.GetTargetElement();
            while (target && target != document) {
                if (target->GetTagName() == "button") {
                    if (!target->IsPseudoClassSet("disabled"))
                        action(target->GetId());
                    break;
                }
                target = target->GetParentNode();
            }
        } else if (event.GetId() == Rml::EventId::Change) {
            auto* target = event.GetTargetElement();
            if (!target || quiet)
                return;
            if (change_online(event)) {
                save();
                return;
            }
            auto id = target->GetId();
            if (set_network_simulation(id, int(event.GetParameter<float>("value", 0.0f)))) {
                refresh_settings();
                save();
                return;
            }
            if (id == "volume") {
                prefs.volume =
                    std::clamp(event.GetParameter<float>("value", 100.0f) / 100.0f, 0.0f, 1.0f);
                text("volume-val", std::to_string(int(prefs.volume * 100 + 0.5f)) + "%");
            } else if (id == "music-volume") {
                prefs.music_volume =
                    std::clamp(event.GetParameter<float>("value", 100.0f) / 100.0f, 0.0f, 1.0f);
                text(
                    "music-volume-val", std::to_string(int(prefs.music_volume * 100 + 0.5f)) + "%");
            } else if (id == "sfx-volume") {
                prefs.sfx_volume =
                    std::clamp(event.GetParameter<float>("value", 100.0f) / 100.0f, 0.0f, 1.0f);
                text("sfx-volume-val", std::to_string(int(prefs.sfx_volume * 100 + 0.5f)) + "%");
            } else if (id == "resolution") {
                prefs.render_scale = std::clamp(
                    float(int(event.GetParameter<float>("value", 0.0f) + 0.5f)), 0.0f, 10.0f);
                text("resolution-val", resolution_name(prefs.render_scale));
                notice();
            } else if (id == "scale") {
                prefs.scale =
                    std::clamp(event.GetParameter<float>("value", 100.0f) / 100.0f, 0.75f, 1.5f);
                text("scale-val", std::to_string(int(prefs.scale * 100 + 0.5f)) + "%");
                aurora::rmlui::set_ui_scale(host_chrome_scale(SDL_GetWindowDisplayScale(app_window), prefs.scale));
            } else
                return;
            save();
        } else if (event.GetId() == Rml::EventId::Keydown) {
            auto key = event.GetParameter<int>("key_identifier", 0);
            if (key == Rml::Input::KI_UP || key == Rml::Input::KI_DOWN) {
                focus_step(key == Rml::Input::KI_UP ? -1 : 1);
                event.StopPropagation();
            } else if (key == Rml::Input::KI_RETURN) {
                // Stopping it here also stops RmlUi's own click on Enter.
                auto* focus = document->GetContext()->GetFocusElement();
                if (focus && (is_slider(focus->GetId()) ||
                                 (settings && index_of(tab_ids, focus->GetId()) >= 0)))
                {
                    activate_focus();
                    event.StopPropagation();
                }
            } else if (key == Rml::Input::KI_LEFT || key == Rml::Input::KI_RIGHT) {
                // A text field keeps its arrows for the caret.
                if (!typing(document->GetContext()->GetFocusElement())) {
                    horizontal(key == Rml::Input::KI_LEFT ? -1 : 1);
                    event.StopPropagation();
                }
            } else if (key == Rml::Input::KI_ESCAPE) {
                back();
                event.StopPropagation();
            }
        }
    }
    void resume_editor() {
        const auto profile = config_path.parent_path();
        SDL_setenv_unsafe("MELEE_USER_DIR", stage_studio::utf8(profile).c_str(), 1);
        std::string disc;
        if (!stage_studio::use_pack(checked_dir, studio.verified_catalog(checked_dir), disc)) {
            supported = false;
        }
        result = -2;
        navigation_armed = false;
        pc_controller_preview_begin();
        document->Show();
        if (!library_scratch.empty()) {
            if (!stage_studio::finish_session(library_scratch, library_launch_failed))
                SDL_ShowSimpleMessageBox(SDL_MESSAGEBOX_ERROR, "Could not finish saving",
                    "Your edit is still on disk. Reopen the app to recover it.", window);
            library_scratch.clear();
            library_stage_index = -1;
            library_play_first = false;
        }
        if (studio.resume_library()) {
            studio.send_action(PC_STUDIO_RESUMED);
        } else {
            studio.close_library();
            status("Reopen Stage builder to return to your library.", true);
            focus_after_work("library");
        }
    }
    int run(const std::string& initial_error, bool start_requested = false, const std::string& initial_iso = {}, bool resumed = false) {
        const auto profile = config_path.parent_path();
        if (!resumed) {
            if (!requested_asset_pack.empty()) run_setup("open-pack", requested_asset_pack, initial_iso);
            else if (stage_studio::has_install(profile)) check_install(false);
            else {
                if (studio.restore_setup_issues()) {
                    render_setup();
                    show_setup_status();
                } else {
                    studio.migrate_setup_receipt();
                    status(initial_error.empty() ? "Open a complete asset pack or choose Get assets." : initial_error, !initial_error.empty());
                }
                focus_after_work("setup-first");
            }
        }
        while (result == -2) {
            if (pc_exit_requested) { /* SIGINT/SIGTERM, src/pc/main.c */
                result = 0;
                cancel = true;
                break;
            }
            const bool was_browsing = studio.browsing();
            auto* events = aurora_update();
            for (auto* e = events; e && e->type != AURORA_NONE; ++e) {
                if (e->type == AURORA_EXIT) {
                    result = 0;
                    cancel = true;
                }
                if (e->type != AURORA_SDL_EVENT)
                    continue;
                observe_display_event(e->sdl);
                if (e->sdl.type == SDL_EVENT_WINDOW_DISPLAY_SCALE_CHANGED)
                    aurora::rmlui::set_ui_scale(host_chrome_scale(SDL_GetWindowDisplayScale(window), prefs.scale));
                if (studio.browsing()) {
                    if (e->sdl.type == SDL_EVENT_WINDOW_RESIZED || e->sdl.type == SDL_EVENT_WINDOW_PIXEL_SIZE_CHANGED)
                        studio.resize_library();
                    if (!studio.embedded() && ((e->sdl.type == SDL_EVENT_KEY_DOWN && e->sdl.key.key == SDLK_ESCAPE) ||
                        (e->sdl.type == SDL_EVENT_GAMEPAD_BUTTON_DOWN && e->sdl.gbutton.button == SDL_GAMEPAD_BUTTON_EAST)))
                        studio.close_library();
                    continue;
                }
                if (controller_testing && (e->sdl.type == SDL_EVENT_GAMEPAD_BUTTON_DOWN ||
                    e->sdl.type == SDL_EVENT_GAMEPAD_BUTTON_UP || e->sdl.type == SDL_EVENT_GAMEPAD_AXIS_MOTION)) continue;
                if (e->sdl.type == SDL_EVENT_GAMEPAD_BUTTON_DOWN) {
                    auto button = e->sdl.gbutton.button;
                    if (button == SDL_GAMEPAD_BUTTON_DPAD_DOWN)
                        focus_step(1);
                    else if (button == SDL_GAMEPAD_BUTTON_DPAD_UP)
                        focus_step(-1);
                    else if (button == SDL_GAMEPAD_BUTTON_DPAD_LEFT)
                        horizontal(-1);
                    else if (button == SDL_GAMEPAD_BUTTON_DPAD_RIGHT)
                        horizontal(1);
                    else if (button == SDL_GAMEPAD_BUTTON_SOUTH ||
                             button == SDL_GAMEPAD_BUTTON_START)
                        activate_focus();
                    else if (button == SDL_GAMEPAD_BUTTON_EAST)
                        back();
                } else if (e->sdl.type == SDL_EVENT_GAMEPAD_AXIS_MOTION) {
                    if (e->sdl.gaxis.axis == SDL_GAMEPAD_AXIS_LEFTY) {
                        auto value = e->sdl.gaxis.value;
                        auto now = SDL_GetTicks();
                        if (std::abs(value) > 18000 && now - last_axis > 200) {
                            focus_step(value > 0 ? 1 : -1);
                            last_axis = now;
                        }
                    } else if (e->sdl.gaxis.axis == SDL_GAMEPAD_AXIS_LEFTX) {
                        auto value = e->sdl.gaxis.value;
                        auto now = SDL_GetTicks();
                        if (std::abs(value) > 18000 && now - last_axis_x > 150) {
                            horizontal(value > 0 ? 1 : -1);
                            last_axis_x = now;
                        }
                    }
                } else if (e->sdl.type == SDL_EVENT_DROP_FILE && e->sdl.drop.data) {
                    if (!busy() && !controller_testing) {
                        if (stage_studio::is_asset_pack(std::filesystem::u8path(e->sdl.drop.data)))
                            run_setup("open-pack", e->sdl.drop.data);
                        else if (!supported) run_setup("assets", e->sdl.drop.data);
                    }
                }
            }
            refresh_controller();
            bool prepared = false, choose_iso = false, setup_changed = false;
            auto message = studio.poll(prepared, choose_iso, setup_changed);
            if (was_browsing && !studio.browsing()) {
                navigation_armed = false;
                if (message.empty()) status(supported ? "" : "Open a complete asset pack or choose Get assets.");
                focus_after_work(supported ? (console_view ? "pack-library" : "library") : "browse-stages");
            }
            if (setup_changed) {
                render_setup();
                if (choose_iso) document->SetClass("asset-open", false);
            }
            if (!message.empty()) {
                const bool failed = setup_changed && studio.setup_progress().state == stage_studio::SetupState::Error;
                if (setup_changed) show_setup_status();
                else status(message);
                controls();
                if (failed && document->IsClassSet("asset-open") && !studio.working())
                    focus_after_work("asset-retry");
            }
            check_studio_preview();
            if (result == 1) break;
            if (choose_iso) needs_iso_picker = true;
            // The OS picker belongs to the setup the player started. If they
            // moved to another page during discovery, present it back on Home.
            if (needs_iso_picker && !studio.browsing() && !settings && !controller_testing && !busy()) {
                needs_iso_picker = false;
                action("asset-iso");
            }
            if (checking_install && !studio.working() && !inspection.valid()) {
                auto dir = stage_studio::active_dir(profile);
                auto catalog = studio.verified_catalog(dir);
                std::string iso;
                if (prepared && !catalog.empty() && dir == checking_dir && stage_studio::has_install(profile) &&
                    stage_studio::regular(stage_studio::share_file(profile)) && stage_studio::use_pack(dir, catalog, iso)) {
                    checked_dir = dir;
                    if (!play_after_check && !start_requested) studio.warm_library();
                    inspect(iso);
                } else {
                    checking_install = false;
                    checked_dir.clear();
                    stage_studio::active.clear();
                    play_after_check = start_requested = supported = false;
                    if (prepared) status("The installed pack changed. Open the complete asset pack again.", true);
                    controls();
                }
            } else if (prepared) {
                check_install(false);
            }
            if (supported && !busy() && SDL_GetTicks() - last_pack_check >= 1000) {
                last_pack_check = SDL_GetTicks();
                if (stage_studio::active_dir(profile) != checked_dir || !stage_studio::has_install(profile) ||
                    !stage_studio::regular(stage_studio::share_file(profile))) check_install(false);
            }
            if (dialog) {
                bool ready;
                std::string path, error;
                {
                    std::lock_guard lock(dialog->mutex);
                    ready = dialog->ready;
                    path = dialog->path;
                    error = dialog->error;
                }
                if (ready) {
                    dialog.reset();
                    if (!error.empty())
                        status("File chooser failed: " + error, true);
                    else if (!path.empty()) {
                        if (dialog_action == "open-pack" || dialog_action == "import-assets") run_setup(dialog_action, path);
                        else if (dialog_action == "asset-iso" && setup_action != "assets")
                            run_setup(setup_action, setup_input, path);
                        else run_setup("assets", path);
                    } else if (dialog_action == "asset-iso") status("Setup canceled. Choose Get assets when you are ready.");
                    controls();
                    if (path.empty() && !document->IsClassSet("asset-open"))
                        focus_after_work(settings ? "choose" : (supported ? "show-pack" : "setup-first"));
                }
            }
            if (inspection.valid() &&
                inspection.wait_for(std::chrono::seconds(0)) == std::future_status::ready)
            {
                finish_inspection();
                controls();
                restore_launch_focus();
                if (return_home && supported) {
                    const char* route = SDL_getenv("MELEE_STUDIO_RETURN_STAGE");
                    if (route && valid_editor_route(route)) {
                        const std::string stage(route);
                        SDL_unsetenv_unsafe("MELEE_STUDIO_RETURN_STAGE");
                        studio.library(false, stage);
                    }
                }
                if (play_after_check) {
                    play_after_check = false;
                    if (supported) begin_game();
                } else if (start_requested) {
                    start_requested = false;
                    if (supported) action("start-configured");
                }
            }
            if (verification.valid()) {
                auto percent = progress.load();
                if (percent != last_progress && !cancel) {
                    status("Verifying disc / " + std::to_string(percent) + "%");
                    last_progress = percent;
                }
                if (verification.wait_for(std::chrono::seconds(0)) == std::future_status::ready) {
                    auto checked = verification.get();
                    if (checked.state == launcher::VerifyState::Error)
                        supported = false;
                    if (identity(prefs.disc) != verification_identity)
                        status("Disc changed during verification. Verify it again.", true);
                    else
                        status(checked.message, checked.state == launcher::VerifyState::Mismatch ||
                                                    checked.state == launcher::VerifyState::Error);
                    controls();
                    focus_after_work("verify");
                }
            }
            if (supported && !busy() && SDL_GetTicks() - last_identity_check > 1000) {
                last_identity_check = SDL_GetTicks();
                if (identity(prefs.disc) != selected_identity) {
                    supported = false;
                    status("The installed game changed. Open your asset pack again.", true);
                    controls();
                }
            }
            if (SDL_GetTicks() - last_network_status >= 250) {
                refresh_network_status(document);
                last_network_status = SDL_GetTicks();
            }
            {
                // Queued launches already report shader progress in the main status.
                const uint32_t pending = shaders_waited ? 0 : pending_pipelines();
                if (pending != last_shader_pending) {
                    last_shader_pending = pending;
                    text("shader-status",
                        pending ? shader_preparation_text(pending) : "");
                }
            }
            if (shaders_waited && result == -2) {
                const uint32_t pending = pending_pipelines();
                if (pending == 0) {
                    SDL_Log("Launcher: pipelines built, starting the game");
                    shaders_waited = false;
                    check_install(true);
                } else if (pending != last_pending) {
                    last_pending = pending;
                    status(shader_preparation_text(pending) + ". Your game will start automatically.");
                }
            }
            if (result != -2)
                break;
            // Initial disc inspection also refreshes the selected category.
            // Focus after that refresh, once the returned Connect UI is ready.
            if (connect_port_focus_pending && supported && !busy()) {
                if (!settings) {
                    action("connect");
                    document->SetClass("show-ports", true);
                }
                connect_port_focus_pending = settings && tab == 4 && !focus_connection_port(document);
            }
            if (!studio.embedded() && aurora_begin_frame())
                aurora_end_frame();
            /* Spend the idle time until the next frame on the pipeline queue:
             * with worker threads this only waits, as a plain delay did;
             * without them (Android) it builds queued pipelines here, the only
             * place they are built before a match. */
            const uint64_t idle_start = SDL_GetTicks();
            aurora_wait_pipelines(8);
            const uint64_t idle = SDL_GetTicks() - idle_start;
            if (idle < 8)
                SDL_Delay(uint32_t(8 - idle));
        }
        return result;
    }
};
std::unique_ptr<Launcher> preview_launcher;

void configure_game_photos() {
    const char* override_data = SDL_getenv("MELEE_STAGE_BUILDER_DATA");
    const auto data_path = override_data ? std::string(override_data) :
        (stage_studio::active.empty() ? std::string() : stage_studio::utf8(stage_studio::active / "stage-builder.nmsb"));
    const char* cache = SDL_getenv("MELEE_CACHE_DIR");
    const auto cache_path = cache ? std::string(cache) : stage_studio::utf8(config_path.parent_path());
    const auto profile = stage_studio::utf8(config_path.parent_path());
    const auto game_disc = preview_stage.empty() ? prefs.disc : stage_studio::utf8(stage_studio::active / "game.iso");
    pc_photo_jobs_configure(executable_path().c_str(), game_disc.c_str(), data_path.c_str(),
                            cache_path.c_str(), profile.c_str());
}

}  // namespace

extern "C" bool pc_launcher_returning_to_connect(void) { return return_to_connect; }
extern "C" bool pc_launcher_restarting(void) { return return_to_connect || return_home; }
extern "C" bool pc_launcher_process_arguments(int argc, char* argv[]) {
    unsigned long parent = 0;
    for (int i = 1; i < argc; ++i) {
        if (std::strcmp(argv[i], "--return-to-connect") == 0)
            return_to_connect = true;
        else if (std::strcmp(argv[i], "--return-home") == 0)
            return_home = true;
        else if (std::strcmp(argv[i], "--wait-for-parent") == 0) {
            if (++i == argc) return false;
            char* end = nullptr;
            parent = std::strtoul(argv[i], &end, 10);
            if (!parent || *end || parent > UINT32_MAX) return false;
        }
    }
    if (!parent) return true;
    if (!return_to_connect && !return_home) return false;
#if defined(_WIN32)
    if (parent == GetCurrentProcessId()) return false;
    HANDLE process = OpenProcess(SYNCHRONIZE, FALSE, DWORD(parent));
    if (!process) return GetLastError() == ERROR_INVALID_PARAMETER;
    const DWORD result = WaitForSingleObject(process, 60000);
    CloseHandle(process);
    return result == WAIT_OBJECT_0;
#elif defined(__APPLE__) || defined(__linux__)
    if (parent > INT32_MAX || parent == static_cast<unsigned long>(getpid())) return false;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(60);
    while (kill(static_cast<pid_t>(parent), 0) == 0 || errno == EPERM) {
        if (std::chrono::steady_clock::now() >= deadline) return false;
        std::this_thread::sleep_for(std::chrono::milliseconds(25));
    }
    return errno == ESRCH;
#else
    return false;
#endif
}

extern "C" void pc_launcher_configure(AuroraConfig* config) {
    config_path = std::filesystem::path(config->userPath ? config->userPath : ".") / "launcher.cfg";
    prefs = launcher::load_preferences(config_path);
    // Only a successful complete-asset check can select a playable disc.
    prefs.disc.clear();
    stage_studio::active.clear();
    pc_match_health_init(config->userPath ? config->userPath : ".");
    pc_match_health_set_probe(prefs.google_probe);
    pc_flight_recorder_init(config->userPath ? config->userPath : ".");
    pc_flight_recorder_set_enabled(prefs.flight_recorder);
#if MELEE_STAGE_BUILDER_MOD
    prefs.widescreen = 0; // The shared editor projects its cursor through this camera.
#endif
    prefs.check_updates = false; // This private integration never installs upstream releases.
    pc_net_set_input_delay(prefs.net_delay);
    pc_net_set_simulated_latency(prefs.simulated_latency_ms, prefs.simulated_jitter_ms);
    if (prefs.install_id == 0) {
        prefs.install_id = std::random_device{}() | uint64_t(std::random_device{}()) << 32 | 1;
        std::string error;
        if (!launcher::save_preferences(config_path, prefs, error))
            SDL_Log("%s", error.c_str());
    }
    config->startFullscreen = prefs.fullscreen;
#ifdef __ANDROID__
    pc_android_set_fullscreen(prefs.fullscreen);
#endif
    config->msaa = prefs.msaa;
    config->maxTextureAnisotropy = prefs.anisotropy;
    if (!std::getenv("MELEE_VSYNC"))
        config->vsync = prefs.vsync;
    if (!std::getenv("MELEE_BACKEND")) {
#if defined(__APPLE__)
        config->desiredBackend = BACKEND_METAL;
#else
        if (prefs.backend == 1)
            config->desiredBackend = BACKEND_D3D12;
        else if (prefs.backend == 2)
            config->desiredBackend = BACKEND_VULKAN;
        else if (prefs.backend == 3)
            config->desiredBackend = BACKEND_D3D11;
        else
            config->desiredBackend = BACKEND_AUTO;
#endif
    }
}

static std::filesystem::path pc_resources_path() {
#if defined(__ANDROID__)
    return "";
#elif defined(__APPLE__)
    const char* base = SDL_GetBasePath();
    std::filesystem::path p = std::filesystem::path(base ? base : ".");
    std::error_code ec;
    if (std::filesystem::exists(p / "resources", ec) && !ec)
        return p / "resources";
    return p;
#else
    const char* base = SDL_GetBasePath();
    return std::filesystem::path(base ? base : ".") / "resources";
#endif
}

extern "C" bool pc_launcher_open_asset_argument(const char* path) {
    const auto file = std::filesystem::u8path(path);
    if (!stage_studio::is_asset_pack(file)) return false;
    std::error_code ec;
    const auto absolute = std::filesystem::absolute(file, ec);
    requested_asset_pack = stage_studio::utf8(ec ? file : absolute);
    return true;
}

extern "C" int pc_launcher_run(const char* command_line_disc, SDL_Window* window) {
    try {
        app_window = window;
        if (!SDL_getenv("MELEE_WINDOW_TITLE")) SDL_SetWindowTitle(window, "Melee Stage Builder");
        std::string error;
        const bool photo_worker = SDL_getenv("MELEE_STAGE_PHOTO_OUTPUT") && SDL_getenv("MELEE_STAGE_TEST_CONFIG");
        bool start_requested = false;
        if (command_line_disc && !photo_worker) {
            std::error_code ec;
            auto installed = stage_studio::active_dir(config_path.parent_path());
            start_requested = !installed.empty() && std::filesystem::equivalent(
                std::filesystem::u8path(command_line_disc), installed / "game.iso", ec);
            if (!start_requested) error = "Open your complete asset pack to play.";
        }
        if (command_line_disc && photo_worker) {
            auto info = launcher::inspect_disc(command_line_disc);
            if (info.supported && aurora_dvd_open(command_line_disc) && load_stage_graphics(config_path.parent_path())) {
                prefs.disc = (std::string(command_line_disc).rfind("content://", 0) == 0) ?
                                 command_line_disc :
                                 std::filesystem::absolute(command_line_disc).string();
                if (!launcher::save_preferences(config_path, prefs, error))
                    SDL_Log("%s", error.c_str());
                // A direct interactive launch uses the same preparation gate as Play.
                start_requested = true;
            } else {
                aurora_dvd_close();
                error = info.supported ?
                            "Could not load the requested disc. Choose another image." :
                            info.message;
            }
        }
        if (photo_worker && !start_requested) {
            SDL_Log("Stage photo: %s", error.empty() ? "A verified pack disc is required." : error.c_str());
            return -1;
        }
        ensure_host_shortcut_layer();
        auto* context = aurora::rmlui::get_context();
        if (!context) {
            SDL_Log("Launcher: RmlUi context is unavailable.");
            return -1;
        }
        auto resources = pc_resources_path();
        if (!load_menu_fonts(resources))
            return -1;
        aurora::rmlui::set_ui_scale(host_chrome_scale(SDL_GetWindowDisplayScale(app_window), prefs.scale));
        aurora_set_resampler(static_cast<AuroraSampler>(prefs.filter_mode));
        // The private renderer already checked the complete disc against its
        // data manifest and opened it above. Going through the interactive home
        // and Play handlers would read the same 1.46 GB ISO two more times.
        if (photo_worker) return 1;
        auto* document = context->LoadDocument((resources / "launcher.rml").string());
        if (!document) {
            SDL_Log("Launcher: could not load launcher.rml");
            return -1;
        }
        if (aurora_shader_preparation() == AURORA_SHADER_PREPARATION_RESTORE) {
            uint64_t scene = 0;
            std::ifstream(config_path.parent_path() / "last-editor-graphics.txt") >> scene;
            aurora_prefetch_editor_scene(scene);
        }
        auto launcher = std::make_unique<Launcher>(window, document);
        const int result = launcher->run(error, start_requested, command_line_disc ? command_line_disc : "");
        if (result == 1) configure_game_photos();
        if (!preview_stage.empty()) preview_launcher = std::move(launcher);
        return result;
    } catch (const std::exception& e) {
        SDL_Log("Launcher failed: %s", e.what());
        return -1;
    }
}

// In-game settings use the same preferences and RmlUi context as the launcher.
#include <dolphin/vi.h>
#include <dolphin/pad.h>
extern "C" void pc_audio_set_volume(float volume);
extern "C" void pc_audio_set_music_volume(float volume);
extern "C" void pc_audio_set_sfx_volume(float volume);
extern "C" void pc_audio_set_reverb(bool on);
// Melee's own menu bank: 0 is back/cancel, 1 confirm, 2 the cursor tick.
extern "C" void lbAudioAx_80024030(int);
enum { SFX_BACK = 0, SFX_CONFIRM = 1, SFX_MOVE = 2 };
namespace {
class PortMenu final : public Rml::EventListener {
public:
    Rml::ElementDocument* document = nullptr;
    Rml::ElementDocument* counter = nullptr;
    Rml::ElementDocument* toolbar = nullptr;
    Rml::ElementDocument* diagnostics = nullptr;
    Rml::ElementDocument* quality = nullptr;
    bool diagnostics_open = false;
    bool report_open = false;
    uint64_t report_opened_match = 0;
    bool native_chrome = false, quality_interacting = false, quality_quiet = false;
    uint64_t quality_match_key = 0;
    std::vector<std::pair<std::string,std::string>> quality_options;
    uint64_t last_quality = 0;
    SDL_Window* window = nullptr;
    bool open = false;
    // Set while the menu writes its own widgets: suppresses the Change and
    // Focus events that echo back, which would otherwise loop or chatter.
    bool quiet = false;
    uint64_t last_fps = 0, last_axis_y = 0, last_axis_x = 0, last_network_status = 0;
    int tab = 0;
    u32 pad_port = 0;
    // -1 when idle, otherwise the mapping slot waiting for input. Axis slots
    // index the axis table instead of the button table.
    int binding = -1;
    bool binding_axis = false, pad_devices_changed = false;
    // The press that opened the prompt has to be released first, or the A
    // that selected the row binds itself immediately.
    bool binding_armed = false;
    std::vector<std::string> focus_ids;
    Rml::Element* current_row = nullptr;
    // Resizing the framebuffer allocates a fresh, empty texture. While the
    // overlay pauses the game nothing redraws it, so the frozen frame behind
    // the menu would go black: hold the change until the menu closes.
    bool resize_pending = false;
    bool connection_waiting = false, connection_opened_menu = false;
    int connection_previous_tab = 0;
    bool confirm_session = false, confirm_return = true, confirm_connect = false;
    bool chrome_initialized = false, chrome_visible = false;
    float chrome_density = 0.f;
    float chrome_ui_density = 0.f;
    int chrome_view_height = 0, chrome_view_width = 0;

    void label_stop_action() {
        const bool preview = !preview_stage.empty();
        if (auto* stop = document ? document->GetElementById("stop-game") : nullptr) {
            stop->SetInnerRML(preview ? "<span>Return to library</span>" : "<span>Back to Home</span>");
            stop->SetAttribute("data-desc", preview ? "Save your stage and return to the library." : "Stop this game and return to Home.");
        }
        if (auto* stop = toolbar ? toolbar->GetElementById("app-stop") : nullptr)
            stop->SetInnerRML(preview ? "Return to library" : "Back to Home");
    }
    void update_chrome() {
        if (native_chrome) {
            const PcNativeChromeState state{true, window_fullscreen(window), prefs.connection_quality_hud,
                prefs.match_health_hud, pc_match_health_probe_enabled(), grCustomLiveEditorIsActive(),
                bool(grCustomEditDesktopState()->active), !preview_stage.empty()};
            pc_native_chrome_update(&state);
        }
        if (toolbar) {
            if (auto* item = toolbar->GetElementById("app-edit-play"))
                item->SetProperty("display", grCustomLiveEditorIsActive() && !grCustomEditDesktopState()->active ? "inline-block" : "none");
        }
        const bool shown = toolbar && !native_chrome && !is_mobile && !window_fullscreen(window);
        const auto* context = aurora::rmlui::get_context();
        const float ui_density = context ? context->GetDensityIndependentPixelRatio() : 1.f;
        const int view_height = context ? context->GetDimensions().y : 0;
        const int view_width = context ? context->GetDimensions().x : 0;
        // The shared menu's explicit UI scale replaces RmlUi's automatic DPI
        // ratio. Host chrome still needs native display scaling: 32 logical
        // points must reserve 64 pixels on a Retina screen, not 32 pixels.
        const float density = host_chrome_scale(window ? SDL_GetWindowDisplayScale(window) : 1.f, ui_density);
        if (chrome_initialized && chrome_visible == shown && chrome_density == density &&
            chrome_ui_density == ui_density && chrome_view_height == view_height && chrome_view_width == view_width)
            return;
        chrome_initialized = true;
        chrome_visible = shown;
        chrome_density = density;
        chrome_ui_density = ui_density;
        chrome_view_height = view_height;
        chrome_view_width = view_width;
        if (!shown && diagnostics_open) set_diagnostics_open(false);
        const float height = shown ? 32.f * density : 0.f;
        if (toolbar) {
            toolbar->SetProperty("font-size", std::to_string(14.f * density) + "px");
            toolbar->SetProperty("height", std::to_string(32.f * density) + "px");
            if (shown && !toolbar->IsVisible())
                toolbar->Show(Rml::ModalFlag::None, Rml::FocusFlag::None);
            else if (!shown && toolbar->IsVisible())
                toolbar->Hide();
        }
        if (document) {
            document->SetClass("windowed", shown);
            if (shown) document->SetProperty("padding-top", std::to_string(height + 10.f * ui_density) + "px");
            else document->RemoveProperty("padding-top");
        }
        if (counter) counter->SetProperty("top", std::to_string(height + 8.f * ui_density) + "px");
        size_diagnostics_documents(quality, diagnostics, density, height, view_width, view_height);
#if defined(__APPLE__) && !TARGET_OS_IPHONE
        document_text(toolbar, "fullscreen-shortcut", "Command + Enter");
#endif
        aurora_set_host_top_inset(height);
        if (document && open) label("display", display_mode());
    }
    void native_actions() {
        const unsigned actions = pc_native_chrome_take_actions();
        if (actions & PC_NATIVE_EDIT_PLAY) live_edit_toggle = true;
        if (actions & PC_NATIVE_STAGE_PHOTO) pc_stage_photo_request();
        if (const int photo = pc_stage_photo_take_editor_result()) {
            live_edit_toggle = true;  // The picture needed a clean stage; now go back to editing.
            stage_editor_ui::notify(photo > 0 ? "Stage photo saved" : "Could not save the stage photo");
        }
        if (actions & PC_NATIVE_STAGE_FIGHTER) live_edit_fighter = true;
        if (actions & PC_NATIVE_STAGE_CONTROLS) stage_editor_ui::toggle_help();
        if (actions & PC_NATIVE_SETTINGS) { if (!open) toggle(); }
        if (actions & PC_NATIVE_QUALITY) diagnostics_action("diag-quality");
        if (actions & PC_NATIVE_COMPACT) diagnostics_action("diag-counters");
        if (actions & PC_NATIVE_INTERNET) diagnostics_action("diag-google");
        if (actions & PC_NATIVE_DETAILS) diagnostics_action("diag-details");
        if (actions & PC_NATIVE_FULLSCREEN) { toggle_fullscreen(window); refresh(); }
        if (actions & PC_NATIVE_STOP) { if (!confirm_session) request_session_end(true); }
    }
    void quality_release() {
        report_open = false;
        quality_interacting = false;
        if (quality) {
            quality->SetClass("inspecting", false);
            if (auto* select = dynamic_cast<Rml::ElementFormControlSelect*>(quality->GetElementById("quality-window")))
                select->HideSelectBox();
            if (auto* focus = quality->GetContext()->GetFocusElement(); focus && focus->GetOwnerDocument() == quality)
                focus->Blur();
        }
        PADBlockInput(open || diagnostics_open || pc_native_chrome_tracking());
    }
    void quality_engage() {
        if (quality_interacting) return;
        quality_interacting = true;
        if (quality) quality->SetClass("inspecting", true);
        PADBlockInput(true);
    }
    static std::string duration_text(uint64_t ns) {
        const auto total = ns / 1000000000ull;
        char text[48]; std::snprintf(text, sizeof(text), "%llu:%02llu", total / 60, total % 60);
        return text;
    }
    static std::string match_title(const PcHealthMatchInfo& info) {
        return info.stage_name[0] ? info.stage_name : "Match";
    }
    static std::string match_caption(const PcHealthMatchInfo& info) {
        std::string text = info.fighter_names[0][0] ? info.fighter_names[0] : "Player 1";
        text += " / "; text += info.fighter_names[1][0] ? info.fighter_names[1] : "Player 2";
        return text + " · " + duration_text(info.duration_ns);
    }
    void quality_history_options() {
        if (!quality) return;
        auto* select = dynamic_cast<Rml::ElementFormControlSelect*>(quality->GetElementById("quality-window"));
        if (!select) return;
        std::vector<std::pair<std::string,std::string>> options;
        for (unsigned i=0; i<PC_HEALTH_WINDOW_COUNT; ++i)
            options.emplace_back("w:"+std::to_string(i), quality_ui::window_name(i));
        for (unsigned i=0; i<pc_match_health_history_count(); ++i) {
            PcHealthMatchInfo info{};
            if (pc_match_health_history_info(i,&info)) {
                const std::string when = i == 0 ? "Last match" : std::to_string(i + 1) + " matches ago";
                options.emplace_back("m:"+std::to_string(info.key), when+" · "+match_title(info)+" · "+match_caption(info));
            }
        }
        const std::string value = quality_match_key ? "m:"+std::to_string(quality_match_key) : "w:"+std::to_string(prefs.quality_window);
        if (options != quality_options) {
            quality_quiet = true;
            select->RemoveAll();
            for (const auto& [key,title] : options) {
                auto option = quality->CreateElement("option");
                option->SetAttribute("value", key);
                option->AppendChild(quality->CreateTextNode(title));
                select->Add(std::move(option));
            }
            quality_options = std::move(options);
            select->SetValue(value);
            quality_quiet = false;
        } else if (select->GetValue() != value) {
            quality_quiet = true; select->SetValue(value); quality_quiet = false;
        }
    }
    void quality_choose(const Rml::String& value) {
        if (quality_quiet || value.size()<3 || value[1]!=':') return;
        uint64_t number = 0;
        const auto result=std::from_chars(value.data()+2,value.data()+value.size(),number);
        if (result.ec!=std::errc{} || result.ptr!=value.data()+value.size()) return;
        if (value[0]=='w' && number<PC_HEALTH_WINDOW_COUNT) {
            prefs.quality_window=int(number); quality_match_key=0;
        } else if (value[0]=='m') {
            PcHealthQualitySnapshot local{},peer{};uint64_t age=0;
            if (!pc_match_health_history_get(number,&local,&peer,&age)) return;
            quality_match_key=number;
        } else return;
        last_quality=0;
        std::string error;
        if (!launcher::save_preferences(config_path,prefs,error)) SDL_Log("Diagnostics preference: %s",error.c_str());
    }
    void quality_step(int direction) {
        const int count=int(pc_match_health_history_count());
        if (!count) return;
        int index=-1;
        for (int i=0;i<count;++i) {PcHealthMatchInfo info{};pc_match_health_history_info(i,&info);if(info.key==quality_match_key)index=i;}
        if (!quality_match_key && prefs.quality_window==PC_HEALTH_LAST_MATCH) index=0;
        index+=direction;
        if (index<0) {quality_choose("w:0");return;}
        index=std::min(index,count-1);
        PcHealthMatchInfo info{};
        if(pc_match_health_history_info(unsigned(index),&info)) quality_choose("m:"+std::to_string(info.key));
    }
    bool diagnostics_gamepad(const SDL_Event& e) {
        if (!diagnostics_open) return false;
        {
            if (e.type == SDL_EVENT_GAMEPAD_BUTTON_DOWN) {
                const auto button = e.gbutton.button;
                if (button == SDL_GAMEPAD_BUTTON_DPAD_UP) diagnostics_focus_step(-1);
                else if (button == SDL_GAMEPAD_BUTTON_DPAD_DOWN) diagnostics_focus_step(1);
                else if (button == SDL_GAMEPAD_BUTTON_SOUTH) {
                    auto* focus = diagnostics->GetContext()->GetFocusElement();
                    if (focus) diagnostics_action(focus->GetId());
                } else if (button == SDL_GAMEPAD_BUTTON_EAST || button == SDL_GAMEPAD_BUTTON_START ||
                           button == SDL_GAMEPAD_BUTTON_GUIDE || button == prefs.menu_button) set_diagnostics_open(false);
            } else if (e.type == SDL_EVENT_GAMEPAD_AXIS_MOTION && e.gaxis.axis == SDL_GAMEPAD_AXIS_LEFTY &&
                       std::abs(e.gaxis.value) > 18000 && SDL_GetTicks() - last_axis_y > 200) {
                diagnostics_focus_step(e.gaxis.value > 0 ? 1 : -1);
                last_axis_y = SDL_GetTicks();
            }
            return true;
        }
    }
    void refresh_diagnostics_actions() {
        document_text(diagnostics, "diag-quality", std::string("Connection quality: ") + (prefs.connection_quality_hud ? "On" : "Off"));
        document_text(diagnostics, "diag-window", std::string("History: ") + quality_ui::window_name(prefs.quality_window));
        document_text(diagnostics, "diag-counters", std::string("Compact counters: ") + (prefs.match_health_hud ? "On" : "Off"));
        document_text(diagnostics, "diag-google", std::string("Internet check: ") + (pc_match_health_probe_enabled() ? "On" : "Off"));
    }
    void set_diagnostics_open(bool next) {
        if (!diagnostics || diagnostics_open == next) return;
        diagnostics_open = next;
        // The popup uses exactly the menu's timestamped input-neutral gate.
        // Closing it must not unblock an underlying F1 settings page.
        PADBlockInput(open || diagnostics_open || quality_interacting || pc_native_chrome_tracking());
        if (next) {
            refresh_diagnostics_actions();
            diagnostics->Show();
            if (auto* first = diagnostics->GetElementById("diag-details")) first->Focus();
        } else {
            diagnostics->Hide();
            if (open && document) {
                if (auto* resume = document->GetElementById("resume")) resume->Focus();
            }
        }
    }
    void diagnostics_focus_step(int direction) {
        static const std::vector<std::string> ids = {"diag-details", "diag-quality", "diag-window", "diag-counters", "diag-google"};
        auto* focus = diagnostics->GetContext()->GetFocusElement();
        auto it = std::find(ids.begin(), ids.end(), focus ? focus->GetId() : "");
        int index = it == ids.end() ? 0 : int(it - ids.begin());
        if (auto* next = diagnostics->GetElementById(ids[(index + direction + int(ids.size())) % ids.size()])) next->Focus();
    }
    void diagnostics_action(const Rml::String& id) {
        if (id == "quality-files") { open_recordings(); return; }
        if (id == "quality-previous" || id == "quality-next") { quality_step(id=="quality-previous" ? 1 : -1); return; }
        if (id == "quality-close") { prefs.connection_quality_hud=false; quality_release(); }
        else if (id == "quality-window") return; // real select handles Change
        else if (id.starts_with("quality-") && id.ends_with("-toggle")) {
            const auto section=id.substr(0,id.size()-7)+"-section";
            if (auto* element=quality->GetElementById(section)) element->SetClass("expanded",!element->IsClassSet("expanded"));
            return;
        }
        if (id == "diag-details") {
            set_diagnostics_open(false);
            if (open) toggle();
            PcHealthMatchInfo latest{}, current{};
            report_open = true;
            report_opened_match = pc_match_health_current_info(&current) ? current.key : 0;
            quality_match_key = pc_match_health_history_info(0, &latest) ? latest.key : 0;
            if (!quality_match_key) prefs.quality_window = PC_HEALTH_CURRENT_MATCH;
            last_quality = 0;
            update_quality();
            if (quality) {
                if (auto* history = quality->GetElementById("quality-window")) history->Focus();
            }
            refresh_diagnostics_actions();
            return;
        }
        if (id == "diag-quality") { prefs.connection_quality_hud = !prefs.connection_quality_hud; if (!prefs.connection_quality_hud) quality_release(); }
        else if (id == "diag-counters") prefs.match_health_hud = !prefs.match_health_hud;
        else if (id == "diag-google") {
            prefs.google_probe = !prefs.google_probe;
            pc_match_health_set_probe(prefs.google_probe);
        } else if (id == "diag-window") { quality_match_key=0; prefs.quality_window = (prefs.quality_window + 1) % PC_HEALTH_WINDOW_COUNT; }
        else if (id != "quality-close") return;
        std::string error;
        if (!launcher::save_preferences(config_path, prefs, error)) SDL_Log("Diagnostics preference: %s", error.c_str());
        refresh_diagnostics_actions();
        if (open) refresh_match_health(document);
        last_quality = 0;
    }
    bool chrome_event(Rml::Event& event) {
        auto* source = event.GetTargetElement();
        auto* owner = source ? source->GetOwnerDocument() : nullptr;
        if (owner == diagnostics && diagnostics_open) {
            if (event.GetId() == Rml::EventId::Keydown) {
                const auto key = event.GetParameter<int>("key_identifier", 0);
                if (key == Rml::Input::KI_ESCAPE) set_diagnostics_open(false);
                else if (key == Rml::Input::KI_UP) diagnostics_focus_step(-1);
                else if (key == Rml::Input::KI_DOWN || key == Rml::Input::KI_TAB) diagnostics_focus_step(1);
                else if (key == Rml::Input::KI_RETURN || key == Rml::Input::KI_SPACE) {
                    auto* focus = diagnostics->GetContext()->GetFocusElement();
                    if (focus) diagnostics_action(focus->GetId());
                }
                event.StopPropagation();
            } else if (event.GetId() == Rml::EventId::Click) {
                while (source && source != diagnostics && source->GetTagName() != "button") source = source->GetParentNode();
                if (source && source != diagnostics) diagnostics_action(source->GetId());
                else set_diagnostics_open(false);
                event.StopPropagation();
            }
            return true;
        }
        if (owner == quality) {
            if (!quality->IsVisible() || quality_quiet) return true;
            if (event.GetId() == Rml::EventId::Change && source->GetId()=="quality-window")
                quality_choose(event.GetParameter<Rml::String>("value",""));
            else if (event.GetId() == Rml::EventId::Focus) quality_engage();
            else if (event.GetId() == Rml::EventId::Keydown && event.GetParameter<int>("key_identifier",0)==Rml::Input::KI_ESCAPE) {
                quality_release(); event.StopPropagation();
            } else if (event.GetId() == Rml::EventId::Keydown && source->GetTagName() == "button") {
                const auto key = event.GetParameter<int>("key_identifier", 0);
                if (key == Rml::Input::KI_RETURN || key == Rml::Input::KI_SPACE) {
                    quality_engage();
                    diagnostics_action(source->GetId());
                    event.StopPropagation();
                }
            } else if (event.GetId() == Rml::EventId::Click) {
                while (source && source != quality && source->GetTagName() != "button") source = source->GetParentNode();
                if (source && source != quality) { quality_engage(); diagnostics_action(source->GetId()); }
            }
            return true;
        }
        if (owner != toolbar) return false;
        if (event.GetId() != Rml::EventId::Click || !toolbar->IsVisible()) return true;
        while (source && source != toolbar && source->GetTagName() != "button") source = source->GetParentNode();
        if (!source || source == toolbar) return true;
        const auto id = source->GetId();
        if (id == "app-diagnostics") set_diagnostics_open(!diagnostics_open);
        else {
            set_diagnostics_open(false);
            if (id == "app-edit-play") live_edit_toggle = true;
            else if (id == "app-settings") { if (!open) toggle(); }
            else if (id == "app-fullscreen") { toggle_fullscreen(window); refresh(); }
            else if (id == "app-stop" && !confirm_session) request_session_end(true);
        }
        return true;
    }
    void update_quality() {
        if (!quality) return;
        if (report_open) {
            PcHealthMatchInfo current{};
            if (pc_match_health_current_info(&current) && current.key != report_opened_match)
                quality_release();
        }
        if ((!report_open && !prefs.connection_quality_hud) || open || diagnostics_open) {
            if (quality_interacting) quality_release();
            if (quality->IsVisible()) quality->Hide();
            return;
        }
        const bool newly_visible = !quality->IsVisible();
        if (newly_visible) quality->Show(Rml::ModalFlag::None, Rml::FocusFlag::None);
        const auto now = SDL_GetTicks();
        if (!newly_visible && last_quality && now - last_quality < 1000) return;
        last_quality = now;
        PcHealthQualitySnapshot local{}, peer{};
        PcHealthMatchInfo info{};
        uint64_t peer_age = 0;
        bool has_peer=false;
        if (quality_match_key) {
            if (!pc_match_health_history_get(quality_match_key,&local,&peer,&peer_age)) {
                quality_match_key=0; prefs.quality_window=PC_HEALTH_LAST_MATCH;
            } else {
                has_peer=peer.flags & PC_HEALTH_QUALITY_HAS_DATA;
                for(unsigned i=0;i<pc_match_health_history_count();++i) {
                    PcHealthMatchInfo candidate{};pc_match_health_history_info(i,&candidate);
                    if(candidate.key==quality_match_key){info=candidate;break;}
                }
            }
        }
        if (!quality_match_key) {
            pc_match_health_quality(prefs.quality_window, &local);
            has_peer=pc_match_health_quality_peer(prefs.quality_window, &peer, &peer_age);
            pc_match_health_selection_info(prefs.quality_window,&info);
        }
        quality_history_options();
        const auto view = quality_ui::make(local, peer, has_peer, peer_age);
        document_text(quality, "quality-frame-report", view.frame_report);
        const auto row = [this](const char* id, const quality_ui::Line& line) {
            const std::string badge = std::string(id) + "-badge";
            document_text(quality, badge.c_str(), line.badge);
            document_text(quality,(std::string(id)+"-detail").c_str(),line.detail);
            for(unsigned i=0;i<3;++i) document_text(quality,(std::string(id)+"-value-"+std::to_string(i+1)).c_str(),line.values[i]);
            if (auto* element = quality->GetElementById(badge)) {
                element->SetClass("green", line.rating == PC_HEALTH_GREEN);
                element->SetClass("yellow", line.rating == PC_HEALTH_YELLOW);
                element->SetClass("red", line.rating == PC_HEALTH_RED);
            }
        };
        row("quality-local-computer", view.local_computer); row("quality-peer-computer", view.peer_computer);
        row("quality-network", view.network);
        row("quality-local-google", view.local_google); row("quality-peer-google", view.peer_google);
        document_text(quality,"quality-local-pauses",view.local_pauses);
        document_text(quality,"quality-peer-pauses",view.peer_pauses);
        document_text(quality,"quality-local-rollbacks",view.local_rollbacks);
        document_text(quality,"quality-peer-rollbacks",view.peer_rollbacks);
        document_text(quality,"quality-match-detail",view.match_detail);
        std::string coverage = view.coverage;
        if (info.match_count && (info.completed || quality_match_key))
            coverage += "; Friend data for " + std::to_string(info.peer_match_count) + "/" + std::to_string(info.match_count) + " matches";
        document_text(quality, "quality-coverage", coverage);
        document_text(quality,"quality-summary",view.summary);
        const bool individual=quality_match_key || prefs.quality_window==PC_HEALTH_CURRENT_MATCH || prefs.quality_window==PC_HEALTH_LAST_MATCH;
        if (individual) {
            document_text(quality,"quality-match-title",info.key ? match_title(info) : "No match yet");
            document_text(quality,"quality-match-meta",info.key ? match_caption(info) : "Play a match to start history");
        } else if (prefs.quality_window==PC_HEALTH_LAST_5_MATCHES || prefs.quality_window==PC_HEALTH_ALL_MATCHES) {
            document_text(quality,"quality-match-title",std::to_string(info.match_count)+" completed matches");
            document_text(quality,"quality-match-meta","This session · "+duration_text(info.duration_ns)+" played");
        } else {
            document_text(quality,"quality-match-title",quality_ui::window_name(prefs.quality_window));
            document_text(quality,"quality-match-meta","Recent connection history");
        }
    }

    void cancel_session() {
        confirm_session = false;
        document->SetClass("confirm-session", false);
        if (auto* e = document->GetElementById("resume")) e->Focus();
    }
    void request_session_end(bool reconnect) {
        if (reconnect && !preview_stage.empty()) {
            if (open) toggle();
            if (grCustomLiveEditorIsActive()) live_edit_library = true;
            else preview_return_requested = true;
            return;
        }
        if (!open) toggle();
        confirm_session = true;
        confirm_return = reconnect;
        confirm_connect = false;
        document->SetClass("confirm-session", true);
        const bool online = pc_net_active();
        label("session-title", reconnect ? (online ? "Disconnect from this game?" : "Stop this game?") : "Quit Melee Stage Builder?");
        label("session-message", reconnect ?
            "You will return to Home. Unsaved stage edits will be lost." :
            "Unsaved stage edits will be lost.");
        label("session-confirm", reconnect ? "Back to Home" : "Quit app");
        if (auto* e = document->GetElementById("session-cancel")) e->Focus();
    }

    bool navigation_tab_visible(int index) const {
        if (index == 2 || index == 5) return document->IsClassSet("advanced-open");
        if (index == 4) return document->IsClassSet("connection-visible");
        return index >= 0 && index < int(std::size(tab_ids) - 1);
    }
    std::vector<std::string> sidebar_focus() const {
        std::vector<std::string> ids;
        for (const char* id : {"resume", "match-report", "tab-graphics", "tab-audio", "tab-controls", "tab-online",
                              "menu-advanced", "tab-cheats", "tab-debug", "stop-game", "quit-game"}) {
            auto* e = document->GetElementById(id);
            if (e && e->IsVisible(true) && !e->IsPseudoClassSet("disabled")) ids.emplace_back(id);
        }
        return ids;
    }
    void refresh_sidebar() {
        PcNetStatus state{};
        pc_net_get_status(&state);
        if (auto* report = document->GetElementById("match-report"))
            report->SetProperty("display", state.connected || pc_match_health_history_count() ? "block" : "none");
        document->SetClass("connection-visible", state.active || state.connected || state.listening || state.failed);
        if (!navigation_tab_visible(tab)) {
            const bool was_quiet = quiet;
            show_tab(0);
            quiet = was_quiet;
        }
    }
    void toggle_advanced() {
        const bool expanded = !document->IsClassSet("advanced-open");
        document->SetClass("advanced-open", expanded);
        label("menu-advanced-label", expanded ? "Advanced −" : "Advanced +");
        if (!navigation_tab_visible(tab)) show_tab(0);
        if (auto* e = document->GetElementById("menu-advanced")) {
            e->SetAttribute("aria-expanded", expanded ? "true" : "false");
            e->Focus();
            e->ScrollIntoView();
        }
    }
    static bool is_sidebar(const Rml::String& id) {
        return index_of(tab_ids, id) >= 0 || id == "resume" || id == "match-report" || id == "menu-advanced" ||
               id == "stop-game" || id == "quit-game";
    }
    static bool is_slider(const Rml::String& id) {
        return id == "volume" || id == "resolution" || id == "scale" || id == "music-volume" ||
               id == "sfx-volume" || id == "net-latency" || id == "net-jitter";
    }
    void label(const char* id, const std::string& value) {
        auto* e = document->GetElementById(id);
        if (!e)
            return;
        e->SetInnerRML("");
        e->AppendChild(document->CreateTextNode(value));
    }
    void slider(const char* id, float value) {
        auto* e = document->GetElementById(id);
        if (e)
            e->SetAttribute("value", value);
    }
    std::vector<std::string> page_focus() const {
        switch (tab) {
        case 0:
            return {"display", "sync", "resolution", "aspect", "hud-mode", "aa", "filter",
                "filter-mode", "fps", "custom-textures", "backend"};
        case 1:
            return {"volume", "music-volume", "sfx-volume", "mute", "reverb", "scale"};
        case 2:
            return {"unlock-all", "frozen-stadium", "free-camera", "ucf"};
        case 4:
            return {"host-copy-address", "host-change-port"};
        case 5:
            return {"connection-quality-hud", "quality-window", "match-health-hud", "google-probe", "flight-recorder", "mark-hitch", "open-recordings", "net-delay", "net-latency", "net-jitter", "latency-off", "latency-50", "latency-100"};
        default: {
            std::vector<std::string> ids{"pad-port", "pad-haybox"};
            for (int i = 0; i < PAD_BUTTON_COUNT; ++i)
                ids.push_back("bind-" + std::to_string(i));
            for (int i = 0; i < PAD_AXIS_COUNT; ++i)
                ids.push_back("axis-" + std::to_string(i));
            ids.push_back("bind-reset");
            ids.push_back("menu-binding");
            return ids;
        }
        }
    }
    void show_tab(int next) {
        // The Launcher category only exists before starting the game.
        const int count = std::size(tab_ids) - 1;
        const int direction = next < tab ? -1 : 1;
        next = (next % count + count) % count;
        for (int attempt = 0; attempt < count && !navigation_tab_visible(next); ++attempt)
            next = (next + direction + count) % count;
        tab = next;
        for (int i = 0; i < count; ++i) {
            if (auto* e = document->GetElementById(tab_ids[i]))
                e->SetClass("selected", i == tab);
            const auto page_id = "page-" + Rml::String(tab_ids[i]).substr(4);
            if (auto* e = document->GetElementById(page_id))
                e->SetClass("selected", i == tab);
        }
        focus_ids = {tab_ids[tab]};
        for (const auto& id : page_focus())
            focus_ids.push_back(id);
        focus_ids.push_back("resume");
        focus_ids.push_back("stop-game");
        focus_ids.push_back("quit-game");
        quiet = true;
        if (auto* e = document->GetElementById(tab_ids[tab])) {
            e->Focus();
            e->ScrollIntoView();
        }
        quiet = false;
    }
    void enter_rows() {
        document->UpdateDocument();
        for (const auto& id : page_focus()) {
            auto* e = document->GetElementById(id);
            if (e && e->IsVisible(true) && !e->IsPseudoClassSet("disabled")) {
                e->Focus();
                e->ScrollIntoView();
                return;
            }
        }
    }
    void back() {
        if (confirm_session) { cancel_session(); return; }
        auto* focus = document->GetContext()->GetFocusElement();
        if (focus && !is_sidebar(focus->GetId()))
            show_tab(tab);
        else
            toggle();
    }
    void focus_step(int direction) {
        auto* focus = document->GetContext()->GetFocusElement();
        const auto id = focus ? focus->GetId() : Rml::String();
        if (confirm_session) {
            if (auto* e = document->GetElementById(id == "session-cancel" ? "session-confirm" : "session-cancel")) e->Focus();
            return;
        }
        if (is_sidebar(id)) {
            document->UpdateDocument();
            const auto ids = sidebar_focus();
            if (ids.empty()) return;
            int current = direction > 0 ? -1 : 0;
            for (size_t i = 0; i < ids.size(); ++i) if (ids[i] == id) current = int(i);
            const auto& next = ids[(current + direction + int(ids.size())) % int(ids.size())];
            const int category = index_of(tab_ids, next);
            if (category >= 0) show_tab(category);
            else if (auto* e = document->GetElementById(next)) { e->Focus(); e->ScrollIntoView(); }
            return;
        }
        int index = direction > 0 ? -1 : 0;
        for (size_t i = 0; i < focus_ids.size(); ++i)
            if (document->GetElementById(focus_ids[i]) == focus)
                index = static_cast<int>(i);
        for (size_t attempt = 0; attempt < focus_ids.size(); ++attempt) {
            index = (index + direction + static_cast<int>(focus_ids.size())) %
                    static_cast<int>(focus_ids.size());
            auto* e = document->GetElementById(focus_ids[index]);
            if (e && e->IsVisible(true) && !e->IsPseudoClassSet("disabled")) {
                e->Focus();
                e->ScrollIntoView();
                break;
            }
        }
    }
    void activate_focus() {
        auto* focus = document->GetContext()->GetFocusElement();
        if (focus && index_of(tab_ids, focus->GetId()) >= 0)
            enter_rows();
        else if (focus)
            apply(focus->GetId());
    }
    bool is_back_bound() const {
        for (u32 p = 0; p < 4; ++p) {
            u32 count = 0;
            const PADButtonMapping* bmap = PADGetButtonMappings(p, &count);
            for (u32 i = 0; bmap && i < count; ++i) {
                if (bmap[i].nativeButton == SDL_GAMEPAD_BUTTON_BACK)
                    return true;
            }
            u32 axes = 0;
            const PADAxisMapping* amap = PADGetAxisMappings(p, &axes);
            for (u32 i = 0; amap && i < axes; ++i) {
                if (amap[i].nativeButton == SDL_GAMEPAD_BUTTON_BACK)
                    return true;
            }
        }
        return false;
    }
    static constexpr u16 key_buttons[] = {PAD_BUTTON_A, PAD_BUTTON_B, PAD_BUTTON_X, PAD_BUTTON_Y,
        PAD_BUTTON_START, PAD_TRIGGER_Z, PAD_TRIGGER_L, PAD_TRIGGER_R, PAD_BUTTON_UP,
        PAD_BUTTON_DOWN, PAD_BUTTON_LEFT, PAD_BUTTON_RIGHT};
    void refresh_keyboard() {
        label("pad-haybox", "Gamepad only");
        label("pad-port", "Keyboard");
        label("pad-name", "Player 1 · Escape cancels · Delete clears a binding");
        for (int i = 0; i < int(prefs.keys.size()); ++i) {
            const bool axis = i >= PAD_BUTTON_COUNT;
            const int slot = axis ? i - PAD_BUTTON_COUNT : i;
            const std::string prefix = axis ? "axis-" : "bind-";
            const char* name = axis ? PADGetAxisName(slot) : PADGetButtonName(key_buttons[i]);
            label((prefix + "name-" + std::to_string(slot)).c_str(), name ? name : "-");
            const char* key =
                prefs.keys[i] ? SDL_GetScancodeName(SDL_Scancode(prefs.keys[i])) : "Unbound";
            label((prefix + std::to_string(slot)).c_str(),
                binding == slot && binding_axis == axis ? "Press a key..." : key);
        }
    }
    void refresh_bindings() {
        label("menu-binding",
            pad_port == 4 ? "F1 (keyboard)" :
            binding == PAD_BUTTON_COUNT && !binding_axis ?
                            "Press a button..." :
                            SDL_GetGamepadStringForButton(SDL_GamepadButton(prefs.menu_button)));
        const bool keyboard = pad_port == 4;
        u32 count = 0;
        const auto* map = keyboard ? nullptr : PADGetButtonMappings(pad_port, &count);
        const bool empty = !keyboard && (!map || count == 0);
        document->SetClass("keyboard-mapping", keyboard);
        document->SetClass("empty-pad-port", empty);
        if (empty) {
            // A disconnected device can no longer complete a pending remap.
            if (binding != PAD_BUTTON_COUNT || binding_axis) binding = -1;
            auto* mappings = document->GetElementById("device-mappings");
            if (mappings && mappings->Contains(document->GetContext()->GetFocusElement()))
                document->GetElementById("pad-port")->Focus();
        }
        if (keyboard) {
            refresh_keyboard();
            return;
        }
        label("pad-haybox", PADIsHayBoxProfile(pad_port) ? "Applied" : "Apply profile");
        label("pad-port", "Port " + std::to_string(pad_port + 1));
        const char* name = PADGetName(pad_port);
        label("pad-name", name && *name ? name : "No remappable gamepad in this port.");
        if (empty) return;
        u32 axes = 0;
        const PADAxisMapping* amap = PADGetAxisMappings(pad_port, &axes);
        for (int i = 0; i < PAD_BUTTON_COUNT; ++i) {
            const auto row = std::to_string(i);
            const char* gc = map && u32(i) < count ? PADGetButtonName(map[i].padButton) : nullptr;
            const char* native =
                map && u32(i) < count && map[i].nativeButton != PAD_NATIVE_BUTTON_INVALID ?
                    PADGetNativeButtonName(map[i].nativeButton) :
                    nullptr;
            if (!native && map && u32(i) < count && amap &&
                (map[i].padButton == PAD_TRIGGER_L || map[i].padButton == PAD_TRIGGER_R))
            {
                const PADAxis triggerAxis =
                    map[i].padButton == PAD_TRIGGER_L ? PAD_AXIS_TRIGGER_L : PAD_AXIS_TRIGGER_R;
                for (u32 a = 0; a < axes; ++a) {
                    if (amap[a].padAxis == triggerAxis && amap[a].nativeAxis.nativeAxis >= 0) {
                        native = PADGetNativeAxisName(amap[a].nativeAxis);
                        break;
                    }
                }
            }
            label(("bind-name-" + row).c_str(), gc ? gc : "-");
            label(("bind-" + row).c_str(), binding == i && !binding_axis ? "Press a button..." :
                                           native                        ? native :
                                                                           "Unbound");
        }
        for (int i = 0; i < PAD_AXIS_COUNT; ++i) {
            const auto row = std::to_string(i);
            const char* gc = amap && u32(i) < axes ? PADGetAxisName(amap[i].padAxis) : nullptr;
            std::string bound = "Unbound";
            if (amap && u32(i) < axes) {
                if (amap[i].nativeAxis.nativeAxis >= 0) {
                    const char* a = PADGetNativeAxisName(amap[i].nativeAxis);
                    bound = std::string(a ? a : "axis") +
                            (amap[i].nativeAxis.sign == AXIS_SIGN_NEGATIVE ? " -" : " +");
                } else if (amap[i].nativeButton >= 0) {
                    const char* b = PADGetNativeButtonName(u32(amap[i].nativeButton));
                    if (b)
                        bound = b;
                }
            }
            label(("axis-name-" + row).c_str(), gc ? gc : "-");
            label(
                ("axis-" + row).c_str(), binding == i && binding_axis ? "Move a stick..." : bound);
        }
    }
    void refresh() {
        quiet = true;
        refresh_online(document);
        refresh_sidebar();
        label("display", display_mode());
        label("sync", std::getenv("MELEE_VSYNC") ? "Environment override" :
                      prefs.vsync                ? "On" :
                                                   "Off");
        slider("resolution", prefs.render_scale);
        label("resolution-val", resolution_name(prefs.render_scale));
#if MELEE_STAGE_BUILDER_MOD
        label("aspect", "Original (shared editor)");
#else
        label("aspect", prefs.widescreen == 0 ? "Original (73:60)" :
                        prefs.widescreen == 1 ? "Widescreen 16:9" :
                                                "Auto (window aspect)");
#endif
        label("aa", prefs.msaa == 1 ? "Off" : std::to_string(prefs.msaa) + "x MSAA");
        label("filter", std::to_string(prefs.anisotropy) + "x");
        label("filter-mode", filter_name(prefs.filter_mode));
        label("custom-textures", prefs.custom_textures ? "Enabled" : "Disabled");
        label("hud-mode", prefs.hud_mode == 0 ? "Classic (4:3)" : "Wide (16:9)");
        label("frozen-stadium", prefs.frozen_stadium ? "Hazardless" : "Normal");
        label("free-camera", prefs.free_camera ? "Free" : "Normal");
        label("ucf", std::getenv("MELEE_UCF") ? "Environment override" : prefs.ucf ? "On" : "Off");
        label("unlock-all", prefs.unlock_all ? "Unlocked" : "Normal");
        label("backend", backend_name(prefs.backend));
        slider("volume", prefs.volume * 100.0f);
        label("volume-val", std::to_string(int(prefs.volume * 100 + 0.5f)) + "%");
        slider("music-volume", prefs.music_volume * 100.0f);
        label("music-volume-val", std::to_string(int(prefs.music_volume * 100 + 0.5f)) + "%");
        slider("sfx-volume", prefs.sfx_volume * 100.0f);
        label("sfx-volume-val", std::to_string(int(prefs.sfx_volume * 100 + 0.5f)) + "%");
        label("mute", prefs.mute ? "On" : "Off");
        label("reverb", prefs.reverb ? "On" : "Off");
        label("fps", prefs.fps ? "On" : "Off");
        slider("scale", prefs.scale * 100.0f);
        label("scale-val", std::to_string(int(prefs.scale * 100 + 0.5f)) + "%");
        refresh_bindings();
        quiet = false;
    }
    void say(const std::string& message) {
        label("menu-status", message);
        if (auto* bar = document->GetElementById("descbar"))
            bar->SetProperty("visibility", message.empty() ? "hidden" : "visible");
    }
    void saved() {
        std::string error;
        say(launcher::save_preferences(config_path, prefs, error) ? "" : error);
        refresh();
    }
    void toggle() {
        if (!document)
            return;
        open = !open;
        quality_release();
        set_diagnostics_open(false);
        confirm_session = false;
        document->SetClass("confirm-session", false);
        binding = -1;
        PADBlockInput(open || quality_interacting || pc_native_chrome_tracking());
        pc_android_set_launcher_active(open);
        lbAudioAx_80024030(open ? SFX_CONFIRM : SFX_BACK);
        if (open) {
            refresh();
            document->Show();
            show_tab(tab);
            if (auto* e = document->GetElementById("resume")) { e->Focus(); e->ScrollIntoView(); }
        } else {
            document->Hide();
            // Both reallocate the framebuffer; each is a no-op when the value
            // has not actually moved.
            if (resize_pending) {
                pc_widescreen_set_mode(prefs.widescreen);
                VISetFrameBufferScale(prefs.render_scale);
                resize_pending = false;
            }
        }
    }
    void connection_wait(bool waiting) {
        if (!document)
            return;
        PcNetStatus state{};
        pc_net_get_status(&state);
        if (waiting && !connection_waiting) {
            connection_waiting = true;
            connection_previous_tab = tab;
            connection_opened_menu = !open && !state.connected;
            if (connection_opened_menu) {
                open = true;
                binding = -1;
                PADBlockInput(true);
                pc_android_set_launcher_active(true);
                refresh();
                quiet = true;
                document->Show();
                show_tab(4);
                quiet = false;
            }
        } else if (!waiting) {
            const bool close_automatic = connection_waiting && connection_opened_menu;
            connection_waiting = false;
            connection_opened_menu = false;
            if (state.failed) {
                // Keep the reason visible instead of silently continuing offline.
                if (!open) {
                    open = true;
                    binding = -1;
                    PADBlockInput(true);
                    pc_android_set_launcher_active(true);
                    refresh();
                    quiet = true;
                    document->Show();
                    show_tab(4);
                    quiet = false;
                }
            } else if (close_automatic) {
                open = false;
                binding = -1;
                PADBlockInput(diagnostics_open || quality_interacting || pc_native_chrome_tracking());
                pc_android_set_launcher_active(false);
                document->Hide();
                tab = connection_previous_tab;
                // Apply only host-renderer changes made while the automatic menu was up.
                if (resize_pending) {
                    pc_widescreen_set_mode(prefs.widescreen);
                    VISetFrameBufferScale(prefs.render_scale);
                    resize_pending = false;
                }
            }
        }
        refresh_network_status(document);
    }
    void start_binding(int slot, bool axis) {
        u32 count = 0;
        if (pad_port != 4 && (!PADGetButtonMappings(pad_port, &count) || count == 0)) {
            say("No controller in port " + std::to_string(pad_port + 1) + ".");
            return;
        }
        binding = slot;
        binding_axis = axis;
        binding_armed = false;
        say(pad_port == 4 ? "Press a key. Escape cancels; Delete clears." :
            axis          ? "Move a stick or press a button. Escape cancels; Delete clears." :
                            "Press a button on the controller. Escape cancels; Delete clears.");
        refresh_bindings();
    }
    // Runs once a frame while a bind prompt is up.
    void poll_binding() {
        if (binding < 0 || pad_port == 4)
            return;
        constexpr uint32_t kNativeButtonAxisBit = 0x40000000u;
        const int native = PADGetNativeButtonPressed(pad_port);
        const PADSignedNativeAxis axis = PADGetNativeAxisPulled(pad_port);
        if (!binding_armed) {
            binding_armed = native < 0 && axis.nativeAxis < 0;
            return;
        }
        if (native < 0 && axis.nativeAxis < 0)
            return;
        if (binding == PAD_BUTTON_COUNT && !binding_axis) {
            if (native < 0)
                return;
            prefs.menu_button = native;
            binding = -1;
            saved();
            refresh_bindings();
            return;
        }
        u32 count = 0;
        if (binding_axis) {
            const PADAxisMapping* map = PADGetAxisMappings(pad_port, &count);
            if (map && u32(binding) < count) {
                // One source or the other, never neither: aurora reads the
                // axis when nativeAxis is set and asserts on the button
                // otherwise.
                PADSetAxisMapping(pad_port,
                    axis.nativeAxis >= 0 ?
                        PADAxisMapping{axis, SDL_GAMEPAD_BUTTON_INVALID, map[binding].padAxis} :
                        PADAxisMapping{{-1, AXIS_SIGN_POSITIVE}, native, map[binding].padAxis});
                PADSerializeMappings();
                say("Bound.");
            }
        } else {
            const PADButtonMapping* map = PADGetButtonMappings(pad_port, &count);
            if (map && u32(binding) < count) {
                const u32 encoded =
                    native >= 0 ? u32(native) :
                                  (kNativeButtonAxisBit | static_cast<uint32_t>(axis.nativeAxis) |
                                      (axis.sign == AXIS_SIGN_NEGATIVE ? 0x20000000u : 0));
                PADSetButtonMapping(pad_port, {encoded, map[binding].padButton});
                if (native < 0 && axis.nativeAxis >= 0 &&
                    (map[binding].padButton == PAD_TRIGGER_L ||
                        map[binding].padButton == PAD_TRIGGER_R))
                {
                    const PADAxis triggerAxis = map[binding].padButton == PAD_TRIGGER_L ?
                                                    PAD_AXIS_TRIGGER_L :
                                                    PAD_AXIS_TRIGGER_R;
                    PADSetAxisMapping(
                        pad_port, PADAxisMapping{axis, SDL_GAMEPAD_BUTTON_INVALID, triggerAxis});
                }
                PADSerializeMappings();
                say("Bound.");
            }
        }
        binding = -1;
        lbAudioAx_80024030(SFX_CONFIRM);
        refresh_bindings();
    }
    void cancel_binding() {
        if (binding < 0)
            return;
        binding = -1;
        lbAudioAx_80024030(SFX_BACK);
        say("Canceled.");
        refresh_bindings();
    }
    void clear_binding() {
        if (binding < 0 || pad_port == 4)
            return;
        if (binding == PAD_BUTTON_COUNT && !binding_axis) {
            say("The menu button must remain bound. Escape cancels.");
            return;
        }
        u32 count = 0;
        if (binding_axis) {
            const auto* map = PADGetAxisMappings(pad_port, &count);
            if (map && u32(binding) < count)
                PADSetAxisMapping(pad_port,
                    {{-1, AXIS_SIGN_POSITIVE}, SDL_GAMEPAD_BUTTON_INVALID, map[binding].padAxis});
        } else {
            const auto* map = PADGetButtonMappings(pad_port, &count);
            if (map && u32(binding) < count) {
                const auto button = map[binding].padButton;
                PADSetButtonMapping(pad_port, {PAD_NATIVE_BUTTON_INVALID, button});
                if (button == PAD_TRIGGER_L || button == PAD_TRIGGER_R)
                    PADSetAxisMapping(pad_port,
                        {{-1, AXIS_SIGN_POSITIVE}, SDL_GAMEPAD_BUTTON_INVALID,
                            static_cast<PADAxis>(button == PAD_TRIGGER_L ? PAD_AXIS_TRIGGER_L :
                                                                           PAD_AXIS_TRIGGER_R)});
            }
        }
        PADSerializeMappings();
        binding = -1;
        say("Binding cleared.");
        refresh_bindings();
    }
    bool hosting_action(const Rml::String& id) {
        if (copy_host_address(document, id)) return true;
        if (id != "host-change-port") return false;
        PcNetStatus net{};
        pc_net_get_status(&net);
        if (connection_waiting && !net.connected) {
            // No match has started. Exit through normal transport cleanup;
            // the launcher child waits until this process releases its port.
            std::string error;
            if (!reopen_connect(error)) {
                say("Could not return to Connection: " + error);
                return true;
            }
            pc_exit_requested = true;
            toggle();
        } else {
            request_session_end(true);
            confirm_connect = true;
            label("session-message", "You will return to the connection port options. Unsaved stage edits will be lost.");
            label("session-confirm", "Change port");
        }
        return true;
    }
    void apply(const Rml::String& id, int direction = 1) {
        if (id == "session-cancel") { cancel_session(); return; }
        if (id == "session-confirm" && confirm_session) {
            if (confirm_return) {
                std::string error;
                if (!(confirm_connect ? reopen_connect(error) : reopen_home(error))) {
                    label("session-message", std::string("Could not return to ") +
                        (confirm_connect ? "Connection" : "Home") + ": " + error + ". Keep playing or quit the app.");
                    return;
                }
            }
            pc_exit_requested = true;
            toggle();
            return;
        }
        if (confirm_session) return;
        if (id == "match-report") { diagnostics_action("diag-details"); return; }
        if (id == "menu-advanced") { toggle_advanced(); return; }
        if (hosting_action(id)) return;
        if (network_preset(id)) {
            saved();
            return;
        }
        if (id == "net-delay") {
            prefs.net_delay = (prefs.net_delay + direction + 5) % 5;
            saved();
            refresh();
            return;
        }
        if (id == "quit-game") {
            request_session_end(false);
            return;
        }
        if (id == "stop-game") {
            request_session_end(true);
            return;
        }
        if (id == "resume") {
            toggle();
            return;
        }
        if (index_of(tab_ids, id) >= 0) {
            lbAudioAx_80024030(SFX_CONFIRM);
            show_tab(index_of(tab_ids, id));
            return;
        }
        if (id == "menu-binding") {
            if (pad_port == 4)
                say("F1 opens settings on the keyboard.");
            else
                start_binding(PAD_BUTTON_COUNT, false);
            return;
        }
        if (id == "pad-port") {
            pad_port = (pad_port + direction + 5) % 5;
            binding = -1;
            lbAudioAx_80024030(SFX_CONFIRM);
            refresh_bindings();
            return;
        }
        if (id == "pad-haybox") {
            if (pad_port == 4 || !PADApplyHayBoxProfile(pad_port)) {
                say("Select a connected USB gamepad. GameCube adapters use the original controls.");
                return;
            }
            PADSerializeMappings();
            binding = -1;
            lbAudioAx_80024030(SFX_CONFIRM);
            say("GRAM / HayBox profile applied to this device. Restore Defaults returns to standard controls.");
            refresh_bindings();
            return;
        }
        if (id == "bind-reset") {
            if (pad_port == 4) {
                prefs.keys = launcher::default_keys;
                saved();
                binding = -1;
                refresh_bindings();
                return;
            }
            PADRestoreDefaultMapping(pad_port);
            prefs.menu_button = SDL_GAMEPAD_BUTTON_BACK;
            saved();
            PADSerializeMappings();
            binding = -1;
            lbAudioAx_80024030(SFX_CONFIRM);
            say("Defaults restored.");
            refresh_bindings();
            return;
        }
        if (id.compare(0, 5, "bind-") == 0 || id.compare(0, 5, "axis-") == 0) {
            lbAudioAx_80024030(SFX_CONFIRM);
            start_binding(std::atoi(id.c_str() + 5), id[0] == 'a');
            return;
        }
        if (id == "display") {
            if (!toggle_fullscreen(window)) {
                say(SDL_GetError());
                return;
            }
        } else if (id == "sync" && !std::getenv("MELEE_VSYNC")) {
            prefs.vsync = !prefs.vsync;
            aurora_enable_vsync(prefs.vsync);
        } else if (id == "resolution") {
            prefs.render_scale = prefs.render_scale >= 10 ? 0 : int(prefs.render_scale) + 1;
            resize_pending = true;
        } else if (id == "aspect") {
#if MELEE_STAGE_BUILDER_MOD
            prefs.widescreen = 0;
#else
            prefs.widescreen = (prefs.widescreen + direction + 3) % 3;
#endif
            resize_pending = true;
        } else if (id == "aa")
            prefs.msaa = prefs.msaa == 1 ? 4 : 1;
        else if (id == "filter")
            prefs.anisotropy = direction > 0 ? (prefs.anisotropy >= 16 ? 1 : prefs.anisotropy * 2) :
                                               (prefs.anisotropy <= 1 ? 16 : prefs.anisotropy / 2);
        else if (id == "filter-mode") {
            prefs.filter_mode = (prefs.filter_mode + direction + 4) % 4;
            aurora_set_resampler(static_cast<AuroraSampler>(prefs.filter_mode));
        } else if (id == "custom-textures") {
            prefs.custom_textures = !prefs.custom_textures;
            pc_textures_reload();
        } else if (id == "hud-mode") {
            prefs.hud_mode = (prefs.hud_mode + 1) % 2;
        } else if (id == "frozen-stadium") {
            prefs.frozen_stadium = !prefs.frozen_stadium;
        } else if (id == "free-camera") {
            prefs.free_camera = !prefs.free_camera;
        } else if (id == "ucf") {
            prefs.ucf = !prefs.ucf;
        } else if (id == "unlock-all") {
            prefs.unlock_all = !prefs.unlock_all;
        } else if (id == "backend") {
#if defined(__APPLE__)
            say("Graphics backend is Metal (hardware accelerated).");
#else
            if (std::getenv("MELEE_BACKEND")) {
                say("Backend set by MELEE_BACKEND environment.");
            } else {
                prefs.backend = backend_next(prefs.backend, direction);
                say("Backend set to " + std::string(backend_name(prefs.backend)) +
                                         " (restart required).");
            }
#endif
        } else if (id == "volume") {
            int step = int(prefs.volume * 10 + 0.5f);
            prefs.volume = (step >= 10 ? 0 : step + 1) / 10.0f;
        } else if (id == "music-volume") {
            int step = int(prefs.music_volume * 10 + 0.5f);
            prefs.music_volume = (step >= 10 ? 0 : step + 1) / 10.0f;
        } else if (id == "sfx-volume") {
            int step = int(prefs.sfx_volume * 10 + 0.5f);
            prefs.sfx_volume = (step >= 10 ? 0 : step + 1) / 10.0f;
        } else if (id == "mute")
            prefs.mute = !prefs.mute;
        else if (id == "reverb")
            prefs.reverb = !prefs.reverb;
        else if (id == "connection-quality-hud") prefs.connection_quality_hud = !prefs.connection_quality_hud;
        else if (id == "quality-window") {
            quality_match_key = 0;
            prefs.quality_window = (prefs.quality_window + direction + PC_HEALTH_WINDOW_COUNT) % PC_HEALTH_WINDOW_COUNT;
        }
        else if (id == "match-health-hud") prefs.match_health_hud = !prefs.match_health_hud;
        else if (id == "google-probe") {
            prefs.google_probe = !prefs.google_probe;
            pc_match_health_set_probe(prefs.google_probe);
        } else if (id == "flight-recorder") {
            prefs.flight_recorder = !prefs.flight_recorder;
            pc_flight_recorder_set_enabled(prefs.flight_recorder);
        } else if (id == "mark-hitch") {
            pc_flight_recorder_mark();
            say(pc_flight_recorder_enabled() ? "Hitch marked in the recording." : "Turn on the flight recorder to mark a hitch.");
            refresh_recorder(document);
            return;
        } else if (id == "open-recordings") {
            if (!open_recordings())
                say("The recordings folder is not available yet.");
            return;
        } else if (id == "fps")
            prefs.fps = !prefs.fps;
        else if (id == "scale") {
            prefs.scale = prefs.scale >= 1.5f ? 0.75f : prefs.scale + 0.25f;
            aurora::rmlui::set_ui_scale(prefs.scale);
        } else
            return;
        pc_audio_set_volume(prefs.mute ? 0 : prefs.volume);
        pc_audio_set_music_volume(prefs.music_volume);
        pc_audio_set_sfx_volume(prefs.sfx_volume);
        pc_audio_set_reverb(prefs.reverb);
        lbAudioAx_80024030(SFX_CONFIRM);
        saved();
    }
    void drag(const Rml::String& id, float value) {
        if (set_network_simulation(id, int(value))) {
            saved();
            return;
        }
        if (id == "volume")
            prefs.volume = std::clamp(value / 100.0f, 0.0f, 1.0f);
        else if (id == "music-volume")
            prefs.music_volume = std::clamp(value / 100.0f, 0.0f, 1.0f);
        else if (id == "sfx-volume")
            prefs.sfx_volume = std::clamp(value / 100.0f, 0.0f, 1.0f);
        else if (id == "resolution") {
            prefs.render_scale = std::clamp(float(int(value + 0.5f)), 0.0f, 10.0f);
            resize_pending = true;
        } else if (id == "scale") {
            prefs.scale = std::clamp(value / 100.0f, 0.75f, 1.5f);
            aurora::rmlui::set_ui_scale(prefs.scale);
        } else
            return;
        pc_audio_set_volume(prefs.mute ? 0 : prefs.volume);
        pc_audio_set_music_volume(prefs.music_volume);
        pc_audio_set_sfx_volume(prefs.sfx_volume);
        lbAudioAx_80024030(SFX_MOVE);
        saved();
    }
    // Right enters a category; within a page, the arrows adjust its values.
    void step(int direction) {
        auto* focus = document->GetContext()->GetFocusElement();
        if (!focus)
            return;
        const auto id = focus->GetId();
        if (id == "menu-advanced") {
            if ((direction > 0) != document->IsClassSet("advanced-open")) toggle_advanced();
            return;
        }
        if (index_of(tab_ids, id) >= 0) {
            if (direction > 0)
                enter_rows();
            return;
        }
        if (focus->GetTagName() == "input" && !is_slider(id))
            return;  // Leave the caret's arrow keys to the text field.
        if (focus->IsClassSet("value") && !focus->IsClassSet("action")) {
            apply(id, direction);
            return;
        }
        if (id == "net-latency" || id == "net-jitter") {
            set_network_simulation(id, (id == "net-latency" ? prefs.simulated_latency_ms : prefs.simulated_jitter_ms) + direction * 5);
            saved();
            return;
        }
        if (id == "volume")
            prefs.volume = std::clamp(prefs.volume + direction * 0.05f, 0.0f, 1.0f);
        else if (id == "music-volume")
            prefs.music_volume = std::clamp(prefs.music_volume + direction * 0.05f, 0.0f, 1.0f);
        else if (id == "sfx-volume")
            prefs.sfx_volume = std::clamp(prefs.sfx_volume + direction * 0.05f, 0.0f, 1.0f);
        else if (id == "resolution") {
            prefs.render_scale = std::clamp(prefs.render_scale + direction, 0.0f, 10.0f);
            resize_pending = true;
        } else if (id == "scale") {
            prefs.scale = std::clamp(prefs.scale + direction * 0.25f, 0.75f, 1.5f);
            aurora::rmlui::set_ui_scale(prefs.scale);
        } else {
            if (direction < 0)
                show_tab(tab);
            return;
        }
        pc_audio_set_volume(prefs.mute ? 0 : prefs.volume);
        pc_audio_set_music_volume(prefs.music_volume);
        pc_audio_set_sfx_volume(prefs.sfx_volume);
        lbAudioAx_80024030(SFX_MOVE);
        saved();
    }
    // Gamepad drives the overlay directly: while it is open PADBlockInput
    // keeps the game from seeing any of this.
    void gamepad(const SDL_Event& e) {
        if (e.type == SDL_EVENT_GAMEPAD_ADDED || e.type == SDL_EVENT_GAMEPAD_REMOVED ||
            e.type == SDL_EVENT_GAMEPAD_REMAPPED)
            pad_devices_changed = true;
        if (!document)
            return;
        if (diagnostics_gamepad(e)) return;
        if (!open && e.type == SDL_EVENT_KEY_DOWN && !e.key.repeat && e.key.scancode == SDL_SCANCODE_F4) {
            pc_stage_photo_request();
            return;
        }
        if (!open && e.type == SDL_EVENT_KEY_DOWN && !e.key.repeat &&
            (e.key.scancode == SDL_SCANCODE_F2 || e.key.scancode == SDL_SCANCODE_F3 ||
             e.key.scancode == SDL_SCANCODE_F5)) {
            if (e.key.scancode == SDL_SCANCODE_F5) live_edit_fighter = true;
            else if (e.key.scancode == SDL_SCANCODE_F3) stage_editor_ui::toggle_help();
            else live_edit_toggle = true;
            return;
        }
        if (open && binding >= 0 && pad_port != 4 && e.type == SDL_EVENT_KEY_DOWN &&
            e.key.scancode == SDL_SCANCODE_DELETE)
        {
            clear_binding();
            return;
        }
        if (pad_port == 4 && open && binding >= 0 &&
            (e.type == SDL_EVENT_KEY_DOWN || e.type == SDL_EVENT_KEY_UP))
        {
            if (e.type == SDL_EVENT_KEY_UP) {
                binding_armed = true;
                return;
            }
            if (!binding_armed || e.key.repeat || e.key.scancode == SDL_SCANCODE_ESCAPE ||
                e.key.scancode == SDL_SCANCODE_F1)
                return;
            const int slot = binding + (binding_axis ? PAD_BUTTON_COUNT : 0);
            const int code = e.key.scancode == SDL_SCANCODE_DELETE ? 0 : e.key.scancode;
            prefs.keys[slot] = code;
            // Digital and analog trigger rows describe the same keyboard key.
            if (slot == 6 || slot == 7)
                prefs.keys[slot + 14] = code;
            if (slot == 20 || slot == 21)
                prefs.keys[slot - 14] = code;
            binding = -1;
            saved();
            refresh_bindings();
            return;
        }
        if (e.type == SDL_EVENT_GAMEPAD_BUTTON_DOWN) {
            const auto button = e.gbutton.button;
            if (binding < 0 && (button == SDL_GAMEPAD_BUTTON_GUIDE ||
                                   (button == prefs.menu_button &&
                                       (open || prefs.menu_button != SDL_GAMEPAD_BUTTON_BACK ||
                                           !is_back_bound()))))
            {
                toggle();
                return;
            }
            if (!open || binding >= 0)
                return;  // a bind prompt owns every button
            switch (button) {
            case SDL_GAMEPAD_BUTTON_DPAD_UP:
                focus_step(-1);
                break;
            case SDL_GAMEPAD_BUTTON_DPAD_DOWN:
                focus_step(1);
                break;
            case SDL_GAMEPAD_BUTTON_DPAD_LEFT:
                step(-1);
                break;
            case SDL_GAMEPAD_BUTTON_DPAD_RIGHT:
                step(1);
                break;
            case SDL_GAMEPAD_BUTTON_LEFT_SHOULDER:
                show_tab(tab - 1);
                break;
            case SDL_GAMEPAD_BUTTON_RIGHT_SHOULDER:
                show_tab(tab + 1);
                break;
            case SDL_GAMEPAD_BUTTON_SOUTH:
                activate_focus();
                break;
            case SDL_GAMEPAD_BUTTON_EAST:
                back();
                break;
            case SDL_GAMEPAD_BUTTON_START:
                toggle();
                break;
            default:
                break;
            }
        } else if (e.type == SDL_EVENT_GAMEPAD_AXIS_MOTION && open && binding < 0) {
            const auto value = e.gaxis.value;
            const auto now = SDL_GetTicks();
            if (std::abs(value) <= 18000)
                return;
            if (e.gaxis.axis == SDL_GAMEPAD_AXIS_LEFTY && now - last_axis_y > 200) {
                focus_step(value > 0 ? 1 : -1);
                last_axis_y = now;
            } else if (e.gaxis.axis == SDL_GAMEPAD_AXIS_LEFTX && now - last_axis_x > 200) {
                step(value > 0 ? 1 : -1);
                last_axis_x = now;
            }
        }
    }
    void ProcessEvent(Rml::Event& event) override {
        if (chrome_event(event)) return;
        /* Hide() leaves RmlUi's focus inside the document it just hid, and
         * RmlUi keeps delivering key events to that focus, so the closed menu
         * went on eating input -- Return synthesises a Click on the hidden
         * control, which plays the select sound (#84). While closed, nothing
         * the menu could do is wanted. */
        if (!open)
            return;
        if (event.GetId() == Rml::EventId::Focus) {
            auto* target = event.GetTargetElement();
            Rml::Element* row = nullptr;
            Rml::String description;
            for (auto* e = target; e && e != document; e = e->GetParentNode()) {
                if (!row && e->IsClassSet("row"))
                    row = e;
                if (description.empty())
                    description = e->GetAttribute<Rml::String>("data-desc", "");
            }
            if (current_row)
                current_row->SetClass("current", false);
            current_row = row;
            if (current_row)
                current_row->SetClass("current", true);
            document->SetClass("on-back",
                target && (target->GetId() == "resume" || target->GetId() == "stop-game" || target->GetId() == "quit-game"));
            say(description);
            if (!quiet)
                lbAudioAx_80024030(SFX_MOVE);
            return;
        }
        if (event.GetId() == Rml::EventId::Keydown) {
            const auto key = event.GetParameter<int>("key_identifier", 0);
            if (confirm_session) {
                if (key == Rml::Input::KI_ESCAPE) cancel_session();
                else if (key == Rml::Input::KI_LEFT || key == Rml::Input::KI_RIGHT ||
                         key == Rml::Input::KI_UP || key == Rml::Input::KI_DOWN || key == Rml::Input::KI_TAB)
                    focus_step(1);
                else if (key == Rml::Input::KI_RETURN) activate_focus();
                event.StopPropagation();
                return;
            }
            if (key == Rml::Input::KI_ESCAPE) {
                if (binding >= 0)
                    cancel_binding();
                else
                    back();
                event.StopPropagation();
                return;
            }
            if (binding >= 0)
                return;
            auto* focus = document->GetContext()->GetFocusElement();
            const auto id = focus ? focus->GetId() : Rml::String();
            if (key == Rml::Input::KI_UP || key == Rml::Input::KI_DOWN) {
                focus_step(key == Rml::Input::KI_UP ? -1 : 1);
                event.StopPropagation();
            } else if (key == Rml::Input::KI_RETURN && focus &&
                       (is_slider(id) || index_of(tab_ids, id) >= 0))
            {
                activate_focus();
                event.StopPropagation();
            } else if ((key == Rml::Input::KI_LEFT || key == Rml::Input::KI_RIGHT) && focus &&
                       (id == "menu-advanced" || index_of(tab_ids, id) >= 0 || is_slider(id) || focus->IsClassSet("value")))
            {
                step(key == Rml::Input::KI_LEFT ? -1 : 1);
                event.StopPropagation();
            }
            return;
        }
        if (event.GetId() == Rml::EventId::Change) {
            auto* target = event.GetTargetElement();
            if (target && !quiet && change_online(event)) {
                saved();
                return;
            }
            if (target && !quiet)
                drag(target->GetId(), event.GetParameter<float>("value", 0.0f));
            return;
        }
        if (binding >= 0)
            return;
        auto* target = event.GetTargetElement();
        while (target && target != document && target->GetTagName() != "button")
            target = target->GetParentNode();
        if (!target || target == document)
            return;
        apply(target->GetId());
    }
};
PortMenu port_menu;
}  // namespace
extern "C" bool pc_studio_return_requested(void) { return preview_return_requested; }
extern "C" bool pc_studio_request_return(void) {
    if (preview_stage.empty()) return false;
    preview_return_requested = true;
    return true;
}

extern "C" void pc_launcher_close(void) { preview_launcher.reset(); }

extern "C" bool pc_studio_run_editor(void) {
    preview_return_requested = false;
    preview_stage.clear();
    grCustomLiveEditorClear();
    pc_suspend_game_frame();
    // All game-side scene destructors have run. Release every reader before
    // the editor is allowed to replace its temporary disc on the next test.
    pc_photo_jobs_end_disc();
    pc_file_cache_end_disc();
    aurora_dvd_close();
    pc_input_poll_shutdown();
    if (port_menu.open) port_menu.toggle();
    if (port_menu.diagnostics_open) port_menu.set_diagnostics_open(false);
    if (port_menu.quality_interacting) port_menu.quality_release();
    for (auto* doc : {port_menu.counter, port_menu.quality, port_menu.toolbar})
        if (doc) doc->Hide();
    stage_editor_ui::hide();
    const PcNativeChromeState home{};
    pc_native_chrome_update(&home);
    pc_audio_set_volume(0);
    preview_launcher->resume_editor();
    SDL_Log("Stage preview: returned to the open editor");
    const int result = preview_launcher->run({}, false, {}, true);
    if (result != 1) return false;
    if (preview_stage.empty()) preview_launcher.reset();
    configure_game_photos();
    pc_native_chrome_take_actions();
    port_menu.chrome_initialized = false;
    port_menu.label_stop_action();
    port_menu.update_chrome();
    pc_audio_set_volume(prefs.mute ? 0 : prefs.volume);
    pc_input_poll_init();
    if (preview_stage.empty()) pc_net_init();
    pc_file_cache_start_prewarm();
    pc_resume_game_frame();
    return true;
}
extern "C" bool pc_menu_is_open(void) {
    return !preview_return_requested && (port_menu.open || port_menu.diagnostics_open ||
        port_menu.quality_interacting || pc_native_chrome_tracking());
}
extern "C" void pc_menu_init(SDL_Window* window) {
    pc_widescreen_set_mode(prefs.widescreen);
    VISetFrameBufferScale(prefs.render_scale);
    pc_audio_set_volume(prefs.mute ? 0 : prefs.volume);
    pc_audio_set_music_volume(prefs.music_volume);
    pc_audio_set_sfx_volume(prefs.sfx_volume);
    pc_audio_set_reverb(prefs.reverb);
    ensure_host_shortcut_layer();
    auto* context = aurora::rmlui::get_context();
    if (!context) {
        SDL_Log("F1 menu: RmlUi context unavailable");
        return;
    }
    auto resources = pc_resources_path();
    if (!load_menu_fonts(resources))
        return;
    aurora::rmlui::set_ui_scale(prefs.scale);
    port_menu.window = window;
    port_menu.native_chrome = pc_native_chrome_init(window);
    pc_native_chrome_set_tracking_callback([](bool tracking) {
        PADBlockInput(port_menu.open || port_menu.diagnostics_open || port_menu.quality_interacting || tracking);
    });
    port_menu.document = context->LoadDocument((resources / "port-menu.rml").string());
    port_menu.counter = context->LoadDocument((resources / "fps.rml").string());
    port_menu.toolbar = context->LoadDocument((resources / "app-toolbar.rml").string());
    port_menu.diagnostics = context->LoadDocument((resources / "diagnostics-popup.rml").string());
    port_menu.quality = context->LoadDocument((resources / "connection-quality.rml").string());
    if (!port_menu.document) {
        SDL_Log("F1 menu: could not load port-menu.rml");
        return;
    }
    port_menu.label_stop_action();
    port_menu.document->AddEventListener(Rml::EventId::Click, &port_menu);
    port_menu.document->AddEventListener(Rml::EventId::Keydown, &port_menu);
    port_menu.document->AddEventListener(Rml::EventId::Change, &port_menu);
    // Focus does not bubble; the capture pass still reaches the document.
    port_menu.document->AddEventListener(Rml::EventId::Focus, &port_menu, true);
    if (port_menu.toolbar)
        port_menu.toolbar->AddEventListener(Rml::EventId::Click, &port_menu);
    if (port_menu.diagnostics) {
        port_menu.diagnostics->AddEventListener(Rml::EventId::Click, &port_menu);
        port_menu.diagnostics->AddEventListener(Rml::EventId::Keydown, &port_menu);
    }
    if (port_menu.quality) {
        for (auto event : {Rml::EventId::Click,Rml::EventId::Change,Rml::EventId::Keydown})
            port_menu.quality->AddEventListener(event,&port_menu);
        port_menu.quality->AddEventListener(Rml::EventId::Focus,&port_menu,true);
    }
    port_menu.update_chrome();
    stage_editor_ui::init(window, resources);
    aurora_set_resampler(static_cast<AuroraSampler>(prefs.filter_mode));
}
extern "C" void pc_menu_toggle(void) {
    port_menu.toggle();
}
extern "C" void pc_menu_connection_wait(bool waiting) {
    port_menu.connection_wait(waiting);
}
extern "C" bool pc_menu_event(const SDL_Event* event) {
    if (!event) return false;
    pc_stage_note_device(event);
    if (!preview_stage.empty() && (event->type == SDL_EVENT_KEY_DOWN || event->type == SDL_EVENT_KEY_UP) &&
        event->key.scancode == SDL_SCANCODE_F2 && library_stage_index < 0) {
        if (event->type == SDL_EVENT_KEY_DOWN && !event->key.repeat) port_menu.request_session_end(true);
        return true;
    }
    observe_display_event(*event);
    if ((event->type == SDL_EVENT_KEY_DOWN || event->type == SDL_EVENT_KEY_UP) &&
        (event->key.scancode == SDL_SCANCODE_RETURN || event->key.scancode == SDL_SCANCODE_KP_ENTER) &&
        ((event->key.mod & (SDL_KMOD_ALT
#if defined(__APPLE__) && !TARGET_OS_IPHONE
            | SDL_KMOD_GUI
#endif
        )) || fullscreen_key_held[event->key.scancode == SDL_SCANCODE_KP_ENTER]))
        return true;
    if (port_menu.quality_interacting) {
        if (event->type == SDL_EVENT_GAMEPAD_BUTTON_DOWN &&
            (event->gbutton.button == SDL_GAMEPAD_BUTTON_DPAD_LEFT || event->gbutton.button == SDL_GAMEPAD_BUTTON_DPAD_RIGHT)) {
            port_menu.quality_step(event->gbutton.button == SDL_GAMEPAD_BUTTON_DPAD_LEFT ? 1 : -1);
            return true;
        }
        if ((event->type==SDL_EVENT_KEY_DOWN && event->key.scancode==SDL_SCANCODE_ESCAPE) ||
            (event->type==SDL_EVENT_GAMEPAD_BUTTON_DOWN && event->gbutton.button==SDL_GAMEPAD_BUTTON_EAST)) {
            port_menu.quality_release(); return true;
        }
        if (event->type==SDL_EVENT_MOUSE_BUTTON_DOWN && port_menu.quality) {
            auto* context=port_menu.quality->GetContext();
            int w=0,h=0; SDL_GetWindowSize(port_menu.window,&w,&h);
            const auto size=context->GetDimensions();
            auto* hit=context->GetElementAtPoint({event->button.x*size.x/std::max(w,1),event->button.y*size.y/std::max(h,1)});
            if(!hit || hit->GetOwnerDocument()!=port_menu.quality) port_menu.quality_release();
        }
    }
    if (!pc_menu_is_open() && stage_editor_ui::event(*event)) return true;
    port_menu.gamepad(*event);
    return false;
}
extern "C" void pc_menu_update(void) {
    port_menu.native_actions();
    port_menu.update_chrome();
#if defined(__APPLE__)
    const bool library_button = window_fullscreen(port_menu.window);
#else
    const bool library_button = true;
#endif
    stage_editor_ui::update({port_menu.chrome_density, port_menu.chrome_visible ? 32.f * port_menu.chrome_density : 0.f,
                             port_menu.open || port_menu.diagnostics_open, library_button});
    port_menu.update_quality();
    if (port_menu.counter) {
        PcMatchHealthSnapshot health{}, remote{};
        pc_match_health_get(&health);
        const bool show_health = prefs.match_health_hud && (health.flags & PC_MATCH_HEALTH_HAS_MATCH);
        int ping_ms = 0, delay = 0;
        unsigned rollbacks = 0;
        const bool show_ping = (health.flags & PC_MATCH_HEALTH_ACTIVE) &&
                               pc_net_stats(&ping_ms, &delay, &rollbacks);
        if (!port_menu.open && !port_menu.diagnostics_open && !port_menu.quality_interacting &&
            (show_ping || prefs.fps || show_health)) {
            const bool opening = !port_menu.counter->IsVisible();
            if (opening || SDL_GetTicks() - port_menu.last_fps >= 500) {
                std::string text = show_ping ? "Ping " + std::to_string(ping_ms) + " ms" : "";
                if (prefs.fps) {
                    if (!text.empty()) text += " · ";
                    text += std::to_string(int(aurora_get_fps() + 0.5f)) + " FPS";
                    const uint32_t pending = pending_pipelines();
                    if (pending > 0) text += " · " + std::to_string(pending) + " shaders";
                }
                document_text(port_menu.counter, "count", text);
                std::string status;
                if (show_health) {
                    const auto line = [](const char* who, const PcMatchHealthSnapshot& h) {
                        return std::string(who) + " pauses " + std::to_string(h.pauses) +
                            " · rollbacks " + std::to_string(h.rollbacks) +
                            " · display delays " + std::to_string(h.late_images) +
                            ((h.flags & PC_MATCH_HEALTH_PAUSED) ? " · PAUSED" : "") +
                            ((h.input_gaps || h.history_overflows || h.diagnostic_drops) ? " · INPUT / LOG GAP" : "");
                    };
                    status = line("You:", health);
                    uint64_t age=0;
                    if (pc_match_health_peer(&remote, &age))
                        status += "<br/>" + line("Friend:", remote) + (age>5000000000ull ? " · stale" : "");
                    else status += "<br/>Friend: waiting";
                }
                // Only fixed labels and numeric counters enter this RML.
                if (auto* e=port_menu.counter->GetElementById("health-count")) e->SetInnerRML(status);
                port_menu.last_fps = SDL_GetTicks();
            }
            if (opening) port_menu.counter->Show(Rml::ModalFlag::None, Rml::FocusFlag::None);
        } else if (port_menu.counter->IsVisible()) port_menu.counter->Hide();
    }
    if (port_menu.open && SDL_GetTicks() - port_menu.last_network_status >= 250) {
        if (port_menu.pad_devices_changed) {
            port_menu.pad_devices_changed = false;
            port_menu.refresh_bindings();
        }
        refresh_network_status(port_menu.document);
        port_menu.refresh_sidebar();
        port_menu.last_network_status = SDL_GetTicks();
    }
    port_menu.poll_binding();
}

extern "C" bool pc_is_custom_textures_enabled(void) {
    return prefs.custom_textures;
}
extern "C" bool pc_net_rules(bool* unlock_all, bool* frozen_stadium);
extern "C" bool pc_is_unlock_all_enabled(void) {
    bool unlock_all, frozen;
    return pc_net_rules(&unlock_all, &frozen) ? unlock_all : prefs.unlock_all;
}
extern "C" bool pc_is_frozen_stadium_enabled(void) {
    bool unlock_all, frozen;
    if (pc_net_rules(&unlock_all, &frozen)) {
        return frozen;
    }
    /* MELEE_FROZEN_STADIUM=0|1 overrides the preference, so a test can reach
     * the transformations whatever the machine's launcher says. The host's
     * value is what RULES carries, so setting it on the host is enough. */
    static const char* env = std::getenv("MELEE_FROZEN_STADIUM");
    return env ? env[0] != '0' : prefs.frozen_stadium;
}
/* Free camera and UCF are read by the simulation (camera.c's pause camera
 * feeds offscreen damage; UCF decides dashbacks and shield drops), so a
 * local preference must not reach it while the run has to reproduce on
 * another machine: two peers with different settings would desync on the
 * first dashback UCF changes. Such a run plays the competitive standard,
 * which is Slippi's too: UCF on, free camera off. Both peers run the same
 * build (the handshake binds it), so forcing here keeps them agreed without
 * a RULES field. */
extern "C" bool pc_is_free_camera_enabled(void) {
    return !pc_net_deterministic() && prefs.free_camera;
}
extern "C" uint64_t pc_install_id(void) {
    return prefs.install_id;
}
extern "C" const char* pc_app_rev(void) {
    const char* env = std::getenv("MELEE_APP_REV");
    if (env != nullptr && env[0] != '\0') {
        return env;
    }
    return pc::get_app_version().c_str();
}
extern "C" bool pc_is_ucf_enabled(void) {
    if (pc_net_deterministic()) {
        return true;
    }
    static const char* env = std::getenv("MELEE_UCF");
    return env ? env[0] != '0' : prefs.ucf;
}
extern "C" int pc_get_hud_mode(void) {
    return prefs.hud_mode;
}
extern "C" float pc_get_music_volume(void) {
    return prefs.music_volume;
}
extern "C" float pc_get_sfx_volume(void) {
    return prefs.sfx_volume;
}

extern "C" const char* pc_get_net_name(void) {
    return prefs.net_name.c_str();
}
extern "C" const char* pc_get_net_target(void) {
    return prefs.net_target.c_str();
}
/* The lobby's own code entry (gmonlinemode.c) writes back here so the next
 * session and the F1 menu field agree with what the player just typed. */
extern "C" void pc_set_net_target(const char* code) {
    prefs.net_target = code ? code : "";
    std::string error;
    launcher::save_preferences(config_path, prefs, error);
    if (port_menu.document) {
        if (auto* e = dynamic_cast<Rml::ElementFormControl*>(
                port_menu.document->GetElementById("net-target")))
            e->SetValue(prefs.net_target);
    }
}
extern "C" int pc_get_net_port(void) {
    const char* env_port = getenv("MELEE_NET_PORT");
    if (env_port && *env_port) {
        int p = std::atoi(env_port);
        if (p > 0 && p < 65536)
            return p;
    }
    return prefs.net_port;
}
extern "C" int pc_get_net_delay(void) {
    return prefs.net_delay;
}

extern "C" int pc_get_key_binding(int slot) {
    return slot >= 0 && slot < int(prefs.keys.size()) ? prefs.keys[slot] : 0;
}


extern "C" bool pc_live_editor_take_library(void) { return live_edit_library.exchange(false); }
extern "C" bool pc_live_editor_has_library(void) { return library_stage_index >= 0; }
extern "C" int pc_live_editor_library_index(void) { return library_stage_index; }
extern "C" bool pc_live_editor_play_first(void) { return std::exchange(library_play_first, false); }
extern "C" void pc_live_editor_unavailable(void) {
    library_launch_failed = true;
    pc_studio_request_return();
}

extern "C" bool pc_live_editor_take_toggle(void)
{
    return live_edit_toggle.exchange(false);
}

extern "C" void pc_remember_editor_graphics(uint64_t scene) {
    static uint64_t last = 0;
    if (scene && scene != last && !config_path.empty()) {
        if (std::ofstream(config_path.parent_path() / "last-editor-graphics.txt") << scene)
            last = scene;
    }
}

extern "C" void pc_live_editor_remember_stage(uint32_t id)
{
    if (id && !pc_net_active() && !config_path.empty())
        std::ofstream(config_path.parent_path() / "last-edited-stage.txt") << id;
}


extern "C" bool pc_live_editor_take_fighter(void)
{
    return live_edit_fighter.exchange(false);
}

extern "C" const char* pc_live_editor_binding_name(unsigned slot)
{
    if (slot >= prefs.keys.size() || !prefs.keys[slot])
        return "Unbound";
    return SDL_GetScancodeName(SDL_Scancode(prefs.keys[slot]));
}
