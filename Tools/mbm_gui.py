#!/usr/bin/env python3
"""Tkinter image browser, EPOC MBM previewer, and converter."""

from __future__ import annotations

import queue
import json
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from mbmconv import MbmError, TransformOptions, decode_mbm, encode_mbm_images, transform_image


IMAGE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp",
    ".ppm", ".pgm", ".pbm", ".pnm", ".ico",
}
FILE_TYPES = [
    ("Images", "*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff *.webp *.ppm *.pgm *.pbm *.pnm *.ico"),
    ("All files", "*"),
]
FORMAT_LABELS = {
    "Gray 2 (1 bpp) — black & white": "gray1",
    "Gray 4 (2 bpp) — 4 shades": "gray2",
    "Gray 16 (4 bpp) — 16 shades": "gray4",
    "Gray 256 (8 bpp) — 256 shades": "gray8",
    "Color 16 (4 bpp) — palette": "color4",
    "Color 256 (8 bpp) — palette": "color8",
    "Color 4K (12 bpp) — RGB444": "color12",
    "Color 64K (16 bpp) — RGB565": "color16",
    "Color 16M (24 bpp) — RGB888": "color24",
}
FORMAT_LABEL_BY_MODE = {mode: label for label, mode in FORMAT_LABELS.items()}
SOURCE_MODE_BY_DEPTH = {
    (1, False): "gray1",
    (2, False): "gray2",
    (4, False): "gray4",
    (8, False): "gray8",
    (4, True): "color4",
    (8, True): "color8",
    (12, True): "color12",
    (16, True): "color16",
    (24, True): "color24",
}

SETTINGS_PATH = Path.home() / ".config" / "epoc-image-studio" / "settings.json"


def _last_folder() -> Path:
    try:
        folder = Path(json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))["last_folder"])
        if folder.is_dir():
            return folder
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return Path.cwd()


def _save_last_folder(folder: Path) -> None:
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps({"last_folder": str(folder)}), encoding="utf-8")
    except OSError:
        pass


