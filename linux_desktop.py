"""Native Linux desktop wrapper for Circle Studio using GTK3 + WebKit2."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import webbrowser
from pathlib import Path
from urllib.parse import unquote, urlparse

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import web_app


def _launch_webkit_app(url: str, server) -> int:
    import gi

    gi.require_version("Gtk", "3.0")
    webkit_loaded = False
    for version in ("4.1", "4.0"):
        try:
            gi.require_version("WebKit2", version)
            webkit_loaded = True
            break
        except ValueError:
            continue

    if not webkit_loaded:
        raise ImportError("WebKit2 typelib (4.1 or 4.0) not available")

    from gi.repository import GLib, Gtk, WebKit2

    window = Gtk.Window(title="Circle Studio")
    window.set_default_size(1280, 840)
    window.set_size_request(400, 600)
    window.set_position(Gtk.WindowPosition.CENTER)
    if web_app.LOGO_PNG_PATH.exists():
        try:
            window.set_icon_from_file(str(web_app.LOGO_PNG_PATH))
        except Exception:
            pass

    webview = WebKit2.WebView()
    settings = webview.get_settings()
    settings.set_enable_webgl(True)
    settings.set_enable_webaudio(True)
    settings.set_javascript_can_access_clipboard(True)

    context = webview.get_context()

    def on_download_started(_ctx, download):
        def on_decide_destination(_dl, suggested_filename):
            dialog = Gtk.FileChooserDialog(
                title="Save Audio File",
                parent=window,
                action=Gtk.FileChooserAction.SAVE,
            )
            dialog.add_buttons(
                Gtk.STOCK_CANCEL,
                Gtk.ResponseType.CANCEL,
                Gtk.STOCK_SAVE,
                Gtk.ResponseType.OK,
            )
            dialog.set_do_overwrite_confirmation(True)
            default_name = unquote(Path(suggested_filename or "circle_studio_take.wav").name)
            dialog.set_current_name(default_name)
            dialog.set_current_folder(str(Path.home() / "Downloads"))
            response = dialog.run()
            dest_uri = dialog.get_uri() if response == Gtk.ResponseType.OK else None
            dialog.destroy()
            if dest_uri:
                download.set_destination(dest_uri)
                return True
            download.cancel()
            return True

        download.connect("decide-destination", on_decide_destination)

    context.connect("download-started", on_download_started)

    webview.load_uri(url)
    window.add(webview)

    def on_destroy(_widget):
        try:
            server.shutdown()
        except Exception:
            pass
        Gtk.main_quit()

    window.connect("destroy", on_destroy)
    signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(window.destroy))
    window.show_all()
    Gtk.main()
    return 0


def _launch_browser_app(url: str, server) -> int:
    for candidate in ("chromium", "chromium-browser", "google-chrome", "microsoft-edge", "brave-browser"):
        binary = shutil.which(candidate)
        if binary:
            proc = subprocess.Popen(
                [binary, f"--app={url}", "--window-size=1280,840"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                proc.wait()
            except KeyboardInterrupt:
                proc.terminate()
            finally:
                server.shutdown()
            return 0

    webbrowser.open(url)
    try:
        while True:
            signal.pause()
    except (KeyboardInterrupt, AttributeError):
        pass
    finally:
        server.shutdown()
    return 0


def main() -> int:
    os.environ.setdefault("GDK_BACKEND", "x11,wayland")
    server, port = web_app.start_embedded_server("127.0.0.1", 0)
    url = f"http://127.0.0.1:{port}/"
    try:
        return _launch_webkit_app(url, server)
    except Exception:
        return _launch_browser_app(url, server)


if __name__ == "__main__":
    raise SystemExit(main())
