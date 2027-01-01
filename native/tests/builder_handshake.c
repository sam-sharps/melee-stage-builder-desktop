/* Drive two copies of the production stage-library handshake with queued
 * messages. */
#include "pc/net_builder_store.h"
#include "pc/net_dht.h"
#include "pc/stage_calendar.h"
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#ifdef __APPLE__
#include <CommonCrypto/CommonDigest.h>
#else
#include <openssl/sha.h>
#endif

void pc_dht_sha1(const void *bytes, size_t size, unsigned char out[20]) {
#ifdef __APPLE__
  CC_SHA1(bytes, (CC_LONG)size, out);
#else
  SHA1(bytes, size, out);
#endif
}
#define HS_IDLE 0
#define HS_PENDING 1
#define HS_DONE 2
#define HS_FAILED 3
#define RING 64
#define REL_BUILDER_BEGIN 3
#define REL_BUILDER_CHUNK 4
#define REL_BUILDER_ACK 5
#define REL_BUILDER_GO 6
#define REL_BUILDER_GO_ACK 7
static struct {
  int hs;
  bool direct, hs_host, active;
  uint32_t session;
  int32_t tick_frame, start_frame;
} net;
typedef struct {
  int year, mon, mday, hour, min, sec;
} OSCalendarTime;
static int64_t OSGetTime(void) { return 0; }
static void OSTicksToCalendarTime(int64_t t, OSCalendarTime *d) {
  (void)t;
  *d = (OSCalendarTime){2026, 11, 31, 23, 59, 59};
}
static int32_t pc_net_frame(void) { return net.tick_frame; }
static bool pc_net_record_stage_time(uint32_t *s) {
  (void)s;
  return false;
}
static uint64_t s_nonce_local, s_nonce_peer, clock_ms, s_hs_t0;
static unsigned char local_store[65536], imported[65536];
static uint32_t local_size, imported_size;
static int imports, import_allowed = 1, keyed = 1, queue_capacity = 4, restores;
typedef struct {
  uint8_t type;
  int len;
  uint8_t bytes[256];
} Msg;
static Msg messages[16];
static int head, count;
static uint64_t SDL_GetTicks(void) { return clock_ms; }
static uint64_t SDL_GetTicksNS(void) { return clock_ms * 1000000; }
static int32_t hs_lead(void) { return 120; }
static void hs_done(void) { net.hs = HS_DONE; }
static bool net_key_ready(void) { return keyed; }
static bool pc_net_resim(void) { return false; }
static void pc_log_line(const char *f, ...) { (void)f; }
static bool mounted;
static bool grCustomEditNativeUseLocal(void) {
  restores++;
  mounted = false;
  return true;
}
static bool grCustomEditNativeUseShared(void) {
  return grCustomEditNativeUseLocal();
}
static bool grCustomEditNativeExportLibrary(uint8_t *out, uint32_t capacity,
                                            uint32_t *size) {
  *size = mounted ? imported_size : local_size;
  if (capacity < *size)
    return false;
  memcpy(out, mounted ? imported : local_store, *size);
  return true;
}
static bool grCustomEditNativeValidateLibrary(const uint8_t *bytes,
                                              uint32_t size, bool *has_stages) {
  if (has_stages)
    *has_stages = size != 0;
  return import_allowed && (!size || (bytes && size >= 64 && size <= 32768));
}
static bool grCustomEditNativeMountLibrary(const uint8_t *bytes,
                                           uint32_t size) {
  if (!grCustomEditNativeValidateLibrary(bytes, size, NULL))
    return false;
  memset(imported, 0, sizeof imported);
  memcpy(imported, bytes, size);
  mounted = true;
  imported_size = size;
  imports++;
  return true;
}
static bool grCustomEditNativeAuthoredStage(uint32_t id) {
  return mounted && imported_size && id == 1;
}
static bool pc_net_send_reliable(uint8_t type, const void *data, int len) {
  if (count >= queue_capacity)
    return false;
  Msg *m = &messages[(head + count) % 16];
  m->type = type;
  m->len = len;
  memcpy(m->bytes, data, len);
  count++;
  return true;
}
#include "pc/net_builder_handshake.inc"
void fixture_init(int host, int size, int seed) {
  memset(&net, 0, sizeof net);
  net.hs = HS_PENDING;
  net.direct = true;
  net.hs_host = host;
  net.active = true;
  net.session = 345;
  s_nonce_local = host ? 123 : 456;
  s_nonce_peer = host ? 456 : 123;
  clock_ms = 0;
  net.start_frame = 120;
  s_builder_restore_needed = false;
  builder_reset();
  local_size = size;
  imports = 0;
  imported_size = 0;
  head = count = 0;
  queue_capacity = 4;
  import_allowed = keyed = 1;
  restores = 0;
  for (int i = 0; i < 65536; i++)
    local_store[i] = (uint8_t)(i * 19 + seed);
  builder_authenticated();
}
void fixture_tick(int frame, uint64_t ms) {
  net.tick_frame = frame;
  clock_ms = ms;
  builder_poll();
}
int fixture_pop(uint8_t *type, uint8_t *data) {
  if (!count)
    return -1;
  Msg *m = &messages[head];
  *type = m->type;
  memcpy(data, m->bytes, m->len);
  head = (head + 1) % 16;
  count--;
  return m->len;
}
void fixture_receive(uint8_t type, const uint8_t *data, int len) {
  builder_message(type, data, len);
}
int fixture_state(void) { return net.hs; }
int fixture_start(void) { return net.start_frame; }
int fixture_imports(void) { return imports; }
unsigned fixture_imported(int n) { return imported[n]; }
unsigned fixture_local(int n) { return local_store[n]; }
void fixture_queue(int n) { queue_capacity = n; }
void fixture_early_guest(void) {
  net.hs = HS_IDLE;
  builder_reset();
  builder_authenticated();
}
void fixture_disconnect(void) {
  net.active = false;
  builder_reset();
  pc_net_builder_restore_local();
}
int fixture_mounted(void) { return mounted; }
void fixture_edit(int n, uint8_t value) { imported[n] = value; }
void fixture_lobby(int consent) {
  net.direct = false;
  net.hs = HS_PENDING;
  builder_reset();
  if (consent)
    pc_net_builder_private_lobby();
  builder_authenticated();
}

void fixture_import_allowed(int n) { import_allowed = n; }
void fixture_keyed(int n) { keyed = n; }
