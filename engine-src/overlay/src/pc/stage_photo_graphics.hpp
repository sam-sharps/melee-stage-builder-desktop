#pragma once

#include <filesystem>
#include <fstream>

namespace stage_photo {
// The renderer validates the graphics cache and original disc exactly as the
// foreground game does. Keep all its preferences, writes and saves private.
inline bool copy_graphics_inputs(const std::filesystem::path& profile,
                                 const std::filesystem::path& scratch,
                                 const char* fallback_iso) {
    namespace fs = std::filesystem;
    std::error_code ec;
    const auto cache = profile / "retail-graphics-v1.bin";
    const bool copied_cache = fs::file_size(cache, ec) == 160168 &&
        fs::copy_file(cache, scratch / cache.filename(), ec);
    const auto locator = profile / "retail-iso.txt";
    const auto target = scratch / locator.filename();
    const auto size = fs::file_size(locator, ec);
    if (!ec && size > 0 && size <= 65536 && fs::copy_file(locator, target, ec)) return true;
    if (fallback_iso && *fallback_iso) {
        std::ofstream file(target, std::ios::binary | std::ios::trunc);
        file << fallback_iso << '\n';
        file.close();
        if (file) return true;
    }
    return copied_cache;
}
}
