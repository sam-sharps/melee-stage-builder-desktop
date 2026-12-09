// A missing selector tile is rendered by one offline process with its own save.
// The foreground game only publishes the resulting bitmap. It does not enter
// another match, move either player's camera, or send files to the other peer.
#include "stage_photo_jobs.h"
#include "stage_photo_graphics.hpp"
#include <SDL3/SDL.h>
#include <algorithm>
#include <array>
#include <charconv>
#include <cstdio>
#include <deque>
#include <filesystem>
#include <string>
#include <string_view>
#include <unordered_set>

extern "C" bool grCustomEditNativeExport(uint8_t*, uint32_t, uint32_t*);
extern "C" bool pc_net_active(void);
extern "C" bool pc_net_resim(void);
namespace {
namespace fs = std::filesystem;
struct Job {
    uint32_t stage;
    uint16_t index;
    uint32_t edits;
    std::string destination;
    unsigned attempts = 0;
};

std::string game, disc, data, cache;
std::deque<Job> queue;
std::unordered_set<std::string> attempted, failed;
SDL_Process* child;
fs::path scratch, player_profile;
Job running{};
uint64_t last_picker, started, next_poll;

std::string utf8(const fs::path& path) {
    auto bytes = path.u8string();
    return {bytes.begin(), bytes.end()};
}
void retry_or_remember_failure(uint64_t now) {
    if (running.attempts++ == 0) {
        queue.push_back(running);
        next_poll = now + 1000;
    } else {
        failed.emplace(running.destination);
        SDL_Log("Could not generate stage photo for %08x; it can retry on the next visit", running.stage);
    }
}
void cleanup() {
    if (child) SDL_DestroyProcess(child);
    child = nullptr;
    if (!scratch.empty()) {
        std::error_code ec;
        fs::remove_all(scratch, ec);
        scratch.clear();
    }
}

bool launch(const Job& job) {
    std::error_code ec;
    const auto pictures = fs::u8path(job.destination).parent_path();
    fs::create_directories(pictures, ec);
    if (ec) return false;
    auto folder = pictures / (".render-" + std::to_string(SDL_GetTicksNS()));
    if (!fs::create_directory(folder, ec)) return false;
    scratch = std::move(folder);
    if (!stage_photo::copy_graphics_inputs(player_profile, scratch, SDL_getenv("MELEE_STAGE_BUILDER_ISO")))
        return false;
    if (job.edits) {
        // This API snapshots the active host/guest/local image, including edits
        // that a guest keeps in memory only. The parent never writes that image.
        std::array<uint8_t, 65536> save;
        uint32_t size = 0;
        if (!grCustomEditNativeExport(save.data(), save.size(), &size) || size != save.size() ||
            !SDL_SaveFile(utf8(scratch / "stage-builder-local.bin").c_str(), save.data(), size)) return false;
    }
    const std::array<uint8_t, 20> request = {'G','R','T','L',1,1,2,0,
        uint8_t(job.stage>>24), uint8_t(job.stage>>16), uint8_t(job.stage>>8), uint8_t(job.stage),
        uint8_t(job.index>>8), uint8_t(job.index)};
    const auto config = utf8(scratch / "test.bin");
    if (!SDL_SaveFile(config.c_str(), request.data(), request.size())) return false;

    auto* env = SDL_CreateEnvironment(true);
    if (!env) return false;
    char** entries = SDL_GetEnvironmentVariables(env);
    if (!entries) { SDL_DestroyEnvironment(env); return false; }
    for (char** entry = entries; *entry; ++entry) {
        const std::string value(*entry);
        if (value.rfind("MELEE_", 0) == 0)
            SDL_UnsetEnvironmentVariable(env, value.substr(0, value.find('=')).c_str());
    }
    SDL_free(entries);
    auto set = [&](const char* key, const std::string& value) {
        return SDL_SetEnvironmentVariable(env, key, value.c_str(), true);
    };
    char digest[9];
    std::snprintf(digest, sizeof digest, "%08x", job.edits);
    const bool configured = set("MELEE_USER_DIR", utf8(scratch)) && set("MELEE_CACHE_DIR", cache) &&
        set("MELEE_GC_ADAPTER", "0") && set("MELEE_UPNP_DISABLE", "1") &&
        set("MELEE_STAGE_BUILDER_DATA", data) && set("MELEE_STAGE_TEST_CONFIG", config) &&
        set("MELEE_STAGE_PHOTO_OUTPUT", utf8(scratch / "photo.bmp")) &&
        set("MELEE_STAGE_PHOTO_EDIT_DIGEST", digest);
    if (configured) {
        const char* argv[] = {game.c_str(), "--no-card", disc.c_str(), nullptr};
        const auto props = SDL_CreateProperties();
        SDL_SetPointerProperty(props, SDL_PROP_PROCESS_CREATE_ARGS_POINTER, (void*)argv);
        SDL_SetPointerProperty(props, SDL_PROP_PROCESS_CREATE_ENVIRONMENT_POINTER, env);
        SDL_SetNumberProperty(props, SDL_PROP_PROCESS_CREATE_STDOUT_NUMBER, SDL_PROCESS_STDIO_NULL);
        SDL_SetNumberProperty(props, SDL_PROP_PROCESS_CREATE_STDERR_NUMBER, SDL_PROCESS_STDIO_NULL);
        child = SDL_CreateProcessWithProperties(props);
        SDL_DestroyProperties(props);
    }
    SDL_DestroyEnvironment(env);
    return child != nullptr;
}
}
extern "C" void pc_photo_jobs_configure(const char* exe, const char* iso, const char* config,
                                        const char* gpu_cache, const char* profile) {
    if (SDL_getenv("MELEE_STAGE_TEST_CONFIG") || SDL_getenv("MELEE_STAGE_PHOTO_OUTPUT")) return;
    game = exe;
    disc = iso;
    data = config;
    cache = gpu_cache;
    player_profile = fs::u8path(profile);
}
extern "C" bool pc_photo_job_replays_save(void) {
    const char* digest = SDL_getenv("MELEE_STAGE_PHOTO_EDIT_DIGEST");
    return digest && std::string_view(digest) != "00000000" && SDL_getenv("MELEE_STAGE_PHOTO_OUTPUT");
}
extern "C" bool pc_photo_job_matches_edits(uint32_t actual) {
    const char* value = SDL_getenv("MELEE_STAGE_PHOTO_EDIT_DIGEST");
    if (!value) return true;
    std::string_view text(value);
    uint32_t expected;
    const auto [end, error] = std::from_chars(text.data(), text.data()+text.size(), expected, 16);
    return text.size() == 8 && error == std::errc{} && end == text.data()+text.size() && expected == actual;
}
extern "C" void pc_photo_jobs_picker_drawn() {
    if (game.empty()) return;
    const auto now = SDL_GetTicks();
    if (now - last_picker >= 1500 && !failed.empty()) {
        for (const auto& path : failed) attempted.erase(path);
        failed.clear();
    }
    last_picker = now;
}
extern "C" void pc_photo_jobs_enqueue(uint32_t stage, uint16_t index, uint32_t edits, const char* destination) {
    if (game.empty() || data.empty() || pc_net_resim() || queue.size() >= 80 ||
        attempted.contains(destination)) return;
    attempted.emplace(destination);
    queue.push_back({stage, index, edits, destination});
}
extern "C" bool pc_photo_jobs_poll() {
    if (game.empty() || pc_net_resim()) return false;
    if (pc_net_active()) {
        if (child) {
            queue.push_front(running);
            pc_photo_jobs_close();
        }
        last_picker = 0;
        return false;
    }
    auto now = SDL_GetTicks();
    if (now < next_poll) return false;
    next_poll = now + 150;
    if (child) {
        int code = 0;
        if (!SDL_WaitProcess(child, false, &code)) {
            if (now - started < 180000 && now - last_picker < 1500) return false;
            SDL_KillProcess(child, true);
            SDL_WaitProcess(child, true, &code);
            if (now - last_picker >= 1500) {
                queue.push_front(running);
                cleanup();
                return false;
            }
        }
        std::error_code ec;
        bool ready = false;
        if (code == 0 && fs::is_regular_file(scratch / "photo.bmp", ec)) {
            const auto destination = fs::u8path(running.destination);
            if (!fs::is_regular_file(destination, ec)) fs::rename(scratch / "photo.bmp", destination, ec);
            ready = !ec;
        }
        if (!ready) retry_or_remember_failure(now);
        cleanup();
        return ready;
    }
    if (last_picker && now-last_picker < 500 && !queue.empty()) {
        running = queue.front();
        queue.pop_front();
        std::error_code ec;
        if (fs::is_regular_file(fs::u8path(running.destination),ec)) return true;
        started = now;
        if (!launch(running)) {
            retry_or_remember_failure(now);
            cleanup();
        }
    }
    return false;
}
extern "C" void pc_photo_jobs_close() {
    if (child) {
        SDL_KillProcess(child,true);
        SDL_WaitProcess(child,true,nullptr);
    }
    cleanup();
}

extern "C" void pc_photo_jobs_end_disc() {
    // A render subprocess can still have the preview ISO open after the
    // stage picker exits. Old queued photos also contain disc-specific slots.
    pc_photo_jobs_close();
    queue.clear();
    attempted.clear();
    failed.clear();
    last_picker = next_poll = 0;
}
