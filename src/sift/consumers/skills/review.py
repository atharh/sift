"""Review each skill candidate before its line is written: is it worth the person's attention
at all? For a divergence, also pick the method to standardize on.

Counting alone proposes routine, such as one edit wrapped in the steps the person's rules
already prescribe. A workflow's verdict is stored on the workflow, so each one is paid for
once. A divergence's verdict is stored on its capability with the methods it judged, so it is
reviewed again only when its methods change while it is open. A declined candidate is closed in
written.json; `declined` shows it to the person for a while and reviews it again once its
evidence grows.
"""

import datetime
import json
from pathlib import Path
from typing import Any

from ... import llm
from ...config import Settings
from ...state import State
from . import divergence
from .divergence import Divergence

PROMPT = Path(__file__).parents[2] / "prompts" / "review-candidates.md"
DIVERGENCE_PROMPT = Path(__file__).parents[2] / "prompts" / "review-divergences.md"
BATCH = 40

VERDICT = {
    "id": {"type": "string"},
    "keep": {"type": "boolean"},
    "reason": {"type": "string"},
}


def schema(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "verdicts": {
                "type": "array",
                "items": {"type": "object", "properties": properties, "required": list(properties)},
            }
        },
        "required": ["verdicts"],
    }


SCHEMA = schema(VERDICT)
DIVERGENCE_SCHEMA = schema({**VERDICT, "best": {"type": "string"}, "why": {"type": "string"}})


def rules(settings: Settings) -> str:
    path = settings.review_rules
    return path.read_text(encoding="utf-8") if path and path.exists() else ""


def one_line(text: str) -> str:
    """Model text made safe to end a candidate line: no line breaks, and nothing that reads as
    a marker."""
    return " ".join(text.split()).replace("<!--", "").replace("-->", "")


def decline(st: State, key: str, name: str, reason: str, log: list[str], sessions: int = 0) -> None:
    """Close a declined candidate, unless the person already closed it, recording the date, the
    reason, and for a workflow the sessions seen, which a later review is measured against."""
    entry = st.written.get(key)
    # A decline reviewed again, because its evidence grew, is declined afresh.
    if entry and entry.get("closed") and entry["closed"] != "declined":
        return
    # Only a declined candidate gets a new entry: an open one without a line reads as deleted.
    entry = st.written.setdefault(key, {})
    for stale in ("regrown", "settled", "shown"):
        entry.pop(stale, None)
    entry.update(
        closed="declined",
        reason=one_line(reason),
        declined_on=datetime.date.today().isoformat(),
        declined_at=sessions,
    )
    log.append(f"{name}: declined by review: {reason}")


def keep(st: State, key: str) -> None:
    """A decline reviewed again and now kept loses its entry, so it is written as a candidate."""
    if st.written.get(key, {}).get("closed") == "declined":
        del st.written[key]


def review(
    st: State, keys: list[str], installed: list[dict[str, str]], settings: Settings
) -> tuple[list[str], float]:
    """Review the workflows among keys that have no verdict yet, and close the declined ones.

    Saves after each batch, so a failed call keeps the verdicts before it.
    Returns the log lines and the cost.
    """
    counts = st.counts(days=settings.workflow_days)
    todo = [k for k in dict.fromkeys(keys) if k in st.workflows and "review" not in st.workflows[k]]
    if not todo:
        return [], 0.0
    prompt = PROMPT.read_text(encoding="utf-8")
    text = rules(settings)
    log: list[str] = []
    cost = 0.0
    for start in range(0, len(todo), BATCH):
        batch = todo[start : start + BATCH]
        candidates: list[dict[str, Any]] = []
        for wid in batch:
            workflow = st.workflows[wid]
            seen = counts.get(wid)
            candidates.append(
                {
                    "id": wid,
                    "name": workflow["name"],
                    "steps": workflow.get("steps", []),
                    "sessions": len(seen.sessions) if seen else 0,
                    "repos": sorted(Path(r).name for r in seen.repos) if seen else [],
                }
            )
        request = {"rules": text, "skills": installed, "candidates": candidates}
        data, c = llm.run(settings.models["review"], prompt, json.dumps(request), schema=SCHEMA)
        cost += c
        for verdict in data["verdicts"]:
            wid = verdict["id"]
            # An id the model made up, or answered twice, changes nothing.
            if wid not in batch or "review" in st.workflows[wid]:
                continue
            st.workflows[wid]["review"] = {"keep": verdict["keep"], "reason": verdict["reason"]}
            if verdict["keep"]:
                keep(st, wid)
            else:
                seen = counts.get(wid)
                n = len(seen.sessions) if seen else 0
                decline(st, wid, st.workflows[wid]["name"], verdict["reason"], log, n)
        st.save()
    return log, cost


def current(st: State, found: Divergence) -> dict[str, Any] | None:
    """The divergence's verdict, if it judged the methods the divergence has now, or the person
    brought it back, which holds whatever its methods."""
    verdict: dict[str, Any] | None = st.capabilities.get(found.cid, {}).get("review")
    if verdict and (verdict.get("by_person") or verdict.get("methods") == sorted(found.methods)):
        return verdict
    return None


def review_divergences(
    st: State, found: list[Divergence], installed: list[dict[str, str]], settings: Settings
) -> tuple[list[str], float]:
    """Review each open divergence whose methods changed since its verdict, recording the
    method to standardize on, and close the declined ones. A divergence the person kept by
    dismissing a suggested skill is left alone.

    Saves after each batch, so a failed call keeps the verdicts before it.
    Returns the log lines and the cost.
    """
    todo = []
    for d in found:
        entry = st.written.get(divergence.key(d.cid), {})
        # A decline whose methods grew is judged again.
        due = not entry.get("closed") or entry.get("regrown")
        if due and not entry.get("dismissed") and current(st, d) is None:
            todo.append(d)
    if not todo:
        return [], 0.0
    prompt = DIVERGENCE_PROMPT.read_text(encoding="utf-8")
    text = rules(settings)
    log: list[str] = []
    cost = 0.0
    for start in range(0, len(todo), BATCH):
        batch = {d.cid: d for d in todo[start : start + BATCH]}
        items = [
            {
                "id": d.cid,
                "name": d.name,
                "methods": [
                    {"name": name, "repos": sorted(Path(r).name for r in repos)}
                    for name, repos in sorted(d.methods.items())
                ],
            }
            for d in batch.values()
        ]
        request = {"rules": text, "skills": installed, "divergences": items}
        data, c = llm.run(settings.models["review"], prompt, json.dumps(request), schema=DIVERGENCE_SCHEMA)
        cost += c
        for verdict in data["verdicts"]:
            # An id the model made up, or answered twice, changes nothing.
            if verdict["id"] not in batch:
                continue
            d = batch.pop(verdict["id"])
            # A pick that names no counted method is no pick.
            best = verdict["best"] if verdict["best"] in d.methods else ""
            st.capabilities[d.cid]["review"] = {
                "methods": sorted(d.methods),
                "keep": verdict["keep"],
                "reason": verdict["reason"],
                "best": best,
                "why": one_line(verdict["why"]) if best else "",
            }
            if verdict["keep"]:
                keep(st, divergence.key(d.cid))
            else:
                decline(st, divergence.key(d.cid), d.name, verdict["reason"], log)
        st.save()
    return log, cost
