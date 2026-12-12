"""Read Grok Build / Grok CLI session logs into compact Markdown.

Supports both JSONL event logs and exported JSON session files (`grok export <id>`)
stored under `~/.grok/sessions/` (or any directory listed in `grok_dirs`).
"""

import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from ..config import Settings
from .base import ERROR_CHARS, TOOL_INPUT_CHARS, USER_TEXT_CHARS, RawSession, clip, sanitize_session_id

AGENT = "grok"
KEY_FIELDS = ("command", "cmd", "path", "file_path", "query", "pattern", "url")
JSON_ID_PEEK = re.compile(r'"(?:session_id|id)"\s*:\s*"([^"\r\n]+)"')


def _extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block.strip())
            elif isinstance(block, dict) and block.get("type") in (None, "text", "output_text", "input_text"):
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
        return " ".join(parts).strip()
    return ""


def _tool_summary(name: str, raw_args: Any) -> str:
    parsed: Any = raw_args
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
        except json.JSONDecodeError:
            return f"T: {name}: {clip(raw_args, TOOL_INPUT_CHARS)}"
    if isinstance(parsed, dict):
        for field in KEY_FIELDS:
            val = parsed.get(field)
            if isinstance(val, str) and val.strip():
                return f"T: {name}: {clip(val, TOOL_INPUT_CHARS)}"
        return f"T: {name}: {clip(json.dumps(parsed, ensure_ascii=False), TOOL_INPUT_CHARS)}"
    return f"T: {name}: {clip(str(parsed or ''), TOOL_INPUT_CHARS)}"


def _compact_message(msg: dict[str, Any]) -> list[str]:
    role = str(msg.get("role") or msg.get("type") or "").lower()
    lines: list[str] = []

    if role == "user":
        text = _extract_text(msg.get("content"))
        if text:
            lines.append(f"U: {clip(text, USER_TEXT_CHARS)}")
        return lines

    if role == "assistant":
        text = _extract_text(msg.get("content"))
        if text:
            lines.append(f"A: {' '.join(text.split())}")
        for call in msg.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            raw_fn = call.get("function")
            fn: dict[str, Any] = raw_fn if isinstance(raw_fn, dict) else call
            name = str(fn.get("name") or call.get("name") or "?")
            args = fn.get("arguments") if "arguments" in fn else fn.get("input", fn.get("args"))
            lines.append(_tool_summary(name, args))
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    lines.append(_tool_summary(str(block.get("name") or "?"), block.get("input")))
        return lines

    if role in ("tool", "tool_result"):
        is_error = bool(msg.get("is_error") or msg.get("error"))
        exit_code = msg.get("exit_code")
        if isinstance(exit_code, int) and exit_code != 0:
            is_error = True
        if is_error:
            err = msg.get("error") or _extract_text(msg.get("content")) or str(msg.get("output") or "")
            if str(err).strip():
                lines.append(f"E: {clip(str(err).strip(), ERROR_CHARS)}")
    return lines


def _load_session_records(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return `(meta, messages)` from a `.json` or `.jsonl` Grok session file."""
    if path.suffix == ".json":
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            return {}, []
        if isinstance(data, dict):
            msgs = data.get("messages") or data.get("events") or []
            return data, [m for m in msgs if isinstance(m, dict)]
        if isinstance(data, list):
            return {}, [m for m in data if isinstance(m, dict)]
        return {}, []

    meta: dict[str, Any] = {}
    messages: list[dict[str, Any]] = []
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if rec.get("type") in ("session", "session_meta", "meta"):
                    payload = rec.get("payload")
                    meta.update(payload if isinstance(payload, dict) else rec)
                    continue
                if not meta:
                    for key in (
                        "session_id",
                        "id",
                        "cwd",
                        "directory",
                        "workspace",
                        "created_at",
                        "timestamp",
                    ):
                        if key in rec and key not in meta:
                            meta[key] = rec[key]
                messages.append(rec)
    except OSError:
        return {}, []
    return meta, messages


def compact_file(path: Path | str) -> tuple[str, str, str, str]:
    """Return `(compact_text, session_id, directory, started)` for a Grok session file."""
    path = Path(path)
    meta, messages = _load_session_records(path)
    session_id = str(meta.get("session_id") or meta.get("id") or path.stem).strip() or path.stem
    directory = str(meta.get("cwd") or meta.get("directory") or meta.get("workspace") or "").strip()
    started = str(meta.get("created_at") or meta.get("started") or meta.get("timestamp") or "").strip()

    body_lines: list[str] = []
    for msg in messages:
        if not started and isinstance(msg.get("timestamp"), str):
            started = msg["timestamp"].strip()
        body_lines.extend(_compact_message(msg))
    if not body_lines:
        return "", session_id, directory, started
    header = f"# session {session_id} in {directory or '?'} at {started or '?'}"
    return "\n".join([header, *body_lines]) + "\n", session_id, directory, started


def _peek_session_id(path: Path) -> str:
    """Cheaply read the leading chunk/line to discover `session_id` without parsing the whole file."""
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            head = f.read(1024)
    except OSError:
        return sanitize_session_id(path.stem)
    if path.suffix == ".jsonl":
        first = next((line.strip() for line in head.splitlines() if line.strip()), "")
        if first:
            try:
                rec = json.loads(first)
                if isinstance(rec, dict):
                    raw_payload = rec.get("payload")
                    payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else rec
                    raw_id = payload.get("session_id") or payload.get("id")
                    if isinstance(raw_id, str) and raw_id.strip():
                        return sanitize_session_id(raw_id)
            except json.JSONDecodeError:
                pass
    else:
        match = JSON_ID_PEEK.search(head)
        if match:
            return sanitize_session_id(match.group(1))
    return sanitize_session_id(path.stem)


def pending_sessions(settings: Settings, existing: dict[str, Path]) -> Iterator[RawSession]:
    """Yield new or changed Grok sessions ready to be archived."""
    dirs = [d for d in settings.grok_dirs if d.exists()]
    if not dirs:
        return
    quiet_ns = (time.time() - settings.quiet_minutes * 60) * 1e9
    seen_ids: set[str] = set()
    for root in dirs:
        paths = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix in (".jsonl", ".json"))
        for path in paths:
            mtime_ns = path.stat().st_mtime_ns
            if mtime_ns > quiet_ns:
                continue
            peeked_id = _peek_session_id(path)
            if peeked_id in seen_ids:
                continue
            copy = existing.get(peeked_id)
            if copy and copy.stat().st_mtime_ns == mtime_ns:
                seen_ids.add(peeked_id)
                continue
            body, raw_session_id, directory, started = compact_file(path)
            session_id = sanitize_session_id(raw_session_id)
            if not body or session_id in seen_ids:
                continue
            seen_ids.add(session_id)
            copy = existing.get(session_id)
            if copy and copy.stat().st_mtime_ns == mtime_ns:
                continue
            yield RawSession(
                session=session_id,
                agent=AGENT,
                directory=directory,
                started=started,
                mtime_ns=mtime_ns,
                body=body,
            )
