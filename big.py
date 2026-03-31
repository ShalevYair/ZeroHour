#!/usr/bin/env python3
"""
BIG File Editor for C&C Generals / Zero Hour
A modern replacement for FinalBIG (2006)

BIG File Format (BIGF):
  Header:
    - 4 bytes: "BIGF" magic
    - 4 bytes: archive size (little-endian uint32)
    - 4 bytes: file count (big-endian uint32)
    - 4 bytes: data start offset (big-endian uint32)
  Index entries (repeated file_count times):
    - 4 bytes: position in archive (big-endian uint32)
    - 4 bytes: file size (big-endian uint32)
    - N bytes: null-terminated filename string (ASCII)
  File data:
    - Raw file data concatenated sequentially
"""

import struct
import os
import sys
import io
import tempfile
import subprocess
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
from pathlib import Path
import threading
import time

# Optional imports for media preview
try:
    from PIL import Image, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

try:
    import wave
    HAS_WAVE = True
except ImportError:
    HAS_WAVE = False

# ─── BIG File Core Logic ───────────────────────────────────────────────────────

class BIGEntry:
    """Represents a single file entry in a BIG archive."""
    __slots__ = ('name', 'offset', 'size', 'data', 'modified')

    def __init__(self, name: str, offset: int, size: int, data: bytes = None):
        self.name = name
        self.offset = offset
        self.size = size
        self.data = data  # None = read from archive on demand
        self.modified = False

    def __repr__(self):
        return f"BIGEntry({self.name!r}, offset={self.offset}, size={self.size})"


class BIGArchive:
    """Read, modify, and write BIG/BIGF archives."""

    MAGIC_BIGF = b'BIGF'
    MAGIC_BIG4 = b'BIG4'

    def __init__(self):
        self.entries: list[BIGEntry] = []
        self.filepath: str = None
        self.magic: bytes = self.MAGIC_BIGF
        self._file_handle = None

    def open(self, filepath: str):
        """Open and parse a BIG archive."""
        self.close()
        self.filepath = filepath
        self._file_handle = open(filepath, 'rb')
        f = self._file_handle

        # Read header
        header = f.read(16)
        if len(header) < 16:
            raise ValueError("File too small to be a BIG archive")

        magic = header[0:4]
        if magic not in (self.MAGIC_BIGF, self.MAGIC_BIG4):
            raise ValueError(f"Invalid magic: {magic!r} (expected BIGF or BIG4)")
        self.magic = magic

        archive_size = struct.unpack('<I', header[4:8])[0]
        file_count = struct.unpack('>I', header[8:12])[0]
        data_start = struct.unpack('>I', header[12:16])[0]

        # Read index entries
        self.entries = []
        for _ in range(file_count):
            pos_bytes = f.read(4)
            size_bytes = f.read(4)
            if len(pos_bytes) < 4 or len(size_bytes) < 4:
                break

            position = struct.unpack('>I', pos_bytes)[0]
            file_size = struct.unpack('>I', size_bytes)[0]

            # Read null-terminated filename
            name_bytes = bytearray()
            while True:
                b = f.read(1)
                if not b or b == b'\x00':
                    break
                name_bytes.extend(b)

            name = name_bytes.decode('ascii', errors='replace')
            self.entries.append(BIGEntry(name, position, file_size))

        # Sort by name for display
        self.entries.sort(key=lambda e: e.name.lower())

    def read_entry_data(self, entry: BIGEntry) -> bytes:
        """Read file data for a specific entry (lazy loading)."""
        if entry.data is not None:
            return entry.data
        if self._file_handle is None:
            raise RuntimeError("Archive file is not open")
        self._file_handle.seek(entry.offset)
        data = self._file_handle.read(entry.size)
        return data

    def extract_entry(self, entry: BIGEntry, output_dir: str):
        """Extract a single entry to disk."""
        data = self.read_entry_data(entry)
        # Create subdirectories if needed
        out_path = os.path.join(output_dir, entry.name.replace('\\', os.sep))
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, 'wb') as f:
            f.write(data)
        return out_path

    def extract_all(self, output_dir: str, progress_callback=None):
        """Extract all entries to disk."""
        total = len(self.entries)
        for i, entry in enumerate(self.entries):
            self.extract_entry(entry, output_dir)
            if progress_callback:
                progress_callback(i + 1, total, entry.name)

    def add_file(self, internal_path: str, data: bytes):
        """Add or replace a file in the archive."""
        internal_path = internal_path.replace('/', '\\')
        # Check if file already exists
        for entry in self.entries:
            if entry.name.lower() == internal_path.lower():
                entry.data = data
                entry.size = len(data)
                entry.modified = True
                return
        # New file
        new_entry = BIGEntry(internal_path, 0, len(data), data)
        new_entry.modified = True
        self.entries.append(new_entry)
        self.entries.sort(key=lambda e: e.name.lower())

    def add_file_from_disk(self, disk_path: str, internal_path: str):
        """Add a file from disk to the archive."""
        with open(disk_path, 'rb') as f:
            data = f.read()
        self.add_file(internal_path, data)

    def delete_entry(self, entry: BIGEntry):
        """Remove an entry from the archive."""
        self.entries.remove(entry)

    def rename_entry(self, entry: BIGEntry, new_name: str):
        """Rename an entry."""
        entry.name = new_name.replace('/', '\\')
        entry.modified = True
        self.entries.sort(key=lambda e: e.name.lower())

    def save(self, filepath: str = None, progress_callback=None):
        """Save the archive to disk."""
        if filepath is None:
            filepath = self.filepath
        if filepath is None:
            raise ValueError("No filepath specified")

        # Collect all entry data first
        all_data = []
        total = len(self.entries)
        for i, entry in enumerate(self.entries):
            data = self.read_entry_data(entry)
            all_data.append(data)
            if progress_callback:
                progress_callback(i + 1, total, f"Reading: {entry.name}")

        # Build index
        # Calculate header + index size first
        index_size = 16  # header
        for entry in self.entries:
            index_size += 4 + 4 + len(entry.name.encode('ascii')) + 1  # pos + size + name + null

        # Calculate file positions
        current_offset = index_size
        positions = []
        for data in all_data:
            positions.append(current_offset)
            current_offset += len(data)

        archive_size = current_offset
        file_count = len(self.entries)

        # Write to a temp file first, then rename
        temp_path = filepath + '.tmp'
        try:
            with open(temp_path, 'wb') as f:
                # Header
                f.write(self.magic)
                f.write(struct.pack('<I', archive_size))
                f.write(struct.pack('>I', file_count))
                f.write(struct.pack('>I', index_size))

                # Index entries
                for entry, pos in zip(self.entries, positions):
                    f.write(struct.pack('>I', pos))
                    f.write(struct.pack('>I', entry.size))
                    f.write(entry.name.encode('ascii'))
                    f.write(b'\x00')

                # File data
                for i, (data, entry) in enumerate(zip(all_data, self.entries)):
                    f.write(data)
                    if progress_callback:
                        progress_callback(i + 1, total, f"Writing: {entry.name}")

            # Close the old handle before replacing
            if self._file_handle and os.path.abspath(filepath) == os.path.abspath(self.filepath or ''):
                self._file_handle.close()
                self._file_handle = None

            # Replace original
            if os.path.exists(filepath):
                os.replace(temp_path, filepath)
            else:
                os.rename(temp_path, filepath)

            # Reopen
            self.filepath = filepath
            self.open(filepath)

        except Exception:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            raise

    def close(self):
        """Close the archive file handle."""
        if self._file_handle:
            self._file_handle.close()
            self._file_handle = None
        self.entries = []

    @property
    def total_size(self) -> int:
        return sum(e.size for e in self.entries)

    @property
    def file_count(self) -> int:
        return len(self.entries)


