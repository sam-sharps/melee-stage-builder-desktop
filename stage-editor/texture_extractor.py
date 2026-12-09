#!/usr/bin/env -S uv run python
"""
Texture extractor for Melee stage DAT files.

Extracts "texture bundles" from stage models — the raw binary data
needed to recreate a texture in a new or patched DAT file. Each bundle
contains the TObj descriptor values, ImageDesc, raw pixel data, and
optionally a TLUT (palette) for indexed formats.

The texture chain is: MObj → TObj → ImageDesc → raw texture data
                                  → TlutDesc → raw palette data (CI formats)
"""

import struct
import os


DATA_START = 0x20


def _u32(buf, off):
    return struct.unpack_from(">I", buf, off)[0]

def _u16(buf, off):
    return struct.unpack_from(">H", buf, off)[0]

def _f32(buf, off):
    return struct.unpack_from(">f", buf, off)[0]

def _u8(buf, off):
    return buf[off]


# GX texture format sizes (bytes per pixel, or special for block formats)
def _gx_image_size(fmt, width, height):
    """Calculate the byte size of a GX texture given format and dimensions."""
    if fmt == 0:  # I4: 4bpp, 8x8 tiles
        return (width * height) // 2
    elif fmt == 1:  # I8: 8bpp, 8x4 tiles
        return width * height
    elif fmt == 2:  # IA4: 8bpp, 8x4 tiles
        return width * height
    elif fmt == 3:  # IA8: 16bpp, 4x4 tiles
        return width * height * 2
    elif fmt == 4:  # RGB565: 16bpp, 4x4 tiles
        return width * height * 2
    elif fmt == 5:  # RGB5A3: 16bpp, 4x4 tiles
        return width * height * 2
    elif fmt == 6:  # RGBA8: 32bpp, 4x4 tiles (stored as 2 * 4x4 blocks)
        return width * height * 4
    elif fmt == 8:  # CI4: 4bpp, 8x8 tiles
        return (width * height) // 2
    elif fmt == 9:  # CI8: 8bpp, 8x4 tiles
        return width * height
    elif fmt == 10:  # CI14X2: 16bpp, 4x4 tiles
        return width * height * 2
    elif fmt == 14:  # CMPR: 4bpp, 8x8 tiles (DXT1-like)
        return (width * height) // 2
    else:
        raise ValueError(f"Unknown GX texture format: {fmt}")


GX_FORMAT_NAMES = {
    0: "I4", 1: "I8", 2: "IA4", 3: "IA8", 4: "RGB565",
    5: "RGB5A3", 6: "RGBA8", 8: "CI4", 9: "CI8", 10: "CI14X2", 14: "CMPR",
}


class TextureBundle:
    """All data needed to recreate a texture in a new DAT."""

    def __init__(self):
        # TObj descriptor values
        self.tex_map_id = 0       # GXTexMapID (0 = TEX0)
        self.src = 4              # GXTexGenSrc (4 = GX_TG_TEX0)
        self.rotate = (0.0, 0.0, 0.0)
        self.scale = (1.0, 1.0, 1.0)
        self.translate = (0.0, 0.0, 0.0)
        self.wrap_s = 0           # GX_CLAMP=0, GX_REPEAT=1, GX_MIRROR=2
        self.wrap_t = 0
        self.repeat_s = 1
        self.repeat_t = 1
        self.blend_flags = 0      # TEX_COLORMAP_*, TEX_ALPHAMAP_*, TEX_LIGHTMAP_*, etc.
        self.blending = 1.0
        self.mag_filter = 1       # GX_LINEAR=1

        # Image data
        self.image_format = 0     # GX_TF_* format enum
        self.image_width = 0
        self.image_height = 0
        self.image_data = b""     # Raw GX texture data
        self.mipmap = 0
        self.min_lod = 0.0
        self.max_lod = 0.0

        # TLUT (palette) for CI formats — None if not needed
        self.tlut_data = None     # Raw palette bytes
        self.tlut_format = 0      # 0=IA8, 1=RGB565, 2=RGB5A3
        self.tlut_name = 0
        self.tlut_n_entries = 0

        # MObj rendermode (for reference)
        self.rendermode = 0

        # Material (for reference)
        self.mat_ambient = (128, 128, 128, 255)
        self.mat_diffuse = (255, 255, 255, 255)
        self.mat_specular = (255, 255, 255, 255)
        self.mat_alpha = 1.0
        self.mat_shininess = 0.0

        # Metadata
        self.name = ""
        self.source_file = ""

    def total_size(self):
        """Total bytes of texture + palette data."""
        size = len(self.image_data)
        if self.tlut_data:
            size += len(self.tlut_data)
        return size

    def __repr__(self):
        fmt_name = GX_FORMAT_NAMES.get(self.image_format, f"UNK({self.image_format})")
        s = (f"TextureBundle('{self.name}', {self.image_width}x{self.image_height} "
             f"{fmt_name}, {len(self.image_data)} bytes")
        if self.tlut_data:
            s += f", TLUT {self.tlut_n_entries} entries"
        s += f", rendermode=0x{self.rendermode:08X})"
        return s


