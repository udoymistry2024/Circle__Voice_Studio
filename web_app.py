"""Minimal local Python web server & UI for Maya2 Native (Kaggle + Cloudflare Tunnel).

Uses only the Python standard library — no extra pip packages required on Windows.
Run: python web_app.py
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.parse
import uuid
import wave
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from local_tts_client import (
    CHANNELS,
    SAMPLE_RATE,
    SAMPLE_WIDTH,
    _http_json,
    _normalize_base_url,
    clean_pcm_chunk,
    iter_chunk_pcm_frames,
    split_script_into_chunks,
    synthesize_chunk_pcm,
)

BASE_DIR = Path(__file__).resolve().parent
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
UI_HTML_PATH = RESOURCE_DIR / "web_ui.html"
LOGO_SVG_PATH = RESOURCE_DIR / "logo.svg"
LOGO_PNG_PATH = RESOURCE_DIR / "New_Logo.png"


def _resolve_output_dir() -> Path:
    env_dir = (os.environ.get("CIRCLE_STUDIO_DATA_DIR") or "").strip()
    if env_dir:
        return Path(env_dir).expanduser() / "outputs"
    if getattr(sys, "frozen", False) or str(BASE_DIR).startswith("/usr/"):
        docs = Path.home() / "Documents"
        if docs.is_dir():
            return docs / "Circle Studio" / "outputs"
        return Path.home() / ".local" / "share" / "circle-studio" / "outputs"
    return BASE_DIR / "outputs"


OUTPUT_DIR = _resolve_output_dir()
SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9_.-]+\.wav$")
LEGACY_MAYA_NAME_RE = re.compile(r"^maya_(\d{8})_(\d{6})_(.+?)_[0-9a-f]{6}\.wav$")
SHORT_MAYA_NAME_RE = re.compile(r"^([A-Za-z0-9_-]+?)_(\d{2,})\.wav$")

OUTPUT_FILE_LOCK = threading.Lock()

JOBS_LOCK = threading.Lock()
JOBS: dict[str, dict] = {}
JOB_CANCELS: dict[str, threading.Event] = {}
JOB_STREAMS: dict[str, dict] = {}
PREVIEW_LOCK = threading.Lock()
PREVIEW_CACHE: dict[tuple[str, str, str], bytes] = {}

PREVIEW_SAMPLES = {
    "bn": "হ্যালো, আমি সার্কেল স্টুডিও। এটি আমার কণ্ঠের একটি ছোট্ট নমুনা।",
    "en": "Hi there, this is a quick sample of my voice.",
    "hi": "नमस्ते, यह मेरी आवाज़ का एक छोटा सा नमूना है।",
}


def _resolve_safe_audio_path(raw_filename: str) -> Path | None:
    """Validate and resolve a WAV filename strictly inside OUTPUT_DIR."""
    filename = urllib.parse.unquote(raw_filename).strip("/")
    if not SAFE_FILENAME_RE.match(filename):
        return None
    output_root = OUTPUT_DIR.resolve()
    candidate = (OUTPUT_DIR / filename).resolve()
    if candidate.parent != output_root:
        return None
    return candidate


def _read_wav_duration_s(file_path: Path) -> float:
    try:
        with wave.open(str(file_path), "rb") as wf:
            rate = wf.getframerate() or SAMPLE_RATE
            return round(wf.getnframes() / float(rate), 2)
    except Exception:
        return 0.0


def _extract_voice_from_filename(filename: str) -> str:
    m_legacy = LEGACY_MAYA_NAME_RE.match(filename)
    if m_legacy:
        return m_legacy.group(3)
    m_short = SHORT_MAYA_NAME_RE.match(filename)
    if m_short:
        return m_short.group(1)
    return "Saved"


def _next_short_output_path(voice: str) -> tuple[str, Path]:
    """Build a short, collision-free WAV filename like Anirban_01.wav inside OUTPUT_DIR."""
    safe_voice = re.sub(r"[^A-Za-z0-9_-]+", "_", voice).strip("_-") or "voice"
    short_voice = safe_voice[:14].rstrip("_-") or "voice"
    prefix = f"{short_voice}_"
    pattern = re.compile(rf"^{re.escape(short_voice)}_(\d+)\.wav$", re.IGNORECASE)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with OUTPUT_FILE_LOCK:
        max_num = 0
        for item in OUTPUT_DIR.iterdir():
            if item.is_file():
                m = pattern.match(item.name)
                if m:
                    max_num = max(max_num, int(m.group(1)))
        num = max_num + 1
        while True:
            filename = f"{prefix}{num:02d}.wav"
            out_path = OUTPUT_DIR / filename
            if not out_path.exists():
                out_path.touch()
                return filename, out_path
            num += 1


def _list_saved_outputs() -> tuple[list[dict], int]:
    """Scan OUTPUT_DIR for saved WAV takes ordered newest-first."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    entries: list[tuple[float, Path]] = []
    for item in OUTPUT_DIR.iterdir():
        if item.is_file() and SAFE_FILENAME_RE.match(item.name):
            try:
                entries.append((item.stat().st_mtime, item))
            except OSError:
                continue
    entries.sort(key=lambda pair: pair[0], reverse=True)

    outputs: list[dict] = []
    total_size_bytes = 0
    for mtime, file_path in entries:
        try:
            size_bytes = file_path.stat().st_size
        except OSError:
            continue
        total_size_bytes += size_bytes
        voice = _extract_voice_from_filename(file_path.name)
        outputs.append(
            {
                "filename": file_path.name,
                "audio_url": f"/api/audio/{urllib.parse.quote(file_path.name)}",
                "download_url": f"/api/audio/{urllib.parse.quote(file_path.name)}?download=1",
                "duration_s": _read_wav_duration_s(file_path),
                "voice": voice,
                "size_bytes": size_bytes,
                "created_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime)),
                "elapsed_s": None,
            }
        )
    return outputs, total_size_bytes


