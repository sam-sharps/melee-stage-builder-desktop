#!/usr/bin/env -S uv run python
"""Prepare and run isolated, source-symbol-watched stage character probes.

The prepare command never starts Dolphin. Run needs an explicit isolated runtime
and records read-only native MemoryWatcher samples alongside the normal harness.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import socket
import shutil
import struct
import tempfile
import threading
import time

try:
    from . import dolphin_agent as agent, run_meta_stage_runtime_catalog as catalog
except ImportError:
    import dolphin_agent as agent
    import run_meta_stage_runtime_catalog as catalog


WATCHES = {
    "grCustomMetaRuntimeStageActive": ("stage_active", "u8"),
    "grCustomMetaRuntimeMotionFrame": ("motion_frame", "u16"),
    "grCustomMetaRuntimeActorCount": ("actor_count", "u16"),
    "grCustomMetaRuntimeWhispyCount": ("whispy_count", "u16"),
    "grCustomMetaRuntimeTornadoCount": ("tornado_count", "u16"),
    "grCustomMetaRuntimeWhispyWind": ("whispy_wind", "f32"),
    "grCustomMetaRuntimeTornadoWindContacts": ("tornado_wind_contacts", "u32"),
    "grCustomMetaRuntimeTornadoHits": ("tornado_hits", "u32"),
}


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n")


def prepare(args):
    summary, manifest = read(args.build_summary), read(args.package_manifest)
    stages = [s for s in summary["stages"] if s["id"] == args.stage]
    if len(stages) != 1:
        raise ValueError("stage ID must uniquely match the exact build summary")
    stage = stages[0]
    slots, _ = catalog.installed_sss_slot_map(manifest, summary)
    entries = catalog.catalog_logical_entries(manifest)
    slot = slots[stage["index"]]
    positions = [i for i, row in enumerate(entries) if row["asset"] == slot]
    if len(positions) != 1:
        raise ValueError("actor proof stage must have one installed logical tile")
    logical = positions[0]
    visible = min(24, len(entries) - logical // 24 * 24)
    out = args.output.resolve()
    shots = out / "screenshots"
    shots.mkdir(parents=True, exist_ok=True)
    scenario = catalog.scenario_for_stage(stage, bundle=args.bundle.resolve(),
        build_summary=args.build_summary.resolve(), screenshot_dir=shots,
        timeout_seconds=180, visible_count=visible, metadata_visible_count=visible,
        sss_slot_index=slot, populate_sss=False, menu_mode="vs", catalog_grid=True,
        logical_index=logical)
    scenario["description"] = (
        "Source-symbol-watched actor proof on the exact installed package. Cold VS CSS/SSS "
        "controller navigation; no bundle, editor state or scene injection. Optional fighter "
        "teleports exercise the declared tornado contact point. Screenshots require visual review.")
    scenario["boot"] = {"fresh_stage_editor_card": True,
                        "visual_keepalive_interval_frames": 60}
    actions = scenario["actions"] = [a for a in scenario["actions"] if a["type"] != "stop"]
    playing = {"kind": "meta_stage.runtime", "where": {
        "active": True, "selected_stage_index": stage["index"], "package_header_valid": True}}
    for frame in (60, 240, 360, 780, 960, 1080, 1500):
        actions.append({"id": f"actors-frame-{frame}", "type": "screenshot",
            "at": {**playing, "after_frames": frame},
            "path": str(shots / f"actors-{frame:04d}.png")})
    if args.tornado_x is not None:
        if args.tornado_y is None:
            raise ValueError("--tornado-x requires --tornado-y")
        for frame in (180, 360, 540, 720, 900, 1080):
            name = f"tornado-contact-{frame}"
            actions.append({"id": name, "type": "fighter_teleport",
                "at": {**playing, "after_frames": frame}, "port": 1,
                "x": args.tornado_x, "y": args.tornado_y,
                "clear_velocity": True, "set_air": True})
            actions.append({"id": name + "-shot", "type": "screenshot",
                "at": {"kind": "fighter.teleported", "where": {"action_id": name},
                       "after_frames": 12}, "path": str(shots / (name + ".png"))})
    actions.extend([
        {"id": "actors-stop", "type": "stop", "at": {**playing, "after_frames": 1560}},
        {"id": "actors-failsafe", "type": "stop", "at": {"frame": 8000}},
    ])
    agent.validate_scenario(scenario)
    write(out / "scenario.json", scenario)
    write(out / "plan.json", {"schema": "melee.stage_actor_probe/v1", "stage_id": args.stage,
        "stage_index": stage["index"], "iso_sha1": manifest["output_iso_file"]["sha1"],
        "build_summary": str(args.build_summary.resolve()),
        "package_manifest": str(args.package_manifest.resolve()),
        "scenario": str(out / "scenario.json"), "watches": WATCHES,
        "tornado_contact": None if args.tornado_x is None else [args.tornado_x, args.tornado_y]})
    print(out / "scenario.json")


def watch_layout(offsets):
    layout = {}
    for symbol, (name, kind) in WATCHES.items():
        info = offsets["symbols"][symbol]
        address = info["address"]
        if isinstance(address, str):
            address = int(address, 0)
        # The native watcher reads a big-endian word from the exact address;
        # exported halfwords occupy its upper half even when not word-aligned.
        layout[f"{address:x}"] = {"symbol": symbol, "name": name, "kind": kind}
    return layout


def decode_watch(word, kind):
    if kind == "u8":
        return word >> 24
    if kind == "u16":
        return word >> 16
    if kind == "f32":
        return struct.unpack(">f", word.to_bytes(4, "big"))[0]
    return word


def run(args):
    runtime = args.runtime.resolve()
    if runtime == agent.runtime_root(agent.repo_root()).resolve():
        raise ValueError("Use a new isolated proof runtime, not the project's interactive runtime")
    runtime.mkdir(parents=True, exist_ok=True)
    if args.game_card:
        card_folder = runtime / "dolphin-user/GC/USA/Card A"
        card_folder.mkdir(parents=True, exist_ok=True)
        destination = card_folder / args.game_card.name
        if destination.exists():
            raise ValueError("Refusing to overwrite an existing isolated Game Data card")
        shutil.copy2(args.game_card, destination)
    offsets = read(args.offsets)
    layout = watch_layout(offsets)
    # Darwin's sockaddr_un path is short. The retained runtime lives in the
    # project; only this temporary alias and the socket endpoint use /tmp.
    alias = Path(tempfile.mkdtemp(prefix="msb-actors-", dir="/tmp"))
    short_runtime = alias / "r"
    short_runtime.symlink_to(runtime, target_is_directory=True)
    folder = short_runtime / "dolphin-user/MemoryWatcher"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "Locations.txt").write_text("\n".join(layout) + "\n")
    socket_path = folder / "MemoryWatcher"
    if socket_path.exists():
        raise ValueError(f"Refusing to replace existing watcher socket: {socket_path}")
    receiver = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    receiver.bind(str(socket_path))
    receiver.settimeout(.2)
    done = threading.Event()
    started_ns = time.monotonic_ns()
    rows = runtime / "actor-watches.jsonl"
    state = {info["name"]: 0 for info in layout.values()}

    def collect():
        with rows.open("w") as output:
            output.write(json.dumps({"elapsed": 0, "host_time_ns": started_ns,
                "state": state.copy()}) + "\n")
            while not done.is_set():
                try:
                    raw = receiver.recv(65536).rstrip(b"\0").decode("ascii")
                except socket.timeout:
                    continue
                values = raw.splitlines()
                changed = {}
                for index in range(0, len(values) - 1, 2):
                    address, value = values[index:index + 2]
                    info = layout.get(address.lower())
                    if info:
                        changed[info["name"]] = decode_watch(int(value, 16), info["kind"])
                if changed:
                    state.update(changed)
                    now_ns = time.monotonic_ns()
                    output.write(json.dumps({"elapsed": (now_ns - started_ns) / 1e9,
                        "host_time_ns": now_ns,
                        "changed": changed, "state": state.copy()}) + "\n")
                    output.flush()

    write(runtime / "actor-watch-layout.json", {"offsets": str(args.offsets.resolve()),
        "elf_sha1": offsets["elf_sha1"], "locations": layout})
    thread = threading.Thread(target=collect, daemon=True)
    thread.start()
    original = agent.runtime_root
    original_user = agent.user_dir
    agent.runtime_root = lambda root: runtime
    agent.user_dir = lambda root: short_runtime / "dolphin-user"
    try:
        launch_args = argparse.Namespace(scenario=str(args.scenario), iso=str(args.iso),
            offsets=str(args.offsets), dolphin=str(args.dolphin), package_summary=args.package_summary,
            load_state=None, platform="headless", timeout=180, graphics_profile="visual", config=[])
        return agent.run_scenario(launch_args)
    finally:
        done.set()
        thread.join(timeout=2)
        receiver.close()
        socket_path.unlink(missing_ok=True)
        agent.runtime_root = original
        agent.user_dir = original_user
        short_runtime.unlink()
        alias.rmdir()


def verify(args):
    rows = [json.loads(line)["state"] for line in args.samples.read_text().splitlines()]
    active = [r for r in rows if r["stage_active"] and r["actor_count"]]
    checks = {"native_actor_samples": bool(active),
        "expected_actor_count": any(r["actor_count"] == args.actors for r in active)}
    if args.whispy:
        checks.update({"whispy_present": any(r["whispy_count"] for r in active),
            "whispy_idle": any(r["whispy_count"] and r["whispy_wind"] == 0 for r in active),
            "whispy_blows_right": any(r["whispy_wind"] > .1 for r in active),
            "whispy_blows_left": any(r["whispy_wind"] < -.1 for r in active)})
    if args.tornado:
        checks.update({"tornado_present": any(r["tornado_count"] for r in active),
            "tornado_wind_contact": any(r["tornado_wind_contacts"] > 0 for r in active),
            "tornado_gameplay_hit": any(r["tornado_hits"] > 0 for r in active)})
    report = {"passed": all(checks.values()), "checks": checks,
        "sample_count": len(rows), "source": str(args.samples.resolve()),
        "limitations": "Native behavior counters only; inspect exact-ISO harness identity, player movement and retained screenshots separately."}
    if args.output:
        write(args.output, report)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare")
    for name in ("build-summary", "package-manifest", "bundle", "output"):
        prep.add_argument("--" + name, type=Path, required=True)
    prep.add_argument("--stage", required=True)
    prep.add_argument("--tornado-x", type=float)
    prep.add_argument("--tornado-y", type=float)
    prep.set_defaults(func=prepare)
    run_parser = commands.add_parser("run")
    for name in ("runtime", "scenario", "iso", "offsets", "dolphin"):
        run_parser.add_argument("--" + name, type=Path, required=True)
    run_parser.add_argument("--package-summary")
    run_parser.add_argument("--game-card", type=Path,
        help="Copy an initialized disposable Game Data GCI into this new runtime before boot.")
    run_parser.set_defaults(func=run)
    verify_parser = commands.add_parser("verify")
    verify_parser.add_argument("--samples", type=Path, required=True)
    verify_parser.add_argument("--actors", type=int, required=True)
    verify_parser.add_argument("--whispy", action="store_true")
    verify_parser.add_argument("--tornado", action="store_true")
    verify_parser.add_argument("--output", type=Path)
    verify_parser.set_defaults(func=verify)
    args = parser.parse_args()
    raise SystemExit(args.func(args) or 0)


if __name__ == "__main__":
    main()
