// Exercise the shipping launcher gate and return path with actual inboxes,
// selectors and stage-test files; only platform boundaries are substituted.
#include <algorithm>
#include <cassert>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>
#ifdef _WIN32
#include <windows.h>
#endif

namespace fs = std::filesystem;
const std::string catalog(64, 'c');
struct Document {
    bool visible = true;
    void Hide() { visible = false; }
    void Show() { visible = true; }
};
enum { PC_STUDIO_RESUMED };
struct Studio {
    int resumes = 0;
    void send_action(int action) { assert(visible && action == PC_STUDIO_RESUMED); ++resumes; }
    bool visible = true, can_suspend = true;
    fs::path request;
    bool embedded() { return visible; }
    bool working() { return false; }
    fs::path test_request() { return request; }
    std::string verified_catalog(const fs::path&) { return catalog; }
    bool suspend_library() { if (!can_suspend) return false; visible = false; return true; }
    bool resume_library() { visible = true; return true; }
    void close_library() { assert(false && "preview must preserve the editor session"); }
};

namespace stage_studio {
fs::path active, tables;
bool tables_valid = true;
bool pc_builder_config_load(const char*) { return tables_valid; }
// ASSET_PATHS
bool use_pack(const fs::path& dir, const std::string&, std::string& disc) {
    if (!regular(dir / "game.iso")) return false;
    active = dir;
    tables = dir / "stage-builder.nmsb";
    disc = utf8(dir / "game.iso");
    return true;
}
// USE_STAGE
}
namespace launcher {
struct Header { bool supported; };
Header inspect_disc_header(const std::string&) { return {true}; }
}

// ACTUAL_ROUTE
bool online = false, mountable = true;
unsigned committed = 0, errors = 0;
fs::path active_profile;
std::string preview_stage;
fs::path library_scratch;
int library_stage_index = -1;
unsigned requested_stage = 0;
bool library_launch_failed = false, library_play_first = false;
bool live_edit_toggle, live_edit_fighter, live_edit_help, live_edit_library;
void grCustomLiveEditorRequest(uint32_t id, bool choose) { assert(!choose); requested_stage = id; }
bool pc_net_active() { return online; }
bool aurora_dvd_open(const char*) { return mountable; }
void aurora_dvd_close() {}
bool load_stage_graphics(const fs::path&) { return true; }
unsigned SDL_GetTicks() { static unsigned now; return now += 200; }
void pc_controller_preview_begin() {}
void pc_controller_preview_end(bool) {}
void SDL_setenv_unsafe(const char*, const char* path, int) { active_profile = fs::u8path(path); }
constexpr int SDL_MESSAGEBOX_ERROR = 1;
void SDL_ShowSimpleMessageBox(int, const char*, const char*, void*) { ++errors; }

using SDL_IOStream = std::FILE;
auto SDL_IOFromFile = &std::fopen;
int SDL_GetIOSize(SDL_IOStream* file) {
    std::fseek(file, 0, SEEK_END);
    int size = std::ftell(file);
    std::rewind(file);
    return size;
}
auto SDL_CloseIO = &std::fclose;
size_t SDL_ReadIO(SDL_IOStream* file, void* out, size_t size) { return std::fread(out, 1, size, file); }
const char* SDL_getenv(const char*) { return nullptr; }
void pc_log_line(const char*, ...) {}
// TEST_RECORD
unsigned char grCustomTestLaunchConfig[20];
// RECORD_IO

