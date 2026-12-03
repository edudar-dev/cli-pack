"""Unit tests for cli_pack.binary."""

from pathlib import Path
import struct
import tempfile
import unittest

from cli_pack.binary import (
    BinaryInspectionError,
    InspectedTargetCompat,
    LinuxBinaryInfo,
    MacosBinaryInfo,
    WindowsBinaryInfo,
    inspect_elf,
    inspect_macho,
    inspect_pe,
    inspect_target_binaries,
)
from cli_pack.targets import get_target_spec


def _pack_macho_version(major: int, minor: int, patch: int = 0) -> int:
    return ((major & 0xFFFF) << 16) | ((minor & 0xFF) << 8) | (patch & 0xFF)


def _build_macho_64(
    cputype: int,
    *,
    build_minos: tuple[int, int, int] | None = None,
    min_macosx: tuple[int, int, int] | None = None,
    endian: str = "<",
) -> bytes:
    cmds = bytearray()
    ncmds = 0
    if build_minos is not None:
        packed_ver = _pack_macho_version(*build_minos)
        cmds.extend(
            struct.pack(
                f"{endian}6I",
                0x32,  # LC_BUILD_VERSION
                24,
                1,  # PLATFORM_MACOS
                packed_ver,
                packed_ver,
                0,
            )
        )
        ncmds += 1
    if min_macosx is not None:
        packed_ver = _pack_macho_version(*min_macosx)
        cmds.extend(
            struct.pack(
                f"{endian}4I",
                0x24,  # LC_VERSION_MIN_MACOSX
                16,
                packed_ver,
                packed_ver,
            )
        )
        ncmds += 1

    header = struct.pack(
        f"{endian}8I",
        0xFEEDFACF,  # MH_MAGIC_64
        cputype,
        0,
        2,  # MH_EXECUTE
        ncmds,
        len(cmds),
        0,
        0,
    )
    return header + bytes(cmds)


def _build_fat_macho(
    slices: list[tuple[int, bytes]],
    *,
    use_64: bool = False,
) -> bytes:
    magic = 0xCAFEBABF if use_64 else 0xCAFEBABE
    entry_size = 32 if use_64 else 20
    header_size = 8 + len(slices) * entry_size

    entries = bytearray()
    payload = bytearray()
    offset = header_size
    for cputype, slice_bytes in slices:
        if use_64:
            entries.extend(struct.pack(">2I2Q2I", cputype, 0, offset, len(slice_bytes), 14, 0))
        else:
            entries.extend(struct.pack(">5I", cputype, 0, offset, len(slice_bytes), 14))
        payload.extend(slice_bytes)
        offset += len(slice_bytes)

    return struct.pack(">2I", magic, len(slices)) + bytes(entries) + bytes(payload)


