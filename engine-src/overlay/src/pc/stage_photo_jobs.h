#pragma once
#include <stdbool.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

void pc_photo_jobs_configure(const char* game, const char* disc, const char* data, const char* cache,
                             const char* profile);
void pc_photo_jobs_picker_drawn(void);
void pc_photo_jobs_enqueue(uint32_t stage, uint16_t index, uint32_t edits, const char* destination);
bool pc_photo_jobs_poll(void);
void pc_photo_jobs_close(void);
void pc_photo_jobs_end_disc(void);
bool pc_photo_job_replays_save(void);
bool pc_photo_job_matches_edits(uint32_t digest);

#ifdef __cplusplus
}
#endif
