/* SPDX-License-Identifier: GPL-3.0-or-later */
#pragma once
#include <aurora/aurora.h>
#ifdef __cplusplus
extern "C" {
#endif
void pc_launcher_configure(AuroraConfig* config);
bool pc_launcher_open_asset_argument(const char* path);
/* 1: disc opened, 0: user quit, -1: launcher initialization failed. */
int pc_launcher_run(const char* command_line_disc, SDL_Window* window);
typedef struct PcStageTest { unsigned char record[20]; } PcStageTest;
bool pc_read_stage_test(const char* path, PcStageTest* test);
void pc_apply_stage_test(const PcStageTest* test);
void pc_launcher_close(void);
bool pc_studio_return_requested(void);
bool pc_studio_request_return(void);
/* Called at a native mode boundary with the previous match torn down. */
bool pc_studio_run_editor(void);
void pc_suspend_game_frame(void);
void pc_resume_game_frame(void);
void pc_menu_init(SDL_Window* window);
void pc_menu_update(void);
void pc_menu_toggle(void);
/* Host-only presentation during a parked network wait; never advances Melee. */
void pc_menu_connection_wait(bool waiting);
union SDL_Event;
/* True means a host shortcut consumed the event before the virtual pad. */
bool pc_menu_event(const union SDL_Event* event);
bool pc_menu_is_open(void);
/* Desktop return-to-Connect child waits until its old session has exited. */
bool pc_launcher_process_arguments(int argc, char* argv[]);
bool pc_launcher_returning_to_connect(void);
bool pc_launcher_restarting(void);
/* Friend's connect code, persisted; written by the in-game Direct Connect
 * entry as well as the launcher and F1 menu fields. */
void pc_set_net_target(const char* code);
void pc_remember_editor_graphics(uint64_t scene);
#ifdef __cplusplus
}
#endif
