"""End-to-end tests for the Python SquishLab Compressor FastAPI application."""

from __future__ import annotations

import base64
import io
import json
import random
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from app.main import CONFIG, app
from app.security import generate_token


def _make_sample_jpeg(width: int = 400, height: int = 300, quality: int = 98) -> bytes:
    """Create a noisy/textured JPEG that compresses meaningfully at lower qualities."""
    rng = random.Random(42)
    img = Image.new("RGB", (width, height))
    pixels = [
        ((x * 3 + rng.randint(0, 40)) % 256, (y * 5 + rng.randint(0, 40)) % 256, ((x + y) * 2) % 256)
        for y in range(height)
        for x in range(width)
    ]
    img.putdata(pixels)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def _make_sample_png(width: int = 240, height: int = 180) -> bytes:
    img = Image.new("RGBA", (width, height), (30, 120, 220, 200))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_sample_pdf() -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # Embed an uncompressed-style image into the PDF so Ghostscript/PyMuPDF can compress it
    img_bytes = _make_sample_jpeg(600, 400, quality=98)
    page.insert_image(pymupdf.Rect(50, 50, 550, 400), stream=img_bytes)
    page.insert_text((50, 450), "SquishLab Python PDF Compression Test", fontsize=16)
    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


class CompressorApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(app)

    def test_index_and_assets_served(self) -> None:
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertIn("window.__INITIAL_STATUS__", res.text)
        self.assertIn("assets/app.js", res.text)

        js_res = self.client.get("/assets/app.js")
        self.assertEqual(js_res.status_code, 200)
        css_res = self.client.get("/assets/style.css")
        self.assertEqual(css_res.status_code, 200)
        fav_res = self.client.get("/favicon.ico")
        self.assertEqual(fav_res.status_code, 200)
        self.assertEqual(fav_res.headers["content-type"], "image/svg+xml")

    def test_status_and_diagnostics(self) -> None:
        res = self.client.get("/status.php")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["engines"]["image"]["engine"], "pillow")
        self.assertTrue(data["engines"]["pdf"]["available"])

        diag_html = self.client.get("/diagnostics")
        self.assertEqual(diag_html.status_code, 200)
        self.assertIn("Environment &amp; Engine Readiness", diag_html.text)

        diag_json = self.client.get("/diagnostics.php?format=json")
        self.assertEqual(diag_json.status_code, 200)
        self.assertTrue(diag_json.json()["ok"])

    def test_jpeg_compression_binary_and_json_modes(self) -> None:
        raw_jpeg = _make_sample_jpeg(480, 360, quality=98)

        # Binary mode (used by app.js)
        res = self.client.post(
            "/compress.php",
            files={"file": ("photo.jpg", raw_jpeg, "image/jpeg")},
            data={"preset": "balanced", "mode": "preset", "response_mode": "binary"},
        )
        self.assertEqual(res.status_code, 200)
        meta_b64 = res.headers.get("X-Compress-Meta")
        self.assertIsNotNone(meta_b64)
        meta = json.loads(base64.b64decode(meta_b64).decode("utf-8"))
        self.assertTrue(meta["ok"])
        self.assertEqual(meta["output_format"], "JPG")
        self.assertLess(meta["compressed_size"], meta["original_size"])
        self.assertEqual(len(res.content), meta["compressed_size"])

        # JSON mode
        res_json = self.client.post(
            "/compress",
            files={"file": ("photo.jpg", raw_jpeg, "image/jpeg")},
            data={"preset": "maximum", "mode": "preset", "response_mode": "json"},
        )
        self.assertEqual(res_json.status_code, 200)
        payload = res_json.json()
        self.assertTrue(payload["ok"])
        self.assertIsNotNone(payload["data_base64"])
        decoded = base64.b64decode(payload["data_base64"])
        self.assertTrue(decoded.startswith(b"\xff\xd8\xff"))

    def test_webp_conversion_and_custom_resize_target_kb(self) -> None:
        raw_png = _make_sample_png(300, 200)
        res = self.client.post(
            "/compress.php",
            files={"file": ("graphic.png", raw_png, "image/png")},
            data={
                "mode": "custom",
                "quality": "70",
                "max_width": "150",
                "target_size_kb": "15",
                "convert_to_webp": "1",
                "strip_metadata": "1",
                "response_mode": "binary",
            },
        )
        self.assertEqual(res.status_code, 200)
        meta = json.loads(base64.b64decode(res.headers["X-Compress-Meta"]).decode("utf-8"))
        self.assertTrue(meta["ok"])
        self.assertEqual(meta["output_format"], "WEBP")
        self.assertEqual(meta["download_name"], "graphic.webp")
        self.assertEqual(meta["dimensions"]["width"], 150)
        self.assertEqual(meta["dimensions"]["height"], 100)

    def test_exif_orientation_and_stripping(self) -> None:
        # 120x80 image with EXIF Orientation=6 (rotated 90 deg CW -> visual 80x120)
        img = Image.new("RGB", (120, 80), (200, 60, 40))
        exif = Image.Exif()
        exif[0x0112] = 6  # Orientation tag
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=98, exif=exif.tobytes())
        raw_bytes = buf.getvalue()

        res = self.client.post(
            "/compress.php",
            files={"file": ("portrait.jpg", raw_bytes, "image/jpeg")},
            data={"preset": "balanced", "strip_metadata": "1", "response_mode": "json"},
        )
        self.assertEqual(res.status_code, 200)
        payload = res.json()
        self.assertEqual(payload["dimensions"]["width"], 80)
        self.assertEqual(payload["dimensions"]["height"], 120)
        if not payload["kept_original"] and payload["data_base64"]:
            out_img = Image.open(io.BytesIO(base64.b64decode(payload["data_base64"])))
            self.assertEqual(out_img.size, (80, 120))
            self.assertNotIn("exif", out_img.info)

    def test_pdf_compression(self) -> None:
        pdf_bytes = _make_sample_pdf()
        res = self.client.post(
            "/compress.php",
            files={"file": ("doc.pdf", pdf_bytes, "application/pdf")},
            data={"preset": "maximum", "mode": "preset", "response_mode": "binary"},
        )
        self.assertEqual(res.status_code, 200)
        meta = json.loads(base64.b64decode(res.headers["X-Compress-Meta"]).decode("utf-8"))
        self.assertTrue(meta["ok"])
        self.assertEqual(meta["output_format"], "PDF")
        self.assertTrue(
            any(name in meta["engine"] for name in ("pymupdf", "pypdf", "ghostscript"))
        )

    def test_pymupdf_fallback_and_jpeg_draft_downscale(self) -> None:
        import tempfile
        from app.pdf_compressor import _compress_pdf_with_pymupdf

        pdf_bytes = _make_sample_pdf()
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src.pdf"
            dst = Path(td) / "dst.pdf"
            src.write_bytes(pdf_bytes)
            _compress_pdf_with_pymupdf(src, dst, dpi=150)
            self.assertTrue(dst.is_file())
            self.assertLess(dst.stat().st_size, src.stat().st_size)

        large_jpg = _make_sample_jpeg(1200, 900, quality=95)
        res = self.client.post(
            "/compress.php",
            files={"file": ("large.jpg", large_jpg, "image/jpeg")},
            data={
                "mode": "custom",
                "quality": "75",
                "max_width": "200",
                "response_mode": "binary",
            },
        )
        self.assertEqual(res.status_code, 200)
        meta = json.loads(base64.b64decode(res.headers["X-Compress-Meta"]).decode("utf-8"))
        self.assertEqual(meta["dimensions"]["width"], 200)
        self.assertEqual(meta["dimensions"]["height"], 150)

    def test_rejects_spoofed_mime(self) -> None:
        res = self.client.post(
            "/compress.php",
            files={"file": ("fake.jpg", b"not actually a jpeg", "image/jpeg")},
            data={"response_mode": "binary"},
        )
        self.assertEqual(res.status_code, 415)
        body = res.json()
        self.assertFalse(body["ok"])
        self.assertIn("Unsupported", body["error"])

    def test_chunked_upload_and_abort(self) -> None:
        raw_jpeg = _make_sample_jpeg(420, 320, quality=98)
        mid = len(raw_jpeg) // 2
        upload_id = generate_token()

        # Chunk 0
        r0 = self.client.post(
            "/compress.php",
            files={"file": ("chunked.jpg", raw_jpeg[:mid], "application/octet-stream")},
            data={
                "upload_id": upload_id,
                "chunk_index": "0",
                "total_chunks": "2",
                "original_name": "chunked.jpg",
            },
        )
        self.assertEqual(r0.status_code, 200)
        self.assertTrue(r0.json()["ok"])
        self.assertEqual(r0.json()["chunk_received"], 0)

        # Chunk 1 (final)
        r1 = self.client.post(
            "/compress.php",
            files={"file": ("chunked.jpg", raw_jpeg[mid:], "application/octet-stream")},
            data={
                "upload_id": upload_id,
                "chunk_index": "1",
                "total_chunks": "2",
                "original_name": "chunked.jpg",
                "preset": "balanced",
                "response_mode": "binary",
            },
        )
        self.assertEqual(r1.status_code, 200)
        meta = json.loads(base64.b64decode(r1.headers["X-Compress-Meta"]).decode("utf-8"))
        self.assertTrue(meta["ok"])
        self.assertFalse((Path(CONFIG["paths"]["tmp"]) / f"{upload_id}.part").exists())

        # Abort cleanup check
        abort_id = generate_token()
        self.client.post(
            "/compress.php",
            files={"file": ("aborted.jpg", raw_jpeg[:mid], "application/octet-stream")},
            data={
                "upload_id": abort_id,
                "chunk_index": "0",
                "total_chunks": "2",
                "original_name": "aborted.jpg",
            },
        )
        self.assertTrue((Path(CONFIG["paths"]["tmp"]) / f"{abort_id}.part").is_file())
        r_abort = self.client.post(
            "/compress.php",
            data={"action": "abort_chunk", "upload_id": abort_id},
        )
        self.assertEqual(r_abort.status_code, 200)
        self.assertFalse((Path(CONFIG["paths"]["tmp"]) / f"{abort_id}.part").exists())


if __name__ == "__main__":
    unittest.main()
