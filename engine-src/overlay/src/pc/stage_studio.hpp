// Native Home integration. Called only on the launcher thread, before gameplay.
#pragma once
#include "stage_builder_config.h"
#include "native_chrome.h"
#include "setup_progress.hpp"
#include <SDL3/SDL.h>
#include <charconv>
#include <filesystem>
#include <fstream>
#include <optional>
#include <string>
#include <vector>

namespace stage_studio {
namespace fs = std::filesystem;
inline std::string utf8(const fs::path& p) {
    auto bytes = p.u8string();
    return {reinterpret_cast<const char*>(bytes.data()), bytes.size()};
}
inline std::string read_line(const fs::path& p) {
    std::ifstream in(p, std::ios::binary);
    std::string value;
    for (char c; value.size() < 1024 && in.get(c) && c != '\n';) value += c;
    if (!value.empty() && value.back() == '\r') value.pop_back();
    return value;
}
inline std::string read_setup_report(const fs::path& path) {
#ifdef _WIN32
    // Studio publishes snapshots with os.replace(). Standard Windows streams
    // can deny replacement for the lifetime of a read, including the final one.
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return {};
    LARGE_INTEGER size{};
    std::string payload;
    if (GetFileSizeEx(file, &size) && size.QuadPart > 0 && size.QuadPart <= 65536) {
        payload.resize(static_cast<size_t>(size.QuadPart));
        DWORD actual = 0;
        if (!ReadFile(file, payload.data(), static_cast<DWORD>(payload.size()), &actual, nullptr) ||
            actual != payload.size()) payload.clear();
    }
    CloseHandle(file);
#else
    std::ifstream file(path, std::ios::binary | std::ios::ate);
    std::string payload;
    const auto size = file.tellg();
    if (size > 0 && size <= 65536) {
        payload.resize(static_cast<size_t>(size));
        file.seekg(0);
        if (!file.read(payload.data(), size)) payload.clear();
    }
#endif
    return payload;
}
inline fs::path active_dir(const fs::path& profile) {
    std::error_code ec;
    if (!fs::is_regular_file(profile / "active-pack.txt", ec) || fs::is_symlink(profile / "active-pack.txt", ec)) return {};
    auto name = read_line(profile / "active-pack.txt");
    constexpr std::string_view prefix = "packs/";
    if (name.rfind(prefix, 0) != 0) return {};
    auto id = name.substr(prefix.size());
    if (id.size() != 64 || id.find_first_not_of("0123456789abcdef") != std::string::npos)
        return {};
    const auto dir = profile / "packs" / id;
    if (fs::is_symlink(profile / "packs", ec) || fs::is_symlink(dir, ec)) return {};
    return dir;
}
inline bool regular(const fs::path& p) {
    std::error_code ec;
    return !fs::is_symlink(p, ec) && fs::is_regular_file(p, ec);
}
// Publish the result after the engine releases the card. The library can then
// reconcile exactly this revision, even if its web view has been recreated.
inline bool finish_session(const fs::path& scratch, bool failed) {
    std::error_code ec;
    if (fs::is_symlink(scratch, ec) || !fs::is_directory(scratch, ec)) return false;
    const auto pending = scratch / "returned.tmp";
    if (fs::is_symlink(pending, ec) || fs::exists(pending, ec)) return false;
    std::ofstream stream(pending, std::ios::binary);
    stream << (failed ? "error" : "ok");
    stream.close();
    if (!stream) return false;
    fs::rename(pending, scratch / "returned.txt", ec);
    return !ec;
}
inline fs::path share_file(const fs::path& profile) { return profile / "Stage Builder Assets.msbpack"; }
inline bool has_install(const fs::path& profile) { return regular(profile / "installed-assets.json"); }
inline bool is_asset_pack(const fs::path& path) {
    auto suffix = utf8(path.extension());
    return SDL_strcasecmp(suffix.c_str(), ".msbpack") == 0;
}
inline fs::path active, tables;
inline bool use_pack(const fs::path& dir, const std::string& catalog_id, std::string& disc) {
    if (dir.empty() || !regular(dir / "game.iso") || !regular(dir / "stage-builder.nmsb")) return false;
    if (!pc_builder_config_load(utf8(dir / "stage-builder.nmsb").c_str())) return false;
    pc_builder_bind_asset_pack(catalog_id.c_str(), utf8(dir.filename()).c_str());
    active = dir;
    tables = dir / "stage-builder.nmsb";
    disc = utf8(dir / "game.iso");
    return true;
}
// A stage from the library runs on the installed disc. An edited one brings its
// own tables and archive; an unedited one is already in the pack.
inline bool use_stage(const fs::path& scratch) {
    std::error_code ec;
    const auto dir = scratch / "stage";
    if (!fs::exists(fs::symlink_status(dir, ec))) return true;
    if (fs::is_symlink(dir, ec) || !regular(dir / "stage-builder.nmsb") ||
        !pc_builder_config_load(utf8(dir / "stage-builder.nmsb").c_str())) return false;
    tables = dir / "stage-builder.nmsb";
    return true;
}
inline fs::path resources() {
    if (const char* override_path = SDL_getenv("MELEE_STUDIO_DIR")) return fs::u8path(override_path);
    const char* base = SDL_GetBasePath();
    return fs::u8path(base ? base : ".") / "resources/studio";
}
inline fs::path interpreter() {
#ifdef _WIN32
    return resources() / "python/pythonw.exe";
#else
    return resources() / "python/bin/python3";
#endif
}
inline bool available() { return regular(resources() / "studio.py") && fs::exists(interpreter()); }
inline SDL_Process* launch(const std::vector<std::string>& args, bool pipes = false) {
    std::vector<const char*> pointers;
    for (const auto& arg : args) pointers.push_back(arg.c_str());
    pointers.push_back(nullptr);
    return SDL_CreateProcess(pointers.data(), pipes);
}

inline bool reveal_share_file(const fs::path& profile) {
    const auto file = share_file(profile);
    if (!regular(file)) return false;
#if defined(_WIN32)
    auto initialized = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    if (FAILED(initialized) && initialized != RPC_E_CHANGED_MODE) return false;
    PIDLIST_ABSOLUTE item = nullptr;
    auto result = SHParseDisplayName(file.c_str(), nullptr, &item, 0, nullptr);
    if (SUCCEEDED(result)) {
        result = SHOpenFolderAndSelectItems(item, 0, nullptr, 0);
        CoTaskMemFree(item);
    }
    if (SUCCEEDED(initialized)) CoUninitialize();
    return SUCCEEDED(result);
#elif defined(__APPLE__)
    auto* child = launch({"/usr/bin/open", "-R", utf8(file)});
    if (!child) return false;
    SDL_DestroyProcess(child);
    return true;
#else
    auto* child = launch({"xdg-open", utf8(file.parent_path())});
    if (!child) return false;
    SDL_DestroyProcess(child);
    return true;
#endif
}

class Session {
    fs::path profile, port, report;
    SDL_Process* server = nullptr;
    SDL_Window* window;
    bool library_open = false, library_suspended = false;
    fs::path preview_inbox;
    Uint64 library_requested = 0;
#ifdef _WIN32
    HWND viewport = nullptr;
    SDL_Process* browser = nullptr;
#endif
    SDL_Process* job = nullptr;
    SDL_Process* verifier = nullptr;
    bool awaiting_verification = false;
    SDL_Process* previous_setup = nullptr;
    bool open_when_ready = false;
    std::string fragment;
    bool preparing = false;
    Uint64 next_progress = 0;
    SetupProgress progress;
    std::string last_report;
    bool update_progress(int exit_code = -1) {
        auto payload = read_setup_report(report);
        if (exit_code < 0 && (payload.empty() || payload == last_report)) return false;
        progress = parse_setup_progress(payload, exit_code);
        last_report = std::move(payload);
        return true;
    }
    std::string start_failure(const std::string& reason) {
        progress = {};
        progress.phase = "Setup could not start";
        progress.state = SetupState::Error;
        progress.issues.push_back(reason);
        return progress.phase;
    }

