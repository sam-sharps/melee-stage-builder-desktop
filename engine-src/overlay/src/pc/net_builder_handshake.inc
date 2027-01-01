/* Exchange bounded, validated editor libraries after RULES/READY. The host
 * and guest own independent identifier spaces. Both peers always mount the
 * same owner, including when two local copies happen to have identical IDs. */
enum BuilderHandshakePhase {
    BUILDER_NONE, BUILDER_EXCHANGING, BUILDER_WAIT_GO, BUILDER_SEND_GO,
    BUILDER_WAIT_GO_ACK, BUILDER_SEND_GO_ACK, BUILDER_FINISHED
};
static enum BuilderHandshakePhase s_builder_phase;
static PcBuilderStoreTx s_builder_tx;
static PcBuilderStoreRx s_builder_rx;
static uint64_t s_builder_started_ms;
static uint32_t s_builder_tag;
static int32_t s_builder_start_frame;
static bool s_builder_sent_begin, s_builder_installed, s_builder_sent_ack, s_builder_peer_ack;
static bool s_builder_restore_needed, s_builder_private_lobby;
static int s_builder_owner;
static bool s_builder_has_stages[2];
static uint32_t s_builder_calendar;
static bool s_builder_calendar_ready;

bool pc_net_stage_time_at(int32_t frame, uint32_t* seconds) {
    if (!seconds || !net.active || net.hs != HS_DONE || !s_builder_calendar_ready) return false;
    *seconds = pc_stage_date_advance(s_builder_calendar, (int64_t)frame - s_builder_start_frame);
    return true;
}
bool pc_net_stage_time(uint32_t* seconds) {
    return pc_net_stage_time_at(pc_net_frame(), seconds) || pc_net_record_stage_time(seconds);
}

