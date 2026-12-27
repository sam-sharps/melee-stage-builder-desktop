/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "stage_editor_ui.h"

#include <SDL3/SDL.h>
#include <RmlUi/Core.h>
#include <RmlUi/Core/Elements/ElementFormControlInput.h>
#include <aurora/rmlui.hpp>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <optional>
#include <string>
#include <unordered_map>
#include <vector>

#include <melee/gr/grcustomeditdesktop.h>
#include <melee/gr/grcustomeditmodel.h>

extern "C" bool grCustomLiveEditorIsActive(void);
extern "C" bool pc_live_editor_has_library(void);
extern "C" bool pc_stage_using_gamepad(void);
extern "C" int pc_get_key_binding(int slot);

namespace {
#if defined(__APPLE__)
constexpr bool mac = true;
#else
constexpr bool mac = false;
#endif

/* Piece pictures, kept for the session. Pixels can arrive on another thread. */
struct Picture {
    std::vector<std::byte> pixels;
    uint32_t width = 0, height = 0;
    bool failed = false;
};
std::mutex picture_lock;
std::unordered_map<unsigned, Picture> pictures;
unsigned picture_revision;

struct Field {
    const char* id;
    int command, index;
    float value;
    bool shown;
};

struct Hint {
    const char *keys, *label;
};
struct Section {
    int mode;  // The section that matches the current mode comes first.
    const char* title;
    std::vector<Hint> hints;
};

std::string number(float value) {
    char text[32];
    std::snprintf(text, sizeof(text), "%.2f", std::abs(value) < 0.005f ? 0.f : value);
    std::string result = text;
    while (result.back() == '0') result.pop_back();
    if (result.back() == '.') result.pop_back();
    return result;
}

std::string encode(const char* text) { return Rml::StringUtilities::EncodeRml(text ? text : ""); }

/* "dream_land_top_platform" becomes "Dream Land Top Platform". */
std::string piece_name(const char* name) {
    std::string out = name ? name : "";
    if (out.find('_') == std::string::npos) return out;
    bool start = true;
    for (auto& c : out) {
        if (c == '_') c = ' ';
        else if (start && c >= 'a' && c <= 'z') c = char(c - 32);
        start = c == ' ';
    }
    if (out.starts_with("Yoshis ")) out.insert(5, "'");
    return out;
}

/* "Cmd+Z|Cmd+Y" becomes key caps. "Mod" is the platform's command key. */
std::string key_caps(std::string_view keys) {
    std::string out;
    while (!keys.empty()) {
        const auto end = keys.find_first_of("+|", 1);
        std::string_view key = keys.substr(0, end);
        if (key == "Mod") key = mac ? "Cmd" : "Ctrl";
        if (key == "Alt" && mac) key = "Option";
        out += "<span class=\"cap\">" + encode(std::string(key).c_str()) + "</span>";
        if (end == std::string_view::npos) break;
        out += keys[end] == '|' ? "<span class=\"or\">or</span>" : "";
        keys.remove_prefix(end + 1);
    }
    return out;
}

const char* binding(int slot) {
    const int key = pc_get_key_binding(slot);
    const char* name = key ? SDL_GetScancodeName(SDL_Scancode(key)) : "";
    return name && *name ? name : "Unbound";
}

class Editor final : public Rml::EventListener {
public:
    void load(SDL_Window* target, const std::filesystem::path& resources) {
        window = target;
        auto* context = aurora::rmlui::get_context();
        if (!context) return;
        aurora::rmlui::register_texture_provider("piece", [this](std::string_view uri) { return picture(uri); });
        document = context->LoadDocument((resources / "stage-editor.rml").string());
        if (!document) {
            SDL_Log("Stage editor: could not load stage-editor.rml");
            return;
        }
        using E = Rml::EventId;
        for (auto id : {E::Click, E::Mousedown, E::Change, E::Keydown})
            document->AddEventListener(id, this);
        document->AddEventListener(E::Blur, this, true);
        document->AddEventListener(E::Focus, this, true);
    }

    void hide() {
        if (document && document->IsVisible()) document->Hide();
        grCustomEditDesktopWantPicture(-1, 0);
        set_cursor(SDL_SYSTEM_CURSOR_DEFAULT);
        help = menu = false;
        was_editing = false;
    }

    void toggle_help() {
        const auto* s = grCustomEditDesktopState();
        if (s->editing) push(GR_DESKTOP_HELP);
        else help = !help;
        help_device = 0;
    }

    void notify(const char* text) {
        message = text;
        message_at = SDL_GetTicks();
    }

    bool owns_keyboard() const {
        return document && document->IsVisible() && grCustomEditDesktopState()->active;
    }

    void update(const stage_editor_ui::Layout& layout) {
        if (!document) return;
        const auto& s = *grCustomEditDesktopState();
        const bool playing = !s.active && grCustomLiveEditorIsActive();
        if (layout.hidden || (!s.active && !playing)) {
            hide();
            return;
        }
        if (was_editing && playing) played_at = SDL_GetTicks();
        if (s.active && !was_editing) menu = help = false;
        was_editing = s.active;
        if (scale != layout.density || top != layout.top) {
            scale = layout.density;
            top = layout.top;
            document->SetProperty("font-size", std::to_string(13.f * scale) + "px");
            document->SetProperty("top", std::to_string(top) + "px");
        }
        if (!document->IsVisible()) document->Show(Rml::ModalFlag::None, Rml::FocusFlag::None);
        document->SetClass("gamepad", s.gamepad);
        bar(s, layout.library_button);
        palette(s);
        inspector(s);
        messages(s, playing);
        help_sheet(s);
        dialog(s);
        pointer(s);
    }

