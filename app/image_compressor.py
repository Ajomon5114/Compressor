"""High-speed Image Compression Engine powered by Pillow.

Supports JPEG, PNG, and WebP, optional WebP conversion, libjpeg DCT draft
pre-scaling, proportional LANCZOS resizing, EXIF auto-orientation & metadata
stripping, fast in-memory compression without disk roundtrips, FASTOCTREE PNG
quantization, and iterative target file-size (KB) optimization.
"""

from __future__ import annotations

import io
import shutil
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, features

from .config import format_bytes


def get_capabilities() -> dict[str, Any]:
    """Detect Pillow image compression and format capabilities."""
    jpeg_ok = bool(features.check("jpg"))
    png_ok = True
    webp_ok = bool(features.check("webp"))

    notice = None
    if not webp_ok:
        notice = "Pillow is active without WebP support; WebP conversion/uploads are disabled."

    return {
        "available": True,
        "engine": "pillow",
        "pillow": True,
        "jpeg": jpeg_ok,
        "png": png_ok,
        "webp_supported": webp_ok,
        "notice": notice,
    }


def compute_target_dimensions(
    orig_w: int,
    orig_h: int,
    max_w: int | None,
    max_h: int | None,
) -> tuple[int, int]:
    """Compute proportional target dimensions within optional bounds without upscaling."""
    if max_w is None and max_h is None:
        return orig_w, orig_h

    scale_w = (max_w / orig_w) if (max_w is not None and orig_w > max_w) else 1.0
    scale_h = (max_h / orig_h) if (max_h is not None and orig_h > max_h) else 1.0
    scale = min(scale_w, scale_h)

    if scale >= 1.0:
        return orig_w, orig_h

    return max(1, round(orig_w * scale)), max(1, round(orig_h * scale))


def _prepare_image_mode(img: Image.Image, target_format: str) -> Image.Image:
    """Normalize image color mode for the target output format."""
    has_alpha = (
        img.mode in ("RGBA", "LA", "PA")
        or (img.mode == "P" and "transparency" in img.info)
    )

    if target_format == "jpg":
        if has_alpha:
            rgba = img.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.split()[3])
            return background
        if img.mode != "RGB":
            return img.convert("RGB")
        return img

    if has_alpha:
        return img.convert("RGBA") if img.mode != "RGBA" else img
    if img.mode not in ("RGB", "L", "P"):
        return img.convert("RGB")
    return img


def _quantize_for_png(img: Image.Image, colors: int) -> Image.Image:
    """Quantize an RGB or RGBA image using FASTOCTREE (~19x faster than MEDIANCUT)."""
    colors = max(16, min(256, colors))
    if img.mode == "RGBA":
        return img.quantize(colors=colors, method=Image.Quantize.FASTOCTREE)
    rgb = img.convert("RGB") if img.mode != "RGB" else img
    return rgb.quantize(colors=colors, method=Image.Quantize.FASTOCTREE)


def _encode_image_bytes(
    img: Image.Image,
    target_format: str,
    quality: int,
    metadata_kwargs: dict[str, Any],
    palette_quantize: bool = False,
    fast_probe: bool = False,
) -> bytes:
    """Encode a Pillow image into bytes with speed/size tuned parameters."""
    buf = io.BytesIO()

    if target_format == "jpg":
        save_kwargs: dict[str, Any] = {
            "format": "JPEG",
            "quality": quality,
            "optimize": not fast_probe,
            "progressive": (not fast_probe) and quality > 60,
            "subsampling": "4:2:0",
        }
        save_kwargs.update(metadata_kwargs)
        img.save(buf, **save_kwargs)
        return buf.getvalue()

    if target_format == "webp":
        save_kwargs = {
            "format": "WEBP",
            "quality": quality,
            # method=1 gives fast encoding on shared/cloud CPUs; method=0 for probes
            "method": 0 if fast_probe else 1,
        }
        save_kwargs.update(metadata_kwargs)
        img.save(buf, **save_kwargs)
        return buf.getvalue()

    if target_format == "png":
        png_level = 1 if fast_probe else 3

        # Dual-pass when quality <= 75 in standard mode: run fast FASTOCTREE first
        if not palette_quantize and not fast_probe and quality <= 75:
            colors = max(32, min(255, round((quality / 80.0) * 255)))
            quantized = _quantize_for_png(img, colors)
            pal_buf = io.BytesIO()
            quantized.save(pal_buf, format="PNG", compress_level=png_level, **metadata_kwargs)
            pal_bytes = pal_buf.getvalue()

            # Short-circuit if quantized PNG already achieved strong reduction
            if len(pal_bytes) <= (img.width * img.height):
                return pal_bytes

            lossless_buf = io.BytesIO()
            img.save(lossless_buf, format="PNG", compress_level=png_level, **metadata_kwargs)
            lossless_bytes = lossless_buf.getvalue()

            return pal_bytes if len(pal_bytes) < len(lossless_bytes) else lossless_bytes

        working = img
        if palette_quantize:
            colors = max(16, round((quality / 100.0) * 255))
            working = _quantize_for_png(img, colors)

        working.save(buf, format="PNG", compress_level=png_level, **metadata_kwargs)
        return buf.getvalue()

    raise RuntimeError(f"Unsupported target image format: {target_format}")


