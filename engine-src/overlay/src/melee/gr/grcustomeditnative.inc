/* Native editor-only CARD transport. The original bounded two-bank state
 * machine below is retained; completions occur synchronously at its explicit
 * pump boundary, independent of OS callback scheduling. Never opens Aurora or
 * Dolphin card files. */
#include <pc/paths.h>
#include <pc/net.h>
#include <SDL3/SDL_filesystem.h>
#include <SDL3/SDL_iostream.h>
#include <SDL3/SDL_stdinc.h>

static u8 grCustomEditNativeImage[GR_CUSTOM_EDIT_NATIVE_IMAGE_SIZE];
static u8 grCustomEditNativeScratch[GR_CUSTOM_EDIT_NATIVE_IMAGE_SIZE];
static GrCustomEditStore grCustomEditNativeValidation;
static u32 grCustomEditNativeSize;
static u32 grCustomEditNativeHash;
static bool grCustomEditNativeInitialized, grCustomEditNativeLoadError;
static bool grCustomEditNativeSession, grCustomEditNativeCreated;
/* The library writes the stages it offers online to a file of its own, so that
 * sharing them never touches the edits this player saved in the game. */
static bool grCustomEditNativeShared;

static void grCustomEditNativeRehash(void)
{
    u32 i, hash = 2166136261U;
    /* Presence and size are canonical; path/session mode are local only. */
    for (i = 0; i < 4; ++i) { hash ^= (grCustomEditNativeSize >> (24 - i * 8)) & 255; hash *= 16777619U; }
    for (i = 0; i < grCustomEditNativeSize; ++i) { hash ^= grCustomEditNativeImage[i]; hash *= 16777619U; }
    grCustomEditNativeHash = hash;
}

static bool grCustomEditNativePath(char* out, size_t capacity, bool temporary)
{
    char* pref;
    int count;
    if (pc_net_resim()) return false;
    pref = pc_get_pref_path();
    if (!pref) return false;
    count = SDL_snprintf(out, capacity, "%sstage-builder-%s.bin%s", pref,
        grCustomEditNativeSession ? "session" : grCustomEditNativeShared ? "shared" : "local", temporary ? ".pending" : "");
    SDL_free(pref);
    return count >= 0 && (size_t)count < capacity;
}

static bool grCustomEditNativeExists(bool* exists)
{
    char* pref; char** matches; int count = 0;
    if (pc_net_resim()) return false;
    pref = pc_get_pref_path();
    if (!pref) return false;
    matches = SDL_GlobDirectory(pref, grCustomEditNativeSession ?
        "stage-builder-session.bin" : grCustomEditNativeShared ?
        "stage-builder-shared.bin" : "stage-builder-local.bin", 0, &count);
    SDL_free(pref);
    if (!matches) return false;
    *exists = count != 0;
    SDL_free(matches);
    return true;
}

static bool grCustomEditNativeValid(const u8* data, u32 size)
{
    u32 generation;
    bool valid;
    if (size == 0) return true;
    if (!data || size != GR_CUSTOM_EDIT_NATIVE_IMAGE_SIZE) return false;
    valid = grCustomEditFormatDecodeBank(data, size / 2,
        &grCustomEditNativeValidation, &generation) == GR_CUSTOM_EDIT_FORMAT_OK;
    valid |= grCustomEditFormatDecodeBank(data + size / 2, size / 2,
        &grCustomEditNativeValidation, &generation) == GR_CUSTOM_EDIT_FORMAT_OK;
    return valid;
}

