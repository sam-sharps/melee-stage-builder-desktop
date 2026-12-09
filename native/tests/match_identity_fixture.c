#include <assert.h>
#include <stdint.h>
#include <string.h>

#define MELEE_STAGE_BUILDER_MOD 1
#define GR_CUSTOM_EDIT_NAME_LENGTH 32
typedef uint16_t u16;
typedef struct { char name[40]; } MnCustomStageCatalogEntry;
typedef struct { int unused; } GrCustomMetaHeader;
typedef struct { int stage_name_string; } GrCustomMetaMetadata;
static MnCustomStageCatalogEntry entry;
static uint32_t grCustomStageSelectedLogicalStageId;
static struct { struct { int ckind; } players[2]; } gmVsMelee_StartData;
static int recorded_id;
static const char *recorded_name;
static int Stage_80225194(void) { return 28; }
static int Stage_8022519C(int stage) { return stage; }
static int Stage_IsCustomStageActive(void) { return 0; }
static uint32_t grCustomMetaSelectedStageIdentity(void) { return 0; }
static const GrCustomMetaHeader* grCustomMetaGetActiveStagePackage(void) { return NULL; }
static const GrCustomMetaMetadata* grCustomMetaGetMetadata(const GrCustomMetaHeader* p) { return NULL; }
static const char* grCustomMetaGetStringByOffset(const GrCustomMetaHeader* p, int i) { return NULL; }
static int grCustomEditCardGetStageName(uint32_t id, char* out) { return 0; }
static int mnCustomStageCatalogFind(uint32_t id) { return id == 987 ? 2 : -1; }
static const MnCustomStageCatalogEntry* mnCustomStageCatalogGet(u16 i) { return i == 2 ? &entry : NULL; }
static const char* pc_health_fighter_name(int kind) { return "Fox"; }
static void pc_match_health_set_metadata(int32_t stage, const char* name, int first, const char* a, int second, const char* b) {
    recorded_id = stage;
    recorded_name = name;
}

/* CAPTURE FUNCTIONS */

int main(void) {
    pc_health_capture_identity();
    assert(recorded_id == 28 && strcmp(recorded_name, "Dream Land") == 0);
    grCustomStageSelectedLogicalStageId = 987;
    strcpy(entry.name, "Gerudo Valley");
    pc_health_capture_identity();
    assert(recorded_id == 987 && strcmp(recorded_name, "Gerudo Valley") == 0);
    strcpy(entry.name, "Friend's High Bridge");
    pc_health_capture_identity();
    assert(strcmp(recorded_name, "Friend's High Bridge") == 0);
}
