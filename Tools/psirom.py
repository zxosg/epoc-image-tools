#!/usr/bin/env python3
"""Inspector and conservative editor for Psion EPOC32 netBook ROM images."""

from __future__ import annotations

import argparse
import struct
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


class RomError(ValueError):
    pass


@dataclass(frozen=True)
class RomEntry:
    path: str
    size: int
    address: int
    data_offset: int
    entry_type: int
    record_offset: int


class EpocRom:
    """Parser for observed compact EPOC R5 wrapped images and raw ROM dumps."""

    SIGNATURE = b"EPOCARM ROM"
    HEADER_OFFSET = 0x180
    ROOT_POINTER_OFFSET = 0x194
    ROM_BASE_OFFSET = 0x18C
    IMAGE_PREFIX_SIZE = 0x100

    def __init__(self, path: Path):
        self.path = path
        try:
            self.data = bytearray(path.read_bytes())
        except OSError as exc:
            raise RomError(f"cannot read {path}: {exc}") from exc
        if len(self.data) < 0x200:
            raise RomError("ROM image is too short")
        self.is_raw = not self.data.startswith(self.SIGNATURE)
        self.is_container = self.is_raw and self.data[8:16] == b'EPOCnetP'
        self.image_prefix_size = (0xc0000 if self.is_container else 0) if self.is_raw else self.IMAGE_PREFIX_SIZE
        self.header_offset = self._find_rom_header()
        self.rom_base = self._u32(self.header_offset + 0x0c)
        self.version_word = self._u32(self.header_offset)
        self.root_address = self._u32(self.header_offset + 0x14)
        self.root_offset = self._address_to_offset(self.root_address)
        self.entries = []
        self.directories = []
        self._directory_paths = set()
        self.root_variants = []
        self.root_is_list = False
        # Most R5 images point at a variant list. Some earlier ROMs point
        # straight at the root directory, whose first word is its byte size.
        count = self._u32(self.root_offset)
        if 0 < count <= 256 and self.root_offset + 4 + count * 8 <= len(self.data):
            try:
                variants = [struct.unpack_from("<II", self.data, self.root_offset + 4 + i * 8)
                            for i in range(count)]
                parsed = []
                for _variant, address in variants:
                    parsed.extend(self._read_directory(self._address_to_offset(address), "", set()))
                self.root_variants = variants
                self.entries = parsed
                self.root_is_list = True
            except RomError:
                self.entries = []
                self.directories = []
                self._directory_paths.clear()
                self.root_variants = []
        if not self.root_is_list:
            self.entries = self._read_directory(self.root_offset, "", set())

    def _u32(self, offset: int) -> int:
        if offset < 0 or offset + 4 > len(self.data):
            raise RomError(f"truncated ROM data at 0x{offset:x}")
        return struct.unpack_from("<I", self.data, offset)[0]

    def _find_rom_header(self) -> int:
        """Locate the TRomHeader in wrapped, raw, and banked ROM dumps."""
        if not self.is_raw:
            candidate = self.IMAGE_PREFIX_SIZE + 0x80
            if self._u32(candidate + 0x0c) == 0x50000000:
                return candidate
            raise RomError("not a supported EPOCARM ROM wrapper")
        if self._u32(self.image_prefix_size) & 0xff000000 != 0xea000000:
            raise RomError("not a recognized raw EPOC ROM dump")
        candidates = [self.image_prefix_size + 0x80]
        # Some complete Series 7 flash dumps place the OS header in the final
        # bank while all ROM addresses still map from the start of the dump.
        needle = struct.pack("<I", 0x50000000)
        position = 0
        while True:
            position = self.data.find(needle, position)
            if position < 0:
                break
            if position >= 0x0c and (position - 0x0c) % 4 == 0:
                candidates.append(position - 0x0c)
            position += 4
        for offset in dict.fromkeys(candidates):
            if offset + 0x18 <= len(self.data) and self._u32(offset + 0x0c) == 0x50000000:
                version = self._u32(offset)
                root = self._u32(offset + 0x14)
                version_build = version >> 16
                plausible_version = (0 < version_build <= 0xff or
                                     offset == self.image_prefix_size + 0x80)
                if (plausible_version and
                        (version & 0xffff) != 0 and
                        0x50000000 <= root < 0x50000000 + len(self.data) - self.image_prefix_size):
                    return offset
        raise RomError("raw image has no recognized EPOC ROM header")

    def _address_to_offset(self, address: int) -> int:
        if address < self.rom_base:
            raise RomError(f"ROM pointer 0x{address:08x} is below ROM base 0x{self.rom_base:08x}")
        offset = address - self.rom_base + self.image_prefix_size
        if offset >= len(self.data):
            raise RomError(f"ROM pointer 0x{address:08x} is outside the image")
        return offset

    def _read_directory(self, offset: int, prefix: str, ancestors: set[int]) -> list[RomEntry]:
        if offset in ancestors or len(ancestors) >= 128:
            raise RomError(f"directory cycle or excessive depth at 0x{offset:x}")
        ancestors = ancestors | {offset}
        size = self._u32(offset)
        cursor, limit = offset + 4, offset + 4 + size
        if limit > len(self.data):
            raise RomError(f"directory extent outside image at 0x{offset:x}")
        entries: list[RomEntry] = []
        while cursor < limit:
            if cursor + 10 > limit:
                raise RomError(f"truncated directory record at 0x{cursor:x}")
            size, address, kind, name_len = struct.unpack_from("<IIBB", self.data, cursor)
            raw_name_end = cursor + 10 + name_len
            # Early EPOC images store UTF-16LE names while retaining a
            # character count in the name-length byte.
            narrow_bytes = self.data[cursor + 10:raw_name_end]
            is_wide = name_len <= 127 and cursor + 10 + name_len * 2 <= limit and any(
                narrow_bytes[index] == 0 for index in range(1, len(narrow_bytes), 2)
            )
            name_end = cursor + 10 + name_len * (2 if is_wide else 1)
            record_end = (name_end + 3) & ~3
            if not name_len or record_end > limit:
                raise RomError(f"invalid directory record at 0x{cursor:x}")
            try:
                if is_wide:
                    name = self.data[cursor + 10:name_end].decode("utf-16le")
                else:
                    raw_name = self.data[cursor + 10:name_end]
                    try:
                        name = raw_name.decode("utf-8")
                    except UnicodeDecodeError:
                        name = raw_name.decode("latin-1")
            except UnicodeDecodeError as exc:
                raise RomError(f"invalid directory name encoding at 0x{cursor:x}") from exc
            if any(ord(c) < 0x20 or 0x7f <= ord(c) < 0xa0 for c in name) or name in (".", "..") or "/" in name or "\\" in name:
                raise RomError(f"invalid directory name at 0x{cursor:x}")
            path = f"{prefix}/{name}".lstrip("/")
            data_offset = self._address_to_offset(address)
            if kind & 0x10:
                if path.casefold() not in self._directory_paths:
                    self._directory_paths.add(path.casefold())
                    self.directories.append(path)
                entries.extend(self._read_directory(data_offset, path, ancestors))
            else:
                entries.append(RomEntry(path, size, address, data_offset, kind, cursor))
            cursor = record_end
        return entries

    def file_bytes(self, entry: RomEntry) -> bytes:
        offset = entry.data_offset
        end = offset + entry.size
        if end > len(self.data):
            raise RomError(f"{entry.path}: file data extends beyond the ROM image")
        return bytes(self.data[offset:end])

    def _require_editable(self) -> None:
        if self.is_raw:
            raise RomError('editing raw ROM dumps and containers is not supported')

    def insert_file(self, directory: str, name: str, payload: bytes, create_dirs: bool = False) -> None:
        """Append a data file, optionally creating missing directories."""
        self._require_editable()
        if len(self.root_variants) != 1:
            raise RomError('insertion requires a single root variant')
        self._validate_component(name, 'file name')
        encoded = name.encode('ascii')
        if len(encoded) > 255 or not payload:
            raise RomError('name too long or empty payload')
        parts = directory.split('/')
        if not parts or any(part in ('', '.', '..') for part in parts):
            raise RomError('invalid directory path')
        offset = self._address_to_offset(self.root_variants[0][1])
        parent_record = None
        missing = []
        for index, part in enumerate(parts):
            if len(part.encode('ascii', errors='ignore')) != len(part) or len(part) > 255 or any(ord(c) < 32 or ord(c) > 126 or c in '/\\' for c in part):
                raise RomError('invalid directory name')
            cursor, limit = offset + 4, offset + 4 + self._u32(offset)
            found = None
            while cursor < limit:
                size, address, kind, length = struct.unpack_from('<IIBB', self.data, cursor)
                name_end = cursor + 10 + length
                record_end = (name_end + 3) & ~3
                if record_end > limit or not length:
                    raise RomError('invalid directory record')
                if bytes(self.data[cursor + 10:name_end]).decode('ascii').casefold() == part.casefold():
                    if not kind & 0x10:
                        raise RomError(f'directory path collides with a file: {part}')
                    found = (cursor, self._address_to_offset(address))
                    break
                cursor = record_end
            if found is None:
                if not create_dirs or parent_record is None:
                    raise RomError(f'directory not found: {directory}')
                missing = parts[index:]
                break
            parent_record, offset = found
        for part in missing:
            if len(part) > 255 or any(ord(c) < 32 or ord(c) > 126 or c in '/\\' for c in part):
                raise RomError('invalid directory name')
        full_path = f'{directory}/{name}'.casefold()
        if any(e.path.casefold() == full_path for e in self.entries) or any(d.casefold() == full_path for d in self.directories):
            raise RomError(f'path already exists: {directory}/{name}')
        # Copy the full directory to new space; never overwrite neighboring records.
        old_size = self._u32(offset)
        contents = bytes(self.data[offset + 4:offset + 4 + old_size])
        payload_offset = (len(self.data) + 3) & ~3
        payload_address = self.rom_base + payload_offset - self.IMAGE_PREFIX_SIZE
        self.data.extend(bytes(payload_offset - len(self.data)))
        self.data.extend(payload)
        record = bytearray(struct.pack('<IIBB', len(payload), payload_address, 1, len(encoded)) + encoded)
        record.extend(b'\xff' * (-len(record) % 4))
        # Build missing children from the leaf upward, then append the updated
        # existing directory and redirect its original parent record.
        for part in reversed(missing):
            child_offset = (len(self.data) + 3) & ~3
            self.data.extend(bytes(child_offset - len(self.data)))
            self.data.extend(struct.pack('<I', len(record)) + record)
            child_address = self.rom_base + child_offset - self.IMAGE_PREFIX_SIZE
            child_name = part.encode('ascii')
            record = bytearray(struct.pack('<IIBB', 0, child_address, 0x10, len(child_name)) + child_name)
            record.extend(b'\xff' * (-len(record) % 4))
        dir_offset = (len(self.data) + 3) & ~3
        self.data.extend(bytes(dir_offset - len(self.data)))
        self.data.extend(struct.pack('<I', old_size + len(record)) + contents + record)
        dir_address = self.rom_base + dir_offset - self.IMAGE_PREFIX_SIZE
        # Preserve the parent directory record's existing size/attributes.
        struct.pack_into('<I', self.data, parent_record + 4, dir_address)

    def insert_directory(self, parent: str, name: str, create_dirs: bool = False) -> None:
        """Append an empty directory, optionally creating missing parent directories."""
        self._require_editable()
        if len(self.root_variants) != 1:
            raise RomError('insertion requires a single root variant')
        self._validate_component(name, 'directory name')
        parts = parent.split('/') if parent else []
        if any(not part for part in parts):
            raise RomError('invalid parent directory path')
        for part in parts:
            self._validate_component(part, 'directory name')

        offset = self._address_to_offset(self.root_variants[0][1])
        parent_record = None
        missing: list[str] = []
        for index, part in enumerate(parts):
            cursor, limit = offset + 4, offset + 4 + self._u32(offset)
            found = None
            while cursor < limit:
                _size, address, kind, length = struct.unpack_from('<IIBB', self.data, cursor)
                name_end = cursor + 10 + length
                record_end = (name_end + 3) & ~3
                if not length or record_end > limit:
                    raise RomError('invalid directory record')
                record_name = bytes(self.data[cursor + 10:name_end]).decode('ascii')
                if record_name.casefold() == part.casefold():
                    if not kind & 0x10:
                        raise RomError(f'directory path collides with a file: {part}')
                    found = (cursor, self._address_to_offset(address))
                    break
                cursor = record_end
            if found is None:
                if not create_dirs or parent_record is None:
                    raise RomError(f'directory not found: {parent}')
                missing = parts[index:]
                break
            parent_record, offset = found

        wanted = (parent + '/' if parent else '') + name
        if any(entry.path.casefold() == wanted.casefold() for entry in self.entries) or any(
                directory.casefold() == wanted.casefold() for directory in self.directories):
            raise RomError(f'path already exists: {wanted}')

        # Start with a zero-length directory and wrap it in records for any
        # missing parents, from the leaf upward.
        empty_offset = (len(self.data) + 3) & ~3
        self.data.extend(bytes(empty_offset - len(self.data)))
        self.data.extend(struct.pack('<I', 0))
        record = self._directory_record(name, self.rom_base + empty_offset - self.IMAGE_PREFIX_SIZE)
        for missing_name in reversed(missing):
            child_offset = (len(self.data) + 3) & ~3
            self.data.extend(bytes(child_offset - len(self.data)))
            self.data.extend(struct.pack('<I', len(record)) + record)
            record = self._directory_record(missing_name,
                self.rom_base + child_offset - self.IMAGE_PREFIX_SIZE)

        old_size = self._u32(offset)
        contents = bytes(self.data[offset + 4:offset + 4 + old_size])
        dir_offset = (len(self.data) + 3) & ~3
        self.data.extend(bytes(dir_offset - len(self.data)))
        self.data.extend(struct.pack('<I', old_size + len(record)) + contents + record)
        dir_address = self.rom_base + dir_offset - self.IMAGE_PREFIX_SIZE
        struct.pack_into('<I', self.data, parent_record + 4, dir_address)

    @staticmethod
    def _validate_component(name: str, label: str) -> None:
        if (not name or name in ('.', '..') or len(name.encode('ascii', errors='ignore')) != len(name)
                or len(name) > 255 or any(ord(char) < 32 or ord(char) > 126 or char in '/\\' for char in name)):
            raise RomError(f'invalid {label}: {name!r}')

    @staticmethod
    def _directory_record(name: str, address: int) -> bytearray:
        encoded = name.encode('ascii')
        record = bytearray(struct.pack('<IIBB', 0, address, 0x10, len(encoded)) + encoded)
        record.extend(b'\xff' * (-len(record) % 4))
        return record

    def _find_parent_record(self, wanted: str, want_directory: bool = False) -> tuple[int, int, int, int]:
        """Return (directory offset, record offset, record end, directory size-field offset)."""
        wanted_parts = PurePosixPath(wanted.replace("\\", "/")).parts
        if not wanted_parts or any(part in ("", ".", "..") for part in wanted_parts):
            raise RomError(f"invalid ROM path: {wanted!r}")
        if len(self.root_variants) != 1:
            raise RomError("editing images with multiple root variants is not supported")

        def visit(directory_offset: int, parts: tuple[str, ...]) -> tuple[int, int, int, int] | None:
            size = self._u32(directory_offset)
            cursor, limit = directory_offset + 4, directory_offset + 4 + size
            if limit > len(self.data):
                raise RomError(f"directory extent outside image at 0x{directory_offset:x}")
            while cursor < limit:
                if cursor + 10 > limit:
                    raise RomError(f"truncated directory record at 0x{cursor:x}")
                entry_size, address, kind, name_len = struct.unpack_from("<IIBB", self.data, cursor)
                name_end = cursor + 10 + name_len
                record_end = (name_end + 3) & ~3
                if not name_len or record_end > limit:
                    raise RomError(f"invalid directory record at 0x{cursor:x}")
                name = self.data[cursor + 10:name_end].decode("ascii", errors="strict")
                if name.casefold() == parts[0].casefold():
                    if len(parts) == 1 and bool(kind & 0x10) == want_directory:
                        return directory_offset, cursor, record_end, directory_offset
                    if len(parts) > 1 and kind & 0x10:
                        found = visit(self._address_to_offset(address), parts[1:])
                        if found is not None:
                            return found
                cursor = record_end
            return None

        _, root_address = self.root_variants[0]
        found = visit(self._address_to_offset(root_address), wanted_parts)
        if found is None:
            raise RomError(f"ROM file not found: {wanted}")
        return found

    def remove_directory(self, wanted: str) -> None:
        """Remove an empty directory record; callers remove its contents first."""
        self._require_editable()
        directory_offset, record_offset, record_end, size_offset = self._find_parent_record(
            wanted, want_directory=True)
        _size, address, _kind, _name_len = struct.unpack_from('<IIBB', self.data, record_offset)
        child_offset = self._address_to_offset(address)
        if self._u32(child_offset) != 0:
            raise RomError(f'directory is not empty: {wanted}')
        old_size = self._u32(size_offset)
        record_size = record_end - record_offset
        list_start, list_end = size_offset + 4, size_offset + 4 + old_size
        if record_offset < list_start or record_end > list_end:
            raise RomError('directory record bounds are inconsistent')
        self.data[record_offset:list_end - record_size] = self.data[record_end:list_end]
        self.data[list_end - record_size:list_end] = b'\x99' * record_size
        struct.pack_into('<I', self.data, size_offset, old_size - record_size)

    def rename_file(self, wanted: str, new_name: str) -> None:
        """Rename a file record without moving or changing its payload."""
        self._rename_record(wanted, new_name, want_directory=False)

    def rename_directory(self, wanted: str, new_name: str) -> None:
        """Rename a directory record without moving its child directory."""
        self._rename_record(wanted, new_name, want_directory=True)

    def _rename_record(self, wanted: str, new_name: str, want_directory: bool) -> None:
        self._require_editable()
        if len(self.root_variants) != 1:
            raise RomError('renaming requires a single root variant')
        self._validate_component(new_name, 'name')
        path = PurePosixPath(wanted.replace('\\', '/'))
        if len(path.parts) < 2 or any(part in ('', '.', '..') for part in path.parts):
            raise RomError(f'invalid ROM path: {wanted!r}')
        directory_offset, record_offset, record_end, _ = self._find_parent_record(
            wanted, want_directory=want_directory)
        _size, address, kind, name_len = struct.unpack_from('<IIBB', self.data, record_offset)
        old_name = bytes(self.data[record_offset + 10:record_offset + 10 + name_len]).decode('ascii')
        old_size = self._u32(directory_offset)
        list_start, list_end = directory_offset + 4, directory_offset + 4 + old_size
        cursor = list_start
        while cursor < list_end:
            sibling_len = self.data[cursor + 9]
            sibling_end = (cursor + 10 + sibling_len + 3) & ~3
            if sibling_end > list_end or sibling_len == 0:
                raise RomError('invalid directory record')
            sibling_name = bytes(self.data[cursor + 10:cursor + 10 + sibling_len]).decode('ascii')
            if cursor != record_offset and sibling_name.casefold() == new_name.casefold():
                raise RomError(f'name already exists in directory: {new_name}')
            cursor = sibling_end

        encoded = new_name.encode('ascii')
        replacement = bytearray(struct.pack('<IIBB', _size, address, kind, len(encoded)) + encoded)
        replacement.extend(b'\xff' * (-len(replacement) % 4))
        contents = bytes(self.data[list_start:record_offset]) + replacement + bytes(self.data[record_end:list_end])
        parent_path = path.parent.as_posix()
        _containing_offset, parent_record, _parent_end, _ = self._find_parent_record(
            parent_path, want_directory=True)
        # Copy-on-write the edited directory list, then redirect its parent
        # record. This preserves every old record and any ROM pointers into it.
        new_directory_offset = (len(self.data) + 3) & ~3
        self.data.extend(bytes(new_directory_offset - len(self.data)))
        self.data.extend(struct.pack('<I', len(contents)) + contents)
        new_address = self.rom_base + new_directory_offset - self.IMAGE_PREFIX_SIZE
        struct.pack_into('<I', self.data, parent_record + 4, new_address)

    def remove_file(self, wanted: str) -> bytes:
        """Remove one file directory record and return its former payload bytes."""
        self._require_editable()
        directory_offset, record_offset, record_end, size_offset = self._find_parent_record(wanted)
        old_size = self._u32(size_offset)
        record_size = record_end - record_offset
        list_start = size_offset + 4
        list_end = list_start + old_size
        if record_offset < list_start or record_end > list_end:
            raise RomError("directory record bounds are inconsistent")
        payload_size, payload_address = struct.unpack_from("<II", self.data, record_offset)
        payload_offset = self._address_to_offset(payload_address)
        if payload_offset + payload_size > len(self.data):
            raise RomError(f"{wanted}: payload extends beyond image")
        removed = bytes(self.data[payload_offset:payload_offset + payload_size])
        self.data[record_offset:list_end - record_size] = self.data[record_end:list_end]
        self.data[list_end - record_size:list_end] = b"\x99" * record_size
        struct.pack_into("<I", self.data, size_offset, old_size - record_size)
        padded_end = (payload_offset + payload_size + 3) & ~3
        if padded_end > len(self.data):
            raise RomError(f"{wanted}: aligned payload extent extends beyond image")
        self.data[payload_offset:padded_end] = b"\x99" * (padded_end - payload_offset)
        return removed


