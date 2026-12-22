"""Server environment diagnostics collector."""

from __future__ import annotations

import os
import platform
import sys
import zipfile
from pathlib import Path
from typing import Any

from .config import format_bytes
from .image_compressor import get_capabilities as get_image_capabilities
from .pdf_compressor import get_capabilities as get_pdf_capabilities


def collect_diagnostics(config: dict[str, Any]) -> dict[str, Any]:
    """Gather comprehensive Python runtime, engine, and storage capability metrics."""
    image_caps = get_image_capabilities()
    pdf_caps = get_pdf_capabilities(config, probe_version=True)

    try:
        import PIL
        pillow_version = getattr(PIL, "__version__", "Installed")
    except ImportError:
        pillow_version = None

    try:
        import pymupdf
        pymupdf_version = getattr(pymupdf, "__version__", "Installed")
    except ImportError:
        pymupdf_version = None

    try:
        import pypdf
        pypdf_version = getattr(pypdf, "__version__", "Installed")
    except ImportError:
        pypdf_version = None

    storage_checks: dict[str, dict[str, Any]] = {}
    for key in ("storage", "uploads", "compressed", "meta", "tmp"):
        directory: Path = config["paths"][key]
        storage_checks[key] = {
            "path": str(directory),
            "exists": directory.is_dir(),
            "writable": directory.is_dir() and os.access(directory, os.W_OK),
        }

    max_bytes = int(config.get("max_file_size_bytes", 200 * 1024 * 1024))
    single_req_max = int(config.get("single_request_max_bytes", 64 * 1024 * 1024))
    chunk_bytes = int(config.get("chunk_size_bytes", 8 * 1024 * 1024))

    return {
        "python": {
            "version": platform.python_version(),
            "implementation": platform.python_implementation(),
            "meets_minimum": sys.version_info >= (3, 10),
            "os_family": platform.system(),
            "executable": sys.executable,
        },
        "packages": {
            "pillow": {
                "loaded": image_caps["pillow"],
                "version": pillow_version,
                "jpeg": image_caps.get("jpeg", False),
                "png": image_caps.get("png", False),
                "webp": image_caps.get("webp_supported", False),
            },
            "pymupdf": {
                "loaded": pymupdf_version is not None,
                "version": pymupdf_version,
            },
            "pypdf": {
                "loaded": pypdf_version is not None,
                "version": pypdf_version,
            },
            "zipfile": {
                "loaded": hasattr(zipfile, "ZipFile"),
            },
            "magic_bytes": {
                "loaded": True,
            },
        },
        "engines": {
            "image": image_caps,
            "pdf": pdf_caps,
        },
        "limits": {
            "effective_max_bytes": max_bytes,
            "effective_max_human": format_bytes(max_bytes),
            "single_request_max_bytes": single_req_max,
            "single_request_max_human": format_bytes(single_req_max),
            "chunk_size_bytes": chunk_bytes,
            "chunk_size_human": format_bytes(chunk_bytes),
            "max_batch_files": int(config.get("max_batch_files", 50)),
            "gc_ttl_minutes": round(int(config.get("gc_ttl_seconds", 1200)) / 60),
        },
        "storage": {
            "directories": storage_checks,
        },
    }
