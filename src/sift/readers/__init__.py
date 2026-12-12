"""Agent transcript readers feeding `sift archive`.

Each reader inspects one coding agent's local logs and yields `RawSession`
objects containing compact Markdown (`U:` / `A:` / `T:` / `E:`). Add a new
agent (Codex, Grok Build, etc.) by adding a module here and registering it in
`READERS`.
"""

from collections.abc import Callable, Iterator
from pathlib import Path

from ..config import Settings
from . import antigravity, base, claude_code, codex, grok
from .base import RawSession

Reader = Callable[[Settings, dict[str, Path]], Iterator[RawSession]]

READERS: list[Reader] = [
    claude_code.pending_sessions,
    antigravity.pending_sessions,
    codex.pending_sessions,
    grok.pending_sessions,
]

__all__ = ["READERS", "RawSession", "Reader", "antigravity", "base", "claude_code", "codex", "grok"]
