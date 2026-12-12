"""Read Claude Code session transcripts into compact Markdown."""

import time
from collections.abc import Iterator
from pathlib import Path

from .. import compact
from ..config import Settings
from .base import RawSession

AGENT = "claude-code"


def pending_sessions(settings: Settings, existing: dict[str, Path]) -> Iterator[RawSession]:
    """Yield new or changed human-started Claude Code main sessions ready to be archived."""
    quiet_ns = (time.time() - settings.quiet_minutes * 60) * 1e9
    for path in settings.projects_dir.glob("*/*.jsonl"):
        mtime_ns = path.stat().st_mtime_ns
        copy = existing.get(path.stem)
        if mtime_ns > quiet_ns or (copy and copy.stat().st_mtime_ns == mtime_ns):
            continue
        if compact.entrypoint(path) not in settings.entrypoints:
            continue
        body = compact.compact_file(path)
        if not body:
            continue
        info = compact.session_info(path)
        yield RawSession(
            session=info["session"],
            agent=AGENT,
            directory=info["directory"],
            started=info["started"],
            mtime_ns=mtime_ns,
            body=body,
        )
