import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from sift import config, llm
from sift.consumers.skills import writer

HEAD = {"sessionId": "s1", "cwd": "/repo", "timestamp": "2026-09-27T10:00:00Z", "entrypoint": "cli"}


def user(content: Any, **extra: Any) -> dict[str, Any]:
    return {**HEAD, "type": "user", "message": {"content": content}, **extra}


def assistant(content: Any) -> dict[str, Any]:
    return {**HEAD, "type": "assistant", "message": {"content": content}}


def write_transcript(path: Path, records: list[dict[str, Any]], cwd: str = "/repo") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({**r, "cwd": cwd} if "cwd" in r else r) for r in records]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A git repo on main with a committed BACKLOG.md."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "Test")
    (root / "BACKLOG.md").write_text(
        "# Backlog\n\n## Ready\n\n- [ ] 2026-09-01 · Old item\n", encoding="utf-8"
    )
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Start")
    return root


@pytest.fixture
def settings(tmp_path: Path) -> config.Settings:
    return config.Settings(
        enabled=True,
        projects_dir=tmp_path / "projects",
        state_dir=tmp_path / "state",
        models={
            "extract": "sonnet",
            "match": "default",
            "merge": "sonnet",
            "review": "opus",
        },
        skill_dirs=[],
        candidates_file="skill-candidates.md",
        min_sessions=2,
        parallel=2,
        quiet_minutes=0,
        entrypoints=["cli", "claude-desktop"],
        antigravity_dirs=[],
        codex_dirs=[],
        grok_dirs=[],
    )


class FakeModel:
    """Stands in for claude -p: extraction returns canned workflows and hard steps per
    session, matching maps identical names to one known workflow, and capability
    matching maps identical capabilities (after `same_capability`) and methods to one,
    naming the skill `capability_skills` gives for a capability as covering it."""

    def __init__(self, by_session: dict[str, list[dict]], hard_steps: dict[str, list[dict]] | None = None):
        self.by_session = by_session
        self.hard_steps = hard_steps or {}
        self.same_capability: dict[str, str] = {}
        self.capability_skills: dict[str, str] = {}
        self.fail_capabilities = False
        self.limit_capabilities = False
        self.calls: list[str] = []
        self.fail_sessions: set[str] = set()
        self.fail_match = False
        self.limit_after: int | None = None
        self.duplicates: list[list[str]] = []
        # Recheck answers: capability or workflow name -> the skill that covers it.
        self.coverage: dict[str, str] = {}
        # Review answers: workflow name -> the reason it is declined. Every other one is kept.
        self.declined: dict[str, str] = {}
        # Divergence review answers: capability name -> the method picked as best.
        self.picks: dict[str, str] = {}
        self.fail_review = False

    def __call__(self, model, prompt, text, schema=None, tools="", cwd=None, **_):
        if "list the workflows" in prompt:
            session = text.split()[2]
            self.calls.append(f"extract {session}")
            if session in self.fail_sessions:
                raise llm.CallError("rate limited")
            if self.limit_after is not None and len(self.calls) > self.limit_after:
                raise llm.UsageLimitError("You've hit your session limit")
            return {
                "workflows": [dict(w) for w in self.by_session.get(session, [])],
                "hard_steps": [dict(h) for h in self.hard_steps.get(session, [])],
            }, 0.01
        if "list of capabilities" in prompt:
            self.calls.append("match capabilities")
            if self.fail_capabilities:
                raise llm.CallError("overloaded")
            if self.limit_capabilities:
                raise llm.UsageLimitError("You've hit your session limit")
            request = json.loads(text)
            known = {k["name"]: k for k in request["known"]}
            matches = []
            for n in request["new"]:
                name = self.same_capability.get(n["capability"], n["capability"])
                cap = known.get(name)
                methods = {m["name"]: m["id"] for m in cap["methods"]} if cap else {}
                matches.append(
                    {
                        "index": n["index"],
                        "capability_id": cap["id"] if cap else None,
                        "new_capability": name,
                        "method_id": methods.get(n["method"]),
                        "new_method": n["method"],
                        "skill": self.capability_skills.get(name),
                    }
                )
            return {"matches": matches}, 0.02
        if "match newly found" in prompt:
            self.calls.append("match")
            if self.fail_match:
                raise llm.CallError("overloaded")
            request = json.loads(text)
            known = {k["name"]: k["id"] for k in request["known"]}
            return {
                "matches": [
                    {
                        "index": n["index"],
                        "known_id": known.get(n["name"]),
                        "new_name": n["name"],
                        "skill": None,
                    }
                    for n in request["new"]
                ]
            }, 0.02
        if "already covers each capability and workflow" in prompt:
            self.calls.append("recheck")
            items = json.loads(text)["items"]
            return {"covered": [{"id": i["id"], "skill": self.coverage.get(i["name"])} for i in items]}, 0.05
        if 'review proposed "solved differently" lines' in prompt:
            self.calls.append("review divergences")
            items = json.loads(text)["divergences"]
            return {
                "verdicts": [
                    {
                        "id": d["id"],
                        "keep": d["name"] not in self.declined,
                        "reason": self.declined.get(d["name"], ""),
                        "best": self.picks.get(d["name"], ""),
                        "why": "It needs no setup." if d["name"] in self.picks else "",
                    }
                    for d in items
                ]
            }, 0.02
        if "review proposed skill candidates" in prompt:
            self.calls.append("review")
            if self.fail_review:
                raise llm.CallError("overloaded")
            candidates = json.loads(text)["candidates"]
            return {
                "verdicts": [
                    {
                        "id": c["id"],
                        "keep": c["name"] not in self.declined,
                        "reason": self.declined.get(c["name"], ""),
                    }
                    for c in candidates
                ]
            }, 0.02
        if "Sort these workflows into buckets" in prompt:
            self.calls.append("buckets")
            return {"buckets": [{"name": "all", "ids": [k["id"] for k in json.loads(text)["known"]]}]}, 0.01
        if "Find those duplicates" in prompt:
            self.calls.append("merge")
            names = {k["name"]: k["id"] for k in json.loads(text)["known"]}
            return {
                "pairs": [{"ids": [names[a], names[b]], "reason": "same"} for a, b in self.duplicates]
            }, 0.04
        raise AssertionError(f"unexpected call: {prompt[:60]}")


@pytest.fixture
def setup(tmp_path: Path, settings: config.Settings, repo: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "load", lambda: settings)
    written = []

    def fake_write(wid, workflow, seen, s):
        written.append((workflow["name"], len(seen.sessions)))
        path = writer.candidates_path(s)
        path.parent.mkdir(parents=True, exist_ok=True)
        text = path.read_text() if path.exists() else ""
        line = f"- [ ] {workflow['name']} {writer.marker(wid)}"
        path.write_text(writer.with_item(text, wid, line, writer.section(seen)))
        return f"written to {path}", 0.03

    monkeypatch.setattr(writer, "write", fake_write)

    def session(name: str, cwd: Path = repo, age: float = 3600, started: str = HEAD["timestamp"]) -> Path:
        path = write_transcript(
            settings.projects_dir / "proj" / f"{name}.jsonl",
            [user(f"work in {name}", timestamp=started)],
            str(cwd),
        )
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    return settings, written, session
