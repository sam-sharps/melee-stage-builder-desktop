"""Check the assembled player, including containers inside the Studio bundle."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

CATALOG = Path(__file__).resolve().parents[1] / "asset-catalog/catalog"
DISC_OR_PACK = {".iso", ".gcm", ".ciso", ".rvz", ".wia", ".wbfs", ".msbpack", ".nmsb"}


def donor_hashes(catalog):
    """Compare by size and content so renaming an upstream archive cannot ship it."""
    donors = defaultdict(dict)
    for source in catalog.glob("*.json"):
        record = json.loads(source.read_bytes())
        for item in record["inputs"]:
            suffix = Path(item["filename"]).suffix.lower()
            if item.get("kind") in {"original_input", "extracted_patch"} or suffix in {".7z", ".zip", ".rar"}:
                digest = item.get("hashes", {}).get("sha256")
                if digest and item.get("size"):
                    donors[item["size"]][digest] = item["filename"]
    return donors


def check_stream(stream, name, size, donors):
    header = stream.read(72)
    if (Path(name).suffix.lower() in DISC_OR_PACK or header[28:32] == bytes.fromhex("c2339f3d")
            or (header.startswith(b"SQLite format 3\x00") and header[68:72] == b"MSBP")):
        raise ValueError(f"Game image or player asset pack in release: {name}")
    if size in donors:
        stream.seek(0)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest in donors[size]:
            raise ValueError(f"Upstream input {donors[size][digest]} in release: {name}")
    if header.startswith(b"PK\x03\x04"):
        stream.seek(0)
        with ZipFile(stream) as archive:
            for entry in archive.infolist():
                if not entry.is_dir():
                    with archive.open(entry) as member:
                        check_stream(member, f"{name}!/{entry.filename}", entry.file_size, donors)


def check_player(folder):
    donors = donor_hashes(CATALOG)
    for path in folder.rglob("*"):
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as file:
                check_stream(file, str(path.relative_to(folder)), path.stat().st_size, donors)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    root = parser.parse_args().folder.resolve(strict=True)
    if not root.is_dir():
        parser.error("Expected a player directory")
    check_player(root)
    print(f"Checked the assembled player in {root}.")