def _build_elf64(
    e_machine: int,
    *,
    interp: str | None = None,
    dt_tags: list[int] | None = None,
    glibc_versions: list[str] | None = None,
    strip_sections: bool = False,
    endian: str = "<",
) -> bytes:
    ei_data = 1 if endian == "<" else 2
    e_ident = b"\x7fELF" + bytes([2, ei_data, 1, 0]) + b"\x00" * 8

    phdrs: list[tuple[int, int, int, int]] = []  # (p_type, p_offset, p_filesz, p_flags)
    data_chunks = bytearray()
    base_offset = 64  # ELF64 header

    # Reserve space for up to 2 program headers (56 bytes each)
    num_phdrs = (1 if interp is not None else 0) + (1 if dt_tags is not None else 0)
    phoff = base_offset if num_phdrs > 0 else 0
    cursor = base_offset + num_phdrs * 56

    if interp is not None:
        interp_bytes = interp.encode("utf-8") + b"\x00"
        phdrs.append((3, cursor, len(interp_bytes), 4))  # PT_INTERP
        data_chunks.extend(interp_bytes)
        cursor += len(interp_bytes)

    if dt_tags is not None:
        dyn_bytes = bytearray()
        for tag in dt_tags:
            dyn_bytes.extend(struct.pack(f"{endian}qQ", tag, 0))
        dyn_bytes.extend(struct.pack(f"{endian}qQ", 0, 0))  # DT_NULL
        phdrs.append((2, cursor, len(dyn_bytes), 6))  # PT_DYNAMIC
        data_chunks.extend(dyn_bytes)
        cursor += len(dyn_bytes)

    shdrs = bytearray()
    e_shoff = 0
    e_shnum = 0
    if glibc_versions is not None and not strip_sections:
        # Build .dynstr and .gnu.version_r
        dynstr = bytearray(b"\x00")
        name_offsets: list[int] = []
        for ver in glibc_versions:
            name_offsets.append(len(dynstr))
            dynstr.extend(ver.encode("utf-8") + b"\x00")

        dynstr_offset = cursor
        data_chunks.extend(dynstr)
        cursor += len(dynstr)

        verneed = bytearray()
        verneed.extend(
            struct.pack(
                f"{endian}2H3I",
                1,
                len(name_offsets),
                0,
                16,  # vn_aux immediately follows Verneed
                0,
            )
        )
        for idx, name_off in enumerate(name_offsets):
            vna_next = 16 if idx + 1 < len(name_offsets) else 0
            verneed.extend(struct.pack(f"{endian}I2H2I", 0, 0, idx + 2, name_off, vna_next))

        verneed_offset = cursor
        data_chunks.extend(verneed)
        cursor += len(verneed)

        e_shoff = cursor
        e_shnum = 3  # null, .dynstr, .gnu.version_r
        shdr_fmt = f"{endian}2I4Q2I2Q"
        shdrs.extend(struct.pack(shdr_fmt, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0))
        shdrs.extend(
            struct.pack(shdr_fmt, 0, 3, 2, 0, dynstr_offset, len(dynstr), 0, 0, 1, 0)
        )
        shdrs.extend(
            struct.pack(
                shdr_fmt,
                0,
                0x6FFFFFFE,  # SHT_GNU_VERNEED
                2,
                0,
                verneed_offset,
                len(verneed),
                1,  # sh_link -> .dynstr
                1,
                8,
                0,
            )
        )

    ehdr = struct.pack(
        f"{endian}16s2HI3QI6H",
        e_ident,
        2,  # ET_EXEC
        e_machine,
        1,
        0,
        phoff,
        e_shoff,
        0,
        64,
        56,
        num_phdrs,
        64,
        e_shnum,
        0,
    )

    phdr_bytes = bytearray()
    for p_type, p_offset, p_filesz, p_flags in phdrs:
        phdr_bytes.extend(
            struct.pack(f"{endian}2I6Q", p_type, p_flags, p_offset, 0, 0, p_filesz, p_filesz, 8)
        )

    return ehdr + bytes(phdr_bytes) + bytes(data_chunks) + bytes(shdrs)


def _build_pe(
    machine: int,
    subsystem_version: tuple[int, int],
    *,
    pe32_plus: bool = True,
) -> bytes:
    dos_header = bytearray(64)
    dos_header[0:2] = b"MZ"
    e_lfanew = 64
    struct.pack_into("<I", dos_header, 0x3C, e_lfanew)

    opt_magic = 0x20B if pe32_plus else 0x10B
    opt_size = 112 if pe32_plus else 96
    coff_header = struct.pack("<2H3I2H", machine, 0, 0, 0, 0, opt_size, 0x22)

    opt_header = bytearray(opt_size)
    struct.pack_into("<H", opt_header, 0, opt_magic)
    struct.pack_into("<2H", opt_header, 48, subsystem_version[0], subsystem_version[1])

    return bytes(dos_header) + b"PE\x00\x00" + coff_header + bytes(opt_header)


