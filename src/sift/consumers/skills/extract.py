"""List the workflows and hard steps in one archived (or raw) session transcript."""

from pathlib import Path
from typing import Any

from ... import compact, llm, transcript

PROMPT = Path(__file__).parents[2] / "prompts" / "extract-workflows.md"

SCHEMA = {
    "type": "object",
    "properties": {
        "workflows": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "steps": {"type": "array", "items": {"type": "string"}},
                    "started_by": {"enum": ["user", "assistant"]},
                    "evidence": {"type": "string"},
                },
                "required": ["name", "steps", "started_by", "evidence"],
            },
        },
        "hard_steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"capability": {"type": "string"}, "method": {"type": "string"}},
                "required": ["capability", "method"],
            },
        },
    },
    "required": ["workflows", "hard_steps"],
}


def extract_archive(path: Path | str, model: str) -> dict[str, Any]:
    """Extract workflows and hard steps from an archived `.md` transcript.

    Validates the transcript's YAML frontmatter and sends only the compact
    transcript body to the model.
    """
    path = Path(path)
    header, body = transcript.parse(path.read_text(encoding="utf-8"), path)
    result: dict[str, Any] = {
        "session": header.session,
        "directory": header.directory,
        "started": header.started,
        "repo": header.repo_id,
        "agent": header.agent,
        "machine": header.machine,
        "workflows": [],
        "hard_steps": [],
        "cost_usd": 0.0,
    }
    if not transcript.has_events(body):
        return result
    data, cost = read(body, model)
    result["workflows"] = data["workflows"]
    result["hard_steps"] = data["hard_steps"]
    result["cost_usd"] = cost
    return result


def extract(path: Path | str, model: str) -> dict[str, Any]:
    """{session, directory, started, workflows, hard_steps, cost_usd} for an archive `.md` or raw `.jsonl`."""
    path = Path(path)
    if path.suffix == ".md":
        return extract_archive(path, model)
    result: dict[str, Any] = {
        **compact.session_info(path),
        "workflows": [],
        "hard_steps": [],
        "cost_usd": 0.0,
    }
    text = compact.compact_file(path)
    if not text:
        return result
    data, cost = read(text, model)
    result["workflows"] = data["workflows"]
    result["hard_steps"] = data["hard_steps"]
    result["cost_usd"] = cost
    return result


def read(text: str, model: str) -> tuple[dict[str, Any], float]:
    """{workflows, hard_steps} in one session's compact text, and the call's cost."""
    return llm.run(model, PROMPT.read_text(encoding="utf-8"), text, schema=SCHEMA)
