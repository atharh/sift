import json
import os
import time
from dataclasses import replace
from pathlib import Path

from sift import archive, transcript
from sift.config import Settings
from sift.readers import codex, grok


def test_codex_reader_compacts_rollout_skips_subagents_and_archives(
    settings: Settings, tmp_path: Path
) -> None:
    sessions_root = tmp_path / "codex_sessions" / "2026" / "12" / "11"
    sessions_root.mkdir(parents=True)

    main_rollout = sessions_root / "rollout-main.jsonl"
    records = [
        {
            "type": "session_meta",
            "timestamp": "2026-12-11T09:00:00Z",
            "payload": {"id": "codex-1", "cwd": "/tmp/demo-app", "source": "cli"},
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "<environment_context>cwd=/tmp</environment_context>"}
                ],
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "Fix the failing unit test"}],
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "exec_command",
                "arguments": json.dumps({"cmd": "pytest -q"}),
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "output": "Process exited with code 1\nAssertionError: boom",
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Fixed the assertion."}],
            },
        },
    ]
    main_rollout.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    # Subagent rollout must be skipped.
    sub_rollout = sessions_root / "rollout-sub.jsonl"
    sub_records = [
        {
            "type": "session_meta",
            "timestamp": "2026-12-11T09:05:00Z",
            "payload": {"id": "codex-sub", "cwd": "/tmp/demo-app", "source": {"subagent": "review"}},
        },
        {
            "type": "event_msg",
            "payload": {"type": "user_message", "message": "subagent prompt"},
        },
    ]
    sub_rollout.write_text("\n".join(json.dumps(r) for r in sub_records) + "\n", encoding="utf-8")

    old = time.time() - 3600
    os.utime(main_rollout, (old, old))
    os.utime(sub_rollout, (old, old))

    s = replace(settings, codex_dirs=[tmp_path / "codex_sessions"])
    written = archive.archive(s)
    assert written == 1

    files = list(archive.archive_dir(s).glob("*.md"))
    assert len(files) == 1
    assert "_codex_codex-1.md" in files[0].name

    header, body = transcript.parse(files[0].read_text(encoding="utf-8"), files[0])
    assert header.agent == "codex"
    assert header.session == "codex-1"
    assert "U: Fix the failing unit test" in body
    assert "<environment_context>" not in body
    assert "T: exec_command: pytest -q" in body
    assert "E: Process exited with code 1" in body
    assert "A: Fixed the assertion." in body


def test_codex_reader_falls_back_to_event_msg_when_no_response_items(tmp_path: Path) -> None:
    p = tmp_path / "rollout-events.jsonl"
    p.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "session_meta",
                        "timestamp": "2026-12-11T08:00:00Z",
                        "payload": {"id": "ev-1", "cwd": "/repo"},
                    }
                ),
                json.dumps({"type": "event_msg", "payload": {"type": "user_message", "message": "hello"}}),
                json.dumps(
                    {"type": "event_msg", "payload": {"type": "agent_message", "message": "hi there"}}
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    body, sid, directory, started, is_sub = codex.compact_file(p)
    assert sid == "ev-1"
    assert directory == "/repo"
    assert started == "2026-12-11T08:00:00Z"
    assert is_sub is False
    assert "U: hello" in body
    assert "A: hi there" in body


def test_grok_reader_supports_json_and_jsonl_and_archives(settings: Settings, tmp_path: Path) -> None:
    grok_dir = tmp_path / "grok_sessions"
    grok_dir.mkdir()

    json_file = grok_dir / "session-a.json"
    json_file.write_text(
        json.dumps(
            {
                "id": "grok-1",
                "cwd": "/tmp/my-app",
                "created_at": "2026-12-11T10:00:00Z",
                "messages": [
                    {"role": "user", "content": "Run linter"},
                    {
                        "role": "assistant",
                        "content": "Running ruff.",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "shell",
                                    "arguments": json.dumps({"command": "ruff check ."}),
                                }
                            }
                        ],
                    },
                    {"role": "tool", "exit_code": 1, "content": "E501 line too long"},
                ],
            }
        ),
        encoding="utf-8",
    )

    jsonl_file = grok_dir / "session-b.jsonl"
    jsonl_file.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "session_meta",
                        "session_id": "grok-2",
                        "workspace": "/tmp/other",
                        "timestamp": "2026-12-11T11:00:00Z",
                    }
                ),
                json.dumps({"role": "user", "content": "Deploy worker"}),
                json.dumps(
                    {
                        "role": "assistant",
                        "content": [
                            {"type": "tool_use", "name": "bash", "input": {"cmd": "wrangler deploy"}}
                        ],
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    old = time.time() - 3600
    os.utime(json_file, (old, old))
    os.utime(jsonl_file, (old, old))

    s = replace(settings, grok_dirs=[grok_dir])
    assert archive.archive(s) == 2

    files = sorted(archive.archive_dir(s).glob("*_grok_*.md"))
    assert len(files) == 2
    h1, b1 = transcript.parse(files[0].read_text(encoding="utf-8"), files[0])
    assert h1.agent == "grok"
    assert "T: shell: ruff check ." in b1
    assert "E: E501 line too long" in b1

    body2, sid2, dir2, _ = grok.compact_file(jsonl_file)
    assert sid2 == "grok-2"
    assert dir2 == "/tmp/other"
    assert "T: bash: wrangler deploy" in body2


def test_unsanitized_session_ids_and_unchanged_fast_path(
    settings: Settings, tmp_path: Path, monkeypatch
) -> None:
    codex_dir = tmp_path / "codex_sessions"
    grok_dir = tmp_path / "grok_sessions"
    codex_dir.mkdir()
    grok_dir.mkdir()

    # Underscore in session id AND path traversal attempt in JSON id.
    codex_file = codex_dir / "rollout_2026_01.jsonl"
    codex_file.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "session_meta",
                        "timestamp": "2026-12-11T10:00:00Z",
                        "payload": {"id": "codex_session_1", "cwd": "/tmp/app"},
                    }
                ),
                json.dumps({"type": "event_msg", "payload": {"type": "user_message", "message": "hi"}}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    grok_file = grok_dir / "bad_id.json"
    grok_file.write_text(
        json.dumps(
            {
                "id": "../../escape_attempt",
                "cwd": "/tmp/app",
                "created_at": "2026-12-11T10:05:00Z",
                "messages": [{"role": "user", "content": "hello"}],
            }
        ),
        encoding="utf-8",
    )
    old = time.time() - 3600
    os.utime(codex_file, (old, old))
    os.utime(grok_file, (old, old))

    s = replace(settings, codex_dirs=[codex_dir], grok_dirs=[grok_dir])
    assert archive.archive(s) == 2

    # All files stay strictly inside archive_dir and recover the exact frontmatter session id.
    folder = archive.archive_dir(s)
    copies = archive.copies(s)
    assert set(copies) == {"codex-session-1", "escape-attempt"}
    for sid, archived_path in copies.items():
        assert archived_path.parent == folder
        header, _ = transcript.parse(archived_path.read_text(encoding="utf-8"), archived_path)
        assert header.session == sid

    # Second archive run skips both files without even calling compact_file!
    def fail_compact(_path):
        raise AssertionError("unchanged session should be skipped before compact_file")

    monkeypatch.setattr(codex, "compact_file", fail_compact)
    monkeypatch.setattr(grok, "compact_file", fail_compact)
    assert archive.archive(s) == 0
