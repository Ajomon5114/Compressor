# LightByte

Fast, private **PDF & Image Compressor** built with **FastAPI**, **Pillow**, **Ghostscript**, and **PyMuPDF**.

## Features
- **Image Compression (JPG, PNG, WebP):**
  - Presets (`low`, `balanced`, `maximum`) & custom controls
  - Optional WebP conversion
  - Proportional max width/height resizing with `libjpeg` DCT draft pre-scaling
  - EXIF auto-orientation and optional metadata stripping
  - Target file size (KB) binary-search optimization
  - Automatic "keep original" safeguard if output is not smaller
- **PDF Compression:**
  - Powered by Ghostscript (`gswin64c` / `gs`) with automatic PyMuPDF fallback
  - Password-protected PDF detection and custom DPI control (72–300 DPI)
- **Zero Persistent Storage:**
  - In-memory processing for images (`<= 32 MB`) and immediate cleanup for temporary files
  - Client-side batch `.zip` packaging and Before/After comparison modal

## Quick Start

```bash
pip install -r requirements.txt
python main.py
```

Open `http://127.0.0.1:8000` in your browser (or `/diagnostics` for environment checks).

## Running Tests

```bash
python -m unittest discover -s tests -v
```
