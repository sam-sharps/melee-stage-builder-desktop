// Stage photographs are local presentation data. Only fixed-size bitmaps are read.
#include "stage_photo.h"
#include "stage_photo_jobs.h"
#include <utility>
#include "paths.h"
#include <SDL3/SDL.h>
#include <aurora/gfx.h>
#include <algorithm>
#include <array>
extern "C" {
#include <melee/mn/mnstagepreview.h>
}
#include <atomic>
#include <cstddef>
#include <cstdio>
#include <filesystem>
#include <memory>
#include <string>
#include <vector>
extern "C" {
PcStagePhotoPose pc_stage_photo_pose{};
bool pcStagePhotoRendering=false;
bool pc_net_active(void);
extern bool pc_exit_requested;
uint32_t grCustomEditCardPhotoDigest(uint32_t);
}
namespace {
namespace fs = std::filesystem;
constexpr unsigned W = 256, H = 224;
using Surface = std::unique_ptr<SDL_Surface, decltype(&SDL_DestroySurface)>;
std::atomic<int> completion{0};
bool requested, outstanding, manual, checked, waiting_save, from_editor;
int editor_result;
uint32_t stage, generation, revision, applied_id, applied_digest;
unsigned stable_frames, empty_retries;
uint64_t title_until;
SDL_WindowID title_window;
std::string previous_title, status_title;
struct Capture { fs::path path; bool manual; };
fs::path output;
fs::path directory() {
    if (const char* dir = SDL_getenv("MELEE_STAGE_PHOTO_DIR")) return fs::u8path(dir);
    char* pref = pc_get_pref_path();
    fs::path dir = pref ? fs::u8path(pref) / "stage-photos" : fs::path{};
    SDL_free(pref);
    return dir;
}
fs::path bundled() {
    if (const char* dir = SDL_getenv("MELEE_STUDIO_DIR")) return fs::u8path(dir) / "stage-photos";
    const char* dir = SDL_GetBasePath();
    return fs::u8path(dir ? dir : ".") / "resources/studio/stage-photos";
}
std::string filename(uint32_t id, const uint8_t* sha, uint32_t digest, bool user) {
    char key[88]{};
    std::snprintf(key, sizeof key, "%08x-", id);
    for (unsigned n=0; n<20; ++n) std::snprintf(key+9+n*2, 3, "%02x", sha[n]);
    std::snprintf(key+49, sizeof key-49, "-%08x.%s.bmp", digest, user ? "user" : "auto");
    return key;
}
std::string utf8(const fs::path& path) {
    auto name = path.u8string();
    return {name.begin(), name.end()};
}
fs::path find_photo(uint32_t id, uint32_t base, const uint8_t* sha, uint32_t digest) {
    auto dir=directory();
    const auto generated=filename(id, sha, digest, false);
    const auto source=filename(base, sha, 0, false);
    const fs::path choices[]={dir/filename(id,sha,digest,true), dir/generated,
        digest ? fs::path{} : dir/source, digest ? fs::path{} : bundled()/source};
    for (const auto& path : choices) {
        std::error_code ec;
        if (!path.empty() && fs::is_regular_file(path, ec)) return path;
    }
    return {};
}
void receive(const uint8_t* src, uint32_t w, uint32_t h, uint32_t stride, bool bgra, void* data) {
    std::unique_ptr<Capture> capture(static_cast<Capture*>(data));
    const auto& path = capture->path;
    bool ok=false;
    if (src && w && h) {
        Surface photo(SDL_CreateSurface(W, H, SDL_PIXELFORMAT_RGB24), SDL_DestroySurface);
        if (photo) {
            // Keep square game pixels. Area average the centered 8:7 camera crop.
            const unsigned cw=std::max(1u,std::min(w,h*W/H)), ch=std::max(1u,std::min(h,w*H/W));
            for (unsigned y=0; y<H; ++y) {
                auto* dst=static_cast<uint8_t*>(photo->pixels)+y*photo->pitch;
                unsigned y0=y*ch/H, y1=std::max(y0+1,(y+1)*ch/H);
                for (unsigned x=0; x<W; ++x) {
                    unsigned x0=x*cw/W, x1=std::max(x0+1,(x+1)*cw/W);
                    unsigned r=0,g=0,b=0;
                    for (unsigned sy=y0; sy<y1; ++sy) {
                        const uint8_t* p=src+((h-ch)/2+sy)*stride+((w-cw)/2+x0)*4;
                        for (unsigned sx=x0; sx<x1; ++sx,p+=4) {
                            r+=p[bgra?2:0]; g+=p[1]; b+=p[bgra?0:2];
                        }
                    }
                    unsigned area=(x1-x0)*(y1-y0);
                    *dst++=r/area; *dst++=g/area; *dst++=b/area;
                }
            }
            if (!capture->manual) {
                const auto* first = static_cast<const uint8_t*>(photo->pixels);
                bool varied = false;
                for (unsigned y=0; y<H && !varied; ++y) {
                    const auto* row=first+y*photo->pitch;
                    for (unsigned x=0; x<W && !varied; ++x)
                        varied=SDL_memcmp(first,row+x*3,3)!=0;
                }
                if (!varied) {
                    completion.store(-2);
                    return;
                }
            }
            std::error_code ec;
            fs::create_directories(path.parent_path(), ec);
            auto tmp=path;
            tmp += "." + std::to_string(SDL_GetTicksNS()) + ".tmp";
            ok=SDL_SaveBMP(photo.get(), utf8(tmp).c_str()) &&
                SDL_RenamePath(utf8(tmp).c_str(), utf8(path).c_str());
            if (!ok) fs::remove(tmp,ec);
        }
    }
    completion.store(ok?1:-1);
}
uint32_t le32(const uint8_t* p) {
    return p[0] | (uint32_t(p[1])<<8) | (uint32_t(p[2])<<16) | (uint32_t(p[3])<<24);
}
void feedback(const char* title) {
    if (auto* window=SDL_GetKeyboardFocus()) {
        if (!title_until || title_window!=SDL_GetWindowID(window))
            previous_title=SDL_GetWindowTitle(window);
        status_title=title;
        title_window=SDL_GetWindowID(window);
        title_until=SDL_GetTicks()+3000;
        SDL_SetWindowTitle(window,title);
    }
}
}
extern "C" void pc_stage_photo_request() {
    if (!pc_net_active()) requested=true;
}
extern "C" void pc_stage_photo_forget_camera() { pc_stage_photo_pose.available=false; }
extern "C" bool pc_stage_photo_take_save_request() {
    if (!requested || outstanding || pc_net_active()) return false;
    requested=false;
    waiting_save=true;
    return true;
}
extern "C" void pc_stage_photo_after_save(bool saved) {
    if (!waiting_save) return;
    waiting_save=false;
    requested=from_editor=saved;
    if (!saved) pc_stage_photo_forget_camera();
}
extern "C" bool pc_stage_photo_needs_scene(uint32_t gen) {
    return !pc_net_active() && !outstanding && !waiting_save && (requested || !checked || gen!=generation);
}
/* Studio atomically replaces a photo or removes the override. Detect those
 * changes while the same selector stays open, without a file query per tile. */
