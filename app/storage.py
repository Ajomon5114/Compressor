"""Storage directory management and automatic garbage collection."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from .security import is_path_inside, is_valid_token

PROTECTED_FILENAMES = frozenset({
    ".htaccess",
    "index.html",
    ".gitkeep",
    ".gc_last_run",
    "gs_caps.json",
    "gs_caps_py.json",
    "gs_bin_py.json",
})


def ensure_directories(paths: dict[str, Path]) -> None:
    """Create storage subdirectories if missing and ensure index.html guards exist."""
    for key in ("storage", "uploads", "compressed", "meta", "tmp"):
        directory = paths.get(key)
        if directory is None:
            continue
        directory.mkdir(parents=True, exist_ok=True)
        index_guard = directory / "index.html"
        if not index_guard.exists():
            try:
                index_guard.write_text(
                    "<!DOCTYPE html><title>Forbidden</title>403 Forbidden\n",
                    encoding="utf-8",
                )
            except OSError:
                pass


def save_metadata(token: str, meta: dict[str, Any], config: dict[str, Any]) -> bool:
    """Persist file processing metadata JSON atomically by validated token."""
    if not is_valid_token(token):
        return False

    meta_dir: Path = config["paths"]["meta"]
    meta_path = meta_dir / f"{token}.json"
    tmp_path = meta_dir / f"{token}.json.tmp"
    try:
        payload = json.dumps(meta, indent=2, ensure_ascii=False)
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, meta_path)
        return True
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def load_metadata(token: str, config: dict[str, Any]) -> dict[str, Any] | None:
    """Load file metadata JSON safely by validated token."""
    if not is_valid_token(token):
        return None

    meta_dir: Path = config["paths"]["meta"]
    meta_path = meta_dir / f"{token}.json"
    if not meta_path.is_file() or not is_path_inside(meta_path, meta_dir):
        return None

    try:
        decoded = json.loads(meta_path.read_text(encoding="utf-8"))
        return decoded if isinstance(decoded, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def run_garbage_collection(config: dict[str, Any], force: bool = False) -> int:
    """Delete temporary uploaded, compressed, metadata, and temp files older than TTL.

    Throttled to run at most once every 30 seconds unless ``force`` is True.
    """
    paths: dict[str, Path] = config["paths"]
    tmp_dir = paths.get("tmp")
    marker = tmp_dir / ".gc_last_run" if tmp_dir is not None else None
    now = time.time()

    if not force and marker is not None and marker.is_file():
        try:
            if (now - marker.stat().st_mtime) < 30:
                return 0
        except OSError:
            pass

    if marker is not None and tmp_dir is not None and tmp_dir.is_dir():
        try:
            marker.touch()
        except OSError:
            pass

    ttl = max(60, int(config.get("gc_ttl_seconds", 1200)))
    cutoff = now - ttl
    deleted_count = 0

    for key in ("uploads", "compressed", "meta", "tmp"):
        directory = paths.get(key)
        if directory is None or not directory.is_dir():
            continue

        try:
            entries = list(directory.iterdir())
        except OSError:
            continue

        for entry in entries:
            if entry.name in PROTECTED_FILENAMES or not entry.is_file():
                continue
            try:
                if entry.stat().st_mtime < cutoff:
                    entry.unlink(missing_ok=True)
                    deleted_count += 1
            except OSError:
                continue

    return deleted_count
