#include "pc/match_health.cpp"
#include <cassert>

namespace pc::health {
ProbeResult google_probe(const std::atomic<bool>&, uint16_t, uint64_t&) {
    return ProbeResult::Canceled;
}
}

int main(int argc, char** argv) {
    assert(argc == 2 || argc == 3);
    pc_match_health_set_probe(false);
    pc_match_health_init(argv[1]);
    pc_match_health_set_session(91);
    const auto begin = SDL_GetTicksNS();
    pc_match_health_begin(9, begin);
    pc_match_health_work_interval(begin, begin + 20000000, 19000000, 18000000);
    pc_match_health_end(begin + 1000000000);

    // The earlier match's final packet can arrive during the next game.
    pc_match_health_begin(99, begin + 2000000000);
    PcHealthQualitySnapshot opponent{};
    opponent.session_id = 92;
    opponent.match_id = 10;
    opponent.window = PC_HEALTH_ARCHIVED_MATCH;
    opponent.flags = PC_HEALTH_QUALITY_HAS_DATA | PC_HEALTH_QUALITY_COMPLETED_MATCH |
                     PC_HEALTH_QUALITY_PROBE_ENABLED;
    opponent.computer.frames = 59;
    opponent.computer.late_images = 4;
    opponent.google.attempts = 3;
    opponent.google.successes = 2;
    opponent.google.timeouts = 1;
    auto receive = [&] {
        std::array<uint8_t, PC_MATCH_HEALTH_QUALITY_WIRE_SIZE> packet;
        auto size = encode_quality(opponent, packet.data(), packet.size());
        return pc_match_health_quality_receive(packet.data(), size, SDL_GetTicksNS());
    };
    assert(!receive());
    opponent.session_id = 91;
    assert(receive());
    // A repeated summary in either history window refers to the same match.
    opponent.window = PC_HEALTH_LAST_MATCH;
    assert(receive());
    opponent.computer.late_images = 5;
    assert(receive());
    pc_match_health_end(begin + 3000000000);
    if (argc == 3) {
        for (int n = 2; n < 20; ++n) {
            pc_match_health_begin(100 + n, begin + uint64_t(2*n)*1000000000);
            pc_match_health_end(begin + uint64_t(2*n+1)*1000000000);
            std::this_thread::sleep_for(std::chrono::milliseconds(55));
        }
        opponent.computer.late_images = 6;
        assert(receive());
        pc_match_health_begin(120, begin + 40000000000);
        pc_match_health_end(begin + 41000000000);
    }
    pc_match_health_shutdown();
}