def _optimize_to_target_size_bytes(
    img: Image.Image,
    target_format: str,
    max_quality: int,
    target_bytes: int,
    metadata_kwargs: dict[str, Any],
    config: dict[str, Any],
) -> tuple[bytes, int, int, int]:
    """Binary-search quality in memory using fast probes, then finalize winning output."""
    min_q = int(config["image"]["min_quality"])
    max_q = max(min_q, min(int(config["image"]["max_quality"]), max_quality))
    max_iter = min(6, max(1, int(config["image"].get("target_kb_iterations", 6))))
    palette_quantize = target_format == "png"

    best_img = img
    best_bytes: bytes | None = None
    best_quality = min_q
    final_w, final_h = img.size
    found_under_target = False

    low = min_q
    high = max_q

    for _ in range(max_iter):
        if low > high:
            break
        mid = (low + high) // 2
        blob = _encode_image_bytes(
            img,
            target_format,
            mid,
            metadata_kwargs,
            palette_quantize=palette_quantize,
            fast_probe=True,
        )
        size = len(blob)

        if size <= target_bytes:
            found_under_target = True
            best_quality = mid
            best_bytes = blob
            low = mid + 1
        else:
            if not found_under_target and (best_bytes is None or size < len(best_bytes)):
                best_quality = mid
                best_bytes = blob
            high = mid - 1

    # Last-resort dimension step-down when even minimum quality exceeds target KB
    if not found_under_target:
        for factor in (0.72, 0.50, 0.35):
            scaled_w = max(32, round(img.width * factor))
            scaled_h = max(32, round(img.height * factor))
            if scaled_w >= final_w and scaled_h >= final_h:
                continue
            scaled = img.resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)
            try_q = max(min_q, min(55, max_q))
            blob = _encode_image_bytes(
                scaled,
                target_format,
                try_q,
                metadata_kwargs,
                palette_quantize=palette_quantize,
                fast_probe=True,
            )

            if best_bytes is None or len(blob) < len(best_bytes):
                best_bytes = blob
                best_img = scaled
                best_quality = try_q
                final_w, final_h = scaled_w, scaled_h
            if len(blob) <= target_bytes:
                break

    if best_bytes is None:
        raise RuntimeError("Image compression failed to produce output bytes.")

    # Do a single final pass with full quality settings (e.g. progressive JPEG) and keep smaller
    final_blob = _encode_image_bytes(
        best_img,
        target_format,
        best_quality,
        metadata_kwargs,
        palette_quantize=palette_quantize,
        fast_probe=False,
    )
    if len(final_blob) <= len(best_bytes) or len(final_blob) <= target_bytes:
        best_bytes = final_blob

    return best_bytes, best_quality, final_w, final_h


