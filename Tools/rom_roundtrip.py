#!/usr/bin/env python3
"""Lossless fixed-layout export/reassembly of ROM-resident file bytes."""

import argparse
import hashlib
import json
import struct
import tempfile
from pathlib import Path

from psirom import EpocRom, safe_output_path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def reference_table(rom, entry, payload, require_adjacent=False):
    if len(payload) < 100 or int.from_bytes(payload[:4], 'little') not in (0x10000079, 0x1000007a):
        return None
    # Standalone E32 files can be stored as ordinary ROM files. Their header
    # contains an EPOC signature here and is not a TRomImageHeader.
    if payload[0x10:0x14] == b'EPOC':
        return None
    table_address = int.from_bytes(payload[0x38:0x3c], 'little')
    if table_address == 0:
        return None
    offset = rom._address_to_offset(table_address)
    flags, count = struct.unpack_from('<HH', rom.data, offset)
    size = 4 + count * 8
    if offset + size > len(rom.data):
        raise ValueError(f'{entry.path}: reference table exceeds image')
    if require_adjacent and table_address != entry.address + entry.size:
        raise ValueError(f'{entry.path}: reference table is not adjacent to its payload')
    raw = rom.data[offset:offset + size]
    pairs = [struct.unpack_from('<II', raw, 4 + 8 * index) for index in range(count)]
    return {'owner': entry.path, 'address': table_address, 'offset': offset,
            'flags': flags, 'count': count, 'sha256': digest(raw),
            'entries': [{'entry_point': ep, 'table_address': ptr} for ep, ptr in pairs]}


