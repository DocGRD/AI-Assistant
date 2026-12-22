"""
POST /tools/ingest - single-step document ingestion tool.

Wraps assistant_core.ingest.extract / assistant_core.ingest.ingest and the live
RagService directly, without the agent loop.

Request (any one of):
  * JSON {"path": "<file path>"}  - absolute, or relative to the vault
  * JSON {"text": "<raw text>", "title": "<title>"} - ingest raw text into AI/Library/
  * JSON {"file_base64": "<base64>", "filename": "doc.pdf"} (optionally a data: URL)
  * raw bytes body (text/plain, text/markdown, application/pdf, ...) with ?filename= or ?title=
  * query string ?path=<file path>

Options (query string or JSON field):
  index         true (default) or false — immediately embed/index the ingested note into RAG
  extract_only  false (default) or true — extract pages/text without writing a vault note or indexing
  include_text  false (default) or true — include extracted pages/text in the response
  title         optional document title override (used for raw text or uploads)
  filename      optional filename hint for raw/base64 uploads (determines extractor)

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
import time
from datetime import datetime
from pathlib import Path

from fastapi import Request

logger = logging.getLogger("assistant")

MAX_INGEST_BYTES = 50 * 1024 * 1024  # 50 MB safety cap
_CTYPE_EXT = {
    "text/plain": ".txt",
    "text/markdown": ".md",
    "text/html": ".html",
    "application/pdf": ".pdf",
    "application/epub+zip": ".epub",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/zip": ".zip",
}


def _bool_opt(val, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("1", "true", "yes", "on")


def _resolve_doc_path(raw_path: str, vault: str | None) -> Path | None:
    p = Path(raw_path).expanduser()
    if p.exists():
        return p
    if vault:
        cand = Path(vault) / raw_path
        if cand.exists():
            return cand
    return None


def _try_index_note(rag, rel: str, note: str, wait_s: float = 5.0) -> tuple[bool, str, str | None]:
    """Index rel into rag. If a background reindex currently holds rag._lock,
    queue indexing on a daemon thread so the HTTP request does not hang for minutes."""
    if rag is None:
        return False, "no_rag", None
    lock = getattr(rag, "_lock", None)
    if lock is not None:
        if not lock.acquire(timeout=wait_s):
            import threading
            def _bg():
                try:
                    rag.maybe_index_note(rel, note)
                except Exception as exc:
                    logger.warning(f"[tools/ingest] deferred RAG index failed for {rel}: {exc}")
            threading.Thread(target=_bg, name=f"ingest-idx-{Path(rel).stem}", daemon=True).start()
            return False, "queued_behind_reindex", None
        lock.release()
    try:
        ok = bool(rag.maybe_index_note(rel, note))
        return ok, ("indexed" if ok else "unchanged_or_excluded"), None
    except Exception as exc:
        logger.warning(f"[tools/ingest] RAG index failed for {rel}: {exc}")
        return False, "error", str(exc)


def _ingest_text_note(vault: str, title: str, text: str, source_label: str, rag, do_index: bool) -> dict:
    from assistant_core.ingest.ingest import LIBRARY_DIR, _build_note, _slugify

    date = datetime.now().strftime("%Y-%m-%d")
    slug = _slugify(title or "document")
    rel = f"{LIBRARY_DIR}/{date}-{slug}.md"
    out = Path(vault) / rel
    counter = 1
    while out.exists():
        rel = f"{LIBRARY_DIR}/{date}-{slug}-{counter}.md"
        out = Path(vault) / rel
        counter += 1

    doc = {
        "ok": True,
        "title": title or slug,
        "format": "text",
        "pages": [{"page": 1, "heading": "Content", "text": text}],
    }
    note = _build_note(doc, source_label, date)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(note, encoding="utf-8")

    indexed, index_status, index_error = (
        _try_index_note(rag, rel, note) if do_index else (False, "skipped", None)
    )

    res = {
        "ok": True,
        "source": source_label,
        "title": doc["title"],
        "note_path": rel,
        "format": "text",
        "pages": 1,
        "chars": len(text),
        "indexed": indexed,
        "index_status": index_status,
    }
    if index_error:
        res["index_error"] = index_error
    return res


def _run_ingest_path(
    vault: str,
    src_path: Path,
    config: dict,
    rag,
    do_index: bool,
    extract_only: bool,
    include_text: bool,
    title_override: str | None,
) -> dict:
    from assistant_core.ingest.extract import extract_document
    from assistant_core.ingest.ingest import LIBRARY_DIR, _build_note, _slugify, ingest_file

    if extract_only:
        doc = extract_document(src_path)
        if not doc.get("ok"):
            return {"ok": False, "error": doc.get("error") or "extraction produced no text", "format": doc.get("format")}
        pages = doc.get("pages") or []
        total_chars = sum(len(p.get("text", "")) for p in pages)
        out = {
            "ok": True,
            "extract_only": True,
            "title": title_override or doc.get("title") or src_path.stem,
            "format": doc.get("format"),
            "pages": len(pages),
            "chars": total_chars,
            "indexed": False,
        }
        if include_text or extract_only:
            out["extracted_pages"] = pages
        return out

    # ZIP / directory of HTML files -> delegate to ingest_file
    if src_path.suffix.lower() == ".zip" or src_path.is_dir():
        rep = ingest_file(vault, src_path, config, rag=rag if do_index else None)
        if rep.get("error"):
            return {"ok": False, "error": rep["error"], "format": rep.get("format")}
        return {"ok": True, **rep, "indexed": bool(do_index and rag is not None)}

    doc = extract_document(src_path)
    if not doc.get("ok"):
        return {"ok": False, "error": doc.get("error") or "extraction produced no text", "format": doc.get("format")}

    if title_override:
        doc["title"] = title_override

    date = datetime.now().strftime("%Y-%m-%d")
    slug = _slugify(doc.get("title") or src_path.stem)
    rel = f"{LIBRARY_DIR}/{date}-{slug}.md"
    out_file = Path(vault) / rel
    counter = 1
    while out_file.exists():
        rel = f"{LIBRARY_DIR}/{date}-{slug}-{counter}.md"
        out_file = Path(vault) / rel
        counter += 1

    note = _build_note(doc, str(src_path), date)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(note, encoding="utf-8")

    indexed, index_status, index_error = (
        _try_index_note(rag, rel, note) if do_index else (False, "skipped", None)
    )

    pages = doc.get("pages") or []
    res = {
        "ok": True,
        "source": str(src_path),
        "title": doc.get("title") or src_path.stem,
        "note_path": rel,
        "format": doc.get("format"),
        "pages": len(pages),
        "chars": sum(len(p.get("text", "")) for p in pages),
        "indexed": indexed,
        "index_status": index_status,
    }
    if index_error:
        res["index_error"] = index_error
    if include_text:
        res["extracted_pages"] = pages
    return res


def register_tools_ingest(app, server) -> None:
    from fastapi.responses import JSONResponse

    @app.post("/tools/ingest")
    async def tools_ingest(request: Request):
        t0 = time.monotonic()
        config = getattr(server, "_config", {}) or {}
        vault = config.get("vault_path")
        rag = getattr(server, "_rag", None)
        q = request.query_params
        ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()

        body_path: str | None = None
        raw_text: str | None = None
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
                source = "path"
            elif payload.get("text") is not None:
                raw_text = str(payload["text"]).strip()
                source = "text"
            elif payload.get("file_base64"):
                b64 = str(payload["file_base64"])
                if b64.startswith("data:") and "," in b64:
                    b64 = b64.split(",", 1)[1]
                try:
                    data = base64.b64decode(b64, validate=False)
                except (binascii.Error, ValueError):
                    return JSONResponse({"detail": "file_base64 is not valid base64"}, status_code=400)
                source = "base64"
        elif ctype.startswith("multipart/"):
            try:
                form = await request.form()
            except Exception:
                return JSONResponse(
                    {"detail": "multipart upload not supported (python-multipart not installed); send JSON or raw bytes"},
                    status_code=400,
                )
            upload = form.get("file") or form.get("document")
            if upload is None or not hasattr(upload, "read"):
                return JSONResponse({"detail": "multipart form requires a 'file' or 'document' field"}, status_code=400)
            data = await upload.read()
            filename = getattr(upload, "filename", None) or filename
            source = "multipart"
            for k, v in form.items():
                if k not in ("file", "document") and not hasattr(v, "read"):
                    opts[k] = v
        elif q.get("path"):
            body_path = str(q.get("path"))
            source = "path"
        else:
            raw = await request.body()
            if raw:
                if ctype in ("text/plain", "text/markdown") and not filename:
                    raw_text = raw.decode("utf-8", errors="replace").strip()
                    source = "text"
                else:
                    data = raw
                    source = "bytes"

        if not body_path and raw_text is None and data is None:
            return JSONResponse(
                {"detail": "provide JSON {path}, JSON {text, title}, JSON {file_base64, filename}, raw bytes, or ?path=..."},
                status_code=400,
            )

        extract_only = _bool_opt(q.get("extract_only") if "extract_only" in q else opts.get("extract_only"), default=False)
        if not extract_only and not vault:
            return JSONResponse({"detail": "no vault_path configured on server"}, status_code=500)

        do_index = _bool_opt(q.get("index") if "index" in q else opts.get("index"), default=True)
        include_text = _bool_opt(q.get("include_text") if "include_text" in q else opts.get("include_text"), default=False)
        title_override = (q.get("title") or opts.get("title") or "").strip() or None

        if data is not None and len(data) == 0:
            return JSONResponse({"detail": "empty file payload"}, status_code=400)
        if data is not None and len(data) > MAX_INGEST_BYTES:
            return JSONResponse({"detail": f"file exceeds {MAX_INGEST_BYTES // (1024*1024)} MB limit"}, status_code=413)

        tmp_path: Path | None = None
        try:
            if raw_text is not None:
                if not raw_text:
                    return JSONResponse({"detail": "text is empty"}, status_code=400)
                if extract_only:
                    ms = int((time.monotonic() - t0) * 1000)
                    return {
                        "ok": True,
                        "extract_only": True,
                        "title": title_override or "document",
                        "format": "text",
                        "pages": 1,
                        "chars": len(raw_text),
                        "indexed": False,
                        "extracted_pages": [{"page": 1, "heading": "Content", "text": raw_text}],
                        "elapsed_ms": ms,
                        "elapsed_seconds": round(ms / 1000, 2),
                    }
                res = await asyncio.to_thread(
                    _ingest_text_note,
                    vault,
                    title_override or (Path(filename).stem if filename else "document"),
                    raw_text,
                    filename or "inline-text",
                    rag,
                    do_index,
                )
            else:
                if body_path:
                    resolved = _resolve_doc_path(body_path, vault)
                    if not resolved:
                        return JSONResponse({"detail": f"document not found: {body_path}"}, status_code=404)
                    src_path = resolved
                    filename = filename or resolved.name
                else:
                    ext = Path(filename).suffix.lower() if filename else ""
                    if not ext:
                        ext = _CTYPE_EXT.get(ctype, ".txt")
                    fd, tmp_name = tempfile.mkstemp(prefix="tools_ingest_", suffix=ext)
                    tmp_path = Path(tmp_name)
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(data)
                    src_path = tmp_path

                res = await asyncio.to_thread(
                    _run_ingest_path,
                    vault or "",
                    src_path,
                    config,
                    rag,
                    do_index,
                    extract_only,
                    include_text,
                    title_override or (Path(filename).stem if (tmp_path and filename) else None),
                )

            if not res.get("ok"):
                return JSONResponse({"detail": res.get("error") or "ingest failed", "format": res.get("format")}, status_code=422)

            ms = int((time.monotonic() - t0) * 1000)
            res["input_source"] = source
            res["filename"] = filename
            res["elapsed_ms"] = ms
            res["elapsed_seconds"] = round(ms / 1000, 2)
            logger.info(
                f"[tools/ingest] {source} -> {res.get('note_path') or 'extract_only'} "
                f"({res.get('format')}, {res.get('pages')}p, {res.get('chars')} chars, indexed={res.get('indexed')}) in {ms} ms"
            )
            return res
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