def extract_texture_from_tobj(raw, tobj_offset):
    """Extract a TextureBundle from a TObjDesc at the given data-block offset.

    Args:
        raw: bytes of the full DAT file
        tobj_offset: data-block-relative offset of the TObjDesc

    Returns:
        TextureBundle with all extracted data
    """
    d = DATA_START  # shorthand for file offset base

    bundle = TextureBundle()

    # Read TObjDesc fields
    bundle.tex_map_id = _u32(raw, d + tobj_offset + 0x08)
    bundle.src = _u32(raw, d + tobj_offset + 0x0C)
    bundle.rotate = (
        _f32(raw, d + tobj_offset + 0x10),
        _f32(raw, d + tobj_offset + 0x14),
        _f32(raw, d + tobj_offset + 0x18),
    )
    bundle.scale = (
        _f32(raw, d + tobj_offset + 0x1C),
        _f32(raw, d + tobj_offset + 0x20),
        _f32(raw, d + tobj_offset + 0x24),
    )
    bundle.translate = (
        _f32(raw, d + tobj_offset + 0x28),
        _f32(raw, d + tobj_offset + 0x2C),
        _f32(raw, d + tobj_offset + 0x30),
    )
    bundle.wrap_s = _u32(raw, d + tobj_offset + 0x34)
    bundle.wrap_t = _u32(raw, d + tobj_offset + 0x38)
    bundle.repeat_s = _u8(raw, d + tobj_offset + 0x3C)
    bundle.repeat_t = _u8(raw, d + tobj_offset + 0x3D)
    bundle.blend_flags = _u32(raw, d + tobj_offset + 0x40)
    bundle.blending = _f32(raw, d + tobj_offset + 0x44)
    bundle.mag_filter = _u32(raw, d + tobj_offset + 0x48)

    # ImageDesc pointer
    imagedesc_ptr = _u32(raw, d + tobj_offset + 0x4C)
    if imagedesc_ptr == 0:
        return bundle

    # Read ImageDesc
    img_data_ptr = _u32(raw, d + imagedesc_ptr + 0x00)
    bundle.image_width = _u16(raw, d + imagedesc_ptr + 0x04)
    bundle.image_height = _u16(raw, d + imagedesc_ptr + 0x06)
    bundle.image_format = _u32(raw, d + imagedesc_ptr + 0x08)
    bundle.mipmap = _u32(raw, d + imagedesc_ptr + 0x0C)
    bundle.min_lod = _f32(raw, d + imagedesc_ptr + 0x10)
    bundle.max_lod = _f32(raw, d + imagedesc_ptr + 0x14)

    # Extract raw image data
    img_size = _gx_image_size(bundle.image_format,
                              bundle.image_width,
                              bundle.image_height)
    img_file_start = d + img_data_ptr
    bundle.image_data = bytes(raw[img_file_start : img_file_start + img_size])

    # TlutDesc pointer
    tlut_ptr = _u32(raw, d + tobj_offset + 0x50)
    if tlut_ptr != 0 and bundle.image_format in (8, 9, 10):  # CI4, CI8, CI14X2
        bundle.tlut_data = None
        lut_data_ptr = _u32(raw, d + tlut_ptr + 0x00)
        bundle.tlut_format = _u32(raw, d + tlut_ptr + 0x04)
        bundle.tlut_name = _u32(raw, d + tlut_ptr + 0x08)
        bundle.tlut_n_entries = _u16(raw, d + tlut_ptr + 0x0C)

        # Extract palette data (2 bytes per entry for all TLUT formats)
        tlut_size = bundle.tlut_n_entries * 2
        lut_file_start = d + lut_data_ptr
        bundle.tlut_data = bytes(raw[lut_file_start : lut_file_start + tlut_size])

    return bundle


