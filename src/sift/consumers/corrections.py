"""Archive consumer: detect repeated user corrections and propose hooks/barriers on 2nd violation.

A rule already in context that broke twice needs a structural barrier (a hook,
lint gate, permission rule, or wrapper script), not louder wording. Single
sessions never see the second violation; this consumer groups corrections across
the shared transcript archive under `<state_dir>/corrections/` and writes
`<state_dir>/corrections.md`.
"""

import datetime
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import llm, transcript
from ..config import Settings
from ..state import canonical_repo, load_json, save_json, workflow_id
from . import common

EXTRACT_PROMPT = Path(__file__).parent.parent / "prompts" / "extract-corrections.md"
MATCH_PROMPT = Path(__file__).parent.parent / "prompts" / "match-corrections.md"
MATCH_BATCH = 120
BARRIER_MIN_SESSIONS = 2

BARRIER_TYPES = ["hook", "lint", "permission", "script", "rule"]

EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "corrections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "rule": {"type": "string"},
                    "source": {"enum": ["standing_rule", "missing_rule"]},
                    "skill_or_file": {"type": "string"},
                    "barrier_hint": {"enum": BARRIER_TYPES},
                    "evidence": {"type": "string"},
                },
                "required": ["rule", "source", "skill_or_file", "barrier_hint", "evidence"],
            },
        }
    },
    "required": ["corrections"],
}

MATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "matches": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "group_id": {"type": ["string", "null"]},
                    "new_rule": {"type": "string"},
                    "barrier_hint": {"enum": BARRIER_TYPES},
                },
                "required": ["index", "group_id", "new_rule", "barrier_hint"],
            },
        }
    },
    "required": ["matches"],
}


@dataclass
class Report:
    log: list[str] = field(default_factory=list)
    cost: float = 0.0
    sessions_read: int = 0
    limit_hit: bool = False


class CorrectionState:
    """Isolated state for the corrections consumer under `<state_dir>/corrections/`."""

    def __init__(self, directory: Path) -> None:
        self.dir = directory
        self.groups: dict[str, dict[str, Any]] = load_json(directory / "groups.json", {})

    def session_path(self, session_id: str) -> Path:
        return self.dir / "sessions" / f"{session_id}.json"

    def load_session(self, session_id: str) -> dict[str, Any] | None:
        return load_json(self.session_path(session_id), None)

    def save_session(self, record: dict[str, Any]) -> None:
        save_json(self.session_path(record["session"]), record)

    def sessions(self) -> Iterator[dict[str, Any]]:
        folder = self.dir / "sessions"
        if not folder.exists():
            return
        for path in sorted(folder.glob("*.json")):
            yield load_json(path, {})

    def save(self) -> None:
        save_json(self.dir / "groups.json", self.groups)

    def add_group(self, rule: str, barrier_hint: str, skill_or_file: str = "") -> str:
        gid = workflow_id(rule)
        self.groups.setdefault(
            gid, {"rule": rule, "barrier_hint": barrier_hint, "skill_or_file": skill_or_file}
        )
        return gid


@dataclass
class GroupStats:
    gid: str
    rule: str
    barrier_hint: str
    skill_or_file: str
    sessions: set[str] = field(default_factory=set)
    repos: set[str] = field(default_factory=set)
    standing_violations: int = 0
    evidence: list[str] = field(default_factory=list)


def pending(archive_dir: Path, st: CorrectionState, since: float | None, until: float | None) -> list[Path]:
    """Archived `.md` transcripts not yet scanned (or changed since last scan)."""
    return common.pending_transcripts(archive_dir, st.load_session, since, until, st.save_session)


def extract_one(path: Path, settings: Settings) -> dict[str, Any]:
    header, body = transcript.parse(path.read_text(encoding="utf-8"), path)
    result: dict[str, Any] = {
        "session": header.session,
        "directory": header.directory,
        "started": header.started,
        "repo": header.repo_id,
        "agent": header.agent,
        "mtime": path.stat().st_mtime,
        "content_hash": common.file_hash(path),
        "corrections": [],
        "cost_usd": 0.0,
    }
    if not transcript.has_events(body):
        return result
    data, cost = llm.run(
        settings.models["extract"],
        EXTRACT_PROMPT.read_text(encoding="utf-8"),
        body,
        schema=EXTRACT_SCHEMA,
    )
    result["corrections"] = data["corrections"]
    result["cost_usd"] = cost
    return result


def extract_all(paths: list[Path], settings: Settings, st: CorrectionState, report: Report) -> list[str]:
    read: list[str] = []
    for result in common.run_parallel(
        paths,
        lambda p: extract_one(p, settings),
        lambda p: p.name,
        what="corrections extract",
        parallel=settings.parallel,
        report=report,
    ):
        st.save_session(result)
        read.append(result["session"])
    return read


def unmatched(st: CorrectionState) -> list[dict[str, Any]]:
    return [s for s in st.sessions() if any(not c.get("group_id") for c in s.get("corrections", []))]