# ─── GUI Application ──────────────────────────────────────────────────────────

def format_size(size_bytes: int) -> str:
    for unit in ['B', 'KB', 'MB', 'GB']:
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}" if unit != 'B' else f"{size_bytes} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} TB"


class ProgressDialog:
    def __init__(self, parent, title="Working..."):
        self.dialog = tk.Toplevel(parent)
        self.dialog.title(title)
        self.dialog.geometry("450x120")
        self.dialog.resizable(False, False)
        self.dialog.transient(parent)
        self.dialog.grab_set()
        frame = ttk.Frame(self.dialog, padding=15)
        frame.pack(fill=tk.BOTH, expand=True)
        self.label = ttk.Label(frame, text="Please wait...")
        self.label.pack(fill=tk.X)
        self.progress = ttk.Progressbar(frame, mode='determinate', length=400)
        self.progress.pack(fill=tk.X, pady=(10, 5))
        self.detail_label = ttk.Label(frame, text="", foreground="gray")
        self.detail_label.pack(fill=tk.X)
        self.dialog.update_idletasks()
        x = parent.winfo_x() + (parent.winfo_width() - 450) // 2
        y = parent.winfo_y() + (parent.winfo_height() - 120) // 2
        self.dialog.geometry(f"+{x}+{y}")

    def update(self, current, total, detail=""):
        pct = (current / total * 100) if total > 0 else 0
        self.progress['value'] = pct
        self.label.config(text=f"{current}/{total} ({pct:.0f}%)")
        self.detail_label.config(text=detail)
        self.dialog.update()

    def close(self):
        self.dialog.grab_release()
        self.dialog.destroy()