    bool event(const SDL_Event& e) {
        if (!document || !document->IsVisible()) return false;
        const auto& s = *grCustomEditDesktopState();
        if (!s.active) {
            if (help && e.type == SDL_EVENT_KEY_DOWN && e.key.key == SDLK_ESCAPE) {
                help = false;
                return true;
            }
            return help && mouse_event(e) && over_panel(e);
        }
        if (e.type == SDL_EVENT_KEY_DOWN) return key(s, e.key);
        if (e.type == SDL_EVENT_KEY_UP) {
            if (nudge_key == e.key.scancode) {
                nudge_key = SDL_SCANCODE_UNKNOWN;
                push(GR_DESKTOP_NUDGE_END);
            }
            return e.key.scancode < SDL_SCANCODE_F1 || e.key.scancode > SDL_SCANCODE_F12;
        }
        return mouse_event(e) && mouse(s, e);
    }

    void ProcessEvent(Rml::Event& event) override {
        auto* target = event.GetTargetElement();
        const auto id = event.GetId();
        if (id == Rml::EventId::Change) {
            if (target->GetId() == "search") {
                search = event.GetParameter<Rml::String>("value", "");
                if (event.GetParameter("linebreak", false)) place_first();
            } else if (event.GetParameter("linebreak", false)) target->Blur();
            return;
        }
        if (id == Rml::EventId::Focus) {
            just_focused = field(target) ? target : nullptr;
            return;
        }
        if (id == Rml::EventId::Blur) {
            if (auto* input = field(target)) commit(target->GetId(), input->GetValue());
            return;
        }
        if (field(target)) {
            /* The first click on a number selects it, ready to be replaced. */
            if (id == Rml::EventId::Click && just_focused == target && target->GetId() != "search") field(target)->Select();
            if (id == Rml::EventId::Click) just_focused = nullptr;
            return;
        }
        while (target && target != document && target->GetTagName() != "button" &&
               !target->IsClassSet("item") && !target->IsClassSet("tile"))
            target = target->GetParentNode();
        if (!target || target == document) return;
        const std::string name = target->GetId();
        if (id == Rml::EventId::Mousedown) {
            if (name.starts_with("piece-") && event.GetParameter("button", 0) == 0) pressed_piece = std::atoi(name.c_str() + 6);
            return;
        }
        if (id == Rml::EventId::Click) click(name);
    }

private:
    Rml::ElementDocument* document = nullptr;
    SDL_Window* window = nullptr;
    std::unordered_map<std::string, std::string> shown;  // Last value written to each element.
    std::vector<Field> fields;
    Rml::Element* just_focused = nullptr;
    std::string search, grid_key;
    std::vector<GrDesktopPiece> pieces;
    float scale = 0, top = -1;
    bool palette_open = false, menu = false, help = false, was_editing = false;
    bool stage_press = false, panel_press = false;
    int pressed_piece = -1, help_device = 0, help_mode = -1;
    bool carrying = false;
    SDL_Scancode nudge_key = SDL_SCANCODE_UNKNOWN;
    uint64_t played_at = 0, message_at = 0;
    std::string message;
    unsigned seen_pictures = 0;
    int seen_cursor = -1;
    SDL_Cursor* cursors[SDL_SYSTEM_CURSOR_COUNT] = {};
    SDL_SystemCursor cursor = SDL_SYSTEM_CURSOR_DEFAULT;

    static void push(int command, int index = 0, float value = 0) { grCustomEditDesktopPush(command, index, value); }

    /* Write to the document only when something changed: layout is not free. */
    bool changed(const std::string& key, const std::string& value) {
        auto [it, fresh] = shown.try_emplace(key, value);
        if (!fresh && it->second == value) return false;
        it->second = value;
        return true;
    }
    void rml(const char* id, const std::string& value) {
        if (changed(id, value))
            if (auto* e = document->GetElementById(id)) e->SetInnerRML(value);
    }
    void text(const char* id, const char* value) { rml(id, encode(value)); }
    void show(const char* id, bool visible, const char* display = "block") {
        if (changed(std::string(id) + "#d", visible ? "1" : "0"))
            if (auto* e = document->GetElementById(id)) e->SetProperty("display", visible ? display : "none");
    }
    void mark(const std::string& id, const char* name, bool on) {
        if (changed(id + "." + name, on ? "1" : "0"))
            if (auto* e = document->GetElementById(id)) e->SetClass(name, on);
    }
    void enable(const char* id, bool on) { mark(id, "off", !on); }

    static Rml::ElementFormControlInput* field(Rml::Element* e) {
        auto* input = dynamic_cast<Rml::ElementFormControlInput*>(e);
        return input && input->GetAttribute<Rml::String>("type", "") == "text" ? input : nullptr;
    }
    Rml::Element* focused_field() const {
        auto* focus = document->GetContext()->GetFocusElement();
        return focus && focus->GetOwnerDocument() == document && field(focus) ? focus : nullptr;
    }

    std::optional<aurora::rmlui::RuntimeTexture> picture(std::string_view uri) {
        const auto slash = uri.rfind('/');
        const unsigned key = unsigned(std::strtoul(std::string(uri.substr(slash + 1)).c_str(), nullptr, 10));
        std::lock_guard lock(picture_lock);
        const auto it = pictures.find(key);
        if (it == pictures.end() || it->second.pixels.empty()) return std::nullopt;
        return aurora::rmlui::RuntimeTexture{it->second.width, it->second.height, it->second.pixels, true, true};
    }

    void bar(const GrDesktopState& s, bool library) {
        show("bar", s.active, "flex");
        show("menu", menu && s.editing);
        show("library", library && s.has_library, "inline-block");
        if (!s.editing) return;  // A dialog is open. Leave the bar as it was.
        text("stage-name", s.stage ? s.stage : "Stage");
        text("key-save", mac ? "Cmd+S" : "Ctrl+S");
        rml("save", s.saving ? "Saving" : "Save");
        mark("save", "idle", !(s.saving || (s.dirty && s.can_save)));
        enable("undo", s.can_undo && !s.draft);
        enable("redo", s.can_redo && !s.draft);
        mark("pieces", "on", palette_open || s.piece_cursor >= 0);
        mark("spawns", "on", s.mode == GRCEM_SPAWNS);
        mark("bounds", "on", s.mode == GRCEM_BOUNDS);
        mark("snap", "on", s.snap);
        enable("menu-save", s.dirty && s.can_save);
    }

