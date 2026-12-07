"""Native desktop window launcher for Circle Studio (Windows & macOS via PyWebView)."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import webview

import web_app


class DesktopApi:
    """JS-to-Python bridge exposed as window.pywebview.api."""

    def __init__(self) -> None:
        self._window: webview.Window | None = None

    def attach_window(self, window: webview.Window) -> None:
        self._window = window

    def save_wav(self, filename: str) -> dict:
        if self._window is None:
            return {"ok": False, "error": "Desktop window is not ready."}
        src = web_app._resolve_safe_audio_path(filename)
        if src is None or not src.is_file():
            return {"ok": False, "error": "Audio file not found."}

        downloads_dir = Path.home() / "Downloads"
        initial_dir = str(downloads_dir if downloads_dir.is_dir() else Path.home())
        dialog_type = getattr(getattr(webview, "FileDialog", None), "SAVE", getattr(webview, "SAVE_DIALOG", 30))

        result = self._window.create_file_dialog(
            dialog_type,
            directory=initial_dir,
            save_filename=src.name,
            file_types=("WAV Audio (*.wav)", "All files (*.*)"),
        )
        if not result:
            return {"ok": False}

        dest_raw = result[0] if isinstance(result, (list, tuple)) else result
        dest = Path(str(dest_raw))
        if dest.suffix.lower() != ".wav":
            dest = dest.with_suffix(".wav")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        return {"ok": True, "saved_path": str(dest)}


def _set_windows_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("com.circlestudio.tts")
    except Exception:
        pass


def main() -> int:
    _set_windows_app_id()
    webview.settings["ALLOW_DOWNLOADS"] = True

    server, port = web_app.start_embedded_server("127.0.0.1", 0)
    url = f"http://127.0.0.1:{port}/"
    api = DesktopApi()

    icon_path = str(web_app.LOGO_PNG_PATH) if web_app.LOGO_PNG_PATH.is_file() else None
    window = webview.create_window(
        "Circle Studio",
        url=url,
        js_api=api,
        width=1280,
        height=840,
        min_size=(400, 600),
        background_color="#0a0809",
    )
    api.attach_window(window)

    try:
        start_kwargs: dict = {}
        if sys.platform == "win32":
            ico_candidates = (
                web_app.RESOURCE_DIR / "circle_studio.ico",
                web_app.BASE_DIR / "build" / "windows" / "circle_studio.ico",
            )
            win_ico = next((p for p in ico_candidates if p.is_file()), None)
            if win_ico:
                start_kwargs["icon"] = str(win_ico)
        elif icon_path:
            start_kwargs["icon"] = icon_path
        webview.start(**start_kwargs)
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