class MachoInspectionTests(unittest.TestCase):
    def test_macho_64_lc_build_version_variants(self) -> None:
        cases = [
            (0x0100000C, "arm64", (11, 0, 0)),
            (0x0100000C, "arm64", (12, 0, 0)),
            (0x0100000C, "arm64", (15, 2, 0)),
            (0x0100000C, "arm64", (26, 0, 0)),
            (0x01000007, "x64", (12, 3, 1)),
        ]
        for cputype, expected_arch, expected_ver in cases:
            data = _build_macho_64(cputype, build_minos=expected_ver)
            info = inspect_macho(data)
            self.assertEqual(
                info,
                MacosBinaryInfo(arches=(expected_arch,), min_macos=expected_ver),
            )

    def test_macho_legacy_lc_version_min_macosx(self) -> None:
        data = _build_macho_64(0x01000007, min_macosx=(10, 15, 0))
        self.assertEqual(
            inspect_macho(data),
            MacosBinaryInfo(arches=("x64",), min_macos=(10, 15, 0)),
        )

    def test_fat_macho_slices_and_arch_selection(self) -> None:
        arm_slice = _build_macho_64(0x0100000C, build_minos=(11, 0, 0))
        x64_slice = _build_macho_64(0x01000007, min_macosx=(10, 15, 0))
        for use_64 in (False, True):
            fat = _build_fat_macho(
                [(0x0100000C, arm_slice), (0x01000007, x64_slice)],
                use_64=use_64,
            )
            self.assertEqual(
                inspect_macho(fat),
                MacosBinaryInfo(arches=("arm64", "x64"), min_macos=(11, 0, 0)),
            )
            self.assertEqual(
                inspect_macho(fat, arch="arm64"),
                MacosBinaryInfo(arches=("arm64",), min_macos=(11, 0, 0)),
            )
            self.assertEqual(
                inspect_macho(fat, arch="x64"),
                MacosBinaryInfo(arches=("x64",), min_macos=(10, 15, 0)),
            )

        arm_only_fat = _build_fat_macho([(0x0100000C, arm_slice)])
        with self.assertRaises(BinaryInspectionError):
            inspect_macho(arm_only_fat, arch="x64")

    def test_non_macho_and_java_class_return_none(self) -> None:
        self.assertIsNone(inspect_macho(b"#!/bin/sh\necho hi\n"))
        # Java .class magic 0xcafebabe + minor 0 + major 52 (0x34)
        java_class = struct.pack(">IHH", 0xCAFEBABE, 0, 52) + b"\x00" * 16
        self.assertIsNone(inspect_macho(java_class))


class ElfInspectionTests(unittest.TestCase):
    def test_elf_static_and_static_pie(self) -> None:
        static_x64 = _build_elf64(62)
        self.assertEqual(
            inspect_elf(static_x64),
            LinuxBinaryInfo(arch="x64", abi="static", min_glibc=None),
        )

        static_pie_arm64 = _build_elf64(183, dt_tags=[])
        self.assertEqual(
            inspect_elf(static_pie_arm64),
            LinuxBinaryInfo(arch="arm64", abi="static", min_glibc=None),
        )

    def test_elf_dynamic_without_interp_raises(self) -> None:
        bad_elf = _build_elf64(62, dt_tags=[1])  # DT_NEEDED without PT_INTERP
        with self.assertRaises(BinaryInspectionError):
            inspect_elf(bad_elf)

    def test_elf_musl(self) -> None:
        musl_x64 = _build_elf64(62, interp="/lib/ld-musl-x86_64.so.1", dt_tags=[1])
        self.assertEqual(
            inspect_elf(musl_x64),
            LinuxBinaryInfo(arch="x64", abi="musl", min_glibc=None),
        )

    def test_elf_glibc_verneed_and_stripped_fallback(self) -> None:
        glibc_217 = _build_elf64(
            62,
            interp="/lib64/ld-linux-x86-64.so.2",
            dt_tags=[1],
            glibc_versions=["GLIBC_2.2.5", "GLIBC_2.17"],
        )
        self.assertEqual(
            inspect_elf(glibc_217),
            LinuxBinaryInfo(arch="x64", abi="glibc", min_glibc=(2, 17)),
        )

        glibc_239 = _build_elf64(
            183,
            interp="/lib/ld-linux-aarch64.so.1",
            dt_tags=[1],
            glibc_versions=["GLIBC_2.17", "GLIBC_2.35", "GLIBC_2.39"],
        )
        self.assertEqual(
            inspect_elf(glibc_239),
            LinuxBinaryInfo(arch="arm64", abi="glibc", min_glibc=(2, 39)),
        )

        stripped = _build_elf64(
            62,
            interp="/lib64/ld-linux-x86-64.so.2",
            dt_tags=[1],
            glibc_versions=["GLIBC_2.35"],
            strip_sections=True,
        )
        self.assertEqual(
            inspect_elf(stripped),
            LinuxBinaryInfo(arch="x64", abi="glibc", min_glibc=None),
        )

    def test_non_elf_returns_none(self) -> None:
        self.assertIsNone(inspect_elf(b"#!/usr/bin/env python3\n"))