def match_all(records: list[dict[str, Any]], st: CorrectionState, settings: Settings) -> float:
    prompt = MATCH_PROMPT.read_text(encoding="utf-8")
    cost = 0.0
    for batch in common.batches(records, MATCH_BATCH, "corrections"):
        items = [c for record in batch for c in record["corrections"] if not c.get("group_id")]
        if not items:
            continue
        request = {
            "known": [
                {"id": gid, "rule": g["rule"], "barrier_hint": g.get("barrier_hint", "hook")}
                for gid, g in st.groups.items()
            ],
            "new": [{"index": i, **c} for i, c in enumerate(items)],
        }
        data, c = llm.run(settings.models["match"], prompt, json.dumps(request), schema=MATCH_SCHEMA)
        cost += c
        by_index = {m["index"]: m for m in data["matches"]}
        for i, item in enumerate(items):
            match = by_index.get(i)
            barrier = (match and match.get("barrier_hint")) or item.get("barrier_hint") or "hook"
            if match and match.get("group_id") in st.groups:
                gid = match["group_id"]
                item["group_id"] = gid
                if barrier != "rule" and st.groups[gid].get("barrier_hint") == "rule":
                    st.groups[gid]["barrier_hint"] = barrier
            else:
                rule = (match and match.get("new_rule")) or item["rule"]
                item["group_id"] = st.add_group(rule, barrier, item.get("skill_or_file", ""))
        st.save()
        for record in batch:
            st.save_session(record)
    return cost


def aggregate(st: CorrectionState) -> list[GroupStats]:
    """Aggregate matched corrections per group, sorted by session count descending."""
    stats: dict[str, GroupStats] = {}
    for record in st.sessions():
        sid = record["session"]
        repo = canonical_repo(record.get("repo", ""))
        for corr in record.get("corrections", []):
            gid = corr.get("group_id")
            if not gid or gid not in st.groups:
                continue
            group = st.groups[gid]
            entry = stats.setdefault(
                gid,
                GroupStats(
                    gid=gid,
                    rule=group["rule"],
                    barrier_hint=group.get("barrier_hint", "hook"),
                    skill_or_file=group.get("skill_or_file", ""),
                ),
            )
            entry.sessions.add(sid)
            if repo:
                entry.repos.add(repo)
            if corr.get("source") == "standing_rule":
                entry.standing_violations += 1
            quote = (corr.get("evidence") or "").strip()
            if quote and quote not in entry.evidence and len(entry.evidence) < 3:
                entry.evidence.append(quote)
    return sorted(stats.values(), key=lambda g: (-len(g.sessions), -len(g.repos), g.rule))


def render_report(
    stats: list[GroupStats],
    report: Report,
    now: datetime.datetime | None = None,
    backend: str = "claude",
) -> str:
    stamp = now or datetime.datetime.now()
    barriers = [g for g in stats if len(g.sessions) >= BARRIER_MIN_SESSIONS]
    watch = [g for g in stats if len(g.sessions) < BARRIER_MIN_SESSIONS]

    lines = [
        f"# Corrections report ({stamp:%Y-%m-%d %H:%M})",
        "",
        f"Sessions scanned: {report.sessions_read}. Cost reported by {backend}: ${report.cost:.2f}.",
        "",
        "## Changes and problems",
        *(f"- {line}" for line in report.log or ["none"]),
        "",
        "## Propose a barrier (2+ sessions — hook, lint, permission, or script)",
    ]
    if not barriers:
        lines.append("- none")
    for g in barriers:
        repos = ", ".join(sorted(Path(r).name for r in g.repos)) or "unknown"
        barrier = g.barrier_hint if g.barrier_hint != "rule" else "hook"
        standing = f", {g.standing_violations} broke a standing rule" if g.standing_violations else ""
        ref = f" ({g.skill_or_file})" if g.skill_or_file else ""
        lines.append(
            f"- **{g.rule}**{ref} · {len(g.sessions)} sessions across {len(g.repos)} "
            f"{'repo' if len(g.repos) == 1 else 'repos'} ({repos}{standing}) · propose: `{barrier}`"
        )
        for quote in g.evidence:
            lines.append(f"  - `{quote}`")

    lines += ["", "## Seen once (watch list)"]
    if not watch:
        lines.append("- none")
    for g in watch:
        repos = ", ".join(sorted(Path(r).name for r in g.repos)) or "unknown"
        lines.append(f"- {g.rule} ({repos}) · `{g.barrier_hint}`")
    return "\n".join(lines) + "\n"


def run(
    archive_dir: Path,
    settings: Settings,
    since: float | None = None,
    until: float | None = None,
    write: bool = True,
    log_prefix: list[str] | None = None,
) -> str:
    """Run the corrections detector over `archive_dir` and write `<state_dir>/corrections.md`."""
    _ = write
    st = CorrectionState(settings.state_dir / "corrections")
    report = Report(log=list(log_prefix or []))

    paths = pending(archive_dir, st, since, until)
    read = extract_all(paths, settings, st, report)
    report.sessions_read = len(read)

    to_match = [] if report.limit_hit else unmatched(st)
    if to_match:
        try:
            report.cost += match_all(to_match, st, settings)
        except llm.UsageLimitError as error:
            report.log.append(f"stopped: usage limit reached ({error}); the next run continues")
            report.limit_hit = True
        except Exception as error:  # noqa: BLE001 - unmatched records remain saved and retry next run
            report.log.append(f"corrections matching failed, will retry: {str(error)[:200]}")

    out = settings.state_dir / "corrections.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_report(aggregate(st), report, backend=settings.backend), encoding="utf-8")
    return str(out)
