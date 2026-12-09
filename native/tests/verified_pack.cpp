// Exercise the native async disc selection and final Play gate with real paths.
#include "setup_progress.hpp"
#include <cassert>
#include <charconv>
#include <filesystem>
#include <fstream>
#include <future>
namespace fs = std::filesystem;
namespace stage_studio {
fs::path active;
// ASSET_PATHS
struct Studio {
    SetupProgress state;
    const SetupProgress& setup_progress() const { return state; }
    bool working() const { return false; }
};
}
namespace launcher {
struct DiscInfo { bool supported; std::string message; };
DiscInfo inspect_disc_header(const std::string&) { return {true, "Readable Melee disc"}; }
}
static unsigned opened;
static bool aurora_dvd_open(const char*) { ++opened; return true; }
static void aurora_dvd_close() {}
static bool load_stage_graphics(const fs::path&) {return true;}
static void grCustomLiveEditorRequest(uint32_t, bool) {}
struct Home {
    stage_studio::Studio studio;
    fs::path config_path, checked_dir;
    struct { std::string disc; } prefs;
    bool checking_install = false;
    bool supported = false, open_live_editor = false, choose_live_stage = false;
    bool live_edit_toggle = false, live_edit_help = false, live_edit_fighter = false;
    int result = -2;
    std::string pending_path, selected_identity, last_status;
    std::future<launcher::DiscInfo> inspection;
    void status(const std::string& s, bool = false, bool = false, bool = true) { last_status = s; }
    void text(const char*, const std::string&) {}
    void save() {}
    void controls() {}
    std::string identity(const std::string& s) { return s; }
    // NATIVE_ACTIONS
};
int main(int argc, char** argv) {
    assert(argc == 2);
    fs::path profile = argv[1], retail = profile/"melee.iso";
    std::ofstream(retail) << "retail";
    const std::string id(64, 'a');
    fs::path dir = profile/"packs"/id;
    fs::create_directories(dir);
    std::ofstream(dir/"game.iso") << "patched copy";
    Home home;
    home.config_path = profile/"launcher.cfg";
    auto is_supported = [&](const fs::path& disc) {
        home.supported = false;
        home.inspect(disc.string());
        home.finish_inspection();
        return home.supported;
    };
    assert(!is_supported(retail) && !home.begin_game() && opened == 0);
    std::ofstream(profile/"active-pack.txt") << "packs/" << id << "\n";
    stage_studio::active = dir;
    assert(!is_supported(dir/"game.iso"));  // old active pack has no successful verification
    home.checked_dir = dir;
    assert(!is_supported(retail));
    home.checking_install = true;
    home.studio.state.phase = "Stage pack ready.";
    home.studio.state.state = stage_studio::SetupState::Ready;
    assert(is_supported(dir/"game.iso"));
    assert(!home.checking_install && home.last_status == "Stage pack ready.");
    assert(!home.begin_game() && opened == 0);  // no completion receipt
    std::ofstream(profile/"installed-assets.json") << "{}";
    assert(is_supported(dir/"game.iso") && !home.begin_game() && opened == 0); // no share file
    std::ofstream(stage_studio::share_file(profile)) << "fixture";
    assert(is_supported(dir/"game.iso") && home.begin_game() && opened == 1);
    std::ofstream(profile/"active-pack.txt") << "packs/" << std::string(64,'b') << "\n";
    assert(!home.begin_game() && opened == 1);
}