class PeInspectionTests(unittest.TestCase):
    def test_pe_x64_and_arm64_subsystem_versions(self) -> None:
        pe_x64 = _build_pe(0x8664, (6, 0), pe32_plus=True)
        self.assertEqual(
            inspect_pe(pe_x64),
            WindowsBinaryInfo(arch="x64", min_windows=(6, 0)),
        )

        pe_arm64 = _build_pe(0xAA64, (10, 0), pe32_plus=True)
        self.assertEqual(
            inspect_pe(pe_arm64),
            WindowsBinaryInfo(arch="arm64", min_windows=(10, 0)),
        )

        pe32 = _build_pe(0x8664, (6, 1), pe32_plus=False)
        self.assertEqual(
            inspect_pe(pe32),
            WindowsBinaryInfo(arch="x64", min_windows=(6, 1)),
        )

    def test_pe_truncated_mz_stub_returns_none(self) -> None:
        self.assertIsNone(inspect_pe(b"MZ"))
        self.assertIsNone(inspect_pe(b"#!/bin/sh\n"))


class AggregateTargetInspectionTests(unittest.TestCase):
    def test_arch_mismatch_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bin_path = Path(tmp) / "tool"
            bin_path.write_bytes(_build_elf64(62))
            with self.assertRaises(BinaryInspectionError):
                inspect_target_binaries({"tool": bin_path}, get_target_spec("linux-arm64"))

    def test_os_mismatch_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bin_path = Path(tmp) / "tool"
            bin_path.write_bytes(_build_elf64(62))
            with self.assertRaises(BinaryInspectionError):
                inspect_target_binaries({"tool": bin_path}, get_target_spec("macos-x64"))

    def test_mixed_glibc_and_musl_sidecars_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            main = Path(tmp) / "main"
            sidecar = Path(tmp) / "sidecar"
            main.write_bytes(
                _build_elf64(
                    62,
                    interp="/lib64/ld-linux-x86-64.so.2",
                    dt_tags=[1],
                    glibc_versions=["GLIBC_2.31"],
                )
            )
            sidecar.write_bytes(_build_elf64(62, interp="/lib/ld-musl-x86_64.so.1", dt_tags=[1]))
            with self.assertRaises(BinaryInspectionError):
                inspect_target_binaries(
                    {"main": main, "sidecar": sidecar},
                    get_target_spec("linux-x64"),
                )

    def test_script_only_and_stub_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "tool"
            script.write_text("#!/bin/sh\necho hello\n", encoding="utf-8")
            self.assertEqual(
                inspect_target_binaries({"tool": script}, get_target_spec("linux-x64")),
                InspectedTargetCompat(),
            )

            stub = Path(tmp) / "tool.exe"
            stub.write_bytes(b"MZ")
            self.assertEqual(
                inspect_target_binaries({"tool.exe": stub}, get_target_spec("windows-x64")),
                InspectedTargetCompat(),
            )

    def test_macos_and_windows_aggregation_takes_max(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            m1 = Path(tmp) / "m1"
            m2 = Path(tmp) / "m2"
            m1.write_bytes(_build_macho_64(0x0100000C, build_minos=(11, 0, 0)))
            m2.write_bytes(_build_macho_64(0x0100000C, build_minos=(13, 2, 0)))
            self.assertEqual(
                inspect_target_binaries({"m1": m1, "m2": m2}, get_target_spec("macos-arm64")),
                InspectedTargetCompat(
                    macos=MacosBinaryInfo(arches=("arm64",), min_macos=(13, 2, 0))
                ),
            )

            w1 = Path(tmp) / "w1.exe"
            w2 = Path(tmp) / "w2.exe"
            w1.write_bytes(_build_pe(0x8664, (6, 0)))
            w2.write_bytes(_build_pe(0x8664, (10, 0)))
            self.assertEqual(
                inspect_target_binaries({"w1": w1, "w2": w2}, get_target_spec("windows-x64")),
                InspectedTargetCompat(
                    windows=WindowsBinaryInfo(arch="x64", min_windows=(10, 0))
                ),
            )


if __name__ == "__main__":
    unittest.main()