    std::string own_id() const {
#ifdef _WIN32
        return std::to_string(GetCurrentProcessId());
#else
        return std::to_string(getpid());
#endif
    }
    std::vector<std::string> command(const char* action) const {
        return {utf8(interpreter()), "-I", "-B", utf8(resources() / "studio.py"), action,
                "--profile", utf8(profile), "--parent", own_id()};
    }
    bool send_verification(SDL_IOStream* input) {
        if (!input) return false;
#ifdef _WIN32
        // SDL buffers short writes on Windows. The process pipe is nonblocking;
        // write the single request directly so the GUI never waits on a pipe flush.
        auto handle = SDL_GetPointerProperty(SDL_GetIOProperties(input), SDL_PROP_IOSTREAM_WINDOWS_HANDLE_POINTER, nullptr);
        DWORD sent = 0;
        return handle && WriteFile(handle, "V", 1, &sent, nullptr) && sent == 1;
#else
        return SDL_WriteIO(input, "V", 1) == 1;
#endif
    }
    // A pending server has no port yet. Once the port exists, a surface error
    // is reported once and Home remains usable.
    bool try_open_library(std::string& message) {
        const auto value = read_line(port);
        unsigned number = 0;
        const auto [end, err] = std::from_chars(value.data(), value.data() + value.size(), number);
        if (err != std::errc{} || end != value.data()+value.size() || number < 1 || number > 65535) return false;
        open_when_ready = false;
        const std::string origin = "http://127.0.0.1:" + value + "/";
#if defined(_WIN32) || (defined(__APPLE__) && !TARGET_OS_IPHONE)
        const auto view = std::to_string(SDL_GetTicksNS());
        auto inbox = profile / ("studio-view-" + own_id() + "-" + view);
        std::error_code ec;
        if (!fs::create_directory(inbox, ec)) {
            message = "Could not open the stage library. Check the Stage Builder profile folder.";
            return true;
        }
        preview_inbox = std::move(inbox);
        const auto url = origin + "?desktop=1&view=" + view + fragment;
#ifdef _WIN32
        const auto helper = resources() / "StageStudio.exe";
        const auto parent = static_cast<HWND>(SDL_GetPointerProperty(SDL_GetWindowProperties(window),
            SDL_PROP_WINDOW_WIN32_HWND_POINTER, nullptr));
        RECT bounds{};
        if (regular(helper) && parent && GetClientRect(parent, &bounds)) {
            viewport = CreateWindowExW(0, L"STATIC", L"Opening stage library…",
                WS_CHILD | WS_VISIBLE | WS_CLIPCHILDREN | SS_CENTER | SS_CENTERIMAGE,
                0, 0, bounds.right, bounds.bottom, parent, nullptr, GetModuleHandleW(nullptr), nullptr);
            if (viewport) {
                SendMessageW(viewport, WM_SETFONT, reinterpret_cast<WPARAM>(GetStockObject(DEFAULT_GUI_FONT)), TRUE);
                browser = launch({utf8(helper), url, std::to_string(reinterpret_cast<uintptr_t>(viewport)), own_id()});
            }
        }
        library_open = browser != nullptr;
#else
        library_open = pc_native_studio_show(window, url.c_str());
#endif
        if (!library_open) {
            close_library();
            message = "Could not open the stage library. Check the Stage Builder installation.";
        }
#else
        if (!SDL_OpenURL((origin + fragment).c_str())) message = "Could not open the stage library.";
#endif
        return true;
    }
public:
    explicit Session(const fs::path& p, SDL_Window* w) : profile(p), port(p / ("studio-port-" + own_id() + ".txt")),
        report(p / ("studio-action-" + own_id() + ".txt")), window(w) {}
    ~Session() {
        close_library();
        if (verifier) SDL_DestroyProcess(verifier); // Closing stdin releases the idle verifier.
        if (server) SDL_DestroyProcess(server); // Helper watches the lifetime of the native app.
        if (job) SDL_DestroyProcess(job);       // Let an atomic installation finish if Home closes.
        if (previous_setup) SDL_DestroyProcess(previous_setup);
    }
    fs::path test_request() const { return preview_inbox / "launch.txt"; }
    bool browsing() const { return embedded() || open_when_ready; }
    bool embedded() const { return library_open && !library_suspended; }

