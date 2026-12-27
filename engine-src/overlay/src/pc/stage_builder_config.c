#include "stage_builder_config.h"
#include "net_dht.h"
#include "stage_files.h"
#include "pc.h"
#include <SDL3/SDL_filesystem.h>
#include <SDL3/SDL_iostream.h>
#include <SDL3/SDL_stdinc.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t builder_digest[20];
static uint8_t builder_iso_digest[20];
static uint64_t builder_iso_size;
static bool initialized;
/* melee/gr/grcustommeta.h: the game has checked and sized the stage packages. */
extern uint8_t grCustomMetaBundleReady;

static unsigned be16(const uint8_t* p) { return (unsigned)p[0] << 8 | p[1]; }
static uint32_t be32(const uint8_t* p) {
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

bool pc_builder_config_init(void) {
    if (initialized) return true;
    char bundled[4096];
    const char* path = getenv("MELEE_STAGE_BUILDER_DATA");
    if (!path || !*path) {
        const char* base = SDL_GetBasePath();
        if (!base) return false;
        int n = snprintf(bundled, sizeof bundled, "%sresources/stage-builder.nmsb", base);
        if (n < 0 || (size_t)n >= sizeof bundled) return false;
        path = bundled;
    }
    return pc_builder_config_load(path);
}

bool pc_builder_config_load(const char* path) {
    /* SDL paths are UTF-8 on every platform, including Windows. */
    size_t length = 0;
    uint8_t* bytes = SDL_LoadFile(path, &length);
    if (!bytes || length < 12 || length > 32 * 1024 * 1024) {
        fprintf(stderr, "Stage Builder data could not be loaded: %s\n", path);
        SDL_free(bytes);
        return false;
    }
    bool ok = false;
    PcBuilderBinding fields[128];
    size_t count = 0;
    const PcBuilderBinding* (*groups[])(size_t*) = {
        pc_builder_bindings_stage, pc_builder_bindings_mnstagesel,
        pc_builder_bindings_grcustommeta, pc_builder_bindings_grcustommusic
    };
    for (size_t g = 0; g < sizeof groups / sizeof groups[0]; ++g) {
        size_t n = 0;
        const PcBuilderBinding* group = groups[g](&n);
        if (n > 128 - count) goto done;
        memcpy(fields + count, group, n * sizeof *fields);
        count += n;
    }
    if (memcmp(bytes, "NMSB\0\0\0\1", 8) || be32(bytes + 8) != count + 2) goto done;
    const uint8_t* payloads[128] = {0};
    size_t lengths[128] = {0};
    const uint8_t* sss = NULL;
    const uint8_t* asset = NULL;
    size_t pos = 12;
    /* Validate the entire file before changing one game byte. */
    for (size_t r = 0; r < count + 2; ++r) {
        if ((size_t)length - pos < 8) goto done;
        unsigned keylen = be16(bytes + pos), width = be16(bytes + pos + 2);
        size_t size = be32(bytes + pos + 4);
        pos += 8;
        if (!keylen || keylen > 127 || keylen > (size_t)length - pos) goto done;
        const uint8_t* key = bytes + pos;
        pos += keylen;
        if (size > (size_t)length - pos) goto done;
        if (keylen == 9 && !memcmp(key, "asset.iso", 9)) {
            if (asset || size != 28 || width != 1 ||
                (!be32(bytes + pos) && !be32(bytes + pos + 4))) goto done;
            asset = bytes + pos;
        } else if (keylen == 7 && !memcmp(key, "sss.ids", 7)) {
            if (sss || size != 90 || width != 1) goto done;
            sss = bytes + pos;
            for (size_t i = 0; i < 30; ++i) if (sss[i * 3 + 1] >= 30) goto done;
        } else {
            size_t i;
            for (i = 0; i < count; ++i)
                if (strlen(fields[i].name) == keylen && !memcmp(key, fields[i].name, keylen)) break;
            if (i == count || payloads[i] || width != fields[i].width || !size || size % width) goto done;
            bool bundle = !strcmp(fields[i].name, "grCustomMetaBundleBuffer");
            if (bundle ? size > fields[i].size : size != fields[i].size) goto done;
            if (bundle && (size < 16 || memcmp(bytes + pos, "GRCB", 4))) goto done;
            payloads[i] = bytes + pos;
            lengths[i] = size;
        }
        pos += size;
    }
    if (pos != (size_t)length || !sss || !asset) goto done;
    for (size_t i = 0; i < count; ++i) if (!payloads[i]) goto done;
    if (!pc_stage_files_use(path)) goto done;
    for (size_t i = 0; i < count; ++i) {
        volatile uint8_t* out = fields[i].data;
        const uint8_t* in = payloads[i];
        unsigned width = fields[i].width;
        const uint16_t little = 1;
        bool swap = *(const uint8_t*)&little && width > 1;
        for (size_t j = 0; j < lengths[i]; j += width)
            for (unsigned k = 0; k < width; ++k) out[j + k] = in[j + (swap ? width - 1 - k : k)];
        for (size_t j = lengths[i]; j < fields[i].size; ++j) out[j] = 0;
    }
    /* These may replace the tables of a stage that was already played. The game
     * reads the new packages' own size and checks them on their first use. */
    grCustomMetaBundleReady = 0;
    if (!pc_builder_apply_sss_ids(sss, 90)) goto done;
    builder_iso_size = (uint64_t)be32(asset) << 32 | be32(asset + 4);
    memcpy(builder_iso_digest,asset + 8,20);
    pc_dht_sha1(bytes, (size_t)length, builder_digest);
    initialized = ok = true;
    pc_log_line("Stage Builder: loaded %zu native data records (%zu bytes)", count + 2, length);
done:
    if (!ok) fprintf(stderr, "Stage Builder data is incompatible or damaged: %s\n", path);
    SDL_free(bytes);
    return ok;
}

/* The handshake compares this identity in both directions. The NMSB digest
 * includes the local disc SHA-1, and the installation receipt also identifies
 * the complete authoring library and the fixed set of required source assets. */
void pc_builder_bind_asset_pack(const char catalog_id[64], const char pack_id[64]) {
    uint8_t identity[sizeof(builder_digest) + 128];
    memcpy(identity, builder_digest, sizeof(builder_digest));
    memcpy(identity + sizeof(builder_digest), catalog_id, 64);
    memcpy(identity + sizeof(builder_digest) + 64, pack_id, 64);
    pc_dht_sha1(identity, sizeof(identity), builder_digest);
}

void pc_builder_config_digest(uint8_t out[20]) { memcpy(out, builder_digest, 20); }
uint64_t pc_builder_expected_iso(uint8_t out[20]) {
    memcpy(out,builder_iso_digest,20);
    return builder_iso_size;
}
