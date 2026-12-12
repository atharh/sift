"""Merge known workflows that are the same workflow under different names.

Matching runs in batches, and the new workflows within one batch are never
compared with each other, so one workflow can get two ids and its sessions
split between them, each below the threshold. This pass asks the model for
pairs of duplicates, joins pairs that share an id into groups, keeps one id
per group, and retags the session files.

Two methods find the pairs. "single" sends the whole list in one call.
"buckets" first sorts the list into narrow buckets, then compares each
bucket in a call of its own, so no call has to compare hundreds of items.

merges.json records every merge (the merged workflows, their written.json
entries, and which session entries were retagged), so a wrong one can be
undone by hand, and the size of the known list after the last pass.
"""

import concurrent.futures
import datetime
import json
from pathlib import Path
from typing import Any

from ... import llm
from ...config import Settings
from ...state import Seen, State, load_json, save_json

PROMPTS = Path(__file__).parents[2] / "prompts"
# The nightly run merges again once the known list has grown by this many workflows.
MERGE_EVERY = 100
METHODS = ("buckets", "single")

PAIRS_SCHEMA = {
    "type": "object",
    "properties": {
        "pairs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "ids": {"type": "array", "items": {"type": "string"}},
                    "reason": {"type": "string"},
                },
                "required": ["ids", "reason"],
            },
        }
    },
    "required": ["pairs"],
}
BUCKETS_SCHEMA = {
    "type": "object",
    "properties": {
        "buckets": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "ids"],
            },
        }
    },
    "required": ["buckets"],
}


def log_path(st: State) -> Path:
    return st.dir / "merges.json"


def due(st: State) -> bool:
    known_after = load_json(log_path(st), {}).get("known_after", 0)
    return len(st.workflows) - known_after >= MERGE_EVERY


def call(
    prompt: str, request: dict[str, Any], schema: dict[str, Any], settings: Settings
) -> tuple[Any, float]:
    return llm.run(
        settings.models["merge"],
        (PROMPTS / prompt).read_text(encoding="utf-8"),
        json.dumps(request),
        schema=schema,
        effort=settings.merge_effort,
    )


def find_pairs(
    ids: list[str], st: State, counts: dict[str, Seen], settings: Settings
) -> tuple[list[dict[str, Any]], float]:
    known = [
        {
            "id": wid,
            "name": st.workflows[wid]["name"],
            "steps": st.workflows[wid]["steps"],
            "sessions": len(counts[wid].sessions) if wid in counts else 0,
        }
        for wid in ids
    ]
    data, cost = call("merge-workflows.md", {"known": known}, PAIRS_SCHEMA, settings)
    return data["pairs"], cost


def buckets(st: State, settings: Settings) -> tuple[list[list[str]], float]:
    """The known ids sorted into buckets of possible duplicates. Ids the model left out get none."""
    known = [{"id": k, "name": v["name"], "steps": v["steps"]} for k, v in st.workflows.items()]
    data, cost = call("bucket-workflows.md", {"known": known}, BUCKETS_SCHEMA, settings)
    used: set[str] = set()
    found = []
    for bucket in data["buckets"]:
        ids = [wid for wid in dict.fromkeys(bucket["ids"]) if wid in st.workflows and wid not in used]
        used.update(ids)
        found.append(ids)
    return found, cost


def all_pairs(
    st: State, counts: dict[str, Seen], settings: Settings, method: str
) -> tuple[list[dict[str, Any]], float, list[str]]:
    """Every pair the model calls the same, with the cost and log lines."""
    if method == "single":
        found, cost = find_pairs(list(st.workflows), st, counts, settings)
        return found, cost, []
    groups, cost = buckets(st, settings)
    to_compare = [ids for ids in groups if len(ids) >= 2]
    unplaced = len(st.workflows) - sum(len(ids) for ids in groups)
    log = [f"buckets: {len(groups)}, {len(to_compare)} with two or more workflows"]
    if unplaced:
        log.append(f"buckets: {unplaced} workflows the model left out of every bucket")
    pairs: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(settings.parallel) as pool:
        for found, c in pool.map(lambda ids: find_pairs(ids, st, counts, settings), to_compare):
            pairs += found
            cost += c
    return pairs, cost, log


