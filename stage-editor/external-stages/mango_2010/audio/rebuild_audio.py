#!/usr/bin/env -S uv run python
"""Recreate these curated HPS assets with explicitly supplied upstream tooling.

This is an offline asset-maintenance recipe, never part of a normal stage build.
Use VGAudio CLI v2.2.1 and ffmpeg 8.1.1 for the recorded output hashes.
"""

from __future__ import annotations

import argparse
from array import array
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import wave


def little_endian_bytes(samples):
    if sys.byteorder == "little":
        return samples.tobytes()
    swapped = samples[:]
    swapped.byteswap()
    return swapped.tobytes()


def decode_samples(ffmpeg, original, track, rate, channels):
    # AArch64 and x86 FFmpeg use different SIMD rounding for signed 16-bit
    # audio. Decode x86 at higher precision with a fixed instruction set and
    # take the high 16 bits to reproduce the original floor conversion.
    floor_x86 = os.environ.get("MELEE_CREATOR_PCM_FORMAT") == "sse2-floor"
    format_name = "s32le" if floor_x86 else "s16le"
    flags = ["-cpuflags", "sse2"] if floor_x86 else []
    raw = subprocess.check_output([
        ffmpeg, "-hide_banner", "-loglevel", "error", *flags, "-i", str(original),
        "-af", f"volume={track['gain_db']}dB", "-ar", str(rate), "-ac", str(channels),
        "-c:a", "pcm_" + format_name, "-f", format_name, "-",
    ])
    samples = array("i" if floor_x86 else "h")
    samples.frombytes(raw)
    if sys.byteorder != "little":
        samples.byteswap()
    if floor_x86:
        samples = array("h", (sample >> 16 for sample in samples))

    # The table contains only the sample positions at which a pinned decoder
    # differed by one unit from the original. Verify both whole PCM streams.
    rules = json.loads(Path(__file__).with_name("pcm_rounding.json").read_text())["tracks"][track["output"]]
    before = hashlib.sha256(little_endian_bytes(samples)).hexdigest()
    if before == rules["reference_sha256"]:
        return samples
    deltas = rules["variants"].get(before)
    if deltas is None:
        raise ValueError(f"Unsupported PCM from {ffmpeg} for {track['output']} ({before}). Use the pinned creator tools.")
    for direction, key in ((1, "add_one"), (-1, "subtract_one")):
        index = -1
        for step in deltas[key]:
            if type(step) is not int or step <= 0 or index + step >= len(samples):
                raise ValueError("Invalid sample position in decoder correction table")
            index += step
            samples[index] += direction
    if hashlib.sha256(little_endian_bytes(samples)).hexdigest() != rules["reference_sha256"]:
        raise ValueError(f"PCM verification failed for {track['output']}")
    return samples


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vgaudio", type=Path, required=True,
                        help="VGAudioCli.dll or VGAudioCli executable")
    parser.add_argument("--dotnet", type=Path,
                        help="dotnet executable, required for a DLL")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--output-dir", type=Path, required=True,
                        help="Fresh output directory; source assets stay untouched")
    parser.add_argument("--source-dir", type=Path, default=Path(__file__).resolve().parents[1],
                        help="Mango input directory containing source-audio")
    parser.add_argument("--track", action="append",
                        help="Only rebuild the named HPS output (repeatable)")
    args = parser.parse_args()
    if args.output_dir.exists():
        parser.error("--output-dir must not exist")
    if args.vgaudio.suffix.lower() == ".dll" and args.dotnet is None:
        parser.error("--dotnet is required for a VGAudio DLL")
    source_dir = args.source_dir
    recipe = json.loads(Path(__file__).with_name("conversion.json").read_text())
    if args.track and set(args.track) - {t["output"] for t in recipe["tracks"]}:
        parser.error("Unknown track in --track")
    encoder = [str(args.vgaudio.resolve())]
    if args.dotnet:
        encoder.insert(0, str(args.dotnet.resolve()))
    encoder_env = os.environ | {"DOTNET_ROLL_FORWARD": "Major"}
    rate, channels = recipe["sample_rate"], recipe["channels"]
    args.output_dir.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="mango-audio-") as temporary:
        prepared = Path(temporary) / "prepared.wav"
        for track in recipe["tracks"]:
            if args.track and track["output"] not in args.track:
                continue
            source = source_dir / track["source_file"]
            if hashlib.sha256(source.read_bytes()).hexdigest() != track["source_sha256"]:
                raise ValueError(f"Source hash differs: {source}")
            samples = decode_samples(args.ffmpeg, source, track, rate, channels)
            begin = track["trim_start"]
            end, start, fade = (track[key] for key in
                                ("loop_end", "loop_start", "crossfade_frames"))
            samples = samples[begin * channels:(begin + end) * channels]
            if len(samples) != end * channels or not fade <= start < end:
                raise ValueError(f"Invalid sample ranges: {track['id']}")
            for frame in range(fade):
                weight = (frame + 1) / fade
                for channel in range(channels):
                    tail = (end - fade + frame) * channels + channel
                    head = (start - fade + frame) * channels + channel
                    samples[tail] = round(
                        (1 - weight) * samples[tail] + weight * samples[head])
            # Only the first play receives this 10ms entrance ramp.
            for frame in range(320):
                for channel in range(channels):
                    index = frame * channels + channel
                    samples[index] = round(samples[index] * (frame / 320))
            if sys.byteorder != "little":
                samples.byteswap()
            with wave.open(str(prepared), "wb") as wav:
                wav.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
                wav.writeframes(samples.tobytes())
            output = args.output_dir / track["output"]
            subprocess.run(encoder + [
                str(prepared), str(output), "-l", f"{start}-{end}",
            ], check=True, env=encoder_env)
            digest = hashlib.sha256(output.read_bytes()).hexdigest()
            if digest != track["output_sha256"]:
                raise ValueError(
                    f"Rebuilt hash differs for {output.name}: {digest}. "
                    "Revalidate before replacing the curated asset.")
            print(f"Verified {output.name}: {digest}")


if __name__ == "__main__":
    main()
