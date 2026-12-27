#pragma once
#include <stdbool.h>
#ifdef __cplusplus
extern "C" {
#endif
/* Lay the `files` folder beside these stage tables over the asset disc, in
 * place of any folder laid before. Tables without one play the disc as it is.
 * Call only while no game is reading the disc. */
bool pc_stage_files_use(const char* tables_path);
#ifdef __cplusplus
}
#endif
