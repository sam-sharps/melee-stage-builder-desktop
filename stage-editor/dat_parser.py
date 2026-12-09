#!/usr/bin/env -S uv run python
"""
HAL DAT file parser for Melee stage files.

Reads a .dat file and extracts root nodes, collision data, model groups,
and general points. All binary data is big-endian.
"""

import struct
import os
import sys


class DatFile:
    """Parsed HAL DAT file."""

    def __init__(self, filepath):
        with open(filepath, "rb") as f:
            self.raw = f.read()
        self.filepath = filepath
        self._parse_header()
        self._parse_sections()

    # ------------------------------------------------------------------ header

    def _parse_header(self):
        r = self.raw
        self.file_size = _u32(r, 0x00)
        self.data_block_size = _u32(r, 0x04)
        self.reloc_count = _u32(r, 0x08)
        self.root_count = _u32(r, 0x0C)
        self.extern_count = _u32(r, 0x10)

        self.data_block_start = 0x20
        self.reloc_table_start = self.data_block_start + self.data_block_size
        self.root_table_start = self.reloc_table_start + self.reloc_count * 4
        self.extern_table_start = self.root_table_start + self.root_count * 8
        self.string_table_start = self.extern_table_start + self.extern_count * 8

    # ------------------------------------------------------- data block access

    def _doff(self, data_offset):
        """Convert a data-block-relative offset to file offset."""
        return self.data_block_start + data_offset

    def ptr(self, off):
        return _u32(self.raw, self._doff(off))

    def u32(self, off):
        return _u32(self.raw, self._doff(off))

    def s32(self, off):
        return _s32(self.raw, self._doff(off))

    def u16(self, off):
        return _u16(self.raw, self._doff(off))

    def s16(self, off):
        return _s16(self.raw, self._doff(off))

    def f32(self, off):
        return _f32(self.raw, self._doff(off))

    def u8(self, off):
        return self.raw[self._doff(off)]

    # --------------------------------------------------------- section parsing

    def _parse_sections(self):
        self._parse_relocs()
        self._parse_root_nodes()
        self._parse_extern_nodes()
        self._build_root_map()

    def _parse_relocs(self):
        self.relocs = []
        for i in range(self.reloc_count):
            off = self.reloc_table_start + i * 4
            self.relocs.append(_u32(self.raw, off))

    def _parse_root_nodes(self):
        self.roots = []
        for i in range(self.root_count):
            off = self.root_table_start + i * 8
            data_off = _u32(self.raw, off)
            str_off = _u32(self.raw, off + 4)
            name = _read_cstring(self.raw, self.string_table_start + str_off)
            self.roots.append((data_off, name))

    def _parse_extern_nodes(self):
        self.externs = []
        for i in range(self.extern_count):
            off = self.extern_table_start + i * 8
            data_off = _u32(self.raw, off)
            str_off = _u32(self.raw, off + 4)
            name = _read_cstring(self.raw, self.string_table_start + str_off)
            self.externs.append((data_off, name))

    def _build_root_map(self):
        self.root_map = {}
        for data_off, name in self.roots:
            self.root_map[name] = data_off

    # -------------------------------------------------------- collision parser

    def get_coll_data(self):
        """Parse the coll_data root node (MapCollData)."""
        if "coll_data" not in self.root_map:
            return None
        base = self.root_map["coll_data"]
        coll = CollData()

        verts_ptr = self.ptr(base + 0x00)
        coll.vert_count = self.s32(base + 0x04)
        lines_ptr = self.ptr(base + 0x08)
        coll.line_count = self.s32(base + 0x0C)
        coll.floor_start = self.s16(base + 0x10)
        coll.floor_count = self.s16(base + 0x12)
        coll.ceil_start = self.s16(base + 0x14)
        coll.ceil_count = self.s16(base + 0x16)
        coll.rwall_start = self.s16(base + 0x18)
        coll.rwall_count = self.s16(base + 0x1A)
        coll.lwall_start = self.s16(base + 0x1C)
        coll.lwall_count = self.s16(base + 0x1E)
        coll.dyn_start = self.s16(base + 0x20)
        coll.dyn_count = self.s16(base + 0x22)
        joints_ptr = self.ptr(base + 0x24)
        coll.joint_count = self.s32(base + 0x28)

        # Parse vertices
        coll.vertices = []
        for i in range(coll.vert_count):
            off = verts_ptr + i * 8
            x = self.f32(off)
            y = self.f32(off + 4)
            coll.vertices.append((x, y))

        # Parse lines
        coll.lines = []
        for i in range(coll.line_count):
            off = lines_ptr + i * 0x10
            line = MapLine()
            line.v0 = self.u16(off + 0x00)
            line.v1 = self.u16(off + 0x02)
            line.prev0 = self.s16(off + 0x04)
            line.next0 = self.s16(off + 0x06)
            line.prev1 = self.s16(off + 0x08)
            line.next1 = self.s16(off + 0x0A)
            line.hi_flags = self.u16(off + 0x0C)
            line.lo_flags = self.u16(off + 0x0E)
            coll.lines.append(line)

        # Parse joints
        coll.joints = []
        for i in range(coll.joint_count):
            off = joints_ptr + i * 0x28
            joint = MapJoint()
            joint.floor_start = self.s16(off + 0x00)
            joint.floor_count = self.s16(off + 0x02)
            joint.ceil_start = self.s16(off + 0x04)
            joint.ceil_count = self.s16(off + 0x06)
            joint.rwall_start = self.s16(off + 0x08)
            joint.rwall_count = self.s16(off + 0x0A)
            joint.lwall_start = self.s16(off + 0x0C)
            joint.lwall_count = self.s16(off + 0x0E)
            joint.dyn_start = self.s16(off + 0x10)
            joint.dyn_count = self.s16(off + 0x12)
            joint.left = self.f32(off + 0x14)
            joint.bottom = self.f32(off + 0x18)
            joint.right = self.f32(off + 0x1C)
            joint.top = self.f32(off + 0x20)
            joint.vtx_start = self.s16(off + 0x24)
            joint.vtx_count = self.s16(off + 0x26)
            coll.joints.append(joint)

        return coll

    # --------------------------------------------------------- map_head parser

    def get_map_head(self):
        """Parse the map_head root node (UnkStageDat)."""
        if "map_head" not in self.root_map:
            return None
        base = self.root_map["map_head"]
        mh = MapHead()

        # Background model groups (unk0/unk4)
        bg_ptr = self.ptr(base + 0x00)
        mh.bg_model_count = self.u32(base + 0x04)
        mh.bg_models = []
        for i in range(mh.bg_model_count):
            mh.bg_models.append(self.ptr(bg_ptr + i * 4))

        # Model group descriptors (unk8/unkC)
        desc_ptr = self.ptr(base + 0x08)
        mh.model_desc_count = self.u32(base + 0x0C)
        mh.model_descs = []
        for i in range(mh.model_desc_count):
            off = desc_ptr + i * 0x34
            desc = ModelDesc()
            desc.joint_ptr = self.ptr(off + 0x00)
            desc.anim_joint_ptr = self.u32(off + 0x04)
            desc.mat_anim_ptr = self.u32(off + 0x08)
            desc.shape_anim_ptr = self.u32(off + 0x0C)
            desc.camera_desc_ptr = self.u32(off + 0x10)
            desc.unk14 = self.u32(off + 0x14)
            desc.light_desc_ptr = self.u32(off + 0x18)
            desc.fog_desc_ptr = self.u32(off + 0x1C)
            # +0x20: general points S16Vec3 array ptr
            desc.gen_pts_ptr = self.u32(off + 0x20)
            desc.gen_pts_count = self.u32(off + 0x24)
            desc.unk28 = self.u32(off + 0x28)
            desc.unk2C = self.u32(off + 0x2C)
            desc.unk30 = self.u32(off + 0x30)
            mh.model_descs.append(desc)

        # Splines (unk10/unk14)
        mh.spline_ptr = self.u32(base + 0x10)
        mh.spline_count = self.u32(base + 0x14)

        # General points array at +0x18/+0x1C (per-model-group JObj ptrs)
        gp_array_ptr = self.u32(base + 0x18)
        mh.general_points_count = self.u32(base + 0x1C)
        mh.general_points = []
        if gp_array_ptr != 0:
            for i in range(mh.general_points_count):
                off = gp_array_ptr + i * 8
                ptr = self.ptr(off)
                val = self.u32(off + 4)
                mh.general_points.append((ptr, val))

        # unk20/unk24
        mh.unk20_ptr = self.u32(base + 0x20)
        mh.unk20_count = self.u32(base + 0x24)

        # JObj root pointers for effects/particles (unk28/unk2C)
        fx_ptr = self.u32(base + 0x28)
        mh.fx_count = self.u32(base + 0x2C)
        mh.fx_roots = []
        if fx_ptr != 0:
            for i in range(mh.fx_count):
                mh.fx_roots.append(self.ptr(fx_ptr + i * 4))

        return mh

    # ----------------------------------------------------- grGroundParam parser

    def get_ground_param(self):
        """Parse the grGroundParam root node."""
        if "grGroundParam" not in self.root_map:
            return None
        base = self.root_map["grGroundParam"]
        gp = GroundParam()
        gp.data_offset = base

        # Read the raw bytes for template copying
        file_off = self._doff(base)
        gp.raw_bytes = self.raw[file_off : file_off + 0xDC]

        # Key fields
        gp.cam_height_smoothing = self.f32(base + 0x00)
        # +0x04: packed s16 fields
        # Camera angles
        gp.cam_fov = self.f32(base + 0x40)
        gp.cam_dist_min = self.f32(base + 0x44)
        gp.cam_dist_max = self.f32(base + 0x48)
        gp.pause_min_z = self.f32(base + 0x54)
        gp.pause_max_z = self.f32(base + 0x58)
        gp.cam_angle_up = self.f32(base + 0x5C)
        gp.cam_angle_down = self.f32(base + 0x60)

        # BGM pointer at +0xB0
        gp.bgm_ptr = self.u32(base + 0xB0)
        gp.bgm_count = self.u32(base + 0xB4)

        return gp

    # ------------------------------------------------------------- JObj walker

    def walk_jobj_tree(self, root_offset, max_depth=20):
        """Walk a JObj tree and return a list of JObj nodes."""
        nodes = []
        self._walk_jobj(root_offset, nodes, 0, max_depth, set())
        return nodes

    def _walk_jobj(self, off, nodes, depth, max_depth, visited):
        if off == 0 or off in visited or depth > max_depth:
            return
        if off >= self.data_block_size:
            return
        visited.add(off)

        node = JObj()
        node.offset = off
        node.depth = depth
        node.flags = self.u32(off + 0x04)
        node.child_ptr = self.u32(off + 0x08)
        node.next_ptr = self.u32(off + 0x0C)
        node.dobj_ptr = self.u32(off + 0x10)
        node.rx = self.f32(off + 0x14)
        node.ry = self.f32(off + 0x18)
        node.rz = self.f32(off + 0x1C)
        node.sx = self.f32(off + 0x20)
        node.sy = self.f32(off + 0x24)
        node.sz = self.f32(off + 0x28)
        node.tx = self.f32(off + 0x2C)
        node.ty = self.f32(off + 0x30)
        node.tz = self.f32(off + 0x34)

        # Count DOBjs
        node.dobj_count = 0
        dptr = node.dobj_ptr
        dvisited = set()
        while dptr != 0 and dptr < self.data_block_size and dptr not in dvisited:
            dvisited.add(dptr)
            node.dobj_count += 1
            dptr = self.u32(dptr + 0x04)

        nodes.append(node)

        if node.child_ptr:
            self._walk_jobj(node.child_ptr, nodes, depth + 1, max_depth, visited)
        if node.next_ptr:
            self._walk_jobj(node.next_ptr, nodes, depth, max_depth, visited)

    # ------------------------------------------------------------- print/debug

    def print_summary(self):
        basename = os.path.basename(self.filepath)
        print(f"=== {basename} ({self.file_size} bytes) ===")
        print(f"  Data block: {self.data_block_size} bytes")
        print(f"  Relocations: {self.reloc_count}")
        print(f"  Root nodes: {self.root_count}")
        print(f"  Extern nodes: {self.extern_count}")

        print(f"\nRoot nodes:")
        for data_off, name in self.roots:
            print(f"  0x{data_off:08X}  {name}")

        if self.externs:
            print(f"\nExtern nodes:")
            for data_off, name in self.externs:
                print(f"  0x{data_off:08X}  {name}")

        # Collision data
        coll = self.get_coll_data()
        if coll:
            print(f"\n--- Collision Data ---")
            print(f"  Vertices: {coll.vert_count}")
            print(f"  Lines: {coll.line_count}")
            print(
                f"    Floors: {coll.floor_count} (start {coll.floor_start})"
            )
            print(
                f"    Ceilings: {coll.ceil_count} (start {coll.ceil_start})"
            )
            print(
                f"    Right walls: {coll.rwall_count} (start {coll.rwall_start})"
            )
            print(
                f"    Left walls: {coll.lwall_count} (start {coll.lwall_start})"
            )
            print(
                f"    Dynamic: {coll.dyn_count} (start {coll.dyn_start})"
            )
            print(f"  Joints: {coll.joint_count}")

            print(f"\n  Vertices:")
            for i, (x, y) in enumerate(coll.vertices):
                print(f"    v[{i:2d}]: ({x:8.2f}, {y:8.2f})")

            print(f"\n  Lines:")
            for i, line in enumerate(coll.lines):
                v0 = coll.vertices[line.v0]
                v1 = coll.vertices[line.v1]
                direction = line.hi_flags & 0xF
                material = line.lo_flags & 0xFF
                lo_prop = (line.lo_flags >> 8) & 0xFF
                dir_names = {
                    1: "floor",
                    2: "ceiling",
                    4: "rwall",
                    8: "lwall",
                }
                dname = dir_names.get(direction, f"0x{direction:X}")
                flags_parts = []
                if lo_prop == 0x01:
                    flags_parts.append("DropThrough")
                if lo_prop == 0x02:
                    flags_parts.append("LedgeGrab")
                # Also check hi_flags upper byte for legacy display
                if (line.hi_flags >> 8) & 1:
                    flags_parts.append("hi:platform")
                if (line.hi_flags >> 9) & 1:
                    flags_parts.append("hi:ledge")
                flags_str = (
                    (" [" + ", ".join(flags_parts) + "]") if flags_parts else ""
                )
                link_str = ""
                if line.prev0 != -1 or line.next0 != -1:
                    link_str = f"  prev={line.prev0} next={line.next0}"
                print(
                    f"    L[{i:2d}]: v{line.v0}({v0[0]:.1f},{v0[1]:.1f}) -> "
                    f"v{line.v1}({v1[0]:.1f},{v1[1]:.1f})  "
                    f"hi=0x{line.hi_flags:04X} lo=0x{line.lo_flags:04X} "
                    f"{dname}{flags_str}{link_str}"
                )

            print(f"\n  Joints:")
            for i, joint in enumerate(coll.joints):
                print(
                    f"    J[{i}]: floor({joint.floor_start},{joint.floor_count}) "
                    f"ceil({joint.ceil_start},{joint.ceil_count}) "
                    f"rwall({joint.rwall_start},{joint.rwall_count}) "
                    f"lwall({joint.lwall_start},{joint.lwall_count}) "
                    f"dyn({joint.dyn_start},{joint.dyn_count})"
                )
                print(
                    f"      bounds=({joint.left:.1f}, {joint.bottom:.1f}, "
                    f"{joint.right:.1f}, {joint.top:.1f})  "
                    f"vtx=({joint.vtx_start}, {joint.vtx_count})"
                )

        # Map head
        mh = self.get_map_head()
        if mh:
            print(f"\n--- Map Head ---")
            print(f"  Background models: {mh.bg_model_count}")
            for i, ptr in enumerate(mh.bg_models):
                print(f"    [{i}] JObj root at 0x{ptr:08X}")
            print(f"  Model descriptors: {mh.model_desc_count}")
            for i, desc in enumerate(mh.model_descs):
                nodes = self.walk_jobj_tree(desc.joint_ptr)
                dobj_total = sum(n.dobj_count for n in nodes)
                print(
                    f"    [{i}] JObj=0x{desc.joint_ptr:08X}  "
                    f"{len(nodes)} joints, {dobj_total} dobjs"
                )
            print(f"  General points (x18): {mh.general_points_count}")
            print(f"  FX roots (x28): {mh.fx_count}")

        # Ground param
        gp = self.get_ground_param()
        if gp:
            print(f"\n--- Ground Param ---")
            print(f"  Camera FOV: {gp.cam_fov:.1f}")
            print(f"  Camera dist: {gp.cam_dist_min:.1f} - {gp.cam_dist_max:.1f}")
            print(f"  Pause Z: {gp.pause_min_z:.1f} - {gp.pause_max_z:.1f}")
            print(f"  Camera angles: up={gp.cam_angle_up:.1f} down={gp.cam_angle_down:.1f}")
            print(f"  BGM entries: {gp.bgm_count}")


