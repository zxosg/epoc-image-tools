import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Tools"))
from psirom import EpocRom, RomError, default_code_offset, safe_output_path  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
IMAGE = ROOT / "osImages" / "netBook" / "OS.IMG"
NETPAD = ROOT / "osImages" / "netPad" / "netPad_v1.40(174)_ger.bin"
NETPAD_CONTAINER = ROOT / "osImages" / "netPad" / "sys$rom.img"
CONAN = ROOT / "osImages" / "Conan" / "Conan_v0.01(22)_engbuild" / "s2_2201.engbuild.img"
GEOFOX = ROOT / "osImages" / "Geofox" / "Geofox_v1.01(146)_eng" / "Geofox_v1.01(146)_eng.bin"
OSARIS = ROOT / "osImages" / "Osaris_v1.02(209)_eng" / "Osaris_v1.02(209)_eng.bin"
SERIES7 = ROOT / "osImages" / "s7" / "S7_v1.05(254)_b756_eng" / "S7_v1.05(254)_b756_eng.bin"
REVO_106 = ROOT / "osImages" / "Revo_v1.06(401)_nl" / "Revo_v1.06(401)_nl.bin"
REVO_108 = ROOT / "osImages" / "Revo_v1.08(14)_chitr" / "Revo_v1.08(14)_chitr.bin"
MC218 = ROOT / "osImages" / "MC218_v1.05(259)_eng" / "MC218_v1.05(259)_eng.bin"


