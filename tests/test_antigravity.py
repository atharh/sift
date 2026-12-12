import json
import os
import sqlite3
import time
from dataclasses import replace
from pathlib import Path

import pytest

from sift import archive, config, llm, run, transcript
from sift.config import Settings
from sift.readers import antigravity
from sift.state import State

from conftest import FakeModel, git


def write_agy_session(
    app_dir: Path,
    cid: str,
    records: list[dict],
    *,
    workspace: str = "",
    parent: str = "",
    depth: int = 0,
    age: float = 3600,
) -> Path:
    log = app_dir / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    stamp = time.time() - age
    os.utime(log, (stamp, stamp))

    db = app_dir / "conversation_summaries.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE IF NOT EXISTS conversation_summaries ("
        "conversation_id TEXT PRIMARY KEY, "
        "workspace_uris TEXT NOT NULL DEFAULT '', "
        "parent_conversation_id TEXT NOT NULL DEFAULT '', "
        "nesting_depth INTEGER NOT NULL DEFAULT 0)"
    )
    uris = json.dumps([f"file://{workspace}"]) if workspace else "[]"
    con.execute(
        "INSERT OR REPLACE INTO conversation_summaries VALUES (?, ?, ?, ?)",
        (cid, uris, parent, depth),
    )
    con.commit()
    con.close()
    return log


def sample_records(prompt: str = "fix the tests") -> list[dict]:
    return [
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "status": "DONE",
            "created_at": "2026-12-10T22:16:22Z",
            "content": (
                f"<USER_REQUEST>\n{prompt}\n</USER_REQUEST>\n"
                "<ADDITIONAL_METADATA>\n"
                "The current local time is: 2026-12-10T22:16:22Z.\n"
                "</ADDITIONAL_METADATA>"
            ),
        },
        {
            "step_index": 1,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "created_at": "2026-12-10T22:16:25Z",
            "thinking": "internal thought that must be dropped",
            "content": "Let me check the files first.",
            "tool_calls": [
                {"name": "read_file", "args": {"Path": '"/Users/me/sift/README.md"'}},
                {
                    "name": "run_command",
                    "args": {"CommandLine": '"uv run pytest -q"', "WaitMsBeforeAsync": "5000"},
                },
            ],
        },
        {
            "step_index": 2,
            "source": "MODEL",
            "type": "GENERIC",
            "status": "DONE",
            "created_at": "2026-12-10T22:16:26Z",
            "content": "Command exited with code 0.\n\n187 passed",
        },
        {
            "step_index": 3,
            "source": "MODEL",
            "type": "GENERIC",
            "status": "ERROR",
            "error": "file does not exist",
            "created_at": "2026-12-10T22:16:27Z",
            "content": "Encountered error in step execution",
        },
        {
            "step_index": 4,
            "source": "MODEL",
            "type": "GENERIC",
            "status": "DONE",
            "created_at": "2026-12-10T22:16:28Z",
            "content": "Command exited with code 1.\n\nAssertionError: boom",
        },
        {
            "step_index": 5,
            "source": "SYSTEM",
            "type": "SYSTEM_MESSAGE",
            "status": "DONE",
            "created_at": "2026-12-10T22:16:29Z",
            "content": "<SYSTEM_MESSAGE>task finished</SYSTEM_MESSAGE>",
        },
    ]


def test_compact_file_keeps_user_assistant_tools_and_errors_only(tmp_path: Path) -> None:
    app = tmp_path / "agy"
    log = write_agy_session(app, "conv-1", sample_records(), workspace="/Users/me/sift")
    body, started = antigravity.compact_file(log, session="conv-1", directory="/Users/me/sift")
    assert started == "2026-12-10T22:16:22Z"
    lines = body.splitlines()
    assert lines[0] == "# session conv-1 in /Users/me/sift at 2026-12-10T22:16:22Z"
    assert "U: fix the tests" in lines
    assert "A: Let me check the files first." in lines
    assert "T: read_file: /Users/me/sift/README.md" in lines
    assert "T: run_command: uv run pytest -q" in lines
    assert "E: file does not exist" in lines
    assert any(line.startswith("E: Command exited with code 1.") for line in lines)
    assert "internal thought" not in body
    assert "187 passed" not in body
    assert "SYSTEM_MESSAGE" not in body
    assert "ADDITIONAL_METADATA" not in body


def test_archives_antigravity_sessions_and_skips_subagents_and_running(
    settings: Settings, repo: Path, tmp_path: Path
) -> None:
    git(repo, "remote", "add", "origin", "git@github.com:owner/sift.git")
    app = tmp_path / "antigravity-cli"
    main_log = write_agy_session(app, "conv-main", sample_records(), workspace=str(repo))
    write_agy_session(app, "conv-sub", sample_records(), workspace=str(repo), parent="conv-main", depth=1)
    write_agy_session(app, "conv-live", sample_records(), workspace=str(repo), age=0)

    s = replace(settings, antigravity_dirs=[app], quiet_minutes=15)
    assert archive.archive(s) == 1
    copy = archive.archive_dir(s) / "2026-12-10_sift_antigravity_conv-main.md"
    assert copy.exists()
    assert copy.stat().st_mtime_ns == main_log.stat().st_mtime_ns
    header, body = transcript.parse(copy.read_text(encoding="utf-8"))
    assert header.agent == "antigravity"
    assert header.repo == "sift"
    assert header.repo_id == "github.com/owner/sift"
    assert header.directory == str(repo)
    assert "U: fix the tests" in body
    # Unchanged second run writes nothing.
    assert archive.archive(s) == 0


def test_antigravity_sessions_flow_through_sift_run(
    setup, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, written, _session = setup
    app = tmp_path / "antigravity-cli"
    write_agy_session(app, "a1", sample_records("land branch"), workspace=str(repo))
    write_agy_session(app, "a2", sample_records("land branch"), workspace=str(repo))
    monkeypatch.setattr(config, "load", lambda: replace(settings, antigravity_dirs=[app]))
    land = {"name": "Land a branch", "steps": ["commit", "merge"], "started_by": "user", "evidence": "git"}
    monkeypatch.setattr(llm, "run", FakeModel({"a1": [land], "a2": [land]}))

    text = Path(run.run()).read_text(encoding="utf-8")
    assert "Sessions read: 2" in text
    assert written == [("Land a branch", 2)]
    assert {s["agent"] for s in State(settings.state_dir).sessions()} == {"antigravity"}