def export_image(image, destination):
    rom = EpocRom(image)
    entries = sorted(rom.entries, key=lambda entry: entry.data_offset)
    previous_end = 0
    seen = set()
    for entry in entries:
        if entry.path.casefold() in seen:
            raise ValueError(f"duplicate or case-colliding path: {entry.path}")
        seen.add(entry.path.casefold())
        if entry.data_offset < previous_end:
            raise ValueError(f"overlapping payload: {entry.path}")
        rom.file_bytes(entry)  # Check the full extent before creating output.
        previous_end = entry.data_offset + entry.size
    destination.mkdir(parents=True, exist_ok=False)
    skeleton = bytearray(rom.data)
    records, tables = [], []
    for directory in rom.directories:
        safe_output_path(destination / 'files', directory).mkdir(parents=True, exist_ok=True)
    for entry in entries:
        data = rom.file_bytes(entry)
        target = safe_output_path(destination / 'files', entry.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        skeleton[entry.data_offset:entry.data_offset + entry.size] = bytes(entry.size)
        records.append({'path': entry.path, 'offset': entry.data_offset,
                        'size': entry.size, 'sha256': digest(data)})
        table = reference_table(rom, entry, data)
        if table:
            tables.append(table)
            table_size = 4 + table['count'] * 8
            skeleton[table['offset']:table['offset'] + table_size] = bytes(table_size)
    (destination / 'layout.bin').write_bytes(skeleton)
    manifest = {'format': 'psirom-fixed-layout-v2', 'source_sha256': digest(rom.data),
                'layout_sha256': digest(skeleton), 'image_size': len(skeleton),
                'directories': sorted(rom.directories, key=str.casefold),
                'files': records, 'reference_tables': tables}
    (destination / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print(f'Exported {len(records)} raw ROM files to {destination}')


def inspect_export(directory):
    """Read and verify an export's files and directory tree against its manifest."""
    manifest = json.loads((directory / 'manifest.json').read_text())
    if manifest.get('format') != 'psirom-fixed-layout-v2':
        raise ValueError(f'{directory}: unsupported export format')
    files_root = directory / 'files'
    records = {}
    for record in manifest['files']:
        path = record['path']
        key = path.casefold()
        if key in records:
            raise ValueError(f'{directory}: duplicate or case-colliding manifest path: {path}')
        payload_path = safe_output_path(files_root, path)
        payload = payload_path.read_bytes()
        if len(payload) != record['size'] or digest(payload) != record['sha256']:
            raise ValueError(f'{directory}: exported payload does not match manifest: {path}')
        records[path] = payload

    actual_files = {path.relative_to(files_root).as_posix()
                    for path in files_root.rglob('*') if path.is_file()}
    expected_files = set(records)
    if actual_files != expected_files:
        raise ValueError(f'{directory}: file tree differs from manifest; '
                         f'extra={sorted(actual_files - expected_files)}, '
                         f'missing={sorted(expected_files - actual_files)}')

    expected_dirs = set(manifest.get('directories', ()))
    if 'directories' not in manifest:
        for path in expected_files:
            parts = Path(path).parts[:-1]
            for index in range(1, len(parts) + 1):
                expected_dirs.add(Path(*parts[:index]).as_posix())
    actual_dirs = {path.relative_to(files_root).as_posix()
                   for path in files_root.rglob('*') if path.is_dir()}
    if actual_dirs != expected_dirs:
        raise ValueError(f'{directory}: directory tree differs from manifest; '
                         f'extra={sorted(actual_dirs - expected_dirs)}, '
                         f'missing={sorted(expected_dirs - actual_dirs)}')
    return manifest, records, expected_dirs


def compare_exports(original, rebuilt):
    """Compare file payloads and ROM-relative directory trees in two exports."""
    old_manifest, old_files, old_dirs = inspect_export(original)
    new_manifest, new_files, new_dirs = inspect_export(rebuilt)
    old_paths, new_paths = set(old_files), set(new_files)
    common = old_paths & new_paths
    report = {
        'unchanged': sorted(path for path in common if old_files[path] == new_files[path]),
        'changed': sorted(path for path in common if old_files[path] != new_files[path]),
        'removed': sorted(old_paths - new_paths),
        'added': sorted(new_paths - old_paths),
        'removed_directories': sorted(old_dirs - new_dirs),
        'added_directories': sorted(new_dirs - old_dirs),
        'original_sha256': old_manifest.get('source_sha256'),
        'rebuilt_sha256': new_manifest.get('source_sha256'),
    }
    report['identical'] = not any(report[key] for key in (
        'changed', 'removed', 'added', 'removed_directories', 'added_directories'))
    return report


def roundtrip_image(image, original_export, rebuilt_image, rebuilt_export):
    """Export, rebuild, re-export, and require matching ROM trees and payloads."""
    export_image(image, original_export)
    rebuild_image(original_export, rebuilt_image)
    export_image(rebuilt_image, rebuilt_export)
    report = compare_exports(original_export, rebuilt_export)
    if not report['identical']:
        details = {key: report[key] for key in (
            'changed', 'removed', 'added', 'removed_directories', 'added_directories')
                   if report[key]}
        raise ValueError(f'round-trip export mismatch: {details}')
    print(f"Round trip passed: {len(report['unchanged'])} files, "
          f"{len(inspect_export(original_export)[2])} directories; "
          f"image SHA-256 {report['original_sha256']}")
    return report


EXECUTABLE_MOVES = {'system/apps/data/data.app', 'system/apps/agenda/agenda.app',
                    'system/programs/cntsrv.exe', 'system/libs/ewsrv.exe',
                    'system/opx/date.opx'}


def rebase_payload(payload, old_address, new_address):
    """Rebase a ROM-resident executable payload to a new ROM address.

    ROM code is pre-relocated. Measured on five PsiROM-exported executables, every
    PsiROM code relocation is a four-byte word whose value lies inside the module's own
    code range, and no such word is missed (export address table entries are the only
    in-range words that are not relocation records, and they also need rebasing).
    Header pointers into the payload and its adjacent reference table move by the
    same delta. Returns the new payload and the number of rebased code words.
    """
    header = list(struct.unpack_from('<25I', payload, 0))
    entry, code_address, data_address = header[4], header[5], header[6]
    code_size, data_size = header[7], header[9]
    dll_table, export_directory = header[14], header[16]
    code_start = code_address - old_address
    data_start = code_start + code_size
    if (int.from_bytes(payload[:4], 'little') not in (0x10000079, 0x1000007a)
            or code_start < 0x64 or data_start + data_size != len(payload)
            or dll_table != old_address + len(payload) or len(payload) % 4 or code_start % 4
            or (data_size and data_address != code_address + code_size)
            or (not data_size and data_address)):
        raise ValueError('executable layout is not supported for relocation')
    # Initialized data is copied unchanged only if it holds no ROM pointers; data
    # relocations are not modelled (JavaI's data section has some, see ROM-FORMAT.md).
    for offset in range(data_start, data_start + data_size - 3):
        if code_address <= struct.unpack_from('<I', payload, offset)[0] < code_address + code_size + data_size:
            raise ValueError('initialized data contains ROM pointers; relocation is not supported')
    delta = (new_address - old_address) & 0xffffffff
    result = bytearray(payload)
    count = 0
    for offset in range(code_start, code_start + code_size - 3, 4):
        word = struct.unpack_from('<I', payload, offset)[0]
        if code_address <= word < code_address + code_size:
            struct.pack_into('<I', result, offset, (word + delta) & 0xffffffff)
            count += 1
    header[4] = (entry + delta) & 0xffffffff
    header[5] = (code_address + delta) & 0xffffffff
    if data_size:
        header[6] = (data_address + delta) & 0xffffffff
    header[14] = (dll_table + delta) & 0xffffffff
    if export_directory:
        header[16] = (export_directory + delta) & 0xffffffff
    struct.pack_into('<25I', result, 0, *header)
    return bytes(result), count


def check_relocation(rom, entry, original, source_table):
    """Confirm a relocated executable differs from its source only by the address delta."""
    old_size, old_address, old_payload = original
    new_payload = rom.file_bytes(entry)
    delta = (entry.address - old_address) & 0xffffffff
    if len(new_payload) != old_size or len(new_payload) % 4:
        raise ValueError(f'{entry.path}: relocated size changed')
    pointer_words = {0x10, 0x14, 0x18, 0x38, 0x40}
    for offset in range(0, len(new_payload), 4):
        old_word = struct.unpack_from('<I', old_payload, offset)[0]
        new_word = struct.unpack_from('<I', new_payload, offset)[0]
        if new_word != old_word and (new_word - old_word) & 0xffffffff != delta:
            raise ValueError(f'{entry.path}: unexpected change at payload offset 0x{offset:x}')
        if offset in pointer_words and old_word and new_word != (old_word + delta) & 0xffffffff:
            raise ValueError(f'{entry.path}: header pointer at 0x{offset:x} was not rebased')
    table_offset = entry.data_offset + entry.size
    if struct.unpack_from('<I', new_payload, 0x38)[0] != entry.address + entry.size:
        raise ValueError(f'{entry.path}: reference table is not adjacent after relocation')
    if bytes(rom.data[table_offset:table_offset + len(source_table)]) != source_table:
        raise ValueError(f'{entry.path}: relocated reference table differs from the source')


def rebuild_image(source, output, removals=(), moves=()):
    manifest = json.loads((source / 'manifest.json').read_text())
    if manifest['format'] != 'psirom-fixed-layout-v2':
        raise ValueError('unsupported manifest format')
    data = bytearray((source / 'layout.bin').read_bytes())
    if len(data) != manifest['image_size'] or digest(data) != manifest['layout_sha256']:
        raise ValueError('layout data does not match manifest')
    previous_end = 0
    for record in sorted(manifest['files'], key=lambda item: item['offset']):
        offset, size = record['offset'], record['size']
        if offset < previous_end or size < 0 or offset + size > len(data):
            raise ValueError(f"invalid or overlapping extent: {record['path']}")
        payload = safe_output_path(source / 'files', record['path']).read_bytes()
        if len(payload) != size or digest(payload) != record['sha256']:
            raise ValueError(f"export differs from manifest: {record['path']}")
        data[offset:offset + size] = payload
        previous_end = offset + size
    for table in manifest.get('reference_tables', []):
        offset, count = table['offset'], table['count']
        pairs = table['entries']
        if len(pairs) != count or offset < 0 or offset + 4 + count * 8 > len(data):
            raise ValueError(f"invalid reference table for {table['owner']}")
        raw = bytearray(struct.pack('<HH', table['flags'], count))
        for pair in pairs:
            raw.extend(struct.pack('<II', pair['entry_point'], pair['table_address']))
        if digest(raw) != table['sha256']:
            raise ValueError(f"reference table differs from manifest: {table['owner']}")
        data[offset:offset + len(raw)] = raw
    if digest(data) != manifest['source_sha256']:
        raise ValueError('rebuilt image does not match original hash')
    if removals or moves:
        # Mutating operations remain limited to explicit Build 254 allowlist cases.
        supported_image = '290cf0f2f30b88cb4d4f1eef0cd0783384b1337ac8c834abf45323a6ce611b9e'
        supported_removals = {'system/apps/bombs/bombs.aif', 'system/apps/bombs/bombs.rsc',
                              'system/data/webform.rsc', 'system/apps/data/data.app',
                              'system/programs/appletviewer.exe', 'system/libs/webjavui.dll',
                              'system/opx/bmp.opx'}
        supported_moves = {'system/data/webform.rsc', 'system/data/ccp.ini',
                           'system/data/hosts', 'system/apps/bombs/bombs.aif',
                           'system/apps/bombs/bombs.rsc', 'system/apps/bombs/bombs.mbm',
                           'system/apps/data/data.app', 'system/apps/agenda/agenda.app',
                           'system/programs/cntsrv.exe', 'system/libs/ewsrv.exe',
                           'system/opx/date.opx'}
        wanted = [name.casefold() for name in removals]
        moved = [name.casefold() for name in moves]
        if (manifest['source_sha256'] != supported_image or
                len(set(wanted)) != len(wanted) or not set(wanted) <= supported_removals or
                len(set(moved)) != len(moved) or not set(moved) <= supported_moves or
                set(wanted) & set(moved)):
            raise ValueError('removal/move operation is not validated for this image or file')
        with tempfile.TemporaryDirectory(prefix='psirom-build-') as temporary:
            image = Path(temporary) / 'image.img'
            image.write_bytes(data)
            rom = EpocRom(image)
            original = {entry.path: (entry.size, entry.address, rom.file_bytes(entry))
                        for entry in rom.entries}
            source_tables = {}
            for entry in rom.entries:
                if entry.path.casefold() in EXECUTABLE_MOVES:
                    info = reference_table(rom, entry, rom.file_bytes(entry), require_adjacent=True)
                    source_tables[entry.path] = bytes(rom.data[info['offset']:info['offset'] + 4 + 8 * info['count']])
            for name in removals:
                rom.remove_file(name)
            image.write_bytes(rom.data)
            for name in moves:
                # Reparse after directory edits so each file record offset is current.
                rom = EpocRom(image)
                entry = next((item for item in rom.entries if item.path.casefold() == name.casefold()), None)
                if entry is None:
                    raise ValueError(f'file not found: {name}')
                payload = rom.file_bytes(entry)
                old_start = entry.data_offset
                extent = entry.size
                table = b''
                if entry.path.casefold() in EXECUTABLE_MOVES:
                    # The DLL reference table is adjacent to the payload and moves with it.
                    table_info = reference_table(rom, entry, payload, require_adjacent=True)
                    table = bytes(rom.data[old_start + entry.size:
                                           old_start + entry.size + 4 + table_info['count'] * 8])
                    extent += len(table)
                old_end = (old_start + extent + 3) & ~3
                new_start = (len(rom.data) + 3) & ~3
                new_address = rom.rom_base + new_start - rom.IMAGE_PREFIX_SIZE
                if table:
                    payload, rebased = rebase_payload(payload, entry.address, new_address)
                    print(f'Rebased {rebased} code words in {entry.path}')
                rom.data.extend(bytes(new_start - len(rom.data)))
                rom.data.extend(payload + table)
                new_end = (new_start + extent + 3) & ~3
                rom.data.extend(bytes(new_end - len(rom.data)))
                struct.pack_into('<I', rom.data, entry.record_offset + 4, new_address)
                rom.data[old_start:old_end] = b'\x99' * (old_end - old_start)
                image.write_bytes(rom.data)
                print(f'Moved {entry.path}: 0x{old_start:x} -> 0x{new_start:x}, '
                      f'ROM address 0x{entry.address:08x} -> 0x{new_address:08x}')
            result = EpocRom(image)
            retained = {entry.path: (entry.size, entry.address, result.file_bytes(entry))
                        for entry in result.entries}
            removed = {path for path in original if path.casefold() in wanted}
            if (len(removed) != len(wanted) or set(original) - set(retained) != removed
                    or set(retained) - set(original)
                    or any(retained[path][0] != original[path][0]
                           or (retained[path][2] != original[path][2]
                               and path.casefold() not in EXECUTABLE_MOVES) for path in retained)
                    or any(retained[path] != original[path] for path in retained
                           if path.casefold() not in moved)):
                raise ValueError('removal did not preserve the expected retained files')
            for name in moves:
                moved_path = next(path for path in original if path.casefold() == name.casefold())
                entry = next(entry for entry in result.entries if entry.path == moved_path)
                if entry.address != result.rom_base + entry.data_offset - result.IMAGE_PREFIX_SIZE:
                    raise ValueError(f'{moved_path}: moved address does not resolve to its new payload')
                if moved_path.casefold() in EXECUTABLE_MOVES:
                    check_relocation(result, entry, original[moved_path], source_tables[moved_path])
            data = rom.data
    with output.open('xb') as target:
        target.write(data)
    print(f'Rebuilt {output}; SHA-256 {digest(data)}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    export = commands.add_parser('export')
    export.add_argument('image', type=Path)
    export.add_argument('directory', type=Path)
    rebuild = commands.add_parser('rebuild')
    rebuild.add_argument('directory', type=Path)
    rebuild.add_argument('image', type=Path)
    rebuild.add_argument('--remove', action='append', default=[], metavar='ROM_PATH',
                         help='remove a validated Build 254 entry; may be repeated')
    rebuild.add_argument('--move-to-end', action='append', default=[], metavar='ROM_PATH',
                         help='move a validated Build 254 payload to aligned image end')
    compare = commands.add_parser('compare', help='compare two exported ROM file trees')
    compare.add_argument('original_export', type=Path)
    compare.add_argument('rebuilt_export', type=Path)
    roundtrip = commands.add_parser('roundtrip', help='export, rebuild, re-export, and compare')
    roundtrip.add_argument('image', type=Path)
    roundtrip.add_argument('original_export', type=Path)
    roundtrip.add_argument('rebuilt_image', type=Path)
    roundtrip.add_argument('rebuilt_export', type=Path)
    insert = commands.add_parser('insert-data', help='experimentally insert a data file into Build 254')
    insert.add_argument('directory', type=Path, help='original export directory')
    insert.add_argument('image', type=Path, help='new output image')
    insert.add_argument('rom_directory', help='destination directory')
    insert.add_argument('input_file', type=Path)
    insert.add_argument('rom_name', help='new file name')
    insert.add_argument('--create-dirs', action='store_true', help='create missing destination directories')
    args = parser.parse_args()
    if args.command == 'export':
        export_image(args.image, args.directory)
    elif args.command == 'rebuild':
        rebuild_image(args.directory, args.image, args.remove, args.move_to_end)
    elif args.command == 'compare':
        report = compare_exports(args.original_export, args.rebuilt_export)
        print(f"{'Identical' if report['identical'] else 'Different'}: "
              f"{len(report['unchanged'])} unchanged, {len(report['changed'])} changed, "
              f"{len(report['removed'])} removed, {len(report['added'])} added; "
              f"directories -{len(report['removed_directories'])} "
              f"+{len(report['added_directories'])}")
        for label in ('changed', 'removed', 'added', 'removed_directories', 'added_directories'):
            for path in report[label]:
                print(f'{label}: {path}')
    elif args.command == 'roundtrip':
        roundtrip_image(args.image, args.original_export, args.rebuilt_image, args.rebuilt_export)
    else:
        manifest = json.loads((args.directory / 'manifest.json').read_text())
        if manifest['source_sha256'] != '290cf0f2f30b88cb4d4f1eef0cd0783384b1337ac8c834abf45323a6ce611b9e':
            raise ValueError('insertion is experimental and limited to Build 254')
        payload = args.input_file.read_bytes()
        if (Path(args.rom_name).suffix.casefold() in ('.app', '.dll', '.exe', '.opx', '.ldd', '.pdd', '.rdl')
                or (len(payload) >= 4 and int.from_bytes(payload[:4], 'little') in (0x10000079, 0x1000007a))):
            raise ValueError('executable insertion is not supported')
        with tempfile.TemporaryDirectory(prefix='psirom-insert-') as tmp:
            source = Path(tmp) / 'source.img'
            rebuild_image(args.directory, source)
            rom = EpocRom(source)
            original = {e.path: (e.size, e.address, rom.file_bytes(e)) for e in rom.entries}
            original_dirs = set(rom.directories)
            rom.insert_file(args.rom_directory, args.rom_name, payload, args.create_dirs)
            source.write_bytes(rom.data)
            result = EpocRom(source)
            after = {e.path: (e.size, e.address, result.file_bytes(e)) for e in result.entries}
            inserted = f'{args.rom_directory}/{args.rom_name}'
            if set(after) != set(original) | {inserted} or any(after[p] != original[p] for p in original) or after[inserted][2] != payload:
                raise ValueError('inserted image does not preserve expected files')
            parts = args.rom_directory.split('/')
            expected_dirs = original_dirs | {'/'.join(parts[:i]) for i in range(1, len(parts) + 1)}
            if set(result.directories) != expected_dirs:
                raise ValueError('inserted image does not preserve expected directories')
            with args.image.open('xb') as output:
                output.write(result.data)
            print(f'Inserted {inserted}; SHA-256 {digest(result.data)}')


if __name__ == '__main__':
    main()