def _compress_from_opened_stream(
    stream: io.BufferedIOBase | Any,
    original_size: int,
    source_mime: str,
    source_ext: str,
    options: dict[str, Any],
    config: dict[str, Any],
    caps: dict[str, Any],
) -> dict[str, Any]:
    """Core in-memory image compression routine returning compressed bytes + metadata."""
    min_q = int(config["image"]["min_quality"])
    max_q = int(config["image"]["max_quality"])
    quality = max(min_q, min(max_q, int(options.get("quality", 75))))
    max_width = int(options["max_width"]) if options.get("max_width") else None
    max_height = int(options["max_height"]) if options.get("max_height") else None
    strip_metadata = bool(options.get("strip_metadata", True))
    convert_to_webp = bool(options.get("convert_to_webp", False))
    target_size_kb = int(options["target_size_kb"]) if options.get("target_size_kb") else None

    if convert_to_webp and not caps["webp_supported"]:
        raise RuntimeError("WebP conversion requested, but Pillow WebP support is unavailable.")

    target_format = "webp" if convert_to_webp else source_ext
    mime_map = {
        "jpg": "image/jpeg",
        "png": "image/png",
        "webp": "image/webp",
    }
    target_mime = mime_map.get(target_format, source_mime)

    try:
        with Image.open(stream) as raw_img:
            if getattr(raw_img, "is_animated", False):
                raw_img.seek(0)

            raw_w, raw_h = raw_img.size
            # Use libjpeg DCT draft scaling when significantly downscaling large JPEGs
            if source_ext == "jpg" and (max_width is not None or max_height is not None):
                bound = max(max_width or raw_w, max_height or raw_h)
                if max(raw_w, raw_h) > bound * 2:
                    raw_img.draft("RGB", (bound * 2, bound * 2))

            img = ImageOps.exif_transpose(raw_img)
            img.load()
    except Exception as exc:
        raise RuntimeError(f"Corrupted or unreadable image file: {exc}") from exc

    orig_w, orig_h = img.size

    metadata_kwargs: dict[str, Any] = {}
    if not strip_metadata:
        if "exif" in img.info and target_format in ("jpg", "webp"):
            metadata_kwargs["exif"] = img.info["exif"]
        if "icc_profile" in img.info:
            metadata_kwargs["icc_profile"] = img.info["icc_profile"]

    new_w, new_h = compute_target_dimensions(orig_w, orig_h, max_width, max_height)
    if (new_w, new_h) != (orig_w, orig_h):
        img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    img = _prepare_image_mode(img, target_format)

    try:
        if target_size_kb is not None:
            encoded_bytes, quality_used, final_w, final_h = _optimize_to_target_size_bytes(
                img,
                target_format,
                quality,
                target_size_kb * 1024,
                metadata_kwargs,
                config,
            )
        else:
            encoded_bytes = _encode_image_bytes(
                img,
                target_format,
                quality,
                metadata_kwargs,
                palette_quantize=False,
                fast_probe=False,
            )
            quality_used = quality
            final_w, final_h = img.size
    except Exception as exc:
        raise RuntimeError(f"Pillow failed while processing image: {exc}") from exc

    compressed_size = len(encoded_bytes)
    if compressed_size <= 0:
        raise RuntimeError("Image compression failed to produce a valid output file.")

    # Automatically keep original if compression produced an equal or larger output
    if compressed_size >= original_size:
        return {
            "engine": caps["engine"],
            "output_bytes": None,
            "output_ext": source_ext,
            "output_mime": source_mime,
            "original_size": original_size,
            "compressed_size": original_size,
            "kept_original": True,
            "original_width": orig_w,
            "original_height": orig_h,
            "width": orig_w,
            "height": orig_h,
            "quality_used": quality_used,
            "note": "Original kept (already optimal — compressed output was larger).",
        }

    note = None
    if target_size_kb is not None and compressed_size > (target_size_kb * 1024):
        note = (
            f"Closest possible size achieved ({format_bytes(compressed_size)}) "
            "without dropping below minimum quality."
        )

    return {
        "engine": caps["engine"],
        "output_bytes": encoded_bytes,
        "output_ext": target_format,
        "output_mime": target_mime,
        "original_size": original_size,
        "compressed_size": compressed_size,
        "kept_original": False,
        "original_width": orig_w,
        "original_height": orig_h,
        "width": final_w,
        "height": final_h,
        "quality_used": quality_used,
        "note": note,
    }


def compress_image_bytes(
    source_bytes: bytes,
    source_mime: str,
    source_ext: str,
    options: dict[str, Any],
    config: dict[str, Any],
) -> dict[str, Any]:
    """Compress an image completely in memory without any disk I/O."""
    caps = get_capabilities()
    if not caps["available"]:
        raise RuntimeError(caps.get("notice") or "No image compression engine is available.")

    original_size = len(source_bytes)
    if original_size <= 0:
        raise RuntimeError("Uploaded image file is empty or unreadable.")

    return _compress_from_opened_stream(
        io.BytesIO(source_bytes),
        original_size,
        source_mime,
        source_ext,
        options,
        config,
        caps,
    )


def compress_image(
    source_path: Path,
    dest_base_path: Path,
    source_mime: str,
    source_ext: str,
    options: dict[str, Any],
    config: dict[str, Any],
) -> dict[str, Any]:
    """Compress an image file on disk and write the result to dest_base_path."""
    caps = get_capabilities()
    if not caps["available"]:
        raise RuntimeError(caps.get("notice") or "No image compression engine is available.")

    if not source_path.is_file():
        raise RuntimeError("Uploaded image file is empty or unreadable.")

    original_size = source_path.stat().st_size
    if original_size <= 0:
        raise RuntimeError("Uploaded image file is empty or unreadable.")

    with source_path.open("rb") as fh:
        result = _compress_from_opened_stream(
            fh,
            original_size,
            source_mime,
            source_ext,
            options,
            config,
            caps,
        )

    if result["kept_original"]:
        final_path = Path(f"{dest_base_path}.{source_ext}")
        shutil.copy2(source_path, final_path)
    else:
        final_path = Path(f"{dest_base_path}.{result['output_ext']}")
        final_path.write_bytes(result["output_bytes"])

    result["output_path"] = final_path
    return result