class EpocRomTests(unittest.TestCase):
    def test_older_and_series7_directory_variants(self):
        expected = ((CONAN, 475, 33, 0x00160100, True),
                    (GEOFOX, 257, 31, 0x00920101, False),
                    (OSARIS, 202, 30, 0x00d10201, True),
                    (SERIES7, 419, 47, 0x00fe0501, True))
        for path, file_count, directory_count, version, root_is_list in expected:
            if not path.exists():
                continue
            with self.subTest(image=path.name):
                rom = EpocRom(path)
                self.assertEqual((len(rom.entries), len(rom.directories)),
                                 (file_count, directory_count))
                self.assertEqual(rom.version_word, version)
                self.assertEqual(rom.root_is_list, root_is_list)
                for entry in rom.entries:
                    self.assertEqual(len(rom.file_bytes(entry)), entry.size, entry.path)
                with self.assertRaisesRegex(RomError, "raw ROM"):
                    rom.remove_file(rom.entries[0].path)

    def test_revo_and_mc218_images(self):
        expected = ((REVO_106, 330, 38, 0x01910601),
                    (REVO_108, 372, 46, 0x000e0801),
                    (MC218, 467, 52, 0x01030501))
        for path, file_count, directory_count, version in expected:
            if not path.exists():
                continue
            with self.subTest(image=path.name):
                rom = EpocRom(path)
                self.assertTrue(rom.is_raw)
                self.assertEqual((len(rom.entries), len(rom.directories)),
                                 (file_count, directory_count))
                self.assertEqual(rom.version_word, version)
                self.assertTrue(rom.root_is_list)
                for entry in rom.entries:
                    self.assertEqual(len(rom.file_bytes(entry)), entry.size, entry.path)
        if REVO_108.exists():
            rom = EpocRom(REVO_108)
            self.assertIn("System/Data/說明", [entry.path for entry in rom.entries])

    @unittest.skipUnless(NETPAD_CONTAINER.exists(), "Netpad build 220 container not available")
    def test_netpad_container_addresses_and_read_only(self):
        rom = EpocRom(NETPAD_CONTAINER)
        self.assertTrue(rom.is_container)
        self.assertEqual((len(rom.entries), len(rom.directories)), (452, 52))
        self.assertEqual(rom.version_word, 0x00dc4601)
        entry = next(item for item in rom.entries if item.path == "System/Libs/CacheLdd.ldd")
        self.assertEqual((entry.address, entry.size), (0x510df86c, 1356))
        self.assertEqual(entry.data_offset, 0xc0000 + entry.address - rom.rom_base)
        self.assertEqual(rom.file_bytes(entry)[:4], bytes.fromhex("79000010"))
        with self.assertRaisesRegex(RomError, "containers"):
            rom.remove_file(entry.path)

    @unittest.skipUnless(NETPAD.exists(), "Netpad dump not available")
    def test_raw_netpad_directory_and_wrapped_equivalence(self):
        raw = EpocRom(NETPAD)
        self.assertTrue(raw.is_raw)
        self.assertEqual((len(raw.entries), len(raw.directories)), (415, 46))
        self.assertEqual(raw.rom_base, 0x50000000)
        self.assertIn("System/Templates/Fax/Fax Geschäftlich 1", [entry.path for entry in raw.entries])
        kernel = next(entry for entry in raw.entries if entry.path == "System/Libs/EKern.exe")
        self.assertEqual((kernel.address, kernel.size, default_code_offset(kernel, raw.file_bytes(kernel))),
                         (0x50003820, 167848, 0x7e0))
        with self.assertRaisesRegex(RomError, "raw ROM"):
            raw.remove_file(kernel.path)
        with tempfile.TemporaryDirectory() as temporary:
            image = Path(temporary) / "wrapped.img"
            image.write_bytes(b"EPOCARM ROM" + bytes(256 - len(b"EPOCARM ROM")) + raw.data)
            wrapped = EpocRom(image)
            self.assertEqual(raw.directories, wrapped.directories)
            self.assertEqual([(entry.path, entry.size, entry.address, raw.file_bytes(entry)) for entry in raw.entries],
                             [(entry.path, entry.size, entry.address, wrapped.file_bytes(entry)) for entry in wrapped.entries])

    def test_reads_rom_and_finds_sound_driver(self):
        rom = EpocRom(IMAGE)
        sound = next(entry for entry in rom.entries if entry.path.casefold() == "system/libs/esound.ldd")
        self.assertEqual(sound.size, 15060)
        self.assertEqual(sound.address, 0x50293720)
        payload = rom.file_bytes(sound)
        self.assertEqual(len(payload), sound.size)
        self.assertNotEqual(payload, bytes(sound.size))

    def test_default_code_offset_follows_rom_header(self):
        rom = EpocRom(IMAGE)
        sound = next(entry for entry in rom.entries if entry.path.casefold() == "system/libs/esound.ldd")
        self.assertEqual(default_code_offset(sound, rom.file_bytes(sound)), 0x64)
        data = next(entry for entry in rom.entries if entry.path == "System/Apps/Bombs/Bombs.mbm")
        self.assertEqual(default_code_offset(data, rom.file_bytes(data)), 0)

    def test_remove_file_updates_directory_and_payload(self):
        rom = EpocRom(IMAGE)
        original_payloads = {entry.path: rom.file_bytes(entry) for entry in rom.entries}
        removed = rom.remove_file("System/Apps/Bombs/Bombs.aif")
        self.assertEqual(len(removed), 3048)
        self.assertEqual(len(rom.entries), 450)  # Parsed entries are unchanged until reparsed.
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "removed.img"
            output.write_bytes(rom.data)
            rebuilt = EpocRom(output)
            self.assertEqual(len(rebuilt.entries), 449)
            self.assertFalse(any(entry.path.endswith("Bombs.aif") for entry in rebuilt.entries))
            self.assertEqual(rebuilt.data[0x2f98:0x2f9c], (60).to_bytes(4, "little"))
            self.assertEqual(rebuilt.data[0xbabedc:0xbacac4], b"\x99" * 3048)
            for entry in rebuilt.entries:
                self.assertEqual(rebuilt.file_bytes(entry), original_payloads[entry.path], entry.path)

    def test_remove_file_clears_aligned_payload_padding(self):
        rom = EpocRom(IMAGE)
        target = next(entry for entry in rom.entries if entry.path == "System/Data/irlan.RSC")
        self.assertEqual(target.size, 49)
        start = target.data_offset
        padded_end = (start + target.size + 3) & ~3
        rom.remove_file(target.path)
        self.assertEqual(rom.data[start:padded_end], b"\x99" * (padded_end - start))

    def test_rejects_wrong_image(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "not-rom.img"
            path.write_bytes(b"not a ROM")
            with self.assertRaises(RomError):
                EpocRom(path)

    def test_rejects_output_path_traversal(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaises(RomError):
                safe_output_path(root, "../outside.bin")


if __name__ == "__main__":
    unittest.main()
