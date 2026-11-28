#!/usr/bin/env python3
"""Tkinter explorer and editor for supported Psion EPOC32 ROM images."""

from __future__ import annotations

import struct
import hashlib
import re
import tempfile
import tkinter as tk
from pathlib import Path, PurePosixPath
from tkinter import filedialog, messagebox, simpledialog, ttk

from psirom import EpocRom, RomEntry, RomError, disassemble_entry, safe_output_path


FILE_TYPE_COLORS = {
    "EXE": "#c54f45",
    "DLL": "#d68026",
    "LIB": "#7c57a4",
    "APP": "#218c74",
    "E32": "#3e72b8",
    "RSC": "#b14f8a",
    "Other": "#8794a2",
    "Unused": "#f6f8fa",
}


class PsiRomWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("EPOC ROM Studio")
        self.root.geometry("1320x820")
        self.root.minsize(900, 560)
        self.rom: EpocRom | None = None
        self.source_path: Path | None = None
        self.selected_entry: RomEntry | None = None
        self.current_directory = ""
        self._assembly_cache: dict[str, str] = {}
        self._expanded_paths: set[str] = {"system"}
        self._search_hits: list[tuple[str, int]] = []
        self._search_index = -1
        self._data_view_start = 0
        self._data_view_bytes = b""
        self._active_search_hit: tuple[str, int] | None = None
        self._file_search_hits: list[str] = []
        self._file_search_index = -1
        self._file_search_query = ""
        self._context_item: str | None = None
        self._working_dir = tempfile.TemporaryDirectory(prefix="psirom-gui-")
        self._working_path = Path(self._working_dir.name) / "working.img"

        default_image = Path(__file__).resolve().parents[1] / "osImages" / "netBook" / "OS.IMG"
        self.image_var = tk.StringVar(value=str(default_image if default_image.exists() else ""))
        self.status_var = tk.StringVar(value="Choose a ROM image and load it.")
        self.info_var = tk.StringVar(value="No image loaded")
        self.image_detail_vars = {
            key: tk.StringVar(value="—")
            for key in ("device", "version", "kernel", "image_size", "mapped_size", "rom_base",
                        "format", "variants", "primary", "secondary", "kernel_data", "kernel_stack",
                        "system_data", "header_offset")
        }
        self._image_details_expanded = False
        self.path_var = tk.StringVar(value="/")
        self.search_var = tk.StringVar()
        self.file_search_var = tk.StringVar()
        self.relocate_executables_var = tk.BooleanVar(value=False)
        self.image_usage_var = tk.StringVar(value="")
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._close)

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=8)
        outer.pack(fill="both", expand=True)

        image_row = ttk.Frame(outer)
        image_row.pack(fill="x")
        image_row.columnconfigure(1, weight=1)
        ttk.Label(image_row, text="ROM image:").grid(row=0, column=0, sticky="w")
        ttk.Entry(image_row, textvariable=self.image_var).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(image_row, text="Browse…", command=self._browse_image).grid(row=0, column=2, sticky="ew")
        ttk.Button(image_row, text="Load", command=self._load_image).grid(row=0, column=3, sticky="ew", padx=(5, 0))
        summary_row = ttk.Frame(image_row)
        summary_row.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Label(summary_row, textvariable=self.info_var).pack(side="left")
        self.image_details_toggle = ttk.Button(
            summary_row, text="ROM details ▸", command=self._toggle_image_details, state="disabled")
        self.image_details_toggle.pack(side="left", padx=(10, 0))
        export_row = ttk.Frame(image_row)
        export_row.grid(row=1, column=2, columnspan=2, sticky="e", pady=(4, 0))
        image_export_group = ttk.Frame(export_row, relief="groove", borderwidth=1, padding=(6, 4))
        image_export_group.pack(side="left", padx=(0, 6))
        self.export_button = ttk.Button(
            image_export_group, text="Export image", command=self._export_image, state="disabled")
        self.export_button.pack(side="left")
        files_export_group = ttk.Frame(export_row, relief="groove", borderwidth=1, padding=(6, 4))
        files_export_group.pack(side="left")
        self.export_files_button = ttk.Button(
            files_export_group, text="Export files", command=self._export_all_files, state="disabled")
        self.export_files_button.pack(side="left")
        self.relocate_executables_check = ttk.Checkbutton(
            files_export_group, text="Relocate", variable=self.relocate_executables_var,
            state="disabled")
        self.relocate_executables_check.pack(side="left", padx=(8, 2))

        self.image_details_panel = ttk.LabelFrame(outer, text="ROM details", padding=8)
        detail_columns = (
            (("device", "Device (path hint)"), ("version", "ROM version"), ("kernel", "Kernel module"),
             ("image_size", "Image size"), ("mapped_size", "Mapped ROM size"), ("rom_base", "ROM base"),
             ("header_offset", "Header offset")),
            (("format", "Format"), ("variants", "Hardware variant IDs"), ("primary", "Primary boot file"),
             ("secondary", "Secondary boot file"), ("kernel_data", "Kernel data"),
             ("kernel_stack", "Kernel stack"), ("system_data", "System data size")),
        )
        for column, items in enumerate(detail_columns):
            detail_column = ttk.Frame(self.image_details_panel)
            detail_column.grid(row=0, column=column, sticky="new", padx=(0 if column == 0 else 16, 0))
            detail_column.columnconfigure(1, weight=1)
            for row, (key, title) in enumerate(items):
                ttk.Label(detail_column, text=f"{title}:").grid(row=row, column=0, sticky="nw", padx=(0, 8), pady=1)
                ttk.Label(detail_column, textvariable=self.image_detail_vars[key], anchor="w", justify="left",
                          wraplength=520).grid(row=row, column=1, sticky="new", pady=1)
        for column in (0, 1):
            self.image_details_panel.columnconfigure(column, weight=1, uniform="rom-detail-columns")

        usage_row = ttk.Frame(outer)
        self.usage_row = usage_row
        usage_row.pack(fill="x", pady=(7, 6))
        self.usage_canvas = tk.Canvas(usage_row, height=16, highlightthickness=0, background=FILE_TYPE_COLORS["Unused"])
        self.usage_canvas.pack(side="left", fill="x", expand=True)
        ttk.Label(usage_row, textvariable=self.image_usage_var, width=47, anchor="e").pack(side="right", padx=(8, 0))
        legend_row = ttk.Frame(outer)
        legend_row.pack(fill="x", pady=(0, 6))
        for label, color in FILE_TYPE_COLORS.items():
            marker = tk.Canvas(legend_row, width=10, height=10, highlightthickness=0, background=color)
            marker.pack(side="left", padx=(0, 3))
            ttk.Label(legend_row, text=label).pack(side="left", padx=(0, 10))
        self.usage_canvas.bind("<Configure>", self._draw_usage_map)

        search_panel = ttk.Frame(outer)
        search_panel.pack(fill="x", pady=(0, 7))
        search_panel.columnconfigure(1, weight=1)
        for column in (2, 3, 4):
            search_panel.columnconfigure(column, minsize=106, uniform="search-buttons")

        ttk.Label(search_panel, text="Find text:", width=18).grid(
            row=0, column=0, sticky="w", pady=(0, 4))
        self.search_entry = ttk.Entry(search_panel, textvariable=self.search_var)
        self.search_entry.grid(row=0, column=1, sticky="ew", padx=(6, 10), pady=(0, 4))
        self.search_entry.bind("<Return>", lambda _event: self._search_image())
        self.search_button = ttk.Button(search_panel, text="Find Text", command=self._search_image, state="disabled")
        self.search_button.grid(row=0, column=2, sticky="ew", padx=(0, 5), pady=(0, 4))
        self.prev_search_button = ttk.Button(search_panel, text="Previous", command=self._search_previous, state="disabled")
        self.prev_search_button.grid(row=0, column=3, sticky="ew", padx=(0, 5), pady=(0, 4))
        self.next_search_button = ttk.Button(search_panel, text="Next", command=self._search_next, state="disabled")
        self.next_search_button.grid(row=0, column=4, sticky="ew", pady=(0, 4))

        ttk.Label(search_panel, text="Find file:", width=18).grid(row=1, column=0, sticky="w")
        self.file_search_entry = ttk.Entry(search_panel, textvariable=self.file_search_var)
        self.file_search_entry.grid(row=1, column=1, sticky="ew", padx=(6, 10))
        self.file_search_entry.bind("<Return>", lambda _event: self._find_files())
        self.find_files_button = ttk.Button(search_panel, text="Find File", command=self._find_files, state="disabled")
        self.find_files_button.grid(row=1, column=2, sticky="ew", padx=(0, 5))
        self.find_prev_button = ttk.Button(search_panel, text="Previous", command=self._find_file_previous, state="disabled")
        self.find_prev_button.grid(row=1, column=3, sticky="ew", padx=(0, 5))
        self.find_next_button = ttk.Button(search_panel, text="Next", command=self._find_file_next, state="disabled")
        self.find_next_button.grid(row=1, column=4, sticky="ew")

        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=(0, 7))
        self.delete_file_button = ttk.Button(actions, text="Delete file", command=self._delete_file, state="disabled")
        self.delete_file_button.pack(side="left")
        self.delete_dir_button = ttk.Button(actions, text="Delete directory", command=self._delete_directory, state="disabled")
        self.delete_dir_button.pack(side="left", padx=(5, 0))
        self.insert_file_button = ttk.Button(actions, text="Insert file…", command=self._insert_file, state="disabled")
        self.insert_file_button.pack(side="left", padx=(16, 0))
        self.insert_dir_button = ttk.Button(actions, text="Insert directory…", command=self._insert_directory, state="disabled")
        self.insert_dir_button.pack(side="left", padx=(5, 0))
        file_export_group = ttk.Frame(actions, relief="groove", borderwidth=1, padding=(4, 2))
        file_export_group.pack(side="left", padx=(16, 0))
        self.export_file_button = ttk.Button(
            file_export_group, text="Export file…", command=self._export_file_copy, state="disabled")
        self.export_file_button.pack(side="left")
        self.relocate_file_check = ttk.Checkbutton(
            file_export_group, text="Relocate", variable=self.relocate_executables_var, state="disabled")
        self.relocate_file_check.pack(side="left", padx=(8, 2))
        body = tk.PanedWindow(
            outer,
            orient=tk.HORIZONTAL,
            showhandle=True,
            handlesize=14,
            handlepad=5,
            sashwidth=8,
            sashrelief="raised",
            relief="flat",
            borderwidth=0,
            opaqueresize=True,
        )
        body.pack(fill="both", expand=True)
        nav_panel = ttk.Frame(body, padding=(0, 0, 6, 0), width=220)
        list_panel = ttk.Frame(body, padding=(4, 0, 6, 0), width=700)
        properties_panel = ttk.Frame(body, padding=(6, 0, 0, 0), width=340)
        body.add(nav_panel, stretch="always", minsize=170)
        body.add(list_panel, stretch="always", minsize=350)
        body.add(properties_panel, stretch="always", minsize=250)

        ttk.Label(nav_panel, text="Directories").pack(anchor="w", pady=(0, 4))
        tree_frame = ttk.Frame(nav_panel)
        tree_frame.pack(fill="both", expand=True)
        self.dir_tree = ttk.Treeview(tree_frame, show="tree", selectmode="browse")
        self.dir_tree.pack(side="left", fill="both", expand=True)
        tree_scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.dir_tree.yview)
        tree_scroll.pack(side="right", fill="y")
        self.dir_tree.configure(yscrollcommand=tree_scroll.set)
        self.dir_tree.bind("<<TreeviewSelect>>", self._directory_selected)

        list_header = ttk.Frame(list_panel)
        list_header.pack(fill="x", pady=(0, 4))
        ttk.Label(list_header, text="Files").pack(side="left")
        ttk.Label(list_header, textvariable=self.path_var).pack(side="right")
        list_frame = ttk.Frame(list_panel)
        list_frame.pack(fill="both", expand=True)
        columns = ("name", "size", "uid1", "uid2", "uid3", "version")
        self.file_list = ttk.Treeview(list_frame, columns=columns, show="tree headings", selectmode="browse")
        self.file_list.heading("#0", text="")
        self.file_list.column("#0", width=26, minwidth=26, stretch=False, anchor="center")
        for key, title, width, anchor in (
            ("name", "Name", 210, "w"), ("size", "Size", 100, "e"),
            ("uid1", "UID1", 94, "center"), ("uid2", "UID2", 94, "center"),
            ("uid3", "UID3", 94, "center"), ("version", "Version", 110, "center"),
        ):
            self.file_list.heading(key, text=title, command=lambda col=key: self._sort_files(col))
            self.file_list.column(key, width=width, minwidth=width, stretch=(key == "name"), anchor=anchor)
        self.file_list.pack(side="left", fill="both", expand=True)
        files_y = ttk.Scrollbar(list_frame, orient="vertical", command=self.file_list.yview)
        files_y.pack(side="right", fill="y")
        self.file_list.configure(yscrollcommand=files_y.set)
        files_x = ttk.Scrollbar(list_panel, orient="horizontal", command=self.file_list.xview)
        files_x.pack(fill="x")
        self.file_list.configure(xscrollcommand=files_x.set)
        self.file_list.bind("<<TreeviewSelect>>", self._file_selected)
        self.file_list.bind("<Double-Button-1>", self._file_double_click)
        self.file_list.bind("<Delete>", lambda _event: self._delete_file())
        self.file_list.bind("<Button-3>", self._show_file_context_menu)
        self.file_list.bind("<Control-Button-1>", self._show_file_context_menu)
        self.file_list.bind("<F2>", self._rename_selected_item)
        self.file_context_menu = tk.Menu(self.root, tearoff=0)
        self.file_context_menu.add_command(label="Rename…", command=self._rename_context_item)
        self.file_context_menu.add_command(label="Export binary copy…", command=self._export_file_copy)

        ttk.Label(properties_panel, text="Properties").pack(anchor="w", pady=(0, 4))
        self.properties = ttk.Notebook(properties_panel)
        self.properties.pack(fill="both", expand=True)
        self.properties.bind("<<NotebookTabChanged>>", self._property_tab_changed)
        self.property_views: dict[str, tk.Text] = {}
        for key, title in (("general", "General"), ("code", "Code"), ("constant", "Constant data"),
                           ("data", "Data"), ("refs", "Ref. table")):
            page = ttk.Frame(self.properties, padding=6)
            self.properties.add(page, text=title)
            if key == "data":
                ttk.Label(page, text="Raw file bytes — right-click hex or ASCII; an ASCII selection is preserved for patching.").pack(anchor="w", pady=(0, 4))
            frame = ttk.Frame(page)
            frame.pack(fill="both", expand=True)
            view = tk.Text(frame, wrap="none", font="TkFixedFont", state="disabled", height=10)
            view.pack(side="left", fill="both", expand=True)
            y = ttk.Scrollbar(frame, orient="vertical", command=view.yview)
            y.pack(side="right", fill="y")
            view.configure(yscrollcommand=y.set)
            x = ttk.Scrollbar(page, orient="horizontal", command=view.xview)
            x.pack(fill="x")
            view.configure(xscrollcommand=x.set)
            self.property_views[key] = view
        self.property_views["data"].bind("<Button-3>", self._patch_data_byte)
        self.property_views["data"].bind("<Control-Button-1>", self._patch_data_byte)

        ttk.Label(outer, textvariable=self.status_var, relief="sunken", anchor="w", padding=(5, 3)).pack(fill="x", pady=(7, 0))

    def _browse_image(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Select EPOC ROM image",
            filetypes=(("Psion ROM images", "*.IMG *.img *.bin"), ("All files", "*.*")),
            parent=self.root,
        )
        if chosen:
            self.image_var.set(chosen)
            self._load_image()

    def _toggle_image_details(self) -> None:
        if not self.rom:
            return
        self._image_details_expanded = not self._image_details_expanded
        if self._image_details_expanded:
            self.image_details_panel.pack(fill="x", pady=(2, 0), before=self.usage_row)
            self.image_details_toggle.configure(text="ROM details ▾")
        else:
            self.image_details_panel.pack_forget()
            self.image_details_toggle.configure(text="ROM details ▸")

    def _refresh_image_metadata(self) -> None:
        if not self.rom:
            return
        rom = self.rom
        path = self.source_path or rom.path
        major = rom.version_word & 0xff
        minor = (rom.version_word >> 8) & 0xff
        build = rom.version_word >> 16
        self.info_var.set(
            f"{path.name}  •  EPOC {major}.{minor:02d} (Build {build})  •  "
            f"{len(rom.data):,} bytes  •  {len(rom.entries)} files  •  base 0x{rom.rom_base:08x}"
        )

        path_parts = "/".join(path.parts).casefold()
        path_components = {part.casefold() for part in path.parts}
        device_hints = (
            ("5mxpro", "Psion Series 5mx Pro"), ("mc218", "Ericsson MC218"),
            ("netbook", "Psion netBook"), ("netpad", "Psion netPad"),
            ("geofox", "Geofox One"), ("osaris", "Psion Osaris"),
            ("revo", "Psion Revo"), ("conan", "Psion Conan / Revo"),
            ("s7", "Psion Series 7"),
        )
        device = next((name for marker, name in device_hints
                       if (marker in path_parts if marker != "s7" else marker in path_components)),
                      "Not identified")

        def header_word(relative_offset: int) -> int | None:
            try:
                return rom._u32(rom.header_offset + relative_offset)
            except RomError:
                return None

        def entry_for_header_pointer(relative_offset: int) -> RomEntry | None:
            address = header_word(relative_offset)
            if not address:
                return None
            try:
                record_offset = rom._address_to_offset(address)
            except RomError:
                return None
            return next((entry for entry in rom.entries if entry.record_offset == record_offset), None)

        primary = entry_for_header_pointer(0x20)
        secondary = entry_for_header_pointer(0x24)
        kernel = next((entry for entry in rom.entries
                       if PurePosixPath(entry.path).name.casefold() in ("ekern.exe", "ekern.dll")), None)
        kernel_text = "Not identified"
        if kernel:
            version = self._version(rom.file_bytes(kernel))
            if version != "---":
                module_version, _separator, module_build = version.partition(" (")
                kernel_text = f"{kernel.path} · v{module_version} (Build {module_build.rstrip(')')})"
            else:
                kernel_text = kernel.path

        mapped_size = header_word(0x10)
        kernel_data = header_word(0x18)
        kernel_stack = header_word(0x1c)
        system_data = header_word(0x48)
        format_name = ("Netpad container" if rom.is_container else
                       "Raw ROM dump" if rom.is_raw else "EPOCARM ROM wrapper")
        variant_ids = ", ".join(f"0x{variant:08X}" for variant, _address in rom.root_variants)
        values = {
            "device": f"{device} (inferred from image path)" if device != "Not identified" else device,
            "version": f"EPOC {major}.{minor:02d} · Build {build}",
            "kernel": kernel_text,
            "image_size": f"{len(rom.data):,} bytes ({len(rom.data) / (1024 * 1024):.2f} MiB)",
            "mapped_size": (f"{mapped_size:,} bytes ({mapped_size / (1024 * 1024):.2f} MiB)"
                            if mapped_size else "Not reported"),
            "rom_base": f"0x{rom.rom_base:08X}",
            "format": format_name,
            "variants": variant_ids or "Not listed",
            "primary": primary.path if primary else "Not resolved",
            "secondary": secondary.path if secondary else "Not resolved",
            "kernel_data": f"0x{kernel_data:08X}" if kernel_data else "Not reported",
            "kernel_stack": f"0x{kernel_stack:08X}" if kernel_stack else "Not reported",
            "system_data": f"{system_data:,} bytes" if system_data else "Not reported",
            "header_offset": f"0x{rom.header_offset:X}",
        }
        for key, value in values.items():
            self.image_detail_vars[key].set(value)

    def _load_image(self) -> None:
        image = Path(self.image_var.get()).expanduser()
        try:
            rom = EpocRom(image)
        except (RomError, OSError) as exc:
            messagebox.showerror("Could not load ROM", str(exc), parent=self.root)
            return
        self.rom, self.source_path = rom, image.resolve()
        self._assembly_cache.clear()
        self._clear_selection()
        self._refresh_tree()
        self._refresh_image_metadata()
        self.image_details_toggle.configure(state="normal")
        self._refresh_image_usage()
        self._search_hits.clear()
        self._search_index = -1
        self.prev_search_button.configure(state="disabled")
        self.next_search_button.configure(state="disabled")
        self.search_button.configure(state="normal")
        self._file_search_hits.clear()
        self._file_search_index = -1
        self._file_search_query = ""
        self.find_files_button.configure(state="normal")
        self.find_prev_button.configure(state="disabled")
        self.find_next_button.configure(state="disabled")
        self.status_var.set(f"Loaded {image}")
        for button in (self.insert_file_button, self.insert_dir_button, self.export_button):
            button.configure(state="disabled" if rom.is_raw else "normal")
        self.export_files_button.configure(state="normal")
        self.relocate_executables_check.configure(state="normal")
        if rom.is_raw:
            kind = "Netpad ROM container" if rom.is_container else "raw ROM dump"
            self.status_var.set(f"Loaded {kind} {image} (read-only)")

    def _refresh_tree(self, select: str | None = None) -> None:
        if self.dir_tree.get_children():
            self._expanded_paths = {self._tree_path(iid).casefold() for iid in self._walk_tree_iids()
                                    if self.dir_tree.item(iid, "open")}
        self.dir_tree.delete(*self.dir_tree.get_children())
        self.file_list.delete(*self.file_list.get_children())
        if not self.rom:
            return
        directories = {item.casefold(): item for item in self.rom.directories}
        children: dict[str, list[str]] = {"": []}
        for path in self.rom.directories:
            parent = str(PurePosixPath(path).parent)
            if parent == ".":
                parent = ""
            children.setdefault(parent.casefold(), []).append(path)
            children.setdefault(path.casefold(), [])
        iid_by_path: dict[str, str] = {}

        def add(parent_path: str, parent_iid: str) -> None:
            for path in sorted(children.get(parent_path.casefold(), []), key=str.casefold):
                iid = self.dir_tree.insert(parent_iid, "end", text=PurePosixPath(path).name,
                                           open=path.casefold() in self._expanded_paths)
                iid_by_path[path.casefold()] = iid
                add(path, iid)

        root_dirs = sorted(children[""], key=str.casefold)
        for path in root_dirs:
            iid = self.dir_tree.insert("", "end", text=PurePosixPath(path).name,
                                       open=path.casefold() in self._expanded_paths)
            iid_by_path[path.casefold()] = iid
            add(path, iid)
        target = (self.current_directory if select is None else select).casefold()
        if not target:
            self.current_directory = ""
            self.dir_tree.selection_remove(self.dir_tree.selection())
        elif target in iid_by_path:
            for path, iid in iid_by_path.items():
                if target.startswith(path + "/"):
                    self.dir_tree.item(iid, open=True)
            self.dir_tree.selection_set(iid_by_path[target])
            self.dir_tree.see(iid_by_path[target])
            self.current_directory = directories[target]
        elif root_dirs:
            self.current_directory = root_dirs[0]
            self.dir_tree.selection_set(iid_by_path[self.current_directory.casefold()])
        self._populate_files()
        self._update_buttons()

    def _walk_tree_iids(self, parent: str = "") -> list[str]:
        result: list[str] = []
        for iid in self.dir_tree.get_children(parent):
            result.append(iid)
            result.extend(self._walk_tree_iids(iid))
        return result

    def _tree_path(self, iid: str) -> str:
        names = [self.dir_tree.item(iid, "text")]
        parent = self.dir_tree.parent(iid)
        while parent:
            names.append(self.dir_tree.item(parent, "text"))
            parent = self.dir_tree.parent(parent)
        return "/".join(reversed(names))

    def _directory_selected(self, _event: object = None) -> None:
        selected = self.dir_tree.selection()
        if not selected:
            return
        parent_iid = self.dir_tree.parent(selected[0])
        names = [self.dir_tree.item(selected[0], "text")]
        while parent_iid:
            names.append(self.dir_tree.item(parent_iid, "text"))
            parent_iid = self.dir_tree.parent(parent_iid)
        new_directory = "/".join(reversed(names))
        if new_directory.casefold() == self.current_directory.casefold():
            self.path_var.set("/" + self.current_directory)
            return
        self.current_directory = new_directory
        self.path_var.set("/" + self.current_directory)
        self.file_list.selection_remove(self.file_list.selection())
        self.selected_entry = None
        self._populate_files()
        self._show_properties(None)
        self._draw_usage_map()
        self._update_buttons()

    def _populate_files(self) -> None:
        self.file_list.delete(*self.file_list.get_children())
        if not self.rom:
            return
        prefix = self.current_directory.casefold() + "/"
        for directory in sorted(self.rom.directories, key=str.casefold):
            if directory.casefold().startswith(prefix) and "/" not in directory[len(prefix):]:
                self.file_list.insert("", "end", iid="d:" + directory, text="📁", values=(
                    PurePosixPath(directory).name, "", "", "", "", "Directory"))
        for entry in sorted((e for e in self.rom.entries if e.path.casefold().rsplit("/", 1)[0] == self.current_directory.casefold()), key=lambda e: e.path.casefold()):
            payload = self.rom.file_bytes(entry)
            uid = struct.unpack_from("<III", payload, 0) if len(payload) >= 12 else (0, 0, 0)
            version = self._version(payload)
            self.file_list.insert("", "end", iid="f:" + entry.path, text="▤", values=(
                PurePosixPath(entry.path).name, entry.size, *(f"{value:08X}" for value in uid), version))

    @staticmethod
    def _version(payload: bytes) -> str:
        if len(payload) >= 20 and struct.unpack_from("<I", payload, 0)[0] in (0x10000079, 0x1000007A):
            value = struct.unpack_from("<I", payload, 0x10)[0]
            major, minor, build = value & 0xFF, (value >> 8) & 0xFF, (value >> 16) & 0xFFFF
            return f"{major}.{minor} ({build})"
        return "---"

    def _file_selected(self, _event: object = None) -> None:
        selected = self.file_list.selection()
        iid = selected[0] if selected else ""
        if iid.startswith("f:") and self.rom:
            path = iid[2:].casefold()
            self.selected_entry = next((entry for entry in self.rom.entries if entry.path.casefold() == path), None)
        else:
            self.selected_entry = None
        search_offset = (self._active_search_hit[1]
                         if self.selected_entry and self._active_search_hit
                         and self.selected_entry.path.casefold() == self._active_search_hit[0].casefold()
                         else None)
        self._show_properties(self.selected_entry, search_offset)
        self._draw_usage_map()
        if search_offset is not None:
            self.properties.select(3)
            self._highlight_search(search_offset, len(self.search_var.get().encode("utf-8")))
        self._update_buttons()

    def _file_double_click(self, _event: object = None) -> None:
        selected = self.file_list.selection()
        if selected and selected[0].startswith("d:"):
            path = selected[0][2:]
            for item in self.dir_tree.get_children(""):
                found = self._tree_iid_for_path(path)
                if found:
                    self.dir_tree.selection_set(found)
                    self.dir_tree.see(found)
                    break

    def _show_file_context_menu(self, event: tk.Event) -> str:
        iid = self.file_list.identify_row(event.y)
        if not iid:
            return "break"
        self.file_list.selection_set(iid)
        self.file_list.focus(iid)
        self._context_item = iid
        self.file_context_menu.tk_popup(event.x_root, event.y_root)
        return "break"

    def _export_file_copy(self) -> None:
        if not self.rom or not self.selected_entry:
            return
        entry = self.selected_entry
        payload = self.rom.file_bytes(entry)
        if (self.relocate_executables_var.get() and len(payload) >= 4
                and struct.unpack_from("<I", payload)[0] in (0x10000079, 0x1000007A)):
            messagebox.showwarning(
                "Relocation export unavailable",
                "Standalone E32 export requires rebuilding imports and relocation sections. "
                "This conversion is not available yet; uncheck Relocate to export the ROM binary unchanged.",
                parent=self.root,
            )
            return
        destination = filedialog.asksaveasfilename(
            title="Export binary copy",
            initialfile=PurePosixPath(entry.path).name,
            parent=self.root,
        )
        if not destination:
            return
        try:
            Path(destination).write_bytes(payload)
        except OSError as exc:
            messagebox.showerror("Export failed", str(exc), parent=self.root)
            return
        self.status_var.set(f"Exported binary copy of {entry.path} to {destination}")

    def _export_all_files(self) -> None:
        if not self.rom:
            return
        if self.relocate_executables_var.get():
            messagebox.showwarning(
                "Relocation export unavailable",
                "Standalone E32 export requires rebuilding imports and relocation sections. "
                "This conversion is not available yet; uncheck this option to export the ROM binaries unchanged.",
                parent=self.root,
            )
            return
        destination = filedialog.askdirectory(
            title="Choose destination for ROM files",
            parent=self.root,
            mustexist=False,
        )
        if not destination:
            return
        root = Path(destination)
        try:
            file_targets = [safe_output_path(root, entry.path) for entry in self.rom.entries]
            existing = [path for path in file_targets if path.exists()]
            if existing and not messagebox.askyesno(
                    "Replace existing files?",
                    f"{len(existing)} exported file(s) already exist in this folder. Replace them?",
                    parent=self.root):
                return
            root.mkdir(parents=True, exist_ok=True)
            for directory in self.rom.directories:
                safe_output_path(root, directory).mkdir(parents=True, exist_ok=True)
            for entry, target in zip(self.rom.entries, file_targets):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(self.rom.file_bytes(entry))
        except (OSError, RomError) as exc:
            messagebox.showerror("Export failed", str(exc), parent=self.root)
            return
        self.status_var.set(f"Exported {len(self.rom.entries)} files to {destination} in ROM directory structure")

    def _rename_selected_item(self, _event: object = None) -> str:
        selection = self.file_list.selection()
        if selection:
            self._context_item = selection[0]
            self._rename_context_item()
        return "break"

    def _rename_context_item(self) -> None:
        iid = self._context_item
        self._context_item = None
        if not self.rom or not iid or not (iid.startswith("f:") or iid.startswith("d:")):
            return
        if self.rom.is_raw:
            messagebox.showinfo("Read-only ROM", "Editing raw ROM dumps is not supported.", parent=self.root)
            return
        is_directory = iid.startswith("d:")
        old_path = iid[2:]
        old_name = PurePosixPath(old_path).name
        new_name = simpledialog.askstring("Rename ROM entry", "New name:", initialvalue=old_name, parent=self.root)
        if new_name is None or new_name == old_name:
            return
        backup = bytes(self.rom.data)
        try:
            if is_directory:
                self.rom.rename_directory(old_path, new_name)
            else:
                self.rom.rename_file(old_path, new_name)
            self._persist_working_parse()
        except (RomError, OSError) as exc:
            self._restore_working(backup)
            messagebox.showerror("Rename failed", str(exc), parent=self.root)
            return
        new_path = f"{self.current_directory}/{new_name}"
        self._refresh_tree(self.current_directory)
        renamed_iid = ("d:" if is_directory else "f:") + new_path
        if self.file_list.exists(renamed_iid):
            self.file_list.selection_set(renamed_iid)
            self.file_list.focus(renamed_iid)
            self.file_list.see(renamed_iid)
            if not is_directory:
                self._file_selected()
        self.status_var.set(f"Renamed {old_path} to {new_path}")

    def _tree_iid_for_path(self, path: str) -> str | None:
        wanted = path.casefold()
        def walk(parent: str = "") -> str | None:
            for iid in self.dir_tree.get_children(parent):
                names = [self.dir_tree.item(iid, "text")]
                ancestor = self.dir_tree.parent(iid)
                while ancestor:
                    names.append(self.dir_tree.item(ancestor, "text"))
                    ancestor = self.dir_tree.parent(ancestor)
                if "/".join(reversed(names)).casefold() == wanted:
                    return iid
                found = walk(iid)
                if found:
                    return found
            return None
        return walk()

    def _show_properties(self, entry: RomEntry | None, search_offset: int | None = None) -> None:
        if not self.rom or not entry:
            for view in self.property_views.values():
                self._set_text(view, "Select a file to inspect its properties.")
            return
        payload = self.rom.file_bytes(entry)
        if search_offset is not None and len(payload) > 64 * 1024:
            self._data_view_start = max(0, search_offset - 4096)
            self._data_view_start -= self._data_view_start % 16
            self._data_view_bytes = payload[self._data_view_start:self._data_view_start + 64 * 1024]
        else:
            self._data_view_start = 0
            self._data_view_bytes = payload[:64 * 1024]
        uids = struct.unpack_from("<III", payload) if len(payload) >= 12 else (0, 0, 0)
        general = [f"Name: {PurePosixPath(entry.path).name}", f"Path: {entry.path}",
                   f"Address: 0x{entry.address:08X}", f"Size: {entry.size:,} bytes",
                   *(f"UID{index + 1}: 0x{value:08X}" for index, value in enumerate(uids)),
                   f"Version: {self._version(payload)}"]
        is_e32 = len(payload) >= 100 and uids[0] in (0x10000079, 0x1000007A)
        code_view = "Not an E32 executable or DLL."
        constant_view = "No E32 constant section."
        data_view = self._hex_dump(self._data_view_bytes, base_offset=self._data_view_start)
        refs_view = "No parsed E32 reference table."
        if is_e32:
            words = struct.unpack_from("<25I", payload)
            code_start = words[5] - entry.address
            code_size = words[7]
            text_size = words[8]
            data_size = words[9]
            const_start = max(0, code_start + text_size)
            const_size = max(0, code_size - text_size)
            general += [f"Entry point: 0x{words[4]:08X}",
                        f"Code: file+0x{code_start:X}, {text_size:,} bytes",
                        f"Constant data: file+0x{const_start:X}, {const_size:,} bytes",
                        f"Initialized data: file+0x{code_start + code_size:X}, {data_size:,} bytes"]
            code_view = "Select the Code tab to disassemble this E32 module."
            const_view = self._hex_dump(payload[const_start:const_start + const_size])
            try:
                from rom_roundtrip import reference_table
                table = reference_table(self.rom, entry, payload)
                if table:
                    refs_view = f"Address: 0x{table['address']:08X}\nFlags: 0x{table['flags']:04X}\nCount: {table['count']}\n\n"
                    refs_view += "".join(f"{i:04X}: entry=0x{x['entry_point']:08X} table=0x{x['table_address']:08X}\n"
                                         for i, x in enumerate(table["entries"]))
            except (ImportError, ValueError, RomError) as exc:
                refs_view = f"Reference table unavailable: {exc}"
        self._set_text(self.property_views["general"], "\n".join(general))
        self._set_text(self.property_views["code"], code_view)
        self._set_text(self.property_views["constant"], constant_view)
        self._set_text(self.property_views["data"], data_view)
        self._set_text(self.property_views["refs"], refs_view)
        self._property_tab_changed()

    def _refresh_image_usage(self) -> None:
        if not self.rom:
            self.usage_canvas.delete("all")
            self.image_usage_var.set("")
            return
        size = len(self.rom.data)
        padded = ((size + 1023) // 1024) * 1024
        free = padded - size
        self.image_usage_var.set(f"{size:,} B / {padded:,} B  •  {free:,} B free to 1 KiB boundary")
        self._draw_usage_map()

    @staticmethod
    def _file_type(entry: RomEntry, data: bytearray) -> str:
        suffix = PurePosixPath(entry.path).suffix.casefold()
        known_types = {".exe": "EXE", ".dll": "DLL", ".lib": "LIB", ".app": "APP", ".rsc": "RSC"}
        if suffix in known_types:
            return known_types[suffix]
        if entry.size >= 4 and struct.unpack_from("<I", data, entry.data_offset)[0] in (0x10000079, 0x1000007a):
            return "E32"
        return "Other"

    @staticmethod
    def _dim_color(color: str) -> str:
        background = (246, 248, 250)
        foreground = tuple(int(color[index:index + 2], 16) for index in (1, 3, 5))
        mixed = tuple(round((5 * base + value) / 6) for base, value in zip(background, foreground))
        return "#" + "".join(f"{value:02x}" for value in mixed)

    def _draw_usage_map(self, _event: object = None) -> None:
        if not hasattr(self, "usage_canvas"):
            return
        canvas = self.usage_canvas
        canvas.delete("all")
        width = canvas.winfo_width()
        height = canvas.winfo_height()
        if not self.rom or width <= 1 or height <= 1:
            return
        image_size = len(self.rom.data)
        if image_size <= 0:
            return
        selected_path = self.selected_entry.path.casefold() if self.selected_entry else None
        cursor = 0
        selected_segment = None
        for entry in sorted(self.rom.entries, key=lambda item: item.data_offset):
            start = max(cursor, entry.data_offset, 0)
            end = min(image_size, entry.data_offset + entry.size)
            if end <= start:
                continue
            type_name = self._file_type(entry, self.rom.data)
            color = FILE_TYPE_COLORS[type_name]
            is_selected = selected_path == entry.path.casefold()
            shown_color = color if is_selected or selected_path is None else self._dim_color(color)
            x0 = round(start * width / image_size)
            x1 = round(end * width / image_size)
            if x1 > x0:
                canvas.create_rectangle(x0, 0, x1, height, fill=shown_color, outline="")
            if is_selected:
                selected_segment = (x0, x1, color)
            cursor = max(cursor, end)
        if selected_segment:
            x0, x1, color = selected_segment
            if x1 - x0 < 2:
                center = (x0 + x1) // 2
                x0, x1 = max(0, center - 1), min(width, center + 1)
            canvas.create_rectangle(x0, 0, x1, height, fill=color, outline="")

    def _search_image(self) -> None:
        if not self.rom:
            return
        query = self.search_var.get()
        if not query:
            self.status_var.set("Enter text to search for.")
            return
        self._active_search_hit = None
        needle = query.encode("utf-8").lower()
        self._search_hits = []
        for entry in self.rom.entries:
            payload = self.rom.file_bytes(entry)
            start = 0
            lowered = payload.lower()
            while (offset := lowered.find(needle, start)) >= 0:
                self._search_hits.append((entry.path, offset))
                start = offset + max(1, len(needle))
        self._search_index = -1
        self.next_search_button.configure(state="normal" if self._search_hits else "disabled")
        self.prev_search_button.configure(state="normal" if self._search_hits else "disabled")
        if not self._search_hits:
            self._active_search_hit = None
            self.prev_search_button.configure(state="disabled")
            self.next_search_button.configure(state="disabled")
            self.property_views["data"].tag_remove("search-hit", "1.0", "end")
            self.status_var.set(f"No matches for {query!r}")
            return
        self._search_next()

    def _search_next(self) -> None:
        if not self._search_hits:
            return
        self._search_index = (self._search_index + 1) % len(self._search_hits)
        self._show_text_search_hit()

    def _search_previous(self) -> None:
        if not self._search_hits:
            return
        self._search_index = (self._search_index - 1) % len(self._search_hits)
        self._show_text_search_hit()

    def _show_text_search_hit(self) -> None:
        if not self.rom or not self._search_hits:
            return
        path, offset = self._search_hits[self._search_index]
        self._active_search_hit = (path, offset)
        parent = str(PurePosixPath(path).parent)
        self._refresh_tree(parent if parent != "." else "System")
        iid = "f:" + next(entry.path for entry in self.rom.entries if entry.path.casefold() == path.casefold())
        if self.file_list.exists(iid):
            self.file_list.selection_set(iid)
            self.file_list.focus(iid)
            self.file_list.see(iid)
            self._file_selected()
        self.status_var.set(f"Match {self._search_index + 1} of {len(self._search_hits)}: {path} at file offset 0x{offset:X}")

    def _find_files(self) -> None:
        if not self.rom:
            return
        query = self.file_search_var.get().strip()
        if not query:
            self.status_var.set("Enter a file name to find.")
            return
        needle = query.casefold()
        self._file_search_query = query
        self._file_search_hits = sorted(
            (entry.path for entry in self.rom.entries
             if needle in PurePosixPath(entry.path).name.casefold()),
            key=str.casefold,
        )
        self._file_search_index = -1
        state = "normal" if self._file_search_hits else "disabled"
        self.find_prev_button.configure(state=state)
        self.find_next_button.configure(state=state)
        if not self._file_search_hits:
            self.status_var.set(f"No files match {query!r}")
            return
        self._find_file_next()

    def _find_file_next(self) -> None:
        if not self.rom:
            return
        if self.file_search_var.get().strip() != self._file_search_query or not self._file_search_hits:
            self._find_files()
            return
        self._file_search_index = (self._file_search_index + 1) % len(self._file_search_hits)
        self._show_file_search_result()

    def _find_file_previous(self) -> None:
        if not self.rom:
            return
        if self.file_search_var.get().strip() != self._file_search_query or not self._file_search_hits:
            self._find_files()
            return
        self._file_search_index = (self._file_search_index - 1) % len(self._file_search_hits)
        self._show_file_search_result()

    def _show_file_search_result(self) -> None:
        if not self.rom or not self._file_search_hits:
            return
        path = self._file_search_hits[self._file_search_index]
        parent = str(PurePosixPath(path).parent)
        self._active_search_hit = None
        self._refresh_tree("" if parent == "." else parent)
        entry = next((item for item in self.rom.entries if item.path.casefold() == path.casefold()), None)
        if not entry:
            return
        iid = "f:" + entry.path
        if self.file_list.exists(iid):
            self.file_list.selection_set(iid)
            self.file_list.focus(iid)
            self.file_list.see(iid)
            self._file_selected()
        self.status_var.set(f"File {self._file_search_index + 1} of {len(self._file_search_hits)}: {entry.path}")

    def _highlight_search(self, offset: int, length: int) -> None:
        view = self.property_views["data"]
        view.tag_remove("search-hit", "1.0", "end")
        view.tag_configure("search-hit", background="#ffe66d", foreground="#111111")
        local = offset - self._data_view_start
        if local < 0 or local >= len(self._data_view_bytes):
            return
        for position in range(local, min(local + length, len(self._data_view_bytes))):
            row, byte_col = divmod(position, 16)
            line = row + 1
            for column in (10 + byte_col * 3, 59 + byte_col):
                view.tag_add("search-hit", f"{line}.{column}", f"{line}.{column + (2 if column < 59 else 1)}")
        view.see(f"{local // 16 + 1}.0")

    def _selected_ascii_span(self, entry: RomEntry) -> tuple[int, int] | None:
        view = self.property_views["data"]
        ranges = view.tag_ranges("sel")
        if len(ranges) != 2:
            return None
        start, end = (str(item) for item in ranges)
        start_line, start_col = (int(part) for part in start.split("."))
        end_line, end_col = (int(part) for part in end.split("."))
        if start_line != end_line or start_col < 59 or end_col <= start_col:
            return None
        line_text = view.get(f"{start_line}.0", f"{start_line}.end")
        try:
            line_offset = int(line_text[:8], 16)
        except ValueError:
            return None
        row_length = min(16, entry.size - line_offset)
        selection_start = start_col - 59
        selection_length = end_col - start_col
        if (selection_start < 0 or selection_start + selection_length > row_length
                or end_col > 59 + row_length):
            return None
        return line_offset + selection_start, selection_length

    def _patch_data_byte(self, event: tk.Event) -> str | None:
        entry = self.selected_entry
        if not self.rom or not entry:
            return None
        if self.rom.is_raw:
            messagebox.showinfo("Read-only ROM", "Editing raw ROM dumps is not supported.", parent=self.root)
            return "break"
        view = self.property_views["data"]
        index = view.index(f"@{event.x},{event.y}")
        line_number, column = (int(part) for part in index.split("."))
        line_text = view.get(f"{line_number}.0", f"{line_number}.end")
        try:
            line_offset = int(line_text[:8], 16)
        except ValueError:
            return "break"
        if 10 <= column < 57:
            byte_index = (column - 10) // 3
            text_mode = False
        elif 59 <= column < 75:
            byte_index = column - 59
            text_mode = True
        else:
            return "break"
        file_offset = line_offset + byte_index
        if not 0 <= file_offset < entry.size:
            return "break"
        current = self.rom.data[entry.data_offset + file_offset]
        address = f"file offset 0x{file_offset:X} (image address 0x{entry.address + file_offset:08X})"
        payload = self.rom.file_bytes(entry)
        if text_mode:
            selected_span = self._selected_ascii_span(entry)
            if selected_span and selected_span[0] <= file_offset < selected_span[0] + selected_span[1]:
                text_start, text_length = selected_span
            else:
                text_start, text_length = file_offset, 1
            old_string = payload[text_start:text_start + text_length]
            value = simpledialog.askstring(
                "Patch selected text",
                f"Text starts at file offset 0x{text_start:X}. No selection means the clicked character only; longer input overwrites following bytes and is truncated at end of file:",
                initialvalue=old_string.decode("latin-1"), parent=self.root)
            if value is None:
                return "break"
            try:
                replacement = value.encode("latin-1")
            except UnicodeEncodeError:
                messagebox.showerror("Invalid text", "Text must be representable as single-byte Latin-1.", parent=self.root)
                return "break"
            file_offset = text_start
        else:
            value = simpledialog.askstring(
                "Patch bytes",
                f"Enter byte values at {address}, separated by spaces or commas. Use decimal or hex (0xFF or FF):",
                initialvalue=f"{current:02X}", parent=self.root)
            if value is None:
                return "break"
            tokens = [token for token in re.split(r"[\s,]+", value.strip()) if token]
            parsed: list[int] = []
            try:
                for token in tokens:
                    if token.lower().startswith("0x"):
                        number = int(token, 16)
                    elif any(character in "abcdefABCDEF" for character in token):
                        number = int(token, 16)
                    else:
                        number = int(token, 10)
                    if not 0 <= number <= 255:
                        raise ValueError
                    parsed.append(number)
            except ValueError:
                messagebox.showerror("Invalid byte values", "Enter byte values from 0 to 255, or hex bytes from 00 to FF.", parent=self.root)
                return "break"
            if not parsed:
                messagebox.showerror("No byte values", "Enter at least one byte value.", parent=self.root)
                return "break"
            replacement = bytes(parsed)
        backup = bytes(self.rom.data)
        available = entry.size - file_offset
        truncated = len(replacement) > available
        replacement = replacement[:available]
        self.rom.data[entry.data_offset + file_offset:entry.data_offset + file_offset + len(replacement)] = replacement
        try:
            self._persist_working_parse()
        except RomError as exc:
            self._restore_working(backup)
            messagebox.showerror("Patch failed", str(exc), parent=self.root)
            return "break"
        self._assembly_cache.pop(entry.path.casefold(), None)
        self.selected_entry = next(item for item in self.rom.entries if item.path.casefold() == entry.path.casefold())
        self._populate_files()
        iid = "f:" + self.selected_entry.path
        if self.file_list.exists(iid):
            self.file_list.selection_set(iid)
        self._active_search_hit = None
        self._show_properties(self.selected_entry, file_offset)
        self.properties.select(3)
        view = self.property_views["data"]
        view.see(f"{(file_offset - self._data_view_start) // 16 + 1}.0")
        suffix = " (truncated at file end)" if truncated else ""
        self.status_var.set(f"Patched {len(replacement)} byte(s) in {entry.path} from file offset 0x{file_offset:X}{suffix}; file size is unchanged")
        return "break"

    def _property_tab_changed(self, _event: object = None) -> None:
        if not self.rom or not self.selected_entry or self.properties.index(self.properties.select()) != 1:
            return
        key = self.selected_entry.path.casefold()
        cached = self._assembly_cache.get(key)
        if cached is None:
            try:
                payload = self.rom.file_bytes(self.selected_entry)
                if len(payload) >= 100 and struct.unpack_from("<I", payload)[0] in (0x10000079, 0x1000007A):
                    header = struct.unpack_from("<25I", payload)
                    cached = disassemble_entry(self.rom, self.selected_entry, size=header[8])
                else:
                    cached = disassemble_entry(self.rom, self.selected_entry)
            except RomError as exc:
                cached = str(exc)
            self._assembly_cache[key] = cached
        self._set_text(self.property_views["code"], cached)

    @staticmethod
    def _hex_dump(data: bytes, limit: int = 64 * 1024, base_offset: int = 0) -> str:
        if not data:
            return "(empty)"
        shown = data[:limit]
        lines = []
        for offset in range(0, len(shown), 16):
            chunk = shown[offset:offset + 16]
            hex_part = " ".join(f"{byte:02X}" for byte in chunk)
            ascii_part = "".join(chr(byte) if 32 <= byte < 127 else "." for byte in chunk)
            lines.append(f"{base_offset + offset:08X}  {hex_part:<47}  {ascii_part}")
        if len(data) > limit:
            lines.append(f"… truncated; showing first {limit:,} of {len(data):,} bytes")
        return "\n".join(lines)

    @staticmethod
    def _set_text(view: tk.Text, text: str) -> None:
        view.configure(state="normal")
        view.delete("1.0", "end")
        view.insert("1.0", text)
        view.configure(state="disabled")

    def _sort_files(self, column: str) -> None:
        rows = [(self.file_list.set(iid, column), iid) for iid in self.file_list.get_children("")]
        rows.sort(key=lambda pair: (int(pair[0]) if column == "size" and pair[0].isdigit() else pair[0].casefold()))
        for index, (_value, iid) in enumerate(rows):
            self.file_list.move(iid, "", index)

    def _update_buttons(self) -> None:
        loaded = self.rom is not None and not self.rom.is_raw
        selected = self.file_list.selection()
        is_file = bool(selected and selected[0].startswith("f:"))
        tree_sel = self.dir_tree.selection()
        is_deletable_dir = bool(tree_sel and self.current_directory.casefold() != "system")
        self.delete_file_button.configure(state="normal" if loaded and is_file else "disabled")
        self.delete_dir_button.configure(state="normal" if loaded and is_deletable_dir else "disabled")
        self.export_file_button.configure(state="normal" if self.rom and is_file else "disabled")
        self.relocate_file_check.configure(state="normal" if self.rom and is_file else "disabled")

    def _persist_working_parse(self) -> None:
        assert self.rom
        self._working_path.write_bytes(self.rom.data)
        self.rom = EpocRom(self._working_path)
        self._refresh_image_usage()
        self._refresh_image_metadata()

    def _delete_file(self) -> None:
        if not self.rom or not self.selected_entry:
            return
        path = self.selected_entry.path
        if not messagebox.askyesno("Delete ROM file", f"Remove {path} from the working image?", parent=self.root):
            return
        backup = bytes(self.rom.data)
        try:
            self.rom.remove_file(path)
            self._persist_working_parse()
        except (RomError, OSError) as exc:
            self._restore_working(backup)
            messagebox.showerror("Delete failed", str(exc), parent=self.root)
            return
        self._clear_selection()
        self._refresh_tree(self.current_directory)
        self.status_var.set(f"Removed {path} from the working image")

    def _delete_directory(self) -> None:
        if not self.rom or not self.current_directory or self.current_directory.casefold() == "system":
            return
        path = self.current_directory
        if not messagebox.askyesno("Delete ROM directory", f"Remove {path} and all its files/subdirectories from the working image?", parent=self.root):
            return
        backup = bytes(self.rom.data)
        try:
            files = [entry.path for entry in self.rom.entries if entry.path.casefold().startswith(path.casefold() + "/")]
            dirs = [directory for directory in self.rom.directories if directory.casefold().startswith(path.casefold() + "/")]
            for filename in sorted(files, key=str.casefold):
                self.rom.remove_file(filename)
            for directory in sorted(dirs + [path], key=lambda item: (-item.count("/"), item.casefold())):
                self.rom.remove_directory(directory)
            self._persist_working_parse()
        except (RomError, OSError) as exc:
            self._restore_working(backup)
            messagebox.showerror("Delete failed", str(exc), parent=self.root)
            return
        parent = str(PurePosixPath(path).parent)
        self.current_directory = "System" if parent == "." else parent
        self._clear_selection()
        self._refresh_tree(self.current_directory)
        self.status_var.set(f"Removed directory {path} from the working image")

    def _insert_file(self) -> None:
        if not self.rom:
            return
        filename = filedialog.askopenfilename(title="Choose file to insert", parent=self.root)
        if not filename:
            return
        source = Path(filename)
        default = f"{self.current_directory}/{source.name}" if self.current_directory else source.name
        target = simpledialog.askstring("Insert file", "ROM path (you can enter new folder names):", initialvalue=default, parent=self.root)
        if not target:
            return
        parts = PurePosixPath(target.replace("\\", "/")).parts
        if not parts or any(part in ("", ".", "..") for part in parts):
            messagebox.showerror("Invalid ROM path", target, parent=self.root)
            return
        create_dirs = messagebox.askyesno("Create missing directories?", "Create any missing parent directories in the ROM?", parent=self.root)
        backup = bytes(self.rom.data)
        try:
            self.rom.insert_file("/".join(parts[:-1]), parts[-1], source.read_bytes(), create_dirs)
            self._persist_working_parse()
        except (RomError, OSError) as exc:
            self._restore_working(backup)
            messagebox.showerror("Insert failed", str(exc), parent=self.root)
            return
        parent = "/".join(parts[:-1]) or self.current_directory
        self._refresh_tree(parent)
        self.status_var.set(f"Inserted {target} into the working image")

    def _insert_directory(self) -> None:
        if not self.rom:
            return
        default = f"{self.current_directory}/NewFolder" if self.current_directory else "NewFolder"
        target = simpledialog.askstring("Insert directory", "ROM directory path:", initialvalue=default, parent=self.root)
        if not target:
            return
        parts = PurePosixPath(target.replace("\\", "/")).parts
        if not parts or any(part in ("", ".", "..") for part in parts):
            messagebox.showerror("Invalid ROM path", target, parent=self.root)
            return
        create_dirs = messagebox.askyesno("Create missing parent directories?", "Create any missing parent directories?", parent=self.root)
        backup = bytes(self.rom.data)
        try:
            self.rom.insert_directory("/".join(parts[:-1]), parts[-1], create_dirs)
            self._persist_working_parse()
        except (RomError, OSError) as exc:
            self._restore_working(backup)
            messagebox.showerror("Insert failed", str(exc), parent=self.root)
            return
        self._refresh_tree("/".join(parts))
        self.status_var.set(f"Created directory {target} in the working image")

    def _export_image(self) -> None:
        if not self.rom:
            return
        suggested = (self.source_path.stem + "_edited.img") if self.source_path else "edited.img"
        output = filedialog.asksaveasfilename(
            title="Export new ROM image", initialfile=suggested,
            defaultextension=".img", filetypes=(("ROM image", "*.img *.IMG"), ("All files", "*.*")),
            parent=self.root,
        )
        if not output:
            return
        destination = Path(output).expanduser().resolve()
        if self.source_path and destination == self.source_path:
            messagebox.showerror("Choose a new path", "The source image will not be overwritten.", parent=self.root)
            return
        if destination.exists():
            messagebox.showerror("Choose an unused path", "Export will not overwrite an existing file.", parent=self.root)
            return
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(self.rom.data)
            checked = EpocRom(destination)
            expected = {entry.path.casefold(): self.rom.file_bytes(entry) for entry in self.rom.entries}
            actual = {entry.path.casefold(): checked.file_bytes(entry) for entry in checked.entries}
            expected_dirs = {directory.casefold() for directory in self.rom.directories}
            actual_dirs = {directory.casefold() for directory in checked.directories}
            if expected != actual or actual_dirs != expected_dirs:
                raise RomError("exported image did not re-parse with the same file contents and directory tree")
        except (RomError, OSError) as exc:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
            messagebox.showerror("Export failed", str(exc), parent=self.root)
            return
        image_hash = hashlib.sha256(checked.data).hexdigest()
        self.status_var.set(f"Exported {destination}  •  {len(checked.data):,} bytes  •  SHA-256 {image_hash}")
        messagebox.showinfo("Image exported", f"Saved and re-opened successfully:\n{destination}\n\n{len(checked.entries)} files, {len(checked.directories)} directories\nSHA-256 {image_hash}", parent=self.root)

    def _restore_working(self, data: bytes) -> None:
        if self.rom:
            self._working_path.write_bytes(data)
            self.rom = EpocRom(self._working_path)
            self._refresh_image_usage()

    def _clear_selection(self) -> None:
        self.selected_entry = None
        for view in self.property_views.values():
            self._set_text(view, "Select a file to inspect its properties.")

    def _close(self) -> None:
        self._working_dir.cleanup()
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    PsiRomWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
