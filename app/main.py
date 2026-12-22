"""FastAPI application for LightByte."""

from __future__ import annotations

import base64
import json
import os
import time
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.requests import ClientDisconnect

from .config import BASE_DIR, format_bytes, get_config
from .diagnostics import collect_diagnostics
from .image_compressor import (
    compress_image,
    compress_image_bytes,
    get_capabilities as get_image_capabilities,
)
from .pdf_compressor import compress_pdf, get_capabilities as get_pdf_capabilities
from .security import (
    build_content_disposition,
    detect_mime_type,
    detect_mime_type_bytes,
    generate_token,
    is_path_inside,
    is_valid_token,
    sanitize_download_filename,
    validate_bytes_mime,
    validate_file_mime,
)
from .storage import ensure_directories, load_metadata, run_garbage_collection

CONFIG = get_config()
TEMPLATES = Jinja2Templates(directory=str(BASE_DIR / "templates"))

_NO_CACHE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
}

_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
    'stroke="#4f46e5" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">'
    '<polyline points="4 14 10 14 10 20"/>'
    '<polyline points="20 10 14 10 14 4"/>'
    '<line x1="14" y1="10" x2="21" y2="3"/>'
    '<line x1="3" y1="21" x2="10" y2="14"/>'
    "</svg>"
)


def _json_error(message: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse(
        content={"ok": False, "error": message},
        status_code=status_code,
        headers=_NO_CACHE_HEADERS,
    )


def _asset_mtime(rel_path: str) -> int:
    path = BASE_DIR / rel_path
    try:
        return int(path.stat().st_mtime)
    except OSError:
        return 1


def _build_status_payload(config: dict[str, Any]) -> dict[str, Any]:
    image_caps = get_image_capabilities()
    pdf_caps = get_pdf_capabilities(config)
    max_bytes = int(config["max_file_size_bytes"])
    single_max = int(config["single_request_max_bytes"])
    chunk_bytes = int(config["chunk_size_bytes"])

    return {
        "ok": True,
        "app": {
            "name": config["app_name"],
            "version": config["version"],
        },
        "engines": {
            "image": image_caps,
            "pdf": pdf_caps,
            "zip_available": True,
            "fileinfo_available": True,
        },
        "limits": {
            "max_file_size_bytes": max_bytes,
            "max_file_size_human": format_bytes(max_bytes),
            "single_request_max_bytes": single_max,
            "chunk_size_bytes": chunk_bytes,
            "max_batch_files": int(config["max_batch_files"]),
            "gc_ttl_minutes": round(int(config["gc_ttl_seconds"]) / 60),
        },
        "presets": config["presets"],
        "allowed_extensions": ["jpg", "jpeg", "png", "webp", "pdf"],
    }


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_directories(CONFIG["paths"])
    run_garbage_collection(CONFIG, force=False)
    yield


app = FastAPI(title=CONFIG["app_name"], version=CONFIG["version"], lifespan=lifespan)

assets_dir = BASE_DIR / "assets"
if assets_dir.is_dir():
    app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")


@app.exception_handler(HTTPException)
async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    return _json_error(str(exc.detail), status_code=exc.status_code)


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> Response:
    return Response(
        content=_FAVICON_SVG,
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/", response_class=HTMLResponse)
@app.get("/index.php", response_class=HTMLResponse)
async def index_page(request: Request, background_tasks: BackgroundTasks) -> HTMLResponse:
    background_tasks.add_task(run_garbage_collection, CONFIG, False)
    initial_status = await run_in_threadpool(_build_status_payload, CONFIG)
    return TEMPLATES.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "app_name": CONFIG["app_name"],
            "initial_status": initial_status,
            "css_version": _asset_mtime("assets/style.css"),
            "js_version": _asset_mtime("assets/app.js"),
        },
    )


@app.get("/status")
@app.get("/status.php")
async def status_endpoint(background_tasks: BackgroundTasks) -> JSONResponse:
    background_tasks.add_task(run_garbage_collection, CONFIG, False)
    payload = await run_in_threadpool(_build_status_payload, CONFIG)
    return JSONResponse(content=payload, headers=_NO_CACHE_HEADERS)


@app.get("/diagnostics", response_model=None)
@app.get("/diagnostics.php", response_model=None)
async def diagnostics_endpoint(
    request: Request,
    background_tasks: BackgroundTasks,
    format: str = "",
) -> Response:
    ensure_directories(CONFIG["paths"])
    background_tasks.add_task(run_garbage_collection, CONFIG, False)
    diag = await run_in_threadpool(collect_diagnostics, CONFIG)
    if format.lower() == "json":
        return JSONResponse(
            content={"ok": True, "diagnostics": diag},
            headers=_NO_CACHE_HEADERS,
        )
    return TEMPLATES.TemplateResponse(
        request=request,
        name="diagnostics.html",
        context={
            "app_name": CONFIG["app_name"],
            "diag": diag,
            "css_version": _asset_mtime("assets/style.css"),
        },
    )


