"""Read OpenAI Codex CLI session rollouts into compact Markdown.

Codex stores JSONL rollout logs under `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`.
Each file begins with a `session_meta` record (session id, timestamp, cwd, source)
followed by `response_item` and/or `event_msg` records. Subagent rollouts are skipped.
"""

import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from ..config import Settings
from .base import ERROR_CHARS, TOOL_INPUT_CHARS, USER_TEXT_CHARS, RawSession, clip, sanitize_session_id

AGENT = "codex"
EXIT_CODE = re.compile(r"(?:Process exited with code|Exit code:)\s*(\d+)", re.I)
KEY_FIELDS = ("cmd", "command", "path", "file_path", "pattern", "query", "url", "patch")
BOILERPLATE_PREFIXES = ("<environment_context>", "<INSTRUCTIONS>", "# AGENTS.md instructions")


def _records(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8", errors="replace") as f:
        for raw in f:
            raw = raw.strip()
            if not raw:
                continue
            try:
                record = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                yield record


def _extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block.strip())
            elif isinstance(block, dict):
                text = block.get("text") or block.get("input_text") or block.get("output_text")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
        return " ".join(parts).strip()
    return ""


def _is_boilerplate(text: str) -> bool:
    stripped = text.lstrip()
    return any(stripped.startswith(prefix) for prefix in BOILERPLATE_PREFIXES)


def _is_subagent(source: Any) -> bool:
    if isinstance(source, str):
        return "subagent" in source.lower()
    if isinstance(source, dict):
        return "subagent" in source or any("subagent" in str(k).lower() for k in source)
    return False


def _format_tool_input(raw_args: Any) -> str:
    parsed: Any = raw_args
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
        except json.JSONDecodeError:
            return raw_args
    if isinstance(parsed, dict):
        for field in KEY_FIELDS:
            val = parsed.get(field)
            if isinstance(val, str) and val.strip():
                return val
            if isinstance(val, list) and val and all(isinstance(v, str) for v in val):
                return " ".join(val)
        return json.dumps(parsed, ensure_ascii=False)
    return str(parsed or "")


def _error_from_output(output: Any) -> str:
    text = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
    if not text:
        return ""
    match = EXIT_CODE.search(text)
    if match and match.group(1) != "0":
        return clip(text, ERROR_CHARS)
    return ""


def compact_file(path: Path | str) -> tuple[str, str, str, str, bool]:
    """Return `(compact_text, session_id, directory, started, is_subagent)` for a Codex rollout."""
    path = Path(path)
    session_id = path.stem
    directory = ""
    started = ""
    is_subagent = False

    response_lines: list[str] = []
    event_lines: list[str] = []
    saw_response_messages = False

    for record in _records(path):
        kind = record.get("type")
        payload = record.get("payload")
        if not isinstance(payload, dict):
            payload = {}

        if not started and isinstance(record.get("timestamp"), str):
            started = record["timestamp"]

        if kind == "session_meta":
            if isinstance(payload.get("id"), str) and payload["id"].strip():
                session_id = payload["id"].strip()
            if isinstance(payload.get("cwd"), str) and payload["cwd"].strip():
                directory = payload["cwd"].strip()
            if isinstance(payload.get("timestamp"), str) and payload["timestamp"].strip():
                started = payload["timestamp"].strip()
            if _is_subagent(payload.get("source")):
                is_subagent = True
            continue

        if kind == "response_item":
            item_type = payload.get("type")
            if item_type == "message":
                role = payload.get("role")
                text = _extract_text(payload.get("content"))
                if not text:
                    continue
                if role == "user":
                    if _is_boilerplate(text):
                        continue
                    saw_response_messages = True
                    response_lines.append(f"U: {clip(text, USER_TEXT_CHARS)}")
                elif role == "assistant":
                    saw_response_messages = True
                    response_lines.append(f"A: {' '.join(text.split())}")
            elif item_type in ("function_call", "custom_tool_call"):
                name = str(payload.get("name") or "?")
                raw_args = payload.get("arguments")
                if raw_args is None:
                    raw_args = payload.get("input")
                detail = _format_tool_input(raw_args)
                response_lines.append(f"T: {name}: {clip(detail, TOOL_INPUT_CHARS)}")
            elif item_type in ("function_call_output", "custom_tool_call_output"):
                err = _error_from_output(payload.get("output"))
                if err:
                    response_lines.append(f"E: {err}")
            continue

        if kind == "event_msg":
            ev_type = payload.get("type")
            msg = payload.get("message")
            if ev_type == "user_message" and isinstance(msg, str) and msg.strip():
                event_lines.append(f"U: {clip(msg.strip(), USER_TEXT_CHARS)}")
            elif ev_type == "agent_message" and isinstance(msg, str) and msg.strip():
                event_lines.append(f"A: {' '.join(msg.split())}")

    body_lines = response_lines if saw_response_messages or response_lines else event_lines
    if not body_lines:
        return "", session_id, directory, started, is_subagent
    header = f"# session {session_id} in {directory or '?'} at {started or '?'}"
    return "\n".join([header, *body_lines]) + "\n", session_id, directory, started, is_subagent


def _peek_session_meta(path: Path) -> tuple[str, bool]:
    """Read only the first record to cheaply discover `(session_id, is_subagent)`."""
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except json.JSONDecodeError:
                    break
                if isinstance(rec, dict) and rec.get("type") == "session_meta":
                    raw_payload = rec.get("payload")
                    payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
                    sid = str(payload.get("id") or "").strip() or path.stem
                    return sanitize_session_id(sid), _is_subagent(payload.get("source"))
                break
    except OSError:
        pass
    return sanitize_session_id(path.stem), False


def pending_sessions(settings: Settings, existing: dict[str, Path]) -> Iterator[RawSession]:
    """Yield new or changed non-subagent Codex sessions ready to be archived."""
    dirs = [d for d in settings.codex_dirs if d.exists()]
    if not dirs:
        return
    quiet_ns = (time.time() - settings.quiet_minutes * 60) * 1e9
    seen_ids: set[str] = set()
    for root in dirs:
        for path in sorted(root.rglob("*.jsonl")):
            if not path.is_file():
                continue
            mtime_ns = path.stat().st_mtime_ns
            if mtime_ns > quiet_ns:
                continue
            peeked_id, peeked_sub = _peek_session_meta(path)
            if peeked_sub or peeked_id in seen_ids:
                continue
            copy = existing.get(peeked_id)
            if copy and copy.stat().st_mtime_ns == mtime_ns:
                seen_ids.add(peeked_id)
                continue
            body, raw_session_id, directory, started, is_subagent = compact_file(path)
            session_id = sanitize_session_id(raw_session_id)
            if is_subagent or not body or session_id in seen_ids:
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