    void palette(const GrDesktopState& s) {
        const bool open = s.editing && (palette_open || s.piece_cursor >= 0);
        show("palette", open, "flex");
        if (!open) {
            grCustomEditDesktopWantPicture(-1, 0);
            return;
        }
        for (int i = 0; i < 7; ++i) mark("category-" + std::to_string(i), "on", search.empty() && s.category == i);
        mark("variants", "on", s.variants || !search.empty());

        const GrDesktopPiece* list;
        const int count = grCustomEditDesktopPieces(search.empty() ? s.category : 0, s.variants || !search.empty(), &list);
        pieces.clear();
        std::string key = std::to_string(s.piece_cursor >= 0);
        const auto wanted = Rml::StringUtilities::ToLower(search);
        for (int i = 0; i < count; ++i) {
            if (!wanted.empty() && Rml::StringUtilities::ToLower(piece_name(list[i].name)).find(wanted) == std::string::npos) continue;
            pieces.push_back(list[i]);
            key += "," + std::to_string(list[i].entry) + (list[i].favorite ? "f" : "") + (list[i].available ? "" : "x");
        }
        const bool rebuilt = key != grid_key;
        if (rebuilt) {
            grid_key = key;
            std::string tiles;
            for (const auto& piece : pieces) {
                const auto entry = std::to_string(piece.entry);
                tiles += "<div class=\"tile" + std::string(piece.available ? "" : " off") + "\" id=\"piece-" + entry +
                    "\"><div class=\"art\" id=\"art-" + entry + "\"></div><button class=\"star" +
                    (piece.favorite ? " on" : "") + "\" id=\"star-" + entry + "\">♥</button><p>" + encode(piece_name(piece.name).c_str()) + "</p></div>";
            }
            if (pieces.empty()) tiles = search.empty() && s.category == 2 ? "<p class=\"empty\">No favorites yet</p>" : "<p class=\"empty\">No pieces</p>";
            if (auto* grid = document->GetElementById("grid")) grid->SetInnerRML(tiles);
            seen_cursor = -1;
        }
        draw_pictures(rebuilt);
        if (s.piece_cursor != seen_cursor) {
            if (seen_cursor >= 0 && seen_cursor < int(pieces.size()))
                set_tile_cursor(seen_cursor, false);
            seen_cursor = s.piece_cursor;
            if (seen_cursor >= 0 && seen_cursor < int(pieces.size())) set_tile_cursor(seen_cursor, true);
        }
    }

    void set_tile_cursor(int index, bool on) {
        auto* tile = document->GetElementById("piece-" + std::to_string(pieces[index].entry));
        if (!tile) return;
        tile->SetClass("cursor", on);
        if (on) tile->ScrollIntoView({Rml::ScrollAlignment::Nearest});
    }

    /* Ask for one missing picture at a time, starting with what is on screen. */
    void draw_pictures(bool rebuilt) {
        std::lock_guard lock(picture_lock);
        auto* list = document->GetElementById("list");
        const bool fresh = rebuilt || seen_pictures != picture_revision;
        seen_pictures = picture_revision;
        const float from = list ? list->GetAbsoluteTop() : 0, to = from + (list ? list->GetClientHeight() : 0);
        const GrDesktopPiece *visible = nullptr, *next = nullptr;
        for (const auto& piece : pieces) {
            const auto it = pictures.find(piece.key);
            if (it == pictures.end()) {
                if (!next) next = &piece;
                if (visible) continue;
                auto* tile = document->GetElementById("piece-" + std::to_string(piece.entry));
                const float y = tile ? tile->GetAbsoluteTop() : 0;
                if (tile && y + tile->GetClientHeight() > from && y < to) visible = &piece;
            } else if (fresh && !it->second.pixels.empty()) {
                auto* art = document->GetElementById("art-" + std::to_string(piece.entry));
                if (art && !art->HasChildNodes())
                    art->SetInnerRML("<img src=\"piece://" + std::to_string(piece.key) + "\"/>");
            }
        }
        if (visible) next = visible;
        grCustomEditDesktopWantPicture(next ? next->entry : -1, next ? next->key : 0);
    }

