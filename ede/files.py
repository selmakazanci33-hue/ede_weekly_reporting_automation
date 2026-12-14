"""Private file helpers. POSIX permissions are applied where supported (macOS);
on Windows ``chmod`` only toggles read-only, so the user-profile ACL applies."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def _chmod(path: Path, mode: int) -> None:
    if os.name == "nt":
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _chmod(path, 0o700)
    return path


def make_private(path: Path) -> None:
    _chmod(path, 0o600)


def write_private_text(path: Path, text: str) -> Path:
    ensure_private_dir(path.parent)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    make_private(tmp)
    os.replace(tmp, path)
    return path


def write_private_json(path: Path, document: Any) -> Path:
    return write_private_text(path, json.dumps(document, indent=2, ensure_ascii=False, sort_keys=False) + "\n")
