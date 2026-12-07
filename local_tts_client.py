"""Local client for Maya2 Native (Maya3) TTS server running via Cloudflare Tunnel.

Uses only the Python standard library so it works out of the box on Windows.
Supports health checks, listing voices, zero-shot voice cloning, and long-script
chunked synthesis into a clean 24 kHz mono WAV file.
"""

from __future__ import annotations

import argparse
import array
import base64
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

SAMPLE_RATE = 24000
SAMPLE_WIDTH = 2  # int16 (s16le)
CHANNELS = 1


def clean_pcm_chunk(
    pcm: bytes,
    sample_rate: int = SAMPLE_RATE,
    fade_in_ms: float = 10.0,
    fade_out_ms: float = 15.0,
    trim_trailing: bool = True,
    suppress_mid: bool = True,
) -> bytes:
    """Strip Maya3 trailing post-silence bursts, suppress mid-pause clicks, and smooth edges.

    Pure Python stdlib implementation for 16-bit mono little-endian PCM.
    """
    usable_len = len(pcm) & ~1
    if usable_len < 4:
        return pcm[:usable_len]

    samples = array.array("h")
    samples.frombytes(pcm[:usable_len])
    if sys.byteorder != "little":
        samples.byteswap()

    hop = max(1, int(sample_rate * 0.01))  # 10ms block
    nb = len(samples) // hop
    if nb >= 12 and (trim_trailing or suppress_mid):
        inv_scale = 1.0 / 32768.0
        rms = [0.0] * nb
        for b in range(nb):
            off = b * hop
            acc = 0.0
            for k in range(hop):
                v = samples[off + k] * inv_scale
                acc += v * v
            rms[b] = math.sqrt(acc / hop)

        # 1. Remove trailing <=100ms burst separated by >=40ms silence (<0.0025 RMS)
        if trim_trailing:
            active_end = nb - 1
            while active_end >= 0 and rms[active_end] < 0.0025:
                active_end -= 1
            burst_start = active_end
            while burst_start >= 0 and rms[burst_start] >= 0.0025:
                burst_start -= 1
            burst_len = active_end - burst_start
            if 1 <= burst_len <= 10 and (nb - 1 - active_end) <= 2:
                sil_start = burst_start
                while sil_start >= 0 and rms[sil_start] < 0.0025:
                    sil_start -= 1
                if (burst_start - sil_start) >= 4:
                    cut_block = min(nb, sil_start + 3)
                    del samples[cut_block * hop :]
                    nb = len(samples) // hop
                    del rms[nb:]

        # 2. Suppress mid-pause isolated <=30ms pops (>=60ms silence before & after)
        if suppress_mid:
            fade_len = max(1, int(sample_rate * 0.005))
            i = 6
            while i < nb - 6:
                if rms[i] >= 0.004 and all(rms[k] < 0.002 for k in range(i - 6, i)):
                    j = i
                    while j < nb and rms[j] >= 0.0025:
                        j += 1
                    if (j - i) <= 3 and j + 6 <= nb and all(rms[k] < 0.002 for k in range(j, j + 6)):
                        s0 = max(0, i * hop - fade_len)
                        s1 = min(len(samples), j * hop + fade_len)
                        in_len = min(fade_len, (s1 - s0) // 2)
                        if in_len > 0:
                            for k in range(in_len):
                                g_down = 0.5 * (1.0 + math.cos(math.pi * k / max(1, in_len - 1)))
                                g_up = 0.5 * (1.0 - math.cos(math.pi * k / max(1, in_len - 1)))
                                samples[s0 + k] = int(round(samples[s0 + k] * g_down))
                                samples[s1 - in_len + k] = int(round(samples[s1 - in_len + k] * g_up))
                            for k in range(s0 + in_len, s1 - in_len):
                                samples[k] = 0
                        i = j + 6
                        continue
                i += 1

    n = len(samples)
    if n > 0:
        fade_in = min(int(sample_rate * (fade_in_ms / 1000.0)), n // 4) if fade_in_ms > 0 else 0
        fade_out = min(int(sample_rate * (fade_out_ms / 1000.0)), n // 4) if fade_out_ms > 0 else 0
        for k in range(fade_in):
            gain = 0.5 * (1.0 - math.cos(math.pi * k / max(1, fade_in - 1)))
            samples[k] = int(round(samples[k] * gain))
        for k in range(fade_out):
            gain = 0.5 * (1.0 + math.cos(math.pi * k / max(1, fade_out - 1)))
            idx = n - fade_out + k
            samples[idx] = int(round(samples[idx] * gain))

    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


def _normalize_base_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def _auth_headers(api_key: str | None) -> dict[str, str]:
    key = (api_key or "").strip()
    return {"Authorization": f"Bearer {key}"} if key else {}


def _http_json(
    method: str,
    url: str,
    payload: dict | None = None,
    timeout: int = 60,
    api_key: str | None = None,
) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json", **_auth_headers(api_key)}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(raw)
        except Exception:
            err_json = {"error": raw}
        return exc.code, err_json


def check_health(base_url: str, api_key: str | None = None) -> int:
    status, data = _http_json("GET", f"{base_url}/health", timeout=20, api_key=api_key)
    print(f"Health HTTP {status}:")
    print(json.dumps(data, indent=2, ensure_ascii=False))
    return 0 if status == 200 else 1


def list_voices(base_url: str, api_key: str | None = None) -> int:
    status, data = _http_json("GET", f"{base_url}/v1/voices", timeout=30, api_key=api_key)
    if status != 200:
        print(f"Error HTTP {status}: {data}", file=sys.stderr)
        return 1
    voices = data.get("voices", [])
    print(f"Available voices ({len(voices)}):")
    for v in voices:
        vid = v.get("id", "")
        mode = v.get("mode", "")
        meta = v.get("meta") or {}
        desc = meta.get("description") or meta.get("style") or ""
        gender = meta.get("gender", "")
        age = meta.get("age", "")
        extra = ", ".join(x for x in (gender, age, desc) if x)
        print(f"  - {vid:<14} [{mode}] {extra}")
    return 0


def clone_voice(
    base_url: str,
    voice_id: str,
    ref_audio_path: Path,
    ref_text: str | None,
    lang: str | None,
    mode: str,
    replace: bool,
    api_key: str | None = None,
) -> int:
    audio_bytes = ref_audio_path.read_bytes()
    payload: dict = {
        "voice_id": voice_id,
        "ref_audio_b64": base64.b64encode(audio_bytes).decode("ascii"),
        "mode": mode,
        "replace": replace,
    }
    if ref_text:
        payload["ref_text"] = ref_text
    if lang:
        payload["lang"] = lang

    status, data = _http_json("POST", f"{base_url}/v1/voices", payload=payload, timeout=120, api_key=api_key)
    if status not in (200, 201):
        print(f"Voice clone failed HTTP {status}: {data}", file=sys.stderr)
        return 1
    print("Voice registered successfully:")
    print(json.dumps(data, indent=2, ensure_ascii=False))
    return 0


def split_script_into_chunks(text: str, max_chars: int = 1200) -> list[tuple[str, bool]]:
    """Split a long script into (chunk_text, is_paragraph_end) pairs.

    Splits on paragraph breaks first, then sentence boundaries (Bengali '।' and
    English '.', '?', '!'), then spaces if a single sentence exceeds max_chars.
    """
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n+", text.strip()) if p.strip()]
    chunks: list[tuple[str, bool]] = []

    for para in paragraphs:
        para_clean = re.sub(r"\s+", " ", para).strip()
        if len(para_clean) <= max_chars:
            chunks.append((para_clean, True))
            continue

        sentences = re.split(r"(?<=[।.!?])\s+", para_clean)
        current = ""
        para_chunks: list[str] = []

        for sent in sentences:
            sent = sent.strip()
            if not sent:
                continue
            if len(sent) > max_chars:
                if current:
                    para_chunks.append(current)
                    current = ""
                words = sent.split(" ")
                buf = ""
                for w in words:
                    if buf and len(buf) + 1 + len(w) > max_chars:
                        para_chunks.append(buf)
                        buf = w
                    else:
                        buf = f"{buf} {w}".strip()
                if buf:
                    current = buf
            elif current and len(current) + 1 + len(sent) > max_chars:
                para_chunks.append(current)
                current = sent
            else:
                current = f"{current} {sent}".strip()

        if current:
            para_chunks.append(current)

        for idx, ch in enumerate(para_chunks):
            chunks.append((ch, idx == len(para_chunks) - 1))

    return chunks


def iter_chunk_pcm_frames(
    base_url: str,
    text: str,
    voice: str,
    lang: str | None,
    normalize: bool,
    seed: int | None,
    temperature: float | None,
    top_k: int | None,
    top_p: float | None,
    repetition_penalty: float | None = None,
    api_key: str | None = None,
    retries: int = 3,
    frame_bytes: int = 4096,
):
    """Stream sample-aligned 16-bit PCM frames from POST /v1/audio/speech."""
    payload: dict = {
        "model": "maya3",
        "input": text,
        "voice": voice,
        "response_format": "pcm",
        "normalize": normalize,
    }
    if lang:
        payload["language"] = lang
    if seed is not None:
        payload["seed"] = seed
    if temperature is not None:
        payload["temperature"] = temperature
    if top_k is not None:
        payload["top_k"] = top_k
    if top_p is not None:
        payload["top_p"] = top_p
    if repetition_penalty is not None:
        payload["repetition_penalty"] = repetition_penalty

    body = json.dumps(payload).encode("utf-8")
    url = f"{base_url}/v1/audio/speech"

    for attempt in range(1, retries + 1):
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", **_auth_headers(api_key)},
            method="POST",
        )
        yielded_any = False
        carry = b""
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                while True:
                    raw = resp.read1(frame_bytes) if hasattr(resp, "read1") else resp.read(frame_bytes)
                    if not raw:
                        break
                    data = carry + raw
                    even_len = len(data) & ~1
                    if even_len:
                        yielded_any = True
                        yield data[:even_len]
                    carry = data[even_len:]
                return
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            if exc.code == 503 and attempt < retries and not yielded_any:
                wait_s = 3 * attempt
                print(f"  Server busy (503), retrying in {wait_s}s... ({err_body})", file=sys.stderr)
                time.sleep(wait_s)
                continue
            raise RuntimeError(f"HTTP {exc.code}: {err_body}") from exc
        except urllib.error.URLError as exc:
            if attempt < retries and not yielded_any:
                wait_s = 3 * attempt
                print(f"  Network error ({exc}), retrying in {wait_s}s...", file=sys.stderr)
                time.sleep(wait_s)
                continue
            raise RuntimeError(f"Connection failed: {exc}") from exc

    raise RuntimeError("Exhausted retries")


def synthesize_chunk_pcm(
    base_url: str,
    text: str,
    voice: str,
    lang: str | None,
    normalize: bool,
    seed: int | None,
    temperature: float | None,
    top_k: int | None,
    top_p: float | None,
    repetition_penalty: float | None = None,
    api_key: str | None = None,
    retries: int = 3,
) -> bytes:
    return b"".join(
        iter_chunk_pcm_frames(
            base_url=base_url,
            text=text,
            voice=voice,
            lang=lang,
            normalize=normalize,
            seed=seed,
            temperature=temperature,
            top_k=top_k,
            top_p=top_p,
            repetition_penalty=repetition_penalty,
            api_key=api_key,
            retries=retries,
        )
    )


def synthesize_to_wav(
    base_url: str,
    text: str,
    output_path: Path,
    voice: str = "Anirban",
    lang: str | None = "bn",
    max_chars: int = 1200,
    pause_ms: int = 250,
    normalize: bool = True,
    seed: int | None = None,
    temperature: float | None = None,
    top_k: int | None = None,
    top_p: float | None = None,
    repetition_penalty: float | None = None,
    api_key: str | None = None,
) -> None:
    chunks = split_script_into_chunks(text, max_chars=max_chars)
    if not chunks:
        raise ValueError("Input text is empty.")

    silence_bytes = b"\x00" * (int(SAMPLE_RATE * (pause_ms / 1000.0)) * SAMPLE_WIDTH * CHANNELS)
    pcm_parts: list[bytes] = []

    t_start = time.perf_counter()
    print(f"Synthesizing {len(chunks)} chunk(s) with voice='{voice}', lang='{lang or 'auto'}'...")

    for i, (chunk_text, is_para_end) in enumerate(chunks, start=1):
        t0 = time.perf_counter()
        pcm = synthesize_chunk_pcm(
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
        )
        pcm = clean_pcm_chunk(pcm, sample_rate=SAMPLE_RATE)
        dur_s = len(pcm) / (SAMPLE_RATE * SAMPLE_WIDTH * CHANNELS)
        elapsed_s = time.perf_counter() - t0
        print(f"  [{i}/{len(chunks)}] {len(chunk_text)} chars -> {dur_s:.2f}s audio in {elapsed_s:.2f}s")
        pcm_parts.append(pcm)
        if i < len(chunks) and silence_bytes:
            pcm_parts.append(silence_bytes if is_para_end else silence_bytes[: len(silence_bytes) // 2])

    combined_pcm = b"".join(pcm_parts)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(output_path), "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(combined_pcm)

    total_audio_s = len(combined_pcm) / (SAMPLE_RATE * SAMPLE_WIDTH * CHANNELS)
    print(f"Saved: {output_path} ({total_audio_s:.2f}s audio, total time {time.perf_counter() - t_start:.2f}s)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Maya2 Native remote TTS client via Cloudflare Tunnel")
    parser.add_argument(
        "--url",
        default=os.environ.get("MAYA_TTS_URL", ""),
        help="Cloudflare Tunnel base URL (or set MAYA_TTS_URL env var)",
    )
    parser.add_argument("--health", action="store_true", help="Check server health")
    parser.add_argument("--list-voices", action="store_true", help="List available voices")

    # Voice cloning
    parser.add_argument("--clone-voice", metavar="VOICE_ID", help="Register a new cloned voice ID")
    parser.add_argument("--ref-audio", type=Path, help="Reference WAV/FLAC audio (3-10s) for cloning")
    parser.add_argument("--ref-text", help="Exact transcript of the reference audio")
    parser.add_argument("--clone-mode", default="icl_spk", choices=["icl_spk", "icl", "spk"])
    parser.add_argument("--replace", action="store_true", help="Overwrite existing cloned voice")

    # Synthesis
    parser.add_argument("--text", help="Direct text to synthesize")
    parser.add_argument("--input-file", type=Path, help="Path to a UTF-8 .txt script file")
    parser.add_argument("--output", "-o", type=Path, default=Path("output.wav"), help="Output WAV path")
    parser.add_argument("--voice", default="Anirban", help="Voice name (e.g., Anirban, Ahana, Malini, Vaidehi)")
    parser.add_argument("--lang", default="bn", help="Language code: bn, en, hi, etc. (use 'auto' for script detection)")
    parser.add_argument("--max-chars", type=int, default=1200, help="Max characters per chunk (server max is 4000)")
    parser.add_argument("--pause-ms", type=int, default=250, help="Silence between paragraphs in ms")
    parser.add_argument("--no-normalize", action="store_true", help="Disable bundled text normalization")
    parser.add_argument("--seed", type=int, default=None, help="Optional fixed random seed")
    parser.add_argument("--temperature", type=float, default=None, help="Sampling temperature (0.1..1.5)")
    parser.add_argument("--top-k", type=int, default=None, help="Sampling top_k (1..2048)")
    parser.add_argument("--top-p", type=float, default=None, help="Sampling top_p (0..1]")

    args = parser.parse_args()
    if not args.url:
        parser.error("Provide --url https://xxxx.trycloudflare.com or set MAYA_TTS_URL")

    base_url = _normalize_base_url(args.url)

    if args.health:
        return check_health(base_url)
    if args.list_voices:
        return list_voices(base_url)
    if args.clone_voice:
        if not args.ref_audio or not args.ref_audio.is_file():
            parser.error("--clone-voice requires --ref-audio pointing to an existing WAV/FLAC file")
        lang = None if args.lang == "auto" else args.lang
        return clone_voice(base_url, args.clone_voice, args.ref_audio, args.ref_text, lang, args.clone_mode, args.replace)

    if args.input_file:
        text = args.input_file.read_text(encoding="utf-8")
    elif args.text:
        text = args.text
    else:
        parser.error("Provide --text or --input-file (or --health / --list-voices / --clone-voice)")

    lang = None if args.lang == "auto" else args.lang
    synthesize_to_wav(
        base_url=base_url,
        text=text,
        output_path=args.output,
        voice=args.voice,
        lang=lang,
        max_chars=args.max_chars,
        pause_ms=args.pause_ms,
        normalize=not args.no_normalize,
        seed=args.seed,
        temperature=args.temperature,
        top_k=args.top_k,
        top_p=args.top_p,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
