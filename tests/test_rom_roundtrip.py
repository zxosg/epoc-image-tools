import json
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'Tools'))
from psirom import EpocRom, RomError  # noqa: E402
from rom_roundtrip import compare_exports, export_image, rebase_payload, rebuild_image  # noqa: E402

IMAGE = ROOT / 'osImages/netBook/OS 2.IMG'
REMOVALS = ['System/Apps/Bombs/Bombs.aif', 'System/Apps/Bombs/Bombs.RSC']


@pytest.fixture
def exported(tmp_path):
    if not IMAGE.exists():
        pytest.skip('Build 254 reference image is not available')
    destination = tmp_path / 'export'
    export_image(IMAGE, destination)
    return destination


def test_round_trip_matches_original(exported, tmp_path):
    manifest = json.loads((exported / 'manifest.json').read_text())
    assert len(manifest['files']) == 399
    assert len(manifest['reference_tables']) == 218
    assert sum(table['count'] for table in manifest['reference_tables']) == 1199
    assert 'System' in manifest['directories']
    output = tmp_path / 'rebuilt.img'
    rebuild_image(exported, output)
    assert output.read_bytes() == IMAGE.read_bytes()
    reexported = tmp_path / 'reexport'
    export_image(output, reexported)
    comparison = compare_exports(exported, reexported)
    assert comparison['identical']
    assert len(comparison['unchanged']) == 399
    assert comparison['changed'] == comparison['removed'] == comparison['added'] == []
    assert comparison['removed_directories'] == comparison['added_directories'] == []


def test_two_removals_match_psirom_checked_candidate(exported, tmp_path):
    expected = ROOT / 'osImages/netBook/python_os2_no_bombs_aif_rsc.img'
    if not expected.exists():
        pytest.skip('PsiROM-checked Python candidate is not available')
    output = tmp_path / 'removed.img'
    rebuild_image(exported, output, REMOVALS)
    assert output.read_bytes() == expected.read_bytes()


def test_webform_removal_matches_psirom_checked_candidate(exported, tmp_path):
    expected = ROOT / 'osImages/netBook/python_os2_no_webform.img'
    if not expected.exists():
        pytest.skip('PsiROM-checked WebForm candidate is not available')
    output = tmp_path / 'removed.img'
    rebuild_image(exported, output, ['System/Data/WebForm.RSC'])
    assert output.read_bytes() == expected.read_bytes()


def test_changed_export_is_rejected_without_output(exported, tmp_path):
    manifest = json.loads((exported / 'manifest.json').read_text())
    record = next(item for item in manifest['files'] if item['size'] > 0)
    payload = exported / 'files' / record['path']
    data = bytearray(payload.read_bytes())
    data[0] ^= 1
    payload.write_bytes(data)
    output = tmp_path / 'rebuilt.img'
    with pytest.raises(ValueError, match='export differs'):
        rebuild_image(exported, output)
    assert not output.exists()


def test_unvalidated_removal_is_rejected_without_output(exported, tmp_path):
    output = tmp_path / 'rebuilt.img'
    with pytest.raises(ValueError, match='not validated'):
        rebuild_image(exported, output, ['System/Libs/EKern.exe'])
    assert not output.exists()


def test_bitmap_move_matches_psirom_checked_candidate(exported, tmp_path):
    expected = ROOT / 'osImages/netBook/python_os2_moved_bombs_mbm.img'
    if not expected.exists():
        pytest.skip('PsiROM-checked bitmap move candidate is not available')
    output = tmp_path / 'moved.img'
    rebuild_image(exported, output, moves=['System/Apps/Bombs/Bombs.mbm'])
    assert output.read_bytes() == expected.read_bytes()