    void send_action(PcStudioAction action) {
        if (!embedded()) return;
#ifdef _WIN32
        if (action != PC_STUDIO_RESUMED && GetForegroundWindow() != GetParent(viewport)) return;
        if (HWND child = GetWindow(viewport, GW_CHILD))
            PostMessageW(child, WM_APP + 84, action, 0);
#elif defined(__APPLE__) && !TARGET_OS_IPHONE
        pc_native_studio_action(action);
#endif
    }

    // Preserve the open folder, selection and scroll position under the game.
    bool set_library_suspended(bool suspended) {
        if (!library_open) return false;
        if (library_suspended == suspended) return true;
#ifdef _WIN32
        if (!IsWindow(viewport)) return false;
        HWND parent = GetParent(viewport);
        ShowWindow(viewport, suspended ? SW_HIDE : SW_SHOWNA);
        if (suspended && GetForegroundWindow() == parent) SetFocus(parent);
        // The WebView lives on the companion's UI thread. It owns keyboard focus there.
        if (HWND child = GetWindow(viewport, GW_CHILD))
            PostMessageW(child, WM_APP + 83, 0, 0);
#elif defined(__APPLE__) && !TARGET_OS_IPHONE
        if (!pc_native_studio_set_suspended(window, suspended)) return false;
#else
        return false;
#endif
        library_suspended = suspended;
        return true;
    }
    bool suspend_library() { return set_library_suspended(true); }
    bool resume_library() {
        resize_library();
        return set_library_suspended(false);
    }
    void resize_library() {
#ifdef _WIN32
        if (!viewport) return;
        RECT client{};
        if (GetClientRect(GetParent(viewport), &client))
            SetWindowPos(viewport, HWND_TOP, 0, 0, client.right, client.bottom, SWP_NOACTIVATE);
#endif
    }
    void close_library() {
        open_when_ready = false;
        if (!preview_inbox.empty()) {
            std::error_code ec;
            fs::remove_all(preview_inbox, ec);
            preview_inbox.clear();
        }
#if defined(_WIN32)
        if (viewport) {
            const HWND parent = GetParent(viewport);
            DestroyWindow(viewport);
            viewport = nullptr;
            if (parent && GetForegroundWindow() == parent) SetFocus(parent);
        }
        if (browser) {
            SDL_DestroyProcess(browser);
            browser = nullptr;
        }
#elif defined(__APPLE__) && !TARGET_OS_IPHONE
        if (library_open) pc_native_studio_hide(window);
#endif
        library_open = library_suspended = false;
    }
    void migrate_setup_receipt() {
        if (!previous_setup && regular(profile / "asset-download-report.json") && available())
            previous_setup = launch(command("previous-setup"));
    }
    bool restore_setup_issues() {
        auto prior = parse_setup_progress(read_setup_report(profile / "studio-last-setup.txt"));
        if (prior.state != SetupState::Error) return false;
        progress = std::move(prior);
        return true;
    }
    std::string verified_catalog(const fs::path& dir) const {
        if (dir.empty()) return {};
        std::istringstream input(read_setup_report(profile / ("studio-verified-" + own_id() + ".txt")));
        std::string selected, catalog;
        if (!std::getline(input, selected) || !std::getline(input, catalog)) return {};
        if (!selected.empty() && selected.back() == '\r') selected.pop_back();
        if (!catalog.empty() && catalog.back() == '\r') catalog.pop_back();
        if (selected != "packs/" + utf8(dir.filename()) || catalog.size() != 64 ||
            catalog.find_first_not_of("0123456789abcdef") != std::string::npos) return {};
        return catalog;
    }
    bool working() const { return job != nullptr || awaiting_verification; }
    const SetupProgress& setup_progress() const { return progress; }
    void warm_library() {
        if (server || !available()) return;
        std::error_code ec;
        fs::remove(port, ec);
        auto args = command("serve");
#if defined(_WIN32) || (defined(__APPLE__) && !TARGET_OS_IPHONE)
        args.emplace_back("--embedded");
#endif
        server = launch(args);
    }
    std::string library(const std::string& stage = {}) {
        fragment = stage.empty() ? "#/library" : "#/edit/" + stage;
        if (!available()) return "Install the Studio companion from the matching Stage Builder package.";
        if (browsing()) return {};
        warm_library();
        if (!server) return std::string("Could not open the stage library: ") + SDL_GetError();
        library_requested = SDL_GetTicks();
        open_when_ready = true;
        return "Opening stage library…";
    }
    std::string run(const char* action, const std::string& input = {}, const std::string& iso = {}) {
        if (working()) return progress.phase;
        if (!available()) return start_failure("Install the Studio companion from the matching Stage Builder package.");
        std::error_code ec;
        fs::remove(report, ec);
        const std::string_view operation(action);
        const bool folder = operation == "import-assets", pack = operation == "open-pack";
        auto args = command(folder || pack ? "assets" : action);
        if (!input.empty()) {
            args.push_back(folder ? "--input-dir" : pack ? "--pack" : "--iso");
            args.push_back(input);
        }
        if (!iso.empty()) {
            args.push_back("--iso");
            args.push_back(iso);
        }
        preparing = operation == "verify-assets";
        next_progress = 0;
        last_report.clear();
        progress = {};
        progress.phase = preparing ? "Verifying installed assets…" : "Looking for your Melee ISO…";
        if (preparing) {
            if (!verifier) verifier = launch(command("verify-session"), true);
            auto* input = verifier ? SDL_GetProcessInput(verifier) : nullptr;
            if (send_verification(input)) {
                awaiting_verification = true;
                return progress.phase;
            }
            if (verifier) SDL_DestroyProcess(verifier);
            verifier = nullptr;
        }
        job = launch(args);
        if (!job) return start_failure(std::string("Could not start Studio: ") + SDL_GetError());
        return progress.phase;
    }
    std::string poll(bool& prepared, bool& choose_iso, bool& setup_changed) {
        int code;
#if defined(_WIN32)
        if (browser && SDL_WaitProcess(browser, false, &code)) {
            close_library();
            return code == 0 ? "" : "The stage library could not open. Check that Microsoft Edge WebView2 Runtime is installed.";
        }
#elif defined(__APPLE__) && !TARGET_OS_IPHONE
        if (embedded() && !pc_native_studio_visible(window)) close_library();
#endif
        if (previous_setup && SDL_WaitProcess(previous_setup, false, &code)) {
            SDL_DestroyProcess(previous_setup); previous_setup = nullptr;
            if (code == 0 && progress.phase.empty() && restore_setup_issues()) {
                setup_changed = true;
                return progress.phase;
            }
        }
        if (awaiting_verification) {
            char answer = 0;
            auto* output = SDL_GetProcessOutput(verifier);
            if (output && SDL_ReadIO(output, &answer, 1) == 1 && (answer == '1' || answer == '0')) {
                awaiting_verification = false;
                prepared = answer == '1';
                setup_changed = true;
                update_progress(prepared ? 0 : 1);
                return progress.phase;
            }
            if (!output || SDL_WaitProcess(verifier, false, &code)) {
                SDL_DestroyProcess(verifier);
                verifier = nullptr;
                awaiting_verification = false;
                job = launch(command("verify-assets"));
                if (!job) { setup_changed = true; return start_failure("Could not check your installed files."); }
            }
        }
        if (job && SDL_WaitProcess(job, false, &code)) {
            SDL_DestroyProcess(job); job = nullptr;
            prepared = code == 0;
            choose_iso = !preparing && code == 2;
            // SDL reports a signal or Windows exception as a negative exit code.
            update_progress(code < 0 ? 1 : code);
            setup_changed = true;
            return progress.phase;
        }
        if (working() && SDL_GetTicks() >= next_progress) {
            next_progress = SDL_GetTicks() + 200;
            if (update_progress()) {
                setup_changed = true;
                return progress.phase;
            }
        }
        if (server && SDL_WaitProcess(server, false, &code)) {
            SDL_DestroyProcess(server); server = nullptr;
            if (!browsing()) return {};
            close_library();
            return "The library closed. Reopen it from Home or check studio-server.log in your profile.";
        }
        if (open_when_ready) {
            std::string message;
            if (try_open_library(message)) return message;
            // A busy computer can take most of a minute right after an update. A library that quits is reported above.
            if (SDL_GetTicks() - library_requested > 120000) {
                close_library();
                return "The stage library could not start. Check studio-server.log in your profile.";
            }
        }
        return {};
    }
};
} // namespace stage_studio
