"""Security, MIME validation, and filename/path sanitization helpers."""

from __future__ import annotations

import os
import re
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import quote

_TOKEN_RE = re.compile(r"^[a-f0-9]{32}$")
_UNSAFE_FILENAME_RE = re.compile(r'[\x00-\x1f\x7f"<>:|?*\\/]+')
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+", re.IGNORECASE)


def generate_token() -> str:
    """Generate a cryptographically random 32-character lowercase hex token."""
    return secrets.token_hex(16)


def is_valid_token(token: str) -> bool:
    """Validate that an identifier is strictly a 32-character lowercase hex token."""
    return bool(_TOKEN_RE.match(token))


def detect_mime_type_bytes(header: bytes) -> str:
    """Detect the true MIME type from leading file magic bytes in memory."""
    if not header:
        return ""

    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp"
    if b"%PDF-" in header[:1024]:
        return "application/pdf"

    return "application/octet-stream"


def detect_mime_type(file_path: Path | str) -> str:
    """Detect the true MIME type from file magic bytes on disk.

    Never relies on client-supplied MIME headers or filename extensions.
    """
    path = Path(file_path)
    if not path.is_file():
        return ""

    try:
        with path.open("rb") as fh:
            header = fh.read(1024)
    except OSError:
        return ""

    return detect_mime_type_bytes(header)


def validate_bytes_mime(
    header: bytes,
    allowed_mime_types: dict[str, dict[str, str]],
) -> dict[str, str] | None:
    """Validate leading magic bytes against the configured allowed MIME map."""
    mime = detect_mime_type_bytes(header)
    if not mime or mime not in allowed_mime_types:
        return None

    meta = allowed_mime_types[mime]
    return {
        "mime": mime,
        "ext": meta["ext"],
        "category": meta["category"],
        "label": meta["label"],
    }


def validate_file_mime(
    file_path: Path | str,
    allowed_mime_types: dict[str, dict[str, str]],
) -> dict[str, str] | None:
    """Validate a file on disk against the configured allowed MIME map."""
    mime = detect_mime_type(file_path)
    if not mime or mime not in allowed_mime_types:
        return None

    meta = allowed_mime_types[mime]
    return {
        "mime": mime,
        "ext": meta["ext"],
        "category": meta["category"],
        "label": meta["label"],
    }


def sanitize_download_filename(original_name: str, target_extension: str) -> str:
    """Sanitize an original client filename for safe HTTP headers and ZIP entries."""
    normalized = original_name.replace("\\", "/")
    base = os.path.basename(normalized)
    base = _UNSAFE_FILENAME_RE.sub("-", base).strip(". \t\n\r\0\x0b")

    stem = Path(base).stem.strip(". \t\n\r\0\x0b") if base else ""
    if not stem:
        stem = "compressed-file"

    if len(stem) > 120:
        stem = stem[:120]

    safe_ext = _NON_ALNUM_RE.sub("", target_extension.lower()) or "bin"
    return f"{stem}.{safe_ext}"


def build_content_disposition(filename: str, inline: bool = False) -> str:
    """Build an RFC 6266 / RFC 5987 Content-Disposition header value."""
    disposition = "inline" if inline else "attachment"
    ascii_fallback = re.sub(r"[^\x20-\x7e]", "_", filename)
    ascii_fallback = ascii_fallback.replace('"', "_").replace("\\", "_")
    encoded = quote(filename, safe="")
    return f'{disposition}; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'


def is_path_inside(path: Path | str, base_directory: Path | str) -> bool:
    """Ensure a resolved path sits strictly inside an allowed base directory."""
    try:
        real_base = Path(base_directory).resolve(strict=True)
        real_path = Path(path).resolve(strict=True)
    except OSError:
        return False

    try:
        real_path.relative_to(real_base)
        return True
    except ValueError:
        return False
