import json
import os
from pathlib import Path

import pytest

from sift import archive, llm, transcript
from sift.config import Settings
from sift.consumers import corrections
from sift.transcript import TranscriptHeader


def write_archived(folder: Path, sid: str, repo_id: str, lines: list[str]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    header = TranscriptHeader(
        schema_version=1,
        session=sid,
        agent="claude-code",
        machine="mac",
        started="2026-12-10T10:00:00Z",
        repo=Path(repo_id).name,
        repo_id=repo_id,
        directory=f"/Users/me/{Path(repo_id).name}",
    )
    body = f"# session {sid} in {header.directory} at {header.started}\n" + "\n".join(lines) + "\n"
    path = folder / archive.file_name(header)
    path.write_text(transcript.render(header, body), encoding="utf-8")
    return path


class FakeCorrectionsModel:
    def __init__(self, by_session: dict[str, list[dict]], same_rule: dict[str, str] | None = None) -> None:
        self.by_session = by_session
        self.same_rule = same_rule or {}
        self.calls: list[str] = []
        self.limit_after: int | None = None

    def __call__(self, model, prompt, text, schema=None, **_):
        if "generalizable user corrections" in prompt:
            sid = text.split()[2]
            self.calls.append(f"extract {sid}")
            if self.limit_after is not None and len(self.calls) > self.limit_after:
                raise llm.UsageLimitError("You've hit your session limit")
            return {"corrections": [dict(c) for c in self.by_session.get(sid, [])]}, 0.01
        if "match newly extracted user corrections" in prompt:
            self.calls.append("match")
            req = json.loads(text)
            known = {k["rule"]: k["id"] for k in req["known"]}
            matches = []
            for item in req["new"]:
                canon = self.same_rule.get(item["rule"], item["rule"])
                matches.append(
                    {
                        "index": item["index"],
                        "group_id": known.get(canon),
                        "new_rule": "" if canon in known else canon,
                        "barrier_hint": item["barrier_hint"],
                    }
                )
            return {"matches": matches}, 0.02
        raise AssertionError(f"unexpected prompt: {prompt[:60]}")


def test_second_violation_proposes_barrier_while_single_stays_on_watch_list(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = archive.archive_dir(settings)
    write_archived(folder, "s1", "github.com/owner/sift", ["U: don't run git add -A"])
    write_archived(folder, "s2", "github.com/owner/app", ["U: stop staging everything at once"])
    write_archived(folder, "s3", "github.com/owner/sift", ["U: please run mypy too"])

    c1 = {
        "rule": "Never stage all files with git add -A",
        "source": "standing_rule",
        "skill_or_file": "CLAUDE.md",
        "barrier_hint": "hook",
        "evidence": "don't run git add -A",
    }
    c2 = {
        "rule": "Stage only touched files",
        "source": "standing_rule",
        "skill_or_file": "CLAUDE.md",
        "barrier_hint": "hook",
        "evidence": "stop staging everything at once",
    }
    c3 = {
        "rule": "Run mypy before committing",
        "source": "missing_rule",
        "skill_or_file": "",
        "barrier_hint": "lint",
        "evidence": "please run mypy too",
    }

    model = FakeCorrectionsModel(
        {"s1": [c1], "s2": [c2], "s3": [c3]},
        same_rule={"Stage only touched files": "Never stage all files with git add -A"},
    )
    monkeypatch.setattr(llm, "run", model)

    out = Path(corrections.run(folder, settings))
    text = out.read_text(encoding="utf-8")
    assert "Sessions scanned: 3" in text
    barrier_sec, watch_sec = text.split("## Seen once (watch list)")
    assert "Never stage all files with git add -A" in barrier_sec
    assert "2 sessions across 2 repos (app, sift, 2 broke a standing rule) · propose: `hook`" in barrier_sec
    assert "don't run git add -A" in barrier_sec
    assert "Run mypy before committing" in watch_sec

    # Second run skips already-scanned sessions and makes zero calls.
    model.calls.clear()
    corrections.run(folder, settings)
    assert model.calls == []

    # Touching an archived file without changing content also makes zero calls.
    s1_path = next(folder.glob("*_s1.md"))
    bumped = s1_path.stat().st_mtime + 60
    os.utime(s1_path, (bumped, bumped))
    corrections.run(folder, settings)
    assert model.calls == []


def test_usage_limit_stops_extraction_and_resumes_next_run(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = archive.archive_dir(settings)
    for i in range(4):
        write_archived(folder, f"s{i}", "github.com/owner/sift", [f"U: fix {i}"])
    corr = {
        "rule": "Do not push main without asking",
        "source": "standing_rule",
        "skill_or_file": "CLAUDE.md",
        "barrier_hint": "hook",
        "evidence": "do not push without asking",
    }
    model = FakeCorrectionsModel({f"s{i}": [corr] for i in range(4)})
    model.limit_after = 1
    monkeypatch.setattr(llm, "run", model)

    text = Path(corrections.run(folder, settings)).read_text(encoding="utf-8")
    assert "stopped: usage limit reached" in text
    assert "match" not in model.calls

    model.limit_after = None
    text = Path(corrections.run(folder, settings)).read_text(encoding="utf-8")
    assert "4 sessions across 1 repo" in text


def test_prompts_ship_with_package() -> None:
    assert "correction" in corrections.EXTRACT_PROMPT.read_text(encoding="utf-8").lower()
    match_prompt = corrections.MATCH_PROMPT.read_text(encoding="utf-8")
    assert "group_id" in match_prompt
    assert "exact same `new_rule`" in match_prompt