def join(pairs: list[dict[str, Any]], st: State) -> tuple[list[list[str]], int]:
    """Groups of ids joined by pairs, so a pair sharing an id with another pair joins its group.

    Also returns how many pairs were ignored because they did not name two known ids.
    """
    parent: dict[str, str] = {}

    def root(wid: str) -> str:
        while parent.setdefault(wid, wid) != wid:
            wid = parent[wid]
        return wid

    ignored = 0
    for pair in pairs:
        ids = list(dict.fromkeys(pair["ids"]))
        if len(ids) != 2 or not all(wid in st.workflows for wid in ids):
            ignored += 1
            continue
        parent[root(ids[1])] = root(ids[0])
    members: dict[str, list[str]] = {}
    for wid in parent:
        members.setdefault(root(wid), []).append(wid)
    return sorted(members.values()), ignored


def is_open(st: State, wid: str) -> bool:
    entry = st.written.get(wid)
    return entry is not None and not entry.get("closed")


def merge(
    st: State, settings: Settings, method: str = "buckets", dry_run: bool = False
) -> tuple[list[str], float]:
    """Merge the duplicates the model finds, or with dry_run only list them. Returns (log lines, cost)."""
    counts = st.counts()
    pairs, cost, log = all_pairs(st, counts, settings, method)
    groups, ignored = join(pairs, st)
    if ignored:
        log.append(f"ignored {ignored} pairs that did not name two known workflows")
    reasons = {frozenset(p["ids"]): p["reason"] for p in pairs}

    def rank(wid: str) -> tuple[bool, bool, int, str]:
        # A workflow with a line in a candidates file keeps its id, so its
        # marker still matches; an open line before a closed one. Then the one
        # seen in the most sessions.
        entry = st.written.get(wid)
        seen = counts.get(wid)
        return entry is None, bool(entry and entry.get("closed")), -len(seen.sessions if seen else ()), wid

    def label(wid: str) -> str:
        seen = counts.get(wid)
        return f"'{st.workflows[wid]['name']}' ({len(seen.sessions) if seen else 0})"

    remap: dict[str, str] = {}
    for ids in groups:
        keeper = min(ids, key=rank)
        merged = []
        for wid in ids:
            if wid == keeper:
                continue
            if wid in st.written and (is_open(st, wid) or is_open(st, keeper)):
                # Merging would orphan an open line in its candidates file, or
                # reopen a line the person already ticked or deleted.
                log.append(f"kept apart: {st.workflows[wid]['name']} has a candidate line of its own")
                continue
            merged.append(wid)
            remap[wid] = keeper
        if merged:
            log.append(f"merged {', '.join(label(w) for w in merged)} into {label(keeper)}")
            if dry_run:
                log += [
                    f"    because: {reason}"
                    for key, reason in reasons.items()
                    if key <= set(merged) | {keeper}
                ]
    if dry_run:
        return log, cost

    entries: dict[str, dict[str, Any]] = {}
    for wid, keeper in remap.items():
        kept = st.workflows[keeper]
        if not kept.get("skill") and st.workflows[wid].get("skill"):
            kept["skill"] = st.workflows[wid]["skill"]
        entry = entries.setdefault(
            keeper, {"date": datetime.date.today().isoformat(), "kept": keeper, "merged": {}}
        )
        entry["merged"][wid] = {"workflow": st.workflows[wid], "written": st.written.get(wid), "sessions": {}}

    changed = []
    for record in st.sessions():
        touched = False
        for i, wf in enumerate(record.get("workflows", [])):
            old = wf.get("known_id")
            if old in remap:
                wf["known_id"] = remap[old]
                entries[remap[old]]["merged"][old]["sessions"].setdefault(record["session"], []).append(i)
                touched = True
        if touched:
            changed.append(record)

    for wid in remap:
        del st.workflows[wid]
        st.written.pop(wid, None)
    for record in changed:
        st.save_session(record)
    st.save()
    # Saved last, so a pass that fails partway is retried by the next run.
    history = load_json(log_path(st), {}).get("merges", [])
    save_json(log_path(st), {"known_after": len(st.workflows), "merges": history + list(entries.values())})
    return log, cost
