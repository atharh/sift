import http.client
import json
import stat
import sys
from pathlib import Path

import pytest

from sift import claude_call, config, llm


def _make_fake_cli(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def test_default_backend_delegates_to_claude_call(monkeypatch) -> None:
    seen: list[tuple[str, str, str]] = []

    def fake_claude(model, prompt, text, **_):
        seen.append((model, prompt, text))
        return {"ok": True}, 0.03

    monkeypatch.setattr(claude_call, "run", fake_claude)
    llm.configure("claude", "")
    data, cost = llm.run("sonnet", "sys", "hello", schema={"type": "object"})
    assert data == {"ok": True}
    assert cost == 0.03
    assert seen == [("sonnet", "sys", "hello")]


def test_codex_backend_uses_output_schema_and_detects_rate_limit(tmp_path: Path, monkeypatch) -> None:
    fake = _make_fake_cli(
        tmp_path / "fake-codex",
        """
import json, sys
from pathlib import Path
args = sys.argv[1:]
out = Path(args[args.index("--output-last-message") + 1])
schema = Path(args[args.index("--output-schema") + 1])
assert json.loads(schema.read_text())["type"] == "object"
prompt = sys.stdin.read()
if "LIMIT" in prompt:
    sys.stderr.write("Error: rate limit exceeded\\n")
    sys.exit(1)
out.write_text(json.dumps({"ok": True, "echo": prompt.splitlines()[-1]}))
""",
    )
    monkeypatch.setattr(llm, "CODEX", str(fake))

    data, cost = llm.run("gpt-5", "sys", "hello", schema={"type": "object"}, backend="codex")
    assert data == {"ok": True, "echo": "hello"}
    assert cost == 0.0

    with pytest.raises(llm.UsageLimitError):
        llm.run("default", "sys", "LIMIT", schema={"type": "object"}, backend="codex")


def test_gemini_backend_reads_prompt_from_stdin_and_maps_quota(tmp_path: Path, monkeypatch) -> None:
    fake = _make_fake_cli(
        tmp_path / "fake-gemini",
        """
import json, sys
args = sys.argv[1:]
# Prompt must be piped via stdin (not passed on argv where large transcripts hit ARG_MAX).
assert args[args.index("-p") + 1] == ""
prompt = sys.stdin.read()
if "QUOTA" in prompt:
    print(json.dumps({"error": "Quota exceeded for model"}))
    sys.exit(0)
print(json.dumps({"response": "```json\\n{\\"items\\": [1, 2]}\\n```"}))
""",
    )
    monkeypatch.setattr(llm, "GEMINI", str(fake))

    data, cost = llm.run("gemini-2.5-pro", "sys", "work", schema={"type": "object"}, backend="gemini")
    assert data == {"items": [1, 2]}
    assert cost == 0.0

    with pytest.raises(llm.UsageLimitError):
        llm.run("default", "sys", "QUOTA", schema={"type": "object"}, backend="gemini")


def test_anthropic_backend_tool_use_base_url_and_rate_limit(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    captured: list[tuple[str, dict, dict]] = []

    def fake_post(url: str, headers: dict, payload: dict, timeout: int) -> tuple[int, str]:
        captured.append((url, headers, payload))
        if payload["messages"][0]["content"] == "429":
            return 429, "rate_limit_error"
        return 200, json.dumps(
            {"content": [{"type": "tool_use", "name": "sift_response", "input": {"k": 1}}]}
        )

    monkeypatch.setattr(llm, "_http_post_json", fake_post)

    data, _ = llm.run("sonnet", "sys", "hi", schema={"type": "object"}, backend="anthropic")
    assert data == {"k": 1}
    assert captured[0][0] == "https://api.anthropic.com/v1/messages"
    assert captured[0][2]["model"] == "claude-sonnet-4-5"
    assert captured[0][2]["tool_choice"] == {"type": "tool", "name": "sift_response"}

    # Trailing `/v1` in custom base_url must not double up to `/v1/v1/messages`.
    llm.run("sonnet", "sys", "hi", backend="anthropic", base_url="https://proxy.example/v1")
    assert captured[1][0] == "https://proxy.example/v1/messages"

    with pytest.raises(llm.UsageLimitError):
        llm.run("sonnet", "sys", "429", schema={"type": "object"}, backend="anthropic")


def test_http_post_json_wraps_http_exception_as_call_error(monkeypatch) -> None:
    class BrokenConn:
        def __init__(self, *_a, **_kw) -> None:
            pass

        def request(self, *_a, **_kw) -> None:
            pass

        def getresponse(self):
            raise http.client.RemoteDisconnected("closed")

        def close(self) -> None:
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", BrokenConn)
    with pytest.raises(llm.CallError, match="HTTP request"):
        llm._http_post_json("https://api.example.com/v1/messages", {}, {"a": 1}, timeout=5)


def test_openai_backend_and_llm_configure_routing(monkeypatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    captured: list[tuple[str, dict, dict]] = []

    def fake_post(url: str, headers: dict, payload: dict, timeout: int) -> tuple[int, str]:
        captured.append((url, headers, payload))
        return 200, json.dumps({"choices": [{"message": {"content": '{"workflows": []}'}}]})

    monkeypatch.setattr(llm, "_http_post_json", fake_post)

    # Localhost Ollama/vLLM base_url does not require OPENAI_API_KEY.
    llm.configure("openai", "http://127.0.0.1:11434/v1")
    try:
        data, cost = llm.run("llama3.2", "sys", "hi", schema={"type": "object"})
        assert data == {"workflows": []}
        assert cost == 0.0
        assert captured[0][0] == "http://127.0.0.1:11434/v1/chat/completions"
        assert captured[0][2]["response_format"]["type"] == "json_schema"
    finally:
        llm.configure("claude", "")


def test_config_rejects_unknown_backend(tmp_path: Path) -> None:
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"backend": "not-a-backend"}), encoding="utf-8")
    with pytest.raises(ValueError, match="unknown backend"):
        config.load(cfg)
