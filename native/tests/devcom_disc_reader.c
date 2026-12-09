// Drive the installed native DVD dispatch and completion code. An open reader
// represents a retained partition mapping. Replacing a live reader fails here
// just as removing its ISO fails on Windows.
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef uint16_t u16;
typedef int32_t s32;
typedef struct { bool open; } DVDFileInfo;
typedef void (*DVDCallback)(s32, DVDFileInfo*);
typedef void (*HSD_DevComCallback)(int, uintptr_t, void*, bool);
typedef struct HSD_DevCom HSD_DevCom;
#include "request.h"

#define DEVCOM_BUF_SIZE 0x80000
#define DEVCOM_CB_ENTER() ((void)0)
#define DEVCOM_CB_LEAVE() ((void)0)
#define HSD_ASSERT(line, expr) assert(expr)
#define PAD_STACK(bytes) ((void)0)
#define MIN(a,b) ((a) < (b) ? (a) : (b))
static bool OSDisableInterrupts(void) { return true; }
static void OSRestoreInterrupts(bool enabled) { (void)enabled; }

static HSD_DevCom *dvdDC, *devComStatus[3], *HSD_DevCom_804D77F0, *HSD_DevCom_804D77FC[2];
static unsigned char HSD_DevCom_804D77F5, HSD_DevCom_804D77F6, HSD_DevCom_804D77F7;
static bool devComRelayBufFlag[2];
static int HSD_DevCom_804D7804;
static char HSD_DevCom_804C6330_bufs[2][16];
static DVDFileInfo fileinfo;
static DVDCallback pending;
static int opens, closes, submissions, notifications;
static bool fail_open, fail_submit;
static bool DVDFastOpen(int entry, DVDFileInfo* file) {
    assert(entry == 8 && !file->open);
    if (fail_open) return false;
    opens++;
    return file->open = true;
}
static bool DVDReadAsyncPrio(DVDFileInfo* file, void* dst, s32 len, s32 offset, DVDCallback cb, int priority) {
    assert(file->open && !pending && len > 0 && offset >= 0 && priority == 2);
    submissions++;
    if (fail_submit) return false;
    pending = cb;
    return true;
}
static void DVDClose(DVDFileInfo* file) {
    assert(file->open);
    file->open = false;
    closes++;
}
static void HSD_DevComUnlink(HSD_DevCom* request) {
    assert(!fileinfo.open && request == devComStatus[0]);
    devComStatus[0] = request->next;
}
static void HSD_DevComARAMWakeUp(void) {}
// This fixture exercises DVD-to-memory (0x21) and DVD-to-buffer (0x22).
#define ARQPostRequest(...) abort()
void HSD_DevComDVDWakeUp(void);
#include "reader.h"

static void complete(bool success) {
    DVDCallback cb = pending;
    assert(cb);
    pending = NULL;
    cb(success ? 1 : -1, &fileinfo);
}
static void notify(int id, uintptr_t args, void* buf, bool canceled) {
    assert(!fileinfo.open && !canceled);
    notifications++;
}

int main(void) {
    HSD_DevCom request = {.file = 8, .size = DEVCOM_BUF_SIZE + 32, .type = 0x21, .callback = notify};
    devComStatus[0] = &request;
    HSD_DevComDVDWakeUp();
    complete(true);                 // recursively submits the next chunk
    assert(fileinfo.open && opens == 2 && closes == 1);
    complete(true);
    assert(notifications == 1 && opens == closes && !devComStatus[0]);

    request = (HSD_DevCom){.file = 8, .size = 64, .type = 0x22, .callback = notify};
    devComStatus[0] = &request;
    devComRelayBufFlag[0] = devComRelayBufFlag[1] = true;
    HSD_DevComDVDWakeUp();           // no relay buffer means no new reader
    assert(!pending && opens == 2 && submissions == 2);
    devComRelayBufFlag[1] = false;
    HSD_DevComDVDWakeUp();
    complete(false);                // asynchronous DVD error
    assert(!pending && !fileinfo.open && opens == closes && notifications == 1);
    assert(HSD_DevCom_804D7804);

    for (int type = 0x21; type <= 0x22; type++) {
        for (int failure = 0; failure != 2; failure++) {
            HSD_DevCom_804D7804 = 0;
            request = (HSD_DevCom){.file = 8, .size = 64, .type = type, .callback = notify};
            devComStatus[0] = &request;
            fail_open = failure == 0;
            fail_submit = failure == 1;
            int prior = opens;
            HSD_DevComDVDWakeUp();
            assert(opens == prior + (fail_submit ? 1 : 0));
            assert(opens == closes && !pending && !fileinfo.open && !HSD_DevCom_804D77F5);
            assert(!devComStatus[0] && HSD_DevCom_804D7804);
        }
    }
    return 0;
}
