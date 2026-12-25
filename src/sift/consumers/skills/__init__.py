"""The skill-candidates consumer: reads archived transcripts and maintains skill-candidates.md."""

import datetime
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ... import llm, skills
from ...config import Settings
from ...state import Seen, State
from .. import common, unused_skills
from . import coverage, declined, divergence, extract, merge, review, writer

MATCH_PROMPT = Path(__file__).parents[2] / "prompts" / "match-workflows.md"
MATCH_BATCH = 120

MATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "matches": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "known_id": {"type": ["string", "null"]},
                    "new_name": {"type": "string"},
                    "skill": {"type": ["string", "null"]},
                },
                "required": ["index", "known_id", "new_name", "skill"],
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
    pending_count: int = 0
    limit_hit: bool = False


def warnings(report: Report) -> list[str]:
    """Return high-signal warnings when a run looks broken or stopped early.

    Does not warn on quiet days (zero pending transcripts) or zero extracted workflows.
    """
    found: list[str] = []
    if report.pending_count > 0 and report.sessions_read == 0:
        found.append(f"found {report.pending_count} pending transcripts, but 0 were read")
    if report.limit_hit:
        found.append("usage limit stopped this run early; remaining work will retry next run")
    problem_lines = [
        line
        for line in report.log
        if ("failed" in line.lower() or "stopped:" in line.lower())
        and not line.startswith("stopped: usage limit")
    ]
    if problem_lines:
        noun = "step" if len(problem_lines) == 1 else "steps"
        found.append(
            f"{len(problem_lines)} {noun} logged failures or stopped early — check Changes and problems"
        )
    return found


def pending(archive_dir: Path, st: State, since: float | None, until: float | None) -> list[Path]:
    """Archived `.md` transcripts that are new or changed since they were last extracted."""
    return common.pending_transcripts(archive_dir, st.load_session, since, until, st.save_session)


def extract_one(path: Path, settings: Settings) -> dict[str, Any]:
    result = extract.extract_archive(path, settings.models["extract"])
    result["mtime"] = path.stat().st_mtime
    result["content_hash"] = common.file_hash(path)
    return result


def extract_all(paths: list[Path], settings: Settings, st: State, report: Report) -> list[str]:
    """Extract each archived transcript and save its result at once, so a crash loses no finished work.

    Returns the ids of the sessions read.
    """
    read: list[str] = []
    for result in common.run_parallel(
        paths,
        lambda p: extract_one(p, settings),
        lambda p: p.name,
        what="extract",
        parallel=settings.parallel,
        report=report,
    ):
        st.save_session(result)
        read.append(result["session"])
    return read


def unmatched(st: State) -> list[dict[str, Any]]:
    """Saved sessions with a workflow not yet tagged with a known workflow id."""
    return [s for s in st.sessions() if any(not wf.get("known_id") for wf in s.get("workflows", []))]


def batches(records: list[dict[str, Any]], size: int, items: str = "workflows") -> list[list[dict[str, Any]]]:
    """Whole sessions grouped so each group holds about `size` of their `items`."""
    return common.batches(records, size, items)


def match_all(
    records: list[dict[str, Any]], st: State, installed_skills: list[dict[str, str]], settings: Settings
) -> float:
    """Tag every workflow in records with the id of a known workflow, adding new ones.

    Saves after each batch, so a failed call keeps the batches before it.
    """
    prompt = MATCH_PROMPT.read_text(encoding="utf-8")
    skill_names = {s["name"] for s in installed_skills}
    cost = 0.0
    for group in batches(records, MATCH_BATCH):
        items = [wf for record in group for wf in record["workflows"]]
        request = {
            "known": [{"id": k, "name": v["name"], "steps": v["steps"]} for k, v in st.workflows.items()],
            "skills": installed_skills,
            "new": [{"index": i, "name": wf["name"], "steps": wf["steps"]} for i, wf in enumerate(items)],
        }
        data, c = llm.run(settings.models["match"], prompt, json.dumps(request), schema=MATCH_SCHEMA)
        cost += c
        by_index = {m["index"]: m for m in data["matches"]}
        for i, wf in enumerate(items):
            match = by_index.get(i)
            skill = match["skill"] if match and match["skill"] in skill_names else None
            if match and match["known_id"] in st.workflows:
                wf["known_id"] = match["known_id"]
                known = st.workflows[match["known_id"]]
                if skill and not known.get("skill"):
                    known["skill"] = skill
            else:
                name = (match and match["new_name"]) or wf["name"]
                wf["known_id"] = st.add_workflow(name, wf["steps"], skill)
        st.save()
        for record in group:
            st.save_session(record)
    return cost


