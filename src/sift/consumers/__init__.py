"""Registered consumers of the shared transcript archive.

Every consumer reads only from the validated Markdown archive directory and owns
its own extraction and state. Add a new use case by adding a module here and
registering it in REGISTRY.
"""

from collections.abc import Callable
from pathlib import Path

from ..config import Settings
from . import corrections, drift, skills, unused_skills

Consumer = Callable[[Path, Settings, float | None, float | None, bool, list[str] | None], str]

REGISTRY: dict[str, Consumer] = {
    "skills": skills.run,
    "unused-skills": unused_skills.run,
    "corrections": corrections.run,
    "drift": drift.run,
}