def command_info(args: argparse.Namespace) -> int:
    rom = EpocRom(args.image)
    major = rom.version_word & 0xff
    minor = (rom.version_word >> 8) & 0xff
    build = rom.version_word >> 16
    print(f"Image: {rom.path}")
    print(f"Size: {len(rom.data)} bytes")
    kind = 'Netpad container' if rom.is_container else 'raw ROM dump' if rom.is_raw else 'EPOCARM ROM wrapper'
    print(f"Format: {kind} (compact directory)")
    print(f"ROM data offset: file offset 0x{rom.image_prefix_size:x}")
    print(f"ROM header: file offset 0x{rom.header_offset:x}")
    print(f"ROM version: {major}.{minor:02d} (Build {build})")
    print(f"Version word: 0x{rom.version_word:08x}")
    print(f"ROM base: 0x{rom.rom_base:08x}")
    root_kind = 'variant list' if rom.root_is_list else 'directory'
    print(f"Root {root_kind}: file offset 0x{rom.root_offset:x}")
    print(f"Parsed entries: {len(rom.entries)}")
    return 0


def command_list(args: argparse.Namespace) -> int:
    rom = EpocRom(args.image)
    entries = rom.entries
    if args.filter:
        needle = args.filter.casefold()
        entries = [entry for entry in entries if needle in entry.path.casefold()]
    for entry in entries:
        print(f"{entry.size:>10}  0x{entry.address:08x}  {entry.path}")
    print(f"{len(entries)} entries", file=sys.stderr)
    return 0


