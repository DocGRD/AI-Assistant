"""
POST /tools/ocr - single-step OCR tool (REM-70, Dec 18, 2026).

Runs the existing OCR code in assistant_core.media.ocr directly, without the agent loop.

Request (any one of):
  * raw image bytes as the body (Content-Type: image/png, image/jpeg, ...)
  * multipart/form-data with a file field named "file" (or "image") - only if
    python-multipart is installed
  * JSON {"path": "<image path>"}  - absolute, or relative to the vault
  * JSON {"image_base64": "<base64>"} (optionally a data: URL)
  * query string ?path=<image path>

Options (query string or JSON field):
  engine   "tesseract" (default: local, offline, no cloud quota) or
           "vision" (existing analyze_image: free multimodal model, then tesseract)
  lang     tesseract language(s), default "eng"
  private  vision only: true keeps the image away from providers that train on data

Auth: the service-wide X-API-Key middleware in core.py applies to this route too.

Local Tesseract: the binary is not installed system-wide (needs sudo). A user-local
copy lives under ~/opt/tesseract and is reached through the wrapper
~/opt/tesseract/bin/tesseract. Override with settings "tools_ocr_tesseract_cmd".
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
import json
import logging
import os
import shutil
import tempfile
import threading
import time

from fastapi import Request
from pathlib import Path

logger = logging.getLogger("assistant")

MAX_BYTES = 25 * 1024 * 1024
_IMG_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
_LOCAL_TESSERACT = Path.home() / "opt" / "tesseract" / "bin" / "tesseract"

# One OCR at a time (protects the small CPU/RAM and any cloud quota).
_OCR_LOCK = threading.Lock()


def _tesseract_cmd(config: dict) -> str | None:
    configured = str((config or {}).get("tools_ocr_tesseract_cmd", "") or "").strip()
    if configured:
        return configured if Path(configured).is_file() else None
    found = shutil.which("tesseract")
    if found:
        return found
    if _LOCAL_TESSERACT.is_file() and os.access(_LOCAL_TESSERACT, os.X_OK):
        return str(_LOCAL_TESSERACT)
    return None


def _resolve_path(raw: str, vault: str | None) -> Path | None:
    raw = (raw or "").strip().strip('"').strip("'")
    if not raw:
        return None
    p = Path(raw).expanduser()
    if p.is_file():
        return p
    if vault:
        from assistant_core.media.ocr import resolve_image_path
        q = resolve_image_path(vault, raw)
        if q is not None:
            return q
    return None


def _check_image_bytes(data: bytes) -> str | None:
    """Return an error string if data is not a readable image."""
    if not data:
        return "empty image"
    if len(data) > MAX_BYTES:
        return f"image too large (limit {MAX_BYTES // (1024 * 1024)} MB)"
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            im.verify()
    except Exception:
        return "body is not a readable image (png, jpg, webp, gif, bmp, tiff)"
    return None


def _suffix_for(data: bytes) -> str:
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            fmt = (im.format or "PNG").lower()
        return "." + ("jpg" if fmt == "jpeg" else "tiff" if fmt == "tiff" else fmt)
    except Exception:
        return ".png"


def _run_tesseract(image_path: Path, config: dict, lang: str) -> tuple[str, str | None]:
    """Call the existing media.ocr.tesseract_ocr with the local binary configured."""
    from assistant_core.media import ocr as ocr_mod
    cmd = _tesseract_cmd(config)
    if cmd is None:
        return "", "local tesseract is not available"
    try:
        import pytesseract
    except Exception:
        return "", "pytesseract is not installed in the service venv"
    with _OCR_LOCK:
        prev = pytesseract.pytesseract.tesseract_cmd
        pytesseract.pytesseract.tesseract_cmd = cmd
        try:
            if lang and lang != "eng":
                from PIL import Image
                try:
                    text = pytesseract.image_to_string(Image.open(image_path), lang=lang).strip()
                except Exception as exc:
                    logger.warning(f"[tools/ocr] tesseract failed: {exc}")
                    text = ""
            else:
                text = ocr_mod.tesseract_ocr(image_path)
        finally:
            pytesseract.pytesseract.tesseract_cmd = prev
    return text, None


def _run_vision(image_path: Path, vault: str | None, router, config: dict,
                private: bool) -> tuple[str, str | None, str]:
    """Existing analyze_image: multimodal model first, local tesseract fallback."""
    from assistant_core.media import ocr as ocr_mod
    cmd = _tesseract_cmd(config)
    try:
        import pytesseract
        prev = pytesseract.pytesseract.tesseract_cmd
        if cmd:
            pytesseract.pytesseract.tesseract_cmd = cmd
    except Exception:
        pytesseract, prev = None, None
    try:
        with _OCR_LOCK:
            text, err = ocr_mod.analyze_image(vault or image_path.parent, str(image_path),
                                              router, config, private=private)
    finally:
        if pytesseract is not None:
            pytesseract.pytesseract.tesseract_cmd = prev
    return text, err, "vision-or-tesseract"


def register_tools_ocr(app, server) -> None:
    from fastapi.responses import JSONResponse

    @app.post("/tools/ocr")
    async def tools_ocr(request: Request):
        t0 = time.monotonic()
        config = getattr(server, "_config", {}) or {}
        vault = config.get("vault_path")
        q = request.query_params
        ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()

        body_path = None
        data: bytes | None = None
        opts: dict = {}
        source = None

        if ctype == "application/json":
            raw = await request.body()
            try:
                payload = json.loads(raw or b"{}")
            except Exception:
                return JSONResponse({"detail": "invalid JSON body"}, status_code=400)
            if not isinstance(payload, dict):
                return JSONResponse({"detail": "JSON body must be an object"}, status_code=400)
            opts = payload
            if payload.get("path"):
                body_path = str(payload["path"])
            elif payload.get("image_base64"):
                b64 = str(payload["image_base64"])
                if b64.startswith("data:") and "," in b64:
                    b64 = b64.split(",", 1)[1]
                try:
                    data = base64.b64decode(b64, validate=False)
                except (binascii.Error, ValueError):
                    return JSONResponse({"detail": "image_base64 is not valid base64"}, status_code=400)
                source = "base64"
        elif ctype.startswith("multipart/"):
            try:
                form = await request.form()
            except Exception:
                return JSONResponse({"detail": "multipart upload not supported (python-multipart "
                                     "not installed); send raw image bytes or JSON"}, status_code=415)
            up = form.get("file") or form.get("image")
            if up is None or not hasattr(up, "read"):
                if form.get("path"):
                    body_path = str(form.get("path"))
                else:
                    return JSONResponse({"detail": "multipart body needs a file field 'file'"},
                                        status_code=400)
            else:
                data = await up.read()
                source = "upload"
            for k in ("engine", "lang", "private"):
                if form.get(k) is not None:
                    opts[k] = form.get(k)
        else:
            raw = await request.body()
            if raw:
                data = raw
                source = "upload"

        path_arg = q.get("path") or body_path
        tmp_path: Path | None = None
        image_path: Path | None = None

        if data is None and path_arg:
            image_path = _resolve_path(path_arg, vault)
            if image_path is None:
                return JSONResponse({"detail": f"image not found: {path_arg}"}, status_code=404)
            if image_path.suffix.lower() not in _IMG_SUFFIXES:
                return JSONResponse({"detail": "path is not an image file"}, status_code=400)
            try:
                size = image_path.stat().st_size
            except OSError:
                size = 0
            if size > MAX_BYTES:
                return JSONResponse({"detail": "image too large"}, status_code=413)
            source = "path"
        elif data is not None:
            err = _check_image_bytes(data)
            if err:
                code = 413 if "too large" in err else 400
                return JSONResponse({"detail": err}, status_code=code)
        else:
            return JSONResponse({"detail": "send an image: raw bytes, multipart file, "
                                 "JSON image_base64, or a path"}, status_code=400)

        engine = str(q.get("engine") or opts.get("engine") or "tesseract").strip().lower()
        lang = str(q.get("lang") or opts.get("lang") or "eng").strip() or "eng"
        private_raw = q.get("private", opts.get("private", False))
        private = str(private_raw).strip().lower() in ("1", "true", "yes", "on")
        if engine not in ("tesseract", "vision", "auto"):
            return JSONResponse({"detail": "engine must be 'tesseract' or 'vision'"}, status_code=400)

        try:
            if image_path is None:
                fd, name = tempfile.mkstemp(prefix="tools-ocr-", suffix=_suffix_for(data))
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                tmp_path = Path(name)
                image_path = tmp_path

            if engine in ("tesseract", "auto"):
                text, err = await asyncio.to_thread(_run_tesseract, image_path, config, lang)
                used = "tesseract"
                if err:
                    return JSONResponse({"detail": err}, status_code=503)
            else:
                text, err, used = await asyncio.to_thread(
                    _run_vision, image_path, vault, getattr(server, "_router", None), config, private)
                if err and not text:
                    return JSONResponse({"detail": err, "engine": used}, status_code=422)
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

        ms = int((time.monotonic() - t0) * 1000)
        logger.info(f"[tools/ocr] {source} via {used}: {len(text)} chars in {ms} ms")
        return {
            "text": text,
            "chars": len(text),
            "engine": used,
            "lang": lang if used == "tesseract" else None,
            "source": source,
            "filename": image_path.name if source == "path" else None,
            "elapsed_ms": ms,
        }