    void inspector(const GrDesktopState& s) {
        const bool spawns = s.mode == GRCEM_SPAWNS, bounds = s.mode == GRCEM_BOUNDS;
        const bool route = s.mode == GRCEM_ROUTE, shape = s.mode == GRCEM_SHAPE;
        const bool piece = !spawns && !bounds && !route && !shape && (s.draft || s.selected > 0);
        const bool open = s.editing && (piece || spawns || bounds || route || shape);
        show("inspector", open, "flex");
        fields.clear();
        if (!open) return;

        const std::string count = std::to_string(s.selected) + " pieces";
        rml("title", spawns ? std::string("Spawn points") : bounds ? "Blast zones" : !s.draft && s.selected > 1 ? count : piece_name(s.piece));
        rml("subtitle", route ? "Motion" : shape ? "Reshape" : s.draft ? "New piece" : "");
        show("subtitle", route || shape || s.draft);
        show("done", spawns || bounds || route || shape, "inline-block");

        const bool position = piece || (spawns && s.spawn_count > 0) || (route && s.route_on);
        const bool one = piece && (s.draft || s.selected == 1);
        show("position", position, "flex");
        show("size", one && s.can_resize, "flex");
        show("turn", piece, "flex");
        show("edges", bounds);
        fields = {
            {"x", GR_DESKTOP_SET_X, 0, s.x, position}, {"y", GR_DESKTOP_SET_Y, 0, s.y, position},
            {"w", GR_DESKTOP_SET_WIDTH, 0, s.width, one}, {"h", GR_DESKTOP_SET_HEIGHT, 0, s.height, one},
            {"angle", GR_DESKTOP_SET_ANGLE, 0, s.angle, piece},
            {"left", GR_DESKTOP_BOUND, 0, s.blast[0], bounds}, {"right", GR_DESKTOP_BOUND, 1, s.blast[1], bounds},
            {"bottom", GR_DESKTOP_BOUND, 2, s.blast[2], bounds}, {"top", GR_DESKTOP_BOUND, 3, s.blast[3], bounds},
            {"period", GR_DESKTOP_ROUTE_PERIOD, 0, s.route_period, route && s.route_on},
            {"phase", GR_DESKTOP_ROUTE_PHASE, 0, s.route_phase, route && s.route_on},
        };
        for (const auto& f : fields) write_field(f);

        surfaces(s, piece);
        show("piece-tools", piece && !s.draft);
        enable("reshape", s.can_reshape);
        enable("motion", s.can_move_on_route);
        enable("mirror", !s.is_base);

        show("spawn-tools", spawns);
        mark("spawn-start", "on", !s.respawns);
        mark("spawn-respawn", "on", s.respawns);
        for (int i = 0; i < 6; ++i) {
            const auto id = "player-" + std::to_string(i);
            show(id.c_str(), i < s.spawn_count, "inline-block");
            mark(id, "on", i == s.spawn_player);
        }
        show("bounds-tools", bounds);

        show("route-tools", route);
        mark("route-on", "on", s.route_on);
        rml("route-on", s.route_on ? "On" : "Off");
        show("route-detail", s.route_on);
        for (int i = 0; i < 4; ++i) {
            const auto id = "point-" + std::to_string(i);
            show(id.c_str(), i < s.route_count, "inline-block");
            mark(id, "on", i == s.route_point);
        }
        show("route-points", s.route_loop, "flex");
        enable("route-add", s.route_count < 4);
        enable("route-remove", s.route_count > 2);

        show("shape-tools", shape && !s.surfaces);
        show("surface-tools", shape && s.surfaces);
        show("shape-tabs", shape && s.shape_has_surfaces, "flex");
        mark("shape-points", "on", !s.surfaces);
        mark("shape-surfaces", "on", s.surfaces);
        mark("shape-keep", "on", !s.shape_stretch);
        mark("shape-stretch", "on", s.shape_stretch);
        mark("shape-insert", "on", s.inserting);
        enable("shape-delete", s.shape_deletable);
        show("surface-kinds", s.surface >= 0);
        show("surface-none", s.surface < 0);
        static const char* kinds[] = {"Automatic", "Floor", "Ceiling", "Left wall", "Right wall"};
        for (int i = 0; i < 5; ++i) {
            const auto id = "kind-" + std::to_string(i);
            mark(id, "on", s.surface_kind == i);
            enable(id.c_str(), s.surface_kinds & (1u << i));
        }
        rml("kind-0", s.surface_effective > 0 && s.surface_effective < 5 && !s.surface_kind
            ? std::string("Automatic (") + kinds[s.surface_effective] + ")" : "Automatic");
    }

    void surfaces(const GrDesktopState& s, bool piece) {
        /* The same order the controller steps through. */
        static const struct { const char *id; unsigned bit; } rows[] = {
            {"material", GRCEM_MATERIAL}, {"traction", GRCEM_TRACTION}, {"drop", GRCEM_DROP_THROUGH},
            {"tech", GRCEM_TECHABLE}, {"ledge-left", GRCEM_LEFT_LEDGE}, {"ledge-right", GRCEM_RIGHT_LEDGE}};
        int row = 0;
        show("surfaces", piece && s.surface_mask);
        for (const auto& r : rows) {
            const bool has = s.surface_mask & r.bit;
            const std::string id = std::string("row-") + r.id;
            show(id.c_str(), has, "flex");
            mark(id, "cursor", has && row == s.property_row);
            row += has;
            if (r.bit != GRCEM_MATERIAL && r.bit != GRCEM_TRACTION) {
                mark(r.id, "on", s.surface_values & r.bit);
                rml(r.id, s.surface_values & r.bit ? "On" : "Off");
            }
        }
        text("material", s.material);
        rml("traction", number(s.traction));
    }

    void write_field(const Field& f) {
        if (!f.shown) return;
        auto* input = field(document->GetElementById(f.id));
        if (!input || input == focused_field()) return;
        const auto value = number(f.value);
        if (changed(std::string(f.id) + "#v", value)) input->SetValue(value);
    }

    void commit(const std::string& id, const std::string& typed) {
        for (const auto& f : fields) {
            if (id != f.id) continue;
            shown.erase(id + "#v");  // Show the accepted value, whatever was typed.
            std::string value = typed;
            std::replace(value.begin(), value.end(), ',', '.');
            char* end = nullptr;
            const float parsed = std::strtof(value.c_str(), &end);
            while (*end == ' ') ++end;
            if (end != value.c_str() && !*end && std::isfinite(parsed) && number(parsed) != number(f.value))
                push(f.command, f.index, parsed);
        }
    }

    void messages(const GrDesktopState& s, bool playing) {
        const auto now = SDL_GetTicks();
        if (s.message) notify(s.message);
        const bool visible = s.editing && message_at && now - message_at < 2500;
        show("toast", visible);
        if (visible) text("toast", message.c_str());
        show("pad-help", s.editing && s.gamepad && !s.help);
        /* Playing keeps the screen clear. The way back shows for a moment. */
        const bool chip = playing && played_at && now - played_at < 4000;
        show("chip", chip);
        if (chip) rml("chip", key_caps(pc_stage_using_gamepad() ? "Y+B" : "F2") + "Edit");
    }