static bool grCustomEditNativeInitialize(void)
{
    char path[4096];
    SDL_PathInfo info;
    SDL_IOStream* file;
    size_t size;
    bool closed, exists;
    if (grCustomEditNativeInitialized) return !grCustomEditNativeLoadError;
    if (pc_net_resim() || !grCustomEditNativePath(path, sizeof(path), false)) return false;
    grCustomEditNativeInitialized = true;
    grCustomEditNativeSize = 0;
    if (!grCustomEditNativeExists(&exists)) {
        grCustomEditNativeLoadError = true; return false;
    }
    if (!exists) { grCustomEditNativeRehash(); return true; }
    if (!SDL_GetPathInfo(path, &info)) { grCustomEditNativeLoadError = true; return false; }
    if (info.type != SDL_PATHTYPE_FILE || info.size != GR_CUSTOM_EDIT_NATIVE_IMAGE_SIZE) {
        grCustomEditNativeLoadError = true; return false;
    }
    file = SDL_IOFromFile(path, "rb");
    if (!file) { grCustomEditNativeLoadError = true; return false; }
    size = SDL_ReadIO(file, grCustomEditNativeScratch, sizeof(grCustomEditNativeScratch));
    closed = SDL_CloseIO(file);
    if (!closed || size != GR_CUSTOM_EDIT_NATIVE_IMAGE_SIZE ||
        !grCustomEditNativeValid(grCustomEditNativeScratch, (u32)size)) {
        grCustomEditNativeLoadError = true; return false;
    }
    memcpy(grCustomEditNativeImage, grCustomEditNativeScratch, size);
    grCustomEditNativeSize = (u32)size;
    grCustomEditNativeRehash();
    return true;
}

static bool grCustomEditNativePersist(const u8* data)
{
    char path[4096], temporary[4096];
    SDL_IOStream* file;
    bool good, closed;
    if (pc_net_resim() || !grCustomEditNativePath(path, sizeof(path), false) ||
        !grCustomEditNativePath(temporary, sizeof(temporary), true)) return false;
    file = SDL_IOFromFile(temporary, "wb");
    if (!file) return false;
    good = SDL_WriteIO(file, data, GR_CUSTOM_EDIT_NATIVE_IMAGE_SIZE) == GR_CUSTOM_EDIT_NATIVE_IMAGE_SIZE;
    if (good) good = SDL_FlushIO(file);
    closed = SDL_CloseIO(file);
    /* SDL uses replace-existing MoveFileExW on Windows and rename on POSIX. */
    if (good && closed && SDL_RenamePath(temporary, path)) return true;
    SDL_RemovePath(temporary);
    return false;
}

bool grCustomEditNativeExport(u8* out, u32 capacity, u32* out_size)
{
    if (!out_size || pc_net_resim() || grCustomEditCardIsBusy() || !grCustomEditNativeInitialize()) return false;
    *out_size = grCustomEditNativeSize;
    if (!out) return true;
    if (capacity < grCustomEditNativeSize) return false;
    if (grCustomEditNativeSize) memcpy(out, grCustomEditNativeImage, grCustomEditNativeSize);
    return true;
}

bool grCustomEditNativeImport(const u8* data, u32 size, bool session)
{
    if (pc_net_resim() || grCustomEditCardIsBusy() || !grCustomEditNativeValid(data, size)) return false;
    /* Stage first: the caller may export/import the same live image. */
    if (size) memmove(grCustomEditNativeScratch, data, size);
    /* Invalidate decoded local stores before selecting the shared session.
     * Import is deliberately memory-only; the user's local catalog survives. */
    if (!grCustomEditCardShutdown()) return false;
    memset(grCustomEditNativeImage, 0, sizeof(grCustomEditNativeImage));
    if (size) memcpy(grCustomEditNativeImage, grCustomEditNativeScratch, size);
    grCustomEditNativeSize = size;
    grCustomEditNativeSession = session;
    grCustomEditNativeCreated = grCustomEditNativeLoadError = false;
    grCustomEditNativeInitialized = true;
    grCustomEditNativeRehash();
    return true;
}

/* A player library is one freshly encoded MSBE bank, through the last
 * declared payload byte. Never transmit the previous save generation, padding,
 * or a player's personal favorites. Stage data refer to installed assets. */
