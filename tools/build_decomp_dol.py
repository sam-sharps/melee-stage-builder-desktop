#!/usr/bin/env -S uv run python
"""Build the custom-stage Melee DOL natively on Windows or in Linux Docker."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Mapping, Sequence

try:
    from tools import melee_iso, build_source_freshness
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    import melee_iso  # type: ignore
    import build_source_freshness  # type: ignore


EXPECTED_GAME_ID = "GALE01"
EXPECTED_REVISION = 2
EXPECTED_BASE_DOL_SHA1 = "08e0bf20134dfcb260699671004527b2d6bb1a45"
DOL_OFFSET_POINTER = 0x420
MIN_DOL_HEADER_SIZE = 0x100
BASE_ISO_ENV_VARS = ("MELEE_STAGE_BUILDER_ISO", "MELEE_BASE_ISO")
DEFAULT_BUILD_DIR = "build"
DEFAULT_IMAGE = "python:3.14-slim"
DEFAULT_BUNDLE_CAPACITY = 0x10000
ORIGINAL_DOL_RELATIVE_PATH = Path("orig/GALE01/sys/main.dol")

TOOLCHAIN_DOCKERFILE = """\
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
RUN apt-get update \\
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \\
      ca-certificates curl ninja-build unzip util-linux \\
 && rm -rf /var/lib/apt/lists/*
"""
TOOLCHAIN_IMAGE_PREFIX = "melee-stage-builder-toolchain"

CONTAINER_BUILD_SCRIPT = r"""
install -d -o "$HOST_UID" -g "$HOST_GID" "$HOME" "$XDG_CACHE_HOME"

as_host() {
  setpriv \
    --reuid="$HOST_UID" \
    --regid="$HOST_GID" \
    --clear-groups \
    -- "$@"
}

# Bootstrap new build directories before custom configure writes its metadata.
# For an existing split, Ninja checks dependencies and regenerates the custom
# graph after a changed split. It does not need a separate bootstrap configure.
# Automated builds do not need the IDE's compile_commands.json path expansion.
if [ ! -f "$DECOMP_BUILD_DIR/GALE01/config.json" ]; then
  as_host python configure.py \
    --build-dir "$DECOMP_BUILD_DIR" \
    --no-progress \
    --no-compile-commands \
    --ninja /usr/bin/ninja
  as_host /usr/bin/ninja "$DECOMP_BUILD_DIR/GALE01/config.json"
fi

as_host python configure.py \
  --build-dir "$DECOMP_BUILD_DIR" \
  --custom-stage-mod \
  --custom-stage-bundle-capacity "$CUSTOM_STAGE_BUNDLE_CAPACITY" \
  --no-progress \
  --no-compile-commands \
  --ninja /usr/bin/ninja

if [ -n "$NINJA_JOBS" ]; then
  as_host /usr/bin/ninja -j "$NINJA_JOBS" \
    "$DECOMP_BUILD_DIR/GALE01/main.dol" \
    "$DECOMP_BUILD_DIR/GALE01/agent-offsets.json"
else
  as_host /usr/bin/ninja \
    "$DECOMP_BUILD_DIR/GALE01/main.dol" \
    "$DECOMP_BUILD_DIR/GALE01/agent-offsets.json"
fi
""".strip()


@dataclass(frozen=True)
class BaseDolResult:
    path: Path
    sha1: str
    status: str
    source_iso: Path | None


@dataclass(frozen=True)
class BuildResult:
    dol: Path
    dol_sha1: str
    offsets: Path
    build_dir: str


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def sha1_bytes(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_u32_be(data: bytes, offset: int) -> int:
    try:
        return struct.unpack_from(">I", data, offset)[0]
    except struct.error as error:
        raise RuntimeError(f"Could not read a 32-bit value at offset 0x{offset:X}") from error


def dol_span(dol_header: bytes) -> int:
    if len(dol_header) < MIN_DOL_HEADER_SIZE:
        raise RuntimeError(
            "DOL is too small to contain a valid header: "
            f"{len(dol_header)} bytes"
        )

    span = 0
    for offset_base, section_count, size_base in (
        (0x00, 7, 0x90),
        (0x1C, 11, 0xAC),
    ):
        for index in range(section_count):
            file_offset = read_u32_be(dol_header, offset_base + index * 4)
            size = read_u32_be(dol_header, size_base + index * 4)
            if size:
                span = max(span, file_offset + size)
    if span < MIN_DOL_HEADER_SIZE:
        raise RuntimeError(f"Invalid DOL section span: 0x{span:X}")
    return span


def read_base_dol_from_iso(iso_path: Path) -> bytes:
    iso_path = iso_path.expanduser().resolve()
    try:
        iso_size = iso_path.stat().st_size
    except FileNotFoundError as error:
        raise RuntimeError(f"Base ISO does not exist: {iso_path}") from error
    if not iso_path.is_file():
        raise RuntimeError(f"Base ISO is not a regular file: {iso_path}")

    with iso_path.open("rb") as handle:
        disc_header = handle.read(8)
        if len(disc_header) != 8:
            raise RuntimeError(f"Base ISO is too small to contain a disc header: {iso_path}")
        game_id = disc_header[:6].decode("ascii", errors="replace")
        revision = disc_header[7]
        if game_id != EXPECTED_GAME_ID or revision != EXPECTED_REVISION:
            raise RuntimeError(
                "Expected a clean Melee Rev 2 ISO "
                f"({EXPECTED_GAME_ID}, revision {EXPECTED_REVISION}); got "
                f"{game_id}, revision {revision}: {iso_path}"
            )

        handle.seek(DOL_OFFSET_POINTER)
        raw_dol_offset = handle.read(4)
        if len(raw_dol_offset) != 4:
            raise RuntimeError(
                f"Could not read the DOL offset from the base ISO: {iso_path}"
            )
        dol_offset = read_u32_be(raw_dol_offset, 0)
        if dol_offset < MIN_DOL_HEADER_SIZE or dol_offset + MIN_DOL_HEADER_SIZE > iso_size:
            raise RuntimeError(
                f"Invalid DOL offset 0x{dol_offset:X} for ISO size 0x{iso_size:X}: "
                f"{iso_path}"
            )

        handle.seek(dol_offset)
        dol_header = handle.read(MIN_DOL_HEADER_SIZE)
        span = dol_span(dol_header)
        if dol_offset + span > iso_size:
            raise RuntimeError(
                "Embedded DOL extends past the base ISO: "
                f"offset 0x{dol_offset:X} + span 0x{span:X} > size 0x{iso_size:X}"
            )
        handle.seek(dol_offset)
        dol_data = handle.read(span)
        if len(dol_data) != span:
            raise RuntimeError(
                f"Could not read the complete embedded DOL from {iso_path}"
            )

    actual_sha1 = sha1_bytes(dol_data)
    if actual_sha1 != EXPECTED_BASE_DOL_SHA1:
        raise RuntimeError(
            "Embedded DOL SHA-1 mismatch; expected clean Melee Rev 2 "
            f"{EXPECTED_BASE_DOL_SHA1}, got {actual_sha1}: {iso_path}"
        )
    return dol_data


def resolve_base_iso(
    root: Path,
    base_iso_arg: Path | None,
    *,
    environ: Mapping[str, str] | None = None,
) -> Path:
    environment = os.environ if environ is None else environ
    if base_iso_arg is not None:
        base_iso = base_iso_arg.expanduser().resolve()
        if not base_iso.is_file():
            raise RuntimeError(f"Explicit base ISO does not exist: {base_iso}")
        return base_iso

    for env_var in BASE_ISO_ENV_VARS:
        value = environment.get(env_var)
        if not value:
            continue
        base_iso = Path(value).expanduser().resolve()
        if not base_iso.is_file():
            raise RuntimeError(f"{env_var} points to missing base ISO: {base_iso}")
        return base_iso

    return melee_iso.discover_melee_rev2_iso(
        root / "iso",
        selection_hint="--base-iso",
    )


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        dir=path.parent,
    )
    temporary_path = Path(temporary_name)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o644)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def ensure_base_dol(
    root: Path,
    decomp_root: Path,
    *,
    base_iso_arg: Path | None,
    dry_run: bool,
    environ: Mapping[str, str] | None = None,
) -> BaseDolResult:
    target = decomp_root / ORIGINAL_DOL_RELATIVE_PATH
    if target.exists() or target.is_symlink():
        if not target.is_file():
            raise RuntimeError(f"Existing base DOL is not a regular file: {target}")
        actual_sha1 = sha1_file(target)
        if actual_sha1 != EXPECTED_BASE_DOL_SHA1:
            raise RuntimeError(
                "Existing base DOL has the wrong SHA-1 and was left untouched: "
                f"expected {EXPECTED_BASE_DOL_SHA1}, got {actual_sha1}: {target}"
            )
        return BaseDolResult(
            path=target,
            sha1=actual_sha1,
            status="existing",
            source_iso=None,
        )

    base_iso = resolve_base_iso(root, base_iso_arg, environ=environ)
    dol_data = read_base_dol_from_iso(base_iso)
    if not dry_run:
        write_atomic(target, dol_data)
    return BaseDolResult(
        path=target,
        sha1=EXPECTED_BASE_DOL_SHA1,
        status="planned" if dry_run else "extracted",
        source_iso=base_iso,
    )


def validate_build_dir(raw_build_dir: str) -> str:
    if not raw_build_dir:
        raise ValueError("Build directory must not be empty")
    if "\\" in raw_build_dir:
        raise ValueError("Build directory must use POSIX path separators")

    path = PurePosixPath(raw_build_dir)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError(
            "Build directory must be a normalized relative path inside melee-decomp"
        )
    if not path.parts[0].startswith("build"):
        raise ValueError("Build directory must start with 'build'")
    return str(path)


def docker_command(
    *,
    docker: str,
    decomp_root: Path,
    build_dir: str,
    image: str,
    host_uid: int,
    host_gid: int,
    jobs: int | None,
    bundle_capacity: int = DEFAULT_BUNDLE_CAPACITY,
) -> list[str]:
    command = [
        docker,
        "run",
        "--rm",
        "--platform",
        "linux/amd64",
        "--mount",
        f"type=bind,src={decomp_root.resolve()},dst=/work",
        "--workdir",
        "/work",
        "--env",
        f"HOST_UID={host_uid}",
        "--env",
        f"HOST_GID={host_gid}",
        "--env",
        f"DECOMP_BUILD_DIR={build_dir}",
        "--env",
        f"CUSTOM_STAGE_BUNDLE_CAPACITY={bundle_capacity}",
        "--env",
        "HOME=/tmp/melee-decomp-home",
        "--env",
        "XDG_CACHE_HOME=/tmp/melee-decomp-home/.cache",
        "--env",
        f"NINJA_JOBS={jobs or ''}",
        image,
        "/bin/sh",
        "-ceu",
        CONTAINER_BUILD_SCRIPT,
    ]
    return command


def inspect_docker_image(docker: str, image: str, *, platform: bool = True) -> dict | None:
    """Inspect the selected local platform, not a multi-platform OCI index."""
    command = [docker, "image", "inspect", *(["--platform", "linux/amd64"] if platform else []),
               image, "--format", "{{json .}}"]
    completed = subprocess.run(
        command,
        text=True, capture_output=True, check=False,
    )
    # Older Docker versions store a single platform under a tag and do not
    # support this option. Only retry for that compatibility error; a missing
    # amd64 variant must remain a miss so the caller can pull that platform.
    detail = (completed.stderr or "").lower()
    if platform and completed.returncode and (
        "unknown flag: --platform" in detail
        or ("platform" in detail and "requires api version" in detail)
    ):
        completed = subprocess.run(
            [docker, "image", "inspect", image, "--format", "{{json .}}"],
            text=True, capture_output=True, check=False,
        )
    if completed.returncode:
        return None
    try:
        payload = json.loads(completed.stdout)
        if (not isinstance(payload, dict) or not isinstance(payload.get("Id"), str)
                or not payload["Id"]):
            raise ValueError("missing image ID")
    except (ValueError, TypeError) as error:
        raise RuntimeError(f"Docker returned invalid image metadata for {image}") from error
    return payload


def linux_amd64_image(image: dict | None) -> bool:
    return image is not None and image.get("Os") == "linux" and image.get("Architecture") == "amd64"


def docker_toolchain_tag(base_id: str) -> str:
    recipe = json.dumps([base_id, TOOLCHAIN_DOCKERFILE], separators=(",", ":"))
    return f"{TOOLCHAIN_IMAGE_PREFIX}:{hashlib.sha256(recipe.encode()).hexdigest()[:24]}"


def docker_toolchain_build_command(docker: str, base_image: str, tag: str) -> list[str]:
    # A Dockerfile on stdin uses an empty context. Private sources/ISOs never
    # enter the toolchain image or get sent to a remote Docker build context.
    return [docker, "build", "--platform", "linux/amd64", "--build-arg",
            f"BASE_IMAGE={base_image}", "--tag", tag, "-"]


def ensure_docker_toolchain(docker: str, base_image: str) -> str:
    """Provision once per local base image and recipe; warm builds are offline."""
    base = inspect_docker_image(docker, base_image)
    if not linux_amd64_image(base):
        completed = subprocess.run(
            [docker, "pull", "--platform", "linux/amd64", base_image], check=False,
        )
        if completed.returncode:
            raise RuntimeError(f"Could not fetch Linux/amd64 build image {base_image}; see Docker output above")
        base = inspect_docker_image(docker, base_image)
        if not linux_amd64_image(base):
            raise RuntimeError(f"Docker did not provide a Linux/amd64 build image: {base_image}")
    tag = docker_toolchain_tag(base["Id"])
    if linux_amd64_image(inspect_docker_image(docker, tag)):
        print(f"Reusing Docker toolchain: {tag}")
        return tag
    # Containerd exposes the selected platform's manifest ID, but only its
    # containing image/index can be tagged. Resolve that immutable parent and
    # verify its selected child before pinning it, guarding concurrent pulls or
    # retags of the caller's mutable --image name.
    parent = inspect_docker_image(docker, base_image, platform=False)
    pinned = inspect_docker_image(docker, parent["Id"]) if parent else None
    if not linux_amd64_image(pinned) or pinned["Id"] != base["Id"]:
        raise RuntimeError(f"Docker build image changed while preparing {base_image}; retry the build")
    base_alias = f"{TOOLCHAIN_IMAGE_PREFIX}-base:{hashlib.sha256(parent['Id'].encode()).hexdigest()[:24]}"
    completed = subprocess.run([docker, "image", "tag", parent["Id"], base_alias], check=False)
    if completed.returncode:
        raise RuntimeError(f"Could not pin Docker build image {base_image}; see Docker output above")
    print(f"Preparing Docker toolchain from {base_image} (cached for later builds)")
    completed = subprocess.run(
        docker_toolchain_build_command(docker, base_alias, tag),
        input=TOOLCHAIN_DOCKERFILE, text=True, check=False,
    )
    if completed.returncode:
        raise RuntimeError("Docker toolchain preparation failed; see the package/download error above")
    if not linux_amd64_image(inspect_docker_image(docker, tag)):
        raise RuntimeError(f"Docker toolchain image is missing or has the wrong platform: {tag}")
    return tag


def require_docker_daemon(docker: str) -> None:
    try:
        completed = subprocess.run(
            [docker, "info", "--format", "{{.ServerVersion}}"],
            text=True,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError as error:
        raise RuntimeError(
            f"Docker CLI was not found: {docker}. Install Docker Desktop or "
            "Docker Engine, or pass --docker."
        ) from error
    if completed.returncode == 0:
        return

    detail_lines = (completed.stderr or completed.stdout).strip().splitlines()
    detail = f" Docker reported: {detail_lines[-1]}" if detail_lines else ""
    raise RuntimeError(
        "Docker daemon is unavailable. Start Docker Desktop, or run "
        f"`colima start`, then retry.{detail}"
    )


def verify_build_outputs(
    decomp_root: Path,
    *,
    build_dir: str,
    host_uid: int | None = None,
    host_gid: int | None = None,
    bundle_capacity: int | None = None,
) -> BuildResult:
    output_root = decomp_root / build_dir / "GALE01"
    dol = output_root / "main.dol"
    offsets = output_root / "agent-offsets.json"
    for path in (dol, offsets):
        if not path.is_file():
            raise RuntimeError(f"Expected build output is missing: {path}")

    try:
        offsets_payload = json.loads(offsets.read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Could not read generated offsets JSON: {offsets}") from error
    if offsets_payload.get("custom_stage_mod") is not True:
        raise RuntimeError(
            f"Generated offsets do not identify a custom-stage-mod build: {offsets}"
        )
    if bundle_capacity is not None and (
        offsets_payload.get("symbols", {}).get("grCustomMetaBundleBuffer", {}).get("size")
        != bundle_capacity
    ):
        raise RuntimeError("Generated offsets do not describe the requested stage-data capacity")

    for path in (dol, offsets) if host_uid is not None and host_gid is not None else ():
        stat_result = path.stat()
        if stat_result.st_uid != host_uid or stat_result.st_gid != host_gid:
            raise RuntimeError(
                "Docker build output ownership does not match the host user: "
                f"{path} is {stat_result.st_uid}:{stat_result.st_gid}, "
                f"expected {host_uid}:{host_gid}"
            )

    return BuildResult(
        dol=dol,
        dol_sha1=sha1_file(dol),
        offsets=offsets,
        build_dir=build_dir,
    )


def persist_build_environment(result: BuildResult, environment: dict) -> None:
    """Retain the toolchain used by subsequent editor pack-capacity rebuilds."""
    path = result.offsets.parent / "custom-build-options.json"
    try:
        options = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Could not read custom build settings: {path}") from error
    if options.get("schema") != "melee.custom-build-options/v1":
        raise RuntimeError(f"Invalid custom build settings: {path}")
    options["build_environment"] = environment
    path.write_text(json.dumps(options, indent=2) + "\n")


def persist_docker_build_environment(
    result: BuildResult, *, docker: str, image: str, jobs: int | None,
    toolchain_image: str | None = None,
) -> None:
    """Keep host pack builds from replaying container tools on the host."""
    persist_build_environment(result, {
        "kind": "docker",
        "docker": docker,
        "image": image,
        **({"toolchain_image": toolchain_image} if toolchain_image is not None else {}),
        "build_dir": result.build_dir,
        "jobs": jobs,
    })


def selected_build_environment(requested: str, *, platform: str | None = None) -> str:
    if requested != "auto":
        return requested
    return "native" if (sys.platform if platform is None else platform) == "win32" else "docker"


def resolve_ninja(ninja: str | None) -> str:
    """Find Ninja even when Python was launched without activating its venv."""
    if ninja:
        found = shutil.which(ninja)
        if found:
            return str(Path(found).resolve())
        candidate = Path(ninja).expanduser()
        if candidate.is_file():
            return str(candidate.resolve())
        raise RuntimeError(f"Ninja executable was not found: {ninja}")
    executable = "ninja.exe" if sys.platform == "win32" else "ninja"
    candidates = [Path(sys.executable).parent / executable,
                  Path(sys.prefix) / "Scripts" / executable]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())
    found = shutil.which("ninja")
    if found:
        return str(Path(found).resolve())
    raise RuntimeError("Ninja was not found. Run `uv sync --frozen`, or pass --ninja with its executable path.")


def native_commands(*, build_dir: str, ninja: str, jobs: int | None,
                    bundle_capacity: int, bootstrap: bool = True) -> list[list[str]]:
    configure = [sys.executable, "configure.py", "--build-dir", build_dir,
                 "--no-progress", "--no-compile-commands", "--ninja", ninja]
    build = [ninja, *(["-j", str(jobs)] if jobs is not None else [])]
    commands = [
        configure,
        [*build, f"{build_dir}/GALE01/config.json"],
    ] if bootstrap else []
    return [*commands,
        [*configure, "--custom-stage-mod", "--custom-stage-bundle-capacity", str(bundle_capacity)],
        [*build, f"{build_dir}/GALE01/main.dol", f"{build_dir}/GALE01/agent-offsets.json"],
    ]


def bundle_capacity_arg(value: str) -> int:
    try:
        capacity = int(value, 0)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Bundle capacity must be an integer") from error
    if not 32 <= capacity <= 0x200000 or capacity % 32:
        raise argparse.ArgumentTypeError(
            "Bundle capacity must be 32-byte aligned and between 32 bytes and 2 MiB"
        )
    return capacity


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Extract and verify the private clean Melee base DOL when needed, "
            "then build the custom-stage DOL natively on Windows or in Linux/amd64 Docker."
        )
    )
    parser.add_argument(
        "--base-iso",
        type=Path,
        help=(
            "Clean Melee Rev 2 ISO. Defaults to MELEE_STAGE_BUILDER_ISO, "
            "MELEE_BASE_ISO, or an ISO under ./iso/."
        ),
    )
    parser.add_argument(
        "--build-dir",
        default=DEFAULT_BUILD_DIR,
        help=(
            "Relative output directory inside melee-decomp "
            f"(default: {DEFAULT_BUILD_DIR})."
        ),
    )
    parser.add_argument(
        "--build-environment", choices=("auto", "native", "docker"), default="auto",
        help="Build toolchain (default: native on Windows, Docker elsewhere).",
    )
    parser.add_argument(
        "--ninja", help="Native Ninja executable (default: the project environment or PATH).",
    )
    parser.add_argument(
        "--docker",
        default=os.environ.get("DOCKER", "docker"),
        help="Docker-compatible CLI executable (default: docker or $DOCKER).",
    )
    parser.add_argument(
        "--image",
        default=DEFAULT_IMAGE,
        help=f"Base image for the cached Linux/amd64 toolchain (default: {DEFAULT_IMAGE}).",
    )
    parser.add_argument(
        "--custom-stage-bundle-capacity",
        type=bundle_capacity_arg,
        default=DEFAULT_BUNDLE_CAPACITY,
        help="Linked stage-data capacity in bytes (32-byte aligned, at most 2 MiB).",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        help="Maximum parallel Ninja jobs.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Validate the existing/extractable base DOL and print build "
            "commands without writing or starting a build."
        ),
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    root = repo_root()
    decomp_root = root / "melee-decomp"
    if not (decomp_root / "configure.py").is_file():
        raise SystemExit(
            "melee-decomp source is missing; restore a complete clone or source "
            "snapshot of this repository. The Melee source is included in the checkout."
        )
    try:
        build_dir = validate_build_dir(args.build_dir)
    except ValueError as error:
        raise SystemExit(str(error)) from error
    if args.jobs is not None and args.jobs <= 0:
        raise SystemExit("--jobs must be a positive integer")
    environment = selected_build_environment(args.build_environment)
    if environment == "docker" and (not hasattr(os, "getuid") or not hasattr(os, "getgid")):
        raise SystemExit("This Docker build helper requires a macOS or Linux host")

    try:
        base_dol = ensure_base_dol(
            root,
            decomp_root,
            base_iso_arg=args.base_iso,
            dry_run=args.dry_run,
        )
    except RuntimeError as error:
        raise SystemExit(str(error)) from error

    host_uid = os.getuid() if environment == "docker" else None
    host_gid = os.getgid() if environment == "docker" else None
    ninja = None
    toolchain_image = None
    if environment == "native":
        try:
            ninja = resolve_ninja(args.ninja)
        except RuntimeError as error:
            raise SystemExit(str(error)) from error
        commands = native_commands(build_dir=build_dir, ninja=ninja, jobs=args.jobs,
                                   bundle_capacity=args.custom_stage_bundle_capacity,
                                   bootstrap=not (decomp_root / build_dir / "GALE01/config.json").is_file())
        build_cwd = decomp_root
    else:
        def container_command(image):
            return docker_command(
                docker=args.docker, decomp_root=decomp_root, build_dir=build_dir,
                image=image, host_uid=host_uid, host_gid=host_gid,
                jobs=args.jobs, bundle_capacity=args.custom_stage_bundle_capacity,
            )
        toolchain_image = f"{TOOLCHAIN_IMAGE_PREFIX}:<base-and-recipe-hash>"
        commands = [container_command(toolchain_image)]
        build_cwd = root

    if base_dol.status == "existing":
        print(f"Base DOL verified: {base_dol.path} ({base_dol.sha1})")
    elif base_dol.status == "planned":
        print(
            f"Would extract verified base DOL from {base_dol.source_iso} "
            f"to {base_dol.path} ({base_dol.sha1})"
        )
    else:
        print(
            f"Extracted verified base DOL from {base_dol.source_iso} "
            f"to {base_dol.path} ({base_dol.sha1})"
        )

    if args.dry_run:
        if environment == "docker":
            print(f"Reuse a local Linux/amd64 toolchain derived from {args.image} and the provisioning recipe.")
            print("If absent, build it with an empty context and this Dockerfile on stdin:")
            print(TOOLCHAIN_DOCKERFILE.rstrip())
            print(shlex.join(docker_toolchain_build_command(args.docker, args.image, toolchain_image)))
        print("Native commands (not run):" if environment == "native" else "Docker command (not run):")
        for command in commands:
            print(subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command))
        return 0

    if environment == "docker":
        try:
            require_docker_daemon(args.docker)
        except RuntimeError as error:
            raise SystemExit(str(error)) from error

    output = decomp_root / build_dir / "GALE01"
    started_source = build_source_freshness.prepare_build(
        decomp_root, output / "main.dol", output / "agent-offsets.json")
    if environment == "docker":
        try:
            toolchain_image = ensure_docker_toolchain(args.docker, args.image)
        except (RuntimeError, OSError) as error:
            raise SystemExit(str(error)) from error
        commands = [container_command(toolchain_image)]
    for command in commands:
        try:
            completed = subprocess.run(command, cwd=build_cwd, check=False)
        except FileNotFoundError as error:
            raise SystemExit(f"Build executable was not found: {command[0]}") from error
        if completed.returncode != 0:
            raise SystemExit(
                f"{environment.title()} decomp build failed with exit code {completed.returncode}. "
                "See the compiler or tool-download error above."
            )

    try:
        result = verify_build_outputs(
            decomp_root,
            build_dir=build_dir,
            host_uid=host_uid,
            host_gid=host_gid,
            bundle_capacity=args.custom_stage_bundle_capacity,
        )
        if environment == "native":
            persist_build_environment(result, {
                "kind": "native", "platform": sys.platform, "ninja": ninja,
                "build_dir": build_dir, "jobs": args.jobs,
            })
        else:
            persist_docker_build_environment(
                result, docker=args.docker, image=args.image, jobs=args.jobs,
                toolchain_image=toolchain_image,
            )
        build_source_freshness.record(decomp_root, result.dol, result.offsets,
                                      started_source=started_source)
    except RuntimeError as error:
        raise SystemExit(str(error)) from error

    print(f"Built custom-stage DOL: {result.dol}")
    print(f"DOL SHA-1: {result.dol_sha1}")
    print(f"Agent offsets: {result.offsets}")
    if environment == "docker":
        print(f"Output ownership: {host_uid}:{host_gid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