    static constexpr int playing_mode = -2, any_mode = -3;

    static std::string sections(const std::vector<Section>& list, int mode) {
        std::string out;
        for (int pass = 0; pass < 2; ++pass)
            for (const auto& section : list) {
                if ((section.mode == mode) != (pass == 0)) continue;
                /* Leave out what does nothing right now. */
                if (section.mode != mode && section.mode > GRCEM_CANVAS) continue;
                if (mode == playing_mode && section.mode != mode && std::strcmp(section.title, "Stage")) continue;
                out += "<div class=\"help-section\"><h3>" + encode(section.title) + "</h3>";
                for (const auto& hint : section.hints)
                    out += "<div class=\"help-row\"><span class=\"help-label\">" + encode(hint.label) +
                        "</span><span class=\"help-keys\">" + key_caps(hint.keys) + "</span></div>";
                out += "</div>";
            }
        return out;
    }

    void help_sheet(const GrDesktopState& s) {
        const bool open = s.active ? s.help : help;
        show("help", open, "flex");
        if (!open) {
            help_device = 0;
            help_mode = -1;
            return;
        }
        if (!help_device) help_device = pc_stage_using_gamepad() ? 2 : 1;
        const int mode = s.active ? int(s.mode) : playing_mode;
        mark("help-keyboard", "on", help_device == 1);
        mark("help-controller", "on", help_device == 2);
        if (help_mode == help_device * 100 + mode) return;
        help_mode = help_device * 100 + mode;
        static const std::vector<Section> keyboard = {
            {GRCEM_CANVAS, "Edit", {
                {"A", "Pieces"}, {"Shift+Click", "Select more"}, {"Mod+A", "Select all"},
                {"Mod+D", "Duplicate"}, {"M", "Mirror copy"}, {"Delete", "Delete"},
                {"C", "Center"}, {"L", "Level"}, {"R", "Reshape"}, {"O", "Motion"},
                {"S", "Spawn points"}, {"B", "Blast zones"}, {"Esc", "Back"}}},
            {any_mode, "Move and turn", {
                {"Arrows", "Move 1"}, {"Shift+Arrows", "Move 5"}, {"Alt+Arrows", "Move 0.25"},
                {"Q|E", "Turn 15\u00b0"}, {"Shift+Q|Shift+E", "Turn 1\u00b0"}, {"G", "Snap"},
                {"Alt+Drag", "Ignore snap"}, {"Shift+Drag", "Keep proportions"}}},
            {any_mode, "View", {{"Scroll", "Zoom"}, {"Right drag", "Pan"}, {"F", "Fit stage"}}},
            {any_mode, "Stage", {
                {"F2", "Edit / Play"}, {"F5", "Choose fighter"}, {"F4", "Take stage photo"},
                {"Mod+Z", "Undo"}, {"Mod+Shift+Z", "Redo"}, {"Mod+S", "Save"}, {"F3", "Controls"}}},
        };
        static const std::vector<Section> controller = {
            {GRCEM_CANVAS, "Edit", {
                {"Stick", "Cursor"}, {"A", "Select, hold to drag"}, {"R+A", "Pieces"}, {"Z+A", "Properties"},
                {"X", "Duplicate"}, {"R+X", "Mirror copy"}, {"Y", "Delete"}, {"R+Y", "Reshape"}, {"Z+R", "Motion"},
                {"L+Y", "Spawn points"}, {"L+A", "Blast zones"}, {"B", "Back"}}},
            {any_mode, "Move and turn", {
                {"A+D-pad", "Move 1"}, {"A+R+D-pad", "Move 5"}, {"A+L+D-pad", "Move 0.25"},
                {"C-stick", "Turn"}, {"Z+L", "Level"}, {"Z+D-pad", "Center or align"}, {"A+X", "Turn from a corner"}}},
            {any_mode, "View", {{"L+R+Stick", "Pan"}, {"L+R+C-stick", "Zoom"}, {"L+R+X", "Fit stage"}}},
            {any_mode, "Stage", {
                {"Start", "Play"}, {"Y+B", "Edit again"}, {"Z+Start", "Choose fighter"}, {"Z+Down", "Take stage photo"},
                {"L+R+Start", "Library"}, {"L+B", "Undo"}, {"R+B", "Redo"}, {"L+R+B", "Reset stage"}}},
            {GRCEM_CATALOG, "Pieces", {{"L|R", "Category"}, {"A", "Choose"}, {"X", "Favorite"}, {"Y", "All variants"}}},
            {GRCEM_DRAFT, "New piece", {{"A", "Place"}, {"X+Stick", "Resize"}, {"C-stick", "Turn"}, {"Z+A", "Properties"}}},
            {GRCEM_SHAPE, "Reshape", {
                {"D-pad", "Next point"}, {"A+Stick", "Move point"}, {"X", "Add point"}, {"Z+Y", "Delete point"},
                {"R+A", "Move mirrored pair"}, {"R+X", "Add mirrored pair"}, {"Z+X", "Surfaces"}, {"Y", "Reset shape"}}},
            {GRCEM_ROUTE, "Motion", {
                {"Z+X", "On / Off"}, {"D-pad", "Point and cycle"}, {"Z+D-pad", "Start offset"},
                {"X", "Add point"}, {"Y", "Remove point"}}},
            {GRCEM_SPAWNS, "Spawn points", {{"D-pad", "Next player"}, {"Y", "Start / Respawn"}, {"X", "Reset point"}}},
            {GRCEM_BOUNDS, "Blast zones", {{"Stick", "Move"}, {"C-stick", "Resize"}, {"X", "Reset"}}},
        };
        const int section = mode == GRCEM_PROPERTIES ? int(GRCEM_CANVAS) : mode;
        std::string body = sections(help_device == 1 ? keyboard : controller, section);
        if (help_device == 1) {
            /* A match uses the player's own key bindings. */
            const std::string move = std::string(binding(13)) + "|" + binding(12);
            const std::vector<Section> match = {{playing_mode, "In a match", {
                {move.c_str(), "Move"}, {binding(14), "Up"}, {binding(15), "Down"}, {binding(0), "Attack"},
                {binding(1), "Special"}, {binding(2), "Jump"}, {binding(7), "Shield"}, {binding(5), "Grab"}}}};
            body = mode == playing_mode ? sections(match, mode) + body : body + sections(match, mode);
        }
        rml("help-body", body);
        if (auto* e = document->GetElementById("help-body")) e->SetScrollTop(0);
    }