def _parse_optional_int(raw: Any, minimum: int, maximum: int) -> int | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        val = int(float(text))
    except ValueError:
        return None
    if val <= 0:
        return None
    return max(minimum, min(maximum, val))


def _parse_bool(raw: Any, default: bool) -> bool:
    if raw is None:
        return default
    return str(raw).strip().lower() in ("1", "true", "on", "yes")


async def _write_upload_to_path(upload: StarletteUploadFile, dest: Path, mode: str, max_bytes: int) -> int:
    """Stream an UploadFile to disk without buffering the whole payload in RAM."""
    written = 0
    with dest.open(mode) as out_fh:
        while True:
            chunk = await upload.read(262_144)
            if not chunk:
                break
            written += len(chunk)
            if written > max_bytes:
                raise OverflowError("Uploaded file exceeds size limit.")
            out_fh.write(chunk)
    return written


async def _read_single_upload(
    upload: StarletteUploadFile,
    dest_if_large: Path,
    in_memory_cap: int,
    max_bytes: int,
) -> tuple[bytes | None, Path | None, int]:
    """Read a single upload in memory when <= in_memory_cap, else spill to disk."""
    chunks: list[bytes] = []
    total = 0
    spilled_fh = None

    try:
        while True:
            chunk = await upload.read(262_144)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise OverflowError("Uploaded file exceeds size limit.")

            if spilled_fh is not None:
                spilled_fh.write(chunk)
            elif total <= in_memory_cap:
                chunks.append(chunk)
            else:
                dest_if_large.parent.mkdir(parents=True, exist_ok=True)
                spilled_fh = dest_if_large.open("wb")
                for prev in chunks:
                    spilled_fh.write(prev)
                chunks.clear()
                spilled_fh.write(chunk)
    except Exception:
        if spilled_fh is not None:
            spilled_fh.close()
            dest_if_large.unlink(missing_ok=True)
        raise

    if spilled_fh is not None:
        spilled_fh.close()
        return None, dest_if_large, total

    return b"".join(chunks), None, total


