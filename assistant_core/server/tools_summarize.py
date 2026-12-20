"""
POST /tools/summarize - single-step text summarization tool.

Retooled Dec 19, 2026 (REM-74): the default engine is now a larger free model on Groq
(openai/gpt-oss-120b), because the local qwen2.5:3b summaries were slow (minutes) and
not faithful enough to trust (dropped details, invented "the Mill family").

Request (JSON object), any one of:
  * {"text": "<text to summarize>"}
  * {"path": "<text file the Dell can read>"}  - absolute, or relative to the vault
  * query string ?path=<text file>

Options (JSON field or query string):
  focus       optional: what the summary should keep (e.g. a question)
  max_words   optional: approximate summary length (default 120 for short inputs,
              about a quarter of the input words, 150-400, for inputs over 300 words)
  engine      "groq" (default) or "local". The local qwen2.5:3b model is used ONLY when
              engine=local is asked for explicitly; its result is marked
              "trusted": false. There is no silent fallback to the local model: if Groq
              cannot answer, the request fails with an error.

Privacy: Groq states it does not train on API data. Text is sent only to Groq. Gemini
free tier and NVIDIA free models are deliberately not used as fallbacks.

Groq free-tier limits for openai/gpt-oss-120b (console.groq.com/docs/rate-limits,
checked Dec 19, 2026): 10 requests/min, 100 requests/day, 8,000 tokens/min,
200,000 tokens/day. This endpoint stays well under them:
  * one Groq request at a time (process lock + file lock shared with other processes)
  * at most GROQ_RPM_CAP (5) requests per rolling minute
  * at least GROQ_MIN_GAP_S seconds between requests
  * at most GROQ_TPM_CAP (6,000) tokens per rolling minute (estimated before sending,
    corrected from the response usage)
  * shared daily counter in DAILY_STATE_FILE, capped at GROQ_RPD_CAP (80) requests and
    GROQ_TPD_CAP (150,000) tokens per UTC day; when reached, requests fail with 429
    until the next UTC day instead of risking a provider limit
  * the provider's own x-ratelimit-remaining-* headers are honoured as a safety net
  * HTTP 429: waits for retry-after (with backoff), at most MAX_429_RETRIES times; a
    retry-after longer than MAX_RETRY_WAIT_S means the daily limit, so it stops
Every Groq HTTP attempt counts against the daily counter.

Long input: text longer than CHUNK_CHARS is split on paragraph boundaries
(editing.split_for_edit), each chunk is summarized, and the chunk summaries are
combined in a final pass (map-reduce, at most MAX_LEVELS rounds). Nothing is truncated
silently: if any call fails the request fails, and the response reports "chunked",
"chunks", "levels" and "truncated": false.

Auth: the service-wide X-API-Key middleware in core.py applies to this route too.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Request

logger = logging.getLogger("assistant")

# ---- Groq settings -------------------------------------------------------------
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = os.environ.get("SUMMARIZE_GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_KEY_FILES = [Path.home() / ".config" / "assistant-tools" / "groq-api-key"]
STATE_DIR = Path.home() / ".local" / "state" / "assistant-tools"
DAILY_STATE_FILE = STATE_DIR / "groq-summarize-daily.json"
LOCK_FILE = STATE_DIR / "groq-summarize.lock"

GROQ_LIMIT_RPM, GROQ_LIMIT_RPD, GROQ_LIMIT_TPM, GROQ_LIMIT_TPD = 10, 100, 8000, 200_000
GROQ_RPM_CAP = 5            # half of 10/min
GROQ_MIN_GAP_S = 6.0
GROQ_TPM_CAP = 6000         # 75% of 8,000/min
GROQ_RPD_CAP = 80           # 80% of 100/day
GROQ_TPD_CAP = 150_000      # 75% of 200,000/day
RPD_HEADER_FLOOR = 10       # stop if Groq says fewer than this many daily requests remain
TPD_HEADER_FLOOR = 20_000   # (only if a daily-token header is ever sent)
MAX_429_RETRIES = 3
MAX_RETRY_WAIT_S = 90
MAX_BUDGET_WAIT_S = 75      # longest a request waits for the per-minute budget
GROQ_TIMEOUT = 120
GROQ_MAX_OUTPUT_TOKENS = 3000

CHUNK_CHARS = 16_000        # ~4,000-5,000 tokens: fits the 6,000 TPM budget with the answer
MAX_LEVELS = 3
MAX_INPUT_CHARS = 400_000
MAX_FILE_BYTES = 4 * 1024 * 1024

_SYSTEM = ("You write faithful summaries. Summarize only what the source text actually says. "
           "Never add, infer, guess, or invent names, families, people, places, dates, numbers, "
           "causes, or facts that are not stated in the source. If the source does not name "
           "something, do not name it. Keep the concrete details: names, numbers, dates, and the "
           "main events or points of each part of the text. No preamble, no opinions, no "
           "commentary, no 'this text discusses' filler - just the summary.")

_SUM_LOCK = threading.Lock()   # one summary request at a time in this process


class SummarizeError(Exception):
    def __init__(self, message: str, status: int = 502, extra: dict | None = None):
        super().__init__(message)
        self.status = status
        self.extra = extra or {}


def _resolve_path(raw: str, vault: str | None) -> Path | None:
    raw = (raw or "").strip().strip('"').strip("'")
    if not raw:
        return None
    p = Path(raw).expanduser()
    if p.is_file():
        return p
    if vault:
        q = Path(vault) / raw
        if q.is_file():
            return q
    return None


def _groq_key(config: dict) -> str | None:
    """Key from the dedicated 0600 file, else the Groq key already in the service settings.
    Never logged."""
    for f in GROQ_KEY_FILES:
        try:
            k = f.read_text(encoding="utf-8").strip()
            if k:
                return k
        except OSError:
            pass
    k = str((config or {}).get("groq_api_key") or "").strip()
    return k or None


# ---- shared rate-limit state -----------------------------------------------------
def _utc_day() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _load_daily() -> dict:
    try:
        d = json.loads(DAILY_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    if d.get("day") != _utc_day():
        d = {"day": _utc_day(), "requests": 0, "tokens": 0, "stopped": None}
    d.setdefault("requests", 0)
    d.setdefault("tokens", 0)
    d.setdefault("stopped", None)
    return d


def _save_daily(d: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = DAILY_STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, DAILY_STATE_FILE)


class _Budget:
    """Per-minute window shared by all calls of this process."""
    def __init__(self):
        self.events: list[list[float]] = []   # [time, tokens]
        self.last = 0.0

    def _prune(self, now: float) -> None:
        self.events = [e for e in self.events if now - e[0] < 60]

    def wait_needed(self, est_tokens: int) -> float:
        now = time.monotonic()
        self._prune(now)
        waits = [0.0, GROQ_MIN_GAP_S - (now - self.last)]
        if len(self.events) >= GROQ_RPM_CAP:
            waits.append(60 - (now - self.events[-GROQ_RPM_CAP][0]) + 0.1)
        used = sum(e[1] for e in self.events)
        if self.events and used + est_tokens > GROQ_TPM_CAP:
            # wait until enough older events leave the window
            run = used
            for t, tok in self.events:
                run -= tok
                if run + est_tokens <= GROQ_TPM_CAP:
                    waits.append(60 - (now - t) + 0.1)
                    break
        return max(waits)

    def record(self, tokens: int) -> int:
        now = time.monotonic()
        self.last = now
        self.events.append([now, tokens])
        return len(self.events) - 1

    def correct(self, idx: int, tokens: int) -> None:
        if 0 <= idx < len(self.events):
            self.events[idx][1] = tokens


_BUDGET = _Budget()


def _estimate_tokens(prompt: str, max_out: int) -> int:
    return int(len(prompt) / 3.5) + len(_SYSTEM) // 3 + min(max_out, 1200) + 50


def _parse_duration(s: str | None) -> float | None:
    """Groq reset headers look like '7.66s', '2m59.56s', '1h2m3s'."""
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    import re
    total, num = 0.0, ""
    for ch in s:
        if ch.isdigit() or ch == ".":
            num += ch
        elif ch in "hms" and num:
            total += float(num) * {"h": 3600, "m": 60, "s": 1}[ch]
            num = ""
    return total or None


class _GroqRun:
    """State for one summarize request."""
    def __init__(self, config: dict):
        self.key = _groq_key(config)
        self.calls = 0
        self.retries_429 = 0
        self.waited_s = 0.0
        self.tokens = 0
        self.cap_hits = 0


def _groq_chat(prompt: str, run: _GroqRun, max_out: int = GROQ_MAX_OUTPUT_TOKENS) -> str:
    if not run.key:
        raise SummarizeError("no Groq API key is configured on the Dell; nothing was summarized", 503)
    body = json.dumps({
        "model": GROQ_MODEL,
        "messages": [{"role": "system", "content": _SYSTEM},
                     {"role": "user", "content": prompt}],
        "max_completion_tokens": max_out,
        "temperature": 0.2,
        "reasoning_effort": "low",
    }).encode("utf-8")
    est = _estimate_tokens(prompt, max_out)
    if est > GROQ_TPM_CAP:
        raise SummarizeError("one piece of text is too large for the per-minute token budget", 413)

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    attempt_429 = 0
    while True:
        with open(LOCK_FILE, "a+") as lf:
            os.chmod(LOCK_FILE, 0o600)
            fcntl.flock(lf, fcntl.LOCK_EX)       # one Groq request at a time across processes
            try:
                # daily budget (shared counter file)
                day = _load_daily()
                if day["stopped"] or day["requests"] >= GROQ_RPD_CAP or day["tokens"] >= GROQ_TPD_CAP:
                    raise SummarizeError(
                        f"Groq daily free-tier budget for summaries is used up for today (UTC): "
                        f"{day['requests']} requests, {day['tokens']} tokens"
                        + (f"; stopped because {day['stopped']}" if day["stopped"] else "")
                        + ". Try again after 00:00 UTC (7 PM ET), or ask for engine=local "
                        "(untrusted small local model). Nothing was summarized.", 429,
                        {"daily_requests": day["requests"], "daily_tokens": day["tokens"]})
                # per-minute budget
                waited = 0.0
                while True:
                    w = _BUDGET.wait_needed(est)
                    if w <= 0:
                        break
                    if waited + w > MAX_BUDGET_WAIT_S:
                        raise SummarizeError("Groq per-minute budget is busy; try again in a minute. "
                                             "Nothing was summarized.", 429)
                    time.sleep(w)
                    waited += w
                    run.waited_s += w
                idx = _BUDGET.record(est)
                day["requests"] += 1
                day["tokens"] += est
                _save_daily(day)

                req = urllib.request.Request(GROQ_URL, data=body, headers={
                    "Authorization": f"Bearer {run.key}",
                    "Content-Type": "application/json",
                    "User-Agent": "assistant-tools-summarize/2.0",
                })
                status, data, hdrs, err_body = None, None, {}, ""
                try:
                    with urllib.request.urlopen(req, timeout=GROQ_TIMEOUT) as resp:   # noqa: S310
                        status = resp.status
                        hdrs = {k.lower(): v for k, v in resp.headers.items()}
                        data = json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    status = exc.code
                    hdrs = {k.lower(): v for k, v in (exc.headers or {}).items()}
                    try:
                        err_body = exc.read().decode("utf-8", "replace")[:300]
                    except Exception:
                        err_body = ""
                except Exception as exc:
                    raise SummarizeError(f"Groq request failed: {type(exc).__name__}; "
                                         "nothing was summarized", 502)

                run.calls += 1
                day = _load_daily()
                if data is not None:
                    used = int((data.get("usage") or {}).get("total_tokens") or est)
                    _BUDGET.correct(idx, used)
                    day["tokens"] += used - est
                    run.tokens += used
                # provider safety net: honour remaining daily requests
                try:
                    rem_r = int(hdrs.get("x-ratelimit-remaining-requests", ""))
                    if rem_r < RPD_HEADER_FLOOR:
                        day["stopped"] = f"Groq reported only {rem_r} daily requests left"
                except ValueError:
                    pass
                if status == 429:
                    ra = _parse_duration(hdrs.get("retry-after"))
                    if ra is None or ra > MAX_RETRY_WAIT_S:
                        day["stopped"] = "Groq returned 429 with a long or missing retry-after (daily limit)"
                _save_daily(day)
            finally:
                fcntl.flock(lf, fcntl.LOCK_UN)

        if status == 429:
            ra = _parse_duration(hdrs.get("retry-after"))
            if ra is None or ra > MAX_RETRY_WAIT_S or attempt_429 >= MAX_429_RETRIES:
                raise SummarizeError("Groq rate limit reached (HTTP 429); stopping rather than "
                                     "retrying further. Nothing was summarized.", 429)
            attempt_429 += 1
            run.retries_429 += 1
            wait = ra + 1 + 2 ** attempt_429
            logger.warning(f"[tools/summarize] Groq 429; waiting {wait:.1f}s (retry {attempt_429})")
            time.sleep(wait)
            run.waited_s += wait
            continue
        if status in (401, 403):
            raise SummarizeError(f"Groq rejected the API key (HTTP {status}); nothing was summarized", 502)
        if status != 200 or data is None:
            msg = ""
            try:
                msg = (json.loads(err_body).get("error") or {}).get("message", "")[:200]
            except Exception:
                msg = ""
            raise SummarizeError(f"Groq returned HTTP {status}{': ' + msg if msg else ''}; "
                                 "nothing was summarized", 502)
        try:
            choice = data["choices"][0]
            text = (choice["message"].get("content") or "").strip()
        except Exception:
            raise SummarizeError("Groq returned an unexpected response; nothing was summarized", 502)
        if not text:
            raise SummarizeError("Groq returned an empty summary; nothing was summarized", 502)
        if choice.get("finish_reason") == "length":
            run.cap_hits += 1
        return text


def _groq_piece(text: str, run: _GroqRun, focus: str, max_words: int | None, combining: bool = False) -> str:
    focus_line = f"Keep everything relevant to this: {focus}\n\n" if focus else ""
    length_line = f" Aim for about {max_words} words." if max_words else ""
    what = ("Combine the following partial summaries, in order, into one summary"
            if combining else "Summarize the following text")
    prompt = f"{focus_line}{what}.{length_line}\n\n{text}"
    return _groq_chat(prompt, run)


def _default_max_words(text: str, given: int | None) -> int:
    if given:
        return given
    words = len(text.split())
    if words <= 300:
        return 120
    return max(150, min(400, words // 4))


def summarize_groq(text: str, config: dict, focus: str = "", max_words: int | None = None) -> dict:
    from assistant_core.editing import split_for_edit
    run = _GroqRun(config)
    mw = _default_max_words(text, max_words)
    if len(text) <= CHUNK_CHARS:
        summary = _groq_piece(text, run, focus, mw)
        res = {"summary": summary, "chunked": False, "chunks": 1, "levels": 1}
    else:
        current, levels, first_chunks = text, 0, 0
        for _ in range(MAX_LEVELS):
            chunks = split_for_edit(current, max_chars=CHUNK_CHARS)
            if len(chunks) <= 1 and levels > 0:
                break
            if levels == 0:
                first_chunks = len(chunks)
            parts = [_groq_piece(c, run, focus, max(120, mw // max(1, len(chunks)) + 40)) for c in chunks]
            levels += 1
            current = "\n\n".join(parts)
            if len(current) <= CHUNK_CHARS:
                break
        combined = len(current) <= CHUNK_CHARS
        summary = _groq_piece(current, run, focus, mw, combining=True) if combined else current
        res = {"summary": summary, "chunked": True, "chunks": first_chunks, "levels": levels,
               "chunk_chars": CHUNK_CHARS, "final_combine": combined}
    day = _load_daily()
    res.update({"model": GROQ_MODEL, "provider": "groq", "trusted": True,
                "model_calls": run.calls, "truncated": False, "output_cap_hits": run.cap_hits,
                "rate_limit": {"retries_429": run.retries_429, "waited_seconds": round(run.waited_s, 1),
                               "daily_requests_used": day["requests"], "daily_request_cap": GROQ_RPD_CAP,
                               "daily_tokens_used": day["tokens"], "daily_token_cap": GROQ_TPD_CAP,
                               "day_utc": day["day"]}})
    return res


# ---- explicit local opt-in (kept from the Dec 18 version, not the default) ----------
LOCAL_CALL_TIMEOUT = 900
LOCAL_CHUNK_CHARS = 5000


def _local_chat(prompt: str, config: dict, max_tokens: int) -> tuple[str | None, str | None]:
    from assistant_core import local_llm
    body = json.dumps({
        "model": local_llm.model_name(config),
        "messages": [{"role": "system", "content": _SYSTEM},
                     {"role": "user", "content": prompt}],
        "max_tokens": max_tokens, "temperature": 0.2, "stream": False,
    }).encode("utf-8")
    try:
        req = urllib.request.Request(f"{local_llm._base_url(config)}/chat/completions", data=body,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=LOCAL_CALL_TIMEOUT) as resp:   # noqa: S310
            data = json.loads(resp.read().decode("utf-8"))
        choice = data["choices"][0]
        return ((choice["message"]["content"] or "").strip() or None), choice.get("finish_reason")
    except Exception as exc:
        logger.warning(f"[tools/summarize] local model call failed: {exc}")
        return None, None


def summarize_local(text: str, config: dict, focus: str = "", max_words: int | None = None) -> dict:
    from assistant_core import local_llm
    from assistant_core.editing import split_for_edit
    if not local_llm.available(config, force=True):
        raise SummarizeError("local model (Ollama) is not reachable on the Dell", 503)
    calls, caps = 0, 0

    def piece(t: str, mw: int | None, mt: int) -> str:
        nonlocal calls, caps
        fl = f"Keep everything relevant to this: {focus}\n\n" if focus else ""
        ll = f" Keep it to about {mw} words or fewer." if mw else ""
        out, fin = _local_chat(f"{fl}Summarize the following text.{ll}\n\n{t}", config, mt)
        calls += 1
        if not out:
            raise SummarizeError("local model returned no summary; nothing was summarized", 502)
        caps += fin == "length"
        return out

    mw = max_words or 120
    if len(text) <= LOCAL_CHUNK_CHARS:
        s = piece(text, mw, 400)
        res = {"summary": s, "chunked": False, "chunks": 1, "levels": 1}
    else:
        chunks = split_for_edit(text, max_chars=LOCAL_CHUNK_CHARS)
        parts = [piece(c, 110, 200) for c in chunks]
        joined = "\n\n".join(parts)
        combined = len(joined) <= LOCAL_CHUNK_CHARS
        s = piece(joined, mw, 400) if combined else joined
        res = {"summary": s, "chunked": True, "chunks": len(chunks), "levels": 1, "final_combine": combined}
    res.update({"model": local_llm.model_name(config), "provider": "ollama-local", "trusted": False,
                "model_calls": calls, "truncated": False, "output_cap_hits": caps,
                "note": "explicit engine=local: small local model, summaries may drop or invent details"})
    return res


def _run(text: str, config: dict, focus: str, max_words: int | None, engine: str) -> dict:
    with _SUM_LOCK:
        if engine == "local":
            return summarize_local(text, config, focus, max_words)
        return summarize_groq(text, config, focus, max_words)


def register_tools_summarize(app, server) -> None:
    from fastapi.responses import JSONResponse

    @app.post("/tools/summarize")
    async def tools_summarize(request: Request):
        t0 = time.monotonic()
        config = getattr(server, "_config", {}) or {}
        vault = config.get("vault_path")
        q = request.query_params
        ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()

        payload: dict = {}
        if ctype == "application/json":
            raw = await request.body()
            try:
                payload = json.loads(raw or b"{}")
            except Exception:
                return JSONResponse({"detail": "invalid JSON body"}, status_code=400)
            if not isinstance(payload, dict):
                return JSONResponse({"detail": "JSON body must be an object"}, status_code=400)
        elif ctype.startswith("multipart/") or ctype == "application/x-www-form-urlencoded":
            try:
                form = await request.form()
            except Exception:
                return JSONResponse({"detail": "form body not supported; send JSON"}, status_code=415)
            payload = {k: form.get(k) for k in ("text", "path", "focus", "max_words", "engine")
                       if form.get(k) is not None}

        text = payload.get("text")
        if text is not None and not isinstance(text, str):
            return JSONResponse({"detail": "'text' must be a string"}, status_code=400)
        path_arg = q.get("path") or payload.get("path")
        source = filename = None

        if text is not None and text.strip():
            source = "text"
        elif path_arg:
            p = _resolve_path(str(path_arg), vault)
            if p is None:
                return JSONResponse({"detail": f"file not found: {path_arg}"}, status_code=404)
            try:
                if p.stat().st_size > MAX_FILE_BYTES:
                    return JSONResponse({"detail": "file too large"}, status_code=413)
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                return JSONResponse({"detail": f"cannot read file: {exc}"}, status_code=400)
            source, filename = "path", p.name
        else:
            return JSONResponse({"detail": "send JSON {\"text\": ...} or {\"path\": ...}"}, status_code=400)

        text = text.strip()
        if not text:
            return JSONResponse({"detail": "the file is empty"}, status_code=400)
        if len(text) > MAX_INPUT_CHARS:
            return JSONResponse({"detail": f"text too long ({len(text)} chars; limit {MAX_INPUT_CHARS}). "
                                 "Nothing was summarized or truncated."}, status_code=413)

        engine = str(q.get("engine") or payload.get("engine") or "groq").strip().lower()
        if engine not in ("groq", "local"):
            return JSONResponse({"detail": "engine must be 'groq' (default) or 'local'"}, status_code=400)
        focus = str(q.get("focus") or payload.get("focus") or "").strip()
        max_words = None
        if q.get("max_words") or payload.get("max_words"):
            try:
                max_words = int(q.get("max_words") or payload.get("max_words"))
            except (TypeError, ValueError):
                return JSONResponse({"detail": "max_words must be an integer"}, status_code=400)
            max_words = max(20, min(max_words, 600))

        try:
            result = await asyncio.to_thread(_run, text, config, focus, max_words, engine)
        except SummarizeError as exc:
            return JSONResponse({"detail": str(exc), "engine": engine, **exc.extra}, status_code=exc.status)

        ms = int((time.monotonic() - t0) * 1000)
        summary = result["summary"]
        logger.info(f"[tools/summarize] {source} via {result['provider']}/{result['model']}: {len(text)} -> "
                    f"{len(summary)} chars, {result['model_calls']} call(s), in {ms} ms")
        out = {
            "summary": summary,
            "model": result["model"],
            "provider": result["provider"],
            "engine": engine,
            "trusted": result["trusted"],
            "elapsed_ms": ms,
            "elapsed_seconds": round(ms / 1000, 2),
            "input_chars": len(text),
            "summary_chars": len(summary),
            "input_words": len(text.split()),
            "summary_words": len(summary.split()),
            "source": source,
            "filename": filename,
            "chunked": result["chunked"],
            "chunks": result["chunks"],
            "levels": result["levels"],
            "model_calls": result["model_calls"],
            "truncated": result["truncated"],
            "final_combine": result.get("final_combine"),
            "output_cap_hits": result.get("output_cap_hits", 0),
        }
        if "rate_limit" in result:
            out["rate_limit"] = result["rate_limit"]
        if "note" in result:
            out["note"] = result["note"]
        return out
