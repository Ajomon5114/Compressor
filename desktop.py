"""Desktop Windows Application Launcher for LightByte.

Starts an embedded FastAPI + Uvicorn server on an available localhost port
and opens LightByte inside a native Chromium/Edge App Mode window (with a
browser + Tk control fallback if neither Edge nor Chrome is found).
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn

from app.main import app as fastapi_app


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_server(url: str, timeout_seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.05)
    return False


def _find_chromium_app_browser() -> str | None:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.insert(
            2,
            str(Path(local_app) / r"Google\Chrome\Application\chrome.exe"),
        )
        candidates.append(
            str(Path(local_app) / r"Microsoft\Edge\Application\msedge.exe"),
        )

    for path in candidates:
        if Path(path).is_file():
            return path

    for name in ("chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _run_fallback_tk_window(url: str) -> None:
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    root.title("LightByte")
    root.geometry("360x150")
    root.resizable(False, False)

    frame = ttk.Frame(root, padding=18)
    frame.pack(fill="both", expand=True)

    ttk.Label(frame, text="LightByte is running in your browser.", font=("Segoe UI", 10, "bold")).pack(pady=(0, 8))
    ttk.Label(frame, text=url).pack(pady=(0, 12))

    btn_row = ttk.Frame(frame)
    btn_row.pack()
    ttk.Button(btn_row, text="Open LightByte", command=lambda: webbrowser.open(url)).pack(side="left", padx=6)
    ttk.Button(btn_row, text="Quit", command=root.destroy).pack(side="left", padx=6)

    root.mainloop()


def main() -> None:
    check_mode = "--check" in sys.argv[1:]

    # Ensure stdout/stderr are non-None under PyInstaller --noconsole so logging never crashes
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"

    config = uvicorn.Config(
        fastapi_app,
        host="127.0.0.1",
        port=port,
        http="httptools",
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)

    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    if not _wait_for_server(f"{base_url}/status"):
        server.should_exit = True
        sys.exit(1)

    if check_mode:
        try:
            for path in ("/", "/status", "/assets/app.js", "/diagnostics?format=json"):
                with urllib.request.urlopen(f"{base_url}{path}", timeout=5.0) as resp:
                    if resp.status != 200:
                        sys.exit(2)
        finally:
            server.should_exit = True
            server_thread.join(timeout=3.0)
        return

    browser_bin = _find_chromium_app_browser()
    profile_dir: Path | None = None

    try:
        if browser_bin is not None:
            profile_dir = Path(tempfile.mkdtemp(prefix="lightbyte_ui_"))
            default_dir = profile_dir / "Default"
            default_dir.mkdir(parents=True, exist_ok=True)
            (profile_dir / "First Run").write_text("", encoding="utf-8")
            (default_dir / "Preferences").write_text(
                json.dumps({
                    "browser": {"has_seen_welcome_page": True},
                    "signin": {"allowed": False},
                    "sync_promo": {"user_skipped": True},
                }),
                encoding="utf-8",
            )
            proc = subprocess.Popen([
                browser_bin,
                f"--app={base_url}",
                f"--user-data-dir={profile_dir}",
                "--guest",
                "--disable-sync",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-features=msEdgeFirstRunExperience,msEdgeImplicitSignin",
                "--window-size=1220,860",
            ])
            proc.wait()
        else:
            webbrowser.open(base_url)
            _run_fallback_tk_window(base_url)
    finally:
        server.should_exit = True
        server_thread.join(timeout=3.0)
        if profile_dir is not None:
            shutil.rmtree(profile_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