@app.post("/compress")
@app.post("/compress.php")
async def compress_endpoint(request: Request, background_tasks: BackgroundTasks) -> Response:
    request_start = time.perf_counter()
    background_tasks.add_task(run_garbage_collection, CONFIG, False)

    try:
        form = await request.form()
    except ClientDisconnect:
        return Response(status_code=499)

    upload_storage_path: Path | None = None
    output_storage_path: Path | None = None
    keep_part_on_exit = False
    source_bytes: bytes | None = None

    try:
        # Optional chunk abort cleanup
        if str(form.get("action") or "") == "abort_chunk":
            abort_id = str(form.get("upload_id") or "").strip()
            if is_valid_token(abort_id):
                part_path = CONFIG["paths"]["tmp"] / f"{abort_id}.part"
                part_path.unlink(missing_ok=True)
            return JSONResponse(content={"ok": True}, headers=_NO_CACHE_HEADERS)

        uploaded = form.get("file") or form.get("files")
        if not isinstance(uploaded, StarletteUploadFile):
            return _json_error("No file was received in the upload request.", status_code=400)

        original_name = uploaded.filename or "upload"
        effective_max_bytes = int(CONFIG["max_file_size_bytes"])

        try:
            total_chunks = int(form.get("total_chunks") or 1)
            chunk_index = int(form.get("chunk_index") or 0)
        except ValueError:
            return _json_error("Invalid chunk index or total chunk count.", status_code=400)

        upload_id = str(form.get("upload_id") or "").strip()
        is_chunked = total_chunks > 1

        if is_chunked:
            if not is_valid_token(upload_id):
                return _json_error("Invalid chunked upload identifier.", status_code=400)
            if total_chunks < 2 or total_chunks > 250 or chunk_index < 0 or chunk_index >= total_chunks:
                return _json_error("Invalid chunk index or total chunk count.", status_code=400)

            override_name = str(form.get("original_name") or "").strip()
            if override_name:
                original_name = override_name

            part_path = CONFIG["paths"]["tmp"] / f"{upload_id}.part"
            if chunk_index > 0 and not part_path.is_file():
                return _json_error("Upload session expired or missing prior chunk.", status_code=409)

            existing_size = 0 if chunk_index == 0 else part_path.stat().st_size
            remaining_cap = max(0, effective_max_bytes - existing_size)

            try:
                written = await _write_upload_to_path(
                    uploaded,
                    part_path,
                    "wb" if chunk_index == 0 else "ab",
                    remaining_cap,
                )
            except OverflowError:
                part_path.unlink(missing_ok=True)
                return _json_error(
                    f"Assembled file exceeds maximum allowed size of {format_bytes(effective_max_bytes)}.",
                    status_code=413,
                )

            if written <= 0:
                part_path.unlink(missing_ok=True)
                return _json_error("Uploaded file chunk is empty (0 bytes).", status_code=400)

            if chunk_index < total_chunks - 1:
                keep_part_on_exit = True
                return JSONResponse(
                    content={
                        "ok": True,
                        "chunk_received": chunk_index,
                        "total_chunks": total_chunks,
                    },
                    headers=_NO_CACHE_HEADERS,
                )

            token = upload_id
            upload_storage_path = part_path
        else:
            token = generate_token()
            spill_path = CONFIG["paths"]["tmp"] / f"{token}.src"
            in_memory_cap = min(32 * 1024 * 1024, effective_max_bytes)
            try:
                source_bytes, upload_storage_path, written = await _read_single_upload(
                    uploaded,
                    spill_path,
                    in_memory_cap,
                    effective_max_bytes,
                )
            except OverflowError:
                return _json_error(
                    f"File exceeds maximum allowed size of {format_bytes(effective_max_bytes)}.",
                    status_code=413,
                )
            except ClientDisconnect:
                return Response(status_code=499)

            if written <= 0:
                return _json_error("Uploaded file is empty (0 bytes).", status_code=400)

        # Strict server-side magic-byte MIME validation
        if source_bytes is not None:
            mime_info = validate_bytes_mime(source_bytes[:1024], CONFIG["allowed_mime_types"])
            if mime_info is None:
                detected = detect_mime_type_bytes(source_bytes[:1024])
                suffix = f" ({detected})" if detected and detected != "application/octet-stream" else ""
                return _json_error(
                    f"Unsupported or invalid file type{suffix}. Allowed: JPG, PNG, WebP, and PDF.",
                    status_code=415,
                )
        else:
            assert upload_storage_path is not None
            mime_info = validate_file_mime(upload_storage_path, CONFIG["allowed_mime_types"])
            if mime_info is None:
                detected = detect_mime_type(upload_storage_path)
                suffix = f" ({detected})" if detected and detected != "application/octet-stream" else ""
                return _json_error(
                    f"Unsupported or invalid file type{suffix}. Allowed: JPG, PNG, WebP, and PDF.",
                    status_code=415,
                )

        preset = str(form.get("preset") or "balanced")
        if preset not in CONFIG["presets"]:
            preset = "balanced"
        mode = str(form.get("mode") or "preset")
        preset_defaults = CONFIG["presets"][preset]

        raw_quality = form.get("quality")
        if mode == "custom" and raw_quality is not None and str(raw_quality).strip() != "":
            try:
                quality = int(float(str(raw_quality)))
            except ValueError:
                quality = int(preset_defaults["image_quality"])
        else:
            quality = int(preset_defaults["image_quality"])
        quality = max(int(CONFIG["image"]["min_quality"]), min(int(CONFIG["image"]["max_quality"]), quality))

        max_width = (
            _parse_optional_int(
                form.get("max_width"),
                int(CONFIG["image"]["min_dimension_px"]),
                int(CONFIG["image"]["max_dimension_px"]),
            )
            if mode == "custom"
            else None
        )
        max_height = (
            _parse_optional_int(
                form.get("max_height"),
                int(CONFIG["image"]["min_dimension_px"]),
                int(CONFIG["image"]["max_dimension_px"]),
            )
            if mode == "custom"
            else None
        )
        target_size_kb = (
            _parse_optional_int(form.get("target_size_kb"), 5, 50000)
            if mode == "custom"
            else None
        )
        pdf_dpi = (
            _parse_optional_int(
                form.get("pdf_dpi"),
                int(CONFIG["pdf"]["min_dpi"]),
                int(CONFIG["pdf"]["max_dpi"]),
            )
            if mode == "custom"
            else int(preset_defaults["pdf_dpi"])
        )
        if pdf_dpi is None:
            pdf_dpi = int(preset_defaults["pdf_dpi"])

        strip_metadata = _parse_bool(form.get("strip_metadata"), True)
        convert_to_webp = _parse_bool(form.get("convert_to_webp"), False)

        options = {
            "preset": preset,
            "mode": mode,
            "quality": quality,
            "max_width": max_width,
            "max_height": max_height,
            "target_size_kb": target_size_kb,
            "pdf_dpi": pdf_dpi,
            "strip_metadata": strip_metadata,
            "convert_to_webp": convert_to_webp,
        }

        try:
            if mime_info["category"] == "image":
                if source_bytes is not None:
                    result = await run_in_threadpool(
                        compress_image_bytes,
                        source_bytes,
                        mime_info["mime"],
                        mime_info["ext"],
                        options,
                        CONFIG,
                    )
                    source_bytes = None  # Free input buffer early
                else:
                    assert upload_storage_path is not None
                    dest_base = CONFIG["paths"]["tmp"] / f"{token}-out"
                    result = await run_in_threadpool(
                        compress_image,
                        upload_storage_path,
                        dest_base,
                        mime_info["mime"],
                        mime_info["ext"],
                        options,
                        CONFIG,
                    )
            else:
                if upload_storage_path is None:
                    assert source_bytes is not None
                    upload_storage_path = CONFIG["paths"]["tmp"] / f"{token}.src"
                    upload_storage_path.write_bytes(source_bytes)
                    source_bytes = None
                dest_path = CONFIG["paths"]["tmp"] / f"{token}-out.pdf"
                result = await run_in_threadpool(
                    compress_pdf,
                    upload_storage_path,
                    dest_path,
                    options,
                    CONFIG,
                )
        except Exception as exc:
            return _json_error(str(exc), status_code=422)

        if result.get("output_path") is not None:
            output_storage_path = Path(result["output_path"])
        out_bytes: bytes | None = result.get("output_bytes")

        original_size = int(result["original_size"])
        compressed_size = int(result["compressed_size"])
        saved_bytes = max(0, original_size - compressed_size)
        saved_percent = round((saved_bytes / original_size) * 100, 1) if original_size > 0 else 0.0
        kept_original = bool(result["kept_original"])
        download_name = sanitize_download_filename(original_name, str(result["output_ext"]))
        response_mode = str(form.get("response_mode") or "json")

        dimensions = (
            {
                "original_width": result["original_width"],
                "original_height": result["original_height"],
                "width": result["width"],
                "height": result["height"],
            }
            if mime_info["category"] == "image"
            else None
        )

        meta_payload: dict[str, Any] = {
            "ok": True,
            "id": token,
            "original_name": os.path.basename(original_name.replace("\\", "/")),
            "download_name": download_name,
            "category": mime_info["category"],
            "source_format": mime_info["ext"].upper(),
            "output_format": str(result["output_ext"]).upper(),
            "output_mime": str(result["output_mime"]),
            "original_size": original_size,
            "compressed_size": compressed_size,
            "original_size_human": format_bytes(original_size),
            "compressed_size_human": format_bytes(compressed_size),
            "saved_bytes": saved_bytes,
            "saved_bytes_human": format_bytes(saved_bytes),
            "saved_percent": saved_percent,
            "kept_original": kept_original,
            "engine": result["engine"],
            "elapsed_ms": round((time.perf_counter() - request_start) * 1000),
            "note": result.get("note"),
            "dimensions": dimensions,
        }

        if response_mode == "binary":
            encoded_meta = base64.b64encode(
                json.dumps(meta_payload, ensure_ascii=False).encode("utf-8")
            ).decode("ascii")

            headers = {
                **_NO_CACHE_HEADERS,
                "X-Compress-Meta": encoded_meta,
            }

            if kept_original:
                return Response(
                    content=b"",
                    media_type="application/octet-stream",
                    headers={**headers, "Content-Length": "0"},
                )

            if out_bytes is None:
                if output_storage_path is None or not output_storage_path.is_file():
                    return _json_error("Failed to locate compressed output.", status_code=500)
                out_bytes = output_storage_path.read_bytes()

            return Response(
                content=out_bytes,
                media_type=str(result["output_mime"]),
                headers={**headers, "Content-Length": str(len(out_bytes))},
            )

        # Standard JSON mode for API consumers
        data_base64: str | None = None
        if not kept_original:
            if out_bytes is None:
                if output_storage_path is None or not output_storage_path.is_file():
                    return _json_error("Failed to read compressed output.", status_code=500)
                out_bytes = output_storage_path.read_bytes()
            data_base64 = base64.b64encode(out_bytes).decode("ascii")

        meta_payload["data_base64"] = data_base64
        return JSONResponse(content=meta_payload, headers=_NO_CACHE_HEADERS)
    finally:
        await form.close()
        if not keep_part_on_exit and upload_storage_path is not None:
            upload_storage_path.unlink(missing_ok=True)
        if output_storage_path is not None:
            output_storage_path.unlink(missing_ok=True)