def test_executable_move_rebases_header_and_table(exported, tmp_path):
    output = tmp_path / 'moved.img'
    rebuild_image(exported, output, moves=['System/Apps/Data/Data.app'])
    rom = EpocRom(output)
    entry = next(item for item in rom.entries if item.path == 'System/Apps/Data/Data.app')
    header = struct.unpack_from('<25I', rom.file_bytes(entry), 0)
    assert entry.address == 0x50a7b000
    assert header[4] == header[5] == entry.address + 0x64
    assert header[14] == entry.address + entry.size  # reference table follows the payload
    assert header[16] == entry.address + 0x64 + 0x1ab38 - 0x38  # export directory in the code tail
    assert len(rom.entries) == 399


@pytest.mark.parametrize('path, export', [
    ('System/Apps/Agenda/Agenda.app', 'osimg_Agenda.app'),
    ('System/Libs/ApFile.dll', 'osgimg_ApFile.dll'),
    ('System/Programs/appletviewer.exe', 'osimg_appletviewer.exe'),
    ('System/Libs/EFile.exe', 'b450_EFile.exe'),
    ('System/Libs/EwSrv.exe', 'osimg_127932_EwSrv.exe'),
])
def test_rebase_matches_psirom_relocation_records(path, export):
    image, exported_file = ROOT / 'osImages/netBook/OS.IMG', ROOT / 'osImages/netBook' / export
    if not image.exists() or not exported_file.exists():
        pytest.skip('Build 450 image or PsiROM export is not available')
    rom = EpocRom(image)
    entry = next(item for item in rom.entries if item.path == path)
    payload = rom.file_bytes(entry)
    rebased, _ = rebase_payload(payload, entry.address, 0x50a7b000)
    export = exported_file.read_bytes()
    reloc_offset = struct.unpack_from('<I', export, 0x70)[0]
    size, _count = struct.unpack_from('<II', export, reloc_offset)
    relocations, position, end = set(), reloc_offset + 8, reloc_offset + 8 + size
    while position + 8 <= end:
        page, block = struct.unpack_from('<II', export, position)
        for index in range((block - 8) // 2):
            value = struct.unpack_from('<H', export, position + 8 + 2 * index)[0]
            if value >> 12 == 3:
                relocations.add(page + (value & 0xfff))
        position += block
    changed = {offset - 0x64 for offset in range(0x64, len(payload) - 3, 4)
               if payload[offset:offset + 4] != rebased[offset:offset + 4]}
    export_count = struct.unpack_from('<I', payload, 0x3c)[0]
    export_table = struct.unpack_from('<I', payload, 0x40)[0] - entry.address - 0x64
    exports = {export_table + 4 * index for index in range(export_count)}
    assert changed == relocations | exports


def test_existing_output_is_not_overwritten(exported, tmp_path):
    output = tmp_path / 'existing.img'
    output.write_bytes(b'existing')
    with pytest.raises(FileExistsError):
        rebuild_image(exported, output)
    assert output.read_bytes() == b'existing'


def test_insert_data_preserves_existing_files_and_parent_metadata(tmp_path):
    rom = EpocRom(IMAGE)
    original = {e.path: rom.file_bytes(e) for e in rom.entries}
    old_parent = bytes(rom.data[0x2dc8:0x2dcc])
    data = b'new data\n'
    rom.insert_file('System/Apps/Bombs', 'Insert.txt', data)
    assert bytes(rom.data[0x2dc8:0x2dcc]) == old_parent
    output = tmp_path / 'inserted.img'
    output.write_bytes(rom.data)
    result = EpocRom(output)
    contents = {e.path: result.file_bytes(e) for e in result.entries}
    assert contents.pop('System/Apps/Bombs/Insert.txt') == data
    assert contents == original
    with pytest.raises(RomError, match='already exists'):
        result.insert_file('System/Apps/Bombs', 'insert.TXT', data)


def test_insert_data_creates_nested_directories(tmp_path):
    rom = EpocRom(IMAGE)
    originals = {e.path: rom.file_bytes(e) for e in rom.entries}
    directories = set(rom.directories)
    rom.insert_file('System/Apps/Bombs/NewFolder/Inner', 'Example.txt', b'example', create_dirs=True)
    output = tmp_path / 'newdirs.img'
    output.write_bytes(rom.data)
    result = EpocRom(output)
    contents = {e.path: result.file_bytes(e) for e in result.entries}
    assert contents.pop('System/Apps/Bombs/NewFolder/Inner/Example.txt') == b'example'
    assert contents == originals
    assert set(result.directories) == directories | {'System/Apps/Bombs/NewFolder', 'System/Apps/Bombs/NewFolder/Inner'}
    with pytest.raises(RomError, match='collides with a file'):
        result.insert_file('System/Apps/Bombs/Bombs.mbm/Child', 'x', b'x', create_dirs=True)


def test_insert_and_remove_empty_directory(tmp_path):
    rom = EpocRom(IMAGE)
    original_files = {entry.path: rom.file_bytes(entry) for entry in rom.entries}
    original_dirs = set(rom.directories)
    rom.insert_directory('System/Apps/Bombs', 'NewFolder')
    rom.insert_directory('System/Apps/Bombs/NewFolder', 'Inner')
    output = tmp_path / 'directories.img'
    output.write_bytes(rom.data)
    edited = EpocRom(output)
    assert set(edited.directories) == original_dirs | {
        'System/Apps/Bombs/NewFolder', 'System/Apps/Bombs/NewFolder/Inner'}
    edited.remove_directory('System/Apps/Bombs/NewFolder/Inner')
    edited.remove_directory('System/Apps/Bombs/NewFolder')
    output.write_bytes(edited.data)
    restored = EpocRom(output)
    assert set(restored.directories) == original_dirs
    assert {entry.path: restored.file_bytes(entry) for entry in restored.entries} == original_files


def test_insert_directory_creates_missing_parent_directories(tmp_path):
    rom = EpocRom(IMAGE)
    rom.insert_directory('System/Apps/Bombs/NewParent', 'NewFolder', create_dirs=True)
    output = tmp_path / 'new_parent.img'
    output.write_bytes(rom.data)
    edited = EpocRom(output)
    assert 'System/Apps/Bombs/NewParent' in edited.directories
    assert 'System/Apps/Bombs/NewParent/NewFolder' in edited.directories
    with pytest.raises(RomError, match='not empty'):
        edited.remove_directory('System/Apps/Bombs/NewParent')


def test_agenda_move_rebases_header_and_table(exported, tmp_path):
    output = tmp_path / 'moved.img'
    rebuild_image(exported, output, moves=['System/Apps/Agenda/Agenda.app'])
    rom = EpocRom(output)
    entry = next(item for item in rom.entries if item.path == 'System/Apps/Agenda/Agenda.app')
    header = struct.unpack_from('<25I', rom.file_bytes(entry), 0)
    assert entry.address == 0x50a7b000 and entry.size == 2660
    assert header[4] == header[5] == entry.address + 0x64
    assert header[14] == entry.address + entry.size
    assert header[16] == header[14] - 4  # export directory precedes the table
    assert len(rom.entries) == 399


def test_rebase_rejects_data_with_rom_pointers():
    image = ROOT / 'osImages/netBook/OS.IMG'
    if not image.exists():
        pytest.skip('Build 450 image is not available')
    rom = EpocRom(image)
    entry = next(item for item in rom.entries if item.path == 'System/Libs/javai.dll')
    with pytest.raises(ValueError, match='initialized data'):
        rebase_payload(rom.file_bytes(entry), entry.address, 0x50a7b000)


def test_cntsrv_move_rebases_data_address(exported, tmp_path):
    output = tmp_path / 'moved.img'
    rebuild_image(exported, output, moves=['System/Programs/CNTSrv.exe'])
    rom = EpocRom(output)
    entry = next(item for item in rom.entries if item.path == 'System/Programs/CNTSrv.exe')
    payload = rom.file_bytes(entry)
    header = struct.unpack_from('<25I', payload, 0)
    assert entry.address == 0x50a7b000 and entry.size == 6552
    assert header[6] == header[5] + header[7]  # initialized data still follows the code
    assert header[14] == entry.address + entry.size