static uint32_t builder_read32(const uint8_t* p) {
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}
static void builder_write32(uint8_t* p, uint32_t x) {
    p[0]=(uint8_t)(x>>24);p[1]=(uint8_t)(x>>16);p[2]=(uint8_t)(x>>8);p[3]=(uint8_t)x;
}
static void builder_failed(const char* reason) {
    pc_log_line("net: stage library exchange failed: %s", reason);
    net.hs = HS_FAILED;
}
static void builder_reset(void) {
    /* A disconnect can occur in a live match. Its scene still owns the mounted
     * library until the normal return to character select restores local data. */
    s_builder_phase = BUILDER_NONE;
    s_builder_owner = 0;
    memset(s_builder_has_stages, 0, sizeof s_builder_has_stages);
    memset(&s_builder_tx, 0, sizeof s_builder_tx);
    memset(&s_builder_rx, 0, sizeof s_builder_rx);
    s_builder_sent_begin = s_builder_installed = s_builder_sent_ack = s_builder_peer_ack = false;
    s_builder_private_lobby = s_builder_calendar_ready = false;
    s_builder_tag = s_builder_calendar = 0;
    s_builder_start_frame = -1;
    s_builder_started_ms = 0;
}
void pc_net_builder_private_lobby(void) {
    if (s_builder_phase == BUILDER_NONE) s_builder_private_lobby = true;
}
static void builder_authenticated(void) {
    if (!net.direct && !s_builder_private_lobby) { hs_done(); return; }
    if (s_builder_phase != BUILDER_NONE) return;
    if (net.hs == HS_IDLE) s_hs_t0 = SDL_GetTicksNS();
    net.hs = HS_PENDING;
    s_builder_started_ms = SDL_GetTicks();
    s_builder_tag = (uint32_t)(s_nonce_local ^ s_nonce_peer ^ net.session);
    if (!s_builder_tag) s_builder_tag = 1;
    if (net.hs_host) {
        OSCalendarTime now;
        OSTicksToCalendarTime(OSGetTime(), &now);
        PcStageDate date = {(unsigned)now.year, (unsigned)now.mon+1, (unsigned)now.mday,
                            (unsigned)now.hour, (unsigned)now.min, (unsigned)(now.sec>59?59:now.sec)};
        if (!pc_stage_date_encode(date, &s_builder_calendar)) {
            builder_failed("host calendar is out of range"); return;
        }
        s_builder_calendar_ready = true;
    }
    uint32_t size = 0;
    if (!grCustomEditNativeUseShared() ||
        !grCustomEditNativeExportLibrary(s_builder_rx.data, sizeof s_builder_rx.data, &size) ||
        !grCustomEditNativeValidateLibrary(s_builder_rx.data, size, &s_builder_has_stages[net.hs_host ? 0 : 1]) ||
        !pc_builder_store_tx_init(&s_builder_tx, s_builder_rx.data, size, s_builder_tag, s_builder_started_ms)) {
        builder_failed("local editor library is unavailable"); return;
    }
    s_builder_phase = BUILDER_EXCHANGING;
    pc_log_line("net: sharing local stage library (%u bytes)", size);
}
static bool builder_in_progress(void) {
    return s_builder_phase != BUILDER_NONE && s_builder_phase != BUILDER_FINISHED;
}
const char* pc_net_builder_exchange_status(void) {
    if (net.hs != HS_PENDING || !builder_in_progress()) return NULL;
    return s_builder_installed ? "Both stage libraries received. Starting the session..." :
                                 "Sharing both players' saved stages...";
}
int pc_net_builder_library(void) {
    return net.active && net.hs == HS_DONE && s_builder_phase == BUILDER_FINISHED ? s_builder_owner : 0;
}
bool pc_net_builder_has_stages(int owner) {
    return pc_net_builder_library() && (owner == 1 || owner == 2) && s_builder_has_stages[owner-1];
}
static bool builder_is_local_owner(int owner) {
    return owner == (net.hs_host ? 1 : 2);
}
static bool builder_mount_owner(int owner) {
    const bool local = builder_is_local_owner(owner);
    if (!grCustomEditNativeMountLibrary(local ? s_builder_tx.data : s_builder_rx.data,
                                        local ? s_builder_tx.size : s_builder_rx.size)) return false;
    s_builder_owner = owner;
    s_builder_restore_needed = true;
    return true;
}
bool pc_net_builder_select_library(int owner) {
    if (!pc_net_builder_library() || (owner != 1 && owner != 2) || pc_net_resim()) return false;
    if (owner == s_builder_owner) return true;
    /* Preserve any edits made together in this library for the next round.
     * Both session banks are isolated from the original local save. */
    const bool local = builder_is_local_owner(s_builder_owner);
    if (!grCustomEditNativeExportLibrary(local ? s_builder_tx.data : s_builder_rx.data,
            PC_BUILDER_STORE_MAX, local ? &s_builder_tx.size : &s_builder_rx.size)) return false;
    return builder_mount_owner(owner);
}
bool pc_net_builder_authored_stage(uint32_t id) {
    return pc_net_builder_library() && grCustomEditNativeAuthoredStage(id);
}
static void builder_digests(uint8_t out[40]) {
    memcpy(out, net.hs_host ? s_builder_tx.digest : s_builder_rx.digest, 20);
    memcpy(out+20, net.hs_host ? s_builder_rx.digest : s_builder_tx.digest, 20);
}
static void builder_finish_receive(void) {
    if (!pc_builder_store_rx_complete(&s_builder_rx)) return;
    if (!grCustomEditNativeValidateLibrary(s_builder_rx.data, s_builder_rx.size, &s_builder_has_stages[net.hs_host ? 1 : 0]) || !builder_mount_owner(1)) {
        builder_failed("peer stage library did not validate"); return;
    }
    s_builder_installed = true;
    pc_log_line("net: both stage libraries validated (host %u bytes, guest %u bytes)",
        net.hs_host ? s_builder_tx.size : s_builder_rx.size,
        net.hs_host ? s_builder_rx.size : s_builder_tx.size);
}
static void builder_poll(void) {
    if (net.hs != HS_PENDING || !builder_in_progress()) return;
    if (pc_builder_store_expired(s_builder_started_ms, SDL_GetTicks())) {
        builder_failed("transfer timed out"); return;
    }
    uint8_t packet[PC_BUILDER_STORE_PACKET];
    if (s_builder_phase == BUILDER_EXCHANGING) {
        /* Guest starts only after the host's BEGIN. Its READY can arrive at
         * the host between polls; the ordered first header acknowledges it. */
        if (!s_builder_sent_begin) {
            if (!net.hs_host && !s_builder_rx.initialized) return;
            builder_write32(packet, s_builder_tag);
            builder_write32(packet+4, s_builder_tx.size);
            memcpy(packet+8, s_builder_tx.digest, 20);
            builder_write32(packet+28, net.hs_host ? s_builder_calendar : 0);
            if (!pc_net_send_reliable(REL_BUILDER_BEGIN, packet, 32)) return;
            s_builder_sent_begin = true;
        }
        size_t length;
        while ((length = pc_builder_store_tx_next(&s_builder_tx, packet, sizeof packet)) != 0) {
            if (!pc_net_send_reliable(REL_BUILDER_CHUNK, packet, (int)length)) return;
            if (!pc_builder_store_tx_advance(&s_builder_tx)) { builder_failed("sender range"); return; }
        }
        if (!s_builder_installed) return;
        if (!s_builder_sent_ack) {
            builder_write32(packet, s_builder_tag);
            builder_digests(packet+4);
            if (!pc_net_send_reliable(REL_BUILDER_ACK, packet, 44)) return;
            s_builder_sent_ack = true;
        }
        if (!s_builder_peer_ack) return;
        s_builder_phase = net.hs_host ? BUILDER_SEND_GO : BUILDER_WAIT_GO;
    }
    if (s_builder_phase == BUILDER_SEND_GO || s_builder_phase == BUILDER_SEND_GO_ACK) {
        bool host = s_builder_phase == BUILDER_SEND_GO;
        int32_t start = host ? net.tick_frame + hs_lead() : s_builder_start_frame;
        if (start <= net.tick_frame) { builder_failed("start acknowledgement expired"); return; }
        builder_write32(packet, s_builder_tag);
        builder_write32(packet+4, (uint32_t)start);
        builder_digests(packet+8);
        if (pc_net_send_reliable(host ? REL_BUILDER_GO : REL_BUILDER_GO_ACK, packet, 48)) {
            net.start_frame = s_builder_start_frame = start;
            s_builder_phase = host ? BUILDER_WAIT_GO_ACK : BUILDER_FINISHED;
            if (!host) hs_done();
        }
    }
}
static void builder_message(uint8_t type, const uint8_t* payload, int len) {
    if (net.hs != HS_PENDING || !s_nonce_peer || !net_key_ready() || !builder_in_progress()) return;
    if (!payload || len < 4 || builder_read32(payload) != s_builder_tag) {
        builder_failed("invalid library message"); return;
    }
    if (type == REL_BUILDER_BEGIN) {
        if (s_builder_phase != BUILDER_EXCHANGING || s_builder_rx.initialized || len != 32 ||
            (net.hs_host && builder_read32(payload+28) != 0) ||
            !pc_builder_store_rx_init(&s_builder_rx, builder_read32(payload+4), payload+8,
                                      s_builder_tag, SDL_GetTicks())) {
            builder_failed("invalid library header"); return;
        }
        if (!net.hs_host) {
            s_builder_calendar = builder_read32(payload+28);
            s_builder_calendar_ready = true;
        }
        builder_finish_receive();
    } else if (type == REL_BUILDER_CHUNK) {
        if (s_builder_phase != BUILDER_EXCHANGING || !s_builder_rx.initialized || s_builder_installed) {
            builder_failed("unexpected library chunk"); return;
        }
        PcBuilderStoreResult result = pc_builder_store_rx_receive(&s_builder_rx, payload, (size_t)len, SDL_GetTicks());
        if (result >= PC_BUILDER_STORE_INVALID) { builder_failed("invalid or damaged library chunk"); return; }
        builder_finish_receive();
    } else {
        uint8_t digests[40];
        builder_digests(digests);
        if (type == REL_BUILDER_ACK) {
            if (s_builder_phase != BUILDER_EXCHANGING || !s_builder_installed || s_builder_peer_ack ||
                len != 44 || memcmp(payload+4, digests, 40)) { builder_failed("library acknowledgement mismatch"); return; }
            s_builder_peer_ack = true;
            /* An immediately following GO can be dispatched by the same socket
             * poll before builder_poll runs. Both sides already sent their ACK. */
            if (s_builder_sent_ack && !net.hs_host) s_builder_phase = BUILDER_WAIT_GO;
        } else if (type == REL_BUILDER_GO || type == REL_BUILDER_GO_ACK) {
            bool ack = type == REL_BUILDER_GO_ACK;
            int32_t start = len == 48 ? (int32_t)builder_read32(payload+4) : -1;
            if (net.hs_host != ack || s_builder_phase != (ack ? BUILDER_WAIT_GO_ACK : BUILDER_WAIT_GO) ||
                len != 48 || memcmp(payload+8, digests, 40) || start <= net.tick_frame ||
                (int64_t)start - net.tick_frame > RING*4 || (ack && start != s_builder_start_frame)) {
                builder_failed("invalid shared start"); return;
            }
            net.start_frame = s_builder_start_frame = start;
            s_builder_phase = ack ? BUILDER_FINISHED : BUILDER_SEND_GO_ACK;
            if (ack) hs_done();
        }
    }
}

void pc_net_builder_restore_local(void) {
    if (!net.active && s_builder_restore_needed && !pc_net_resim() && grCustomEditNativeUseLocal()) {
        s_builder_restore_needed = false;
        pc_log_line("net: restored local editor library after shared session");
    }
}