@app.get("/download")
@app.get("/download.php")
async def download_endpoint(id: str = "", variant: str = "compressed", inline: str = "0") -> Response:
    token = id.strip()
    if not is_valid_token(token):
        return Response(content="Invalid file identifier.", status_code=400, media_type="text/plain")

    meta = load_metadata(token, CONFIG)
    if meta is None:
        return Response(
            content="File not found or expired (temporary files are automatically deleted after 20 minutes).",
            status_code=404,
            media_type="text/plain",
        )

    if variant == "original":
        file_path = Path(str(meta.get("upload_path") or ""))
        base_dir = CONFIG["paths"]["uploads"]
        mime_type = str(meta.get("source_mime") or "application/octet-stream")
        filename = str(meta.get("original_name") or "original")
    else:
        file_path = Path(str(meta.get("compressed_path") or ""))
        base_dir = CONFIG["paths"]["compressed"]
        mime_type = str(meta.get("output_mime") or "application/octet-stream")
        filename = str(meta.get("download_name") or "compressed")

    if not file_path.is_file() or not is_path_inside(file_path, base_dir):
        return Response(
            content="Requested file is no longer available on disk.",
            status_code=404,
            media_type="text/plain",
        )

    safe_inline_mimes = {"image/jpeg", "image/pjpeg", "image/png", "image/webp"}
    serve_inline = inline == "1" and mime_type in safe_inline_mimes

    return FileResponse(
        path=file_path,
        media_type=mime_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": build_content_disposition(filename, serve_inline),
            "Cache-Control": "private, max-age=300",
        },
    )


