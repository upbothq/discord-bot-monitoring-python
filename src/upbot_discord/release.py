from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path
from typing import Optional

SOURCE_EXTENSIONS = (".py", ".pyi", ".json", ".toml", ".yaml", ".yml", ".cfg", ".ini")
SKIPPED_DIRECTORIES = frozenset(
    {
        "__pycache__",
        "node_modules",
        "site-packages",
        "venv",
        "env",
        "build",
        "dist",
        "logs",
        "tmp",
        "htmlcov",
    }
)
MAX_FILES = 5_000
MAX_FILE_SIZE = 1024 * 1024
_SHA = re.compile(r"^[0-9a-f]{40}")


def detect_release(directory: Optional[str] = None) -> Optional[dict[str, str]]:
    """
    Identifies the version of the bot's code, to tell a deployment from a plain restart:
    UPBOT_RELEASE when set, else the git commit, else a hash of the source files, since most
    bots have no release process and are just edited and restarted.
    """
    from_env = os.environ.get("UPBOT_RELEASE", "").strip()

    if from_env:
        return {"id": from_env[:100], "source": "env"}

    root = Path(directory) if directory else bot_directory()

    try:
        commit = git_commit(root)

        if commit:
            return {"id": commit[:12], "source": "git"}

        digest = source_hash(root)

        return {"id": digest, "source": "files"} if digest else None
    except Exception:
        return None


def bot_directory() -> Path:
    """
    The directory of the script that started the bot, rather than the working directory: a bot
    started by systemd or a panel often runs from / or from its host's home.
    """
    main = sys.modules.get("__main__")
    path = getattr(main, "__file__", None)

    if isinstance(path, str) and path:
        return Path(path).resolve().parent

    return Path.cwd()


def _read(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def git_commit(directory: Path) -> Optional[str]:
    """Reads the commit of HEAD from the .git directory, without the git binary."""
    current = directory.resolve()

    for _ in range(6):
        git = current / ".git"
        head = _read(git / "HEAD")

        if head is not None:
            head = head.strip()

            if not head.startswith("ref: "):
                return head if _SHA.match(head) else None

            ref = head[5:].strip()
            loose = _read(git / ref)

            if loose and _SHA.match(loose.strip()):
                return loose.strip()[:40]

            for line in (_read(git / "packed-refs") or "").splitlines():
                if line.endswith(f" {ref}"):
                    return line[:40]

            return None

        if current.parent == current:
            return None

        current = current.parent

    return None


def source_hash(directory: Path) -> Optional[str]:
    """Hash of the path and content of the bot's source files, outside virtualenvs and caches."""
    root = directory.resolve()
    files: list[Path] = []
    pending = [root]

    while pending and len(files) < MAX_FILES:
        current = pending.pop()

        try:
            entries = list(os.scandir(current))
        except OSError:
            continue

        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                skipped = entry.name in SKIPPED_DIRECTORIES or entry.name.startswith(".")

                # A virtualenv, whatever its name
                if not skipped and not (Path(entry.path) / "pyvenv.cfg").exists():
                    pending.append(Path(entry.path))
            elif entry.is_file(follow_symlinks=False) and entry.name.endswith(SOURCE_EXTENSIONS):
                files.append(Path(entry.path))

    if not files:
        return None

    digest = hashlib.sha1()

    for file in sorted(files):
        try:
            if file.stat().st_size > MAX_FILE_SIZE:
                continue

            content = file.read_bytes()
        except OSError:
            continue

        digest.update(file.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        digest.update(content)
        digest.update(b"\0")

    return digest.hexdigest()[:12]
