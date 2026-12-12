"""Single LLM entry point for all sift analysis calls, backed by pluggable providers.

Every pipeline stage and consumer calls `llm.run(...)`. The active backend defaults
to `"claude"` (`claude -p`) and can be switched via `llm.configure(backend, base_url)`:
- `claude`: headless `claude -p` (via `sift.claude_call`)
- `codex`: headless `codex exec` with `--output-schema`
- `gemini`: headless `gemini -p --output-format json`
- `anthropic`: direct Anthropic Messages API (`ANTHROPIC_API_KEY`)
- `openai`: direct OpenAI-compatible Chat Completions API (`OPENAI_API_KEY`, optional `llm_base_url`)

Zero third-party HTTP dependencies: API backends use Python's stdlib `http.client`.
"""

import http.client
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

__all__ = ["BACKENDS", "CallError", "UsageLimitError", "configure", "run"]


class CallError(RuntimeError):
    """Raised when an LLM backend call fails."""


class UsageLimitError(CallError):
    """The account's usage or rate limit is reached. Every further call would fail the same way."""


BACKENDS = ("claude", "codex", "gemini", "anthropic", "openai")
CODEX = "codex"
GEMINI = "gemini"

_BACKEND = "claude"
_BASE_URL = ""

LIMIT_RE = re.compile(r"(?:hit your .*limit|rate[ _-]?limit|quota exceeded|too many requests|429)", re.I)
FENCE_RE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.S)

ANTHROPIC_ALIASES = {
    "default": "claude-sonnet-4-5",
    "sonnet": "claude-sonnet-4-5",
    "opus": "claude-opus-4-5",
    "haiku": "claude-haiku-4-5",
}
OPENAI_ALIASES = {
    "default": "gpt-4o-mini",
    "sonnet": "gpt-4o",
    "opus": "o3",
    "haiku": "gpt-4o-mini",
}


def configure(backend: str = "claude", base_url: str = "") -> None:
    """Set the active LLM backend for subsequent `llm.run()` calls."""
    global _BACKEND, _BASE_URL
    _BACKEND = backend or "claude"
    _BASE_URL = base_url or ""


def _extract_json(text: str) -> Any:
    """Parse JSON from plain or markdown-fenced model output; return raw text if not JSON."""
    raw = text.strip()
    if not raw:
        return ""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    fenced = FENCE_RE.search(raw)
    if fenced:
        try:
            return json.loads(fenced.group(1).strip())
        except json.JSONDecodeError:
            pass
    return raw


def _http_post_json(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: int,
) -> tuple[int, str]:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise CallError(f"invalid LLM API URL: {url!r}")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(parsed.hostname, port, timeout=timeout)
    try:
        conn.request("POST", path, body=body, headers={"Content-Type": "application/json", **headers})
        resp = conn.getresponse()
        return resp.status, resp.read().decode("utf-8", errors="replace")
    except (OSError, http.client.HTTPException) as error:
        raise CallError(f"HTTP request to {parsed.hostname} failed: {error}") from error
    finally:
        conn.close()


def _run_codex(
    model: str,
    system_prompt: str,
    user_input: str,
    schema: dict[str, Any] | None,
    cwd: Path | None,
    timeout: int,
) -> tuple[Any, float]:
    prompt_text = f"{system_prompt}\n\n---\n\n{user_input}"
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        out_path = tmp_dir / "last_message.txt"
        cmd = [
            CODEX,
            "exec",
            "--sandbox",
            "read-only",
            "--ephemeral",
            "--output-last-message",
            str(out_path),
        ]
        if model and model != "default":
            cmd += ["-m", model]
        if schema is not None:
            schema_path = tmp_dir / "schema.json"
            schema_path.write_text(json.dumps(schema), encoding="utf-8")
            cmd += ["--output-schema", str(schema_path)]
        cmd.append("-")
        proc = subprocess.run(
            cmd, input=prompt_text, capture_output=True, text=True, cwd=cwd or tmp_dir, timeout=timeout
        )
        raw_out = out_path.read_text(encoding="utf-8") if out_path.exists() else proc.stdout
    combined_err = (proc.stderr or proc.stdout).strip()
    if proc.returncode != 0:
        if LIMIT_RE.search(combined_err):
            raise UsageLimitError(combined_err[:300])
        raise CallError(f"codex exec exited {proc.returncode}: {combined_err[:300]}")
    data = _extract_json(raw_out)
    if schema is not None and not isinstance(data, dict):
        raise CallError(f"codex exec returned non-JSON output: {raw_out[:200]!r}")
    return data, 0.0


def _run_gemini(
    model: str,
    system_prompt: str,
    user_input: str,
    schema: dict[str, Any] | None,
    cwd: Path | None,
    timeout: int,
) -> tuple[Any, float]:
    parts = [system_prompt]
    if schema is not None:
        parts.append(
            "Respond ONLY with valid JSON matching this JSON Schema (no markdown fences, no commentary):\n"
            + json.dumps(schema)
        )
    parts.append(user_input)
    full_prompt = "\n\n---\n\n".join(parts)
    cmd = [GEMINI, "-p", "", "--output-format", "json"]
    if model and model != "default":
        cmd += ["-m", model]
    with tempfile.TemporaryDirectory() as empty:
        proc = subprocess.run(
            cmd, input=full_prompt, capture_output=True, text=True, cwd=cwd or empty, timeout=timeout
        )
    if proc.returncode != 0 and not proc.stdout.strip():
        err = proc.stderr.strip()[:300]
        if LIMIT_RE.search(err):
            raise UsageLimitError(err)
        raise CallError(f"gemini -p exited {proc.returncode}: {err}")
    try:
        envelope = json.loads(proc.stdout)
    except json.JSONDecodeError as error:
        raise CallError(f"gemini -p printed no JSON: {proc.stdout[:200]!r}") from error
    if isinstance(envelope, dict) and envelope.get("error"):
        msg = str(envelope["error"])
        if LIMIT_RE.search(msg):
            raise UsageLimitError(msg)
        raise CallError(f"gemini -p failed: {msg}")
    text = str(envelope.get("response", "")) if isinstance(envelope, dict) else str(envelope)
    data = _extract_json(text)
    if schema is not None and not isinstance(data, dict):
        raise CallError(f"gemini -p returned non-JSON response: {text[:200]!r}")
    return data, 0.0


