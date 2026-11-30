"""Dump the whole project (file tree + contents of every text/code file) into one text file.

Run:  python dump.py            -> writes code_dump.txt next to this script
      python dump.py out.txt    -> writes to a custom file name

Excluded: virtual envs (env, venv, .venv), .vscode, .git, __pycache__, node_modules,
this script itself, the output file, audio/images/other binary files.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / (sys.argv[1] if len(sys.argv) > 1 else "code_dump.txt")

EXCLUDE_DIRS = {"env", "venv", ".venv", ".vscode", ".git", "__pycache__", "node_modules", ".idea"}
EXCLUDE_FILES = {"dump.py", OUTPUT.name, ".DS_Store", ".gitkeep"}
EXCLUDE_EXTS = {
    # audio / video
    ".mp3", ".wav", ".ogg", ".flac", ".m4a", ".aac", ".mp4", ".mkv", ".avi", ".mov",
    # images
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".svg", ".webp", ".tiff",
    # other binaries / compiled / archives
    ".pyc", ".pyo", ".so", ".dll", ".exe", ".zip", ".tar", ".gz", ".7z", ".pdf", ".db", ".sqlite",
}
MAX_BYTES = 500_000  # skip very large files


def included(path: Path) -> bool:
    rel_parts = path.relative_to(ROOT).parts
    if any(part in EXCLUDE_DIRS for part in rel_parts[:-1]):
        return False
    if path.name in EXCLUDE_FILES or path.suffix.lower() in EXCLUDE_EXTS:
        return False
    return True


def collect() -> list[Path]:
    return sorted(
        (p for p in ROOT.rglob("*") if p.is_file() and included(p)),
        key=lambda p: p.relative_to(ROOT).as_posix().lower(),
    )


def build_tree(files: list[Path]) -> str:
    tree: dict = {}
    for f in files:
        node = tree
        for part in f.relative_to(ROOT).parts:
            node = node.setdefault(part, {})

    lines = [ROOT.name + "/"]

    def walk(node: dict, prefix: str) -> None:
        items = sorted(node.items(), key=lambda kv: (not kv[1], kv[0].lower()))  # dirs first
        for i, (name, child) in enumerate(items):
            last = i == len(items) - 1
            lines.append(f"{prefix}{'└── ' if last else '├── '}{name}{'/' if child else ''}")
            if child:
                walk(child, prefix + ("    " if last else "│   "))

    walk(tree, "")
    return "\n".join(lines)


def main() -> None:
    files = collect()
    parts = ["FILE STRUCTURE", "=" * 60, build_tree(files), "", ""]
    for f in files:
        rel = f.relative_to(ROOT).as_posix()
        parts += ["=" * 60, f"FILE: {rel}", "=" * 60]
        if f.stat().st_size > MAX_BYTES:
            parts.append("[skipped: file too large]")
        else:
            try:
                parts.append(f.read_text(encoding="utf-8"))
            except UnicodeDecodeError:
                parts.append("[skipped: not a UTF-8 text file]")
        parts.append("")
    OUTPUT.write_text("\n".join(parts), encoding="utf-8")
    print(f"Dumped {len(files)} files to {OUTPUT}")


if __name__ == "__main__":
    main()
