// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <algorithm>
#include <charconv>
#include <cstdint>
#include <sstream>
#include <string>
#include <vector>

namespace stage_studio {
enum class SetupState { Working, Ready, Warning, Error, ChooseIso };

struct SetupProgress {
    std::string phase, item, unit;
    std::vector<std::string> issues;
    SetupState state = SetupState::Working;
    uint64_t completed = 0, total = 0;
};

inline SetupProgress parse_setup_progress(const std::string& report, int exit_code = -1) {
    std::istringstream input(report);
    auto line = [&] {
        std::string value;
        std::getline(input, value);
        if (!value.empty() && value.back() == '\r') value.pop_back();
        return value;
    };
    auto count = [&] {
        auto value = line();
        uint64_t number = 0;
        const auto end = value.data() + value.size();
        auto parsed = std::from_chars(value.data(), end, number);
        return parsed.ec == std::errc{} && parsed.ptr == end ? number : uint64_t(0);
    };
    SetupProgress p;
    p.phase = line(); // Older Studio helpers report only this first line.
    const auto state = line();
    p.completed = count();
    p.total = count();
    p.completed = std::min(p.completed, p.total);
    p.unit = line();
    p.item = line();
    while (input.good()) {
        auto issue = line();
        if (!issue.empty()) p.issues.push_back(std::move(issue));
    }
    if (exit_code == 2) p.state = SetupState::ChooseIso;
    else if (exit_code > 0 || state == "error") p.state = SetupState::Error;
    else if (state == "warning") p.state = SetupState::Warning;
    else if (exit_code == 0 || state == "ready") p.state = SetupState::Ready;
    if (p.state == SetupState::Error && (p.phase.empty() || state == "working")) {
        p.phase = "Setup stopped";
        p.issues.emplace_back("Retry setup. If it stops again, check studio-action.log in your profile.");
    }
    if (p.phase.empty())
        p.phase = p.state == SetupState::Ready ? "Stages are ready." : "Looking for your Melee ISO…";
    return p;
}

inline std::string transfer_size(uint64_t bytes) {
    constexpr uint64_t mib = 1024 * 1024;
    if (bytes < mib) return std::to_string(bytes / 1024) + " KiB";
    return std::to_string(bytes / mib) + "." + std::to_string((bytes % mib) * 10 / mib) + " MiB";
}

inline std::string setup_measure(const SetupProgress& p) {
    if (!p.total) return {};
    if (p.unit == "bytes") return transfer_size(p.completed) + " / " + transfer_size(p.total);
    return std::to_string(p.completed) + " / " + std::to_string(p.total) +
        (p.unit.empty() ? "" : " " + p.unit);
}
} // namespace stage_studio
