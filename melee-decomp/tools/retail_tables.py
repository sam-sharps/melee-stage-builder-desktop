"""Generate the console compiler's graphics initializers from the player's US 1.02 DOL."""
import hashlib
from pathlib import Path

# Symbol, retail DOL file offset, byte count, scalar width, scalars per struct.
TABLES = {
    "melee/gr/grpura.c": [
        ("grPu_803E6E20", 0x3E3E20, 2048, 2, 0),
    ],
    "melee/lb/lbcollision.c": [
        ("lbColl_SpherePositions", 0x3B6940, 416, 1, 0),
        ("lbColl_SphereNormals", 0x3B6AE0, 416, 1, 0),
        ("lbColl_SphereDisplayList", 0x3B6C80, 288, 1, 0),
        ("lbColl_CylinderPositions", 0x3B6DA0, 128, 1, 0),
        ("lbColl_UnknownData", 0x3B6E20, 160, 1, 0),
        ("lbColl_CylinderNormals", 0x3B6EC0, 96, 1, 0),
        ("lbColl_CylinderDisplayList", 0x3B6F20, 160, 1, 0),
    ],
    "sysdolphin/baselib/hsd_3915.c": [
        ("lbl_80408630", 0x405630, 616, 1, 0),
    ],
    "sysdolphin/baselib/hsd_3A76.c": [
        ("HSD_SisLib_8040C680", 0x409680, 576, 1, 2),
        ("lbl_8040C8C0", 0x4098C0, 576, 1, 2),
        ("HSD_SisLib_8040CB00", 0x409B00, 576, 1, 2),
    ],
}


def generate(dol_path: Path, output: Path) -> None:
    if not dol_path.is_file():
        raise SystemExit(f"Extract your US 1.02 Melee disc's main.dol to {dol_path} before configuring the console build.")
    dol = dol_path.read_bytes()
    if hashlib.sha1(dol).hexdigest() != "08e0bf20134dfcb260699671004527b2d6bb1a45":
        raise SystemExit(f"{dol_path} must be the original US 1.02 Melee executable.")
    output.mkdir(parents=True, exist_ok=True)
    for entries in TABLES.values():
        for name, offset, size, width, group in entries:
            values = [
                "0x" + dol[start:start + width].hex()
                for start in range(offset, offset + size, width)
            ]
            if group:
                values = [
                    "{ " + ", ".join(values[i:i + group]) + " }"
                    for i in range(0, len(values), group)
                ]
            contents = "".join(", ".join(values[i:i + 8]) + ",\n" for i in range(0, len(values), 8))
            target = output / (name + ".inc")
            if not target.exists() or target.read_text() != contents:
                target.write_text(contents)