def _run_anthropic(
    model: str,
    system_prompt: str,
    user_input: str,
    schema: dict[str, Any] | None,
    base_url: str,
    timeout: int,
) -> tuple[Any, float]:
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        raise CallError("ANTHROPIC_API_KEY is not set for backend 'anthropic'")
    resolved_model = ANTHROPIC_ALIASES.get(model or "default", model)
    root = (base_url or "https://api.anthropic.com").rstrip("/")
    if root.endswith("/v1/messages"):
        url = root
    elif root.endswith("/v1"):
        url = f"{root}/messages"
    else:
        url = f"{root}/v1/messages"
    payload: dict[str, Any] = {
        "model": resolved_model,
        "max_tokens": 8192,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_input}],
    }
    if schema is not None:
        payload["tools"] = [
            {
                "name": "sift_response",
                "description": "Return the structured JSON response.",
                "input_schema": schema,
            }
        ]
        payload["tool_choice"] = {"type": "tool", "name": "sift_response"}
    status, raw = _http_post_json(
        url,
        {"x-api-key": api_key, "anthropic-version": "2023-06-01"},
        payload,
        timeout,
    )
    if status == 429:
        raise UsageLimitError(f"anthropic API rate limit (429): {raw[:200]}")
    if status >= 400:
        raise CallError(f"anthropic API HTTP {status}: {raw[:300]}")
    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError as error:
        raise CallError(f"anthropic API returned invalid JSON: {raw[:200]!r}") from error
    blocks = envelope.get("content") or []
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "tool_use":
            return block.get("input"), 0.0
    text = "\n".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
    data = _extract_json(text)
    if schema is not None and not isinstance(data, dict):
        raise CallError(f"anthropic API returned non-JSON response: {text[:200]!r}")
    return data, 0.0


def _run_openai(
    model: str,
    system_prompt: str,
    user_input: str,
    schema: dict[str, Any] | None,
    base_url: str,
    timeout: int,
) -> tuple[Any, float]:
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    root = (base_url or "https://api.openai.com/v1").rstrip("/")
    parsed = urlparse(root)
    is_local = parsed.hostname in ("127.0.0.1", "localhost", "::1")
    if not api_key and not is_local:
        raise CallError("OPENAI_API_KEY is not set for backend 'openai'")
    resolved_model = OPENAI_ALIASES.get(model or "default", model)
    url = root if root.endswith("/chat/completions") else f"{root}/chat/completions"
    payload: dict[str, Any] = {
        "model": resolved_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_input},
        ],
    }
    if schema is not None:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "sift_response", "schema": schema},
        }
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    status, raw = _http_post_json(url, headers, payload, timeout)
    if status == 429:
        raise UsageLimitError(f"openai API rate limit (429): {raw[:200]}")
    if status >= 400:
        raise CallError(f"openai API HTTP {status}: {raw[:300]}")
    try:
        envelope = json.loads(raw)
        content = envelope["choices"][0]["message"]["content"]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as error:
        raise CallError(f"openai API returned unexpected payload: {raw[:200]!r}") from error
    data = _extract_json(str(content or ""))
    if schema is not None and not isinstance(data, dict):
        raise CallError(f"openai API returned non-JSON content: {str(content)[:200]!r}")
    return data, 0.0


def run(
    model: str,
    system_prompt: str,
    user_input: str,
    schema: dict[str, Any] | None = None,
    tools: str = "",
    cwd: Path | None = None,
    timeout: int = 900,
    effort: str = "",
    *,
    backend: str | None = None,
    base_url: str | None = None,
) -> tuple[Any, float]:
    """Dispatch one structured or text LLM call to the active (or specified) backend."""
    chosen = backend or _BACKEND
    resolved_base_url = _BASE_URL if base_url is None else base_url
    if chosen == "claude":
        from . import claude_call

        return claude_call.run(
            model,
            system_prompt,
            user_input,
            schema=schema,
            tools=tools,
            cwd=cwd,
            timeout=timeout,
            effort=effort,
        )
    if chosen == "codex":
        return _run_codex(model, system_prompt, user_input, schema, cwd, timeout)
    if chosen == "gemini":
        return _run_gemini(model, system_prompt, user_input, schema, cwd, timeout)
    if chosen == "anthropic":
        return _run_anthropic(model, system_prompt, user_input, schema, resolved_base_url, timeout)
    if chosen == "openai":
        return _run_openai(model, system_prompt, user_input, schema, resolved_base_url, timeout)
    raise CallError(f"unknown LLM backend: {chosen!r} (expected one of {', '.join(BACKENDS)})")
