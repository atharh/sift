"""sift's saved state, as JSON files under the state directory.

- sessions/<session id>.json: one session's workflows, each tagged with the
  known workflow it matched, and its hard steps, each tagged with the
  capability and method it matched. Rewritten whenever the transcript
  changes, so counts rebuilt from these files never double-count. A record
  without `hard_steps` has not been tagged; an empty list is tagged with none.
- workflows.json: known workflows by id: name, steps, and the skill that
  already covers it, if any.
- capabilities.json: known capabilities by id: name, known methods by id
  with a name each, and the installed skill that covers it, if one was found.
  A missing or empty list starts from capabilities-seed.json: names only.
- written.json: skill candidates sift has written, by workflow id, or
  `cap:<capability id>` for a divergence. A closed one keeps the note from
  its removed line: what covers it.
"""

import datetime
import hashlib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .transcript import canonical_repo, repo_root

# Canonical capability names from the 18.10 prototype's merge map, docs/prototype-2026-10-18/capmap.json.
SEED = Path(__file__).parent / "capabilities-seed.json"
__all__ = ["SEED", "Seen", "State", "canonical_repo", "load_json", "repo_root", "save_json", "workflow_id"]


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def workflow_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
    return f"{slug}-{hashlib.sha1(name.encode(), usedforsecurity=False).hexdigest()[:6]}"


@dataclass
class Seen:
    sessions: set[str] = field(default_factory=set)
    repos: set[str] = field(default_factory=set)


class State:
    def __init__(self, directory: Path) -> None:
        self.dir = directory
        self.workflows: dict[str, dict[str, Any]] = load_json(directory / "workflows.json", {})
        self.written: dict[str, dict[str, Any]] = load_json(directory / "written.json", {})
        self.capabilities: dict[str, dict[str, Any]] = load_json(directory / "capabilities.json", {})
        # The installed skill names at the last coverage recheck; None before the first.
        self.skills: list[str] | None = load_json(directory / "skills.json", None)
        if not self.capabilities:
            for name in json.loads(SEED.read_text(encoding="utf-8")):
                self.add_capability(name)

    def session_path(self, session_id: str) -> Path:
        return self.dir / "sessions" / f"{session_id}.json"

    def load_session(self, session_id: str) -> dict[str, Any] | None:
        return load_json(self.session_path(session_id), None)

    def save_session(self, record: dict[str, Any]) -> None:
        save_json(self.session_path(record["session"]), record)

    def sessions(self) -> Iterator[dict[str, Any]]:
        for path in sorted((self.dir / "sessions").glob("*.json")):
            yield load_json(path, {})

    def save(self) -> None:
        save_json(self.dir / "workflows.json", self.workflows)
        save_json(self.dir / "written.json", self.written)
        save_json(self.dir / "capabilities.json", self.capabilities)
        if self.skills is not None:
            save_json(self.dir / "skills.json", self.skills)

    def add_workflow(self, name: str, steps: list[str], skill: str | None) -> str:
        wid = workflow_id(name)
        self.workflows.setdefault(wid, {"name": name, "steps": steps, "skill": skill})
        return wid

    def add_capability(self, name: str) -> str:
        cid = workflow_id(name)
        self.capabilities.setdefault(cid, {"name": name, "methods": {}})
        return cid

    def add_method(self, cid: str, name: str) -> str:
        mid = workflow_id(name)
        self.capabilities[cid]["methods"].setdefault(mid, {"name": name})
        return mid

    def counts(self, days: int | None = None, today: datetime.date | None = None) -> dict[str, Seen]:
        """Per workflow id: the sessions and repos it was seen in.

        When `days` is a positive integer, only sessions started within the last
        `days` days of `today` are counted.
        """
        cutoff = (
            (today or datetime.date.today()) - datetime.timedelta(days=days)
            if days is not None and days > 0
            else None
        )
        seen: dict[str, Seen] = {}
        for record in self.sessions():
            if cutoff is not None:
                session_date = _record_date(record)
                if session_date is None or session_date < cutoff:
                    continue
            for wf in record.get("workflows", []):
                wid = wf.get("known_id")
                if wid:
                    entry = seen.setdefault(wid, Seen())
                    entry.sessions.add(record["session"])
                    entry.repos.add(canonical_repo(record.get("repo", "")))
        return seen


def _record_date(record: dict[str, Any]) -> datetime.date | None:
    started = str(record.get("started") or "")
    if len(started) >= 10:
        try:
            return datetime.date.fromisoformat(started[:10])
        except ValueError:
            pass
    mtime = record.get("mtime")
    if isinstance(mtime, int | float):
        return datetime.date.fromtimestamp(mtime)
    return None
