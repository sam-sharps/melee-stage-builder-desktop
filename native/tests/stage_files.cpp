// The files beside a stage's tables are read by the game in place of the disc's.
#include "stage_files.h"

#include <aurora/dvd.h>
#include <cassert>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <map>
#include <string>

namespace fs = std::filesystem;
AuroraOverlayCallbacks io;
std::map<std::string, AuroraOverlayFile> disc;
unsigned updates = 0;
extern "C" void aurora_dvd_overlay_callbacks(const AuroraOverlayCallbacks* callbacks) { io = *callbacks; }
extern "C" void aurora_dvd_overlay_files(const AuroraOverlayFile* files, size_t count, AuroraOverlayResult*) {
    disc.clear();
    for (size_t i = 0; i < count; ++i) disc[files[i].fileName] = files[i];
    ++updates;
}
int main(int argc, char** argv) {
    assert(argc == 2);
    const fs::path root = argv[1], stage = root / "stage", pack = root / "pack";
    fs::create_directories(stage / "files");
    fs::create_directories(pack);
    const auto use = [](const fs::path& dir) { return pc_stage_files_use((dir / "stage-builder.nmsb").string().c_str()); };
    assert(use(pack) && updates == 0);
    std::ofstream(stage / "files/GrCp00.dat", std::ios::binary) << "edited stage";
    assert(use(stage) && disc.size() == 1);
    const auto& file = disc.at("/GrCp00.dat");
    assert(file.size == 12);
    void* handle = io.open(file.userData);
    uint8_t out[16] = {};
    assert(io.read(handle, out, 6) == 6 && !std::memcmp(out, "edited", 6));
    assert(io.seek(handle, 1, SEEK_CUR) == 7 && io.read(handle, out, sizeof out) == 5 && !std::memcmp(out, "stage", 5));
    assert(io.read(handle, out, 1) == 0 && io.seek(handle, 13, SEEK_SET) == -1);
    assert(io.seek(handle, 0, SEEK_SET) == 0 && io.read(handle, out, 1) == 1 && out[0] == 'e');
    // An installed pack has nothing beside its tables, so the disc is itself again.
    assert(use(pack) && disc.empty() && updates == 2);
    // A read that was already under way still finishes.
    assert(io.read(handle, out, sizeof out) == 11 && !std::memcmp(out, "dited stage", 11));
    io.close(handle);
    // A damaged file never reaches the game.
    std::ofstream(stage / "files/empty.dat");
    assert(!use(stage) && disc.empty() && updates == 2);
}
