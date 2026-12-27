// One stage needs only its own archive on top of the installed disc. See
// stage-editor/native_stage_files.py, which compiles them.
#include "stage_files.h"

#include <algorithm>
#include <aurora/dvd.h>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <memory>
#include <string>
#include <vector>

namespace {
namespace fs = std::filesystem;
struct File : std::enable_shared_from_this<File> {
    std::string name;
    std::vector<uint8_t> bytes;
};
// An open handle keeps its file after another stage has replaced the set.
struct Reader {
    std::shared_ptr<const File> file;
    int64_t position;
};
std::vector<std::shared_ptr<File>> files;

void* open_file(void* file) { return new Reader{static_cast<File*>(file)->shared_from_this(), 0}; }
void close_file(void* handle) { delete static_cast<Reader*>(handle); }
int64_t read_file(void* handle, uint8_t* out, size_t length) {
    auto& reader = *static_cast<Reader*>(handle);
    const auto& bytes = reader.file->bytes;
    const auto count = std::min(length, bytes.size() - static_cast<size_t>(reader.position));
    std::memcpy(out, bytes.data() + reader.position, count);
    reader.position += static_cast<int64_t>(count);
    return static_cast<int64_t>(count);
}
int64_t seek_file(void* handle, int64_t offset, int32_t whence) {
    auto& reader = *static_cast<Reader*>(handle);
    const auto size = static_cast<int64_t>(reader.file->bytes.size());
    const auto target = offset + (whence == SEEK_CUR ? reader.position : whence == SEEK_END ? size : 0);
    if (target < 0 || target > size) return -1;
    return reader.position = target;
}
}  // namespace

extern "C" bool pc_stage_files_use(const char* tables_path) {
    std::vector<std::shared_ptr<File>> next;
    std::error_code ec;
    const auto folder = fs::u8path(tables_path).parent_path() / "files";
    if (fs::is_directory(folder, ec)) {
        for (fs::directory_iterator it(folder, ec), end; !ec && it != end; it.increment(ec)) {
            std::ifstream stream(it->path(), std::ios::binary);
            auto file = std::make_shared<File>();
            file->name = "/" + it->path().filename().string();
            file->bytes.assign(std::istreambuf_iterator<char>(stream), {});
            if (stream.bad() || file->bytes.empty()) return false;
            next.push_back(std::move(file));
        }
        if (ec) return false;
    }
    if (next.empty() && files.empty()) return true;
    static const AuroraOverlayCallbacks callbacks = {open_file, close_file, read_file, seek_file};
    aurora_dvd_overlay_callbacks(&callbacks);
    // Aurora keeps pointers into the previous set until it has the new one.
    std::vector<AuroraOverlayFile> entries;
    for (const auto& file : next) entries.push_back({file->name.c_str(), file.get(), file->bytes.size()});
    aurora_dvd_overlay_files(entries.data(), entries.size(), nullptr);
    files.swap(next);
    return true;
}