class MbmStudio:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("EPOC Image Studio")
        self.root.geometry("1280x820")
        self.root.minsize(900, 600)

        self.folder_var = tk.StringVar(value=str(_last_folder()))
        self.format_var = tk.StringVar(value="Color 16 (4 bpp) — palette")
        self.dither_var = tk.IntVar(value=100)
        self.dither_label_var = tk.StringVar(value="100%")
        self.resize_enabled_var = tk.BooleanVar(value=False)
        self.resize_mode_var = tk.StringVar(value="Pixels")
        self.resize_width_enabled_var = tk.BooleanVar(value=True)
        self.resize_height_enabled_var = tk.BooleanVar(value=True)
        self.resize_width_var = tk.StringVar(value="320")
        self.resize_height_var = tk.StringVar(value="240")
        self.resize_width_percent_var = tk.StringVar(value="100")
        self.resize_height_percent_var = tk.StringVar(value="100")
        self.resize_interpolation_var = tk.StringVar(value="Bilinear")
        self.gamma_enabled_var = tk.BooleanVar(value=False)
        self.gamma_var = tk.StringVar(value="1.0")
        self.brightness_enabled_var = tk.BooleanVar(value=False)
        self.brightness_var = tk.StringVar(value="100")
        self.contrast_enabled_var = tk.BooleanVar(value=False)
        self.contrast_var = tk.StringVar(value="100")
        self.sharpen_enabled_var = tk.BooleanVar(value=False)
        self.sharpen_var = tk.StringVar(value="0")
        self.soften_enabled_var = tk.BooleanVar(value=False)
        self.soften_var = tk.StringVar(value="0")
        self.adjusted_preview_var = tk.BooleanVar(value=False)
        self.zoom_var = tk.StringVar(value="Fit")
        self.status_var = tk.StringVar(value="Choose a folder to browse images and MBM files.")
        self.page_var = tk.StringVar(value="0 / 0")

        self.current_folder = Path(self.folder_var.get())
        self.selected_path: Path | None = None
        self.source_pages: list[Image.Image] = []
        self._source_metadata: list[dict] = []
        self._source_is_mbm = False
        self._format_user_selected = False
        self._show_all = False
        self._gallery_photos: list[ImageTk.PhotoImage] = []
        self._gallery_columns = 0
        self._adjustments_expanded = False
        self.page_index = 0
        self.preview_image: Image.Image | None = None
        self.transformed_preview_image: Image.Image | None = None
        self.preview_photo: ImageTk.PhotoImage | None = None
        self._preview_token = 0
        self._preview_after: str | None = None
        self._results: queue.Queue = queue.Queue()
        self._loaded_tree_dirs: set[str] = set()
        self._file_paths: dict[str, Path] = {}

        self._build_ui()
        self._sync_dither_state()
        self._sync_transform_controls()
        self._set_root_folder(self.current_folder)
        self.root.bind_all("<Left>", self._page_key, add="+")
        self.root.bind_all("<Right>", self._page_key, add="+")
        modifier = "Command" if sys.platform == "darwin" else "Control"
        self.root.bind_all(f"<{modifier}-o>", self._open_image_shortcut, add="+")
        self.root.bind_all(f"<{modifier}-b>", self._adjusted_preview_shortcut, add="+")
        self.root.bind_all("<MouseWheel>", self._gallery_wheel, add="+")
        self.root.bind_all("<Button-4>", self._gallery_wheel, add="+")
        self.root.bind_all("<Button-5>", self._gallery_wheel, add="+")
        self.root.after(80, self._poll_preview_results)

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=8)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(2, weight=1)

        folder_bar = ttk.Frame(outer)
        folder_bar.grid(row=0, column=0, sticky="ew")
        folder_bar.columnconfigure(1, weight=1)
        ttk.Label(folder_bar, text="Computer folder:").grid(row=0, column=0, sticky="w")
        self.folder_entry = ttk.Entry(folder_bar, textvariable=self.folder_var)
        self.folder_entry.grid(row=0, column=1, sticky="ew", padx=7)
        self.folder_entry.bind("<Return>", self._folder_entry_changed)
        ttk.Button(folder_bar, text="Browse…", command=self._browse_folder).grid(row=0, column=2)
        ttk.Button(folder_bar, text="Open MBM…", command=self._open_mbm_dialog).grid(row=0, column=3, padx=(6, 0))

        actions = ttk.Frame(outer)
        actions.grid(row=1, column=0, sticky="ew", pady=(7, 8))
        self.export_selected_button = ttk.Button(actions, text="Export selected as MBM…", command=self._export_selected, state="disabled")
        self.export_selected_button.pack(side="left")
        self.export_folder_one_button = ttk.Button(actions, text="Export folder as one MBM…", command=self._export_folder_one, state="disabled")
        self.export_folder_one_button.pack(side="left", padx=(6, 0))
        self.export_folder_separate_button = ttk.Button(actions, text="Export folder to MBMs…", command=self._export_folder_separate, state="disabled")
        self.export_folder_separate_button.pack(side="left", padx=(6, 0))
        self.folder_count_var = tk.StringVar(value="")
        ttk.Label(actions, textvariable=self.folder_count_var).pack(side="right")

        self.body = tk.PanedWindow(
            outer, orient=tk.HORIZONTAL, showhandle=True, handlesize=12,
            handlepad=4, sashwidth=7, sashrelief="raised", borderwidth=0,
        )
        self.body.grid(row=2, column=0, sticky="nsew")
        folder_panel = ttk.Frame(self.body, padding=(0, 0, 6, 0), width=205)
        file_panel = ttk.Frame(self.body, padding=(5, 0, 6, 0), width=300)
        preview_panel = ttk.Frame(self.body, padding=(7, 0, 0, 0), width=700)
        self.body.add(folder_panel, minsize=160, stretch="always")
        self.body.add(file_panel, minsize=220, stretch="always")
        self.body.add(preview_panel, minsize=380, stretch="always")

        ttk.Label(folder_panel, text="Folders").pack(anchor="w", pady=(0, 4))
        tree_box = ttk.Frame(folder_panel)
        tree_box.pack(fill="both", expand=True)
        self.folder_tree = ttk.Treeview(tree_box, show="tree", selectmode="browse")
        tree_scroll = ttk.Scrollbar(tree_box, orient="vertical", command=self.folder_tree.yview)
        self.folder_tree.configure(yscrollcommand=tree_scroll.set)
        self.folder_tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="right", fill="y")
        self.folder_tree.bind("<<TreeviewOpen>>", self._expand_folder_node)
        self.folder_tree.bind("<<TreeviewSelect>>", self._folder_selected)

        ttk.Label(file_panel, text="Images and MBM files").pack(anchor="w", pady=(0, 4))
        file_box = ttk.Frame(file_panel)
        file_box.pack(fill="both", expand=True)
        self.file_list = ttk.Treeview(
            file_box, columns=("type", "size"), show="tree headings", selectmode="browse")
        self.file_list.heading("#0", text="Name", anchor="w")
        self.file_list.heading("type", text="Type", anchor="center")
        self.file_list.heading("size", text="Size", anchor="e")
        self.file_list.column("#0", width=185, minwidth=110, stretch=True)
        self.file_list.column("type", width=65, minwidth=55, stretch=False, anchor="center")
        self.file_list.column("size", width=78, minwidth=65, stretch=False, anchor="e")
        file_scroll = ttk.Scrollbar(file_box, orient="vertical", command=self.file_list.yview)
        self.file_list.configure(yscrollcommand=file_scroll.set)
        self.file_list.pack(side="left", fill="both", expand=True)
        file_scroll.pack(side="right", fill="y")
        self.file_list.bind("<<TreeviewSelect>>", self._file_selected)
        self.file_empty_label = ttk.Label(file_box, text="No supported images in this folder.\nSelect another folder.", justify="center", anchor="center")

        preview_panel.columnconfigure(0, weight=1)
        preview_panel.rowconfigure(2, weight=1)
        controls = ttk.LabelFrame(preview_panel, text="Psion conversion", padding=(8, 6))
        controls.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        controls.columnconfigure(1, weight=1)
        self.controls = controls
        ttk.Label(controls, text="Format:").grid(row=0, column=0, sticky="w")
        self.format_combo = ttk.Combobox(
            controls, textvariable=self.format_var, values=list(FORMAT_LABELS), state="readonly", width=24)
        self.format_combo.grid(row=0, column=1, sticky="w", padx=(7, 16))
        self.format_combo.bind("<<ComboboxSelected>>", self._settings_changed)
        self.dither_title = ttk.Label(controls, text="Dither level:")
        self.dither_title.grid(row=0, column=2, sticky="e")
        self.dither_scale = ttk.Scale(
            controls, from_=0, to=100, orient="horizontal", command=self._dither_changed)
        self.dither_scale.set(100)
        self.dither_scale.grid(row=0, column=3, sticky="ew", padx=(7, 5))
        controls.columnconfigure(3, weight=1)
        self.dither_value_label = ttk.Label(controls, textvariable=self.dither_label_var, width=5, anchor="e")
        self.dither_value_label.grid(row=0, column=4)
        controls.bind("<Configure>", self._layout_conversion_controls)
        self.adjustments_toggle_button = ttk.Button(
            controls, text="Image adjustments ▸", command=self._toggle_adjustments)
        self.adjustments_toggle_button.grid(row=0, column=5, sticky="e", padx=(8, 0))

        self.adjustments_frame = ttk.Frame(controls, padding=(2, 5, 2, 2))
        self.adjustments_frame.grid(row=2, column=0, columnspan=6, sticky="ew")
        self.adjustments_frame.grid_remove()

        self._adjustment_items = []

        def add_adjustment(row, group, label, enabled, value, minimum, maximum, increment=1, fmt=None):
            col = group * 3
            check = ttk.Checkbutton(self.adjustments_frame, variable=enabled,
                                    command=self._transform_settings_changed)
            text = ttk.Label(self.adjustments_frame, text=label)
            kwargs = {"from_": minimum, "to": maximum, "increment": increment,
                      "textvariable": value, "width": 6,
                      "command": self._transform_settings_changed}
            if fmt:
                kwargs["format"] = fmt
            spin = ttk.Spinbox(self.adjustments_frame, **kwargs)
            check.grid(row=row, column=col, sticky="w", pady=2)
            text.grid(row=row, column=col + 1, sticky="w", padx=(2, 5), pady=2)
            spin.grid(row=row, column=col + 2, sticky="w", padx=(0, 12), pady=2)
            self._adjustment_items.append((check, text, spin, row, group))
            return check, spin

        self.resize_check = ttk.Checkbutton(self.adjustments_frame, variable=self.resize_enabled_var,
                                            command=self._transform_settings_changed)
        self.resize_check.grid(row=0, column=0, sticky="w")
        ttk.Label(self.adjustments_frame, text="Resize").grid(row=0, column=1, sticky="w", padx=(2, 5))
        self.resize_interpolation_combo = ttk.Combobox(
            self.adjustments_frame, textvariable=self.resize_interpolation_var,
            values=("Bilinear", "Nearest"), state="readonly", width=9)
        self.resize_interpolation_combo.grid(row=0, column=2, sticky="w", padx=(0, 12))
        self.resize_interpolation_combo.bind("<<ComboboxSelected>>", self._transform_settings_changed)
        self.resize_units_combo = ttk.Combobox(
            self.adjustments_frame, textvariable=self.resize_mode_var,
            values=("Pixels", "Percent"), state="readonly", width=9)
        self.resize_units_combo.grid(row=1, column=2, sticky="w", padx=(0, 12))
        self.resize_units_combo.bind("<<ComboboxSelected>>", self._resize_units_changed)
        self.resize_width_check, self.resize_width_spin = add_adjustment(
            0, 1, "Width", self.resize_width_enabled_var, self.resize_width_var, 1, 65535)
        self.resize_height_check, self.resize_height_spin = add_adjustment(
            1, 1, "Height", self.resize_height_enabled_var, self.resize_height_var, 1, 65535)
        self.gamma_check, self.gamma_spin = add_adjustment(
            2, 0, "Gamma", self.gamma_enabled_var, self.gamma_var, 0.1, 3.0, 0.1, "%.1f")
        self.brightness_check, self.brightness_spin = add_adjustment(
            2, 1, "Brightness %", self.brightness_enabled_var, self.brightness_var, 0, 200, 5)
        self.contrast_check, self.contrast_spin = add_adjustment(
            2, 2, "Contrast %", self.contrast_enabled_var, self.contrast_var, 0, 200, 5)
        self.sharpen_check, self.sharpen_spin = add_adjustment(
            3, 0, "Sharpen %", self.sharpen_enabled_var, self.sharpen_var, 0, 100, 5)
        self.soften_check, self.soften_spin = add_adjustment(
            3, 1, "Soften %", self.soften_enabled_var, self.soften_var, 0, 100, 5)
        ttk.Button(self.adjustments_frame, text="Reset", command=self._reset_transformations).grid(
            row=4, column=1, sticky="w", pady=(4, 0))

        for variable in (self.resize_width_var, self.resize_height_var,
                         self.resize_width_percent_var, self.resize_height_percent_var, self.gamma_var,
                         self.brightness_var, self.contrast_var, self.sharpen_var, self.soften_var):
            variable.trace_add("write", self._transform_text_changed)

        self.preview_meta_var = tk.StringVar(value="Select an image or MBM file to preview.")
        preview_info = ttk.Frame(preview_panel)
        preview_info.grid(row=1, column=0, sticky="ew", pady=(0, 5))
        preview_info.columnconfigure(0, weight=1)
        ttk.Label(preview_info, textvariable=self.preview_meta_var, anchor="w").grid(
            row=0, column=0, sticky="ew")
        self.adjusted_preview_check = ttk.Checkbutton(
            preview_info, text="Adjusted source", variable=self.adjusted_preview_var,
            command=self._toggle_adjusted_preview, state="disabled")
        self.adjusted_preview_check.grid(row=0, column=1, sticky="e", padx=(8, 0))
        ttk.Label(preview_info, text="Zoom:").grid(row=0, column=2, padx=(8, 3))
        zoom_combo = ttk.Combobox(preview_info, textvariable=self.zoom_var,
                                  values=("Fit", "100%", "200%"), state="readonly", width=6)
        zoom_combo.grid(row=0, column=3, sticky="e")
        zoom_combo.bind("<<ComboboxSelected>>", self._draw_preview)
        self.preview_canvas = tk.Canvas(
            preview_panel, background="#e8ebef", highlightthickness=1, highlightbackground="#c5cbd3")
        self.preview_canvas.grid(row=2, column=0, sticky="nsew")
        self.preview_canvas.bind("<Configure>", self._draw_preview)

        self.gallery_panel = ttk.Frame(preview_panel)
        self.gallery_panel.grid(row=2, column=0, sticky="nsew")
        self.gallery_panel.grid_remove()
        self.gallery_panel.rowconfigure(0, weight=1)
        self.gallery_panel.columnconfigure(0, weight=1)
        self.gallery_canvas = tk.Canvas(
            self.gallery_panel, background="#e8ebef", highlightthickness=1, highlightbackground="#c5cbd3")
        self.gallery_canvas.grid(row=0, column=0, sticky="nsew")
        self.gallery_scrollbar = ttk.Scrollbar(
            self.gallery_panel, orient="vertical", command=self.gallery_canvas.yview)
        self.gallery_scrollbar.grid(row=0, column=1, sticky="ns")
        self.gallery_scrollbar.grid_remove()
        self.gallery_canvas.configure(yscrollcommand=self.gallery_scrollbar.set)
        self.gallery_inner = ttk.Frame(self.gallery_canvas, padding=4)
        self._gallery_window = self.gallery_canvas.create_window(
            (0, 0), window=self.gallery_inner, anchor="nw")
        self.gallery_canvas.bind("<Configure>", self._gallery_canvas_resized)
        self.gallery_inner.bind("<Configure>", self._gallery_content_changed)

        pager = ttk.Frame(preview_panel)
        pager.grid(row=3, column=0, pady=(7, 0))
        self.prev_button = ttk.Button(pager, text="◀ Previous", command=self._previous_page, state="disabled")
        self.prev_button.grid(row=0, column=0, sticky="w")
        ttk.Label(pager, textvariable=self.page_var, anchor="center").grid(row=0, column=1, padx=(8, 0))
        self.show_all_button = ttk.Button(
            pager, text="Show all", command=self._toggle_all_view, state="disabled")
        self.show_all_button.grid(row=0, column=2, padx=8)
        self.next_button = ttk.Button(pager, text="Next ▶", command=self._next_page, state="disabled")
        self.next_button.grid(row=0, column=3, sticky="e")

        ttk.Separator(outer).grid(row=3, column=0, sticky="ew", pady=(7, 4))
        ttk.Label(outer, textvariable=self.status_var, anchor="w").grid(row=4, column=0, sticky="ew")

    def _set_root_folder(self, folder: Path) -> None:
        folder = folder.expanduser().resolve()
        if not folder.is_dir():
            messagebox.showerror("Folder not found", f"This folder does not exist:\n{folder}", parent=self.root)
            return
        self.current_folder = folder
        _save_last_folder(folder)
        self.folder_var.set(str(folder))
        for item in self.folder_tree.get_children():
            self.folder_tree.delete(item)
        iid = str(folder)
        self.folder_tree.insert("", "end", iid=iid, text=folder.name or str(folder), values=(str(folder),))
        self._add_tree_placeholder(iid)
        self._load_folder_files(folder)
        self.folder_tree.selection_set(iid)
        self.folder_tree.focus(iid)

    def _add_tree_placeholder(self, iid: str) -> None:
        if iid in self._loaded_tree_dirs:
            return
        try:
            has_dirs = any(child.is_dir() and not child.is_symlink() for child in Path(iid).iterdir())
        except OSError:
            has_dirs = False
        if has_dirs:
            self.folder_tree.insert(iid, "end", text="…", values=("placeholder",))

    def _expand_folder_node(self, _event=None) -> None:
        iid = self.folder_tree.focus()
        if not iid or iid in self._loaded_tree_dirs:
            return
        children = self.folder_tree.get_children(iid)
        if not children or self.folder_tree.item(children[0], "values") != ("placeholder",):
            self._loaded_tree_dirs.add(iid)
            return
        self.folder_tree.delete(*children)
        self._loaded_tree_dirs.add(iid)
        try:
            dirs = sorted((child for child in Path(iid).iterdir()
                           if child.is_dir() and not child.is_symlink()), key=lambda p: p.name.casefold())
        except OSError:
            dirs = []
        for child in dirs:
            child_iid = str(child.resolve())
            self.folder_tree.insert(iid, "end", iid=child_iid, text=child.name, values=(child_iid,))
            self._add_tree_placeholder(child_iid)

    def _browse_folder(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.current_folder, parent=self.root)
        if chosen:
            self._loaded_tree_dirs.clear()
            self._set_root_folder(Path(chosen))

    def _folder_entry_changed(self, _event=None) -> None:
        self._loaded_tree_dirs.clear()
        self._set_root_folder(Path(self.folder_var.get()))

    def _open_mbm_dialog(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.root, filetypes=[("Psion MBM", "*.mbm *.mbr"), ("All files", "*")],
            initialdir=self.current_folder)
        if path:
            self._select_path(Path(path))

    def _open_image_shortcut(self, _event=None):
        path = filedialog.askopenfilename(
            parent=self.root, initialdir=self.current_folder,
            filetypes=[("Images and MBM", "*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff *.webp *.ppm *.pgm *.pbm *.pnm *.ico *.mbm *.mbr"),
                       ("All files", "*")])
        if path:
            self._select_path(Path(path))
        return "break"

    def _page_key(self, event):
        focus = self.root.focus_get()
        if self._show_all or (focus is not None and focus.winfo_class() in
                              {"Entry", "TEntry", "TSpinbox", "TCombobox", "Text", "Treeview"}):
            return
        if event.keysym == "Left":
            self._previous_page()
        else:
            self._next_page()
        return "break"

    def _adjusted_preview_shortcut(self, _event=None):
        if str(self.adjusted_preview_check.cget("state")) != "disabled" and not self._show_all:
            self.adjusted_preview_var.set(not self.adjusted_preview_var.get())
            self._toggle_adjusted_preview()
        return "break"

    def _gallery_wheel(self, event):
        if not self._show_all:
            return
        widget = self.root.winfo_containing(event.x_root, event.y_root)
        while widget is not None and widget != self.gallery_panel:
            widget = widget.master
        if widget is None:
            return
        if event.num == 4:
            units = -3
        elif event.num == 5:
            units = 3
        elif sys.platform == "darwin":
            units = -event.delta
        else:
            units = -int(event.delta / 120) * 3
        if units:
            self.gallery_canvas.yview_scroll(units, "units")
        return "break"

    def _load_folder_files(self, folder: Path) -> None:
        for item in self.file_list.get_children():
            self.file_list.delete(item)
        self._file_paths.clear()
        files = []
        try:
            files = sorted(
                (path for path in folder.iterdir() if path.is_file() and
                 (path.suffix.casefold() in IMAGE_EXTENSIONS or path.suffix.casefold() in {".mbm", ".mbr"})),
                key=lambda path: path.name.casefold())
        except OSError as exc:
            self.status_var.set(f"Could not read folder: {exc}")
        for index, path in enumerate(files):
            iid = str(index)
            suffix = path.suffix.casefold().lstrip(".").upper()
            try:
                size = self._format_size(path.stat().st_size)
            except OSError:
                size = "—"
            self.file_list.insert("", "end", iid=iid, text=path.name, values=(suffix, size))
            self._file_paths[iid] = path
        self.folder_count_var.set(f"{len(files)} supported file(s) in this folder")
        if files:
            self.file_empty_label.place_forget()
        else:
            self.file_empty_label.place(relx=0.5, rely=0.35, anchor="center")
        for button in (self.export_folder_one_button, self.export_folder_separate_button):
            button.configure(state="normal" if files else "disabled")
        self.status_var.set(f"Browsing {folder}")

    @staticmethod
    def _format_size(size: int) -> str:
        if size < 1024:
            return f"{size} B"
        if size < 1024 * 1024:
            return f"{size / 1024:.1f} KB"
        return f"{size / (1024 * 1024):.1f} MB"

    def _folder_selected(self, _event=None) -> None:
        selection = self.folder_tree.selection()
        if not selection:
            return
        item = selection[0]
        if self.folder_tree.item(item, "values") == ("placeholder",):
            return
        folder = Path(item)
        self.current_folder = folder
        _save_last_folder(folder)
        self.folder_var.set(str(folder))
        self._load_folder_files(folder)

    def _file_selected(self, _event=None) -> None:
        selection = self.file_list.selection()
        if not selection:
            return
        path = self._file_paths.get(selection[0])
        if path:
            self._select_path(path)

    def _select_path(self, path: Path) -> None:
        self._preview_token += 1
        if self._preview_after:
            self.root.after_cancel(self._preview_after)
            self._preview_after = None
        self.selected_path = path
        self.page_index = 0
        self._format_user_selected = False
        self._show_all = False
        self.adjusted_preview_var.set(False)
        self.transformed_preview_image = None
        self._sync_transform_controls()
        self.gallery_panel.grid_remove()
        self.preview_canvas.grid()
        self.show_all_button.configure(text="Show all")
        self._clear_gallery()
        try:
            if path.suffix.casefold() in {".mbm", ".mbr"}:
                pages = decode_mbm(path.read_bytes())
                self.source_pages = [image.convert("RGB") for image, _meta in pages]
                self._source_metadata = [meta for _image, meta in pages]
                self._source_is_mbm = True
                self._set_source_default_mode()
                self.status_var.set(f"Opened {path.name}: {len(self.source_pages)} bitmap page(s)")
            else:
                with Image.open(path) as opened:
                    page = opened.convert("RGBA")
                    base = Image.new("RGBA", page.size, "white")
                    self.source_pages = [Image.alpha_composite(base, page).convert("RGB")]
                self._source_metadata = []
                self._source_is_mbm = False
                self.status_var.set(f"Loaded {path.name}")
        except (OSError, MbmError, ValueError) as exc:
            self.source_pages = []
            self._source_metadata = []
            self.preview_image = None
            self.preview_meta_var.set("Could not open this file")
            self._draw_preview()
            self._update_pager()
            self.export_selected_button.configure(state="disabled")
            messagebox.showerror("Cannot open image", f"{path.name}:\n{exc}", parent=self.root)
            return
        self.export_selected_button.configure(state="normal" if self.source_pages else "disabled")
        self._update_pager()
        self._schedule_preview()

    def _mode(self) -> str:
        return FORMAT_LABELS[self.format_var.get()]

    def _update_adjustments_label(self) -> None:
        count = sum(variable.get() for variable in (
            self.resize_enabled_var, self.gamma_enabled_var, self.brightness_enabled_var,
            self.contrast_enabled_var, self.sharpen_enabled_var, self.soften_enabled_var,
        ))
        suffix = f" · {count}" if count else ""
        arrow = "▾" if self._adjustments_expanded else "▸"
        self.adjustments_toggle_button.configure(text=f"Image adjustments{suffix} {arrow}")

    def _layout_conversion_controls(self, event) -> None:
        narrow = event.width < 700
        if getattr(self, "_conversion_narrow", None) == narrow:
            return
        self._conversion_narrow = narrow
        if narrow:
            self.dither_title.grid_configure(row=1, column=0, sticky="w")
            self.dither_scale.grid_configure(row=1, column=1, sticky="ew", padx=(7, 5))
            self.dither_value_label.grid_configure(row=1, column=2, sticky="w")
            self.adjustments_toggle_button.grid_configure(row=1, column=3, columnspan=3, sticky="w")
        else:
            self.dither_title.grid_configure(row=0, column=2, sticky="e")
            self.dither_scale.grid_configure(row=0, column=3, sticky="ew", padx=(7, 5))
            self.dither_value_label.grid_configure(row=0, column=4, sticky="e")
            self.adjustments_toggle_button.grid_configure(row=0, column=5, columnspan=1, sticky="e")

    def _toggle_adjustments(self) -> None:
        self._adjustments_expanded = not self._adjustments_expanded
        if self._adjustments_expanded:
            self.adjustments_frame.grid()
            self._update_adjustments_label()
        else:
            self.adjustments_frame.grid_remove()
            self._update_adjustments_label()

    def _parse_transform_number(self, variable: tk.StringVar, label: str, cast):
        try:
            return cast(variable.get())
        except (TypeError, ValueError) as exc:
            raise MbmError(f"enter a valid {label}") from exc

    def _transform_options(self) -> TransformOptions:
        resize = self.resize_enabled_var.get()
        width_on = self.resize_width_enabled_var.get()
        height_on = self.resize_height_enabled_var.get()
        percent = self.resize_mode_var.get() == "Percent"
        width, height, width_percent, height_percent = 320, 240, 100, 100
        if resize and width_on:
            if percent:
                width_percent = self._parse_transform_number(self.resize_width_percent_var, "width percentage", int)
            else:
                width = self._parse_transform_number(self.resize_width_var, "resize width", int)
        if resize and height_on:
            if percent:
                height_percent = self._parse_transform_number(self.resize_height_percent_var, "height percentage", int)
            else:
                height = self._parse_transform_number(self.resize_height_var, "resize height", int)
        resize_mode = "selected_percent" if percent else "selected"

        gamma = self._parse_transform_number(self.gamma_var, "gamma value", float) \
            if self.gamma_enabled_var.get() else 1.0
        brightness = self._parse_transform_number(self.brightness_var, "brightness", int) \
            if self.brightness_enabled_var.get() else 100
        contrast = self._parse_transform_number(self.contrast_var, "contrast", int) \
            if self.contrast_enabled_var.get() else 100
        sharpen = self._parse_transform_number(self.sharpen_var, "sharpen amount", int) \
            if self.sharpen_enabled_var.get() else 0
        soften = self._parse_transform_number(self.soften_var, "soften amount", int) \
            if self.soften_enabled_var.get() else 0
        return TransformOptions(
            resize=resize, resize_mode=resize_mode, width=width, height=height,
            width_percent=width_percent, height_percent=height_percent,
            resize_width=width_on, resize_height=height_on,
            interpolation=self.resize_interpolation_var.get().casefold(),
            gamma_enabled=self.gamma_enabled_var.get(), gamma=gamma,
            brightness_enabled=self.brightness_enabled_var.get(), brightness=brightness,
            contrast_enabled=self.contrast_enabled_var.get(), contrast=contrast,
            sharpen_enabled=self.sharpen_enabled_var.get(), sharpen=sharpen,
            soften_enabled=self.soften_enabled_var.get(), soften=soften,
        )

    def _resize_units_changed(self, _event=None) -> None:
        percent = self.resize_mode_var.get() == "Percent"
        self.resize_width_spin.configure(textvariable=self.resize_width_percent_var if percent else self.resize_width_var,
                                         to=1000 if percent else 65535)
        self.resize_height_spin.configure(textvariable=self.resize_height_percent_var if percent else self.resize_height_var,
                                          to=1000 if percent else 65535)
        self._transform_settings_changed()

    def _transform_settings_changed(self, _event=None) -> None:
        self._sync_transform_controls()
        self._schedule_preview()

    def _transform_text_changed(self, *_args) -> None:
        self._transform_settings_changed()

    def _sync_transform_controls(self) -> None:
        resize = self.resize_enabled_var.get()
        self.resize_units_combo.configure(state="readonly" if resize else "disabled")
        self.resize_interpolation_combo.configure(state="readonly" if resize else "disabled")
        self.resize_width_check.configure(state="normal" if resize else "disabled")
        self.resize_height_check.configure(state="normal" if resize else "disabled")
        self.resize_width_spin.configure(state="normal" if resize and self.resize_width_enabled_var.get() else "disabled")
        self.resize_height_spin.configure(state="normal" if resize and self.resize_height_enabled_var.get() else "disabled")
        for enabled, spinbox in (
            (self.gamma_enabled_var.get(), self.gamma_spin),
            (self.brightness_enabled_var.get(), self.brightness_spin),
            (self.contrast_enabled_var.get(), self.contrast_spin),
            (self.sharpen_enabled_var.get(), self.sharpen_spin),
            (self.soften_enabled_var.get(), self.soften_spin),
        ):
            spinbox.configure(state="normal" if enabled else "disabled")
        self._update_adjustments_label()
        active = any((resize, self.gamma_enabled_var.get(), self.brightness_enabled_var.get(),
                      self.contrast_enabled_var.get(), self.sharpen_enabled_var.get(),
                      self.soften_enabled_var.get()))
        if not active:
            self.adjusted_preview_var.set(False)
        ready = active and bool(self.source_pages) and self.transformed_preview_image is not None
        self.adjusted_preview_check.configure(state="normal" if ready else "disabled")

    def _reset_transformations(self) -> None:
        self.resize_enabled_var.set(False)
        self.resize_mode_var.set("Pixels")
        self.resize_width_enabled_var.set(True)
        self.resize_height_enabled_var.set(True)
        self.resize_width_var.set("320")
        self.resize_height_var.set("240")
        self.resize_width_percent_var.set("100")
        self.resize_height_percent_var.set("100")
        self._resize_units_changed()
        self.resize_interpolation_var.set("Bilinear")
        self.gamma_enabled_var.set(False)
        self.gamma_var.set("1.0")
        self.brightness_enabled_var.set(False)
        self.brightness_var.set("100")
        self.contrast_enabled_var.set(False)
        self.contrast_var.set("100")
        self.sharpen_enabled_var.set(False)
        self.sharpen_var.set("0")
        self.soften_enabled_var.set(False)
        self.soften_var.set("0")
        self.adjusted_preview_var.set(False)
        self._sync_transform_controls()
        self._schedule_preview()

    def _toggle_adjusted_preview(self) -> None:
        self._refresh_preview_caption()
        self._draw_preview()

    def _settings_changed(self, _event=None) -> None:
        self._format_user_selected = True
        self._sync_dither_state()
        self._schedule_preview()

    def _set_source_default_mode(self) -> None:
        if not self._source_is_mbm or self.page_index >= len(self._source_metadata):
            return
        metadata = self._source_metadata[self.page_index]
        mode = SOURCE_MODE_BY_DEPTH.get((metadata["bits"], metadata["color"]))
        label = FORMAT_LABEL_BY_MODE.get(mode)
        if label:
            self.format_var.set(label)
            self._sync_dither_state()

    def _sync_dither_state(self) -> None:
        is_full_color = self._mode() == "color24"
        self.dither_scale.configure(state="disabled" if is_full_color else "normal")
        self.dither_label_var.set("N/A" if is_full_color else f"{self.dither_var.get()}%")

    def _dither_changed(self, value: str) -> None:
        level = int(float(value))
        self.dither_var.set(level)
        if self._mode() != "color24":
            self.dither_label_var.set(f"{level}%")
        self._schedule_preview()

    def _schedule_preview(self) -> None:
        self._preview_token += 1
        if not self.source_pages or self.page_index >= len(self.source_pages):
            return
        if self._preview_after:
            self.root.after_cancel(self._preview_after)
        self.transformed_preview_image = None
        self._sync_transform_controls()
        self.preview_meta_var.set("Converting preview…")
        self._preview_after = self.root.after(180, self._start_preview)

    def _start_preview(self) -> None:
        self._preview_after = None
        self._preview_token += 1
        token = self._preview_token
        source = self.source_pages[self.page_index].copy()
        mode = self._mode()
        dither = self.dither_var.get()
        try:
            transforms = self._transform_options()
        except MbmError as exc:
            self.preview_meta_var.set(f"Cannot prepare preview: {exc}")
            self.status_var.set("Check the image adjustment values.")
            return
        page_index = self.page_index
        page_count = len(self.source_pages)

        def worker() -> None:
            try:
                adjusted = transform_image(source, transforms)
                mbm = encode_mbm_images([adjusted], mode, dither)
                converted, metadata = decode_mbm(mbm)[0]
                self._results.put((token, converted, adjusted, metadata, page_index, page_count, None))
            except Exception as exc:  # surfaced in the UI thread
                self._results.put((token, None, None, None, page_index, page_count, exc))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_preview_results(self) -> None:
        try:
            while True:
                token, image, adjusted, metadata, page_index, page_count, error = self._results.get_nowait()
                if token != self._preview_token:
                    continue
                if error:
                    self.preview_meta_var.set(f"Conversion failed: {error}")
                    self.status_var.set("Could not convert this image preview.")
                    continue
                self.preview_image = image
                self.transformed_preview_image = adjusted
                source_width, source_height = self.source_pages[page_index].size
                self._converted_preview_caption = (
                    f"{source_width} × {source_height} → {metadata['width']} × {metadata['height']} px  ·  {metadata['bits']} bpp  ·  "
                    f"{'color' if metadata['color'] else 'grayscale'}  ·  page {page_index + 1} of {page_count}")
                self._sync_transform_controls()
                self._refresh_preview_caption()
                self.status_var.set(f"Preview ready · {self.format_var.get()} · {self.dither_var.get()}% dithering")
                self._draw_preview()
        except queue.Empty:
            pass
        self.root.after(80, self._poll_preview_results)

    def _draw_preview(self, _event=None) -> None:
        self.preview_canvas.delete("all")
        shown_image = (
            self.transformed_preview_image
            if self.adjusted_preview_var.get() and self.transformed_preview_image is not None
            else self.preview_image
        )
        if shown_image is None:
            self.preview_canvas.create_text(
                max(1, self.preview_canvas.winfo_width() // 2),
                max(1, self.preview_canvas.winfo_height() // 2),
                text="Select an image to see the converted result", fill="#59636f", font=("TkDefaultFont", 14))
            return
        width = max(1, self.preview_canvas.winfo_width() - 32)
        height = max(1, self.preview_canvas.winfo_height() - 32)
        if self.zoom_var.get() == "Fit":
            scale = min(width / shown_image.width, height / shown_image.height)
        else:
            scale = 2 if self.zoom_var.get() == "200%" else 1
        size = (max(1, round(shown_image.width * scale)), max(1, round(shown_image.height * scale)))
        shown = shown_image.resize(size, Image.Resampling.NEAREST)
        self.preview_photo = ImageTk.PhotoImage(shown)
        self.preview_canvas.create_image(
            self.preview_canvas.winfo_width() // 2,
            self.preview_canvas.winfo_height() // 2,
            image=self.preview_photo, anchor="center")

    def _refresh_preview_caption(self) -> None:
        if self.adjusted_preview_var.get() and self.transformed_preview_image is not None:
            width, height = self.transformed_preview_image.size
            page_count = len(self.source_pages)
            self.preview_meta_var.set(
                f"Adjusted source before dithering · {width} × {height} px · "
                f"page {self.page_index + 1} of {page_count}")
        else:
            caption = getattr(self, "_converted_preview_caption", "")
            self.preview_meta_var.set(caption or "Select an image or MBM file to preview.")

    def _update_pager(self) -> None:
        count = len(self.source_pages)
        self.page_var.set(f"{self.page_index + 1 if count else 0} / {count}")
        can_page = count > 1 and not self._show_all
        self.prev_button.configure(state="normal" if can_page and self.page_index > 0 else "disabled")
        self.next_button.configure(
            state="normal" if can_page and self.page_index + 1 < count else "disabled")
        self.show_all_button.configure(state="normal" if count > 1 else "disabled")
        if count and self.selected_path:
            self.preview_meta_var.set(f"Source: {self.selected_path.name} · {count} page(s)")

    def _toggle_all_view(self) -> None:
        if len(self.source_pages) < 2:
            return
        self._show_all = not self._show_all
        if self._show_all:
            self.preview_canvas.grid_remove()
            self.gallery_panel.grid()
            self.show_all_button.configure(text="Show page")
            self._populate_gallery()
        else:
            self.gallery_panel.grid_remove()
            self.preview_canvas.grid()
            self.show_all_button.configure(text="Show all")
            self._clear_gallery()
        self._update_pager()

    def _clear_gallery(self) -> None:
        for child in self.gallery_inner.winfo_children():
            child.destroy()
        self._gallery_photos.clear()
        self._gallery_columns = 0
        self.gallery_canvas.configure(scrollregion=(0, 0, 0, 0))
        self.gallery_scrollbar.grid_remove()

    def _gallery_canvas_resized(self, event) -> None:
        self.gallery_canvas.itemconfigure(self._gallery_window, width=event.width)
        columns = max(1, (event.width - 24) // 136)
        if columns != self._gallery_columns and self._show_all:
            self._populate_gallery(columns)
        self._update_gallery_scrollbar()

    def _gallery_content_changed(self, _event=None) -> None:
        self.gallery_canvas.configure(scrollregion=self.gallery_canvas.bbox("all"))
        self.root.after_idle(self._update_gallery_scrollbar)

    def _update_gallery_scrollbar(self) -> None:
        bounds = self.gallery_canvas.bbox("all")
        if not self._show_all or not bounds:
            self.gallery_scrollbar.grid_remove()
            return
        content_height = bounds[3] - bounds[1]
        view_height = self.gallery_canvas.winfo_height()
        if content_height > view_height + 2:
            self.gallery_scrollbar.grid(row=0, column=1, sticky="ns")
        else:
            self.gallery_scrollbar.grid_remove()
            self.gallery_canvas.yview_moveto(0)

    def _populate_gallery(self, columns: int | None = None) -> None:
        if columns is None:
            columns = max(1, (self.gallery_canvas.winfo_width() - 24) // 136)
        for column in range(self._gallery_columns):
            self.gallery_inner.columnconfigure(column, weight=0)
        self._gallery_columns = columns
        for child in self.gallery_inner.winfo_children():
            child.destroy()
        self._gallery_photos.clear()
        for column in range(columns):
            self.gallery_inner.columnconfigure(column, weight=1)
        for index, source in enumerate(self.source_pages):
            card = ttk.Frame(self.gallery_inner, relief="solid", borderwidth=1, padding=4)
            card.grid(row=index // columns, column=index % columns, padx=4, pady=4, sticky="n")
            thumbnail = source.copy()
            thumbnail.thumbnail((104, 104), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(thumbnail, master=self.root)
            self._gallery_photos.append(photo)
            ttk.Button(
                card, image=photo, command=lambda page=index: self._show_gallery_page(page)
            ).pack()
            metadata = self._source_metadata[index] if index < len(self._source_metadata) else {}
            dimensions = f"{metadata['width']}×{metadata['height']}" if metadata else ""
            ttk.Label(card, text=f"{index + 1}  {dimensions}").pack(pady=(3, 0))
        self.gallery_canvas.yview_moveto(0)
        self._gallery_content_changed()

    def _show_gallery_page(self, page_index: int) -> None:
        self.page_index = page_index
        self._show_all = False
        self.gallery_panel.grid_remove()
        self.preview_canvas.grid()
        self.show_all_button.configure(text="Show all")
        self._clear_gallery()
        if not self._format_user_selected:
            self._set_source_default_mode()
        self._update_pager()
        self._schedule_preview()

    def _previous_page(self) -> None:
        if self.page_index > 0:
            self.page_index -= 1
            if not self._format_user_selected:
                self._set_source_default_mode()
            self._update_pager()
            self._schedule_preview()

    def _next_page(self) -> None:
        if self.page_index + 1 < len(self.source_pages):
            self.page_index += 1
            if not self._format_user_selected:
                self._set_source_default_mode()
            self._update_pager()
            self._schedule_preview()

    def _current_mode(self) -> str:
        return self._mode()

    def _export_selected(self) -> None:
        if not self.selected_path or not self.source_pages:
            messagebox.showinfo("Select an image", "Choose an image or MBM file first.", parent=self.root)
            return
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Export MBM", initialdir=self.current_folder,
            initialfile=f"{self.selected_path.stem}.mbm", defaultextension=".mbm",
            filetypes=[("Psion MBM", "*.mbm")])
        if not path:
            return
        try:
            options = self._transform_options()
            images = [transform_image(image, options) for image in self.source_pages]
            payload = encode_mbm_images(images, self._current_mode(), self.dither_var.get())
            if self.selected_path and Path(path).resolve() == self.selected_path.resolve():
                raise MbmError("choose a different output file to preserve the source")
            Path(path).write_bytes(payload)
            self.status_var.set(f"Exported {len(self.source_pages)} page(s) to {path}")
            messagebox.showinfo("Export complete", f"Saved {len(self.source_pages)} page(s) to:\n{path}", parent=self.root)
        except (OSError, MbmError) as exc:
            messagebox.showerror("Export failed", str(exc), parent=self.root)

    def _folder_sources(self) -> list[Path]:
        try:
            return sorted(
                (path for path in self.current_folder.iterdir()
                 if path.is_file() and (path.suffix.casefold() in IMAGE_EXTENSIONS
                                        or path.suffix.casefold() in {".mbm", ".mbr"})),
                key=lambda path: path.name.casefold())
        except OSError as exc:
            raise MbmError(f"cannot read {self.current_folder}: {exc}") from exc

    @staticmethod
    def _source_images(path: Path) -> list[Image.Image]:
        if path.suffix.casefold() in {".mbm", ".mbr"}:
            return [image.convert("RGB") for image, _meta in decode_mbm(path.read_bytes())]
        with Image.open(path) as opened:
            rgba = opened.convert("RGBA")
            base = Image.new("RGBA", rgba.size, "white")
            return [Image.alpha_composite(base, rgba).convert("RGB")]

    def _export_folder_one(self) -> None:
        try:
            sources = self._folder_sources()
        except MbmError as exc:
            messagebox.showerror("Cannot export folder", str(exc), parent=self.root)
            return
        if not sources:
            messagebox.showinfo("No images", "This folder has no supported images or MBM files.", parent=self.root)
            return
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Export folder as one MBM", initialdir=self.current_folder,
            initialfile=f"{self.current_folder.name or 'Images'}.mbm", defaultextension=".mbm",
            filetypes=[("Psion MBM", "*.mbm")])
        if not path:
            return
        self._run_folder_export(sources, Path(path), one_file=True)

    def _export_folder_separate(self) -> None:
        try:
            sources = self._folder_sources()
        except MbmError as exc:
            messagebox.showerror("Cannot export folder", str(exc), parent=self.root)
            return
        if not sources:
            messagebox.showinfo("No images", "This folder has no supported images or MBM files.", parent=self.root)
            return
        output_dir = filedialog.askdirectory(
            parent=self.root, title="Choose output folder for MBM files", initialdir=self.current_folder)
        if not output_dir:
            return
        self._run_folder_export(sources, Path(output_dir), one_file=False)

    def _run_folder_export(self, sources: list[Path], destination: Path, one_file: bool) -> None:
        mode, dither = self._current_mode(), self.dither_var.get()
        try:
            options = self._transform_options()
            if one_file:
                images = [
                    transform_image(image, options)
                    for source in sources for image in self._source_images(source)
                ]
                payload = encode_mbm_images(images, mode, dither)
                if destination.resolve() in {source.resolve() for source in sources}:
                    raise MbmError("output file would overwrite one of the input images")
                destination.write_bytes(payload)
                self.status_var.set(f"Exported {len(sources)} source file(s) as {len(images)} MBM page(s)")
                messagebox.showinfo("Export complete", f"Saved {len(images)} page(s) to:\n{destination}", parent=self.root)
            else:
                destination.mkdir(parents=True, exist_ok=True)
                outputs = []
                for source in sources:
                    images = [transform_image(image, options) for image in self._source_images(source)]
                    payload = encode_mbm_images(images, mode, dither)
                    suffix = ".converted.mbm" if source.suffix.casefold() in {".mbm", ".mbr"} else ".mbm"
                    target = destination / f"{source.stem}{suffix}"
                    serial = 2
                    while target.exists():
                        target = destination / f"{source.stem}_{serial}{suffix}"
                        serial += 1
                    target.write_bytes(payload)
                    outputs.append(target)
                self.status_var.set(f"Exported {len(outputs)} MBM file(s) to {destination}")
                messagebox.showinfo("Export complete", f"Created {len(outputs)} MBM file(s) in:\n{destination}", parent=self.root)
        except (OSError, MbmError) as exc:
            messagebox.showerror("Export failed", str(exc), parent=self.root)

def main() -> None:
    root = tk.Tk()
    MbmStudio(root)
    root.mainloop()


if __name__ == "__main__":
    main()
