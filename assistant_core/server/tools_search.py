"""
POST /tools/search (and GET /tools/search) - single-step local vault search tool.

Runs local semantic / hybrid search over the RagService vector store (Ollama
nomic-embed-text + wikilink/tag graph expansion) or structured metadata search,
without the agent loop.

Request:
  * POST /tools/search with JSON {"query": "<text>", ...} (also accepts "q")
  * GET  /tools/search?q=<text>&k=6&mode=hybrid

Options (JSON field or query string):
  query / q        required search string
  k / limit        max results to return, default 6 (clamped 1..50)
  mode             "hybrid" (default: vector + wikilink/tag graph),
                   "vector" (pure semantic cosine similarity),
                   "structured" (assistant_core.query.structured_search: tag:, folder:, near:),
                   "bible" (semantic verse search via VerseIndex)
  folder           optional folder prefix scope (for hybrid/vector modes)
  tag              optional tag scope (for hybrid/vector modes)
  min_score        optional minimum similarity score (default 0.0)
  dedupe_notes     false (default) or true (keep only highest-scoring chunk per note)
  include_text     true (default) or false (include chunk text)
  snippet_chars    optional max chars per result text (0 or omitted = full chunk)
  include_private  false (default) or true (include hits flagged private / under 00 - Private/)

Auth: the service-wide X-API-Key middleware in core.py applies to this route too.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from fastapi import Request

logger = logging.getLogger("assistant")


def _bool_opt(val, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("1", "true", "yes", "on")


def _int_opt(val, default: int, lo: int, hi: int) -> int:
    if val is None or val == "":
        return default
    try:
        n = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _float_opt(val, default: float) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _is_private_path(note_path: str) -> bool:
    norm = (note_path or "").replace("\\", "/").lstrip("/")
    return norm.startswith("00 - Private/") or norm == "00 - Private"


def _run_rag_search(
    rag,
    query: str,
    k: int,
    mode: str,
    folder: str | None,
    tag: str | None,
    min_score: float,
    dedupe_notes: bool,
    include_text: bool,
    snippet_chars: int,
    include_private: bool,
) -> dict[str, Any]:
    from assistant_core.rag.retriever import Retriever

    scope: dict[str, str] | None = None
    if folder or tag:
        scope = {}
        if folder:
            scope["folder"] = folder
        if tag:
            scope["tag"] = tag

    fetch_k = min(100, max(k * 3, k + 10)) if (dedupe_notes or not include_private or min_score > 0) else k

    # Do not block on rag._lock if a background startup reindex is holding it (matches core.py Vault QA).
    lock = getattr(rag, "_lock", None)
    acquired = lock.acquire(timeout=0.5) if lock is not None else False
    try:
        stats = rag.store.stats()
        if stats.get("chunks", 0) == 0:
            return {"results": [], "index_stats": stats, "note": "vector index is empty"}
        retriever = Retriever(
            rag.embedder,
            rag.store,
            weights=rag.config.get("hybrid_weights"),
            hybrid=(mode == "hybrid"),
            depth=int(rag.config.get("hybrid_depth", 1)),
        )
        hits = retriever.retrieve(query, k=fetch_k, scope=scope)
    finally:
        if acquired and lock is not None:
            lock.release()

    results = []
    seen_notes: set[str] = set()
    for h in hits:
        if not include_private and (getattr(h, "private", False) or _is_private_path(h.note_path)):
            continue
        score = round(float(h.score), 4)
        if score < min_score:
            continue
        if dedupe_notes:
            if h.note_path in seen_notes:
                continue
            seen_notes.add(h.note_path)
        item: dict[str, Any] = {
            "note_path": h.note_path,
            "heading": h.heading or "",
            "score": score,
            "source": getattr(h, "source", "vector"),
            "citation": h.citation(),
        }
        if include_text:
            txt = h.text or ""
            if snippet_chars > 0 and len(txt) > snippet_chars:
                txt = txt[:snippet_chars].rstrip() + "..."
            item["text"] = txt
        results.append(item)
        if len(results) >= k:
            break

    return {"results": results, "index_stats": stats}


def _run_structured_search(vault: str, query: str, k: int, include_private: bool) -> dict[str, Any]:
    from assistant_core.query import structured_search

    raw = structured_search(vault, query, limit=k * 2 if not include_private else k)
    results = []
    for row in raw:
        p = row.get("path", "")
        if not include_private and _is_private_path(p):
            continue
        results.append({"note_path": p, "citation": p, "source": "structured"})
        if len(results) >= k:
            break
    return {"results": results}


def register_tools_search(app, server) -> None:
    from fastapi.responses import JSONResponse

    async def _handle_search(request: Request):
        t0 = time.monotonic()
        config = getattr(server, "_config", {}) or {}
        vault = config.get("vault_path")
        rag = getattr(server, "_rag", None)
        q = request.query_params

        opts: dict[str, Any] = {}
        if request.method == "POST":
            ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
            if ctype == "application/json":
                raw = await request.body()
                try:
                    payload = json.loads(raw or b"{}")
                except Exception:
                    return JSONResponse({"detail": "invalid JSON body"}, status_code=400)
                if not isinstance(payload, dict):
                    return JSONResponse({"detail": "JSON body must be an object"}, status_code=400)
                opts = payload

        query = str(q.get("q") or q.get("query") or opts.get("query") or opts.get("q") or "").strip()
        if not query:
            return JSONResponse({"detail": "query (or q) is required"}, status_code=400)

        mode = str(q.get("mode") or opts.get("mode") or "hybrid").strip().lower()
        if mode not in ("hybrid", "vector", "structured", "bible"):
            return JSONResponse(
                {"detail": "mode must be 'hybrid', 'vector', 'structured', or 'bible'"},
                status_code=400,
            )

        k = _int_opt(q.get("k") or q.get("limit") or opts.get("k") or opts.get("limit"), 6, 1, 50)
        folder = (q.get("folder") or opts.get("folder") or "").strip() or None
        tag = (q.get("tag") or opts.get("tag") or "").strip() or None
        min_score = _float_opt(q.get("min_score") if "min_score" in q else opts.get("min_score"), 0.0)
        dedupe_notes = _bool_opt(q.get("dedupe_notes") if "dedupe_notes" in q else opts.get("dedupe_notes"), False)
        include_text = _bool_opt(q.get("include_text") if "include_text" in q else opts.get("include_text"), True)
        snippet_chars = _int_opt(q.get("snippet_chars") or opts.get("snippet_chars"), 0, 0, 20000)
        include_private = _bool_opt(
            q.get("include_private") if "include_private" in q else opts.get("include_private"),
            False,
        )

        try:
            if mode in ("hybrid", "vector"):
                if rag is None:
                    return JSONResponse({"detail": "RAG service is not initialized on server"}, status_code=503)
                data = await asyncio.to_thread(
                    _run_rag_search,
                    rag,
                    query,
                    k,
                    mode,
                    folder,
                    tag,
                    min_score,
                    dedupe_notes,
                    include_text,
                    snippet_chars,
                    include_private,
                )
            elif mode == "structured":
                if not vault:
                    return JSONResponse({"detail": "no vault_path configured on server"}, status_code=500)
                data = await asyncio.to_thread(_run_structured_search, vault, query, k, include_private)
            else:  # bible
                vi = server._verse_index() if hasattr(server, "_verse_index") else None
                if not vi or not vi.ready():
                    return JSONResponse({"detail": "bible verse index is not ready"}, status_code=503)
                hits = await asyncio.to_thread(vi.search, query, k)
                data = {"results": hits}
        except Exception as exc:
            logger.exception(f"[tools/search] failed: {exc}")
            return JSONResponse({"detail": f"search failed: {exc}"}, status_code=500)

        ms = int((time.monotonic() - t0) * 1000)
        results = data.get("results", [])
        logger.info(f"[tools/search] mode={mode} k={k} q={query[:60]!r} -> {len(results)} hit(s) in {ms} ms")
        out: dict[str, Any] = {
            "query": query,
            "mode": mode,
            "count": len(results),
            "results": results,
            "elapsed_ms": ms,
            "elapsed_seconds": round(ms / 1000, 2),
        }
        if "index_stats" in data:
            out["index_stats"] = data["index_stats"]
        if "note" in data:
            out["note"] = data["note"]
        return out

    @app.post("/tools/search")
    async def tools_search_post(request: Request):
        return await _handle_search(request)

    @app.get("/tools/search")
    async def tools_search_get(request: Request):
        return await _handle_search(request)