    void dialog(const GrDesktopState& s) {
        show("dialog", s.dialog != GR_DESKTOP_DIALOG_NONE, "flex");
        if (!s.dialog) return;
        text("dialog-title", s.dialog_title);
        text("dialog-message", s.dialog_message);
        show("dialog-message", s.dialog_message && *s.dialog_message);
        show("dialog-buttons", s.dialog == GR_DESKTOP_DIALOG_ASK, "flex");
        const auto button = [&](const char* id, const char* label, const char* pad) {
            show(id, label && *label, "inline-block");
            rml(id, encode(label) + (s.gamepad ? " " + key_caps(pad) : ""));
        };
        button("dialog-primary", s.dialog_primary, "A");
        button("dialog-secondary", s.dialog_secondary, "B");
    }

    void set_cursor(SDL_SystemCursor next) {
        if (next == cursor) return;
        cursor = next;
        if (!cursors[next]) cursors[next] = SDL_CreateSystemCursor(next);
        if (cursors[next]) SDL_SetCursor(cursors[next]);
    }
    void pointer(const GrDesktopState& s) {
        static const SDL_SystemCursor shapes[] = {
            SDL_SYSTEM_CURSOR_DEFAULT, SDL_SYSTEM_CURSOR_MOVE, SDL_SYSTEM_CURSOR_POINTER,
            SDL_SYSTEM_CURSOR_NWSE_RESIZE, SDL_SYSTEM_CURSOR_NESW_RESIZE, SDL_SYSTEM_CURSOR_CROSSHAIR};
        auto* hover = document->GetContext()->GetHoverElement();
        const bool panel = hover && hover->GetOwnerDocument() == document && hover != document && !stage_press;
        set_cursor(!s.editing || panel ? SDL_SYSTEM_CURSOR_DEFAULT : shapes[s.pointer_hint]);
    }

    static bool mouse_event(const SDL_Event& e) {
        return e.type == SDL_EVENT_MOUSE_MOTION || e.type == SDL_EVENT_MOUSE_WHEEL ||
            e.type == SDL_EVENT_MOUSE_BUTTON_DOWN || e.type == SDL_EVENT_MOUSE_BUTTON_UP;
    }
    bool over_panel(const SDL_Event& e) const {
        const float x = e.type == SDL_EVENT_MOUSE_WHEEL ? e.wheel.mouse_x : e.type == SDL_EVENT_MOUSE_MOTION ? e.motion.x : e.button.x;
        const float y = e.type == SDL_EVENT_MOUSE_WHEEL ? e.wheel.mouse_y : e.type == SDL_EVENT_MOUSE_MOTION ? e.motion.y : e.button.y;
        int width = 0, height = 0;
        SDL_GetWindowSize(window, &width, &height);
        auto* context = document->GetContext();
        const auto size = context->GetDimensions();
        auto* hit = context->GetElementAtPoint({x * size.x / std::max(width, 1), y * size.y / std::max(height, 1)});
        return hit && hit != document && hit->GetOwnerDocument() == document;
    }

    bool mouse(const GrDesktopState& s, const SDL_Event& e) {
        const bool left = e.button.button == SDL_BUTTON_LEFT;
        const bool panel = over_panel(e);
        if (e.type == SDL_EVENT_MOUSE_BUTTON_DOWN) {
            if (!panel) {
                menu = false;
                if (auto* focus = focused_field()) focus->Blur();
                if (left) stage_press = true;
                return !s.editing;
            }
            auto* hover = document->GetContext()->GetHoverElement();
            bool in_menu = false;
            for (auto* at = hover; at; at = at->GetParentNode())
                in_menu |= at->GetId() == "menu" || at->GetId() == "stage";
            if (!in_menu) menu = false;
            if (left) panel_press = true;
            return true;
        }
        if (e.type == SDL_EVENT_MOUSE_BUTTON_UP && left) {
            const bool drop = carrying && !panel;
            const bool stage = stage_press;
            stage_press = panel_press = carrying = false;
            pressed_piece = -1;
            if (drop) push(GR_DESKTOP_DROP);
            return !stage;
        }
        if (stage_press) return false;  // A drag that began on the stage may cross a panel.
        if (e.type == SDL_EVENT_MOUSE_MOTION && panel_press) {
            if (pressed_piece >= 0 && !panel && !carrying) {
                carrying = true;
                push(GR_DESKTOP_PLACE, pressed_piece);
            }
            return !carrying || panel;
        }
        return panel || !s.editing;
    }

    void step_field(Rml::Element* element, float amount) {
        for (const auto& f : fields)
            if (element->GetId() == f.id) {
                push(f.command, f.index, f.value + amount);
                /* Keep the number in step while it still has the caret. */
                if (auto* input = field(element)) {
                    input->SetValue(number(f.value + amount));
                    input->Select();
                }
            }
    }