#define GR_CUSTOM_EDIT_LIBRARY_BANK (GR_CUSTOM_EDIT_NATIVE_IMAGE_SIZE / 2U)
static u32 grCustomEditNativeLibraryLength(const u8* bank)
{
    /* MSBE header offset 16 stores the big-endian payload length. */
    u32 payload = ((u32) bank[16] << 24) | ((u32) bank[17] << 16) |
                  ((u32) bank[18] << 8) | bank[19];
    return payload <= GR_CUSTOM_EDIT_LIBRARY_BANK - GR_CUSTOM_EDIT_BANK_HEADER_SIZE ?
        GR_CUSTOM_EDIT_BANK_HEADER_SIZE + payload : 0;
}

bool grCustomEditNativeExportLibrary(u8* out, u32 capacity, u32* out_size)
{
    const u8* chosen = NULL;
    u32 bank, generation, latest = 0;
    if (!out || capacity < GR_CUSTOM_EDIT_LIBRARY_BANK || !out_size ||
        pc_net_resim() || grCustomEditCardIsBusy() || !grCustomEditNativeInitialize())
        return false;
    *out_size = 0;
    if (!grCustomEditNativeSize) return true;
    for (bank = 0; bank < 2; ++bank) {
        const u8* candidate = grCustomEditNativeImage + bank * GR_CUSTOM_EDIT_LIBRARY_BANK;
        if (grCustomEditFormatDecodeBank(candidate, GR_CUSTOM_EDIT_LIBRARY_BANK,
                &grCustomEditNativeValidation, &generation) == GR_CUSTOM_EDIT_FORMAT_OK &&
            (!chosen || grCustomEditFormatGenerationIsNewer(generation, latest))) {
            chosen = candidate;
            latest = generation;
        }
    }
    if (!chosen || grCustomEditFormatDecodeBank(chosen, GR_CUSTOM_EDIT_LIBRARY_BANK,
        &grCustomEditNativeValidation, &generation) != GR_CUSTOM_EDIT_FORMAT_OK)
        return false;
    grCustomEditNativeValidation.favorite_count = 0;
    if (grCustomEditFormatEncodeBank(out, GR_CUSTOM_EDIT_LIBRARY_BANK, 1,
            &grCustomEditNativeValidation) != GR_CUSTOM_EDIT_FORMAT_OK) return false;
    *out_size = grCustomEditNativeLibraryLength(out);
    return *out_size != 0;
}

bool grCustomEditNativeValidateLibrary(const u8* bytes, u32 size, bool* has_stages)
{
    u32 generation;
    if (has_stages) *has_stages = false;
    if (pc_net_resim()) return false;
    if (!size) return true;
    if (!bytes || size < GR_CUSTOM_EDIT_BANK_HEADER_SIZE ||
        size > GR_CUSTOM_EDIT_LIBRARY_BANK ||
        grCustomEditNativeLibraryLength(bytes) != size) return false;
    memcpy(grCustomEditNativeScratch, bytes, size);
    memset(grCustomEditNativeScratch + size, 0, GR_CUSTOM_EDIT_NATIVE_IMAGE_SIZE - size);
    if (grCustomEditFormatDecodeBank(grCustomEditNativeScratch, GR_CUSTOM_EDIT_LIBRARY_BANK,
            &grCustomEditNativeValidation, &generation) != GR_CUSTOM_EDIT_FORMAT_OK ||
        generation != 1 || grCustomEditNativeValidation.favorite_count != 0) return false;
    if (has_stages) {
        const GrCustomEditStore* store = &grCustomEditNativeValidation;
        u16 i;
        *has_stages = store->record_count || store->name_count || store->music_count;
        for (i = 0; !*has_stages && i < store->catalog_count; ++i)
            *has_stages = store->catalog[i].identity_version != 0;
    }
    /* Enforce the same encoding the app produces, including version, offsets
     * and reserved bytes. Only these decoded values enter the game. */
    return grCustomEditFormatEncodeBank(grCustomEditNativeScratch, GR_CUSTOM_EDIT_LIBRARY_BANK,
            1, &grCustomEditNativeValidation) == GR_CUSTOM_EDIT_FORMAT_OK &&
        memcmp(grCustomEditNativeScratch, bytes, size) == 0;
}

