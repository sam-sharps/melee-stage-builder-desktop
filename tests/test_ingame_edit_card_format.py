from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DECOMP = ROOT / "melee-decomp"
GAME_SOURCE = DECOMP / "src/melee"
FORMAT_SOURCE = GAME_SOURCE / "gr/grcustomeditformat.c"
FORMAT_HEADER = GAME_SOURCE / "gr/grcustomeditformat.h"
CARD_SOURCE = GAME_SOURCE / "gr/grcustomeditcard.c"
CARD_HEADER = GAME_SOURCE / "gr/grcustomeditcard.h"
GAME_LOOP_SOURCE = GAME_SOURCE / "gm/gmscene.c"


PLATFORM_STUB = """\
#ifndef PLATFORM_H
#define PLATFORM_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
typedef int8_t s8;
typedef uint8_t u8;
typedef int16_t s16;
typedef uint16_t u16;
typedef int32_t s32;
typedef uint32_t u32;
typedef float f32;
#define ATTRIBUTE_ALIGN(value) __attribute__((aligned(value)))
#define STATIC_ASSERT(condition) _Static_assert((condition), #condition)
#endif
"""


CARD_STUB = """\
#ifndef DOLPHIN_CARD_H
#define DOLPHIN_CARD_H
#include <Runtime/platform.h>
#define CARD_WORKAREA_SIZE (5U * 8U * 1024U)
#define CARD_SEG_SIZE 0x200
#define CARD_RESULT_READY 0
#define CARD_RESULT_BUSY -1
#define CARD_RESULT_BROKEN -6
#define CARD_RESULT_NOFILE -4
#define CARD_RESULT_IOERROR -5
#define CARD_RESULT_ENCODING -13
#define CARD_RESULT_CANCELED -14
typedef void (*CARDCallback)(s32 channel, s32 result);
typedef struct CARDFileInfo {
    s32 chan;
    s32 fileNo;
    s32 offset;
    s32 length;
    u16 iBlock;
} CARDFileInfo;
typedef struct CARDStat {
    u32 length;
} CARDStat;
s32 CARDProbeEx(s32 channel, s32* memory_size, s32* sector_size);
s32 CARDGetResultCode(s32 channel);
s32 CARDMountAsync(s32 channel, void* work_area, CARDCallback detach_callback,
                   CARDCallback attach_callback);
s32 CARDUnmount(s32 channel);
s32 CARDOpen(s32 channel, char* filename, CARDFileInfo* file_info);
s32 CARDGetStatus(s32 channel, s32 file_no, CARDStat* stat);
s32 CARDClose(CARDFileInfo* file_info);
s32 CARDCreateAsync(s32 channel, const char* filename, u32 size,
                    CARDFileInfo* file_info, CARDCallback callback);
s32 CARDReadAsync(CARDFileInfo* file_info, void* buffer, s32 length,
                  s32 offset, CARDCallback callback);
s32 CARDCancel(CARDFileInfo* file_info);
s32 CARDWriteAsync(CARDFileInfo* file_info, void* buffer, s32 length,
                   s32 offset, CARDCallback callback);
s32 CARDDeleteAsync(s32 channel, char* filename, CARDCallback callback);
#endif
"""

CARD_STAT_STUB = """\
#ifndef DOLPHIN_CARD_CARDSTAT_H
#define DOLPHIN_CARD_CARDSTAT_H
#include <dolphin/card.h>
#endif
"""

OSALLOC_STUB = """\
#ifndef DOLPHIN_OS_OSALLOC_H
#define DOLPHIN_OS_OSALLOC_H
#include <Runtime/platform.h>
typedef s32 OSHeapHandle;
void* OSAllocFromHeap(OSHeapHandle heap, u32 size);
void OSFreeToHeap(OSHeapHandle heap, void* ptr);
#endif
"""

INITIALIZE_STUB = """\
#ifndef SYSDOLPHIN_BASELIB_INITIALIZE_H
#define SYSDOLPHIN_BASELIB_INITIALIZE_H
#include <dolphin/os/OSAlloc.h>
OSHeapHandle HSD_GetHeap(void);
#endif
"""


SHAPE_RENDER_STUB = """\
#ifndef MELEE_GR_GRCUSTOMSHAPERENDER_H
#define MELEE_GR_GRCUSTOMSHAPERENDER_H
void grCustomShapeRenderInvalidate(void);
#endif
"""