    bool key(const GrDesktopState& s, const SDL_KeyboardEvent& e) {
        const auto code = e.key;
        const bool command = e.mod & (mac ? SDL_KMOD_GUI : SDL_KMOD_CTRL);
        const bool shift = e.mod & SDL_KMOD_SHIFT, alt = e.mod & SDL_KMOD_ALT;
        const float step = shift ? 5.f : alt ? 0.25f : 1.f;
        if (code >= SDLK_F1 && code <= SDLK_F12) return false;
        if (auto* focus = focused_field()) {
            if (code == SDLK_ESCAPE) {
                if (focus->GetId() == "search" && !search.empty()) {
                    if (auto* input = field(focus)) input->SetValue("");
                    search.clear();
                } else {
                    for (const auto& f : fields)
                        if (focus->GetId() == f.id)
                            if (auto* input = field(focus)) input->SetValue(number(f.value));
                    focus->Blur();
                }
            } else if (code == SDLK_UP || code == SDLK_DOWN) step_field(focus, code == SDLK_UP ? step : -step);
            else if (command && code == SDLK_S) { focus->Blur(); push(GR_DESKTOP_SAVE); }
            return true;
        }
        if (s.dialog) {
            if (e.repeat || s.dialog != GR_DESKTOP_DIALOG_ASK) return true;
            /* Escape only leaves things as they are. It never discards edits. */
            const bool cancel = s.dialog_secondary && !std::strcmp(s.dialog_secondary, "Cancel");
            if (code == SDLK_ESCAPE && cancel) push(GR_DESKTOP_CANCEL);
            if (code == SDLK_RETURN || code == SDLK_KP_ENTER) push(GR_DESKTOP_CONFIRM);
            return true;
        }
        if (s.help) {
            if (code == SDLK_ESCAPE && !e.repeat) push(GR_DESKTOP_HELP);
            return true;
        }
        if (!s.editing) return true;
        const int horizontal = (code == SDLK_RIGHT) - (code == SDLK_LEFT);
        const int vertical = (code == SDLK_UP) - (code == SDLK_DOWN);
        if (horizontal || vertical) {
            nudge_key = e.scancode;
            push(horizontal ? GR_DESKTOP_NUDGE_X : GR_DESKTOP_NUDGE_Y, 0, (horizontal + vertical) * step);
            return true;
        }
        if (command && code == SDLK_Z) { push(shift ? GR_DESKTOP_REDO : GR_DESKTOP_UNDO); return true; }
        if (code == SDLK_Q || code == SDLK_E) {
            push(GR_DESKTOP_ROTATE, 0, (code == SDLK_Q ? 1.f : -1.f) * (shift ? 1.f : 15.f));
            return true;
        }
        if (e.repeat) return true;
        if (command) {
            if (code == SDLK_Y) push(GR_DESKTOP_REDO);
            else if (code == SDLK_S) push(GR_DESKTOP_SAVE);
            else if (code == SDLK_A) push(GR_DESKTOP_SELECT_ALL);
            else if (code == SDLK_D) push(GR_DESKTOP_DUPLICATE);
            else return false;  // The window's own shortcuts.
            return true;
        }
        switch (code) {
        case SDLK_ESCAPE:
            if (menu) menu = false;
            else if (palette_open && s.mode == GRCEM_CANVAS && !s.selected) palette_open = false;
            else push(GR_DESKTOP_BACK);
            break;
        case SDLK_A: click("pieces"); break;
        case SDLK_M: push(GR_DESKTOP_MIRROR); break;
        case SDLK_DELETE: case SDLK_BACKSPACE: push(GR_DESKTOP_DELETE); break;
        case SDLK_C: push(GR_DESKTOP_CENTER); break;
        case SDLK_L: push(GR_DESKTOP_LEVEL); break;
        case SDLK_R: push(GR_DESKTOP_MODE, GRCEM_SHAPE); break;
        case SDLK_O: push(GR_DESKTOP_MODE, GRCEM_ROUTE); break;
        case SDLK_S: push(GR_DESKTOP_MODE, GRCEM_SPAWNS); break;
        case SDLK_B: push(GR_DESKTOP_MODE, GRCEM_BOUNDS); break;
        case SDLK_G: push(GR_DESKTOP_SNAP); break;
        case SDLK_F: push(GR_DESKTOP_FIT); break;
        default: break;
        }
        return true;
    }

    void place_first() {
        for (const auto& piece : pieces)
            if (piece.available) {
                push(GR_DESKTOP_PLACE, piece.entry);
                if (auto* focus = focused_field()) focus->Blur();
                return;
            }
    }