class BIGEditorApp:
    TEXT_EXTS = {'.ini', '.txt', '.xml', '.str', '.map', '.inc', '.log', '.cfg', '.wnd', '.bse', '.apt', '.const'}
    IMAGE_EXTS = {'.tga', '.bmp', '.png', '.jpg', '.jpeg', '.gif'}
    AUDIO_EXTS = {'.wav', '.mp3', '.ogg', '.wma'}

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("BIG Editor — C&C Generals / Zero Hour")
        self.root.geometry("1100x700")
        self.root.minsize(800, 500)

        self.archive = BIGArchive()
        self.search_var = tk.StringVar()
        self.search_var.trace('w', self._on_search_changed)

        # Media state
        self._image_ref = None
        self._audio_process = None
        self._recording_process = None
        self._temp_files = []
        self._current_audio_entry = None
        self._is_recording = False

        self._build_menu()
        self._build_toolbar()
        self._build_main_ui()
        self._build_statusbar()

        self.root.bind('<Control-o>', lambda e: self.open_file())
        self.root.bind('<Control-s>', lambda e: self.save_file())
        self.root.bind('<Control-Shift-S>', lambda e: self.save_as())
        self.root.bind('<Control-e>', lambda e: self.extract_selected())
        self.root.bind('<Control-f>', lambda e: self.search_entry.focus_set())
        self.root.bind('<Delete>', lambda e: self.delete_selected())

        if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
            self.root.after(100, lambda: self._open_archive(sys.argv[1]))

    # ─── Menu & Toolbar ─────────────────────────────────────────────────

    def _build_menu(self):
        menubar = tk.Menu(self.root)
        self.root.config(menu=menubar)

        file_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="File", menu=file_menu)
        file_menu.add_command(label="Open BIG...", command=self.open_file, accelerator="Ctrl+O")
        file_menu.add_command(label="New BIG", command=self.new_file)
        file_menu.add_separator()
        file_menu.add_command(label="Save", command=self.save_file, accelerator="Ctrl+S")
        file_menu.add_command(label="Save As...", command=self.save_as, accelerator="Ctrl+Shift+S")
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.root.quit)

        edit_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="Edit", menu=edit_menu)
        edit_menu.add_command(label="Add Files...", command=self.add_files)
        edit_menu.add_command(label="Add Folder...", command=self.add_folder)
        edit_menu.add_separator()
        edit_menu.add_command(label="Delete Selected", command=self.delete_selected, accelerator="Del")
        edit_menu.add_command(label="Rename Selected", command=self.rename_selected)
        edit_menu.add_separator()
        edit_menu.add_command(label="Replace Selected...", command=self.replace_selected)

        extract_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="Extract", menu=extract_menu)
        extract_menu.add_command(label="Extract Selected...", command=self.extract_selected, accelerator="Ctrl+E")
        extract_menu.add_command(label="Extract All...", command=self.extract_all)

        view_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="View", menu=view_menu)
        view_menu.add_command(label="View as Text", command=self.view_as_text)
        view_menu.add_command(label="View as Hex", command=self.view_as_hex)

    def _build_toolbar(self):
        toolbar = ttk.Frame(self.root, padding=(5, 3))
        toolbar.pack(fill=tk.X)
        ttk.Button(toolbar, text="📂 Open", command=self.open_file, width=8).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="💾 Save", command=self.save_file, width=8).pack(side=tk.LEFT, padx=2)
        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=5)
        ttk.Button(toolbar, text="➕ Add Files", command=self.add_files, width=10).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="📁 Add Folder", command=self.add_folder, width=10).pack(side=tk.LEFT, padx=2)
        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=5)
        ttk.Button(toolbar, text="📤 Extract", command=self.extract_selected, width=9).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="📤 Extract All", command=self.extract_all, width=11).pack(side=tk.LEFT, padx=2)
        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=5)
        ttk.Button(toolbar, text="🗑 Delete", command=self.delete_selected, width=8).pack(side=tk.LEFT, padx=2)
        ttk.Label(toolbar, text="  🔍").pack(side=tk.LEFT)
        self.search_entry = ttk.Entry(toolbar, textvariable=self.search_var, width=25)
        self.search_entry.pack(side=tk.LEFT, padx=5)

    # ─── Main UI ────────────────────────────────────────────────────────

    def _build_main_ui(self):
        paned = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # Left: tree
        left_frame = ttk.Frame(paned)
        paned.add(left_frame, weight=1)
        columns = ('size', 'offset', 'modified')
        self.tree = ttk.Treeview(left_frame, columns=columns, selectmode='extended')
        self.tree.heading('#0', text='File Path', anchor=tk.W)
        self.tree.heading('size', text='Size', anchor=tk.E)
        self.tree.heading('offset', text='Offset', anchor=tk.E)
        self.tree.heading('modified', text='Modified', anchor=tk.CENTER)
        self.tree.column('#0', width=450, minwidth=200)
        self.tree.column('size', width=100, minwidth=70, anchor=tk.E)
        self.tree.column('offset', width=100, minwidth=70, anchor=tk.E)
        self.tree.column('modified', width=70, minwidth=50, anchor=tk.CENTER)
        vsb = ttk.Scrollbar(left_frame, orient=tk.VERTICAL, command=self.tree.yview)
        hsb = ttk.Scrollbar(left_frame, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        vsb.grid(row=0, column=1, sticky='ns')
        hsb.grid(row=1, column=0, sticky='ew')
        left_frame.grid_rowconfigure(0, weight=1)
        left_frame.grid_columnconfigure(0, weight=1)

        # Right: smart preview (single panel, switches by file type)
        right_frame = ttk.LabelFrame(paned, text="Preview", padding=5)
        paned.add(right_frame, weight=0)

        self.preview_info = ttk.Label(right_frame, text="Select a file to preview", anchor=tk.W)
        self.preview_info.pack(fill=tk.X, pady=(0, 5))

        self.preview_container = ttk.Frame(right_frame)
        self.preview_container.pack(fill=tk.BOTH, expand=True)

        # -- Text sub-frame --
        self.text_frame = ttk.Frame(self.preview_container)
        self.preview_text = tk.Text(self.text_frame, wrap=tk.NONE, width=50, font=('Consolas', 10))
        txt_vsb = ttk.Scrollbar(self.text_frame, orient=tk.VERTICAL, command=self.preview_text.yview)
        txt_hsb = ttk.Scrollbar(self.text_frame, orient=tk.HORIZONTAL, command=self.preview_text.xview)
        self.preview_text.configure(yscrollcommand=txt_vsb.set, xscrollcommand=txt_hsb.set)
        self.preview_text.grid(row=0, column=0, sticky='nsew')
        txt_vsb.grid(row=0, column=1, sticky='ns')
        txt_hsb.grid(row=1, column=0, sticky='ew')
        self.text_frame.grid_rowconfigure(0, weight=1)
        self.text_frame.grid_columnconfigure(0, weight=1)

        # -- Image sub-frame --
        self.image_frame = ttk.Frame(self.preview_container)
        self.image_canvas = tk.Canvas(self.image_frame, bg='#2b2b2b')
        self.image_canvas.pack(fill=tk.BOTH, expand=True)

        # -- Audio sub-frame --
        self.audio_frame = ttk.Frame(self.preview_container)
        audio_center = ttk.Frame(self.audio_frame)
        audio_center.place(relx=0.5, rely=0.35, anchor=tk.CENTER)

        self.audio_name_label = ttk.Label(audio_center, text="", font=('Segoe UI', 14), anchor=tk.CENTER)
        self.audio_name_label.pack(pady=5)
        self.audio_detail_label = ttk.Label(audio_center, text="", foreground="gray", anchor=tk.CENTER)
        self.audio_detail_label.pack(pady=3)
        self.audio_status = ttk.Label(audio_center, text="", foreground="green",
                                       font=('Segoe UI', 10), anchor=tk.CENTER)
        self.audio_status.pack(pady=8)

        btn_row1 = ttk.Frame(audio_center)
        btn_row1.pack(pady=5)
        self.play_btn = ttk.Button(btn_row1, text="▶ Play", command=self._play_audio, width=12)
        self.play_btn.pack(side=tk.LEFT, padx=5)
        self.stop_btn = ttk.Button(btn_row1, text="⏹ Stop", command=self._stop_audio, width=12)
        self.stop_btn.pack(side=tk.LEFT, padx=5)

        btn_row2 = ttk.Frame(audio_center)
        btn_row2.pack(pady=5)
        self.record_btn = ttk.Button(btn_row2, text="🎙 Record & Replace",
                                      command=self._toggle_recording, width=20)
        self.record_btn.pack(pady=3)
        self.record_status = ttk.Label(audio_center, text="", foreground="red",
                                        font=('Segoe UI', 9), anchor=tk.CENTER)
        self.record_status.pack(pady=3)

        self._show_preview_mode(None)

        # Context menu
        self.context_menu = tk.Menu(self.root, tearoff=0)
        self.context_menu.add_command(label="Extract Selected...", command=self.extract_selected)
        self.context_menu.add_command(label="Replace...", command=self.replace_selected)
        self.context_menu.add_command(label="Rename...", command=self.rename_selected)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="View as Text", command=self.view_as_text)
        self.context_menu.add_command(label="View as Hex", command=self.view_as_hex)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Delete", command=self.delete_selected)

        self.tree.bind('<Button-3>', self._show_context_menu)
        self.tree.bind('<<TreeviewSelect>>', self._on_select)
        self.tree.bind('<Double-1>', lambda e: self.view_as_text())

    def _show_preview_mode(self, mode):
        self.text_frame.pack_forget()
        self.image_frame.pack_forget()
        self.audio_frame.pack_forget()
        if mode == 'text':
            self.text_frame.pack(in_=self.preview_container, fill=tk.BOTH, expand=True)
        elif mode == 'image':
            self.image_frame.pack(in_=self.preview_container, fill=tk.BOTH, expand=True)
        elif mode == 'audio':
            self.audio_frame.pack(in_=self.preview_container, fill=tk.BOTH, expand=True)

    def _build_statusbar(self):
        self.statusbar = ttk.Frame(self.root, padding=(5, 2))
        self.statusbar.pack(fill=tk.X, side=tk.BOTTOM)
        self.status_label = ttk.Label(self.statusbar, text="Ready — Open a BIG file to begin")
        self.status_label.pack(side=tk.LEFT)
        self.info_label = ttk.Label(self.statusbar, text="")
        self.info_label.pack(side=tk.RIGHT)

    def _show_context_menu(self, event):
        item = self.tree.identify_row(event.y)
        if item:
            self.tree.selection_set(item)
            self.context_menu.post(event.x_root, event.y_root)

    # ─── Smart auto-detect on select ────────────────────────────────────

    def _on_select(self, event=None):
        selected = self.tree.selection()
        if len(selected) != 1:
            return
        entry = self._get_entry_from_item(selected[0])
        if entry is None:
            return

        ext = os.path.splitext(entry.name.lower())[1]

        if ext in self.IMAGE_EXTS:
            self._do_show_image(entry)
        elif ext in self.AUDIO_EXTS:
            self._stop_audio()
            self._do_show_audio(entry)
        elif ext in self.TEXT_EXTS and entry.size < 200_000:
            self._do_show_text(entry)
        elif entry.size < 50_000:
            self._do_show_hex(entry)
        else:
            self._show_preview_mode(None)
            self.preview_info.config(
                text=f"{os.path.basename(entry.name)}  |  {format_size(entry.size)}  |  Double-click for text")

    def _on_search_changed(self, *args):
        self._populate_tree()

    # ─── Tree helpers ───────────────────────────────────────────────────

    def _get_entry_from_item(self, item_id) -> BIGEntry:
        values = self.tree.item(item_id, 'values')
        text = self.tree.item(item_id, 'text')
        if not values or values[0] == '':
            return None
        try:
            offset = int(values[1])
        except (ValueError, IndexError):
            return None
        for entry in self.archive.entries:
            if entry.offset == offset and entry.name.endswith(text):
                return entry
        for entry in self.archive.entries:
            if entry.name.endswith(text):
                return entry
        return None

    def _get_selected_entries(self) -> list:
        return [e for item in self.tree.selection() if (e := self._get_entry_from_item(item)) is not None]

    def _get_open_folders(self):
        """Get set of currently open folder paths."""
        open_set = set()
        def walk(parent=''):
            for child in self.tree.get_children(parent):
                text = self.tree.item(child, 'text')
                if text.endswith('/') and self.tree.item(child, 'open'):
                    # Build full path
                    full = text
                    p = self.tree.parent(child)
                    while p:
                        full = self.tree.item(p, 'text') + full
                        p = self.tree.parent(p)
                    open_set.add(full)
                walk(child)
        walk()
        return open_set

    def _populate_tree(self, keep_position=False):
        # Save scroll position and open folders
        ypos = self.tree.yview() if keep_position else None
        open_folders = self._get_open_folders() if keep_position else set()

        self.tree.delete(*self.tree.get_children())
        search_text = self.search_var.get().lower().strip()
        folder_nodes = {}
        for entry in self.archive.entries:
            if search_text and search_text not in entry.name.lower():
                continue
            parts = entry.name.replace('/', '\\').split('\\')
            parent = ''
            folder_path_display = ''
            for i, part in enumerate(parts[:-1]):
                folder_path = '\\'.join(parts[:i + 1])
                folder_path_display += part + '/'
                if folder_path not in folder_nodes:
                    is_open = folder_path_display in open_folders
                    node_id = self.tree.insert(parent, 'end', text=part + '/',
                                                open=is_open, values=('', '', ''))
                    folder_nodes[folder_path] = node_id
                parent = folder_nodes[folder_path]
            mod_marker = '●' if entry.modified else ''
            self.tree.insert(parent, 'end', text=parts[-1],
                             values=(format_size(entry.size), str(entry.offset), mod_marker))

        # Restore scroll position
        if ypos and keep_position:
            self.root.update_idletasks()
            self.tree.yview_moveto(ypos[0])

    def _set_status(self, text):
        self.status_label.config(text=text)
        self.root.update_idletasks()

    def _update_info(self):
        if self.archive.entries:
            self.info_label.config(text=f"{self.archive.file_count} files | {format_size(self.archive.total_size)}")
        else:
            self.info_label.config(text="")

    # ─── File Operations ────────────────────────────────────────────────

    def open_file(self):
        fp = filedialog.askopenfilename(title="Open BIG File",
                                         filetypes=[("BIG Files", "*.big"), ("All Files", "*.*")])
        if fp:
            self._open_archive(fp)

    def _open_archive(self, filepath):
        try:
            self._set_status(f"Opening {os.path.basename(filepath)}...")
            self.archive.open(filepath)
            self._populate_tree()
            self._update_info()
            self.root.title(f"BIG Editor — {os.path.basename(filepath)}")
            self._set_status(f"Opened: {filepath} ({self.archive.file_count} files)")
        except Exception as e:
            messagebox.showerror("Error", f"Failed to open file:\n{e}")

    def new_file(self):
        self.archive.close()
        self.archive = BIGArchive()
        self._populate_tree()
        self._update_info()
        self.root.title("BIG Editor — New Archive")
        self._set_status("New archive created")

    def save_file(self):
        if not self.archive.filepath and not self.archive.entries:
            return
        if not self.archive.filepath:
            self.save_as()
            return
        self._do_save(self.archive.filepath)

    def save_as(self):
        fp = filedialog.asksaveasfilename(title="Save BIG File", defaultextension=".big",
                                           filetypes=[("BIG Files", "*.big"), ("All Files", "*.*")])
        if fp:
            self._do_save(fp)

    def _do_save(self, filepath):
        progress = ProgressDialog(self.root, "Saving...")
        try:
            self.archive.save(filepath, progress_callback=progress.update)
            self._populate_tree()
            self._update_info()
            self.root.title(f"BIG Editor — {os.path.basename(filepath)}")
            self._set_status(f"Saved: {filepath}")
        except PermissionError:
            progress.close()
            result = messagebox.askyesno(
                "Permission Denied",
                f"No write permission to:\n{filepath}\n\n"
                f"This usually happens with files in Program Files.\n"
                f"Save to a different location?")
            if result:
                # Suggest same filename in user's Documents or Desktop
                suggested_dir = os.path.join(os.path.expanduser('~'), 'Documents')
                suggested_path = os.path.join(suggested_dir, os.path.basename(filepath))
                fp = filedialog.asksaveasfilename(
                    title="Save BIG File (new location)",
                    initialdir=suggested_dir,
                    initialfile=os.path.basename(filepath),
                    defaultextension=".big",
                    filetypes=[("BIG Files", "*.big"), ("All Files", "*.*")])
                if fp:
                    self._do_save(fp)
            return
        except Exception as e:
            messagebox.showerror("Error", f"Failed to save:\n{e}")
        finally:
            try:
                progress.close()
            except Exception:
                pass

    # ─── Edit Operations ────────────────────────────────────────────────

    def add_files(self):
        filepaths = filedialog.askopenfilenames(title="Add Files to Archive")
        if not filepaths:
            return
        base = simpledialog.askstring("Internal Path",
                                       "Base internal path (e.g. Data\\INI):\n(leave empty for root)",
                                       parent=self.root)
        if base is None:
            return
        base = base.strip().replace('/', '\\')
        for fp in filepaths:
            internal = f"{base}\\{os.path.basename(fp)}" if base else os.path.basename(fp)
            self.archive.add_file_from_disk(fp, internal)
        self._populate_tree(keep_position=True)
        self._update_info()
        self._set_status(f"Added {len(filepaths)} file(s)")

    def add_folder(self):
        folder = filedialog.askdirectory(title="Add Folder to Archive")
        if not folder:
            return
        base = simpledialog.askstring("Internal Path",
                                       "Base internal path (e.g. Data):\n(leave empty to use folder name)",
                                       parent=self.root)
        if base is None:
            return
        base = base.strip().replace('/', '\\') or os.path.basename(folder)
        count = 0
        for dirpath, _, filenames in os.walk(folder):
            for fname in filenames:
                full = os.path.join(dirpath, fname)
                rel = os.path.relpath(full, folder)
                self.archive.add_file_from_disk(full, f"{base}\\{rel}".replace('/', '\\'))
                count += 1
        self._populate_tree(keep_position=True)
        self._update_info()
        self._set_status(f"Added {count} files from folder")

    def delete_selected(self):
        entries = self._get_selected_entries()
        if not entries:
            return
        if not messagebox.askyesno("Delete", f"Delete {len(entries)} file(s)?"):
            return
        for e in entries:
            self.archive.delete_entry(e)
        self._populate_tree(keep_position=True)
        self._update_info()

    def rename_selected(self):
        entries = self._get_selected_entries()
        if len(entries) != 1:
            return
        entry = entries[0]
        new = simpledialog.askstring("Rename", f"New path for:\n{entry.name}",
                                      initialvalue=entry.name, parent=self.root)
        if new and new != entry.name:
            self.archive.rename_entry(entry, new)
            self._populate_tree(keep_position=True)

    def replace_selected(self):
        entries = self._get_selected_entries()
        if len(entries) != 1:
            return
        entry = entries[0]
        fp = filedialog.askopenfilename(title=f"Replace {entry.name}")
        if fp:
            with open(fp, 'rb') as f:
                entry.data = f.read()
            entry.size = len(entry.data)
            entry.modified = True
            self._populate_tree(keep_position=True)
            self._set_status(f"Replaced: {entry.name}")

    # ─── Extract ────────────────────────────────────────────────────────

    def extract_selected(self):
        entries = self._get_selected_entries()
        if not entries:
            return
        out = filedialog.askdirectory(title="Extract To...")
        if not out:
            return
        progress = ProgressDialog(self.root, "Extracting...")
        try:
            for i, e in enumerate(entries):
                self.archive.extract_entry(e, out)
                progress.update(i + 1, len(entries), e.name)
            self._set_status(f"Extracted {len(entries)} file(s)")
        except Exception as e:
            messagebox.showerror("Error", str(e))
        finally:
            progress.close()

    def extract_all(self):
        if not self.archive.entries:
            return
        out = filedialog.askdirectory(title="Extract All To...")
        if not out:
            return
        progress = ProgressDialog(self.root, "Extracting all...")
        try:
            self.archive.extract_all(out, progress_callback=progress.update)
            self._set_status(f"Extracted all {self.archive.file_count} files")
        except Exception as e:
            messagebox.showerror("Error", str(e))
        finally:
            progress.close()

    # ─── Preview: Text ──────────────────────────────────────────────────

    def _do_show_text(self, entry):
        self._show_preview_mode('text')
        self.preview_info.config(text=f"{os.path.basename(entry.name)}  |  {format_size(entry.size)}")
        try:
            data = self.archive.read_entry_data(entry)
            self.preview_text.delete('1.0', tk.END)
            self.preview_text.insert('1.0', data.decode('utf-8', errors='replace'))
        except Exception as e:
            self.preview_text.delete('1.0', tk.END)
            self.preview_text.insert('1.0', f"Error: {e}")

    def _do_show_hex(self, entry):
        self._show_preview_mode('text')
        self.preview_info.config(text=f"{os.path.basename(entry.name)}  |  {format_size(entry.size)}  |  HEX")
        try:
            data = self.archive.read_entry_data(entry)
            max_b = 8192
            lines = []
            for i in range(0, min(len(data), max_b), 16):
                chunk = data[i:i + 16]
                hx = ' '.join(f'{b:02X}' for b in chunk)
                asc = ''.join(chr(b) if 32 <= b < 127 else '.' for b in chunk)
                lines.append(f'{i:08X}  {hx:<48}  {asc}')
            if len(data) > max_b:
                lines.append(f'\n... ({format_size(len(data))} total)')
            self.preview_text.delete('1.0', tk.END)
            self.preview_text.insert('1.0', '\n'.join(lines))
        except Exception as e:
            self.preview_text.delete('1.0', tk.END)
            self.preview_text.insert('1.0', f"Error: {e}")

    def view_as_text(self):
        entries = self._get_selected_entries()
        if len(entries) == 1:
            self._do_show_text(entries[0])

    def view_as_hex(self):
        entries = self._get_selected_entries()
        if len(entries) == 1:
            self._do_show_hex(entries[0])

    # ─── Preview: Image ─────────────────────────────────────────────────

    def _do_show_image(self, entry):
        self._show_preview_mode('image')
        if not HAS_PIL:
            self.preview_info.config(text="⚠ Install Pillow:  pip install Pillow")
            self.image_canvas.delete('all')
            return
        try:
            data = self.archive.read_entry_data(entry)
            img = Image.open(io.BytesIO(data))
            self.preview_info.config(
                text=f"{os.path.basename(entry.name)}  |  {img.width}×{img.height}  |  "
                     f"{img.mode}  |  {format_size(entry.size)}")

            self.image_canvas.update_idletasks()
            cw = max(self.image_canvas.winfo_width(), 200)
            ch = max(self.image_canvas.winfo_height(), 200)
            scale = min(cw / img.width, ch / img.height, 1.0)
            if scale < 1.0:
                display = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
            else:
                display = img.copy()
            if display.mode not in ('RGB', 'RGBA'):
                display = display.convert('RGBA')

            self._image_ref = ImageTk.PhotoImage(display)
            self.image_canvas.delete('all')
            self.image_canvas.create_image(cw // 2, ch // 2, image=self._image_ref, anchor=tk.CENTER)
        except Exception as e:
            self.image_canvas.delete('all')
            self.preview_info.config(text=f"Cannot preview: {e}")

    # ─── Preview: Audio ─────────────────────────────────────────────────

    def _do_show_audio(self, entry):
        self._show_preview_mode('audio')
        self._current_audio_entry = entry
        self.audio_name_label.config(text=f"🎵 {os.path.basename(entry.name)}")
        self.audio_detail_label.config(text=format_size(entry.size))
        self.audio_status.config(text="")
        self.record_status.config(text="")
        self.record_btn.config(text="🎙 Record & Replace")
        self._is_recording = False
        # Auto-play
        self._play_audio()

    def _play_audio(self):
        if self._current_audio_entry is None:
            return
        self._stop_audio()
        entry = self._current_audio_entry
        try:
            data = self.archive.read_entry_data(entry)
            ext = os.path.splitext(entry.name)[1].lower() or '.wav'
            tmp = tempfile.NamedTemporaryFile(suffix=ext, delete=False)
            tmp.write(data)
            tmp.close()
            self._temp_files.append(tmp.name)

            if sys.platform == 'win32':
                if ext == '.wav':
                    # Try ffplay first (stoppable via process), fallback to winsound
                    try:
                        self._audio_process = subprocess.Popen(
                            ['ffplay', '-nodisp', '-autoexit', '-loglevel', 'quiet', tmp.name],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        self.audio_status.config(text="▶ Playing...", foreground="green")
                    except FileNotFoundError:
                        # Fallback: winsound with SND_ASYNC (stoppable)
                        try:
                            import winsound
                            winsound.PlaySound(tmp.name,
                                               winsound.SND_FILENAME | winsound.SND_ASYNC)
                            self.audio_status.config(text="▶ Playing...", foreground="green")
                        except Exception as we:
                            self.audio_status.config(text=f"Error: {we}", foreground="red")
                else:
                    proc = self._try_play_windows(tmp.name)
                    if proc:
                        self._audio_process = proc
                        self.audio_status.config(text="▶ Playing...", foreground="green")
                    else:
                        self.audio_status.config(text="⚠ Install ffmpeg for MP3", foreground="red")
            elif sys.platform == 'darwin':
                self._audio_process = subprocess.Popen(
                    ['afplay', tmp.name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.audio_status.config(text="▶ Playing...", foreground="green")
            else:
                for player in ['aplay', 'paplay', 'ffplay', 'mpv']:
                    try:
                        args = [player]
                        if player == 'ffplay': args += ['-nodisp', '-autoexit']
                        elif player == 'mpv': args += ['--no-video']
                        args.append(tmp.name)
                        self._audio_process = subprocess.Popen(
                            args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        self.audio_status.config(text="▶ Playing...", foreground="green")
                        return
                    except FileNotFoundError:
                        continue
                self.audio_status.config(text="⚠ Install mpv or ffmpeg", foreground="red")
        except Exception as e:
            self.audio_status.config(text=f"Error: {e}", foreground="red")

    def _try_play_windows(self, filepath):
        """Play audio in-process on Windows (no external app window)."""
        try:
            return subprocess.Popen(
                ['ffplay', '-nodisp', '-autoexit', '-loglevel', 'quiet', filepath],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            pass
        # Fallback: PowerShell MediaPlayer (handles MP3, WAV, WMA)
        try:
            ps = (f'Add-Type -AssemblyName presentationCore; '
                  f'$m = New-Object System.Windows.Media.MediaPlayer; '
                  f'$m.Open([Uri]"{filepath}"); $m.Play(); '
                  f'while($m.NaturalDuration.HasTimeSpan -eq $false){{Start-Sleep -Milliseconds 100}}; '
                  f'Start-Sleep -Seconds $m.NaturalDuration.TimeSpan.TotalSeconds')
            return subprocess.Popen(
                ['powershell', '-WindowStyle', 'Hidden', '-Command', ps],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            pass
        return None

    def _stop_audio(self):
        if self._audio_process:
            try:
                self._audio_process.terminate()
                self._audio_process.wait(timeout=2)
            except Exception:
                try: self._audio_process.kill()
                except Exception: pass
            self._audio_process = None
        if sys.platform == 'win32':
            try:
                import winsound
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
        if hasattr(self, 'audio_status'):
            self.audio_status.config(text="⏹ Stopped", foreground="gray")
        for tmp in self._temp_files:
            try: os.remove(tmp)
            except Exception: pass
        self._temp_files.clear()

    # ─── Recording ──────────────────────────────────────────────────────

    def _toggle_recording(self):
        if self._is_recording:
            self._stop_recording()
        else:
            self._start_recording()

    def _find_windows_mic(self):
        """Auto-detect the microphone device name on Windows via ffmpeg."""
        try:
            result = subprocess.run(
                ['ffmpeg', '-list_devices', 'true', '-f', 'dshow', '-i', 'dummy'],
                capture_output=True, text=True, timeout=5)
            # Device names appear in stderr like: "Microphone (Realtek Audio)"
            lines = result.stderr.split('\n')
            for line in lines:
                if '(audio)' in line.lower():
                    # Extract name between quotes
                    start = line.find('"')
                    end = line.find('"', start + 1)
                    if start != -1 and end != -1:
                        return line[start + 1:end]
        except Exception:
            pass
        return None

    def _start_recording(self):
        if self._current_audio_entry is None:
            return
        self._stop_audio()
        self._is_recording = True
        self.record_btn.config(text="⏹ Stop Recording")
        self.record_status.config(text="🔴 Detecting microphone...", foreground="red")
        self.root.update_idletasks()

        # Use mkstemp — doesn't lock the file on Windows
        fd, self._record_path = tempfile.mkstemp(suffix='.wav')
        os.close(fd)  # Close the fd so ffmpeg can write to it
        self._temp_files.append(self._record_path)

        if sys.platform == 'win32':
            mic_name = self._find_windows_mic()
            if not mic_name:
                self.record_status.config(text="⚠ No microphone found", foreground="red")
                self._is_recording = False
                self.record_btn.config(text="🎙 Record & Replace")
                return
            try:
                self._recording_process = subprocess.Popen(
                    ['ffmpeg', '-y', '-f', 'dshow', '-i', f'audio={mic_name}',
                     '-ac', '1', '-ar', '22050', self._record_path],
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    stdin=subprocess.PIPE)
                self.record_status.config(text=f"🔴 Recording ({mic_name})...", foreground="red")
            except FileNotFoundError:
                self.record_status.config(text="⚠ Install ffmpeg for recording", foreground="red")
                self._is_recording = False
                self.record_btn.config(text="🎙 Record & Replace")
        else:
            try:
                self._recording_process = subprocess.Popen(
                    ['arecord', '-f', 'S16_LE', '-r', '22050', '-c', '1', self._record_path],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except FileNotFoundError:
                try:
                    self._recording_process = subprocess.Popen(
                        ['ffmpeg', '-y', '-f', 'pulse', '-i', 'default',
                         '-ac', '1', '-ar', '22050', self._record_path],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        stdin=subprocess.PIPE)
                except FileNotFoundError:
                    self.record_status.config(text="⚠ Install ffmpeg or arecord", foreground="red")
                    self._is_recording = False
                    self.record_btn.config(text="🎙 Record & Replace")

    def _stop_recording(self):
        self._is_recording = False
        self.record_btn.config(text="🎙 Record & Replace")
        if hasattr(self, '_recording_process') and self._recording_process:
            proc = self._recording_process
            self._recording_process = None
            try:
                # Send 'q' + Enter to ffmpeg stdin to stop gracefully
                if proc.stdin:
                    try:
                        proc.stdin.write(b'q\n')
                        proc.stdin.flush()
                        proc.stdin.close()
                    except Exception:
                        pass
                # Wait for ffmpeg to finalize
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            # Give OS a moment to release the file
            time.sleep(0.5)

        path = getattr(self, '_record_path', None)
        if path and os.path.exists(path):
            try:
                sz = os.path.getsize(path)
                if sz > 44:  # WAV header = 44 bytes
                    with open(path, 'rb') as f:
                        rec_data = f.read()
                    entry = self._current_audio_entry
                    entry.data = rec_data
                    entry.size = len(rec_data)
                    entry.modified = True
                    self.record_status.config(
                        text=f"✅ Replaced ({format_size(len(rec_data))})", foreground="green")
                    self._populate_tree(keep_position=True)
                    self._set_status(f"Replaced {entry.name} with recording")
                else:
                    self.record_status.config(text="⚠ Recording too short — try again", foreground="orange")
            except Exception as e:
                self.record_status.config(text=f"Error: {e}", foreground="red")


# ─── Entry Point ──────────────────────────────────────────────────────────────

def main():
    root = tk.Tk()
    try:
        style = ttk.Style()
        if 'clam' in style.theme_names():
            style.theme_use('clam')
    except Exception:
        pass

    app = BIGEditorApp(root)

    def on_closing():
        app._stop_audio()
        app.archive.close()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_closing)

    if not HAS_PIL:
        root.after(500, lambda: messagebox.showinfo(
            "Tip", "Install Pillow for image preview:\n\npip install Pillow"))

    root.mainloop()


if __name__ == '__main__':
    main()