def safe_output_path(root: Path, rom_path: str) -> Path:
    pure = PurePosixPath(rom_path.replace("\\", "/"))
    if pure.is_absolute() or any(part in ("", ".", "..") for part in pure.parts):
        raise RomError(f"unsafe ROM path: {rom_path!r}")
    target = root.joinpath(*pure.parts)
    if not target.resolve().is_relative_to(root.resolve()):
        raise RomError(f"unsafe output path: {rom_path!r}")
    return target


def command_extract(args: argparse.Namespace) -> int:
    rom = EpocRom(args.image)
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    entries = rom.entries
    if args.filter:
        needle = args.filter.casefold()
        entries = [entry for entry in entries if needle in entry.path.casefold()]
    for entry in entries:
        target = safe_output_path(output, entry.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(rom.file_bytes(entry))
        print(f"{entry.path} -> {target}")
    return 0


def command_remove(args: argparse.Namespace) -> int:
    rom = EpocRom(args.image)
    rom.remove_file(args.file)
    if args.output.resolve() == args.image.resolve():
        raise RomError("output must be a different path from the input image")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(rom.data)
    print(f"Removed {args.file} -> {args.output}")
    return 0


def command_disasm(args: argparse.Namespace) -> int:
    rom = EpocRom(args.image)
    matches = [entry for entry in rom.entries if entry.path.casefold() == args.file.casefold()]
    if not matches:
        raise RomError(f"ROM file not found: {args.file}")
    text = disassemble_entry(rom, matches[0], args.offset, args.size, args.address)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 0


def default_code_offset(entry: RomEntry, payload: bytes) -> int:
    """Return the code start inside a ROM payload.

    ROM executables begin with a 100-byte TRomImageHeader (UID1 0x10000079/7a)
    whose iCodeAddress (offset 0x14) gives the code start; it is not always
    entry + 0x64 (EKern has a 0xbe0 gap). Other payloads start at zero.
    """
    if len(payload) < 0x64 or struct.unpack_from("<I", payload, 0)[0] not in (0x10000079, 0x1000007A):
        return 0
    start = struct.unpack_from("<I", payload, 0x14)[0] - entry.address
    return start if 0x64 <= start < len(payload) else 0x64


def disassemble_entry(rom: EpocRom, entry: RomEntry, offset: int | None = None,
                      size: int | None = None, address_override: int | None = None) -> str:
    try:
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_LITTLE_ENDIAN
    except ImportError:
        raise RomError("disassembly requires Capstone; install with: python3 -m pip install -r Tools/requirements.txt")
    payload = rom.file_bytes(entry)
    start = offset if offset is not None else default_code_offset(entry, payload)
    if start < 0 or start >= len(payload):
        raise RomError("disassembly offset is outside the extracted file")
    length = min(size, len(payload) - start) if size is not None else len(payload) - start
    if length <= 0:
        raise RomError("disassembly range is empty")
    code = payload[start:start + length]
    cs = Cs(CS_ARCH_ARM, CS_MODE_ARM | CS_MODE_LITTLE_ENDIAN)
    address = address_override if address_override is not None else entry.address + start
    lines = [f"; ROM file: {entry.path}", f"; image address: 0x{entry.address:08x}", f"; data offset: 0x{start:x}, bytes: {length}", ""]
    consumed = 0
    for insn in cs.disasm(code, address):
        if insn.address > address + consumed:
            while address + consumed < insn.address:
                word = code[consumed:consumed + 4]
                if len(word) < 4:
                    lines.append(f"0x{address + consumed:08x}: .byte " + ", ".join(f"0x{x:02x}" for x in word))
                    consumed += len(word)
                else:
                    lines.append(f"0x{address + consumed:08x}: .word 0x{int.from_bytes(word, 'little'):08x}")
                    consumed += 4
        raw = " ".join(f"{byte:02x}" for byte in insn.bytes)
        lines.append(f"0x{insn.address:08x}: {raw:<12} {insn.mnemonic:<8} {insn.op_str}".rstrip())
        consumed = insn.address - address + insn.size
    while consumed < length:
        word = code[consumed:consumed + 4]
        if len(word) < 4:
            lines.append(f"0x{address + consumed:08x}: .byte " + ", ".join(f"0x{x:02x}" for x in word))
            consumed += len(word)
        else:
            lines.append(f"0x{address + consumed:08x}: .word 0x{int.from_bytes(word, 'little'):08x}")
            consumed += 4
    text = "\n".join(lines) + "\n"
    return text


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Inspect, extract, and edit Psion netBook EPOC ROM images.")
    sub = parser.add_subparsers(dest="command", required=True)
    info = sub.add_parser("info", help="show ROM header and parser summary")
    info.add_argument("image", type=Path)
    info.set_defaults(func=command_info)
    listing = sub.add_parser("list", help="list ROM files")
    listing.add_argument("image", type=Path)
    listing.add_argument("--filter", help="case-insensitive substring filter")
    listing.set_defaults(func=command_list)
    extract = sub.add_parser("extract", help="extract ROM files")
    extract.add_argument("image", type=Path)
    extract.add_argument("output", type=Path)
    extract.add_argument("--filter", help="case-insensitive substring filter")
    extract.set_defaults(func=command_extract)
    remove = sub.add_parser("remove", help="remove one file from a ROM directory")
    remove.add_argument("image", type=Path)
    remove.add_argument("file", help="ROM path, for example System/Apps/Bombs/Bombs.aif")
    remove.add_argument("output", type=Path)
    remove.set_defaults(func=command_remove)
    disasm = sub.add_parser("disasm", help="disassemble a ROM file as ARM code")
    disasm.add_argument("image", type=Path)
    disasm.add_argument("file", help="ROM path, for example System/Libs/ESound.ldd")
    disasm.add_argument("--offset", type=lambda value: int(value, 0), help="byte offset in the extracted file (defaults to the ROM header code address for E32 modules)")
    disasm.add_argument("--size", type=lambda value: int(value, 0), help="number of bytes to disassemble")
    disasm.add_argument("--address", type=lambda value: int(value, 0), help="override starting ARM address")
    disasm.add_argument("-o", "--output", type=Path, help="write assembly listing to this file")
    disasm.set_defaults(func=command_disasm)
    return parser


def main() -> int:
    parser = make_parser()
    args = parser.parse_args()
    try:
        return args.func(args)
    except RomError as exc:
        parser.error(str(exc))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
