"""Check the proposed Git index before publishing a Stage Builder source snapshot."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
# Each digest covers sorted "path git-blob-id\n" records. All of these binary
# blobs were compared individually to the public commits in upstreams.json.
VENDOR_MEDIA = {
    "dolphin-emu": "3d7b19a8e291ab0c8f13607a63cb4cb258558ffc4a86ef70c70cc4719e6f9c94",
    "melee-decomp": "b349f360ab67ca6a2b4561715dce076339d78ae75eabb31a9a60685654bd74e4",
}
# Public mbedTLS ships a test certificate fixture and source for parsing/writing PEM labels.
MBEDTLS_SOURCE = {
    "dolphin-emu/Externals/mbedtls/library/certs.c": "a5695e3c8e889cca494288d5888809903067ac59",
    "dolphin-emu/Externals/mbedtls/library/pkparse.c": "535ed70eb1b9097f9b276c281b4d6485959e1bab",
    "dolphin-emu/Externals/mbedtls/library/pkwrite.c": "566153dd9334c82bf085685a4e5bcd34af26719e",
}
# Approved README photos (face-blurred and metadata-stripped) and original Windows app icon.
PROJECT_IMAGES = {
    "docs/images/tournament-battlefield.jpg": "7a9c16dc31c4bebb8dc8f822c412f6fcb1d9817c",
    "docs/images/tournament-dream-land.jpg": "80d60dea556157580d22cba7fbdbbf9712a3114d",
    "docs/images/tournament-editor.jpg": "46cb12d062aa9f61cdc8efedc68fa2d76f0d3aa6",
    "native/stage_builder/windows/stage-builder.ico": "e086c96d02af386dce92725cf7bc529dd28f5594",
}
PRIVATE_TYPES = {
    ".iso", ".gcm", ".ciso", ".rvz", ".wbfs", ".dol", ".dat", ".hps", ".ssm",
    ".msbpack", ".sbrecipe", ".nmsb", ".xdelta", ".slp", ".slpz", ".sav",
    ".p12", ".pfx", ".pem", ".sqlite", ".sqlite3", ".exe", ".dll",
}
CREDENTIAL = re.compile(rb"(?:gh[pors]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,}|-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----)")
GRAPHICS = re.compile(rb"\b(?:grPu_803E6E20|lbl_80408630|HSD_DebugLineGlyphs|lbColl_(?:SpherePositions|SphereNormals|SphereDisplayList|CylinderPositions|CylinderNormals|CylinderDisplayList|UnknownData)|HSD_SisLib_8040C680|lbl_8040C8C0|HSD_SisLib_8040CB00|HSD_DebugFontAtlas|HSD_SisLib_FontAtlas|k_pal_sis_codes)\s*\[[^\]]*\]\s*(?:ATTRIBUTE_ALIGN\(32\)\s*)?=\s*\{\s*[-+]?\s*[0-9{]", re.MULTILINE)


def main():
    rows = subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=ROOT)
    files = {}
    for row in rows.split(b"\0"):
        if row:
            meta, path = row.split(b"\t", 1)
            mode, oid, stage = meta.decode().split()
            if stage != "0":
                raise SystemExit("Resolve conflicts before checking the publication tree.")
            files[path.decode()] = (mode, oid)

    def staged(name):
        return subprocess.check_output(["git", "cat-file", "blob", files[name][1]], cwd=ROOT)

    lock = json.loads(staged("assets.lock.json"))
    catalog = staged("asset-catalog/" + lock["profile_path"])
    if hashlib.sha256(catalog).hexdigest() != lock["profile_sha256"]:
        raise SystemExit("Asset profile differs from the checked-in lock.")
    private_files = json.loads(catalog)["files"]
    private_paths = {row["path"] for row in private_files}
    known_hashes = {row["sha256"] for row in private_files}
    for name in files:
        if name.startswith("asset-catalog/catalog/") and name.endswith(".json"):
            for item in json.loads(staged(name))["inputs"]:
                if item.get("kind") in {"original_input", "upstream_original", "extracted_patch", "extracted_original"}:
                    if digest := item.get("hashes", {}).get("sha256"):
                        known_hashes.add(digest)
    verified_media = {vendor: [] for vendor in VENDOR_MEDIA}
    errors = []
    with subprocess.Popen(["git", "cat-file", "--batch"], cwd=ROOT, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as reader:
        for name, (mode, oid) in sorted(files.items()):
            path = PurePosixPath(name)
            vendor = path.parts[0] if path.parts[0] in VENDOR_MEDIA else None
            if mode == "160000" and name.startswith("dolphin-emu/Externals/"):
                continue
            if mode not in {"100644", "100755"}:
                errors.append(f"Unexpected index entry: {name}")
                continue
            if name in private_paths or any(part in {".runtime", "__pycache__", ".venv", ".work", ".build-source"} for part in path.parts):
                errors.append(f"Local input or build output: {name}")
            reader.stdin.write(oid.encode() + b"\n")
            reader.stdin.flush()
            header = reader.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob":
                raise RuntimeError("Invalid blob response")
            data = reader.stdout.read(int(header[2]))
            if reader.stdout.read(1) != b"\n":
                raise RuntimeError("Incomplete blob response")
            if hashlib.sha256(data).hexdigest() in known_hashes:
                errors.append(f"Private asset or source download: {name}")
            if vendor and b"\0" in data:
                verified_media[vendor].append(f"{name} {oid}\n")
                continue
            if path.suffix.lower() in PRIVATE_TYPES:
                errors.append(f"Unexpected private or compiled file: {name}")
            if not vendor and b"\0" in data:
                font = path.parent.as_posix() == "stage-editor/web/fonts" and path.suffix == ".ttf"
                if not font and PROJECT_IMAGES.get(name) != oid:
                    errors.append(f"Unexpected binary: {name}")
            if CREDENTIAL.search(data) and MBEDTLS_SOURCE.get(name) != oid:
                errors.append(f"Credential signature: {name}")
            if data.startswith(b"version https://git-lfs.github.com/spec/v1"):
                errors.append(f"Unreviewed LFS pointer: {name}")
            if path.suffix in {".c", ".h", ".inc", ".patch"} and GRAPHICS.search(data):
                errors.append(f"Embedded retail graphics: {name}")
        reader.stdin.close()
    for vendor, pairs in verified_media.items():
        if hashlib.sha256("".join(sorted(pairs)).encode()).hexdigest() != VENDOR_MEDIA[vendor]:
            errors.append(f"Review {vendor} binary changes against its pinned public upstream before updating the digest.")
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"Checked {len(files)} staged paths and the {len(private_paths)} private content records.")


if __name__ == "__main__":
    main()