bool grCustomEditNativeMountLibrary(const u8* bytes, u32 size)
{
    if (!grCustomEditNativeValidateLibrary(bytes, size, NULL)) return false;
    return grCustomEditNativeImport(grCustomEditNativeScratch,
        size ? GR_CUSTOM_EDIT_NATIVE_IMAGE_SIZE : 0, true);
}

bool grCustomEditNativeAuthoredStage(u32 id)
{
    GrCustomEditCatalogEntry copies[GR_CUSTOM_EDIT_MAX_CATALOG];
    u16 i, count;
    if (!id || !grCustomEditCardHasLoaded()) return false;
    count = grCustomEditCardCopyCatalog(copies, GR_CUSTOM_EDIT_MAX_CATALOG);
    for (i = 0; i < count; ++i)
        if (copies[i].stage_id_hash == id) return true;
    return grCustomEditCardCopyStage(id, NULL, 0) != 0 ||
        grCustomEditCardGetStageName(id, NULL) ||
        grCustomEditCardGetMusicPreferences(id, NULL);
}

static bool grCustomEditNativeUseFile(bool shared)
{
    if (pc_net_resim() || grCustomEditCardIsBusy() || !grCustomEditCardShutdown()) return false;
    grCustomEditNativeShared = shared;
    grCustomEditNativeSession = grCustomEditNativeInitialized = false;
    grCustomEditNativeCreated = grCustomEditNativeLoadError = false;
    return grCustomEditNativeInitialize();
}

bool grCustomEditNativeUseLocal(void) { return grCustomEditNativeUseFile(false); }
bool grCustomEditNativeUseShared(void) { return grCustomEditNativeUseFile(true); }

u32 grCustomEditNativeStateHash(void) { return grCustomEditNativeHash; }

