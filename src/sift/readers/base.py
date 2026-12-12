"""Shared data contract and text clipping helpers for all agent session readers."""

import hashlib
import re
from dataclasses import dataclass

TOOL_INPUT_CHARS = 300
ERROR_CHARS = 300
USER_TEXT_CHARS = 2000
SESSION_ID_BAD = re.compile(r"[^A-Za-z0-9.-]+")


def clip(text: str, limit: int) -> str:
    """Collapse whitespace and truncate `text` to at most `limit` characters."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def sanitize_session_id(raw: str) -> str:
    """Return a filesystem-safe, underscore-free session id for archive filenames.

    Archive filenames use `_` as the field separator (`<date>_<repo>_<agent>_<session>.md`)
    and recover the session id via `rsplit("_", 1)[-1]`. Preserves standard UUIDs and
    hyphenated IDs unchanged while preventing path traversal and `_`-split mismatches.
    """
    cleaned = SESSION_ID_BAD.sub("-", raw.strip())
    # Collapse repeated dots so `..` can never appear in a filename.
    cleaned = re.sub(r"\.{2,}", "-", cleaned).strip(".-")
    if not cleaned:
        digest = hashlib.sha1(raw.encode("utf-8", errors="replace"), usedforsecurity=False).hexdigest()[:12]
        return f"session-{digest}"
    return cleaned


@dataclass(frozen=True)
class RawSession:
    """One compacted, non-subagent session yielded by an agent reader."""

    session: str
    agent: str
    directory: str
    started: str
    mtime_ns: int
    body: str
