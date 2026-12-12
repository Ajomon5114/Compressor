"""Application configuration for LightByte (Python/FastAPI)."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Any

IS_FROZEN = bool(getattr(sys, "frozen", False))
BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


def _resolve_storage_dir() -> Path:
    if IS_FROZEN:
        local_app = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
        return Path(local_app) / "LightByte" / "storage"
    return BASE_DIR / "storage"


def get_config() -> dict[str, Any]:
    """Return centralized application settings."""
    storage_dir = _resolve_storage_dir()
    return {
        "app_name": "LightByte",
        "version": "1.0.0-py",
        "base_dir": BASE_DIR,
        "paths": {
            "storage": storage_dir,
            "uploads": storage_dir / "uploads",
            "compressed": storage_dir / "compressed",
            "meta": storage_dir / "meta",
            "tmp": storage_dir / "tmp",
        },
        # Maximum age in seconds before temporary files are purged (20 minutes)
        "gc_ttl_seconds": 1200,
        # Maximum single file size enforced by the application (200 MB)
        "max_file_size_bytes": 200 * 1024 * 1024,
        # Maximum single HTTP request payload before client switches to chunking
        "single_request_max_bytes": 64 * 1024 * 1024,
        # Chunk size for large uploads (32 MB on local desktop app, 4 MB for cloud/mobile)
        "chunk_size_bytes": (32 if IS_FROZEN else 4) * 1024 * 1024,
        # Maximum number of files accepted in a single batch ZIP request
        "max_batch_files": 50,
        # Allowed MIME types mapped to canonical extensions and media categories
        "allowed_mime_types": {
            "image/jpeg": {"ext": "jpg", "category": "image", "label": "JPEG"},
            "image/pjpeg": {"ext": "jpg", "category": "image", "label": "JPEG"},
            "image/png": {"ext": "png", "category": "image", "label": "PNG"},
            "image/webp": {"ext": "webp", "category": "image", "label": "WebP"},
            "application/pdf": {"ext": "pdf", "category": "pdf", "label": "PDF"},
        },
        # Ghostscript & PDF time-budget configuration
        "ghostscript_binary": os.environ.get("GHOSTSCRIPT_BINARY", ""),
        "ghostscript_timeout_seconds": int(os.environ.get("GHOSTSCRIPT_TIMEOUT", "45")),
        "pdf_time_budget_seconds": float(os.environ.get("PDF_TIME_BUDGET", "45")),
        # Compression presets
        "presets": {
            "low": {
                "label": "Low Compression (High Quality)",
                "image_quality": 80,
                "pdf_setting": "/printer",
                "pdf_dpi": 200,
            },
            "balanced": {
                "label": "Balanced (Recommended)",
                "image_quality": 68,
                "pdf_setting": "/ebook",
                "pdf_dpi": 120,
            },
            "maximum": {
                "label": "Maximum Compression (Smallest Size)",
                "image_quality": 45,
                "pdf_setting": "/screen",
                "pdf_dpi": 72,
            },
        },
        # Image defaults & bounds
        "image": {
            "min_quality": 10,
            "max_quality": 95,
            "max_dimension_px": 12000,
            "min_dimension_px": 16,
            "target_kb_iterations": 8,
        },
        # PDF bounds
        "pdf": {
            "min_dpi": 72,
            "max_dpi": 300,
        },
    }


def format_bytes(num_bytes: int) -> str:
    """Format a byte count into a human-readable string (e.g. '4.82 MB')."""
    if num_bytes <= 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB")
    power = 0
    value = float(num_bytes)
    while value >= 1024.0 and power < len(units) - 1:
        value /= 1024.0
        power += 1
    if power == 0:
        return f"{int(value)} B"
    decimals = 0 if value >= 100 else (1 if value >= 10 else 2)
    return f"{value:.{decimals}f} {units[power]}"
