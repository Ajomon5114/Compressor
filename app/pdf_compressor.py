"""PDF Compression Engine powered by PyMuPDF, PyPDF+Pillow, and Ghostscript."""

from __future__ import annotations

import glob
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

_CACHED_GS_CAPS: dict[str, Any] | None = None
_VERSION_RE = re.compile(r"\b(\d+\.\d+(?:\.\d+)?)\b")


def _check_pymupdf_available() -> bool:
    return importlib.util.find_spec("pymupdf") is not None


def _check_pypdf_available() -> bool:
    return importlib.util.find_spec("pypdf") is not None


def _probe_ghostscript_version(binary: str) -> str | None:
    """Run ``<binary> --version`` safely via subprocess to confirm Ghostscript works."""
    if ("/" in binary or "\\" in binary) and not Path(binary).is_file():
        return None

    resolved = shutil.which(binary) if ("/" not in binary and "\\" not in binary) else binary
    if not resolved:
        return None

    try:
        proc = subprocess.run(
            [resolved, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    if proc.returncode == 0:
        match = _VERSION_RE.search(proc.stdout.strip())
        if match:
            return match.group(1)
    return None


def _find_ghostscript_binary(config: dict[str, Any], probe_version: bool = True) -> tuple[str | None, str | None]:
    """Locate Ghostscript executable across config, standard OS paths, and PATH."""
    candidates: list[str] = []

    configured = str(config.get("ghostscript_binary") or "").strip()
    if configured:
        candidates.append(configured)

    if platform.system() == "Windows":
        for pattern in (
            r"C:\Program Files\gs\gs*\bin\gswin64c.exe",
            r"C:\Program Files (x86)\gs\gs*\bin\gswin32c.exe",
        ):
            matches = sorted(glob.glob(pattern), reverse=True)
            candidates.extend(matches)
        candidates.extend(["gswin64c", "gswin32c"])
    else:
        candidates.extend(["/usr/bin/gs", "/usr/local/bin/gs", "/opt/homebrew/bin/gs", "gs"])

    for candidate in candidates:
        if "/" in candidate or "\\" in candidate:
            if not Path(candidate).is_file():
                continue
            resolved = candidate
        else:
            resolved = shutil.which(candidate)
            if not resolved:
                continue

        if not probe_version:
            return resolved, None

        version = _probe_ghostscript_version(resolved)
        if version is not None:
            return resolved, version

    return None, None


def _detect_ghostscript_cached(config: dict[str, Any], probe_version: bool = False) -> tuple[str | None, str | None]:
    """Detect Ghostscript once and cache its path/version for 10 minutes."""
    global _CACHED_GS_CAPS
    configured_bin = str(config.get("ghostscript_binary") or "").strip()

    if _CACHED_GS_CAPS is not None and _CACHED_GS_CAPS.get("configured_bin") == configured_bin:
        if not probe_version or _CACHED_GS_CAPS.get("version") is not None or _CACHED_GS_CAPS.get("path") is None:
            return _CACHED_GS_CAPS.get("path"), _CACHED_GS_CAPS.get("version")

    tmp_dir: Path | None = config.get("paths", {}).get("tmp")
    cache_file = (tmp_dir / "gs_bin_py.json") if tmp_dir is not None else None

    if cache_file is not None and cache_file.is_file():
        try:
            if (time.time() - cache_file.stat().st_mtime) < 600:
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                if isinstance(cached, dict) and cached.get("configured_bin") == configured_bin:
                    cached_path = cached.get("path")
                    if cached_path is None or Path(cached_path).is_file() or shutil.which(cached_path):
                        if not probe_version or cached.get("version") is not None or cached_path is None:
                            _CACHED_GS_CAPS = cached
                            return cached_path, cached.get("version")
        except (OSError, json.JSONDecodeError):
            pass

    gs_path, gs_version = _find_ghostscript_binary(config, probe_version=probe_version)
    info = {"configured_bin": configured_bin, "path": gs_path, "version": gs_version}
    _CACHED_GS_CAPS = info
    if cache_file is not None:
        try:
            cache_file.write_text(json.dumps(info), encoding="utf-8")
        except OSError:
            pass
    return gs_path, gs_version


def get_capabilities(config: dict[str, Any], probe_version: bool = False) -> dict[str, Any]:
    """Detect fastest available PDF compression engine (PyMuPDF > PyPDF > Ghostscript)."""
    pymupdf_ok = _check_pymupdf_available()
    pypdf_ok = _check_pypdf_available()
    gs_path, gs_version = _detect_ghostscript_cached(config, probe_version=probe_version)

    if pymupdf_ok:
        engine = "pymupdf"
    elif pypdf_ok:
        engine = "pypdf"
    elif gs_path is not None:
        engine = "ghostscript"
    else:
        engine = "none"

    available = engine != "none"
    notice = None
    if not available:
        notice = (
            "PDF compression is currently unavailable because neither PyMuPDF, PyPDF, nor Ghostscript "
            "was detected. Image compression remains fully operational."
        )

    return {
        "available": available,
        "engine": engine,
        "proc_open_enabled": True,
        "ghostscript_path": gs_path,
        "ghostscript_version": gs_version,
        "pymupdf_pdf": pymupdf_ok,
        "pypdf_pdf": pypdf_ok,
        "notice": notice,
    }


def _validate_pdf_file(source_path: Path) -> None:
    """Validate that the file starts with a valid %PDF- header."""
    try:
        with source_path.open("rb") as fh:
            header = fh.read(1024)
    except OSError as exc:
        raise RuntimeError("Unable to read uploaded PDF file.") from exc

    if b"%PDF-" not in header:
        raise RuntimeError("Invalid or corrupted PDF file (missing %PDF- header).")


def _run_ghostscript(
    gs_binary: str,
    source_path: Path,
    dest_path: Path,
    pdf_setting: str,
    dpi: int,
    timeout_seconds: int,
) -> None:
    """Execute Ghostscript safely via subprocess.run without shell interpolation."""
    cpu_count = os.cpu_count() or 1
    threads = 1 if cpu_count <= 2 else min(4, cpu_count // 2)

    command = [
        gs_binary,
        "-sDEVICE=pdfwrite",
        "-dCompatibilityLevel=1.4",
        f"-dPDFSETTINGS={pdf_setting}",
        "-dNOPAUSE",
        "-dQUIET",
        "-dBATCH",
        "-dSAFER",
        "-dFastWebView=false",
        "-dDoThumbnails=false",
        "-dCreateJobTicket=false",
        "-dCompressPages=true",
        "-dUseFlateCompression=true",
        f"-dNumRenderingThreads={threads}",
        "-dBufferSpace=33554432",
        "-dDetectDuplicateImages=true",
        "-dCompressFonts=true",
        "-dSubsetFonts=true",
        "-dDownsampleColorImages=true",
        "-dColorImageDownsampleType=/Bicubic",
        "-dColorImageDownsampleThreshold=1.0",
        f"-dColorImageResolution={dpi}",
        "-dDownsampleGrayImages=true",
        "-dGrayImageDownsampleType=/Bicubic",
        "-dGrayImageDownsampleThreshold=1.0",
        f"-dGrayImageResolution={dpi}",
        "-dDownsampleMonoImages=true",
        "-dMonoImageDownsampleType=/Subsample",
        "-dMonoImageDownsampleThreshold=1.0",
        f"-dMonoImageResolution={dpi}",
        *(
            [
                "-dAutoFilterColorImages=false",
                "-dColorImageFilter=/DCTEncode",
                "-dAutoFilterGrayImages=false",
                "-dGrayImageFilter=/DCTEncode",
            ]
            if dpi <= 140 or pdf_setting in ("/ebook", "/screen")
            else []
        ),
        f"-sOutputFile={dest_path}",
        str(source_path),
    ]

    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        dest_path.unlink(missing_ok=True)
        raise RuntimeError("PDF compression timed out while running Ghostscript.") from exc
    except OSError as exc:
        dest_path.unlink(missing_ok=True)
        raise RuntimeError("Failed to start Ghostscript process.") from exc

    combined = f"{proc.stderr}\n{proc.stdout}".strip()
    lower = combined.lower()

    if "requires a password" in lower or "password" in lower or "encrypted" in lower:
        dest_path.unlink(missing_ok=True)
        raise RuntimeError(
            "This PDF is password-protected and cannot be compressed without its open password."
        )

    if proc.returncode != 0 or "couldn't initialise file" in lower:
        dest_path.unlink(missing_ok=True)
        if "error" in lower or "unable to open" in lower:
            raise RuntimeError(
                "Corrupted or unreadable PDF: Ghostscript could not process this document."
            )
        raise RuntimeError(f"Ghostscript exited with an error (code {proc.returncode}).")


def _compress_pdf_with_pymupdf(source_path: Path, dest_path: Path, dpi: int) -> None:
    """Fast PDF optimization using PyMuPDF + in-place JPEG xref recompression."""
    import io
    from PIL import Image
    import pymupdf

    if dpi <= 90:
        quality = 40
    elif dpi <= 170:
        quality = 58
    else:
        quality = 75

    try:
        doc = pymupdf.open(source_path)
    except Exception as exc:
        raise RuntimeError(f"Corrupted or unreadable PDF: {exc}") from exc

    try:
        if doc.needs_pass:
            raise RuntimeError(
                "This PDF is password-protected and cannot be compressed without its open password."
            )
        if hasattr(doc, "scrub"):
            try:
                doc.scrub(
                    attached_files=False,
                    clean_pages=False,
                    embedded_files=False,
                    hidden_text=False,
                    javascript=False,
                    metadata=True,
                    redactions=False,
                    remove_links=False,
                    reset_fields=False,
                    reset_responses=False,
                    thumbnails=True,
                    xml_metadata=True,
                )
            except Exception:
                pass
        if hasattr(doc, "rewrite_images"):
            dpi_target = max(60, round(dpi * 0.85))
            dpi_threshold = max(dpi, dpi_target + 10)
            doc.rewrite_images(dpi_threshold=dpi_threshold, dpi_target=dpi_target, quality=quality)

        # Second fast pass: re-encode any remaining opaque >=20KB images at native resolution
        seen_xrefs: set[int] = set()
        for page in doc:
            for info in page.get_images(full=True):
                xref, smask = info[0], info[1]
                if xref in seen_xrefs or smask:
                    continue
                seen_xrefs.add(xref)
                try:
                    ext = doc.extract_image(xref)
                    raw = ext.get("image") or b""
                    if len(raw) < 4096:
                        continue
                    with Image.open(io.BytesIO(raw)) as pil_im:
                        if pil_im.mode == "1":
                            continue
                        working = pil_im
                        if working.mode in ("RGBA", "LA", "PA"):
                            rgba = working.convert("RGBA")
                            bg = Image.new("RGB", rgba.size, (255, 255, 255))
                            bg.paste(rgba, mask=rgba.split()[3])
                            working = bg
                        elif working.mode not in ("RGB", "L"):
                            working = working.convert("RGB")
                        buf = io.BytesIO()
                        working.save(buf, format="JPEG", quality=quality, optimize=True, subsampling="4:2:0")
                        jb = buf.getvalue()
                    if len(jb) < len(raw) * 0.90:
                        cs = "/DeviceGray" if working.mode == "L" else "/DeviceRGB"
                        doc.xref_set_key(xref, "Filter", "/DCTDecode")
                        doc.xref_set_key(xref, "ColorSpace", cs)
                        doc.xref_set_key(xref, "BitsPerComponent", "8")
                        doc.xref_set_key(xref, "Width", str(working.width))
                        doc.xref_set_key(xref, "Height", str(working.height))
                        doc.xref_set_key(xref, "DecodeParms", "null")
                        doc.xref_set_key(xref, "Decode", "null")
                        doc.update_stream(xref, jb, compress=False)
                except Exception:
                    continue

        doc.save(dest_path, garbage=4, deflate=True, clean=False)
    except RuntimeError:
        dest_path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        dest_path.unlink(missing_ok=True)
        raise RuntimeError(f"PyMuPDF PDF compression failed: {exc}") from exc
    finally:
        doc.close()


def _compress_pdf_with_pypdf(
    source_path: Path,
    dest_path: Path,
    dpi: int,
    time_budget_seconds: float = 35.0,
) -> None:
    """Fast lightweight PDF optimization using PyPDF + direct EncodedStreamObject JPEG replacement."""
    import io
    import logging
    from PIL import Image
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import EncodedStreamObject, NameObject, NumberObject

    logging.getLogger("pypdf").setLevel(logging.ERROR)

    started = time.monotonic()

    if dpi <= 90:
        max_side, jpeg_quality = 800, 40
    elif dpi <= 170:
        max_side, jpeg_quality = 1200, 58
    else:
        max_side, jpeg_quality = 1800, 75

    try:
        reader = PdfReader(str(source_path))
        if reader.is_encrypted:
            try:
                if reader.decrypt("") == 0:
                    raise RuntimeError(
                        "This PDF is password-protected and cannot be compressed without its open password."
                    )
            except RuntimeError:
                raise
            except Exception as exc:
                raise RuntimeError(
                    "This PDF is password-protected and cannot be compressed without its open password."
                ) from exc

        writer = PdfWriter(clone_from=reader)
        seen_refs: set[tuple[int, int]] = set()
        replaced_any = False

        for page in writer.pages:
            if (time.monotonic() - started) >= time_budget_seconds:
                break

            try:
                xobjects = None
                resources = page.get("/Resources")
                if resources is not None:
                    res_obj = resources.get_object()
                    if isinstance(res_obj, dict) and "/XObject" in res_obj:
                        xobj_candidate = res_obj["/XObject"]
                        xobjects = xobj_candidate.get_object() if hasattr(xobj_candidate, "get_object") else xobj_candidate
                image_keys = page.images.keys()
            except Exception:
                continue

            for key in image_keys:
                if (time.monotonic() - started) >= time_budget_seconds:
                    break

                # Skip duplicate top-level XObject references BEFORE decoding image pixels
                if isinstance(key, str) and xobjects is not None and hasattr(xobjects, "raw_get"):
                    try:
                        raw_ref = xobjects.raw_get(key)
                        if hasattr(raw_ref, "idnum"):
                            ref_key = (raw_ref.idnum, raw_ref.generation)
                            if ref_key in seen_refs:
                                continue
                    except Exception:
                        pass

                try:
                    img_file = page.images[key]
                except Exception:
                    continue

                ref = getattr(img_file, "indirect_reference", None)
                if ref is not None:
                    ref_key = (ref.idnum, ref.generation)
                    if ref_key in seen_refs:
                        continue
                    seen_refs.add(ref_key)

                try:
                    orig_stream_len = len(getattr(img_file, "data", b"") or b"")
                    if 0 < orig_stream_len < 4096:
                        continue

                    pil_img = img_file.image
                    if pil_img is None or pil_img.mode == "1":
                        continue

                    w, h = pil_img.size
                    needs_resize = max(w, h) > max_side
                    # Skip re-encoding images that are already ultra-compact and within bounds
                    if not needs_resize and orig_stream_len > 0 and (orig_stream_len / max(1, w * h)) <= 0.04:
                        continue

                    working = pil_img
                    if working.mode in ("RGBA", "LA", "PA"):
                        rgba = working.convert("RGBA")
                        bg = Image.new("RGB", rgba.size, (255, 255, 255))
                        bg.paste(rgba, mask=rgba.split()[3])
                        working = bg
                    elif working.mode not in ("RGB", "L"):
                        working = working.convert("RGB")

                    if needs_resize:
                        scale = max_side / max(w, h)
                        working = working.resize(
                            (max(1, round(w * scale)), max(1, round(h * scale))),
                            Image.Resampling.BILINEAR,
                        )

                    stream_obj = ref.get_object() if ref is not None else None
                    has_mask = (
                        stream_obj is not None
                        and (NameObject("/SMask") in stream_obj or NameObject("/Mask") in stream_obj)
                    )

                    if (
                        ref is not None
                        and not has_mask
                        and 0 < ref.idnum <= len(writer._objects)
                    ):
                        buf = io.BytesIO()
                        working.save(buf, format="JPEG", quality=jpeg_quality, optimize=True, subsampling="4:2:0")
                        jpeg_bytes = buf.getvalue()
                        if orig_stream_len == 0 or len(jpeg_bytes) < orig_stream_len:
                            cs = "/DeviceGray" if working.mode == "L" else "/DeviceRGB"
                            new_stream = EncodedStreamObject()
                            new_stream[NameObject("/Type")] = NameObject("/XObject")
                            new_stream[NameObject("/Subtype")] = NameObject("/Image")
                            new_stream[NameObject("/Width")] = NumberObject(working.width)
                            new_stream[NameObject("/Height")] = NumberObject(working.height)
                            new_stream[NameObject("/ColorSpace")] = NameObject(cs)
                            new_stream[NameObject("/BitsPerComponent")] = NumberObject(8)
                            new_stream[NameObject("/Filter")] = NameObject("/DCTDecode")
                            new_stream._data = jpeg_bytes
                            new_stream.indirect_reference = ref
                            writer._objects[ref.idnum - 1] = new_stream
                            replaced_any = True
                    else:
                        img_file.replace(working, quality=jpeg_quality)
                        replaced_any = True
                except Exception:
                    continue

        if replaced_any and (time.monotonic() - started) < min(25.0, time_budget_seconds):
            writer.compress_identical_objects(remove_duplicates=True, remove_unreferenced=False)
        with dest_path.open("wb") as out_fh:
            writer.write(out_fh)
    except RuntimeError:
        dest_path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        dest_path.unlink(missing_ok=True)
        raise RuntimeError(f"PyPDF compression failed: {exc}") from exc


def compress_pdf(
    source_path: Path,
    dest_path: Path,
    options: dict[str, Any],
    config: dict[str, Any],
) -> dict[str, Any]:
    """Compress a PDF file using the fastest available engine."""
    caps = get_capabilities(config)
    if not caps["available"]:
        raise RuntimeError(caps.get("notice") or "PDF compression is not available on this server.")

    if not source_path.is_file():
        raise RuntimeError("Uploaded PDF file is empty or unreadable.")

    original_size = source_path.stat().st_size
    if original_size <= 0:
        raise RuntimeError("Uploaded PDF file is empty or unreadable.")

    _validate_pdf_file(source_path)

    preset_key = str(options.get("preset") or "balanced")
    preset_cfg = config["presets"].get(preset_key, config["presets"]["balanced"])

    pdf_setting = preset_cfg["pdf_setting"]
    if pdf_setting not in ("/printer", "/ebook", "/screen", "/prepress"):
        pdf_setting = "/ebook"

    raw_dpi = options.get("pdf_dpi")
    dpi = int(raw_dpi) if raw_dpi else int(preset_cfg["pdf_dpi"])
    dpi = max(int(config["pdf"]["min_dpi"]), min(int(config["pdf"]["max_dpi"]), dpi))

    engine_used = caps["engine"]
    if engine_used == "pymupdf":
        _compress_pdf_with_pymupdf(source_path, dest_path, dpi)
    elif engine_used == "pypdf":
        try:
            _compress_pdf_with_pypdf(
                source_path,
                dest_path,
                dpi,
                float(config.get("pdf_time_budget_seconds", 45.0)),
            )
        except RuntimeError as exc:
            # If encrypted, surface immediately; otherwise fall back to Ghostscript if available
            if "password-protected" in str(exc).lower() or not caps.get("ghostscript_path"):
                raise
            engine_used = "ghostscript"
            _run_ghostscript(
                caps["ghostscript_path"],
                source_path,
                dest_path,
                pdf_setting,
                dpi,
                int(config.get("ghostscript_timeout_seconds", 45)),
            )
    else:
        _run_ghostscript(
            caps["ghostscript_path"],
            source_path,
            dest_path,
            pdf_setting,
            dpi,
            int(config.get("ghostscript_timeout_seconds", 45)),
        )

    compressed_size = dest_path.stat().st_size if dest_path.is_file() else 0

    # Smart hybrid booster: if PyMuPDF/PyPDF saved < 25% on a PDF <= 6 MB (e.g. font/vector/mask-heavy
    # certificates) and Ghostscript is available, run a bounded Ghostscript pass and keep whichever is smaller.
    if (
        engine_used in ("pymupdf", "pypdf")
        and caps.get("ghostscript_path")
        and original_size <= 6 * 1024 * 1024
        and (compressed_size <= 0 or compressed_size > original_size * 0.75)
    ):
        gs_tmp = dest_path.with_suffix(".gs.pdf")
        try:
            _run_ghostscript(
                caps["ghostscript_path"],
                source_path,
                gs_tmp,
                pdf_setting,
                dpi,
                min(20, int(config.get("ghostscript_timeout_seconds", 45))),
            )
            if gs_tmp.is_file():
                gs_size = gs_tmp.stat().st_size
                if 0 < gs_size < (compressed_size if compressed_size > 0 else original_size):
                    os.replace(gs_tmp, dest_path)
                    compressed_size = gs_size
                    engine_used = f"{engine_used}+ghostscript"
        except Exception:
            pass
        finally:
            gs_tmp.unlink(missing_ok=True)

    if compressed_size <= 0:
        dest_path.unlink(missing_ok=True)
        raise RuntimeError("PDF compression failed to produce a valid output file.")

    # Automatically keep original if compression does not reduce file size
    if compressed_size >= original_size:
        dest_path.unlink(missing_ok=True)
        shutil.copy2(source_path, dest_path)

        return {
            "engine": engine_used,
            "output_path": dest_path,
            "output_ext": "pdf",
            "output_mime": "application/pdf",
            "original_size": original_size,
            "compressed_size": original_size,
            "kept_original": True,
            "dpi_used": dpi,
            "pdf_setting": pdf_setting,
            "note": "Original kept (already optimal — compressed output was larger).",
        }

    return {
        "engine": engine_used,
        "output_path": dest_path,
        "output_ext": "pdf",
        "output_mime": "application/pdf",
        "original_size": original_size,
        "compressed_size": compressed_size,
        "kept_original": False,
        "dpi_used": dpi,
        "pdf_setting": pdf_setting,
        "note": None,
    }