static uint32_t photoRevision() {
    static uint64_t next_check;
    static fs::file_time_type modified;
    const uint64_t now = SDL_GetTicks();
    if (now >= next_check) {
        next_check = now + 500;
        std::error_code error;
        const auto current = fs::last_write_time(directory(), error);
        if (modified != current) {
            modified = current;
            ++revision;
        }
    }
    return revision;
}
extern "C" void pc_stage_photo_applied_revision(uint32_t id, uint32_t digest) {
    applied_id=id;
    applied_digest=digest;
    checked=false;
    stable_frames=0;
}
extern "C" void pc_stage_photo_scene_reset() { applied_id=applied_digest=0; requested=waiting_save=from_editor=false; stage=0; checked=false; stable_frames=0; }
extern "C" int pc_stage_photo_take_editor_result() { return std::exchange(editor_result,0); }
extern "C" void pc_stage_photo_poll() {
    if (pc_photo_jobs_poll()) ++revision;
    if (title_until && SDL_GetTicks()>=title_until) {
        if (auto* window=SDL_GetWindowFromID(title_window);
            window && status_title==SDL_GetWindowTitle(window))
            SDL_SetWindowTitle(window,previous_title.c_str());
        title_until=0;
    }
    int result=completion.exchange(0);
    if (!result) return;
    outstanding=false;
    if (result==-2 && empty_retries<3) {
        ++empty_retries;
        checked=false;
        stable_frames=0;
        return;
    }
    if (result>0) ++revision;
    SDL_Log("Stage photo %s: %s", result>0?"saved":"failed", utf8(output).c_str());
    if (std::exchange(from_editor,false)) editor_result=result;
    else if (manual) feedback(result>0?"Stage photo saved — Melee Stage Builder":"Couldn’t save stage photo — Melee Stage Builder");
    if (SDL_getenv("MELEE_STAGE_PHOTO_OUTPUT")) pc_exit_requested=true;
}
extern "C" int pc_stage_photo_prepare(uint32_t id, uint32_t base, const uint8_t* sha,
                                    uint32_t gen, int editing) {
    if (!id || !sha || pc_net_active() || outstanding) return PC_PHOTO_NONE;
    if (stage!=id || gen!=generation) { stage=id; generation=gen; stable_frames=empty_retries=0; checked=false; }
    if (editing) {
        if (requested) feedback("Switch to Play to save your edits, then take a stage photo");
        requested=false;
        return PC_PHOTO_NONE;
    }
    if (checked && !requested) return PC_PHOTO_NONE;
    // Let opening animations settle before taking the default photo (FD's sky
    // starts black). A player-selected frame is captured immediately.
    if (++stable_frames<(empty_retries ? 90u : 180u) && !requested) return PC_PHOTO_NONE;
    if (aurora_wait_pipelines(0)>0 && stable_frames<240) return PC_PHOTO_NONE;
    manual=requested; requested=false;
    uint32_t digest=id==applied_id?applied_digest:grCustomEditCardPhotoDigest(id);
    const char* explicit_path=SDL_getenv("MELEE_STAGE_PHOTO_OUTPUT");
    checked=true;
    if (explicit_path && *explicit_path) {
        if (!pc_photo_job_matches_edits(digest)) {
            SDL_Log("Stage photo request changed before rendering");
            pc_exit_requested = true;
            return PC_PHOTO_NONE;
        }
        output=fs::u8path(explicit_path);
    }
    else {
        if (!manual && !find_photo(id,base,sha,digest).empty()) return PC_PHOTO_NONE;
        output=directory()/filename(id,sha,digest,manual);
    }
    return manual?PC_PHOTO_CURRENT:PC_PHOTO_FRAMED;
}
extern "C" void pc_stage_photo_read() {
    auto path=std::make_unique<Capture>(Capture{output,manual});
    outstanding=true;
    if (aurora_read_scene(receive,path.get())) path.release();
    else completion.store(-1);
}
extern "C" bool pc_stage_photo_load(uint32_t id,uint32_t base,const uint8_t* sha,uint32_t digest, uint16_t package_index,
                                    void* tiled,unsigned w,unsigned h) {
    auto path=find_photo(id,base,sha,digest);
    if (path.empty()) {
        if (pc_net_active() && !digest) path=find_photo(base,base,sha,0);
        if (path.empty() && !pc_net_active()) {
            const uint32_t target = digest ? id : base;
            pc_photo_jobs_enqueue(target, package_index, digest, utf8(directory() / filename(target,sha,digest,false)).c_str());
        }
        if (path.empty()) return false;
    }
    if (!w || !h || (w%4) || (h%4)) return false;
    // Validate the fixed bitmap header before handing dimensions to the decoder.
    SDL_IOStream* f=SDL_IOFromFile(utf8(path).c_str(),"rb");
    if (!f) return false;
    uint8_t header[30]{};
    const auto size=SDL_GetIOSize(f);
    const bool valid=size>=54 && size<=W*H*4+2048 && SDL_ReadIO(f,header,sizeof header)==sizeof header &&
        header[0]=='B' && header[1]=='M' && le32(header+18)==W &&
        (le32(header+22)==H || le32(header+22)==uint32_t(-int(H))) &&
        (header[28]==24 || header[28]==32);
    if (!valid || SDL_SeekIO(f,0,SDL_IO_SEEK_SET)!=0) { SDL_CloseIO(f); return false; }
    Surface loaded(SDL_LoadBMP_IO(f,true), SDL_DestroySurface);
    Surface src(loaded?SDL_ConvertSurface(loaded.get(),SDL_PIXELFORMAT_RGB24):nullptr,SDL_DestroySurface);
    if (!src) return false;
    auto* bytes=static_cast<uint8_t*>(tiled);
    for(unsigned y=0;y<h;++y) for(unsigned x=0;x<w;++x) {
        unsigned r=0,g=0,b=0,n=0;
        for(unsigned sy=y*H/h;sy<(y+1)*H/h;++sy) for(unsigned sx=x*W/w;sx<(x+1)*W/w;++sx) {
            auto* p=static_cast<uint8_t*>(src->pixels)+sy*src->pitch+3*sx;
            r+=p[0];g+=p[1];b+=p[2];++n;
        }
        unsigned value=((r/n>>3)<<11)|((g/n>>2)<<5)|(b/n>>3);
        unsigned at=2*((y/4*w/4+x/4)*16+(y%4)*4+x%4);
        bytes[at]=value>>8; bytes[at+1]=value;
    }
    return true;
}