struct Home {
    Studio studio;
    fs::path config_path, checked_dir;
    bool supported = true, checking_install = false, navigation_armed = false;
    unsigned next_preview_check = 0;
    int result = -2;
    void* window = nullptr;
    Document view, *document = &view;
    void status(const char*, bool) {}
    void focus_after_work(const char*) {}
    // NATIVE_ACTIONS
};
int main(int argc, char** argv) {
    assert(argc == 2);
    const fs::path primary = argv[1], scratch = primary / ".stage-test-123", user = scratch / "user",
        edited = scratch / "stage/stage-builder.nmsb";
    const auto install = [](const fs::path& path, char id_byte) {
        const std::string id(64, id_byte);
        const auto dir = path / "packs" / id;
        fs::create_directories(dir);
        std::ofstream(path / "active-pack.txt") << "packs/" << id;
        std::ofstream(dir / "game.iso") << "fixture " << id;
        std::ofstream(path / "installed-assets.json") << "{}";
        std::ofstream(stage_studio::share_file(path)) << "complete";
        return dir;
    };
    Home home;
    home.config_path = primary / "launcher.cfg";
    home.studio.request = primary / "launch.txt";
    home.checked_dir = stage_studio::active = install(primary, 'a');
    fs::create_directories(user);
    const auto installed = home.checked_dir / "stage-builder.nmsb";
    active_profile = primary;
    const auto test = [&](unsigned char stage, bool corrupt, std::string mode = "test\n") {
        std::ofstream(home.studio.request) << scratch.filename().string() << "\npacks/"
            << home.checked_dir.filename().string() << "\n" << catalog << "\ncustom/battlefield\n" << mode;
        const unsigned char data[20] = {'G','R','T','L', 1,1, 2,1, 0,0,0,stage};
        std::ofstream(scratch / "test.bin", std::ios::binary).write(
            reinterpret_cast<const char*>(data), corrupt ? 19 : 20);
        home.check_studio_preview();
        assert(!fs::exists(home.studio.request));
    };
    const auto failed_in_editor = [&] {
        assert(home.studio.visible && home.document->visible && home.result == -2);
        assert(preview_stage.empty() && active_profile == primary && stage_studio::active == home.checked_dir);
        assert(stage_studio::tables == installed);
        assert(grCustomTestLaunchConfig[11] == 0);
    };
    test(1, true); failed_in_editor();
    mountable = false; test(2, false); failed_in_editor();
    mountable = true; home.studio.can_suspend = false; test(3, false); failed_in_editor();
    home.studio.can_suspend = true;
    // An edited stage brings its own tables. Damaged ones never start a game.
    fs::create_directories(edited.parent_path());
    std::ofstream(edited) << "tables";
    stage_studio::tables_valid = false; test(3, false); failed_in_editor();
    stage_studio::tables_valid = true;
    for (unsigned char stage : {4, 5}) {
        test(stage, false);
        assert(home.result == 1 && !home.studio.visible && !home.document->visible);
        assert(grCustomTestLaunchConfig[11] == stage && preview_stage == "custom/battlefield");
        assert(active_profile == user && stage_studio::active == home.checked_dir);
        assert(stage_studio::tables == edited);
        // The native mode boundary consumes the one-shot record and route.
        preview_stage.clear();
        home.resume_editor();
        assert(home.result == -2 && home.studio.visible && home.document->visible);
        assert(active_profile == primary && stage_studio::tables == installed);
    }
    // A stage already in the pack needs nothing over the installed disc.
    fs::remove_all(edited.parent_path());
    for (const auto mode : {"edit", "play"}) {
        test(9, false, std::string(mode) + "\n");
        assert(requested_stage == 9 && library_stage_index == 0);
        assert(library_play_first == (std::string(mode) == "play"));
        assert(grCustomTestLaunchConfig[11] == 5); // Never set the read-only preview flag.
        assert(home.result == 1 && active_profile == user && library_scratch == scratch);
        assert(stage_studio::tables == installed);
        preview_stage.clear();
        home.resume_editor();
        assert(home.studio.visible && active_profile == primary && library_scratch.empty());
        assert(stage_studio::read_line(scratch / "returned.txt") == "ok");
        fs::remove(scratch / "returned.txt");
    }
    assert(home.studio.resumes == 4);
    test(10, false, "edit\ninvalid\n");
    assert(errors == 5 && home.result == -2 && requested_stage == 9);
    assert(stage_studio::read_line(scratch / "returned.txt") == "error");
}