def project_dirs(settings: Settings, st: State | None = None) -> list[Path]:
    """Existing repo directories referenced by saved sessions."""
    state = st if st is not None else State(settings.state_dir)
    session_dirs = [str(r["directory"]) for r in state.sessions() if isinstance(r.get("directory"), str)]
    return skills.existing_project_dirs(settings, session_dirs)


def installed(settings: Settings) -> list[dict[str, str]]:
    return skills.installed(skills.all_skill_dirs(settings, project_dirs=project_dirs(settings)))


def meets_threshold(seen: Seen, settings: Settings) -> bool:
    """Whether `seen` crosses the single-repo or multi-repo candidate threshold."""
    n = len(seen.sessions)
    if n >= settings.min_sessions:
        return True
    return (
        settings.min_sessions_multi_repo is not None
        and len(seen.repos) >= settings.min_repos
        and n >= settings.min_sessions_multi_repo
    )


def due(st: State, settings: Settings) -> list[tuple[str, dict[str, Any], Seen, str]]:
    """Workflows whose skill candidate line is missing or out of date: (id, workflow, seen, section)."""
    found = []
    for wid, seen in sorted(st.counts(days=settings.workflow_days).items()):
        workflow = st.workflows.get(wid)
        n = len(seen.sessions)
        previous = st.written.get(wid, {})
        if not workflow or not meets_threshold(seen, settings) or previous.get("closed"):
            continue
        # A workflow a skill covers stays unwritten, unless the person dismissed that skill.
        if workflow.get("skill") and not previous.get("dismissed"):
            continue
        target = writer.section(seen)
        if previous.get("count") == n and previous.get("section") == target:
            continue
        found.append((wid, workflow, seen, target))
    return found


def label(st: State, key: str) -> str:
    """The name a written candidate's key stands for, for the log."""
    if divergence.is_key(key):
        return str(st.capabilities.get(key.removeprefix("cap:"), {}).get("name", key))
    return str(st.workflows.get(key, {}).get("name", key))


def covering_skill(st: State, key: str) -> str | None:
    """The installed skill that seems to cover a written candidate's key, if any."""
    if divergence.is_key(key):
        return st.capabilities.get(key.removeprefix("cap:"), {}).get("skill")
    return st.workflows.get(key, {}).get("skill")


def close_handled(st: State, settings: Settings, report: Report) -> None:
    """Close every written candidate the person ticked or deleted, so it is never written again.

    A missing file closes nothing: a line can only be deleted from a file that exists.
    """
    path = writer.candidates_path(settings)
    if not path.exists():
        return
    text = path.read_text(encoding="utf-8")
    for key, entry in st.written.items():
        if entry.get("closed"):
            continue
        name = label(st, key)
        status = writer.line_status(text, key)
        skill = None if entry.get("dismissed") else entry.get("suggested")
        if status == "open":
            line = next(line for line in text.splitlines() if writer.marker(key) in line)
            if skill and writer.suggestion(skill) not in line:
                entry["dismissed"] = True
                report.log.append(f"{name}: suggested skill `{skill}` dismissed")
            continue
        if status == "implemented" and skill:
            status = "covered"
            entry["note"] = f"covered by skill `{skill}`"
        entry["closed"] = status
        report.log.append(f"{name}: {status}, closed")
    st.save()


def suggest_covered(st: State, settings: Settings, report: Report) -> None:
    """Add, update, or drop the skill suggestion on each open candidate when coverage changes."""
    for key, entry in st.written.items():
        if entry.get("closed") or entry.get("dismissed"):
            continue
        skill = covering_skill(st, key)
        prev = entry.get("suggested")
        if skill == prev:
            continue
        if skill:
            status = writer.suggest(key, skill, settings)
            report.log.append(f"{label(st, key)}: {status}")
            if status.startswith("suggested"):
                entry["suggested"] = skill
        else:
            status = writer.unsuggest(key, settings)
            report.log.append(f"{label(st, key)}: {status}")
            if status.startswith(("removed", "unchanged")):
                entry.pop("suggested", None)
    st.save()


def remove_closed(st: State, settings: Settings, report: Report) -> None:
    """Remove every closed candidate's line from the file, keeping its note in written.json.

    The notes are saved before the file changes, so an interrupted write loses nothing
    and the next run removes the lines.
    """
    path = writer.candidates_path(settings)
    if not path.exists():
        return
    lines = path.read_text(encoding="utf-8").splitlines()
    found: set[str] = set()
    for key, entry in st.written.items():
        line = next((line for line in lines if writer.marker(key) in line), None)
        # A declined candidate's line is moved and later removed by `declined`.
        if not entry.get("closed") or entry["closed"] == "declined" or line is None:
            continue
        found.add(key)
        # A divergence's line ends with its methods, as last written, where a workflow's ends with its steps.
        last = entry["text"].rsplit(" · ", 1)[-1] if divergence.is_key(key) else "Steps:"
        entry.setdefault("note", writer.note(line, key, last))
    if found:
        st.save()
        report.log.append(writer.remove(found, settings))