FORMAT_HARNESS = r"""\
#include "melee/gr/grcustomeditformat.h"

#include <stdio.h>
#include <string.h>

#define CHECK(condition)                                                      \
    do {                                                                      \
        if (!(condition)) {                                                   \
            fprintf(stderr, "check failed at line %d: %s\n", __LINE__,       \
                    #condition);                                              \
            return 1;                                                         \
        }                                                                     \
    } while (0)

static GrCustomEditOverride make_record(u32 stage, u32 component, f32 x)
{
    GrCustomEditOverride record;
    u32 i;

    memset(&record, 0, sizeof(record));
    record.stage_id_hash = stage;
    record.base_package_version = 5;
    record.base_identity_version =
        GR_CUSTOM_EDIT_BASE_IDENTITY_VERSION;
    for (i = 0; i < GR_CUSTOM_EDIT_PACKAGE_SHA1_SIZE; i++) {
        record.base_package_sha1[i] =
            (u8) ((stage >> ((i & 3U) * 8U)) ^ i);
    }
    record.component_id_hash = component;
    record.property_mask =
        GR_CUSTOM_EDIT_PROPERTY_POSITION |
        GR_CUSTOM_EDIT_PROPERTY_ROTATION |
        GR_CUSTOM_EDIT_PROPERTY_SCALE |
        GR_CUSTOM_EDIT_PROPERTY_DROP_THROUGH |
        GR_CUSTOM_EDIT_PROPERTY_TECHABLE;
    record.property_values =
        GR_CUSTOM_EDIT_PROPERTY_DROP_THROUGH |
        GR_CUSTOM_EDIT_PROPERTY_TECHABLE;
    record.x = x;
    record.y = 12.5F;
    record.rotation = -15.0F;
    record.scale_x = 1.25F;
    record.scale_y = 0.75F;
    return record;
}

int main(void)
{
    static u8 bank[32768];
    static u8 second_bank[32768];
    GrCustomEditStore store;
    GrCustomEditStore decoded;
    GrCustomEditStore replaced;
    GrCustomEditStore deleted;
    GrCustomEditOverride replacements[2];
    GrCustomEditFormatResult result;
    u32 generation = 0;
    u32 header_crc;
    u32 stage_ids[4] = { 0 };
    u16 count;

    memset(&store, 0, sizeof(store));
    replacements[0] = make_record(0xBBBB0002U, 0x200U, 20.0F);
    CHECK(grCustomEditFormatAppendRecord(&store, &replacements[0]) == 0);
    replacements[0] = make_record(0xAAAA0001U, 0x101U, 10.0F);
    CHECK(grCustomEditFormatAppendRecord(&store, &replacements[0]) == 0);
    replacements[0] = make_record(0xAAAA0001U, 0x102U, 11.0F);
    CHECK(grCustomEditFormatAppendRecord(&store, &replacements[0]) == 0);
    store.records[2].prototype_stage_id_hash = 0xCCCC0003U;
    store.records[2].prototype_component_id_hash = 0x301U;
    store.records[2].duplicate_ordinal = 1;

    CHECK(grCustomEditFormatValidateStore(&store) ==
          GR_CUSTOM_EDIT_FORMAT_OK);
    CHECK(grCustomEditFormatEncodeBank(bank, sizeof(bank), 7, &store) ==
          GR_CUSTOM_EDIT_FORMAT_OK);
    CHECK(bank[0] == 'M' && bank[1] == 'S' &&
          bank[2] == 'B' && bank[3] == 'E');
    CHECK(bank[4] == 0 && bank[5] == GR_CUSTOM_EDIT_FORMAT_V11);
    CHECK(bank[24] == 0 && bank[25] == GR_CUSTOM_EDIT_RECORD_SIZE);

    memset(&decoded, 0xCC, sizeof(decoded));
    CHECK(grCustomEditFormatDecodeBank(
              bank, sizeof(bank), &decoded, &generation) ==
          GR_CUSTOM_EDIT_FORMAT_OK);
    CHECK(generation == 7);
    CHECK(grCustomEditFormatStoresEqual(&store, &decoded));

    bank[5] = 1;
    memset(bank + 32, 0, 4);
    header_crc = grCustomEditFormatCrc32(
        bank, GR_CUSTOM_EDIT_BANK_HEADER_SIZE);
    bank[32] = (u8) (header_crc >> 24);
    bank[33] = (u8) (header_crc >> 16);
    bank[34] = (u8) (header_crc >> 8);
    bank[35] = (u8) header_crc;
    CHECK(grCustomEditFormatDecodeBank(
              bank, sizeof(bank), &decoded, &generation) ==
          GR_CUSTOM_EDIT_FORMAT_LEGACY_VERSION);
    CHECK(grCustomEditFormatEncodeBank(bank, sizeof(bank), 7, &store) ==
          GR_CUSTOM_EDIT_FORMAT_OK);

    bank[GR_CUSTOM_EDIT_BANK_HEADER_SIZE + 3] ^= 0x40;
    CHECK(grCustomEditFormatDecodeBank(
              bank, sizeof(bank), &decoded, &generation) ==
          GR_CUSTOM_EDIT_FORMAT_BAD_PAYLOAD_CRC);
    CHECK(grCustomEditFormatEncodeBank(bank, sizeof(bank), 7, &store) ==
          GR_CUSTOM_EDIT_FORMAT_OK);
    bank[40] ^= 1;
    CHECK(grCustomEditFormatDecodeBank(
              bank, sizeof(bank), &decoded, &generation) ==
          GR_CUSTOM_EDIT_FORMAT_BAD_HEADER_CRC);

    replacements[0] = make_record(0xAAAA0001U, 0x150U, 15.0F);
    replacements[1] = make_record(0xAAAA0001U, 0x140U, 14.0F);
    CHECK(grCustomEditFormatReplaceStage(
              &store, 0xAAAA0001U, replacements, 2, &replaced) ==
          GR_CUSTOM_EDIT_FORMAT_OK);
    CHECK(replaced.record_count == 3);
    CHECK(replaced.records[0].stage_id_hash == 0xAAAA0001U);
    CHECK(replaced.records[0].component_id_hash == 0x140U);
    CHECK(replaced.records[2].stage_id_hash == 0xBBBB0002U);
    count = grCustomEditFormatListStages(&replaced, stage_ids, 4);
    CHECK(count == 2);
    CHECK(stage_ids[0] == 0xAAAA0001U);
    CHECK(stage_ids[1] == 0xBBBB0002U);
    CHECK(grCustomEditFormatCopyStage(
              &replaced, 0xAAAA0001U, replacements, 2) == 2);
    replacements[1].base_package_sha1[0] ^= 1U;
    replaced.records[1].base_package_sha1[0] = replacements[1].base_package_sha1[0];
    CHECK(grCustomEditFormatValidateStore(&replaced) ==
          GR_CUSTOM_EDIT_FORMAT_BASE_MISMATCH);
    replaced.records[1].base_package_sha1[0] ^= 1U;

    CHECK(grCustomEditFormatDeleteStage(
              &replaced, 0xAAAA0001U, &deleted) ==
          GR_CUSTOM_EDIT_FORMAT_OK);
    CHECK(deleted.record_count == 1);
    CHECK(deleted.records[0].stage_id_hash == 0xBBBB0002U);

    replacements[0] = make_record(0xAAAA0001U, 0x140U, 14.0F);
    replacements[0].property_mask |= 0x80000000U;
    CHECK(grCustomEditFormatReplaceStage(
              &deleted, 0xAAAA0001U, replacements, 1, &replaced) ==
          GR_CUSTOM_EDIT_FORMAT_BAD_RECORD);

    CHECK(grCustomEditFormatEncodeBank(
              second_bank, sizeof(second_bank), 1, &deleted) ==
          GR_CUSTOM_EDIT_FORMAT_OK);
    CHECK(grCustomEditFormatGenerationIsNewer(1U, 0xFFFFFFFFU));
    CHECK(!grCustomEditFormatGenerationIsNewer(0xFFFFFFFFU, 1U));

    memset(&store, 0, sizeof(store));
    for (count = 0; count < GR_CUSTOM_EDIT_MAX_RECORDS_PER_STAGE + 1; count++) {
        replacements[0] =
            make_record(0xAAAA0001U, (u32) count + 1U, (f32) count);
        CHECK(grCustomEditFormatAppendRecord(&store, &replacements[0]) == 0);
    }
    result = grCustomEditFormatValidateStore(&store);
    CHECK(result == GR_CUSTOM_EDIT_FORMAT_TOO_MANY_STAGE_RECORDS);

    puts("grcustomeditformat host checks passed");
    return 0;
}
"""