def _pcm_to_wav_bytes(pcm: bytes) -> bytes:
    if len(pcm) % 2 != 0:
        pcm = pcm[:-1]
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm)
    return buf.getvalue()


def _append_stream_bytes(stream_state: dict | None, chunk: bytes) -> None:
    if stream_state is None or not chunk:
        return
    cond = stream_state["cond"]
    with cond:
        stream_state["buffer"].extend(chunk)
        cond.notify_all()


def _finish_stream(job_id: str, stream_state: dict | None) -> None:
    if stream_state is not None:
        cond = stream_state["cond"]
        with cond:
            stream_state["finished"] = True
            cond.notify_all()
    with JOBS_LOCK:
        finished_ids = [
            jid
            for jid, st in JOB_STREAMS.items()
            if jid != job_id and st.get("finished")
        ]
        for stale_id in finished_ids[:-4]:
            JOB_STREAMS.pop(stale_id, None)


def _run_generation_job(job_id: str, params: dict) -> None:
    """Synthesize chunks sequentially while feeding live 24 kHz PCM bytes to stream listeners."""
    t_start = time.perf_counter()
    with JOBS_LOCK:
        cancel_event = JOB_CANCELS.get(job_id)
        stream_state = JOB_STREAMS.get(job_id)

    try:
        base_url = _normalize_base_url(params["url"])
        api_key = params.get("api_key") or None
        text = params["text"]
        voice = params.get("voice") or "Anirban"
        lang = None if params.get("lang") in (None, "", "auto") else params["lang"]
        max_chars = int(params.get("max_chars") or 1200)
        pause_ms = max(0, int(params.get("pause_ms") if params.get("pause_ms") is not None else 250))
        normalize = bool(params.get("normalize", True))
        seed = params.get("seed")
        temperature = params.get("temperature")
        top_k = params.get("top_k")
        top_p = params.get("top_p")
        repetition_penalty = params.get("repetition_penalty")

        chunks = split_script_into_chunks(text, max_chars=max_chars)
        if not chunks:
            raise ValueError("Input script is empty.")

        with JOBS_LOCK:
            JOBS[job_id]["total_chunks"] = len(chunks)

        silence_bytes = b"\x00" * (int(SAMPLE_RATE * (pause_ms / 1000.0)) * SAMPLE_WIDTH * CHANNELS)
        tail_guard_bytes = int(SAMPLE_RATE * 0.32) * SAMPLE_WIDTH * CHANNELS
        pcm_parts: list[bytes] = []

        for idx, (chunk_text, is_para_end) in enumerate(chunks, start=1):
            if cancel_event is not None and cancel_event.is_set():
                with JOBS_LOCK:
                    JOBS[job_id].update(
                        {
                            "status": "cancelled",
                            "elapsed_s": round(time.perf_counter() - t_start, 2),
                        }
                    )
                return

            chunk_raw = bytearray()
            emitted = 0
            chunk_first_emit = True

            for frame in iter_chunk_pcm_frames(
                base_url=base_url,
                text=chunk_text,
                voice=voice,
                lang=lang,
                normalize=normalize,
                seed=seed,
                temperature=temperature,
                top_k=top_k,
                top_p=top_p,
                repetition_penalty=repetition_penalty,
                api_key=api_key,
            ):
                if cancel_event is not None and cancel_event.is_set():
                    with JOBS_LOCK:
                        JOBS[job_id].update(
                            {
                                "status": "cancelled",
                                "elapsed_s": round(time.perf_counter() - t_start, 2),
                            }
                        )
                    return
                chunk_raw.extend(frame)
                if len(chunk_raw) - emitted > tail_guard_bytes:
                    safe_end = (len(chunk_raw) - tail_guard_bytes) & ~1
                    if safe_end > emitted:
                        piece = bytes(chunk_raw[emitted:safe_end])
                        if chunk_first_emit:
                            piece = clean_pcm_chunk(
                                piece,
                                fade_in_ms=10.0,
                                fade_out_ms=0.0,
                                trim_trailing=False,
                                suppress_mid=False,
                            )
                            chunk_first_emit = False
                        _append_stream_bytes(stream_state, piece)
                        emitted = safe_end

            if len(chunk_raw) > emitted:
                tail_piece = clean_pcm_chunk(
                    bytes(chunk_raw[emitted:]),
                    fade_in_ms=10.0 if chunk_first_emit else 0.0,
                    fade_out_ms=15.0,
                )
                _append_stream_bytes(stream_state, tail_piece)

            pcm_parts.append(clean_pcm_chunk(bytes(chunk_raw)))

            if idx < len(chunks) and silence_bytes:
                gap = silence_bytes if is_para_end else silence_bytes[: (len(silence_bytes) // 2) & ~1]
                if gap:
                    pcm_parts.append(gap)
                    _append_stream_bytes(stream_state, gap)

            with JOBS_LOCK:
                JOBS[job_id]["done_chunks"] = idx

        combined_pcm = b"".join(pcm_parts)
        filename, out_path = _next_short_output_path(voice)

        with wave.open(str(out_path), "wb") as wf:
            wf.setnchannels(CHANNELS)
            wf.setsampwidth(SAMPLE_WIDTH)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(combined_pcm)

        duration_s = round(len(combined_pcm) / (SAMPLE_RATE * SAMPLE_WIDTH * CHANNELS), 2)
        elapsed_s = round(time.perf_counter() - t_start, 2)
        size_bytes = out_path.stat().st_size if out_path.is_file() else 0

        with JOBS_LOCK:
            JOBS[job_id].update(
                {
                    "status": "done",
                    "filename": filename,
                    "audio_url": f"/api/audio/{filename}",
                    "download_url": f"/api/audio/{filename}?download=1",
                    "duration_s": duration_s,
                    "elapsed_s": elapsed_s,
                    "size_bytes": size_bytes,
                }
            )
    except Exception as exc:
        with JOBS_LOCK:
            JOBS[job_id].update(
                {
                    "status": "error",
                    "error": str(exc),
                    "elapsed_s": round(time.perf_counter() - t_start, 2),
                }
            )
    finally:
        _finish_stream(job_id, stream_state)


class MayaWebHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MayaLocalWeb/1.1"

    def log_message(self, format: str, *args) -> None:
        # Keep console output concise and readable.
        pass

    def _stream_job_pcm(self, job_id: str, start_offset: int = 0) -> None:
        with JOBS_LOCK:
            stream_state = JOB_STREAMS.get(job_id)
        if stream_state is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Live audio stream not found"})
            return

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Sample-Rate", str(SAMPLE_RATE))
        self.end_headers()

        cursor = max(0, start_offset & ~1)
        cond = stream_state["cond"]
        try:
            while True:
                chunk = b""
                done = False
                with cond:
                    buf = stream_state["buffer"]
                    if cursor < len(buf):
                        avail_even = (len(buf) - cursor) & ~1
                        if avail_even > 0:
                            chunk = bytes(buf[cursor : cursor + avail_even])
                            cursor += avail_even
                    done = bool(stream_state.get("finished")) and cursor >= (len(buf) & ~1)
                    if not chunk and not done:
                        cond.wait(timeout=0.5)
                        continue

                if chunk:
                    header = f"{len(chunk):x}\r\n".encode("ascii")
                    self.wfile.write(header)
                    self.wfile.write(chunk)
                    self.wfile.write(b"\r\n")
                    self.wfile.flush()

                if done:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                    break
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            self.close_connection = True

    def _send_json(self, status: int, data: dict) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0 or length > 25 * 1024 * 1024:
            raise ValueError("Invalid request body size.")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Request body must be a JSON object.")
        return data

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            if not UI_HTML_PATH.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "web_ui.html not found"})
                return
            html_bytes = UI_HTML_PATH.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html_bytes)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(html_bytes)
            return

        if path in ("/New_Logo.png", "/logo.png", "/favicon.png", "/favicon.ico"):
            if not LOGO_PNG_PATH.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "New_Logo.png not found"})
                return
            png_bytes = LOGO_PNG_PATH.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(png_bytes)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(png_bytes)
            return

        if path in ("/logo.svg", "/favicon.svg"):
            if not LOGO_SVG_PATH.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "logo.svg not found"})
                return
            svg_bytes = LOGO_SVG_PATH.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
            self.send_header("Content-Length", str(len(svg_bytes)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(svg_bytes)
            return

        if path.startswith("/api/jobs/") and path.endswith("/stream"):
            job_id = path.removeprefix("/api/jobs/").removesuffix("/stream").strip("/")
            query = urllib.parse.parse_qs(parsed.query)
            try:
                offset = int(query.get("offset", ["0"])[0])
            except ValueError:
                offset = 0
            self._stream_job_pcm(job_id, offset)
            return

        if path.startswith("/api/jobs/"):
            job_id = path.removeprefix("/api/jobs/").strip("/")
            with JOBS_LOCK:
                job = JOBS.get(job_id)
                snapshot = dict(job) if job else None
            if snapshot is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found"})
                return
            self._send_json(HTTPStatus.OK, snapshot)
            return

        if path == "/api/outputs":
            outputs, total_size_bytes = _list_saved_outputs()
            self._send_json(
                HTTPStatus.OK,
                {"outputs": outputs, "total_size_bytes": total_size_bytes},
            )
            return

        if path.startswith("/api/audio/"):
            raw_name = path.removeprefix("/api/audio/")
            file_path = _resolve_safe_audio_path(raw_name)
            if file_path is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid audio filename"})
                return
            if not file_path.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Audio file not found"})
                return
            filename = file_path.name
            query = urllib.parse.parse_qs(parsed.query)
            is_download = query.get("download", ["0"])[0] == "1"
            wav_bytes = file_path.read_bytes()
            total_len = len(wav_bytes)
            range_hdr = (self.headers.get("Range") or "").strip()
            if range_hdr.startswith("bytes=") and not is_download:
                spec = range_hdr.removeprefix("bytes=").split(",")[0].strip()
                parts = spec.split("-", 1)
                if len(parts) == 2 and (parts[0] or parts[1]):
                    try:
                        if parts[0]:
                            start = int(parts[0])
                            end = int(parts[1]) if parts[1] else total_len - 1
                        else:
                            suffix = int(parts[1])
                            start = max(0, total_len - suffix)
                            end = total_len - 1
                        end = min(end, total_len - 1)
                        if 0 <= start <= end < total_len:
                            slice_bytes = wav_bytes[start : end + 1]
                            self.send_response(HTTPStatus.PARTIAL_CONTENT)
                            self.send_header("Content-Type", "audio/wav")
                            self.send_header("Accept-Ranges", "bytes")
                            self.send_header("Content-Range", f"bytes {start}-{end}/{total_len}")
                            self.send_header("Content-Length", str(len(slice_bytes)))
                            self.end_headers()
                            self.wfile.write(slice_bytes)
                            return
                    except ValueError:
                        pass

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(total_len))
            self.send_header("Accept-Ranges", "bytes")
            if is_download:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(wav_bytes)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def _delete_audio_file(self, raw_name: str) -> None:
        file_path = _resolve_safe_audio_path(raw_name)
        if file_path is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid audio filename"})
            return
        if not file_path.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Audio file not found"})
            return
        size_bytes = file_path.stat().st_size
        file_path.unlink()
        self._send_json(
            HTTPStatus.OK,
            {"ok": True, "deleted": file_path.name, "freed_bytes": size_bytes},
        )

    def do_DELETE(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/api/audio/"):
            self._delete_audio_file(path.removeprefix("/api/audio/"))
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_POST(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/api/audio/") and path.endswith("/delete"):
            self._delete_audio_file(path.removeprefix("/api/audio/").removesuffix("/delete"))
            return

        if path == "/api/outputs/clear":
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            deleted_count = 0
            freed_bytes = 0
            for item in OUTPUT_DIR.iterdir():
                if item.is_file() and SAFE_FILENAME_RE.match(item.name):
                    try:
                        size = item.stat().st_size
                        item.unlink()
                        deleted_count += 1
                        freed_bytes += size
                    except OSError:
                        continue
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "deleted_count": deleted_count, "freed_bytes": freed_bytes},
            )
            return

        if path.startswith("/api/jobs/") and path.endswith("/cancel"):
            job_id = path.removeprefix("/api/jobs/").removesuffix("/cancel").strip("/")
            with JOBS_LOCK:
                job = JOBS.get(job_id)
                cancel_ev = JOB_CANCELS.get(job_id)
                stream_state = JOB_STREAMS.get(job_id)
                if job is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found"})
                    return
                if cancel_ev is not None:
                    cancel_ev.set()
                if job.get("status") == "running":
                    job["status"] = "cancelled"
            _finish_stream(job_id, stream_state)
            self._send_json(HTTPStatus.OK, {"ok": True, "status": "cancelled"})
            return

        try:
            body = self._read_json()
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if path == "/api/connect":
            raw_url = (body.get("url") or "").strip()
            api_key = (body.get("api_key") or "").strip() or None
            if not raw_url:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Endpoint URL is required."})
                return
            base_url = _normalize_base_url(raw_url)
            try:
                h_status, health = _http_json("GET", f"{base_url}/health", timeout=20, api_key=api_key)
                if h_status != 200:
                    msg = health.get("failed") or health.get("error") or f"Server returned HTTP {h_status}"
                    self._send_json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": str(msg), "health": health})
                    return
                v_status, v_data = _http_json("GET", f"{base_url}/v1/voices", timeout=20, api_key=api_key)
                voices = v_data.get("voices", []) if v_status == 200 else []
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "base_url": base_url, "health": health, "voices": voices},
                )
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": f"Connection failed: {exc}"})
            return

        if path == "/api/clone-voice":
            raw_url = (body.get("url") or "").strip()
            api_key = (body.get("api_key") or "").strip() or None
            if not raw_url:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Connect to a server endpoint first."})
                return
            voice_id = re.sub(r"\s+", "_", (body.get("voice_id") or "").strip())
            ref_audio_b64 = (body.get("ref_audio_b64") or "").strip()
            ref_text = (body.get("ref_text") or "").strip()
            mode = (body.get("mode") or "icl_spk").strip().lower()
            if mode not in ("icl_spk", "icl", "spk"):
                mode = "icl_spk"
            if not voice_id:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Voice name is required."})
                return
            if not ref_audio_b64:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Reference audio is required."})
                return
            if mode != "spk" and not ref_text:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Exact transcript is required for Best Accuracy (icl_spk / icl) mode."})
                return

            base_url = _normalize_base_url(raw_url)
            payload: dict = {
                "voice_id": voice_id,
                "ref_audio_b64": ref_audio_b64,
                "lang": body.get("lang") or "bn",
                "mode": mode,
                "replace": bool(body.get("replace", True)),
            }
            if ref_text:
                payload["ref_text"] = ref_text
            try:
                status, data = _http_json("POST", f"{base_url}/v1/voices", payload=payload, timeout=120, api_key=api_key)
                if status not in (200, 201):
                    msg = (data.get("error") or {}).get("message") if isinstance(data.get("error"), dict) else data.get("error")
                    self._send_json(status, {"ok": False, "error": msg or f"HTTP {status}", "detail": data})
                    return
                with PREVIEW_LOCK:
                    stale_keys = [k for k in PREVIEW_CACHE if k[0] == base_url and k[1] == voice_id]
                    for k in stale_keys:
                        del PREVIEW_CACHE[k]
                self._send_json(HTTPStatus.OK, {"ok": True, "voice_id": voice_id, "voice": data})
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": str(exc)})
            return

        if path == "/api/preview-voice":
            raw_url = (body.get("url") or "").strip()
            api_key = (body.get("api_key") or "").strip() or None
            voice = (body.get("voice") or "").strip()
            lang_raw = (body.get("lang") or "bn").strip().lower()
            lang_key = lang_raw if lang_raw in PREVIEW_SAMPLES else "bn"
            if not raw_url:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Connect your Kaggle endpoint in Settings first."})
                return
            if not voice:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Voice is required."})
                return

            base_url = _normalize_base_url(raw_url)
            cache_key = (base_url, voice, lang_key)
            with PREVIEW_LOCK:
                cached = PREVIEW_CACHE.get(cache_key)

            if cached is None:
                try:
                    pcm = synthesize_chunk_pcm(
                        base_url=base_url,
                        text=PREVIEW_SAMPLES[lang_key],
                        voice=voice,
                        lang=lang_key,
                        normalize=True,
                        seed=42,
                        temperature=0.85,
                        top_k=None,
                        top_p=0.95,
                        repetition_penalty=0.8,
                        api_key=api_key,
                    )
                    pcm = clean_pcm_chunk(pcm)
                    cached = _pcm_to_wav_bytes(pcm)
                    with PREVIEW_LOCK:
                        if len(PREVIEW_CACHE) >= 64:
                            PREVIEW_CACHE.clear()
                        PREVIEW_CACHE[cache_key] = cached
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_GATEWAY, {"error": f"Preview failed: {exc}"})
                    return

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(cached)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(cached)
            return

        if path == "/api/generate":
            raw_url = (body.get("url") or "").strip()
            text = (body.get("text") or "").strip()
            if not raw_url:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Please connect your Kaggle API endpoint in Settings first."})
                return
            if not text:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Please enter some text to synthesize."})
                return

            job_id = uuid.uuid4().hex
            with JOBS_LOCK:
                JOB_CANCELS[job_id] = threading.Event()
                JOB_STREAMS[job_id] = {
                    "cond": threading.Condition(),
                    "buffer": bytearray(),
                    "finished": False,
                }
                JOBS[job_id] = {
                    "job_id": job_id,
                    "status": "running",
                    "done_chunks": 0,
                    "total_chunks": 1,
                    "error": None,
                    "audio_url": None,
                    "download_url": None,
                    "filename": None,
                    "duration_s": None,
                    "elapsed_s": None,
                }
            worker = threading.Thread(target=_run_generation_job, args=(job_id, body), daemon=True)
            worker.start()
            self._send_json(HTTPStatus.ACCEPTED, {"job_id": job_id})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})


def start_embedded_server(host: str = "127.0.0.1", port: int = 0) -> tuple[ThreadingHTTPServer, int]:
    """Start Circle Studio HTTP server in a background daemon thread and return (server, bound_port)."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((host, port), MayaWebHandler)
    bound_port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, bound_port


def _get_lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Circle Studio — Local TTS Web Studio")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=7860)
    parser.add_argument("--no-browser", action="store_true", help="Do not open the browser automatically")
    args = parser.parse_args()

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((args.host, args.port), MayaWebHandler)
    local_host = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
    url = f"http://{local_host}:{args.port}"
    print(f"Circle Studio (Desktop): {url}")
    if args.host == "0.0.0.0":
        lan_ip = _get_lan_ip()
        if lan_ip:
            print(f"Circle Studio (Mobile on same Wi-Fi): http://{lan_ip}:{args.port}")
    print(f"Generated WAV files are also saved to: {OUTPUT_DIR}")
    print("Press Ctrl+C to stop.")

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
