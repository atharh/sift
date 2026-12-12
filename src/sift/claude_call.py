"""Claude Code (`claude -p`) backend driver for `sift.llm`."""

import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .llm import CallError, UsageLimitError

# The executable to call for the `claude` backend. Tests point this at a fake.
CLAUDE = "claude"

LIMIT_MESSAGE = re.compile(r"hit your .*limit", re.I)


def command(
    model: str,
    system_prompt: str,
    schema: dict[str, Any] | None = None,
    tools: str = "",
    effort: str = "",
) -> list[str]:
    # No skills, MCP servers or user settings, so the call sees only what it
    # is given. No session persistence, so sift's own calls never show up as
    # transcripts for a later run to read.
    cmd = [
        CLAUDE, "-p",
        "--no-session-persistence",
        "--tools", tools,
        "--disable-slash-commands",
        "--strict-mcp-config",
        "--setting-sources", "local",
        "--system-prompt", system_prompt,
        "--output-format", "json",
    ]  # fmt: skip
    if model and model != "default":
        cmd += ["--model", model]
    if effort:
        cmd += ["--effort", effort]
    if tools:
        # -p cannot answer permission prompts, so the tools it may use are
        # approved up front.
        cmd += ["--allowedTools", tools, "--permission-mode", "acceptEdits"]
    if schema is not None:
        cmd += ["--json-schema", json.dumps(schema)]
    return cmd


def parse(stdout: str) -> tuple[Any, float]:
    """Return (the structured output, or else the result text; the cost in USD)."""
    try:
        envelope = json.loads(stdout)
    except json.JSONDecodeError as error:
        raise CallError(f"claude -p printed no JSON: {stdout[:200]!r}") from error
    if envelope.get("is_error"):
        message = str(envelope.get("result"))
        if LIMIT_MESSAGE.search(message):
            raise UsageLimitError(message)
        raise CallError(f"claude -p failed: {message}")
    cost = float(envelope.get("total_cost_usd") or 0.0)
    data = envelope.get("structured_output")
    if data is None:
        result = envelope.get("result", "")
        try:
            data = json.loads(result)
        except (json.JSONDecodeError, TypeError):
            data = result
    return data, cost


def run(
    model: str,
    system_prompt: str,
    user_input: str,
    schema: dict[str, Any] | None = None,
    tools: str = "",
    cwd: Path | None = None,
    timeout: int = 900,
    effort: str = "",
) -> tuple[Any, float]:
    """Run one headless `claude -p` call in cwd, or in an empty directory so no CLAUDE.md loads."""
    cmd = command(model, system_prompt, schema, tools, effort)
    with tempfile.TemporaryDirectory() as empty:
        proc = subprocess.run(
            cmd, input=user_input, capture_output=True, text=True, cwd=cwd or empty, timeout=timeout
        )
    if proc.returncode != 0 and not proc.stdout.strip():
        raise CallError(f"claude -p exited {proc.returncode}: {proc.stderr.strip()[:300]}")
    return parse(proc.stdout)
