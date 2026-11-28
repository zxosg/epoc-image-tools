# EPOC Image Tools

Desktop and command-line tools for working with Psion EPOC ROM images and MBM
bitmap files.

## Tools

- **EPOC ROM Studio** browses and analyzes supported ROM images. ROM editing and
  rebuilding features are experimental; the tool documents which image formats
  and operations have been validated.
- **EPOC MBM Studio** previews MBM files and converts common raster images to
  EPOC MBM format, with palette, dithering, and image adjustment options.
- The command-line tools are `Tools/psirom.py`, `Tools/mbmconv.py`, and
  `Tools/rom_roundtrip.py`.

No EPOC ROM images, extracted ROM files, SDK binaries, or bundled third-party
ROM utilities are included in this repository. Use ROM files only when you
have the right to possess and process them.

## Run from source

Requires Python 3.10 or later, Tkinter for the desktop apps, and the packages
listed in `Tools/requirements.txt`.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r Tools/requirements.txt
.venv/bin/python Tools/psirom_gui.py
.venv/bin/python Tools/mbm_gui.py
```

On Windows, use `.venv\\Scripts\\python.exe` in place of `.venv/bin/python`.
Some Linux distributions package Tkinter separately from Python.

The command-line tools can be run directly with Python:

```sh
python Tools/psirom.py --help
python Tools/mbmconv.py --help
python Tools/rom_roundtrip.py --help
```

## Build downloads

Tag a commit with a version such as `v1.0.0` to build Windows, Linux, and macOS
archives with GitHub Actions. The macOS app is currently unsigned and
notarization is not configured.

## Tests and sample images

The existing ROM parser and round-trip tests use ROM dumps and comparison files
that are intentionally not distributed here. Those corpus-dependent tests need
the corresponding local research files to run.

## License

Original project code is released under the MIT License; see [LICENSE](LICENSE).
Third-party dependencies remain under their own licenses. This license does not
cover ROM images or other third-party files that are not included here.
