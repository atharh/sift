"""Archive consumer: detect skill drift and propose concrete edits to `SKILL.md`.

A skill drifts when a session either:
- skips an installed skill that already covers the session's workflow or capability, or
- invokes the skill but hits errors and has to work around it.

Only sessions matching one of those zero-LLM pre-filters are sent to the model.
Per-(session, skill) verdicts are cached under `<state_dir>/drift/` so unchanged
transcripts are never paid for twice, and findings are written to `<state_dir>/drift.md`
for human review (sift never edits a skill automatically).
"""

import datetime
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import llm, skills, transcript
from ..config import Settings
from ..state import State, canonical_repo, load_json, save_json
from . import common

DETECT_PROMPT = Path(__file__).parent.parent / "prompts" / "detect-drift.md"
SKILL_CHARS = 6000
SAFE_KEY = re.compile(r"[^A-Za-z0-9._-]+")

DRIFT_SCHEMA = {
    "type": "object",
    "properties": {
        "drifted": {"type": "boolean"},
        "kind": {"enum": ["skipped", "worked_around", "failed", "none"]},
        "summary": {"type": "string"},
        "evidence": {"type": "string"},
        "proposed_lines": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["drifted", "kind", "summary", "evidence", "proposed_lines"],
}


@dataclass(frozen=True)
class DriftCandidate:
    path: Path
    mtime: float
    content_hash: str
    header: transcript.TranscriptHeader
    skill: str
    skill_path: Path
    trigger: str  # "skipped" | "worked_around"


@dataclass
class Report:
    log: list[str] = field(default_factory=list)
    cost: float = 0.0
    checked: int = 0
    limit_hit: bool = False


class DriftState:
    """Isolated state for the skill-drift consumer under `<state_dir>/drift/`."""

    def __init__(self, directory: Path) -> None:
        self.dir = directory

    def item_path(self, session_id: str, skill: str) -> Path:
        safe_session = SAFE_KEY.sub("-", session_id).strip("-") or "session"
        safe_skill = SAFE_KEY.sub("-", skill).strip("-") or "skill"
        return self.dir / "sessions" / f"{safe_session}__{safe_skill}.json"

    def load_item(self, session_id: str, skill: str) -> dict[str, Any] | None:
        return load_json(self.item_path(session_id, skill), None)

    def save_item(self, record: dict[str, Any]) -> None:
        save_json(self.item_path(record["session"], record["skill"]), record)

    def items(self) -> Iterator[dict[str, Any]]:
        folder = self.dir / "sessions"
        if not folder.exists():
            return
        for path in sorted(folder.glob("*.json")):
            yield load_json(path, {})


@dataclass
class SkillDriftSummary:
    skill: str
    skill_path: str
    skipped: int = 0
    worked_around: int = 0
    failed: int = 0
    repos: set[str] = field(default_factory=set)
    findings: list[dict[str, Any]] = field(default_factory=list)
    proposed_lines: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.skipped + self.worked_around + self.failed


def _matched_skills_by_session(st: State) -> dict[str, set[str]]:
    """Skills that `skills` consumer state says cover workflows/capabilities in each session."""
    by_session: dict[str, set[str]] = {}
    for record in st.sessions():
        sid = record.get("session")
        if not isinstance(sid, str) or not sid:
            continue
        matched: set[str] = set()
        for wf in record.get("workflows", []):
            wid = wf.get("known_id")
            if wid and not st.written.get(wid, {}).get("dismissed"):
                skill = st.workflows.get(wid, {}).get("skill")
                if skill:
                    matched.add(skill)
        for step in record.get("hard_steps", []):
            cid = step.get("capability_id")
            if cid and not st.written.get(f"cap:{cid}", {}).get("dismissed"):
                skill = st.capabilities.get(cid, {}).get("skill")
                if skill:
                    matched.add(skill)
        if matched:
            by_session[sid] = matched
    return by_session


def _has_errors(body: str) -> bool:
    return any(line.startswith("E: ") for line in body.splitlines())


def pending_candidates(
    archive_dir: Path,
    st_skills: State,
    st_drift: DriftState,
    installed_paths: dict[str, Path],
    since: float | None,
    until: float | None,
) -> list[DriftCandidate]:
    """Find `(session, skill)` pairs worth checking for drift that are not cached at this mtime."""
    if not archive_dir.exists() or not installed_paths:
        return []
    matched_map = _matched_skills_by_session(st_skills)
    candidates: list[DriftCandidate] = []

    for path in sorted(archive_dir.glob("*.md"), key=lambda p: p.stat().st_mtime):
        mtime = path.stat().st_mtime
        if (since and mtime < since) or (until and mtime >= until):
            continue
        try:
            header, body = transcript.parse(path.read_text(encoding="utf-8"), path)
        except (OSError, transcript.FrontmatterError):
            continue
        if not transcript.has_events(body):
            continue

        used = skills.used_in_body(body)
        matched = matched_map.get(header.session, set())
        had_errors = _has_errors(body)

        pairs: list[tuple[str, str]] = []
        for skill in sorted(matched - used):
            if skill in installed_paths:
                pairs.append((skill, "skipped"))
        if had_errors:
            for skill in sorted(used):
                if skill in installed_paths:
                    pairs.append((skill, "worked_around"))

        file_digest: str | None = None
        for skill, trigger in pairs:
            saved = st_drift.load_item(header.session, skill)
            if saved and saved.get("trigger") == trigger:
                if saved.get("mtime") == mtime:
                    continue
                saved_hash = saved.get("content_hash")
                if isinstance(saved_hash, str):
                    if file_digest is None:
                        file_digest = common.file_hash(path)
                    if saved_hash == file_digest:
                        st_drift.save_item({**saved, "mtime": mtime})
                        continue
            if file_digest is None:
                file_digest = common.file_hash(path)
            candidates.append(
                DriftCandidate(
                    path=path,
                    mtime=mtime,
                    content_hash=file_digest,
                    header=header,
                    skill=skill,
                    skill_path=installed_paths[skill],
                    trigger=trigger,
                )
            )
    return candidates


def analyze_one(candidate: DriftCandidate, settings: Settings) -> dict[str, Any]:
    skill_text = candidate.skill_path.read_text(encoding="utf-8", errors="replace")[:SKILL_CHARS]
    _, body = transcript.parse(candidate.path.read_text(encoding="utf-8"), candidate.path)
    request = {
        "skill": {"name": candidate.skill, "content": skill_text},
        "trigger": candidate.trigger,
        "transcript": body,
    }
    data, cost = llm.run(
        settings.models["extract"],
        DETECT_PROMPT.read_text(encoding="utf-8"),
        json.dumps(request, ensure_ascii=False),
        schema=DRIFT_SCHEMA,
    )
    return {
        "session": candidate.header.session,
        "started": candidate.header.started,
        "repo": candidate.header.repo_id,
        "agent": candidate.header.agent,
        "mtime": candidate.mtime,
        "content_hash": candidate.content_hash,
        "skill": candidate.skill,
        "skill_path": str(candidate.skill_path),
        "trigger": candidate.trigger,
        "drifted": bool(data["drifted"]),
        "kind": str(data["kind"]),
        "summary": str(data["summary"]).strip(),
        "evidence": str(data["evidence"]).strip(),
        "proposed_lines": [str(line).strip() for line in data["proposed_lines"] if str(line).strip()],
        "cost_usd": cost,
    }


def analyze_all(
    candidates: list[DriftCandidate], settings: Settings, st_drift: DriftState, report: Report
) -> int:
    checked = 0
    for result in common.run_parallel(
        candidates,
        lambda cand: analyze_one(cand, settings),
        lambda cand: f"{cand.header.session}:{cand.skill}",
        what="drift check",
        parallel=settings.parallel,
        report=report,
    ):
        st_drift.save_item(result)
        checked += 1
    return checked


def aggregate(st_drift: DriftState) -> list[SkillDriftSummary]:
    """Group positive drift findings by skill name, highest frequency first."""
    by_skill: dict[str, SkillDriftSummary] = {}
    for item in st_drift.items():
        if not item.get("drifted"):
            continue
        skill = str(item.get("skill") or "")
        if not skill:
            continue
        summary = by_skill.setdefault(
            skill, SkillDriftSummary(skill=skill, skill_path=str(item.get("skill_path") or ""))
        )
        kind = str(item.get("kind") or "")
        if kind == "skipped":
            summary.skipped += 1
        elif kind == "failed":
            summary.failed += 1
        else:
            summary.worked_around += 1
        repo = canonical_repo(str(item.get("repo") or ""))
        if repo:
            summary.repos.add(repo)
        summary.findings.append(
            {
                "session": item.get("session", ""),
                "started": str(item.get("started") or "")[:10],
                "kind": kind,
                "summary": item.get("summary", ""),
                "evidence": item.get("evidence", ""),
            }
        )
        for line in item.get("proposed_lines") or []:
            if line and line not in summary.proposed_lines:
                summary.proposed_lines.append(line)
    return sorted(by_skill.values(), key=lambda s: (-s.total, s.skill))


def render_report(
    summaries: list[SkillDriftSummary], report: Report, now: datetime.datetime | None = None
) -> str:
    stamp = now or datetime.datetime.now()
    lines = [
        f"# Skill drift report ({stamp:%Y-%m-%d %H:%M})",
        "",
        f"Pairs checked: {report.checked}. Cost: ${report.cost:.2f}.",
        "",
        "## Changes and problems",
        *(f"- {line}" for line in report.log or ["none"]),
        "",
        "## Skills with detected drift",
    ]
    if not summaries:
        lines.append("- none")
    for s in summaries:
        parts = []
        if s.skipped:
            parts.append(f"{s.skipped} skipped")
        if s.worked_around:
            parts.append(f"{s.worked_around} worked around")
        if s.failed:
            parts.append(f"{s.failed} failed")
        repos = ", ".join(sorted(Path(r).name for r in s.repos)) or "unknown"
        lines.append("")
        lines.append(f"### `{s.skill}` ({', '.join(parts)} across {repos})")
        if s.skill_path:
            lines.append(f"File: `{s.skill_path}`")
        for f in s.findings[:5]:
            date_tag = f"{f['started']} · " if f["started"] else ""
            lines.append(f"- {date_tag}**{f['kind']}**: {f['summary']}")
            if f["evidence"]:
                lines.append(f"  - `{f['evidence']}`")
        if s.proposed_lines:
            lines.append("- **Proposed edits to SKILL.md:**")
            for prop in s.proposed_lines[:6]:
                lines.append(f"  - `{prop}`")
    return "\n".join(lines) + "\n"


def run(
    archive_dir: Path,
    settings: Settings,
    since: float | None = None,
    until: float | None = None,
    write: bool = True,
    log_prefix: list[str] | None = None,
) -> str:
    """Detect skill drift over `archive_dir` and write `<state_dir>/drift.md`."""
    _ = write
    st_skills = State(settings.state_dir)
    st_drift = DriftState(settings.state_dir / "drift")
    report = Report(log=list(log_prefix or []))

    session_dirs = [str(r["directory"]) for r in st_skills.sessions() if isinstance(r.get("directory"), str)]
    proj_dirs = skills.existing_project_dirs(settings, session_dirs)
    installed_paths = skills.skill_paths(skills.all_skill_dirs(settings, project_dirs=proj_dirs))

    candidates = pending_candidates(archive_dir, st_skills, st_drift, installed_paths, since, until)
    report.checked = analyze_all(candidates, settings, st_drift, report)

    out = settings.state_dir / "drift.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_report(aggregate(st_drift), report), encoding="utf-8")
    return str(out)
