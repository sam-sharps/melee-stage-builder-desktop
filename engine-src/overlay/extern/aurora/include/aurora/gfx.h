#ifndef AURORA_GFX_H
#define AURORA_GFX_H

#ifdef __cplusplus
#include <cstdint>

extern "C" {
#else
#include "stdint.h"
#endif

#if !defined(NDEBUG) && !defined(AURORA_GFX_DEBUG_GROUPS)
#define AURORA_GFX_DEBUG_GROUPS
#endif

void push_debug_group(const char* label);
void pop_debug_group();

typedef struct {
  uint32_t queuedPipelines;
  uint32_t createdPipelines;
  uint32_t drawCallCount;
  uint32_t mergedDrawCallCount;
  uint32_t lastVertSize;
  uint32_t lastUniformSize;
  uint32_t lastIndexSize;
  uint32_t lastStorageSize;
  uint32_t lastTextureUploadSize;
} AuroraStats;

/* Called once after readback with borrowed, top-down RGBA/BGRA pixels.
 * A null pointer signals a failed read. The callback can run off-thread. */
typedef void (*AuroraScenePixels)(const uint8_t*, uint32_t width, uint32_t height,
                                  uint32_t row_bytes, bool bgra, void* user);
bool aurora_read_scene(AuroraScenePixels callback, void* user);
const AuroraStats* aurora_get_stats();
float aurora_get_fps();

void aurora_enable_vsync(bool enabled);
bool aurora_vsync_enabled(void);
/* Reserve host chrome above the game without changing its aspect or pacing.
 * Pixel units in the existing UI presentation viewport; zero restores it. */
void aurora_set_host_top_inset(float pixels);

/* Blocks up to max_wait_ms while queued pipelines compile -- without worker
 * threads, compiles them on the calling thread for about that long instead --
 * and returns how many are still pending. A load screen can spend its idle
 * time here so known pipeline configs become compiled PSOs before a match,
 * not during. */
uint32_t aurora_wait_pipelines(uint32_t max_wait_ms);
typedef enum {
  AURORA_SHADER_PREPARATION_STANDARD,
  AURORA_SHADER_PREPARATION_FIRST_TIME,
  AURORA_SHADER_PREPARATION_RESTORE
} AuroraShaderPreparation;
AuroraShaderPreparation aurora_shader_preparation(void);
/* Android match history only prioritizes configurations already accepted by
 * this device. Zero clears the context. Budget may overrun by one compile. */
uint32_t aurora_set_pipeline_scene(uint64_t scene_id, uint32_t max_wait_ms);
/* A local editor can re-create its last stage in the background at Home. */
void aurora_prefetch_editor_scene(uint64_t scene_id);
uint32_t aurora_pending_editor_pipelines(void);
uint32_t aurora_set_editor_pipeline_scene(uint64_t scene_id, uint32_t max_wait_ms);

#ifdef __cplusplus
}
#endif

#endif
