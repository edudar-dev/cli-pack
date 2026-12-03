"""Pure-Python binary header inspection for Mach-O, ELF, and PE executables."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
import re
import struct
from typing import Literal

from cli_pack.targets import TargetSpec

# Mach-O magics (read as big-endian uint32)
_MH_MAGIC_BE = 0xFEEDFACE
_MH_CIGAM_LE = 0xCEFAEDFE
_MH_MAGIC_64_BE = 0xFEEDFACF
_MH_CIGAM_64_LE = 0xCFFAEDFE
_FAT_MAGIC_BE = 0xCAFEBABE
_FAT_CIGAM_LE = 0xBEBAFECA
_FAT_MAGIC_64_BE = 0xCAFEBABF
_FAT_CIGAM_64_LE = 0xBFBAFECA

_CPU_TYPE_X86_64 = 0x01000007
_CPU_TYPE_ARM64 = 0x0100000C
_MACHO_ARCH_MAP: dict[int, str] = {
    _CPU_TYPE_ARM64: "arm64",
    _CPU_TYPE_X86_64: "x64",
}

_LC_VERSION_MIN_MACOSX = 0x24
_LC_BUILD_VERSION = 0x32
_PLATFORM_MACOS = 1

# ELF constants
_ELF_MAGIC = b"\x7fELF"
_ELF_CLASS_32 = 1
_ELF_CLASS_64 = 2
_ELF_DATA_LE = 1
_ELF_DATA_BE = 2

_ELF_MACHINE_MAP: dict[int, str] = {
    62: "x64",     # EM_X86_64
    183: "arm64",  # EM_AARCH64
}

_PT_DYNAMIC = 2
_PT_INTERP = 3
_DT_NULL = 0
_DT_NEEDED = 1
_SHT_GNU_VERNEED = 0x6FFFFFFE
_GLIBC_VERSION_RE = re.compile(r"^GLIBC_(\d+)\.(\d+)(?:\.(\d+))?$")

# PE constants
_PE_MACHINE_MAP: dict[int, str] = {
    0x8664: "x64",
    0xAA64: "arm64",
}
_PE32_MAGIC = 0x10B
_PE32_PLUS_MAGIC = 0x20B


class BinaryInspectionError(RuntimeError):
    """Raised when a native binary is malformed or violates target expectations."""


@dataclass(frozen=True, slots=True)
class MacosBinaryInfo:
    """Compatibility metadata extracted from a Mach-O executable."""

    arches: tuple[str, ...]
    min_macos: tuple[int, int, int] | None


@dataclass(frozen=True, slots=True)
class LinuxBinaryInfo:
    """Compatibility metadata extracted from an ELF executable."""

    arch: str
    abi: Literal["static", "glibc", "musl"]
    min_glibc: tuple[int, int] | None


@dataclass(frozen=True, slots=True)
class WindowsBinaryInfo:
    """Compatibility metadata extracted from a PE executable."""

    arch: str
    min_windows: tuple[int, int] | None


@dataclass(frozen=True, slots=True)
class InspectedTargetCompat:
    """Aggregated binary compatibility metadata for a single release target."""

    macos: MacosBinaryInfo | None = None
    linux: LinuxBinaryInfo | None = None
    windows: WindowsBinaryInfo | None = None


def _decode_macho_version(packed: int) -> tuple[int, int, int]:
    return ((packed >> 16) & 0xFFFF, (packed >> 8) & 0xFF, packed & 0xFF)


def _map_macho_cputype(cputype: int) -> str:
    arch = _MACHO_ARCH_MAP.get(cputype)
    if arch is None:
        raise BinaryInspectionError(f"unsupported Mach-O cputype: 0x{cputype:08x}")
    return arch


def _inspect_thin_macho(data: bytes, endian: str, is_64: bool) -> MacosBinaryInfo:
    header_size = 32 if is_64 else 28
    if len(data) < header_size:
        raise BinaryInspectionError("truncated Mach-O header")

    if is_64:
        _magic, cputype, _cpusub, _ftype, ncmds, sizeofcmds, _flags, _res = struct.unpack_from(
            f"{endian}8I", data, 0
        )
    else:
        _magic, cputype, _cpusub, _ftype, ncmds, sizeofcmds, _flags = struct.unpack_from(
            f"{endian}7I", data, 0
        )

    arch = _map_macho_cputype(cputype)
    if header_size + sizeofcmds > len(data):
        raise BinaryInspectionError("truncated Mach-O load commands")

    versions: list[tuple[int, int, int]] = []
    offset = header_size
    end_offset = header_size + sizeofcmds
    for _ in range(ncmds):
        if offset + 8 > end_offset:
            raise BinaryInspectionError("truncated Mach-O load command header")
        cmd, cmdsize = struct.unpack_from(f"{endian}2I", data, offset)
        if cmdsize < 8 or offset + cmdsize > end_offset:
            raise BinaryInspectionError("invalid Mach-O load command size")

        if cmd == _LC_BUILD_VERSION:
            if cmdsize < 24:
                raise BinaryInspectionError("truncated LC_BUILD_VERSION command")
            platform, minos = struct.unpack_from(f"{endian}2I", data, offset + 8)
            if platform == _PLATFORM_MACOS:
                versions.append(_decode_macho_version(minos))
        elif cmd == _LC_VERSION_MIN_MACOSX:
            if cmdsize < 16:
                raise BinaryInspectionError("truncated LC_VERSION_MIN_MACOSX command")
            (version,) = struct.unpack_from(f"{endian}I", data, offset + 8)
            versions.append(_decode_macho_version(version))

        offset += cmdsize

    min_macos = max(versions) if versions else None
    return MacosBinaryInfo(arches=(arch,), min_macos=min_macos)


def _inspect_fat_macho(
    data: bytes,
    magic: int,
    endian: str,
    is_fat64: bool,
    *,
    arch: str | None = None,
) -> MacosBinaryInfo | None:
    if len(data) < 8:
        return None if magic == _FAT_MAGIC_BE else _raise_truncated_fat()

    (_magic, nfat_arch) = struct.unpack_from(f"{endian}2I", data, 0)
    # 0xcafebabe is also Java .class magic where bytes 4..8 are minor|major version (>= 45).
    if magic == _FAT_MAGIC_BE and (nfat_arch == 0 or nfat_arch > 32):
        return None
    if nfat_arch == 0 or nfat_arch > 32:
        raise BinaryInspectionError(f"invalid Mach-O fat slice count: {nfat_arch}")

    entry_size = 32 if is_fat64 else 20
    if 8 + nfat_arch * entry_size > len(data):
        raise BinaryInspectionError("truncated Mach-O fat header")

    slices: list[tuple[str, bytes]] = []
    for idx in range(nfat_arch):
        entry_offset = 8 + idx * entry_size
        if is_fat64:
            cputype, _cpusub, offset, size, _align, _res = struct.unpack_from(
                f"{endian}2I2Q2I", data, entry_offset
            )
        else:
            cputype, _cpusub, offset, size, _align = struct.unpack_from(
                f"{endian}5I", data, entry_offset
            )

        if size == 0 or offset + size > len(data):
            raise BinaryInspectionError("Mach-O fat slice extends past end of file")
        slice_arch = _map_macho_cputype(cputype)
        slices.append((slice_arch, data[offset : offset + size]))

    if arch is not None:
        matching = [slice_data for slice_arch, slice_data in slices if slice_arch == arch]
        if not matching:
            available = ", ".join(slice_arch for slice_arch, _ in slices)
            raise BinaryInspectionError(
                f"Mach-O fat binary does not contain {arch!r} slice (found: {available})"
            )
        return inspect_macho(matching[0], arch=arch)

    slice_infos = [inspect_macho(slice_data) for _slice_arch, slice_data in slices]
    arches = tuple(dict.fromkeys(a for info in slice_infos if info for a in info.arches))
    versions = [info.min_macos for info in slice_infos if info and info.min_macos is not None]
    return MacosBinaryInfo(arches=arches, min_macos=max(versions) if versions else None)


def _raise_truncated_fat() -> None:
    raise BinaryInspectionError("truncated Mach-O fat header")


def inspect_macho(data: bytes, *, arch: str | None = None) -> MacosBinaryInfo | None:
    """Inspect a Mach-O (thin or fat/universal) binary, returning None for non-Mach-O data."""
    if len(data) < 4:
        return None

    (magic,) = struct.unpack_from(">I", data, 0)
    thin_params: dict[int, tuple[str, bool]] = {
        _MH_MAGIC_64_BE: (">", True),
        _MH_CIGAM_64_LE: ("<", True),
        _MH_MAGIC_BE: (">", False),
        _MH_CIGAM_LE: ("<", False),
    }
    if magic in thin_params:
        endian, is_64 = thin_params[magic]
        info = _inspect_thin_macho(data, endian, is_64)
        if arch is not None and arch not in info.arches:
            raise BinaryInspectionError(
                f"Mach-O binary arch {info.arches[0]!r} does not match expected {arch!r}"
            )
        return info

    fat_params: dict[int, tuple[str, bool]] = {
        _FAT_MAGIC_BE: (">", False),
        _FAT_CIGAM_LE: ("<", False),
        _FAT_MAGIC_64_BE: (">", True),
        _FAT_CIGAM_64_LE: ("<", True),
    }
    if magic in fat_params:
        endian, is_fat64 = fat_params[magic]
        return _inspect_fat_macho(data, magic, endian, is_fat64, arch=arch)

    return None


def _has_dt_needed(data: bytes, endian: str, is_64: bool, offset: int, size: int) -> bool:
    entry_size = 16 if is_64 else 8
    entry_fmt = f"{endian}qQ" if is_64 else f"{endian}iI"
    pos = offset
    end = offset + size
    while pos + entry_size <= end:
        d_tag, _d_val = struct.unpack_from(entry_fmt, data, pos)
        if d_tag == _DT_NULL:
            break
        if d_tag == _DT_NEEDED:
            return True
        pos += entry_size
    return False


def _read_cstr(buf: bytes, offset: int) -> str:
    if offset < 0 or offset >= len(buf):
        raise BinaryInspectionError("ELF string table offset out of bounds")
    end = buf.find(b"\x00", offset)
    if end == -1:
        end = len(buf)
    return buf[offset:end].decode("utf-8", errors="replace")


def _parse_elf_verneed(
    data: bytes,
    endian: str,
    verneed_offset: int,
    verneed_size: int,
    dynstr: bytes,
) -> tuple[int, int] | None:
    if verneed_size == 0:
        return None
    if verneed_offset + verneed_size > len(data):
        raise BinaryInspectionError("ELF SHT_GNU_verneed section extends past end of file")

    max_ver: tuple[int, int, int] | None = None
    vn_pos = verneed_offset
    end = verneed_offset + verneed_size
    while vn_pos + 16 <= end:
        _vn_ver, vn_cnt, _vn_file, vn_aux, vn_next = struct.unpack_from(
            f"{endian}2H3I", data, vn_pos
        )
        vna_pos = vn_pos + vn_aux
        for _ in range(vn_cnt):
            if vna_pos + 16 > end:
                raise BinaryInspectionError("ELF Vernaux entry extends past SHT_GNU_verneed")
            _vna_hash, _vna_flags, _vna_other, vna_name, vna_next = struct.unpack_from(
                f"{endian}I2H2I", data, vna_pos
            )
            name = _read_cstr(dynstr, vna_name)
            match = _GLIBC_VERSION_RE.match(name)
            if match:
                ver = (
                    int(match.group(1)),
                    int(match.group(2)),
                    int(match.group(3) or 0),
                )
                if max_ver is None or ver > max_ver:
                    max_ver = ver
            if vna_next == 0:
                break
            vna_pos += vna_next

        if vn_next == 0:
            break
        vn_pos += vn_next

    if max_ver is None:
        return None
    return (max_ver[0], max_ver[1])


def _extract_min_glibc(
    data: bytes,
    endian: str,
    is_64: bool,
    e_shoff: int,
    e_shentsize: int,
    e_shnum: int,
) -> tuple[int, int] | None:
    if e_shoff == 0 or e_shnum == 0:
        return None
    min_shentsize = 64 if is_64 else 40
    if e_shentsize < min_shentsize or e_shoff + e_shnum * e_shentsize > len(data):
        raise BinaryInspectionError("truncated ELF section headers")

    shdr_fmt = f"{endian}2I4Q2I2Q" if is_64 else f"{endian}10I"
    sections: list[tuple[int, int, int, int]] = []
    for idx in range(e_shnum):
        fields = struct.unpack_from(shdr_fmt, data, e_shoff + idx * e_shentsize)
        sh_type = fields[1]
        sh_offset = fields[4]
        sh_size = fields[5]
        sh_link = fields[6]
        sections.append((sh_type, sh_offset, sh_size, sh_link))

    for sh_type, sh_offset, sh_size, sh_link in sections:
        if sh_type != _SHT_GNU_VERNEED:
            continue
        if sh_link >= len(sections):
            raise BinaryInspectionError("ELF SHT_GNU_verneed sh_link out of bounds")
        _str_type, str_offset, str_size, _str_link = sections[sh_link]
        if str_offset + str_size > len(data):
            raise BinaryInspectionError("ELF .dynstr section extends past end of file")
        dynstr = data[str_offset : str_offset + str_size]
        return _parse_elf_verneed(data, endian, sh_offset, sh_size, dynstr)

    return None


def inspect_elf(data: bytes) -> LinuxBinaryInfo | None:
    """Inspect an ELF executable, returning None for non-ELF data."""
    if len(data) < 4 or data[:4] != _ELF_MAGIC:
        return None
    if len(data) < 16:
        raise BinaryInspectionError("truncated ELF identification header")

    ei_class = data[4]
    ei_data = data[5]
    if ei_class not in (_ELF_CLASS_32, _ELF_CLASS_64):
        raise BinaryInspectionError(f"unsupported ELF class: {ei_class}")
    if ei_data not in (_ELF_DATA_LE, _ELF_DATA_BE):
        raise BinaryInspectionError(f"unsupported ELF endianness: {ei_data}")

    is_64 = ei_class == _ELF_CLASS_64
    endian = "<" if ei_data == _ELF_DATA_LE else ">"
    ehdr_size = 64 if is_64 else 52
    if len(data) < ehdr_size:
        raise BinaryInspectionError("truncated ELF header")

    ehdr_fmt = f"{endian}16s2HI3QI6H" if is_64 else f"{endian}16s2H5I6H"
    (
        _ident,
        _e_type,
        e_machine,
        _e_ver,
        _e_entry,
        e_phoff,
        e_shoff,
        _e_flags,
        _e_ehsize,
        e_phentsize,
        e_phnum,
        e_shentsize,
        e_shnum,
        _e_shstrndx,
    ) = struct.unpack_from(ehdr_fmt, data, 0)

    arch = _ELF_MACHINE_MAP.get(e_machine)
    if arch is None:
        raise BinaryInspectionError(f"unsupported ELF e_machine: {e_machine}")

    interp: str | None = None
    dynamic_seg: tuple[int, int] | None = None
    if e_phnum > 0:
        min_phentsize = 56 if is_64 else 32
        if e_phentsize < min_phentsize or e_phoff + e_phnum * e_phentsize > len(data):
            raise BinaryInspectionError("truncated ELF program headers")
        phdr_fmt = f"{endian}2I6Q" if is_64 else f"{endian}8I"
        for idx in range(e_phnum):
            fields = struct.unpack_from(phdr_fmt, data, e_phoff + idx * e_phentsize)
            if is_64:
                p_type, _p_flags, p_offset, _va, _pa, p_filesz, _ms, _al = fields
            else:
                p_type, p_offset, _va, _pa, p_filesz, _ms, _p_flags, _al = fields

            if p_type == _PT_INTERP:
                if p_offset + p_filesz > len(data):
                    raise BinaryInspectionError("ELF PT_INTERP extends past end of file")
                interp = (
                    data[p_offset : p_offset + p_filesz]
                    .split(b"\x00", 1)[0]
                    .decode("utf-8", errors="replace")
                )
            elif p_type == _PT_DYNAMIC:
                if p_offset + p_filesz > len(data):
                    raise BinaryInspectionError("ELF PT_DYNAMIC extends past end of file")
                dynamic_seg = (p_offset, p_filesz)

    if interp is None:
        if dynamic_seg is not None and _has_dt_needed(
            data, endian, is_64, dynamic_seg[0], dynamic_seg[1]
        ):
            raise BinaryInspectionError("ELF binary has DT_NEEDED entries without PT_INTERP")
        return LinuxBinaryInfo(arch=arch, abi="static", min_glibc=None)

    if "ld-musl" in interp:
        return LinuxBinaryInfo(arch=arch, abi="musl", min_glibc=None)

    min_glibc = _extract_min_glibc(data, endian, is_64, e_shoff, e_shentsize, e_shnum)
    return LinuxBinaryInfo(arch=arch, abi="glibc", min_glibc=min_glibc)


def inspect_pe(data: bytes) -> WindowsBinaryInfo | None:
    """Inspect a PE executable, returning None for non-PE files or truncated MZ stubs."""
    if len(data) < 64 or data[:2] != b"MZ":
        return None

    (e_lfanew,) = struct.unpack_from("<I", data, 0x3C)
    if e_lfanew + 24 > len(data) or data[e_lfanew : e_lfanew + 4] != b"PE\x00\x00":
        return None

    coff_offset = e_lfanew + 4
    machine = struct.unpack_from("<H", data, coff_offset)[0]
    arch = _PE_MACHINE_MAP.get(machine)
    if arch is None:
        raise BinaryInspectionError(f"unsupported PE machine: 0x{machine:04x}")

    (opt_size,) = struct.unpack_from("<H", data, coff_offset + 16)
    opt_offset = coff_offset + 20
    if opt_size == 0:
        return WindowsBinaryInfo(arch=arch, min_windows=None)
    if opt_size < 52 or opt_offset + 52 > len(data):
        raise BinaryInspectionError("truncated PE optional header")

    (opt_magic,) = struct.unpack_from("<H", data, opt_offset)
    if opt_magic not in (_PE32_MAGIC, _PE32_PLUS_MAGIC):
        raise BinaryInspectionError(f"unsupported PE optional header magic: 0x{opt_magic:04x}")

    major_subsys, minor_subsys = struct.unpack_from("<2H", data, opt_offset + 48)
    return WindowsBinaryInfo(arch=arch, min_windows=(major_subsys, minor_subsys))


def _check_wrong_os_binary(name: str, data: bytes, expected_os: str) -> None:
    if expected_os != "macos" and inspect_macho(data) is not None:
        raise BinaryInspectionError(
            f"binary {name!r} is Mach-O, expected {expected_os} executable"
        )
    if expected_os != "linux" and inspect_elf(data) is not None:
        raise BinaryInspectionError(
            f"binary {name!r} is ELF, expected {expected_os} executable"
        )
    if expected_os != "windows" and inspect_pe(data) is not None:
        raise BinaryInspectionError(
            f"binary {name!r} is PE, expected {expected_os} executable"
        )


def inspect_target_binaries(
    binaries: Mapping[str, Path],
    spec: TargetSpec,
) -> InspectedTargetCompat:
    """Inspect main and sidecar binaries for a target and aggregate compatibility metadata."""
    if spec.os == "macos":
        macos_infos: list[MacosBinaryInfo] = []
        for name, path in binaries.items():
            data = path.read_bytes()
            info = inspect_macho(data, arch=spec.arch)
            if info is None:
                _check_wrong_os_binary(name, data, spec.os)
                continue
            macos_infos.append(info)
        if not macos_infos:
            return InspectedTargetCompat()
        versions = [info.min_macos for info in macos_infos if info.min_macos is not None]
        return InspectedTargetCompat(
            macos=MacosBinaryInfo(
                arches=(spec.arch,),
                min_macos=max(versions) if versions else None,
            )
        )

    if spec.os == "linux":
        linux_infos: list[LinuxBinaryInfo] = []
        for name, path in binaries.items():
            data = path.read_bytes()
            info = inspect_elf(data)
            if info is None:
                _check_wrong_os_binary(name, data, spec.os)
                continue
            if info.arch != spec.arch:
                raise BinaryInspectionError(
                    f"binary {name!r} has arch {info.arch!r}, expected {spec.arch!r} ({spec.name})"
                )
            linux_infos.append(info)
        if not linux_infos:
            return InspectedTargetCompat()
        abis = {info.abi for info in linux_infos}
        if "glibc" in abis and "musl" in abis:
            raise BinaryInspectionError(
                f"target {spec.name} mixes dynamic glibc and musl binaries"
            )
        if "glibc" in abis:
            glibc_versions = [
                info.min_glibc
                for info in linux_infos
                if info.abi == "glibc" and info.min_glibc is not None
            ]
            return InspectedTargetCompat(
                linux=LinuxBinaryInfo(
                    arch=spec.arch,
                    abi="glibc",
                    min_glibc=max(glibc_versions) if glibc_versions else None,
                )
            )
        if "musl" in abis:
            return InspectedTargetCompat(
                linux=LinuxBinaryInfo(arch=spec.arch, abi="musl", min_glibc=None)
            )
        return InspectedTargetCompat(
            linux=LinuxBinaryInfo(arch=spec.arch, abi="static", min_glibc=None)
        )

    if spec.os == "windows":
        windows_infos: list[WindowsBinaryInfo] = []
        for name, path in binaries.items():
            data = path.read_bytes()
            info = inspect_pe(data)
            if info is None:
                _check_wrong_os_binary(name, data, spec.os)
                continue
            if info.arch != spec.arch:
                raise BinaryInspectionError(
                    f"binary {name!r} has arch {info.arch!r}, expected {spec.arch!r} ({spec.name})"
                )
            windows_infos.append(info)
        if not windows_infos:
            return InspectedTargetCompat()
        win_versions = [info.min_windows for info in windows_infos if info.min_windows is not None]
        return InspectedTargetCompat(
            windows=WindowsBinaryInfo(
                arch=spec.arch,
                min_windows=max(win_versions) if win_versions else None,
            )
        )

    raise BinaryInspectionError(f"unsupported target OS: {spec.os!r}")
