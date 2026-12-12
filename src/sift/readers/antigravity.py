"""Read Antigravity (CLI & IDE) conversation transcripts into compact Markdown.

Antigravity stores plain JSONL transcripts at:
    <app_data_dir>/brain/<conversation-id>/.system_generated/logs/transcript.jsonl

Conversation metadata (workspace URIs and parent/subagent nesting) lives in
`<app_data_dir>/conversation_summaries.db`. Subagent conversations
(`parent_conversation_id != ""` or `nesting_depth > 0`) are skipped, just as
Claude Code subagent transcripts are skipped.
"""

import json
import re
import sqlite3
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from ..config import Settings
from .base import ERROR_CHARS, TOOL_INPUT_CHARS, USER_TEXT_CHARS, RawSession, clip

AGENT = "antigravity"
USER_REQUEST = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
EXIT_CODE = re.compile(r"Command exited with code (\d+)\.")

# The argument field that best summarizes each Antigravity tool call.
KEY_FIELD = {
    "run_command": "CommandLine",
    "read_file": "Path",
    "edit_file": "Path",
    "write_file": "Path",
    "invoke_subagent": "Role",
    "search_web": "query",
    "grep_search": "Query",
    "find_by_name": "Pattern",
    "manage_task": "Action",
    "manage_subagents": "Action",
}


@dataclass(frozen=True)
class ConversationMeta:
    directory: str
    is_subagent: bool


def _decode_arg(value: Any) -> Any:
    """Antigravity logs encode tool argument values as JSON strings (e.g. '"ls -la"')."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _workspace_dir(workspace_uris: str) -> str:
    """First `file://` path from the JSON array `workspace_uris`, or empty string."""
    if not workspace_uris:
        return ""
    try:
        uris = json.loads(workspace_uris)
    except json.JSONDecodeError:
        return ""
    if not isinstance(uris, list):
        return ""
    for uri in uris:
        if isinstance(uri, str) and uri.startswith("file://"):
            return unquote(urlparse(uri).path)
    return ""


def load_metadata(app_dirs: list[Path]) -> dict[str, ConversationMeta]:
    """Read workspace paths and subagent flags from each existing `conversation_summaries.db`."""
    meta: dict[str, ConversationMeta] = {}
    for root in app_dirs:
        db = root / "conversation_summaries.db"
        if not db.exists():
            continue
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        except sqlite3.Error:
            continue
        try:
            rows = con.execute(
                "SELECT conversation_id, workspace_uris, parent_conversation_id, nesting_depth "
                "FROM conversation_summaries"
            ).fetchall()
        except sqlite3.Error:
            rows = []
        finally:
            con.close()
        for cid, uris, parent, depth in rows:
            directory = _workspace_dir(uris or "")
            is_subagent = bool(parent) or int(depth or 0) > 0
            existing = meta.get(cid)
            if existing is None:
                meta[cid] = ConversationMeta(directory=directory, is_subagent=is_subagent)
            else:
                meta[cid] = ConversationMeta(
                    directory=existing.directory or directory,
                    is_subagent=existing.is_subagent or is_subagent,
                )
    return meta


def records(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as f:
        for raw in f:
            try:
                record = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                yield record


def user_text(content: str) -> str:
    match = USER_REQUEST.search(content)
    return match.group(1).strip() if match else content.strip()


def tool_line(call: dict[str, Any]) -> str:
    name = str(call.get("name") or "?")
    raw_args = call.get("args") or {}
    decoded = {k: _decode_arg(v) for k, v in raw_args.items()} if isinstance(raw_args, dict) else {}
    field = KEY_FIELD.get(name)
    if field and isinstance(decoded.get(field), str):
        detail = decoded[field]
    else:
        detail = json.dumps(decoded, ensure_ascii=False)
    return f"T: {name}: {clip(detail, TOOL_INPUT_CHARS)}"


def compact_record(record: dict[str, Any]) -> list[str]:
    kind = record.get("type")
    if kind == "USER_INPUT":
        if record.get("source") not in (None, "", "USER_EXPLICIT"):
            return []
        text = user_text(str(record.get("content") or ""))
        return [f"U: {clip(text, USER_TEXT_CHARS)}"] if text else []

    if kind == "PLANNER_RESPONSE":
        lines: list[str] = []
        text = str(record.get("content") or "").strip()
        if text:
            lines.append(f"A: {' '.join(text.split())}")
        for call in record.get("tool_calls") or []:
            if isinstance(call, dict):
                lines.append(tool_line(call))
        return lines

    if kind == "GENERIC":
        status = record.get("status")
        if status == "ERROR":
            err = str(record.get("error") or record.get("content") or "").strip()
            return [f"E: {clip(err, ERROR_CHARS)}"] if err else []
        content = str(record.get("content") or "")
        match = EXIT_CODE.search(content)
        if match and match.group(1) != "0":
            return [f"E: {clip(content, ERROR_CHARS)}"]
    return []


def compact_file(path: Path | str, session: str = "", directory: str = "") -> tuple[str, str]:
    """Return `(compact_text, started)` for an Antigravity `transcript.jsonl`."""
    path = Path(path)
    sid = session or path.parent.parent.parent.name
    started = ""
    body: list[str] = []
    for record in records(path):
        if not started and record.get("created_at"):
            started = str(record["created_at"])
        body.extend(compact_record(record))
    if not body:
        return "", started
    header = f"# session {sid} in {directory or '?'} at {started or '?'}"
    return "\n".join([header, *body]) + "\n", started


def pending_sessions(settings: Settings, existing: dict[str, Path]) -> Iterator[RawSession]:
    """Yield new or changed non-subagent Antigravity sessions ready to be archived."""
    app_dirs = [d for d in settings.antigravity_dirs if d.exists()]
    if not app_dirs:
        return
    meta = load_metadata(app_dirs)
    quiet_ns = (time.time() - settings.quiet_minutes * 60) * 1e9
    seen_ids: set[str] = set()
    for root in app_dirs:
        brain = root / "brain"
        if not brain.is_dir():
            continue
        for path in sorted(brain.glob("*/.system_generated/logs/transcript.jsonl")):
            session_id = path.parent.parent.parent.name
            if session_id in seen_ids:
                continue
            seen_ids.add(session_id)
            info = meta.get(session_id)
            if info and info.is_subagent:
                continue
            mtime_ns = path.stat().st_mtime_ns
            copy = existing.get(session_id)
            if mtime_ns > quiet_ns or (copy and copy.stat().st_mtime_ns == mtime_ns):
                continue
            directory = info.directory if info else ""
            body, started = compact_file(path, session=session_id, directory=directory)
            if not body:
                continue
            yield RawSession(
                session=session_id,
                agent=AGENT,
                directory=directory,
                started=started,
                mtime_ns=mtime_ns,
                body=body,
            )
