"""Keep a delayed friend's report with its original match after a rematch."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.fixture(scope="module")
def report_binary(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("compile-native-reports")
    compiler = shutil.which('c++') or shutil.which('g++')
    if not compiler:
        pytest.skip('A C++20 compiler is required for the native match report')
    include = tmp_path / 'SDL3'
    include.mkdir()
    (include / 'SDL_thread.h').write_text(
        'constexpr int SDL_THREAD_PRIORITY_LOW = 0;\ninline void SDL_SetCurrentThreadPriority(int) {}\n')
    (include / 'SDL_timer.h').write_text(
        '#include <chrono>\n#include <cstdint>\ninline uint64_t SDL_GetTicksNS() {\n'
        '  return std::chrono::duration_cast<std::chrono::nanoseconds>('
        'std::chrono::steady_clock::now().time_since_epoch()).count();\n}\n')
    source = Path(__file__).resolve().parents[2] / 'engine-src/overlay/src'
    binary = tmp_path / 'report-test.exe'
    subprocess.run([compiler, '-std=c++20', '-pthread', '-I', str(source), '-I', str(tmp_path),
                    str(Path(__file__).with_name('match_health_reports.cpp')), '-o', str(binary)], check=True)
    return binary


def test_archived_match_writes_local_and_peer_observations(report_binary, tmp_path):
    subprocess.run([report_binary, tmp_path], check=True, timeout=10)
    reports = [json.loads(p.read_bytes()) for p in (tmp_path / 'diagnostics').glob('*.json')]
    assert len(reports) == 2
    first, second = sorted(reports, key=lambda report: report['match_id'])
    assert first['quality']['computer_cpu_overruns'] == 1
    assert first['quality']['computer_late_images'] == 0
    peer = first['peer_quality']
    assert (peer['session_id'], peer['match_id']) == (91, 10)
    assert peer['computer_late_images'] == 5
    assert (peer['google_attempts'], peer['google_successes'], peer['google_timeouts']) == (3, 2, 1)
    assert second['match_id'] == 100
    assert second['peer_quality'] is None


def test_late_opponent_update_cannot_displace_a_newer_match(report_binary, tmp_path):
    subprocess.run([report_binary, tmp_path, 'retention'], check=True, timeout=10)
    retained = {json.loads(p.read_bytes())['match_id'] for p in (tmp_path / 'diagnostics').glob('*.json')}
    assert retained == {100, *range(103, 122)}