def dismissed(st: State, key: str) -> bool:
    """Whether the person kept the candidate's line by dismissing a suggested skill: the review
    never overrides that."""
    return bool(st.written.get(key, {}).get("dismissed"))


def review_candidates(
    st: State, installed_skills: list[dict[str, str]], settings: Settings, report: Report
) -> None:
    """Review every workflow due to be written, every open workflow line not reviewed yet, and
    every divergence due to be written whose methods changed since its verdict."""
    keys = [wid for wid, *_ in due(st, settings)]
    # Open lines, and declines whose evidence grew since.
    keys += [
        k
        for k, e in st.written.items()
        if (not e.get("closed") or e.get("regrown")) and not divergence.is_key(k)
    ]
    keys = [k for k in keys if not dismissed(st, k)]
    uncovered = [d for d in divergence.find(st, settings.divergence_days) if not d.skill]
    # Each review runs on its own, so one that keeps failing does not hold back the other.
    for what, call in (
        ("candidate", lambda: review.review(st, keys, installed_skills, settings)),
        ("divergence", lambda: review.review_divergences(st, uncovered, installed_skills, settings)),
    ):
        try:
            lines, cost = call()
        except llm.UsageLimitError as error:
            report.log.append(f"stopped: usage limit reached ({error}); the next run continues")
            report.limit_hit = True
            return
        except Exception as error:  # noqa: BLE001 - verdicts are saved per batch, so the next run reviews the rest
            report.log.append(f"{what} review failed, will retry: {str(error)[:200]}")
            continue
        report.log += lines
        report.cost += cost


def write_candidates(st: State, settings: Settings, report: Report) -> None:
    for wid, workflow, seen, target in due(st, settings):
        # A workflow the review has not answered for waits, so no line is written unreviewed.
        if "review" not in workflow and not dismissed(st, wid):
            continue
        n = len(seen.sessions)
        try:
            status, cost = writer.write(wid, workflow, seen, settings)
        except Exception as error:  # noqa: BLE001 - left unrecorded in written.json, so the next run retries it
            status, cost = f"failed: {str(error)[:200]}", 0.0
        report.cost += cost
        report.log.append(f"{workflow['name']} (seen {n}): {status}")
        if status.startswith(("written", "unchanged")):
            st.written.setdefault(wid, {}).update(section=target, count=n)
            st.save()


def write_divergences(st: State, settings: Settings, report: Report) -> None:
    """Write each divergence's line, or rewrite it when its methods or repos changed."""
    for found in divergence.find(st, settings.divergence_days):
        key = divergence.key(found.cid)
        entry = st.written.get(key, {})
        verdict = review.current(st, found)
        # A divergence the review has not answered for its current methods waits.
        if verdict is None and not entry.get("dismissed"):
            continue
        text = divergence.text(found)
        if verdict and verdict["best"]:
            text += f" · sift's pick: {verdict['best']}. {verdict['why']}"
        if entry.get("closed") or entry.get("text") == text:
            continue
        # A capability a skill covers stays unwritten, unless the person dismissed that skill.
        if found.skill and not entry.get("dismissed"):
            continue
        n = len(found.methods)
        try:
            status, _ = writer.write_line(key, text, writer.DIVERGENT, settings)
        except Exception as error:  # noqa: BLE001 - left unrecorded in written.json, so the next run retries it
            status = f"failed: {str(error)[:200]}"
        report.log.append(f"{found.name} (solved {n} ways): {status}")
        if status.startswith(("written", "unchanged")):
            st.written.setdefault(key, {}).update(section=writer.DIVERGENT, text=text)
            st.save()