# ================================================================= data types


class CollData:
    """Parsed collision data."""

    pass


class MapLine:
    """A collision line segment."""

    @property
    def direction(self):
        return self.hi_flags & 0xF

    @property
    def is_platform(self):
        return bool((self.hi_flags >> 8) & 1)

    @property
    def is_ledge(self):
        return bool((self.hi_flags >> 9) & 1)

    @property
    def material(self):
        return self.lo_flags & 0xFF

    @property
    def property(self):
        return (self.lo_flags >> 8) & 0xFF


class MapJoint:
    """A collision joint/group."""

    pass


class MapHead:
    """Parsed map_head structure."""

    pass


class ModelDesc:
    """A model group descriptor (UnkStageDat_x8_t)."""

    pass


class GroundParam:
    """Parsed grGroundParam (UnkStage6B0)."""

    pass


class JObj:
    """A parsed JObj node."""

    pass


# ============================================================ binary helpers


def _u32(buf, off):
    return struct.unpack_from(">I", buf, off)[0]


def _s32(buf, off):
    return struct.unpack_from(">i", buf, off)[0]


def _u16(buf, off):
    return struct.unpack_from(">H", buf, off)[0]


def _s16(buf, off):
    return struct.unpack_from(">h", buf, off)[0]


def _f32(buf, off):
    return struct.unpack_from(">f", buf, off)[0]


def _read_cstring(buf, off):
    end = buf.index(b"\x00", off)
    return buf[off:end].decode("ascii")


# ================================================================= entry point

if __name__ == "__main__":
    script_dir = os.path.dirname(os.path.abspath(__file__))

    if len(sys.argv) > 1:
        path = sys.argv[1]
    else:
        path = os.path.join(script_dir, "blocks", "raw", "GrNBa.dat")

    if not os.path.isfile(path):
        print(f"ERROR: File not found: {path}")
        sys.exit(1)

    dat = DatFile(path)
    dat.print_summary()
