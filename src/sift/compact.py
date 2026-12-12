"""The compact text form of a Claude Code session transcript.

Keeps what a reader needs to spot workflows and corrections: the user's
messages, the assistant's text, one line per tool call, and tool results
that were errors. Drops thinking, attachments, bookkeeping records, and
successful tool output, which is most of a transcript's size.
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .readers.base import ERROR_CHARS, TOOL_INPUT_CHARS, USER_TEXT_CHARS, clip

REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)

# The input field that says most about a call, per tool. Other tools fall
# back to their whole input as JSON.
KEY_FIELD = {
    "Bash": "command",
    "Read": "file_path",
    "Edit": "file_path",
    "Write": "file_path",
    "Skill": "skill",
    "Agent": "description",
    "Grep": "pattern",
    "Glob": "pattern",
    "WebFetch": "url",
    "WebSearch": "query",
}


def tool_line(block: dict[str, Any]) -> str:
    name = block.get("name", "?")
    tool_input = block.get("input") or {}
    field = KEY_FIELD.get(name)
    if field and isinstance(tool_input.get(field), str):
        detail = tool_input[field]
    else:
        detail = json.dumps(tool_input, ensure_ascii=False)
    return f"T: {name}: {clip(detail, TOOL_INPUT_CHARS)}"


def result_text(block: dict[str, Any]) -> str:
    content = block.get("content")
    if isinstance(content, list):
        return " ".join(c.get("text", "") for c in content if isinstance(c, dict))
    return content if isinstance(content, str) else ""


def compact_record(record: dict[str, Any]) -> list[str]:
    kind = record.get("type")
    if kind not in ("user", "assistant") or record.get("isMeta"):
        return []
    content = (record.get("message") or {}).get("content")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    lines = []
    for block in content or []:
        block_type = block.get("type")
        if block_type == "text":
            text = REMINDER.sub("", block.get("text", "")).strip()
            if not text:
                continue
            if kind == "user":
                lines.append(f"U: {clip(text, USER_TEXT_CHARS)}")
            else:
                lines.append(f"A: {' '.join(text.split())}")
        elif block_type == "tool_use":
            lines.append(tool_line(block))
        elif block_type == "tool_result" and block.get("is_error"):
            lines.append(f"E: {clip(result_text(block), ERROR_CHARS)}")
    return lines


def records(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as f:
        for raw in f:
            try:
                record = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                yield record


def session_info(path: Path) -> dict[str, str]:
    """The session's id (its file name), the directory it ran in, and its start time."""
    for record in records(path):
        if record.get("cwd"):
            return {"session": path.stem, "directory": record["cwd"], "started": record.get("timestamp", "")}
    return {"session": path.stem, "directory": "", "started": ""}


def entrypoint(path: Path) -> str:
    """How the session was started: "cli" or "claude-desktop" for a person, "sdk-py" or
    "sdk-cli" for a program calling Claude. Empty if the transcript does not say."""
    for record in records(path):
        if record.get("entrypoint"):
            return str(record["entrypoint"])
    return ""


def compact_file(path: Path | str) -> str:
    path = Path(path)
    body = [line for record in records(path) for line in compact_record(record)]
    if not body:
        return ""
    info = session_info(path)
    header = f"# session {info['session']} in {info['directory'] or '?'} at {info['started'] or '?'}"
    return "\n".join([header, *body]) + "\n"