static s32 grCustomEditNativeProbe(s32 channel, s32* memory, s32* sector)
{
    if (channel < 0 || channel > 1) return CARD_RESULT_NOCARD;
    if (!grCustomEditNativeInitialize()) return CARD_RESULT_IOERROR;
    *memory = 128; *sector = 0x2000; return CARD_RESULT_READY;
}
static s32 grCustomEditNativeResult(s32 channel) { (void)channel; return CARD_RESULT_READY; }
static s32 grCustomEditNativeCancel(CARDFileInfo* file) { (void)file; return CARD_RESULT_READY; }
static s32 grCustomEditNativeClose(CARDFileInfo* file) { (void)file; return CARD_RESULT_READY; }
static s32 grCustomEditNativeMount(s32 channel, void* work, CARDCallback detach, CARDCallback done)
{ (void)work; (void)detach; if (done) done(channel, CARD_RESULT_READY); return CARD_RESULT_READY; }
static s32 grCustomEditNativeOpen(s32 channel, const char* name, CARDFileInfo* file)
{
    if (strcmp(name, GR_CUSTOM_EDIT_CARD_FILENAME)) return CARD_RESULT_NOFILE;
    if (!grCustomEditNativeInitialize()) return CARD_RESULT_IOERROR;
    if (!grCustomEditNativeSize) return CARD_RESULT_NOFILE;
    memset(file, 0, sizeof(*file)); file->chan = channel; file->length = grCustomEditNativeSize;
    return CARD_RESULT_READY;
}
static s32 grCustomEditNativeStatus(s32 channel, s32 file_no, CARDStat* stat)
{ (void)channel; (void)file_no; memset(stat, 0, sizeof(*stat)); stat->length = grCustomEditNativeSize; return CARD_RESULT_READY; }
static s32 grCustomEditNativeCreate(s32 channel, const char* name, u32 size, CARDFileInfo* file, CARDCallback done)
{
    if (pc_net_resim() || strcmp(name, GR_CUSTOM_EDIT_CARD_FILENAME) || size != GR_CUSTOM_EDIT_NATIVE_IMAGE_SIZE) return CARD_RESULT_IOERROR;
    if (grCustomEditNativeSize) return CARD_RESULT_EXIST;
    memset(grCustomEditNativeImage, 0, sizeof(grCustomEditNativeImage));
    grCustomEditNativeSize = size; grCustomEditNativeCreated = true;
    grCustomEditNativeRehash();
    grCustomEditNativeOpen(channel, name, file);
    if (done) done(channel, CARD_RESULT_READY);
    return CARD_RESULT_READY;
}
static s32 grCustomEditNativeRead(CARDFileInfo* file, void* out, s32 size, s32 offset, CARDCallback done)
{
    if (size < 0 || offset < 0 || (u32)offset > grCustomEditNativeSize || (u32)size > grCustomEditNativeSize - offset) return CARD_RESULT_IOERROR;
    memcpy(out, grCustomEditNativeImage + offset, size);
    if (done) done(file->chan, CARD_RESULT_READY);
    return CARD_RESULT_READY;
}
static s32 grCustomEditNativeWrite(CARDFileInfo* file, const void* data, s32 size, s32 offset, CARDCallback done)
{
    s32 result = CARD_RESULT_READY;
    if (pc_net_resim() || size < 0 || offset < 0 || (u32)offset > grCustomEditNativeSize || (u32)size > grCustomEditNativeSize - offset) return CARD_RESULT_IOERROR;
    memcpy(grCustomEditNativeScratch, grCustomEditNativeImage, sizeof(grCustomEditNativeImage));
    memcpy(grCustomEditNativeScratch + offset, data, size);
    if (!grCustomEditNativeValid(grCustomEditNativeScratch, grCustomEditNativeSize) || !grCustomEditNativePersist(grCustomEditNativeScratch)) {
        result = CARD_RESULT_IOERROR;
        if (grCustomEditNativeCreated) { grCustomEditNativeSize = 0; grCustomEditNativeRehash(); }
    } else {
        memcpy(grCustomEditNativeImage, grCustomEditNativeScratch, sizeof(grCustomEditNativeImage));
        grCustomEditNativeCreated = false;
        grCustomEditNativeRehash();
    }
    if (done) done(file->chan, result);
    return CARD_RESULT_READY;
}
static s32 grCustomEditNativeDelete(s32 channel, char* name, CARDCallback done)
{
    char path[4096]; bool exists; s32 result = CARD_RESULT_READY;
    if (pc_net_resim() || strcmp(name, GR_CUSTOM_EDIT_CARD_FILENAME) || !grCustomEditNativePath(path, sizeof(path), false)) return CARD_RESULT_IOERROR;
    if (!grCustomEditNativeExists(&exists) || (exists && !SDL_RemovePath(path))) result = CARD_RESULT_IOERROR;
    if (result == CARD_RESULT_READY) { grCustomEditNativeSize = 0; grCustomEditNativeCreated = false; grCustomEditNativeRehash(); }
    if (done) done(channel, result);
    return CARD_RESULT_READY;
}
#define CARDProbeEx grCustomEditNativeProbe
#define CARDGetResultCode grCustomEditNativeResult
#define CARDCancel grCustomEditNativeCancel
#define CARDClose grCustomEditNativeClose
#define CARDUnmount grCustomEditNativeResult
#define CARDMountAsync grCustomEditNativeMount
#define CARDOpen grCustomEditNativeOpen
#define CARDGetStatus grCustomEditNativeStatus
#define CARDCreateAsync grCustomEditNativeCreate
#define CARDReadAsync grCustomEditNativeRead
#define CARDWriteAsync grCustomEditNativeWrite
#define CARDDeleteAsync grCustomEditNativeDelete