def extract_platform_texture(dat_path, platform_jobj_offset):
    """Extract the main visible texture from a platform JObj.

    The platform's DObj chain typically has multiple DObjs. We look for
    one with a CI8 or CMPR texture and RENDER_TEX0 in the rendermode.
    Falls back to the first textured DObj if no CI8/CMPR is found.

    Args:
        dat_path: path to the stage DAT file
        platform_jobj_offset: data-block offset of the platform JObj

    Returns:
        TextureBundle or None if no texture found
    """
    with open(dat_path, "rb") as f:
        raw = f.read()

    d = DATA_START

    # Walk DObj chain
    dobj_ptr = _u32(raw, d + platform_jobj_offset + 0x10)
    best_bundle = None
    best_priority = -1

    visited = set()
    while dobj_ptr and dobj_ptr not in visited:
        visited.add(dobj_ptr)
        mobj_ptr = _u32(raw, d + dobj_ptr + 0x08)

        if mobj_ptr:
            rendermode = _u32(raw, d + mobj_ptr + 0x04)
            tobj_ptr = _u32(raw, d + mobj_ptr + 0x08)
            mat_ptr = _u32(raw, d + mobj_ptr + 0x0C)

            if tobj_ptr and (rendermode & 0x10):  # RENDER_TEX0
                bundle = extract_texture_from_tobj(raw, tobj_ptr)
                bundle.rendermode = rendermode

                # Read material
                if mat_ptr:
                    bundle.mat_ambient = tuple(raw[d + mat_ptr : d + mat_ptr + 4])
                    bundle.mat_diffuse = tuple(raw[d + mat_ptr + 4 : d + mat_ptr + 8])
                    bundle.mat_specular = tuple(raw[d + mat_ptr + 8 : d + mat_ptr + 12])
                    bundle.mat_alpha = _f32(raw, d + mat_ptr + 0x0C)
                    bundle.mat_shininess = _f32(raw, d + mat_ptr + 0x10)

                # Prioritize: larger textures and CI8/CMPR formats
                size = bundle.image_width * bundle.image_height
                priority = size
                if bundle.image_format in (9, 14):  # CI8, CMPR
                    priority += 10000
                # Deprioritize XLU/translucent rendermodes
                if rendermode & 0x40000000:  # RENDER_XLU
                    priority -= 50000

                if priority > best_priority:
                    best_priority = priority
                    best_bundle = bundle

        dobj_ptr = _u32(raw, d + dobj_ptr + 0x04)

    return best_bundle


# ===== Pre-defined extraction targets for known stages =====

# Battlefield (GrNBa.dat) platform JObjs
BF_PLATFORM_JOBJS = [0x1A6E8, 0x1A728, 0x1A768]
BF_MAIN_BODY_JOBJ = 0x1A3E8

# Known stage DAT filenames and their platform JObj offsets
# (These need to be verified per-stage; for now we handle Battlefield)
STAGE_TEXTURES = {
    "battlefield": {
        "dat_file": "GrNBa.dat",
        "platform_jobj": 0x1A6E8,  # left platform (all 3 share same texture)
        "main_jobj": 0x1A3E8,
    },
}


def extract_all_stage_textures(blocks_dir):
    """Extract texture bundles from all known stages.

    Args:
        blocks_dir: path to directory containing raw stage DAT files

    Returns:
        dict mapping texture name -> TextureBundle
    """
    results = {}

    for stage_name, info in STAGE_TEXTURES.items():
        dat_path = os.path.join(blocks_dir, info["dat_file"])
        if not os.path.isfile(dat_path):
            print(f"  WARNING: {dat_path} not found, skipping {stage_name}")
            continue

        # Extract platform texture
        bundle = extract_platform_texture(dat_path, info["platform_jobj"])
        if bundle:
            bundle.name = f"{stage_name}_platform"
            bundle.source_file = info["dat_file"]
            results[bundle.name] = bundle
            print(f"  Extracted {bundle}")

    return results


# ================================================================= entry point

if __name__ == "__main__":
    import sys

    script_dir = os.path.dirname(os.path.abspath(__file__))
    blocks_dir = os.path.join(script_dir, "blocks", "raw")

    if len(sys.argv) > 1:
        # Extract from a specific file and JObj offset
        dat_path = sys.argv[1]
        jobj_off = int(sys.argv[2], 16) if len(sys.argv) > 2 else 0x1A6E8
        bundle = extract_platform_texture(dat_path, jobj_off)
        if bundle:
            print(f"Extracted: {bundle}")
            print(f"  Image: {bundle.image_width}x{bundle.image_height} "
                  f"{GX_FORMAT_NAMES.get(bundle.image_format, '?')}")
            print(f"  Data size: {len(bundle.image_data)} bytes")
            if bundle.tlut_data:
                print(f"  TLUT: {bundle.tlut_n_entries} entries, "
                      f"{len(bundle.tlut_data)} bytes")
            print(f"  TObj flags: 0x{bundle.blend_flags:08X}")
            print(f"  Rendermode: 0x{bundle.rendermode:08X}")
        else:
            print("No texture found")
    else:
        print("Extracting textures from all known stages...")
        textures = extract_all_stage_textures(blocks_dir)
        print(f"\nExtracted {len(textures)} texture bundles:")
        for name, bundle in textures.items():
            print(f"  {name}: {bundle}")
