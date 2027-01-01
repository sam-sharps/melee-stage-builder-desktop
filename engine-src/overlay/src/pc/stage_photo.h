#pragma once
#include <stddef.h>
#include <stdbool.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
enum { PC_PHOTO_NONE, PC_PHOTO_FRAMED, PC_PHOTO_CURRENT };
void pc_stage_photo_request(void);
void pc_stage_photo_poll(void);
bool pc_stage_photo_take_save_request(void);
void pc_stage_photo_after_save(bool saved);
/* Once per photo asked for while editing: positive when it was saved. */
int pc_stage_photo_take_editor_result(void);
typedef struct PcStagePhotoPose {
    float eye[3], interest[3], up[3], fov;
    bool available;
} PcStagePhotoPose;
/* Host-owned data stays outside the game's snapshotted sections. */
extern PcStagePhotoPose pc_stage_photo_pose;
extern bool pcStagePhotoRendering;
void pc_stage_photo_remember_camera(void);
void pc_stage_photo_forget_camera(void);
bool pc_stage_photo_needs_scene(uint32_t generation);
void pc_stage_photo_scene_reset(void);
void pc_stage_photo_applied_revision(uint32_t id, uint32_t digest);
int pc_stage_photo_prepare(uint32_t id, uint32_t base, const uint8_t sha[20], uint32_t generation, int editing);
void pc_stage_photo_read(void);
bool pc_stage_photo_load(uint32_t id, uint32_t base, const uint8_t sha[20], uint32_t digest, uint16_t package_index,
                         void* tiled, unsigned width, unsigned height);
typedef bool (*PcStagePhotoLoader)(uint16_t package, uint32_t stage, uint16_t* pixels);
const uint16_t* pc_stage_photo_texture(uint16_t package, uint32_t stage, uint32_t generation, PcStagePhotoLoader);
void pc_stage_photo_cache_reset(void);
/* Working memory that rollback never saves or restores. */
void* pc_stage_photo_scratch(size_t size);
bool pc_net_active(void);
#ifdef __cplusplus
}
#endif
