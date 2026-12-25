"""Whether a project has any test, asked only when a run's output shows none: a guess that leans to yes."""

import os
import re
from pathlib import Path

_CODE = (".c", ".cc", ".cpp", ".cs", ".clj", ".dart", ".ex", ".exs", ".fs", ".go", ".groovy", ".hs", ".java", ".js",
         ".jsx", ".kt", ".kts", ".lua", ".mjs", ".cjs", ".ml", ".php", ".pl", ".py", ".rb", ".rs", ".scala", ".sh",
         ".swift", ".t", ".ts", ".tsx", ".vue", ".zig", ".bats")
_FOLDER = re.compile(r"(?:tests?|specs?|__tests__|testing|e2e|it)|\w*Tests?|[\w.-]+[._-]tests?", re.IGNORECASE)
_NAME = re.compile(r"(?:test|spec)s?(?:[._-].*)?|.*[._-](?:test|spec)s?(?:[._-].*)?", re.IGNORECASE)
_CAMEL = re.compile(r".*(?:Test|Tests|TestCase|Spec|IT)")
# a test written beside the code it tests
_INSIDE = re.compile(rb"#\[(?:[\w:]*test|cfg\(test)|@(?:\w+Test|Test)\b|^[^\S\n]*(?://[/!]|\*)[^\S\n]*```|^test \"|"
                     rb"\bdef test_|\bfunc Test|\bTEST(?:_F|_CASE)?\(", re.MULTILINE)
_SKIP = frozenset({".git", "node_modules", "target", "build", "dist", "vendor", ".gradle", ".venv", "venv",
                   "__pycache__"})
_MAX_ENTRIES, _MAX_BYTES, _MAX_FILE = 20000, 1 << 23, 1 << 20


def has_tests(root: Path | str) -> bool:
    """Whether a source file under root looks like a test or holds one. Yes also when that can't be told: a folder
    that can't be read, or a tree or a file too large to read through. Links are not followed."""
    entries = read = 0
    folders = [(str(root), False)]
    while folders:
        folder, in_tests = folders.pop()
        try:
            with os.scandir(folder) as found:
                for entry in found:
                    entries += 1
                    if entries > _MAX_ENTRIES:
                        return True
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in _SKIP:
                            folders.append((entry.path, in_tests or _FOLDER.fullmatch(entry.name) is not None))
                        continue
                    stem, suffix = os.path.splitext(entry.name)
                    if suffix.lower() not in _CODE or not entry.is_file(follow_symlinks=False):
                        continue
                    if in_tests or _NAME.fullmatch(stem) or _CAMEL.fullmatch(stem):
                        return True
                    size = entry.stat(follow_symlinks=False).st_size
                    read += size
                    if size > _MAX_FILE or read > _MAX_BYTES:
                        return True
                    if _INSIDE.search(Path(entry.path).read_bytes()):
                        return True
        except OSError:
            return True
    return False
