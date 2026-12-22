"""
POST /tools/transcribe - single-step local audio transcription tool.

Runs faster-whisper locally on the Dell (GTX 1650 SUPER GPU when CUDA is available,
falling back cleanly to CPU int8) without the agent loop. Audio never leaves the machine.

Request (any one of):
  * raw audio bytes as the body (Content-Type: audio/*, video/mp4, application/octet-stream)
  * multipart/form-data with a file field named "file" (or "audio") - if python-multipart is installed
  * JSON {"path": "<audio path>"}  - absolute, or relative to the vault
  * JSON {"audio_base64": "<base64>", "filename": "clip.wav"} (optionally a data: URL)
  * query string ?path=<audio path>

Options (query string or JSON field):
  model         whisper model size, default settings "whisper_model" or "base"
  device        "auto" (default: CUDA if available, else CPU), "cuda", or "cpu"
  compute_type  "int8" (default), "float16", "int8_float16", "float32"
  language      optional ISO-639-1 language code (e.g. "en"); default auto-detect
  vad_filter    true (default) or false
  timestamps    false (default) or true (include per-segment start/end/text)
  sidecar       false (default) or true (if path is in vault, also write AI/Derived/<stem>.transcript.md)
  filename      optional filename hint for raw/base64 uploads (used for extension)

Auth: the service-wide X-API-Key middleware in core.py applies to this route too.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from fastapi import Request

logger = logging.getLogger("assistant")

MAX_AUDIO_BYTES = 100 * 1024 * 1024  # 100 MB safety cap
ALLOWED_MODELS = {
    "tiny", "tiny.en", "base", "base.en", "small", "small.en",
    "medium", "medium.en", "large-v2", "large-v3", "large-v3-turbo", "turbo",
}
_CTYPE_EXT = {
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
    "audio/webm": ".webm",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
}

_MODEL_LOCK = threading.Lock()
_MODEL_CACHE: dict[tuple[str, str, str], object] = {}


def _bool_opt(val, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("1", "true", "yes", "on")


def _resolve_audio_path(raw_path: str, vault: str | None) -> Path | None:
    p = Path(raw_path).expanduser()
    if p.is_file():
        return p
    if vault:
        cand = Path(vault) / raw_path
        if cand.is_file():
            return cand
        try:
            from assistant_core.media.ocr import resolve_image_path
            found = resolve_image_path(vault, raw_path)
            if found and found.is_file():
                return found
        except Exception:
            pass
    return None


def _load_whisper_model(model_size: str, device: str, compute_type: str):
    """Load and cache a WhisperModel. Caller must hold _MODEL_LOCK."""
    from faster_whisper import WhisperModel
    import ctranslate2

    resolved_device = device
    if resolved_device == "auto":
        try:
            resolved_device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        except Exception:
            resolved_device = "cpu"

    key = (model_size, resolved_device, compute_type)
    if key in _MODEL_CACHE:
        return _MODEL_CACHE[key], resolved_device, compute_type

    # Keep only one cached model at a time to protect the 4 GB GPU VRAM.
    _MODEL_CACHE.clear()
    try:
        model = WhisperModel(model_size, device=resolved_device, compute_type=compute_type)
        _MODEL_CACHE[key] = model
        return model, resolved_device, compute_type
    except Exception as exc:
        if resolved_device == "cuda" and device == "auto":
            logger.warning(f"[tools/transcribe] CUDA load failed ({exc}); falling back to CPU int8")
            fallback_key = (model_size, "cpu", "int8")
            model = WhisperModel(model_size, device="cpu", compute_type="int8")
            _MODEL_CACHE[fallback_key] = model
            return model, "cpu", "int8"
        raise


def _decode_audio_ffmpeg(audio_path: Path, sample_rate: int = 16000):
    """Decode any audio/video file to 16 kHz mono float32 numpy array via ffmpeg.
    Bypasses PyAV version mismatches (e.g. PyAV 19 removing metadata_errors)."""
    import shutil
    import subprocess
    import numpy as np

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return str(audio_path)
    cmd = [
        ffmpeg, "-nostdin", "-threads", "0",
        "-i", str(audio_path),
        "-f", "f32le", "-ac", "1", "-acodec", "pcm_f32le", "-ar", str(sample_rate),
        "-",
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()[-300:]
        raise RuntimeError(f"ffmpeg decode failed (rc={proc.returncode}): {err}")
    return np.frombuffer(proc.stdout, dtype=np.float32)


def _run_transcribe(
    audio_path: Path,
    model_size: str,
    device: str,
    compute_type: str,
    language: str | None,
    vad_filter: bool,
    timestamps: bool,
) -> dict:
    audio_input = _decode_audio_ffmpeg(audio_path)
    with _MODEL_LOCK:
        model, actual_device, actual_compute = _load_whisper_model(model_size, device, compute_type)
        try:
            seg_iter, info = model.transcribe(
                audio_input,
                language=language or None,
                vad_filter=vad_filter,
            )
            segments_list = []
            parts = []
            for seg in seg_iter:
                txt = (seg.text or "").strip()
                if txt:
                    parts.append(txt)
                    if timestamps:
                        segments_list.append({
                            "start": round(float(seg.start), 2),
                            "end": round(float(seg.end), 2),
                            "text": txt,
                        })
        except Exception as exc:
            # Some CUDA runtime errors (e.g. missing cublas/cudnn) only surface at first inference.
            if actual_device == "cuda" and device == "auto":
                logger.warning(f"[tools/transcribe] CUDA inference failed ({exc}); retrying on CPU int8")
                _MODEL_CACHE.clear()
                from faster_whisper import WhisperModel
                model = WhisperModel(model_size, device="cpu", compute_type="int8")
                _MODEL_CACHE[(model_size, "cpu", "int8")] = model
                actual_device, actual_compute = "cpu", "int8"
                seg_iter, info = model.transcribe(
                    audio_input,
                    language=language or None,
                    vad_filter=vad_filter,
                )
                segments_list = []
                parts = []
                for seg in seg_iter:
                    txt = (seg.text or "").strip()
                    if txt:
                        parts.append(txt)
                        if timestamps:
                            segments_list.append({
                                "start": round(float(seg.start), 2),
                                "end": round(float(seg.end), 2),
                                "text": txt,
                            })
            else:
                raise

    text = " ".join(parts).strip()
    out = {
        "text": text,
        "language": getattr(info, "language", None),
        "language_probability": round(float(getattr(info, "language_probability", 0.0) or 0.0), 4),
        "duration_seconds": round(float(getattr(info, "duration", 0.0) or 0.0), 2),
        "model": model_size,
        "device": actual_device,
        "compute_type": actual_compute,
    }
    if timestamps:
        out["segments"] = segments_list
    return out


def _write_sidecar(vault: str, source_label: str, stem: str, text: str, rag) -> str:
    from assistant_core.media.audio import DERIVED_DIR

    date = datetime.now().strftime("%Y-%m-%d %H:%M")
    rel = f"{DERIVED_DIR}/{stem}.transcript.md"
    out = Path(vault) / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    bt = chr(96)
    content = (
        f"---\nai-derived: transcript\nsource: {source_label}\ngenerated: {date}\n---\n\n"
        f"# Transcript — {stem}\n\n"
        f"> Local transcription of {bt}{source_label}{bt} ({date}). The audio never left the machine.\n\n"
        f"{text}\n"
    )
    out.write_text(content, encoding="utf-8")
    if rag is not None and getattr(rag, "enabled", False):
        try:
            rag.maybe_index_note(rel, content)
        except Exception as exc:
            logger.debug(f"[tools/transcribe] index of {rel} failed: {exc}")
    return rel


def register_tools_transcribe(app, server) -> None:
    from fastapi.responses import JSONResponse

    @app.post("/tools/transcribe")
    async def tools_transcribe(request: Request):
        t0 = time.monotonic()
        config = getattr(server, "_config", {}) or {}
        vault = config.get("vault_path")
        rag = getattr(server, "_rag", None)
        q = request.query_params
        ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()

        body_path: str | None = None
        data: bytes | None = None
        opts: dict = {}
        source: str | None = None
        filename: str | None = q.get("filename")

        if ctype == "application/json":
            raw = await request.body()
            try:
                payload = json.loads(raw or b"{}")
            except Exception:
                return JSONResponse({"detail": "invalid JSON body"}, status_code=400)
            if not isinstance(payload, dict):
                return JSONResponse({"detail": "JSON body must be an object"}, status_code=400)
            opts = payload
            filename = payload.get("filename") or filename
            if payload.get("path"):
                body_path = str(payload["path"])
            elif payload.get("audio_base64"):
                b64 = str(payload["audio_base64"])
                if b64.startswith("data:") and "," in b64:
                    b64 = b64.split(",", 1)[1]
                try:
                    data = base64.b64decode(b64, validate=False)
                except (binascii.Error, ValueError):
                    return JSONResponse({"detail": "audio_base64 is not valid base64"}, status_code=400)
                source = "base64"
        elif ctype.startswith("multipart/"):
            try:
                form = await request.form()
            except Exception:
                return JSONResponse(
                    {"detail": "multipart upload not supported (python-multipart not installed); send raw audio bytes or JSON"},
                    status_code=400,
                )
            upload = form.get("file") or form.get("audio")
            if upload is None or not hasattr(upload, "read"):
                return JSONResponse({"detail": "multipart form requires a 'file' or 'audio' field"}, status_code=400)
            data = await upload.read()
            filename = getattr(upload, "filename", None) or filename
            source = "multipart"
            for k, v in form.items():
                if k not in ("file", "audio") and not hasattr(v, "read"):
                    opts[k] = v
        elif ctype.startswith("audio/") or ctype in ("video/mp4", "video/webm", "application/octet-stream"):
            data = await request.body()
            source = "bytes"
        elif q.get("path"):
            body_path = str(q.get("path"))
        else:
            raw = await request.body()
            if raw:
                data = raw
                source = "bytes"

        if not body_path and q.get("path"):
            body_path = str(q.get("path"))

        if data is None and not body_path:
            return JSONResponse(
                {"detail": "provide raw audio bytes, JSON {audio_base64}, or path (JSON or ?path=...)"},
                status_code=400,
            )

        if data is not None and len(data) == 0:
            return JSONResponse({"detail": "empty audio payload"}, status_code=400)
        if data is not None and len(data) > MAX_AUDIO_BYTES:
            return JSONResponse({"detail": f"audio exceeds {MAX_AUDIO_BYTES // (1024*1024)} MB limit"}, status_code=413)

        model_size = str(q.get("model") or opts.get("model") or config.get("whisper_model") or "base").strip()
        if model_size not in ALLOWED_MODELS:
            return JSONResponse(
                {"detail": f"unsupported model '{model_size}'; allowed: {sorted(ALLOWED_MODELS)}"},
                status_code=400,
            )
        device = str(q.get("device") or opts.get("device") or "auto").strip().lower()
        if device not in ("auto", "cuda", "cpu"):
            return JSONResponse({"detail": "device must be 'auto', 'cuda', or 'cpu'"}, status_code=400)
        compute_type = str(q.get("compute_type") or opts.get("compute_type") or "int8").strip().lower()
        if compute_type not in ("int8", "float16", "int8_float16", "float32"):
            return JSONResponse({"detail": "compute_type must be int8, float16, int8_float16, or float32"}, status_code=400)
        language = (q.get("language") or opts.get("language") or "").strip() or None
        vad_filter = _bool_opt(q.get("vad_filter") if "vad_filter" in q else opts.get("vad_filter"), default=True)
        timestamps = _bool_opt(q.get("timestamps") if "timestamps" in q else opts.get("timestamps"), default=False)
        want_sidecar = _bool_opt(q.get("sidecar") if "sidecar" in q else opts.get("sidecar"), default=False)

        tmp_path: Path | None = None
        try:
            if body_path:
                resolved = _resolve_audio_path(body_path, vault)
                if not resolved:
                    return JSONResponse({"detail": f"audio file not found: {body_path}"}, status_code=404)
                audio_path = resolved
                filename = filename or resolved.name
                source = "path"
            else:
                ext = Path(filename).suffix.lower() if filename else ""
                if not ext:
                    ext = _CTYPE_EXT.get(ctype, ".wav")
                fd, tmp_name = tempfile.mkstemp(prefix="tools_transcribe_", suffix=ext)
                tmp_path = Path(tmp_name)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                audio_path = tmp_path

            try:
                result = await asyncio.to_thread(
                    _run_transcribe,
                    audio_path,
                    model_size,
                    device,
                    compute_type,
                    language,
                    vad_filter,
                    timestamps,
                )
            except ImportError as exc:
                return JSONResponse(
                    {"detail": f"faster-whisper not installed: {exc}"},
                    status_code=503,
                )
            except Exception as exc:
                logger.exception(f"[tools/transcribe] failed: {exc}")
                return JSONResponse({"detail": f"transcription failed: {exc}"}, status_code=500)

            sidecar_rel = None
            if want_sidecar and vault and result["text"]:
                stem = Path(filename).stem if filename else audio_path.stem
                src_label = body_path or filename or "upload"
                sidecar_rel = await asyncio.to_thread(_write_sidecar, vault, src_label, stem, result["text"], rag)

            ms = int((time.monotonic() - t0) * 1000)
            text = result["text"]
            logger.info(
                f"[tools/transcribe] {source} via faster-whisper/{result['model']} ({result['device']}/{result['compute_type']}): "
                f"{result['duration_seconds']}s audio -> {len(text)} chars in {ms} ms"
            )
            out = {
                "text": text,
                "language": result["language"],
                "language_probability": result["language_probability"],
                "duration_seconds": result["duration_seconds"],
                "model": result["model"],
                "device": result["device"],
                "compute_type": result["compute_type"],
                "engine": "faster-whisper",
                "elapsed_ms": ms,
                "elapsed_seconds": round(ms / 1000, 2),
                "chars": len(text),
                "words": len(text.split()) if text else 0,
                "source": source,
                "filename": filename,
            }
            if timestamps:
                out["segments"] = result.get("segments", [])
            if sidecar_rel:
                out["sidecar"] = sidecar_rel
            return out
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
