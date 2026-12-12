"""Recheck which installed skill covers each known capability and workflow, whenever the
installed skills change.

Matching names a covering skill only for what it is matching that run, and keeps the first one
named, so without this a skill installed, renamed or deleted later would never change it.
"""

import json
from pathlib import Path
from typing import Any

from ... import llm
from ...config import Settings
from ...state import State

PROMPT = Path(__file__).parents[2] / "prompts" / "recheck-coverage.md"
BATCH = 150

SCHEMA = {
    "type": "object",
    "properties": {
        "covered": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "skill": {"type": ["string", "null"]}},
                "required": ["id", "skill"],
            },
        }
    },
    "required": ["covered"],
}


def records(st: State) -> dict[str, dict[str, Any]]:
    """Every capability and workflow by the id the model sees; capability ids carry `cap:`."""
    found = {f"cap:{cid}": cap for cid, cap in st.capabilities.items()}
    found.update(st.workflows)
    return found


def recheck(st: State, installed: list[dict[str, str]], settings: Settings) -> tuple[list[str], float]:
    """Replace every recorded covering skill when the installed skill names differ from the last
    recheck's. Nothing is saved until every call has answered, so a failure retries next run.

    Returns the log lines and the cost.
    """
    names = sorted({s["name"] for s in installed})
    if st.skills == names:
        return [], 0.0
    if not names and st.skills:
        # A scan that finds nothing at all is far likelier a missing folder than every skill deleted.
        return ["skill scan found no skills; coverage left as it was"], 0.0
    by_id = records(st)
    items = [
        {"id": rid, "kind": "capability", "name": r["name"]}
        if rid.startswith("cap:")
        else {"id": rid, "kind": "workflow", "name": r["name"], "steps": r.get("steps", [])}
        for rid, r in by_id.items()
    ]
    found: dict[str, str | None] = {}
    cost = 0.0
    if installed:
        prompt = PROMPT.read_text(encoding="utf-8")
        for start in range(0, len(items), BATCH):
            request = {"skills": installed, "items": items[start : start + BATCH]}
            data, c = llm.run(settings.models["match"], prompt, json.dumps(request), schema=SCHEMA)
            cost += c
            found.update(
                {e["id"]: e["skill"] for e in data["covered"] if e["skill"] is None or e["skill"] in names}
            )
    changed = 0
    for rid, record in by_id.items():
        # An item the model left out, or answered with a name that is not installed, keeps
        # its recorded skill while that skill is still installed.
        kept = record.get("skill") if record.get("skill") in names else None
        skill = found.get(rid, kept)
        if record.get("skill") != skill:
            record["skill"] = skill
            changed += 1
    previous = set(st.skills or [])
    st.skills = names
    st.save()
    added = ", ".join(sorted(set(names) - previous)) or "none"
    removed = ", ".join(sorted(previous - set(names))) or "none"
    return [
        f"installed skills changed (added: {added}; removed: {removed}): rechecked {len(by_id)} "
        f"capabilities and workflows, {changed} now covered by a different skill or none"
    ], cost
