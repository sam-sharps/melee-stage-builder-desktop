#include <arpa/inet.h>
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdatomic.h>
#include <string.h>

#define RING 64
#define REDUNDANCY 32
#include "wire.h"

static struct { bool active, direct, resim; int frame, hs; void* tx_lock; } net;
static struct { bool active; } s_timeline_pause;
static int32_t s_scene_input_limit = INT32_MAX;
static int s_rb_frame = -1, s_remote_have, s_status, s_wrote, s_last_acked;
static int s_red_target, s_loss_pct, s_rb_depth_recent, s_send_frame;
static uint64_t s_last_send_ns, s_send_ns;
static atomic_bool s_want_resend;
static atomic_int s_adv_pub;
static WirePad s_local_ring[RING];
static uint32_t s_ck_ring[RING];
static Packet s_last_pkt;
static bool s_last_valid;
enum { HS_DONE = 1, HS_FAILED, PC_NET_PEER_TIMEOUT };

static bool record_replay_scene_hold(int f) { (void) f; return false; }
static void barrier_raise(int f) { assert(f == net.frame - 1); }
static void pc_log_line(const char* fmt, ...) { (void) fmt; }
void pc_net_disconnect(void) { net.active = false; }
static Hdr hdr(char ch) { return (Hdr){ .magic = ch }; }
static int confirmed_frame(void) { return net.frame - 1; }
static int jitter_us(void) { return 0; }
static uint64_t SDL_GetTicksNS(void) { return 0; }
static void SDL_LockMutex(void* m) { (void) m; }
static void SDL_UnlockMutex(void* m) { (void) m; }
static void direct_hello_locked(uint64_t now) { (void) now; }
static void tx_flush(void) {}
static void rel_service(void) {}
static void send_packet(Packet* p) {
    assert(p->ck_frame <= p->newest);
    assert(!p->count || p->first + p->count - 1 <= p->newest);
}

#define REL_QUEUE 4
#define REL_SEQ_MASK 127
typedef struct { struct { uint8_t type; } q[REL_QUEUE]; int head,n,seq,resends; uint64_t sent_ns; } RelTx;
static RelTx s_rel_tx[2];
static bool pc_net_send_reliable(uint8_t type, const void* payload, int len) {
    assert(type == REL_SCENE && len == sizeof(SceneMsg));
    assert((int) ntohl(((const SceneMsg*)payload)->frame) >= net.frame);
    RelTx* t = &s_rel_tx[1];
    if (t->n == REL_QUEUE) return false;
    t->q[(t->head + t->n++) % REL_QUEUE].type = type;
    return true;
}

#include "scene.c"

int main(int argc, char** argv) {
    assert(argc == 2);
    scene_handoff_reset();
    net.active = true;
    net.frame = 1598;
    /* Leave a non-scene head queued ahead of the exit. */
    s_rel_tx[1].q[0].type = REL_CHAT;
    s_rel_tx[1].n = 1;
    s_last_acked = 1597;
    s_wrote = !strcmp(argv[1], "prefilled") ? 1625 : 1603;
    int expected_exit = s_wrote == 1625 ? 1627 : 1618;
    if (!strcmp(argv[1], "timeout")) {
        assert(pc_net_scene_hold());
        net.frame += SCENE_HOLD_MAX;
        assert(!pc_net_scene_hold() && !net.active && s_status == PC_NET_PEER_TIMEOUT);
        scene_handoff_reset();
        assert(s_scene_input_limit == INT32_MAX);
        return 0;
    }
    SceneMsg remote = {0, htonl(1598)};
    net_scene_rel(&remote, sizeof remote);
    assert(pc_net_scene_hold());
    assert(s_scene_exit_at == expected_exit && s_scene_input_limit >= s_wrote);
    if (!strcmp(argv[1], "reset")) {
        scene_handoff_reset();
        assert(s_scene_input_limit == INT32_MAX && s_scene_exit_local == -1);
        return 0;
    }
    net.frame = expected_exit;
    s_remote_have = net.frame - 1;
    s_wrote = expected_exit + 5;
    assert(!pc_net_scene_hold() && s_scene_seq == 1);
    /* The first peer has left. The second is still waiting for REL_SCENE.
     * Its next lockstep tick must stop before it can miss the agreed exit. */
    send_inputs();
    assert(s_last_pkt.newest == expected_exit - 2 && s_last_pkt.ck_frame == expected_exit - 2);
    assert(pc_net_scene_hold() && s_scene_exit_local == -1); /* immediate following scene */
    on_rel_ack(&(RelAck){ .seq = 0x81 }); /* reordered */
    on_rel_ack(&(RelAck){ .seq = 0x80 }); /* head is chat */
    on_rel_ack(&(RelAck){ .seq = 0x80 }); /* duplicate */
    send_inputs();
    assert(s_last_pkt.newest == expected_exit - 2);
    on_rel_ack(&(RelAck){ .seq = 0x81 }); /* scene ACK */
    send_inputs();
    assert(s_last_pkt.newest == s_wrote && s_last_pkt.ck_frame == net.frame - 1);
    assert(pc_net_scene_hold() && s_scene_exit_local == net.frame && s_scene_seq == 1);
    return 0;
}