namespace {
// Rendering can run a different number of times on each peer. Keep both
// pointers and pixels in the PC executable, outside the game snapshot regions.
struct SelectorPhoto {
    uint32_t stage{}, generation{}, revision{}, used{};
    uint16_t package{};
    bool ready{};
    alignas(32) uint16_t pixels[MN_STAGE_PREVIEW_WIDTH * MN_STAGE_PREVIEW_HEIGHT]{};
};
std::array<SelectorPhoto, 24> selectorPhotos;
uint32_t selectorClock;
}

extern "C" void* pc_stage_photo_scratch(size_t size) {
    static std::vector<std::max_align_t> memory;
    if (memory.size() * sizeof(std::max_align_t) < size)
        memory.resize(size / sizeof(std::max_align_t) + 1);
    return memory.data();
}

extern "C" void pc_stage_photo_cache_reset() {
    for (auto& entry : selectorPhotos) {
        entry.stage = 0;
        entry.used = 0;
    }
    selectorClock = 0;
}

extern "C" const uint16_t* pc_stage_photo_texture(uint16_t package, uint32_t stage,
                                                  uint32_t gen, PcStagePhotoLoader load) {
    if (!stage) return nullptr;
    const auto rev = photoRevision();
    auto* slot = &selectorPhotos.front();
    for (auto& entry : selectorPhotos) {
        if (entry.stage == stage && entry.package == package && entry.generation == gen) {
            entry.used = ++selectorClock;
            if (entry.revision == rev) return entry.ready ? entry.pixels : nullptr;
            slot = &entry;
            break;
        }
        if (entry.used < slot->used) slot = &entry;
    }
    slot->ready = load(package, stage, slot->pixels);
    slot->stage = stage;
    slot->package = package;
    slot->generation = gen;
    slot->revision = rev;
    slot->used = ++selectorClock;
    return slot->ready ? slot->pixels : nullptr;
}