def digest(st: State, settings: Settings, report: Report, archive_dir: Path | None = None) -> Path:
    top = sorted(st.counts(days=settings.workflow_days).items(), key=lambda kv: -len(kv[1].sessions))[:15]
    unused: list[str] = []
    if archive_dir is not None:
        try:
            unused = unused_skills.scan(archive_dir, settings).unused
        except Exception:  # noqa: BLE001 - digest still writes even if a SKILL.md is unreadable
            unused = []
    warn_lines = warnings(report)
    lines = [
        f"# sift run {datetime.datetime.now():%Y-%m-%d %H:%M}",
        "",
        f"Sessions read: {report.sessions_read}. Cost reported by {settings.backend}: ${report.cost:.2f}.",
    ]
    if warn_lines:
        lines += ["", "## Warnings", *(f"- {w}" for w in warn_lines)]
    lines += [
        "",
        "## Changes and problems",
        *(f"- {line}" for line in report.log or ["none"]),
        "",
        "## Skill candidates not yet written",
        *(
            f"- {wf['name']} (seen {len(seen.sessions)}) -> {target}"
            for _, wf, seen, target in due(st, settings)
        ),
        "",
        "## Solved differently",
        *(
            f"- {found.name} (newest use {found.newest}): {divergence.methods_text(found)}"
            + (
                f", covered by skill `{found.skill}`"
                if found.skill and not dismissed(st, divergence.key(found.cid))
                else ""
            )
            for found in divergence.find(st, settings.divergence_days)
        ),
        "",
        f"## Unused skills (last {settings.unused_days} days)",
        *(f"- `{name}`" for name in unused),
        "",
        "## Most repeated workflows",
    ]
    for wid, seen in top:
        wf = st.workflows.get(wid, {})
        covered = f", covered by skill `{wf['skill']}`" if wf.get("skill") and not dismissed(st, wid) else ""
        lines.append(
            f"- {wf.get('name', wid)}: {len(seen.sessions)} sessions, {len(seen.repos)} repos{covered}"
        )
    path = settings.state_dir / "digest.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def run(
    archive_dir: Path,
    settings: Settings,
    since: float | None = None,
    until: float | None = None,
    write: bool = True,
    log_prefix: list[str] | None = None,
) -> str:
    """Run the skill-candidates consumer over `archive_dir` and return the digest path."""
    st = State(settings.state_dir)
    report = Report(log=list(log_prefix or []))

    paths = pending(archive_dir, st, since, until)
    report.pending_count = len(paths)
    read = extract_all(paths, settings, st, report)
    report.sessions_read = len(read)
    skills_now: list[dict[str, str]] | None = None
    try:
        skills_now = installed(settings)
    except Exception as error:  # noqa: BLE001 - an unreadable SKILL.md or settings file
        # Matching and the recheck both judge coverage against this list, so both wait for the next run.
        report.log.append(f"skill scan failed, will retry: {str(error)[:200]}")
    if skills_now is not None and not report.limit_hit:
        # Before matching, so matching and the recheck judge coverage against the same skills.
        try:
            lines, cost = coverage.recheck(st, skills_now, settings)
            report.log += lines
            report.cost += cost
        except llm.UsageLimitError as error:
            report.log.append(f"stopped: usage limit reached ({error}); the next run continues")
            report.limit_hit = True
        except Exception as error:  # noqa: BLE001 - nothing is saved until every call answers, so the next run retries
            report.log.append(f"coverage recheck failed, will retry: {str(error)[:200]}")
    to_match = [] if report.limit_hit or skills_now is None else unmatched(st)
    if to_match and skills_now is not None:
        try:
            report.cost += match_all(to_match, st, skills_now, settings)
        except llm.UsageLimitError as error:
            report.log.append(f"stopped: usage limit reached ({error}); the next run continues")
            report.limit_hit = True
        except Exception as error:  # noqa: BLE001 - unmatched sessions stay saved and are matched next run
            report.log.append(f"matching failed, will retry: {str(error)[:200]}")
    to_tag = [] if report.limit_hit or skills_now is None else divergence.untagged(st)
    if to_tag and skills_now is not None:
        try:
            report.cost += divergence.match_all(
                batches(to_tag, MATCH_BATCH, "hard_steps"), st, skills_now, settings
            )
        except llm.UsageLimitError as error:
            report.log.append(f"stopped: usage limit reached ({error}); the next run continues")
            report.limit_hit = True
        except Exception as error:  # noqa: BLE001 - untagged hard steps stay saved and are matched next run
            report.log.append(f"capability matching failed, will retry: {str(error)[:200]}")
    if not report.limit_hit and merge.due(st):
        try:
            lines, cost = merge.merge(st, settings)
            report.log += lines
            report.cost += cost
        except llm.UsageLimitError as error:
            report.log.append(f"stopped: usage limit reached ({error}); the next run continues")
            report.limit_hit = True
        except Exception as error:  # noqa: BLE001 - nothing is saved before the model answers, so the next run retries
            report.log.append(f"merging failed, will retry: {str(error)[:200]}")
    if write and settings.write and not report.limit_hit:
        close_handled(st, settings, report)
        # The review judges coverage against the installed skills, so a failed scan waits too.
        if skills_now is not None:
            report.log += declined.regrown(st, settings)
            review_candidates(st, skills_now, settings, report)
        # Before writing, so a decline the person ticked back is written this run.
        report.log += declined.show(st, settings)
        suggest_covered(st, settings, report)
        remove_closed(st, settings, report)
        write_candidates(st, settings, report)
        write_divergences(st, settings, report)
    return str(digest(st, settings, report, archive_dir))
