"""Check source files, the Git index and local ignore rules. Never print matching data."""
from pathlib import Path, PurePosixPath
import ast
import os
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = {"settings.json", "config.json", "db.json", ".env", "memory.md"}
LOCAL = {"data", "workspace", "models", "tmp", "logs", ".venv", "downloads", "audio", "plugins"}
PATTERNS = [
    rb"\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[A-Za-z0-9_-]{16,}",
    rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    rb"https?://[^\s/]+:[^\s/]+@",
    rb"(?i)\b(?:api[_-]?key|api[_-]?secret|access[_-]?token|password)\b[\x22\x27 ]*\s*[:=]\s*[\x22\x27][a-z0-9_\-./+=]{12,}[\x22\x27]",
    rb"(?i)\b[a-z]:[\\/]+users[\\/]+(?!public\b|default\b)[^\s\\/]+[\\/]",
    rb"(?i)[A-Z0-9._%+-]+@(?:qq|gmail|outlook|163|126)\.(?:com|cn)\b",
]


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, check=True).stdout


def check(name, data):
    path = PurePosixPath(name)
    lower = name.lower()
    if (path.name.lower() in EXCLUDED or path.parts[0] in LOCAL
            or lower in ("persona.md", "persona.behavior.md", "memory_policy.md")
            or lower.startswith(("pet/vendor/", "core/data/", "core/skills/"))
            or path.suffix.lower() in {".pem", ".key", ".log", ".db", ".sqlite", ".sqlite3", ".exe", ".apk", ".bin"}
            or path.name.lower().startswith((".env.", "settings.json.", "config.json."))):
        return "local-only file"
    if len(data) > 90 * 1024 * 1024:
        return "large object"
    if path.suffix.lower() in {".png", ".ico", ".wav"}:
        return None
    if any(re.search(pattern, data) for pattern in PATTERNS):
        return "possible secret or identifying information"
    if path.suffix in {".py", ".pyw"}:
        try:
            ast.parse(data.decode("utf-8-sig"), filename=name)
        except (SyntaxError, UnicodeError):
            return "invalid Python"
    return None


def problems():
    paths = git("ls-files", "--cached", "--others", "--exclude-standard", "-z").split(b"\0")
    candidates = {os.fsdecode(item) for item in paths if item}
    for ignored in ("settings.json", "core/config.json", "data/sample.db", "workspace/note.txt",
                    ".coco-save-temp/settings.json", "persona.md", "models/sample.onnx"):
        if not git("check-ignore", "--no-index", ignored).strip():
            yield ignored, "ignore rule missing"
    for name in sorted(candidates):
        path = ROOT / name
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(ROOT):
            yield name, "invalid file or symbolic link"
            continue
        reason = check(name, path.read_bytes())
        if reason:
            yield name, reason
    # Staged content can differ from the working tree. Read the staged blobs in one batch.
    index = git("ls-files", "--stage", "-z").split(b"\0")
    items = [entry.split(b"\t", 1) for entry in index if entry]
    if items:
        objects = b"".join(meta.split()[1] + b"\n" for meta, _ in items)
        result = subprocess.run(["git", "-C", str(ROOT), "cat-file", "--batch"],
                                input=objects, capture_output=True, check=True)
        cursor = 0
        for _, name in items:
            end = result.stdout.index(b"\n", cursor)
            size = int(result.stdout[cursor:end].split()[-1])
            data = result.stdout[end+1:end+1+size]
            cursor = end + size + 2
            reason = check(os.fsdecode(name), data)
            if reason:
                yield os.fsdecode(name), "index: " + reason
    print(f"Checked {len(candidates)} files and {len(items)} index entries.")


if __name__ == "__main__":
    try:
        errors = list(problems())
    except (OSError, ValueError, subprocess.CalledProcessError):
        sys.exit("Release check unavailable. Run in a Git checkout with readable files.")
    for name, reason in errors:
        print(f"{name}: {reason}")
    sys.exit(1 if errors else 0)
