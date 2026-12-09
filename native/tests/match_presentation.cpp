#include "launcher_data.hpp"
#include "quality_ui.hpp"
#include <cassert>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <sstream>

namespace launcher {
// PREFERENCE FUNCTIONS
}

int main(int argc, char** argv) {
    assert(argc == 2);
    const auto fresh = launcher::load_preferences(argv[1]);
    assert(!fresh.match_health_hud && !fresh.connection_quality_hud && !fresh.fps && fresh.google_probe);
    std::ofstream(argv[1]) << "match_health_hud 1\nconnection_quality_hud 1\ngoogle_probe 0\n";
    const auto legacy = launcher::load_preferences(argv[1]);
    assert(!legacy.match_health_hud && !legacy.connection_quality_hud && !legacy.google_probe);
    std::ofstream(argv[1]) << "show_live_frame_counters 1\nshow_live_quality_panel 1\n";
    const auto opted_in = launcher::load_preferences(argv[1]);
    assert(opted_in.match_health_hud && opted_in.connection_quality_hud);

    PcHealthQualitySnapshot local{}, peer{};
    local.flags = peer.flags = PC_HEALTH_QUALITY_HAS_DATA | PC_HEALTH_QUALITY_COMPLETED_MATCH;
    local.computer.frames = peer.computer.frames = 600;
    peer.computer.late_images = 3;
    peer.computer.cpu_overruns = 2;
    local.network.spike_seconds = 1;
    local.google.spikes = 1;
    auto report = quality_ui::make(local, peer, true, 0).frame_report;
    assert(report.find("You — 0 late presentations") != std::string::npos);
    assert(report.find("Friend — 3 late presentations") != std::string::npos);
    assert(report.find("friend's computer exceeded its CPU") != std::string::npos);
    assert(report.find("Your independent internet check also spiked") != std::string::npos);
    report = quality_ui::make(local, peer, false, 0).frame_report;
    assert(report.find("Friend — no frame timing") != std::string::npos);
    assert(report.find("friend's computer exceeded") == std::string::npos);
}