    void click(const std::string& id) {
        const auto& s = *grCustomEditDesktopState();
        if (auto* e = document->GetElementById(id); e && e->IsClassSet("off")) return;
        const auto suffix = [&id](const char* prefix) {
            return id.starts_with(prefix) ? std::atoi(id.c_str() + std::strlen(prefix)) : -1;
        };
        int index;
        if (id == "stage") { menu = !menu; return; }
        menu = false;
        if (id == "help-close") { toggle_help(); return; }
        if (id == "help-keyboard" || id == "help-controller") { help_device = id == "help-keyboard" ? 1 : 2; return; }
        if (id == "dialog-primary") { push(GR_DESKTOP_CONFIRM); return; }
        if (id == "dialog-secondary") { push(GR_DESKTOP_CANCEL); return; }
        if (!s.editing) return;

        if (id == "pieces") {
            palette_open = !(palette_open || s.piece_cursor >= 0);
            if (s.piece_cursor >= 0) push(GR_DESKTOP_BACK);
        } else if ((index = suffix("piece-")) >= 0) push(GR_DESKTOP_PLACE, index);
        else if ((index = suffix("star-")) >= 0) push(GR_DESKTOP_FAVORITE, index);
        else if ((index = suffix("category-")) >= 0) {
            if (auto* input = field(document->GetElementById("search"))) input->SetValue("");
            search.clear();
            push(GR_DESKTOP_CATEGORY, index);
        } else if ((index = suffix("player-")) >= 0) push(GR_DESKTOP_SPAWN_PLAYER, index);
        else if ((index = suffix("point-")) >= 0) push(GR_DESKTOP_ROUTE_POINT, index);
        else if ((index = suffix("kind-")) >= 0) push(GR_DESKTOP_SURFACE_KIND, index);
        else {
            const auto toggle = [&s](unsigned bit) { return s.surface_values & bit ? 0.f : 1.f; };
            const struct { const char* id; int command, index; float value; } actions[] = {
                {"library", GR_DESKTOP_LIBRARY}, {"play", GR_DESKTOP_PLAY}, {"controls", GR_DESKTOP_HELP},
                {"undo", GR_DESKTOP_UNDO}, {"redo", GR_DESKTOP_REDO}, {"save", GR_DESKTOP_SAVE},
                {"menu-save", GR_DESKTOP_SAVE}, {"menu-fit", GR_DESKTOP_FIT}, {"menu-photo", GR_DESKTOP_PHOTO},
                {"menu-fighter", GR_DESKTOP_FIGHTER}, {"menu-reset", GR_DESKTOP_RESET_STAGE},
                {"snap", GR_DESKTOP_SNAP}, {"spawns", GR_DESKTOP_MODE, GRCEM_SPAWNS}, {"bounds", GR_DESKTOP_MODE, GRCEM_BOUNDS},
                {"done", GR_DESKTOP_MODE, GRCEM_CANVAS}, {"variants", GR_DESKTOP_VARIANTS, 0, s.variants ? 0.f : 1.f},
                {"material-previous", GR_DESKTOP_SURFACE, GRCEM_MATERIAL, -1}, {"material-next", GR_DESKTOP_SURFACE, GRCEM_MATERIAL, 1},
                {"traction-previous", GR_DESKTOP_SURFACE, GRCEM_TRACTION, -1}, {"traction-next", GR_DESKTOP_SURFACE, GRCEM_TRACTION, 1},
                {"drop", GR_DESKTOP_SURFACE, GRCEM_DROP_THROUGH, toggle(GRCEM_DROP_THROUGH)},
                {"tech", GR_DESKTOP_SURFACE, GRCEM_TECHABLE, toggle(GRCEM_TECHABLE)},
                {"ledge-left", GR_DESKTOP_SURFACE, GRCEM_LEFT_LEDGE, toggle(GRCEM_LEFT_LEDGE)},
                {"ledge-right", GR_DESKTOP_SURFACE, GRCEM_RIGHT_LEDGE, toggle(GRCEM_RIGHT_LEDGE)},
                {"level", GR_DESKTOP_LEVEL}, {"center", GR_DESKTOP_CENTER},
                {"reshape", GR_DESKTOP_MODE, GRCEM_SHAPE}, {"motion", GR_DESKTOP_MODE, GRCEM_ROUTE},
                {"duplicate", GR_DESKTOP_DUPLICATE}, {"mirror", GR_DESKTOP_MIRROR}, {"delete", GR_DESKTOP_DELETE},
                {"spawn-start", GR_DESKTOP_SPAWN_KIND, 0}, {"spawn-respawn", GR_DESKTOP_SPAWN_KIND, 1},
                {"spawn-reset", GR_DESKTOP_SPAWN_RESET}, {"bounds-reset", GR_DESKTOP_BOUNDS_RESET},
                {"route-on", GR_DESKTOP_ROUTE_ENABLE, 0, s.route_on ? 0.f : 1.f},
                {"route-add", GR_DESKTOP_ROUTE_ADD}, {"route-remove", GR_DESKTOP_DELETE},
                {"shape-points", GR_DESKTOP_SHAPE_SURFACES, 0, 0}, {"shape-surfaces", GR_DESKTOP_SHAPE_SURFACES, 0, 1},
                {"shape-keep", GR_DESKTOP_SHAPE_STRETCH, 0, 0}, {"shape-stretch", GR_DESKTOP_SHAPE_STRETCH, 0, 1},
                {"shape-insert", GR_DESKTOP_INSERT}, {"shape-delete", GR_DESKTOP_DELETE}, {"shape-reset", GR_DESKTOP_SHAPE_RESET}};
            for (const auto& action : actions)
                if (id == action.id) push(action.command, action.index, action.value);
        }
    }
};
Editor editor;
}  // namespace

extern "C" void pc_editor_picture_ready(unsigned key, const unsigned char* pixels, unsigned width,
                                        unsigned height, unsigned stride, bool bgra) {
    Picture picture{std::vector<std::byte>(size_t(width) * height * 4), width, height};
    auto* out = reinterpret_cast<unsigned char*>(picture.pixels.data());
    for (unsigned y = 0; y < height; ++y)
        for (unsigned x = 0; x < width; ++x, out += 4) {
            const auto* in = pixels + size_t(y) * stride + x * 4;
            out[0] = in[bgra ? 2 : 0];
            out[1] = in[1];
            out[2] = in[bgra ? 0 : 2];
            out[3] = 255;  // The game's alpha channel is not coverage.
        }
    std::lock_guard lock(picture_lock);
    pictures[key] = std::move(picture);
    ++picture_revision;
}
extern "C" void pc_editor_picture_failed(unsigned key) {
    std::lock_guard lock(picture_lock);
    pictures[key].failed = true;
    ++picture_revision;
}
extern "C" bool pc_stage_editor_owns_keyboard(void) { return editor.owns_keyboard(); }

namespace stage_editor_ui {
void init(SDL_Window* window, const std::filesystem::path& resources) { editor.load(window, resources); }
bool event(const SDL_Event& event) { return editor.event(event); }
void update(const Layout& layout) { editor.update(layout); }
void toggle_help() { editor.toggle_help(); }
void notify(const char* message) { editor.notify(message); }
void hide() { editor.hide(); }
}  // namespace stage_editor_ui
