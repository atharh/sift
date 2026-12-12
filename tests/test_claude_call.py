import json
import stat
from pathlib import Path

import pytest

from sift import claude_call

FAKE = """#!/usr/bin/env python3
import json, os, sys
stdin = sys.stdin.read()
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "crash":
    sys.stderr.write("boom")
    sys.exit(3)
if mode == "error":
    print(json.dumps({"is_error": True, "result": "rate limited"}))
    sys.exit(1)
print(json.dumps({
    "is_error": False,
    "result": "",
    "total_cost_usd": 0.25,
    "structured_output": {"stdin": stdin, "cwd": os.getcwd(), "entries": os.listdir(), "argv": sys.argv[1:]},
}))
"""


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "claude"
    path.write_text(FAKE)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(claude_call, "CLAUDE", str(path))
    return path


def test_command_isolates_the_call() -> None:
    cmd = claude_call.command("sonnet", "prompt")
    for flag in ("--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands"):
        assert flag in cmd
    assert cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--model") + 1] == "sonnet"
    assert "--allowedTools" not in cmd
    assert "--effort" not in cmd
    assert claude_call.command("sonnet", "p", effort="medium")[-2:] == ["--effort", "medium"]


def test_command_default_model_and_tools() -> None:
    cmd = claude_call.command("default", "p", schema={"type": "object"}, tools="Read,Edit")
    assert "--model" not in cmd
    assert cmd[cmd.index("--allowedTools") + 1] == "Read,Edit"
    assert cmd[cmd.index("--permission-mode") + 1] == "acceptEdits"
    assert json.loads(cmd[cmd.index("--json-schema") + 1]) == {"type": "object"}


def test_parse_prefers_structured_output() -> None:
    out = json.dumps({"is_error": False, "result": "x", "structured_output": {"a": 1}, "total_cost_usd": 0.5})
    assert claude_call.parse(out) == ({"a": 1}, 0.5)


def test_parse_falls_back_to_result_json_then_text() -> None:
    assert claude_call.parse(json.dumps({"result": '{"a": 2}'})) == ({"a": 2}, 0.0)
    assert claude_call.parse(json.dumps({"result": "plain"})) == ("plain", 0.0)


def test_parse_raises_on_error_and_non_json() -> None:
    with pytest.raises(claude_call.CallError, match="rate limited"):
        claude_call.parse(json.dumps({"is_error": True, "result": "rate limited"}))
    with pytest.raises(claude_call.CallError, match="no JSON"):
        claude_call.parse("Error: not logged in")


def test_run_sends_input_and_uses_an_empty_directory(fake_claude: Path, tmp_path: Path) -> None:
    data, cost = claude_call.run("sonnet", "prompt", "hello")
    assert data["stdin"] == "hello"
    assert cost == 0.25
    assert data["entries"] == []
    assert Path(data["cwd"]).resolve() != tmp_path.resolve()
    assert not Path(data["cwd"]).exists()


def test_run_uses_the_given_directory(fake_claude: Path, tmp_path: Path) -> None:
    data, _ = claude_call.run("sonnet", "p", "", cwd=tmp_path)
    assert Path(data["cwd"]).resolve() == tmp_path.resolve()


def test_run_raises_when_the_call_fails(fake_claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "crash")
    with pytest.raises(claude_call.CallError, match="exited 3: boom"):
        claude_call.run("sonnet", "p", "")
    monkeypatch.setenv("FAKE_MODE", "error")
    with pytest.raises(claude_call.CallError, match="rate limited"):
        claude_call.run("sonnet", "p", "")


def test_parse_recognizes_the_usage_limit() -> None:
    out = json.dumps({"is_error": True, "result": "You've hit your session limit · resets 5:50pm"})
    with pytest.raises(claude_call.UsageLimitError, match="session limit"):
        claude_call.parse(out)