CARD_HARNESS = r"""\
#include "melee/gr/grcustomeditcard.h"

#include <dolphin/card.h>
#include <dolphin/os/OSAlloc.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sysdolphin/baselib/initialize.h>

#define TEST_SECTOR_SIZE 8192
#define TEST_BANK_SIZE                                                   \
    (TEST_SECTOR_SIZE * GR_CUSTOM_EDIT_CARD_BANK_SECTORS)
#define TEST_FILE_SIZE (TEST_BANK_SIZE * GR_CUSTOM_EDIT_CARD_BANK_COUNT)

#define CHECK(condition)                                                      \
    do {                                                                      \
        if (!(condition)) {                                                   \
            fprintf(stderr, "check failed at line %d: %s\n", __LINE__,       \
                    #condition);                                              \
            return 1;                                                         \
        }                                                                     \
    } while (0)

static u8 fake_file[TEST_FILE_SIZE];
static bool fake_file_exists;
static bool fake_mounted;
static bool fake_file_open;
static bool tear_next_write;
static bool probe_busy_forever;
static bool drop_next_mount_callback;
static bool drop_next_create_callback;
static bool drop_next_read_callback;
static bool drop_next_write_callback;
static bool drop_next_delete_callback;
static bool fake_async_mount_owned;
static bool fake_async_io_owned;
static bool fake_async_file_operation_owned;
static bool freed_while_async_owned;
static bool unrelated_channel_busy;
static void* fake_async_mount_work_area;
static void* fake_async_io_buffer;
static CARDFileInfo* fake_async_file_info;
static CARDCallback pending_mount_callback;
static CARDCallback pending_create_callback;
static CARDCallback pending_read_callback;
static CARDCallback pending_write_callback;
static CARDCallback pending_delete_callback;
static bool cancel_callback_pending;
static bool release_next_cancel_without_callback;
static int cancel_call_count;
static int outstanding_allocations;
/* Keep the complete card workspace plus mount/I/O buffers within the small
 * heap budget. The former three inline-shape stores exceeded this by 1.3MiB. */
#define TEST_CARD_HEAP_BUDGET (512U * 1024U)
static void* allocation_ptrs[8];
static u32 allocation_sizes[8];
static u32 allocation_bytes, peak_allocation_bytes;
static OSHeapHandle fake_current_heap;
static OSHeapHandle fake_allocation_heap;
static bool freed_to_wrong_heap;
static bool fail_next_allocation;
static bool fail_all_allocations;
static u32 render_cache_bytes;
static u32 render_cache_reclaims;
static u32 allocation_attempts;

void grCustomShapeRenderInvalidate(void)
{
    /* Allocations/reclaim must happen before mount or async transfer begins. */
    if (fake_async_mount_owned || fake_async_io_owned ||
        fake_async_file_operation_owned) abort();
    render_cache_bytes = 0;
    render_cache_reclaims++;
}
static u32 fake_status_length = TEST_FILE_SIZE;

OSHeapHandle HSD_GetHeap(void)
{
    return fake_current_heap;
}

void* OSAllocFromHeap(OSHeapHandle heap, u32 size)
{
    void* ptr;
    int i;

    allocation_attempts++;
    if (fail_all_allocations) return NULL;
    if (outstanding_allocations == 0) {
        fake_allocation_heap = heap;
    }
    if (heap != fake_allocation_heap) {
        return NULL;
    }
    if (fail_next_allocation) {
        fail_next_allocation = false;
        return NULL;
    }
    if (size > TEST_CARD_HEAP_BUDGET - allocation_bytes - render_cache_bytes)
        return NULL;
    for (i = 0; i < 8 && allocation_ptrs[i] != NULL; ++i) {}
    if (i == 8) return NULL;
    ptr = malloc(size);
    if (ptr != NULL) {
        allocation_ptrs[i] = ptr;
        allocation_sizes[i] = size;
        allocation_bytes += size;
        if (allocation_bytes > peak_allocation_bytes)
            peak_allocation_bytes = allocation_bytes;
        outstanding_allocations++;
    }
    return ptr;
}

void OSFreeToHeap(OSHeapHandle heap, void* ptr)
{
    int i;
    if (heap != fake_allocation_heap) {
        freed_to_wrong_heap = true;
    }
    if ((ptr == fake_async_io_buffer && fake_async_io_owned) ||
        (ptr == fake_async_mount_work_area && fake_async_mount_owned))
    {
        freed_while_async_owned = true;
    }
    if (ptr != NULL) {
        for (i = 0; i < 8 && allocation_ptrs[i] != ptr; ++i) {}
        if (i == 8) abort();
        allocation_bytes -= allocation_sizes[i];
        allocation_ptrs[i] = NULL;
        allocation_sizes[i] = 0;
        outstanding_allocations--;
    }
    free(ptr);
}

s32 CARDProbeEx(s32 channel, s32* memory_size, s32* sector_size)
{
    (void) channel;
    if (probe_busy_forever) {
        return CARD_RESULT_BUSY;
    }
    *memory_size = 251;
    *sector_size = TEST_SECTOR_SIZE;
    return CARD_RESULT_READY;
}

s32 CARDGetResultCode(s32 channel)
{
    (void) channel;
    return unrelated_channel_busy ||
                   fake_async_mount_owned || fake_async_io_owned ||
                   fake_async_file_operation_owned
               ? CARD_RESULT_BUSY
               : CARD_RESULT_READY;
}

s32 CARDMountAsync(s32 channel, void* work_area, CARDCallback detach_callback,
                   CARDCallback attach_callback)
{
    (void) work_area;
    (void) detach_callback;
    fake_mounted = true;
    if (drop_next_mount_callback) {
        drop_next_mount_callback = false;
        fake_async_mount_owned = true;
        fake_async_mount_work_area = work_area;
        pending_mount_callback = attach_callback;
    } else {
        attach_callback(channel, CARD_RESULT_READY);
    }
    return CARD_RESULT_READY;
}

s32 CARDUnmount(s32 channel)
{
    (void) channel;
    if (fake_async_mount_owned || fake_async_io_owned ||
        fake_async_file_operation_owned)
    {
        freed_while_async_owned = true;
    }
    fake_mounted = false;
    return CARD_RESULT_READY;
}

s32 CARDOpen(s32 channel, char* filename, CARDFileInfo* file_info)
{
    (void) filename;
    if (!fake_mounted) {
        return CARD_RESULT_IOERROR;
    }
    if (!fake_file_exists) {
        return CARD_RESULT_NOFILE;
    }
    file_info->chan = channel;
    file_info->fileNo = 0;
    file_info->offset = 0;
    file_info->iBlock = 0;
    fake_file_open = true;
    return CARD_RESULT_READY;
}

s32 CARDGetStatus(s32 channel, s32 file_no, CARDStat* stat)
{
    (void) channel;
    (void) file_no;
    stat->length = fake_status_length;
    return CARD_RESULT_READY;
}

s32 CARDClose(CARDFileInfo* file_info)
{
    (void) file_info;
    if (fake_async_io_owned || fake_async_file_operation_owned) {
        freed_while_async_owned = true;
    }
    fake_file_open = false;
    return CARD_RESULT_READY;
}

s32 CARDCreateAsync(s32 channel, const char* filename, u32 size,
                    CARDFileInfo* file_info, CARDCallback callback)
{
    (void) filename;
    CHECK(size == TEST_FILE_SIZE);
    memset(fake_file, 0xFF, sizeof(fake_file));
    fake_file_exists = true;
    memset(file_info, 0, sizeof(*file_info));
    file_info->chan = channel;
    file_info->length = TEST_FILE_SIZE;
    fake_file_open = true;
    if (drop_next_create_callback) {
        drop_next_create_callback = false;
        fake_async_file_operation_owned = true;
        fake_async_file_info = file_info;
        pending_create_callback = callback;
    } else {
        callback(channel, CARD_RESULT_READY);
    }
    return CARD_RESULT_READY;
}

s32 CARDReadAsync(CARDFileInfo* file_info, void* buffer, s32 length,
                  s32 offset, CARDCallback callback)
{
    CHECK(offset >= 0);
    CHECK(length > 0);
    CHECK((u32) offset + (u32) length <= TEST_FILE_SIZE);
    file_info->length = length;
    fake_async_io_owned = true;
    fake_async_io_buffer = buffer;
    fake_async_file_info = file_info;
    memcpy(buffer, fake_file + offset, (u32) length);
    if (drop_next_read_callback) {
        drop_next_read_callback = false;
        pending_read_callback = callback;
    } else {
        fake_async_io_owned = false;
        fake_async_io_buffer = NULL;
        fake_async_file_info = NULL;
        callback(file_info->chan, CARD_RESULT_READY);
    }
    return CARD_RESULT_READY;
}

s32 CARDCancel(CARDFileInfo* file_info)
{
    cancel_call_count++;
    if (!fake_async_io_owned || file_info != fake_async_file_info) {
        return CARD_RESULT_READY;
    }
    if (release_next_cancel_without_callback) {
        release_next_cancel_without_callback = false;
        fake_async_io_owned = false;
        fake_async_io_buffer = NULL;
        fake_async_file_info = NULL;
        pending_read_callback = NULL;
        pending_write_callback = NULL;
        cancel_callback_pending = false;
        return CARD_RESULT_READY;
    }
    file_info->length = -1;
    cancel_callback_pending = true;
    return CARD_RESULT_CANCELED;
}

static void settle_canceled_io(void)
{
    CARDCallback read_callback;
    CARDCallback write_callback;
    s32 channel;

    if (!cancel_callback_pending || !fake_async_io_owned ||
        fake_async_file_info == NULL)
    {
        return;
    }
    channel = fake_async_file_info->chan;
    cancel_callback_pending = false;
    fake_async_io_owned = false;
    fake_async_io_buffer = NULL;
    fake_async_file_info = NULL;
    read_callback = pending_read_callback;
    write_callback = pending_write_callback;
    pending_read_callback = NULL;
    pending_write_callback = NULL;
    if (read_callback != NULL) {
        read_callback(channel, CARD_RESULT_CANCELED);
    } else if (write_callback != NULL) {
        write_callback(channel, CARD_RESULT_CANCELED);
    }
}

static void settle_mount(void)
{
    CARDCallback callback = pending_mount_callback;

    pending_mount_callback = NULL;
    fake_async_mount_owned = false;
    fake_async_mount_work_area = NULL;
    if (callback != NULL) {
        callback(0, CARD_RESULT_READY);
    }
}

static void settle_file_operation(CARDCallback* pending_callback)
{
    CARDCallback callback = *pending_callback;
    s32 channel =
        fake_async_file_info != NULL ? fake_async_file_info->chan : 0;

    *pending_callback = NULL;
    fake_async_file_operation_owned = false;
    fake_async_file_info = NULL;
    if (callback != NULL) {
        callback(channel, CARD_RESULT_READY);
    }
}

s32 CARDWriteAsync(CARDFileInfo* file_info, void* buffer, s32 length,
                   s32 offset, CARDCallback callback)
{
    CHECK(offset >= 0);
    CHECK(length > 0);
    CHECK((u32) offset + (u32) length <= TEST_FILE_SIZE);
    file_info->length = length;
    fake_async_io_owned = true;
    fake_async_io_buffer = buffer;
    fake_async_file_info = file_info;
    if (tear_next_write) {
        memcpy(fake_file + offset, buffer,
               GR_CUSTOM_EDIT_BANK_HEADER_SIZE + 8U);
        tear_next_write = false;
        fake_async_io_owned = false;
        fake_async_io_buffer = NULL;
        fake_async_file_info = NULL;
        callback(file_info->chan, CARD_RESULT_IOERROR);
    } else if (drop_next_write_callback) {
        memcpy(fake_file + offset, buffer, (u32) length);
        drop_next_write_callback = false;
        pending_write_callback = callback;
    } else {
        memcpy(fake_file + offset, buffer, (u32) length);
        fake_async_io_owned = false;
        fake_async_io_buffer = NULL;
        fake_async_file_info = NULL;
        callback(file_info->chan, CARD_RESULT_READY);
    }
    return CARD_RESULT_READY;
}

s32 CARDDeleteAsync(s32 channel, char* filename, CARDCallback callback)
{
    (void) filename;
    if (!fake_file_exists) {
        return CARD_RESULT_NOFILE;
    }
    fake_file_exists = false;
    memset(fake_file, 0, sizeof(fake_file));
    if (drop_next_delete_callback) {
        drop_next_delete_callback = false;
        fake_async_file_operation_owned = true;
        pending_delete_callback = callback;
    } else {
        callback(channel, CARD_RESULT_READY);
    }
    return CARD_RESULT_READY;
}

static void pump_to_completion(void)
{
    int iteration;

    for (iteration = 0;
         iteration < 128 && grCustomEditCardIsBusy();
         iteration++)
    {
        grCustomEditCardPump();
    }
}

static void pump_through_watchdog(void)
{
    u32 iteration;

    for (iteration = 0;
         iteration < GR_CUSTOM_EDIT_CARD_WATCHDOG_PUMP_LIMIT + 128U &&
         grCustomEditCardIsBusy();
         iteration++)
    {
        grCustomEditCardPump();
    }
}

static GrCustomEditOverride make_record(f32 x)
{
    GrCustomEditOverride record;
    u32 i;

    memset(&record, 0, sizeof(record));
    record.stage_id_hash = 0xAAAA0001U;
    record.base_package_version = 5;
    record.base_identity_version =
        GR_CUSTOM_EDIT_BASE_IDENTITY_VERSION;
    for (i = 0; i < GR_CUSTOM_EDIT_PACKAGE_SHA1_SIZE; i++) {
        record.base_package_sha1[i] = (u8) (0x40U + i);
    }
    record.component_id_hash = 0x11110001U;
    record.property_mask =
        GR_CUSTOM_EDIT_PROPERTY_POSITION |
        GR_CUSTOM_EDIT_PROPERTY_ROTATION |
        GR_CUSTOM_EDIT_PROPERTY_SCALE;
    record.x = x;
    record.y = 8.0F;
    record.rotation = 12.0F;
    record.scale_x = 1.0F;
    record.scale_y = 1.0F;
    return record;
}

static int load_card(void)
{
    grCustomEditCardInit();
    CHECK(grCustomEditCardBeginLoad(0));
    pump_to_completion();
    CHECK(!grCustomEditCardIsBusy());
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_OK);
    CHECK(grCustomEditCardHasLoaded());
    return 0;
}

int main(void)
{
    GrCustomEditOverride record;
    GrCustomEditOverride loaded;
    GrCustomEditStore external_store;
    u32 stages[2] = { 0 };
    u32 watchdog_iteration;
    u32 legacy_crc;
    u32 prior_reclaims;
    u32 prior_attempts;
    static u8 protected_file[TEST_FILE_SIZE];

    memset(fake_file, 0, sizeof(fake_file));
    CHECK(TEST_FILE_SIZE == 64U * 1024U);
    CHECK(TEST_FILE_SIZE / TEST_SECTOR_SIZE == 8U);
    CHECK(load_card() == 0);
    CHECK(grCustomEditCardGetSectorSize() == TEST_SECTOR_SIZE);
    CHECK(peak_allocation_bytes >= 3U * sizeof(GrCustomEditStore));
    CHECK(peak_allocation_bytes <= TEST_CARD_HEAP_BUDGET);
    CHECK(grCustomEditCardGetGeneration() == 0);
    CHECK(grCustomEditCardListStages(stages, 2) == 0);

    record = make_record(10.0F);
    CHECK(grCustomEditCardBeginSaveStage(
        0, record.stage_id_hash, &record, 1));
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_OK);
    CHECK(grCustomEditCardGetGeneration() == 1);
    CHECK(fake_file_exists);

    CHECK(load_card() == 0);
    CHECK(grCustomEditCardGetGeneration() == 1);
    CHECK(grCustomEditCardListStages(stages, 2) == 1);
    CHECK(stages[0] == record.stage_id_hash);
    CHECK(grCustomEditCardCopyStage(
              record.stage_id_hash, &loaded, 1) == 1);
    CHECK(loaded.x == 10.0F);
    CHECK(render_cache_reclaims == 0); /* No pressure, no rendering eviction. */

    record.x = 25.0F;
    tear_next_write = true;
    CHECK(grCustomEditCardBeginSaveStage(
        0, record.stage_id_hash, &record, 1));
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_IO_ERROR);
    CHECK(grCustomEditCardGetRawCardResult() == CARD_RESULT_IOERROR);

    CHECK(load_card() == 0);
    CHECK(grCustomEditCardGetGeneration() == 1);
    CHECK(grCustomEditCardCopyStage(
              record.stage_id_hash, &loaded, 1) == 1);
    CHECK(loaded.x == 10.0F);

    record.x = 30.0F;
    CHECK(grCustomEditCardBeginSaveStage(
        0, record.stage_id_hash, &record, 1));
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_OK);
    CHECK(grCustomEditCardGetGeneration() == 2);

    fake_file[TEST_BANK_SIZE + GR_CUSTOM_EDIT_BANK_HEADER_SIZE + 5] ^= 0x80;
    CHECK(load_card() == 0);
    CHECK(grCustomEditCardGetGeneration() == 1);
    CHECK(grCustomEditCardCopyStage(
              record.stage_id_hash, &loaded, 1) == 1);
    CHECK(loaded.x == 10.0F);

    memset(&external_store, 0, sizeof(external_store));
    loaded = make_record(99.0F);
    CHECK(grCustomEditFormatAppendRecord(&external_store, &loaded) == 0);
    CHECK(grCustomEditFormatEncodeBank(
              fake_file + TEST_BANK_SIZE, TEST_BANK_SIZE, 3,
              &external_store) == GR_CUSTOM_EDIT_FORMAT_OK);
    record.x = 40.0F;
    CHECK(grCustomEditCardBeginSaveStage(
        0, record.stage_id_hash, &record, 1));
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_STALE);

    CHECK(load_card() == 0);
    CHECK(grCustomEditCardGetGeneration() == 3);
    CHECK(grCustomEditCardCopyStage(
              record.stage_id_hash, &loaded, 1) == 1);
    CHECK(loaded.x == 99.0F);

    CHECK(grCustomEditCardBeginDeleteStage(0, record.stage_id_hash));
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_OK);
    CHECK(grCustomEditCardListStages(stages, 2) == 0);

    CHECK(grCustomEditCardBeginEraseAll(0));
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_OK);
    CHECK(!fake_file_exists);
    CHECK(grCustomEditCardHasLoaded());

    /* A file loaded from a valid generation-zero bank is not a blank card.
     * If it disappears between load and save, report the stale state. */
    memset(fake_file, 0, sizeof(fake_file));
    CHECK(grCustomEditFormatEncodeBank(fake_file, TEST_BANK_SIZE, 0,
              &external_store) == GR_CUSTOM_EDIT_FORMAT_OK);
    fake_file_exists = true;
    CHECK(load_card() == 0 && grCustomEditCardGetGeneration() == 0);
    fake_file_exists = false;
    CHECK(grCustomEditCardBeginSaveStage(0, record.stage_id_hash, &record, 1));
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_STALE);
    CHECK(!fake_file_exists);

    fake_file_exists = true;
    fake_status_length = TEST_FILE_SIZE - TEST_SECTOR_SIZE;
    CHECK(grCustomEditCardBeginLoad(0));
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() ==
          GR_CUSTOM_EDIT_CARD_BAD_FILE_SIZE);
    CHECK(grCustomEditCardBeginEraseAll(0));
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_OK);
    CHECK(!fake_file_exists);
    CHECK(grCustomEditCardHasLoaded());
    fake_status_length = TEST_FILE_SIZE;

    memset(fake_file, 0, sizeof(fake_file));
    fake_file_exists = true;
    memset(&external_store, 0, sizeof(external_store));
    loaded = make_record(42.0F);
    CHECK(grCustomEditFormatAppendRecord(&external_store, &loaded) == 0);
    CHECK(grCustomEditFormatEncodeBank(
              fake_file, TEST_BANK_SIZE, 1, &external_store) ==
          GR_CUSTOM_EDIT_FORMAT_OK);
    fake_file[5] = 1;
    memset(fake_file + 32, 0, 4);
    legacy_crc = grCustomEditFormatCrc32(
        fake_file, GR_CUSTOM_EDIT_BANK_HEADER_SIZE);
    fake_file[32] = (u8) (legacy_crc >> 24);
    fake_file[33] = (u8) (legacy_crc >> 16);
    fake_file[34] = (u8) (legacy_crc >> 8);
    fake_file[35] = (u8) legacy_crc;
    CHECK(grCustomEditCardBeginLoad(0));
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() ==
          GR_CUSTOM_EDIT_CARD_LEGACY_FORMAT);
    CHECK(!grCustomEditCardHasLoaded());
    CHECK(grCustomEditCardBeginEraseAll(0));
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_OK);
    CHECK(!fake_file_exists);

    unrelated_channel_busy = true;
    CHECK(grCustomEditCardShutdown());
    CHECK(outstanding_allocations == 0);
    unrelated_channel_busy = false;

    /* Persistent failure gets one reclaim/retry, retains bytes, and still
     * returns the existing error without leaking partial card buffers. */
    memcpy(protected_file, fake_file, sizeof(fake_file));
    grCustomEditCardInit();
    fail_all_allocations = true;
    prior_reclaims = render_cache_reclaims;
    prior_attempts = allocation_attempts;
    CHECK(!grCustomEditCardBeginLoad(0));
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_NO_MEMORY);
    CHECK(render_cache_reclaims == prior_reclaims + 1);
    CHECK(allocation_attempts == prior_attempts + 2);
    CHECK(outstanding_allocations == 0);
    CHECK(memcmp(protected_file, fake_file, sizeof(fake_file)) == 0);
    fail_all_allocations = false;

    grCustomEditCardInit();
    CHECK(grCustomEditCardBeginLoad(0));
    fail_all_allocations = true;
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_NO_MEMORY);
    grCustomEditCardShutdown();
    CHECK(outstanding_allocations == 0);
    CHECK(memcmp(protected_file, fake_file, sizeof(fake_file)) == 0);
    fail_all_allocations = false;

    /* The live renderer can consume the contiguous workspace allocation. */
    prior_reclaims = render_cache_reclaims;
    prior_attempts = allocation_attempts;
    render_cache_bytes = TEST_CARD_HEAP_BUDGET;
    CHECK(grCustomEditCardBeginLoad(0));
    CHECK(render_cache_reclaims == prior_reclaims + 1);
    CHECK(allocation_attempts == prior_attempts + 2);
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_OK);
    record = make_record(77.0F);
    CHECK(grCustomEditCardBeginSaveStage(
        0, record.stage_id_hash, &record, 1));
    /* It may refill between BeginSave and Pump. Leave room for CARD workarea
     * only: I/O allocation must reclaim without freeing that first buffer. */
    render_cache_bytes = TEST_CARD_HEAP_BUDGET - allocation_bytes -
                         CARD_WORKAREA_SIZE;
    prior_reclaims = render_cache_reclaims;
    pump_to_completion();
    CHECK(render_cache_reclaims == prior_reclaims + 1);
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_OK);
    CHECK(!freed_while_async_owned);
    CHECK(load_card() == 0);
    CHECK(grCustomEditCardCopyStage(record.stage_id_hash, &loaded, 1) == 1);
    CHECK(loaded.x == 77.0F);

    /* Mount-workarea pressure likewise recovers and preserves pending edits. */
    record.x = 88.0F;
    CHECK(grCustomEditCardBeginSaveStage(
        0, record.stage_id_hash, &record, 1));
    render_cache_bytes = TEST_CARD_HEAP_BUDGET - allocation_bytes;
    prior_reclaims = render_cache_reclaims;
    pump_to_completion();
    CHECK(render_cache_reclaims == prior_reclaims + 1);
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_OK);
    CHECK(load_card() == 0);
    CHECK(grCustomEditCardCopyStage(record.stage_id_hash, &loaded, 1) == 1);
    CHECK(loaded.x == 88.0F);

    /* A truly exhausted heap cannot commit a pending edit or change the card;
     * the caller can retry that same edit after memory pressure is removed. */
    memcpy(protected_file, fake_file, sizeof(fake_file));
    record.x = 99.0F;
    CHECK(grCustomEditCardBeginSaveStage(
        0, record.stage_id_hash, &record, 1));
    fail_all_allocations = true;
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_NO_MEMORY);
    CHECK(memcmp(protected_file, fake_file, sizeof(fake_file)) == 0);
    CHECK(record.x == 99.0F);
    CHECK(grCustomEditCardCopyStage(record.stage_id_hash, &loaded, 1) == 1);
    CHECK(loaded.x == 88.0F);
    fail_all_allocations = false;
    CHECK(grCustomEditCardBeginSaveStage(
        0, record.stage_id_hash, &record, 1));
    pump_to_completion();
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_OK);
    CHECK(load_card() == 0);
    CHECK(grCustomEditCardCopyStage(record.stage_id_hash, &loaded, 1) == 1);
    CHECK(loaded.x == 99.0F);
    grCustomEditCardShutdown();
    CHECK(outstanding_allocations == 0);

    grCustomEditCardInit();
    probe_busy_forever = true;
    CHECK(grCustomEditCardBeginLoad(0));
    for (watchdog_iteration = 0;
         watchdog_iteration + 1U <
         GR_CUSTOM_EDIT_CARD_WATCHDOG_PUMP_LIMIT;
         watchdog_iteration++)
    {
        grCustomEditCardPump();
    }
    CHECK(grCustomEditCardIsBusy());
    grCustomEditCardPump();
    CHECK(!grCustomEditCardIsBusy());
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_TIMEOUT);
    CHECK(grCustomEditCardGetRawCardResult() == CARD_RESULT_BUSY);
    CHECK(!fake_mounted);
    CHECK(!fake_file_open);
    CHECK(outstanding_allocations == 1);
    probe_busy_forever = false;
    grCustomEditCardShutdown();
    CHECK(outstanding_allocations == 0);

    drop_next_mount_callback = true;
    CHECK(grCustomEditCardBeginLoad(0));
    grCustomEditCardPump();
    grCustomEditCardPump();
    CHECK(grCustomEditCardIsBusy());
    CHECK(fake_async_mount_owned);
    CHECK(fake_mounted);
    CHECK(!freed_while_async_owned);
    CHECK(outstanding_allocations == 3);
    CHECK(!grCustomEditCardShutdown());
    CHECK(grCustomEditCardIsBusy());
    CHECK(fake_async_mount_owned);
    CHECK(fake_mounted);
    CHECK(!freed_while_async_owned);
    CHECK(outstanding_allocations == 3);
    CHECK(!grCustomEditCardBeginLoad(0));
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_BUSY);
    CHECK(outstanding_allocations == 3);
    settle_mount();
    /* A regular frame pump must finish teardown, never start a new read. */
    grCustomEditCardPump();
    CHECK(!grCustomEditCardIsBusy());
    CHECK(!fake_async_mount_owned);
    CHECK(!fake_mounted);
    CHECK(!freed_while_async_owned);
    CHECK(outstanding_allocations == 0);

    fake_file_exists = false;
    CHECK(load_card() == 0);
    record = make_record(50.0F);
    drop_next_create_callback = true;
    CHECK(grCustomEditCardBeginSaveStage(
        0, record.stage_id_hash, &record, 1));
    for (watchdog_iteration = 0; watchdog_iteration < 5;
         watchdog_iteration++)
    {
        grCustomEditCardPump();
    }
    CHECK(grCustomEditCardIsBusy());
    CHECK(fake_async_file_operation_owned);
    CHECK(fake_mounted);
    CHECK(fake_file_open);
    CHECK(!freed_while_async_owned);
    CHECK(outstanding_allocations == 3);
    CHECK(!grCustomEditCardShutdown());
    CHECK(grCustomEditCardIsBusy());
    CHECK(fake_async_file_operation_owned);
    CHECK(fake_mounted);
    CHECK(fake_file_open);
    CHECK(!freed_while_async_owned);
    CHECK(outstanding_allocations == 3);
    settle_file_operation(&pending_create_callback);
    grCustomEditCardServiceShutdown();
    CHECK(!grCustomEditCardIsBusy());
    CHECK(!fake_async_file_operation_owned);
    CHECK(!fake_mounted);
    CHECK(!fake_file_open);
    CHECK(!freed_while_async_owned);
    CHECK(outstanding_allocations == 0);

    drop_next_delete_callback = true;
    CHECK(grCustomEditCardBeginEraseAll(0));
    for (watchdog_iteration = 0; watchdog_iteration < 5;
         watchdog_iteration++)
    {
        grCustomEditCardPump();
    }
    CHECK(grCustomEditCardIsBusy());
    CHECK(fake_async_file_operation_owned);
    CHECK(fake_mounted);
    CHECK(!fake_file_open);
    CHECK(!freed_while_async_owned);
    CHECK(outstanding_allocations == 3);
    CHECK(!grCustomEditCardShutdown());
    CHECK(grCustomEditCardIsBusy());
    CHECK(fake_async_file_operation_owned);
    CHECK(fake_mounted);
    CHECK(!freed_while_async_owned);
    CHECK(outstanding_allocations == 3);
    settle_file_operation(&pending_delete_callback);
    grCustomEditCardServiceShutdown();
    CHECK(!grCustomEditCardIsBusy());
    CHECK(!fake_async_file_operation_owned);
    CHECK(!fake_mounted);
    CHECK(!freed_while_async_owned);
    CHECK(outstanding_allocations == 0);

    memset(&external_store, 0, sizeof(external_store));
    loaded = make_record(55.0F);
    CHECK(grCustomEditFormatAppendRecord(&external_store, &loaded) == 0);
    memset(fake_file, 0xFF, sizeof(fake_file));
    CHECK(grCustomEditFormatEncodeBank(
              fake_file, TEST_BANK_SIZE, 1, &external_store) ==
          GR_CUSTOM_EDIT_FORMAT_OK);
    fake_file_exists = true;
    grCustomEditCardInit();
    drop_next_read_callback = true;
    CHECK(grCustomEditCardBeginLoad(0));
    pump_through_watchdog();
    CHECK(grCustomEditCardIsBusy());
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_TIMEOUT);
    CHECK(grCustomEditCardGetRawCardResult() == CARD_RESULT_CANCELED);
    CHECK(cancel_call_count == 1);
    CHECK(cancel_callback_pending);
    CHECK(fake_async_io_owned);
    CHECK(!freed_while_async_owned);
    CHECK(fake_mounted);
    CHECK(fake_file_open);
    CHECK(outstanding_allocations == 3);
    CHECK(!grCustomEditCardShutdown());
    CHECK(grCustomEditCardIsBusy());
    CHECK(fake_async_io_owned);
    CHECK(!freed_while_async_owned);
    CHECK(outstanding_allocations == 3);
    settle_canceled_io();
    grCustomEditCardServiceShutdown();
    CHECK(!grCustomEditCardIsBusy());
    CHECK(!fake_async_io_owned);
    CHECK(!freed_while_async_owned);
    CHECK(!fake_mounted);
    CHECK(!fake_file_open);
    CHECK(outstanding_allocations == 0);

    CHECK(load_card() == 0);
    record = make_record(66.0F);
    drop_next_write_callback = true;
    CHECK(grCustomEditCardBeginSaveStage(
        0, record.stage_id_hash, &record, 1));
    pump_through_watchdog();
    CHECK(grCustomEditCardIsBusy());
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_TIMEOUT);
    CHECK(grCustomEditCardGetRawCardResult() == CARD_RESULT_CANCELED);
    CHECK(cancel_call_count == 2);
    CHECK(cancel_callback_pending);
    CHECK(fake_async_io_owned);
    CHECK(!freed_while_async_owned);
    CHECK(fake_mounted);
    CHECK(fake_file_open);
    CHECK(outstanding_allocations == 3);
    CHECK(!grCustomEditCardShutdown());
    CHECK(grCustomEditCardIsBusy());
    CHECK(fake_async_io_owned);
    CHECK(!freed_while_async_owned);
    CHECK(outstanding_allocations == 3);
    settle_canceled_io();
    grCustomEditCardServiceShutdown();
    CHECK(!grCustomEditCardIsBusy());
    CHECK(!fake_async_io_owned);
    CHECK(!freed_while_async_owned);
    CHECK(!fake_mounted);
    CHECK(!fake_file_open);
    CHECK(outstanding_allocations == 0);

    CHECK(load_card() == 0);
    drop_next_read_callback = true;
    release_next_cancel_without_callback = true;
    CHECK(grCustomEditCardBeginLoad(0));
    pump_through_watchdog();
    CHECK(!grCustomEditCardIsBusy());
    CHECK(grCustomEditCardGetResult() == GR_CUSTOM_EDIT_CARD_TIMEOUT);
    CHECK(grCustomEditCardGetRawCardResult() == CARD_RESULT_READY);
    CHECK(cancel_call_count == 3);
    CHECK(!cancel_callback_pending);
    CHECK(!fake_async_io_owned);
    CHECK(!freed_while_async_owned);
    CHECK(!fake_mounted);
    CHECK(!fake_file_open);
    grCustomEditCardShutdown();
    CHECK(outstanding_allocations == 0);

    /* A scene teardown must poll canceled I/O even without another frame. */
    CHECK(load_card() == 0);
    drop_next_read_callback = true;
    CHECK(grCustomEditCardBeginLoad(0));
    for (watchdog_iteration = 0; watchdog_iteration < 6;
         watchdog_iteration++)
    {
        grCustomEditCardPump();
    }
    CHECK(fake_async_io_owned);
    CHECK(!grCustomEditCardShutdown());
    CHECK(cancel_callback_pending);
    CHECK(outstanding_allocations == 3);
    pending_read_callback = NULL;
    settle_canceled_io();
    CHECK(grCustomEditCardShutdown());
    CHECK(!freed_while_async_owned);
    CHECK(outstanding_allocations == 0);

    /* The heap may be temporarily switched before the owner is destroyed. */
    CHECK(load_card() == 0);
    fake_current_heap = 7;
    CHECK(grCustomEditCardShutdown());
    CHECK(!freed_to_wrong_heap);
    CHECK(outstanding_allocations == 0);
    fake_current_heap = 0;

    puts("grcustomeditcard fault-injection checks passed");
    return 0;
}
"""


