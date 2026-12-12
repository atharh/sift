"""Find capabilities that sessions in different repos met by different methods.

The extract call tags each session's hard steps with a capability and a
method in free text. Capability matching maps each one onto the known list
in capabilities.json, so differently worded tags land on one entry. A
capability is a divergence when two or more methods used within
`divergence_days` of its newest use were used in two or more repos.
"""

import datetime
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ... import llm
from ...config import Settings
from ...state import State, canonical_repo

MATCH_PROMPT = Path(__file__).parents[2] / "prompts" / "match-capabilities.md"

MATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "matches": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "capability_id": {"type": ["string", "null"]},
                    "new_capability": {"type": "string"},
                    "method_id": {"type": ["string", "null"]},
                    "new_method": {"type": "string"},
                    "skill": {"type": ["string", "null"]},
                },
                "required": ["index", "capability_id", "new_capability", "method_id", "new_method", "skill"],
            },
        }
    },
    "required": ["matches"],
}


@dataclass
class Divergence:
    cid: str
    name: str
    newest: datetime.date
    skill: str | None
    # Each counted method's name, with the repos of the sessions that used it.
    methods: dict[str, set[str]]

    @property
    def repos(self) -> set[str]:
        return set().union(*self.methods.values())


def key(cid: str) -> str:
    """The divergence's key in written.json, and so in its line's marker."""
    return f"cap:{cid}"


def is_key(key: str) -> bool:
    """Whether a written.json key is a divergence's rather than a workflow's."""
    return key.startswith("cap:")


def untagged(st: State) -> list[dict[str, Any]]:
    """Saved sessions with a hard step not yet matched to a known capability."""
    return [s for s in st.sessions() if any(not h.get("capability_id") for h in s.get("hard_steps", []))]


def match_all(
    groups: list[list[dict[str, Any]]], st: State, installed: list[dict[str, str]], settings: Settings
) -> float:
    """Tag every untagged hard step in groups with a capability id and a method id, adding new ones,
    and record on each capability the first installed skill found to cover it.

    Each group is one call. Saves after each, so a failed call keeps the groups before it.
    """
    prompt = MATCH_PROMPT.read_text(encoding="utf-8")
    skill_names = {s["name"] for s in installed}
    cost = 0.0
    for group in groups:
        items = [h for record in group for h in record["hard_steps"] if not h.get("capability_id")]
        request = {
            "known": [
                {
                    "id": cid,
                    "name": cap["name"],
                    "methods": [{"id": mid, "name": m["name"]} for mid, m in cap["methods"].items()],
                }
                for cid, cap in st.capabilities.items()
            ],
            "skills": installed,
            "new": [
                {"index": i, "capability": h["capability"], "method": h["method"]}
                for i, h in enumerate(items)
            ],
        }
        data, c = llm.run(settings.models["match"], prompt, json.dumps(request), schema=MATCH_SCHEMA)
        cost += c
        by_index = {m["index"]: m for m in data["matches"]}
        for i, step in enumerate(items):
            match = by_index.get(i, {})
            cid = match.get("capability_id")
            if cid not in st.capabilities:
                cid = st.add_capability(match.get("new_capability") or step["capability"])
            skill = match.get("skill")
            if skill in skill_names and not st.capabilities[cid].get("skill"):
                st.capabilities[cid]["skill"] = skill
            mid = match.get("method_id")
            if mid not in st.capabilities[cid]["methods"]:
                mid = st.add_method(cid, match.get("new_method") or step["method"])
            step["capability_id"], step["method_id"] = cid, mid
        st.save()
        for record in group:
            st.save_session(record)
    return cost


def find(st: State, days: int) -> list[Divergence]:
    """Every divergence, newest use first. Dates are the sessions' start dates, never today's."""
    # capability id -> method id -> [(start date, repo)], one entry per session.
    uses: dict[str, dict[str, list[tuple[datetime.date, str]]]] = {}
    for record in st.sessions():
        started = record.get("started", "")[:10]
        if not started:
            continue
        date = datetime.date.fromisoformat(started)
        pairs = {
            (h["capability_id"], h["method_id"]) for h in record.get("hard_steps", []) if h.get("method_id")
        }
        for cid, mid in pairs:
            uses.setdefault(cid, {}).setdefault(mid, []).append(
                (date, canonical_repo(record.get("repo", "")))
            )
    found = []
    for cid, methods in uses.items():
        cap = st.capabilities.get(cid)
        if not cap:
            continue
        newest = max(date for used in methods.values() for date, _ in used)
        start = newest - datetime.timedelta(days=days)
        # Only sessions inside the window count, for the methods and for their repos.
        counted = {
            cap["methods"].get(mid, {}).get("name", mid): repos
            for mid, used in methods.items()
            if (repos := {repo for date, repo in used if date >= start})
        }
        divergence = Divergence(cid, cap["name"], newest, cap.get("skill"), counted)
        if len(counted) >= 2 and len(divergence.repos) >= 2:
            found.append(divergence)
    return sorted(found, key=lambda d: (d.newest, d.name), reverse=True)


def methods_text(divergence: Divergence) -> str:
    return "; ".join(
        f"{name} ({', '.join(sorted(Path(r).name for r in repos))})"
        for name, repos in sorted(divergence.methods.items())
    )


def text(divergence: Divergence) -> str:
    """The divergence's skill candidate line, without its date and marker."""
    n, r = len(divergence.methods), len(divergence.repos)
    return f"{divergence.name} · {n} methods across {r} repos · {methods_text(divergence)}"