@app.api_route("/download-zip", methods=["GET", "POST"])
@app.api_route("/download_zip.php", methods=["GET", "POST"])
async def download_zip_endpoint(request: Request) -> Response:
    raw_ids: list[str] = []
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type.lower():
        try:
            body = await request.json()
            if isinstance(body, dict) and isinstance(body.get("ids"), list):
                raw_ids = [str(item) for item in body["ids"]]
        except Exception:
            raw_ids = []
    elif request.method == "POST":
        form = await request.form()
        if "ids" in form:
            values = form.getlist("ids")
            for val in values:
                raw_ids.extend(str(val).split(","))
    elif "ids" in request.query_params:
        for val in request.query_params.getlist("ids"):
            raw_ids.extend(val.split(","))

    tokens: list[str] = []
    max_batch = int(CONFIG["max_batch_files"])
    for candidate in raw_ids:
        clean = candidate.strip()
        if is_valid_token(clean) and clean not in tokens:
            tokens.append(clean)
            if len(tokens) >= max_batch:
                break

    if not tokens:
        return _json_error("No valid file IDs were provided for ZIP packaging.", status_code=400)

    zip_token = generate_token()
    zip_path = CONFIG["paths"]["tmp"] / f"batch-{zip_token}.zip"

    added_count = 0
    used_names: set[str] = set()

    try:
        with zipfile.ZipFile(zip_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for token in tokens:
                meta = load_metadata(token, CONFIG)
                if meta is None:
                    continue
                file_path = Path(str(meta.get("compressed_path") or ""))
                if not file_path.is_file() or not is_path_inside(file_path, CONFIG["paths"]["compressed"]):
                    continue

                ext = str(meta.get("output_ext") or "bin")
                raw_entry = str(meta.get("download_name") or f"{token}.{ext}")
                entry_name = sanitize_download_filename(raw_entry, ext)

                final_name = entry_name
                if final_name.lower() in used_names:
                    stem = Path(entry_name).stem
                    suffix = Path(entry_name).suffix
                    counter = 2
                    while f"{stem} ({counter}){suffix}".lower() in used_names:
                        counter += 1
                    final_name = f"{stem} ({counter}){suffix}"

                used_names.add(final_name.lower())
                zf.write(file_path, arcname=final_name)
                added_count += 1

        if added_count == 0 or not zip_path.is_file():
            return _json_error(
                "None of the requested files are available anymore (files expire after 20 minutes).",
                status_code=404,
            )

        zip_bytes = zip_path.read_bytes()
        download_zip_name = f"compressed-files-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={
                **_NO_CACHE_HEADERS,
                "Content-Length": str(len(zip_bytes)),
                "Content-Disposition": build_content_disposition(download_zip_name, inline=False),
            },
        )
    finally:
        zip_path.unlink(missing_ok=True)
