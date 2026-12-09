/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Populate the game's texture, collision debug meshes and glyph tables
 * using the verified original US 1.02 disc selected in Stage Builder. */
#ifndef __EMSCRIPTEN__
#include <nod.h>
#else
#include <dolphin/dvd.h>
#endif
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "pc/region.h"
#include <sysdolphin/baselib/hsd_3915.h>
#include <sysdolphin/baselib/sislib_font.h>

#include "pc/discfont.h"
#ifndef __EMSCRIPTEN__
#include "disc_open.h"
#endif

#define DOL_OFFSET_FIELD 0x420
#define FST_OFFSET_FIELD 0x424
#define DOL_MAX_SIZE (8u << 20)

static inline u32 be32(const u8* p) {
    return (u32)p[0] << 24 | (u32)p[1] << 16 | (u32)p[2] << 8 | p[3];
}

#include "retail_graphics.inc"
#include "net_dht.h"
#include <SDL3/SDL.h>

/* Only the 14 graphics tables are cached in the player's own profile.
 * Exact size and digest let us discard interrupted or altered local writes. */
static bool from_cache(const char* path) {
    if (path == NULL) return false;
    SDL_IOStream* file = SDL_IOFromFile(path, "rb");
    if (!file) return false;
    bool ok = false;
    const size_t size = 160168;
    if (SDL_GetIOSize(file) == (Sint64)size) {
        uint8_t* data = malloc(size);
        if (data && SDL_ReadIO(file, data, size) == size) {
            static const uint8_t expected[20] = { 0x2e, 0x70, 0x7c, 0xac, 0x7b, 0xf0, 0x8d, 0x7a, 0x62, 0x71, 0xfe, 0x4c, 0x72, 0xa2, 0x5c, 0x7b, 0xfb, 0xeb, 0x28, 0x8a };
            uint8_t digest[20];
            pc_dht_sha1(data, size, digest);
            ok = memcmp(expected, digest, sizeof digest) == 0 &&
                 install_retail_graphics(data, size, true);
        }
        free(data);
    }
    SDL_CloseIO(file);
    return ok;
}

static void cache_graphics(const char* path, const uint8_t* dol) {
    if (!path) return;
    SDL_IOStream* file = SDL_IOFromFile(path, "wb");
    if (!file) return;
    for (size_t i = 0; i < sizeof(fields) / sizeof(fields[0]); ++i) {
        if (SDL_WriteIO(file, dol + fields[i].offset, fields[i].bytes) != fields[i].bytes) break;
    }
    SDL_CloseIO(file);
}

/* nod returns short reads on compressed images, so loop until satisfied. */
#ifndef __EMSCRIPTEN__
static bool read_exact(NodHandle* disc, u8* buf, size_t len) {
    for (size_t done = 0; done < len;) {
        int64_t n = nod_read(disc, buf + done, len - done);
        if (n <= 0) {
            return false;
        }
        done += (size_t)n;
    }
    return true;
}

#endif
bool pc_load_disc_fonts(const char* disc_path, const char* cache_path) {
    if (from_cache(cache_path)) return true;
    if (!disc_path || !*disc_path) return false;
#ifdef __EMSCRIPTEN__
    s32 size;
    const u8* data = DVDGetDOLLocation(&size);
    return data && install_retail_graphics(data, size, false);
#else
    NodHandle* disc = NULL;
    if (pc_open_nod_disc(disc_path, &disc) != NOD_RESULT_OK || disc == NULL) {
        fprintf(stderr, "discfont: cannot open %s\n", disc_path);
        return false;
    }

    bool ok = false;
    u8* dol = NULL;
    u8 header[0x440];
    if (nod_seek(disc, 0, SEEK_SET) < 0 || !read_exact(disc, header, sizeof header)) {
        fprintf(stderr, "discfont: cannot read disc header\n");
        goto done;
    }

    u32 dol_off = be32(header + DOL_OFFSET_FIELD);
    u32 fst_off = be32(header + FST_OFFSET_FIELD);
    /* main.dol is not in the FST; it runs from its header offset up to the
     * FST, which on every retail GC disc follows it. */
    if (fst_off <= dol_off || fst_off - dol_off > DOL_MAX_SIZE) {
        fprintf(stderr, "discfont: implausible DOL extent %u..%u\n", dol_off, fst_off);
        goto done;
    }
    size_t dol_size = (size_t)(fst_off - dol_off);

    dol = malloc(dol_size);
    if (dol == NULL) {
        goto done;
    }
    if (nod_seek(disc, dol_off, SEEK_SET) < 0 || !read_exact(disc, dol, dol_size)) {
        fprintf(stderr, "discfont: cannot read main.dol\n");
        goto done;
    }

    pc_region_set((const char*)header);
    /* The installed game uses a rebuilt DOL. These offsets identify only
     * the stock US 1.02 executable in the original ISO selected during setup. */
    static const uint8_t retail_sha1[20] = { 0x14, 0x2b, 0xfe, 0x34, 0xb7, 0x73, 0xe7, 0x96, 0x8b, 0x7, 0xac, 0x7a, 0xef, 0x5, 0x3b, 0x3f, 0x85, 0xdd, 0xba, 0x56 };
    uint8_t actual[20];
    pc_dht_sha1(dol, dol_size, actual);
    if (memcmp(actual, retail_sha1, sizeof actual) == 0)
        ok = install_retail_graphics(dol, dol_size, false);

    if (ok) cache_graphics(cache_path, dol);
done:
    free(dol);
    nod_free(disc);
    return ok;
#endif
}
