"""
CSF Editor - Command & Conquer Generals / Zero Hour
Reads, displays, edits and saves CSF string table files.

Usage:
    python csf_editor.py <path_to_csf_file>

Commands:
    list [filter]       - Show all entries (optionally filter by prefix like GUI: or NAME:)
    categories          - Show all categories (prefixes)
    search <text>       - Search in labels and values
    edit <label> <text> - Edit the source value of a label
    translate <label> <text> - Set translation for a label
    export              - Export to CSV (label, source, translation)
    save [filename]     - Save as CSF (source values)
    save_translation [filename] - Save translation as CSF
    save_both [prefix]  - Save both source and translation CSF files
    stats               - Show statistics
    quit                - Exit
"""

import struct
import sys
import os
import csv


class CSFEntry:
    """Single CSF string entry."""
    def __init__(self, label: str, value: str, extra_value: str = ""):
        self.label = label
        self.value = value              # original / source
        self.translation = ""           # translation column
        self.extra_value = extra_value  # rarely used
    
    @property
    def category(self) -> str:
        """Extract category prefix like GUI, NAME, CONTROLBAR etc."""
        if ":" in self.label:
            return self.label.split(":")[0]
        return "OTHER"


class CSFFile:
    """Parser and writer for CSF binary format."""
    
    def __init__(self):
        self.entries: list[CSFEntry] = []
        self.version = 3
        self.language = 0
    
    def read(self, filepath: str):
        """Read and parse a CSF file."""
        with open(filepath, "rb") as f:
            data = f.read()
        
        pos = 0
        
        # === HEADER (0x18 bytes) ===
        magic = data[pos:pos+4]
        if magic != b" FSC":
            raise ValueError(f"Not a valid CSF file (magic: {magic})")
        pos += 4
        
        self.version = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        
        num_labels = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        
        num_strings = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        
        unused = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        
        self.language = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        
        # === LABELS ===
        self.entries = []
        
        for _ in range(num_labels):
            # Label header
            label_magic = data[pos:pos+4]
            pos += 4
            
            if label_magic != b" LBL":
                # skip and try to find next LBL
                continue
            
            num_pairs = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            
            label_name_len = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            
            label_name = data[pos:pos+label_name_len].decode("ascii", errors="replace")
            pos += label_name_len
            
            # Read string pairs (usually just 1)
            value = ""
            extra_value = ""
            
            for p in range(num_pairs):
                str_magic = data[pos:pos+4]
                pos += 4
                
                has_extra = (str_magic == b"WRTS")
                
                if str_magic not in (b" RTS", b"WRTS"):
                    # something wrong, try to continue
                    continue
                
                value_len = struct.unpack_from("<I", data, pos)[0]
                pos += 4
                
                # Read encoded value bytes and decode (bitwise NOT)
                value_bytes = bytearray(data[pos:pos + value_len * 2])
                pos += value_len * 2
                
                # Decode: invert every byte
                decoded_bytes = bytes([~b & 0xFF for b in value_bytes])
                value = decoded_bytes.decode("utf-16-le", errors="replace")
                
                if has_extra:
                    extra_len = struct.unpack_from("<I", data, pos)[0]
                    pos += 4
                    extra_value = data[pos:pos+extra_len].decode("ascii", errors="replace")
                    pos += extra_len
                
                # Only first pair is used by the game
                if p == 0:
                    pass  # keep value
            
            self.entries.append(CSFEntry(label_name, value, extra_value))
        
        print(f"Loaded {len(self.entries)} entries from {filepath}")
    
    def write(self, filepath: str, use_translation: bool = False):
        """Write entries to a CSF file."""
        out = bytearray()
        
        # Header
        out += b" FSC"
        out += struct.pack("<I", self.version)       # version
        out += struct.pack("<I", len(self.entries))   # num labels
        out += struct.pack("<I", len(self.entries))   # num strings
        out += struct.pack("<I", 0)                   # unused
        out += struct.pack("<I", self.language)       # language
        
        for entry in self.entries:
            # Label header
            out += b" LBL"
            out += struct.pack("<I", 1)  # num pairs = 1
            
            label_bytes = entry.label.encode("ascii")
            out += struct.pack("<I", len(label_bytes))
            out += label_bytes
            
            # Value
            text = entry.translation if (use_translation and entry.translation) else entry.value
            
            has_extra = bool(entry.extra_value)
            out += b"WRTS" if has_extra else b" RTS"
            
            encoded = text.encode("utf-16-le")
            value_len = len(encoded) // 2
            out += struct.pack("<I", value_len)
            
            # Encode: invert every byte
            out += bytes([~b & 0xFF for b in encoded])
            
            if has_extra:
                extra_bytes = entry.extra_value.encode("ascii")
                out += struct.pack("<I", len(extra_bytes))
                out += extra_bytes
        
        with open(filepath, "wb") as f:
            f.write(out)
        
        print(f"Saved {len(self.entries)} entries to {filepath}")
    
    def get_categories(self) -> dict[str, int]:
        """Get all categories with entry counts."""
        cats = {}
        for e in self.entries:
            cat = e.category
            cats[cat] = cats.get(cat, 0) + 1
        return dict(sorted(cats.items()))
    
    def find(self, label: str) -> CSFEntry | None:
        """Find entry by exact label."""
        for e in self.entries:
            if e.label.upper() == label.upper():
                return e
        return None
    
    def search(self, text: str) -> list[CSFEntry]:
        """Search in labels and values."""
        text = text.lower()
        return [e for e in self.entries 
                if text in e.label.lower() or text in e.value.lower() 
                or text in e.translation.lower()]
    
    def filter_by_category(self, prefix: str) -> list[CSFEntry]:
        """Filter entries by category prefix."""
        prefix = prefix.upper().rstrip(":")
        return [e for e in self.entries if e.category.upper() == prefix]
    
    def export_csv(self, filepath: str):
        """Export all entries to CSV with Category and Key columns."""
        with open(filepath, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["Category", "Key", "Label", "Source", "Translation"])
            for e in self.entries:
                if ":" in e.label:
                    category, key = e.label.split(":", 1)
                else:
                    category = "General"
                    key = e.label
                writer.writerow([category, key, e.label, e.value, e.translation])
        print(f"Exported {len(self.entries)} entries to {filepath}")
    
    def import_csv(self, filepath: str):
        """Import translations from CSV."""
        count = 0
        with open(filepath, "r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                entry = self.find(row["Label"])
                if entry and row.get("Translation"):
                    entry.translation = row["Translation"]
                    count += 1
        print(f"Imported {count} translations from {filepath}")


def display_entries(entries: list[CSFEntry], max_display: int = 50):
    """Display entries in a formatted table."""
    if not entries:
        print("No entries found.")
        return
    
    total = len(entries)
    showing = min(total, max_display)
    
    print(f"\n{'─' * 100}")
    print(f" {'#':<6} {'Label':<40} {'Value':<50}")
    print(f"{'─' * 100}")
    
    for i, e in enumerate(entries[:max_display]):
        val = e.value[:47] + "..." if len(e.value) > 50 else e.value
        val = val.replace("\n", "\\n")
        
        trans_marker = " [T]" if e.translation else ""
        print(f" {i+1:<6} {e.label:<40} {val:<50}{trans_marker}")
    
    if total > max_display:
        print(f"\n ... and {total - max_display} more. Use 'list' with a filter to narrow down.")
    
    print(f"{'─' * 100}")
    print(f" Total: {total} entries")


def main():
    if len(sys.argv) < 2:
        print("Usage: python csf_editor.py <path_to_csf_file>")
        print("       python csf_editor.py --new <output_file>")
        sys.exit(1)
    
    csf = CSFFile()
    filepath = sys.argv[1]
    
    if filepath == "--new":
        filepath = sys.argv[2] if len(sys.argv) > 2 else "new.csf"
        print(f"Creating new empty CSF file: {filepath}")
    else:
        if not os.path.exists(filepath):
            print(f"File not found: {filepath}")
            sys.exit(1)
        csf.read(filepath)
    
    base_name = os.path.splitext(os.path.basename(filepath))[0]
    
    print("\nCSF Editor - Type 'help' for commands\n")
    
    while True:
        try:
            cmd = input("csf> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            break
        
        if not cmd:
            continue
        
        parts = cmd.split(maxsplit=1)
        command = parts[0].lower()
        args = parts[1] if len(parts) > 1 else ""
        
        if command == "help":
            print(__doc__)
        
        elif command == "quit" or command == "exit":
            break
        
        elif command == "stats":
            cats = csf.get_categories()
            translated = sum(1 for e in csf.entries if e.translation)
            print(f"\nTotal entries: {len(csf.entries)}")
            print(f"Translated:    {translated}")
            print(f"Categories:    {len(cats)}")
            print(f"Version:       {csf.version}")
            print(f"Language:      {csf.language}")
        
        elif command == "categories" or command == "cats":
            cats = csf.get_categories()
            print(f"\n{'Category':<30} {'Count':<10}")
            print("─" * 40)
            for cat, count in cats.items():
                print(f" {cat:<30} {count:<10}")
            print(f"\n Total: {len(cats)} categories")
        
        elif command == "list" or command == "ls":
            if args:
                entries = csf.filter_by_category(args)
            else:
                entries = csf.entries
            display_entries(entries)
        
        elif command == "search" or command == "find":
            if not args:
                print("Usage: search <text>")
                continue
            results = csf.search(args)
            display_entries(results)
        
        elif command == "show":
            if not args:
                print("Usage: show <label>")
                continue
            entry = csf.find(args)
            if entry:
                print(f"\n  Label:       {entry.label}")
                print(f"  Category:    {entry.category}")
                print(f"  Value:       {entry.value}")
                print(f"  Translation: {entry.translation or '(empty)'}")
                if entry.extra_value:
                    print(f"  Extra:       {entry.extra_value}")
            else:
                print(f"  Label '{args}' not found.")
        
        elif command == "edit":
            parts2 = args.split(maxsplit=1)
            if len(parts2) < 2:
                print("Usage: edit <label> <new_value>")
                continue
            label, new_val = parts2
            entry = csf.find(label)
            if entry:
                old = entry.value
                entry.value = new_val
                print(f"  Updated '{label}'")
                print(f"  Old: {old}")
                print(f"  New: {new_val}")
            else:
                print(f"  Label '{label}' not found.")
        
        elif command == "translate" or command == "tr":
            parts2 = args.split(maxsplit=1)
            if len(parts2) < 2:
                print("Usage: translate <label> <translation>")
                continue
            label, translation = parts2
            entry = csf.find(label)
            if entry:
                entry.translation = translation
                print(f"  Translation set for '{label}'")
                print(f"  Source:      {entry.value}")
                print(f"  Translation: {translation}")
            else:
                print(f"  Label '{label}' not found.")
        
        elif command == "export":
            out_path = args if args else f"{base_name}_export.csv"
            csf.export_csv(out_path)
        
        elif command == "import":
            if not args:
                print("Usage: import <csv_file>")
                continue
            if os.path.exists(args):
                csf.import_csv(args)
            else:
                print(f"  File not found: {args}")
        
        elif command == "save":
            out_path = args if args else filepath
            csf.write(out_path, use_translation=False)
        
        elif command == "save_translation" or command == "savet":
            out_path = args if args else f"{base_name}_translated.csf"
            csf.write(out_path, use_translation=True)
        
        elif command == "save_both" or command == "saveb":
            prefix = args if args else base_name
            csf.write(f"{prefix}_source.csf", use_translation=False)
            csf.write(f"{prefix}_translated.csf", use_translation=True)
        
        elif command == "add":
            parts2 = args.split(maxsplit=1)
            if len(parts2) < 2:
                print("Usage: add <label> <value>")
                continue
            label, value = parts2
            if csf.find(label):
                print(f"  Label '{label}' already exists. Use 'edit' to change it.")
            else:
                csf.entries.append(CSFEntry(label, value))
                print(f"  Added '{label}' = '{value}'")
        
        elif command == "delete" or command == "del":
            if not args:
                print("Usage: delete <label>")
                continue
            entry = csf.find(args)
            if entry:
                csf.entries.remove(entry)
                print(f"  Deleted '{args}'")
            else:
                print(f"  Label '{args}' not found.")
        
        else:
            print(f"  Unknown command: '{command}'. Type 'help' for available commands.")
    
    print("Goodbye!")


if __name__ == "__main__":
    main()