class InGameEditCardFormatTests(unittest.TestCase):
    def test_format_and_card_sources_compile_with_strict_host_stubs(self) -> None:
        compiler = shutil.which(os.environ.get("CC", "cc"))
        if compiler is None:
            self.skipTest("a host C compiler is not available")

        with tempfile.TemporaryDirectory() as temporary:
            temp = Path(temporary)
            (temp / "dolphin/card").mkdir(parents=True)
            (temp / "dolphin/os").mkdir(parents=True)
            (temp / "sysdolphin/baselib").mkdir(parents=True)
            (temp / "Runtime").mkdir()
            (temp / "Runtime/platform.h").write_text(PLATFORM_STUB)
            (temp / "dolphin/card.h").write_text(CARD_STUB)
            (temp / "dolphin/card/CARDStat.h").write_text(CARD_STAT_STUB)
            (temp / "dolphin/os/OSAlloc.h").write_text(OSALLOC_STUB)
            (temp / "sysdolphin/baselib/initialize.h").write_text(
                INITIALIZE_STUB
            )
            (temp / "melee/gr").mkdir(parents=True)
            (temp / "melee/gr/grcustomshaperender.h").write_text(SHAPE_RENDER_STUB)
            harness = temp / "format_harness.c"
            harness.write_text(textwrap.dedent(FORMAT_HARNESS))
            executable = temp / "format_harness"

            common = [
                compiler,
                "-std=c99",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-Wno-unknown-pragmas",
                "-DMELEE_STAGE_BUILDER_MOD=1",
                "-I",
                str(temp),
                "-I",
                str(DECOMP / "src"),
            ]
            subprocess.run(
                [
                    *common,
                    str(FORMAT_SOURCE), str(FORMAT_SOURCE.with_name("grcustomeditshape.c")),
                    str(harness),
                    "-o",
                    str(executable),
                ],
                check=True,
                capture_output=True,
                text=True,
            )

            card_harness = temp / "card_harness.c"
            card_harness.write_text(textwrap.dedent(CARD_HARNESS))
            card_executable = temp / "card_harness"
            subprocess.run(
                [
                    *common,
                    str(FORMAT_SOURCE), str(FORMAT_SOURCE.with_name("grcustomeditshape.c")),
                    str(CARD_SOURCE),
                    str(card_harness),
                    "-o",
                    str(card_executable),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            card_completed = subprocess.run(
                [str(card_executable)],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn(
                "grcustomeditcard fault-injection checks passed",
                card_completed.stdout,
            )
            completed = subprocess.run(
                [str(executable)],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn(
                "grcustomeditformat host checks passed", completed.stdout
            )

    def test_card_transport_is_versioned_bounded_and_nonblocking(self) -> None:
        header = CARD_HEADER.read_text()
        source = CARD_SOURCE.read_text()
        format_header = FORMAT_HEADER.read_text()
        game_loop_source = GAME_LOOP_SOURCE.read_text()

        self.assertIn(
            '#define GR_CUSTOM_EDIT_CARD_FILENAME "MeleeStageBuilder"',
            header,
        )
        self.assertIn("GR_CUSTOM_EDIT_CARD_BANK_COUNT 2U", header)
        self.assertIn("GR_CUSTOM_EDIT_CARD_BANK_SECTORS 4U", header)
        self.assertIn("CARDProbeEx(", source)
        self.assertIn("GR_CUSTOM_EDIT_MAX_RECORDS 384U", format_header)
        self.assertIn("GR_CUSTOM_EDIT_MAX_STAGES 32U", format_header)
        self.assertIn("GR_CUSTOM_EDIT_MAX_RECORDS_PER_STAGE 128U", format_header)
        self.assertIn("GR_CUSTOM_EDIT_PROPERTY_DELETED", format_header)
        self.assertIn("CARDMountAsync(", source)
        self.assertIn("CARDGetStatus(", source)
        self.assertNotIn("file_info.length", source)
        self.assertIn("CARDCreateAsync(", source)
        self.assertIn("CARDReadAsync(", source)
        self.assertIn("CARDWriteAsync(", source)
        self.assertIn("CARDDeleteAsync(", source)
        self.assertIn("grCustomEditCardServiceShutdown", header)
        self.assertIn("bool grCustomEditCardInit(void);", header)
        self.assertIn("bool grCustomEditCardShutdown(void);", header)
        self.assertIn("grCustomEditCardShutdownRequested", source)
        self.assertIn("grCustomEditCardOwnsChannelActivity", source)
        self.assertIn(
            "grCustomEditCardServiceShutdown();", game_loop_source
        )
        begin_load = source.index("bool grCustomEditCardBeginLoad")
        begin_save = source.index("bool grCustomEditCardBeginSaveStage")
        load_body = source[begin_load:begin_save]
        self.assertLess(
            load_body.index("grCustomEditCardBeginOperation"),
            load_body.index("memset(grCustomEditCardWorkspace"),
        )
        self.assertIn("OSAllocFromHeap(", source)
        self.assertIn("OSFreeToHeap(", source)
        self.assertIn("GrCustomEditCardWorkspace", source)
        self.assertNotIn("candidate_store", source)
        self.assertNotIn("scratch_store", source)
        self.assertNotRegex(
            source,
            r"static\s+u8\s+grCustomEditCard(?:WorkArea|IoBuffer)\[",
        )
        self.assertNotIn("CARDRead(&", source)
        self.assertNotIn("CARDWrite(&", source)
        self.assertIn("GR_CUSTOM_EDIT_CARD_STATE_MOUNT_WAIT", source)
        self.assertIn("GR_CUSTOM_EDIT_CARD_STATE_WRITE_WAIT", source)


if __name__ == "__main__":
    unittest.main()
