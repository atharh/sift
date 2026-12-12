"""Archive consumer: list installed skills with zero uses in recent transcripts (no LLM calls)."""

import datetime
import re
from dataclasses import dataclass
from pathlib import Path

from .. import skills, transcript
from ..config import Settings

FILENAME_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})_")
skills_used_in_body = skills.used_in_body


@dataclass(frozen=True)
class UnusedReport:
    days: int
    sessions_scanned: int
    unused: list[str]
    used: dict[str, int]


def _session_date(path: Path, started: str) -> datetime.date:
    if len(started) >= 10:
        try:
            return datetime.date.fromisoformat(started[:10])
        except ValueError:
            pass
    match = FILENAME_DATE.match(path.name)
    if match:
        try:
            return datetime.date.fromisoformat(match.group(1))
        except ValueError:
            pass
    return datetime.date.fromtimestamp(path.stat().st_mtime)


def installed_names(settings: Settings, project_dirs: list[Path] | None = None) -> list[str]:
    return [
        s["name"] for s in skills.installed(skills.all_skill_dirs(settings, project_dirs=project_dirs or ()))
    ]


def scan(
    archive_dir: Path,
    settings: Settings,
    *,
    days: int | None = None,
    today: datetime.date | None = None,
) -> UnusedReport:
    """Scan archived transcripts within `days` and count sessions using each skill."""
    window = settings.unused_days if days is None else days
    cutoff = (today or datetime.date.today()) - datetime.timedelta(days=window)
    counts: dict[str, int] = {}
    scanned = 0
    proj_dirs: list[Path] = []
    seen_dirs: set[Path] = set()

    if archive_dir.exists():
        for path in sorted(archive_dir.glob("*.md")):
            try:
                header, body = transcript.parse(path.read_text(encoding="utf-8"), path)
            except (OSError, transcript.FrontmatterError):
                continue
            if _session_date(path, header.started) < cutoff:
                continue
            scanned += 1
            if header.directory:
                d = Path(header.directory)
                if d not in seen_dirs and d.is_dir():
                    seen_dirs.add(d)
                    proj_dirs.append(d)
            for name in skills_used_in_body(body):
                counts[name] = counts.get(name, 0) + 1

    installed = installed_names(settings, project_dirs=proj_dirs)
    used = {name: counts[name] for name in installed if name in counts}
    unused = [name for name in installed if name not in counts]
    return UnusedReport(days=window, sessions_scanned=scanned, unused=unused, used=used)


def render_report(report: UnusedReport, now: datetime.datetime | None = None) -> str:
    stamp = now or datetime.datetime.now()
    lines = [
        f"# Unused skills ({stamp:%Y-%m-%d %H:%M})",
        "",
        f"Window: last {report.days} days. Sessions scanned: {report.sessions_scanned}.",
        "",
        "## Installed skills with no recorded use",
        *(f"- `{name}`" for name in report.unused or []),
    ]
    if not report.unused:
        lines.append("- none")
    lines += [
        "",
        "## Used skills",
        *(
            f"- `{name}`: {count} {'session' if count == 1 else 'sessions'}"
            for name, count in sorted(report.used.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
    ]
    if not report.used:
        lines.append("- none")
    return "\n".join(lines) + "\n"


def run(
    archive_dir: Path,
    settings: Settings,
    since: float | None = None,
    until: float | None = None,
    write: bool = True,
    log_prefix: list[str] | None = None,
) -> str:
    """Scan recent archived transcripts and write `<state_dir>/unused-skills.md`."""
    _ = (since, until, write, log_prefix)
    report = scan(archive_dir, settings)
    out = settings.state_dir / "unused-skills.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_report(report), encoding="utf-8")
    return str(out)
