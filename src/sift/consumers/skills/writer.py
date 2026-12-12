"""Write skill candidate lines into `<state_dir>/skill-candidates.md`.

sift owns that file, so it edits the file itself: one line per candidate,
found again by the hidden marker of its key, under a named section. A workflow's
line sits under a `## <repo>` section for the one repo it was seen in, or under
the section for workflows seen in several repos.
The person ticks a line once the candidate is a skill, or deletes it to reject
it; either closes it for good. The next run removes a ticked line and keeps
what the person added to it in written.json. When an installed skill seems to
cover an open line, sift says so on the line and leaves the tick to the person.
"""

import datetime
import re
from pathlib import Path
from typing import Any

from ...config import Settings
from ...state import Seen

HEADER = (
    "# Skill candidates\n\n"
    "Workflows sift counted across coding-agent sessions. Each one could become a skill or command.\n"
    "sift rewrites a line when its count changes, and reads your ticks and deletions at its next run.\n"
    "The backlog holds only work you chose.\n\n"
    "When a line ends with a note naming a skill sift thinks already does that job, tick the line to agree; "
    "sift then closes it as done by that skill. "
    "To disagree, delete only that note; "
    "the line stays open and sift never suggests that skill for it again.\n\n"
)
TICKED = re.compile(r"\s*- \[[xX]\]")
SEVERAL = "Seen in several repos"
DIVERGENT = "Solved differently"
DECLINED = "Declined by review"
DONE_OR_REJECTED = (
    "When you have built a skill for one, tick its line (`- [x]`) and add the skill's name after the marker; "
    "sift records it as done and removes the line at its next run. "
    "To reject one, delete its line. sift never proposes either again."
)
INTROS = {
    SEVERAL: "Workflows seen in two or more repos. A skill for one of these belongs in your global "
    "skills directory (e.g. `~/.claude/skills/`). " + DONE_OR_REJECTED,
    DIVERGENT: "Tasks that sessions in different repos did by different methods. Each line names the methods "
    "and their repos, then sift's pick of method and why. Build one skill around the method you want, "
    "or add it to the skill that already does the task. " + DONE_OR_REJECTED,
    DECLINED: "Candidates sift's own review judged not worth a skill, each with its reason. "
    "Here a tick means the opposite of done: tick a line to bring the candidate back as an open line, "
    "and sift never declines it again. Leave or delete a line to let the decline stand; "
    "sift removes it after `declined_days` (14 by default).",
}
REPO_INTRO = (
    "Workflows seen in this repo only. A skill for one of these belongs in this repo's `.claude/skills/`. "
    + DONE_OR_REJECTED
)


def intro(name: str) -> str:
    """The text sift writes under section name's heading, saying what the section holds and what a tick or a
    deletion there does."""
    return INTROS.get(name, REPO_INTRO)


def marker(key: str) -> str:
    return f"<!-- sift:{key} -->"


def workflow_text(workflow: dict[str, Any], seen: Seen) -> str:
    repos = sorted(Path(r).name for r in seen.repos)
    n = len(seen.sessions)
    noun = "repo" if len(repos) == 1 else "repos"
    return (
        f"{workflow['name']} · seen {n} times across {len(repos)} {noun} ({', '.join(repos)}) · "
        f"Steps: {'; '.join(workflow['steps'])}"
    )


def item_text(wid: str, workflow: dict[str, Any], seen: Seen) -> str:
    return f"{workflow_text(workflow, seen)} {marker(wid)}"


def section(seen: Seen) -> str:
    """The section the workflow's line belongs in: its one repo's name, else SEVERAL."""
    if len(seen.repos) == 1:
        return Path(next(iter(seen.repos))).name
    return SEVERAL


def line_status(text: str, key: str) -> str:
    """ "open", "implemented" if its line is ticked, or "rejected" if its line is gone."""
    for line in text.splitlines():
        if marker(key) in line:
            return "implemented" if TICKED.match(line) else "open"
    return "rejected"


def section_of(text: str, key: str) -> str | None:
    """The name of the section holding key's line, "" for the lines before any section, or
    None when the line is gone."""
    head, sections = parse(text)
    for title, lines in [("", head), *sections.items()]:
        if any(marker(key) in line for line in lines):
            return title
    return None


def parse(text: str) -> tuple[list[str], dict[str, list[str]]]:
    """The lines before the first `## ` heading, and each section's list lines and blank lines
    by its name."""
    head: list[str] = []
    sections: dict[str, list[str]] = {}
    current = head
    for line in text.splitlines():
        if line.startswith("## "):
            current = sections.setdefault(line[3:].strip(), [])
        # A section holds only list lines; any other prose there is an intro, maybe an older
        # one, and render writes the current intro back.
        elif current is head or not line.strip() or line.lstrip().startswith("- "):
            current.append(line)
    return head, sections


def render(head: list[str], sections: dict[str, list[str]]) -> str:
    """The file: HEADER, then any candidate lines left in head, then SEVERAL, DIVERGENT, the repo
    sections in name order and DECLINED last, each under its intro, with empty sections dropped.

    HEADER replaces the rest of head, so a file written by an older sift gets the current text.
    """
    out = HEADER.rstrip("\n") + "\n"
    leftover = "\n".join(line for line in head if "<!-- sift:" in line)
    if leftover:
        out += f"\n{leftover}\n"
    for name in sorted(sections, key=lambda n: (n == DECLINED, n != SEVERAL, n != DIVERGENT, n.lower())):
        body = "\n".join(sections[name]).strip("\n")
        if body:
            out += f"\n## {name}\n\n{intro(name)}\n\n{body}\n"
    return out


def with_item(text: str, key: str, line: str, name: str) -> str:
    """text with key's line set to line under section name, moved there from any other section."""
    head, sections = parse(text)
    for title, lines in [("", head), *sections.items()]:
        for i, old in enumerate(lines):
            if marker(key) in old:
                if title == name:
                    lines[i] = line
                    return render(head, sections)
                del lines[i]
                break
    body = sections.setdefault(name, [])
    while body and not body[-1].strip():
        body.pop()
    body.append(line)
    return render(head, sections)


def candidates_path(settings: Settings) -> Path:
    """Path to the skill candidates file in `state_dir`."""
    return settings.state_dir / settings.candidates_file


def write(wid: str, workflow: dict[str, Any], seen: Seen, settings: Settings) -> tuple[str, float]:
    """Add or update the workflow's line."""
    return write_line(wid, workflow_text(workflow, seen), section(seen), settings)


def write_line(key: str, text: str, name: str, settings: Settings) -> tuple[str, float]:
    """Add or update key's line, text then its marker, under section name.

    Returns (status, cost); no model is called, so cost is 0.
    """
    path = candidates_path(settings)
    old = path.read_text(encoding="utf-8") if path.exists() else HEADER
    line = f"- [ ] {datetime.date.today().isoformat()} · {text} {marker(key)}"
    new = with_item(old, key, line, name)
    if path.exists() and new == old:
        return f"unchanged: {path} already had it", 0.0
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new, encoding="utf-8")
    return f"written to {path}", 0.0


def note(line: str, key: str, last: str = "Steps:") -> str:
    """What the person added to a ticked line: the text after the marker, else the
    segment after the one starting with last, which sift always writes last before
    the marker (Steps, for a workflow), else the whole line, so an annotation written
    inside that segment is not lost."""
    before, _, after = line.partition(marker(key))
    after = after.strip().removeprefix("·").strip()
    if after:
        return after
    segment = before.rsplit(" · ", 1)[-1].strip()
    return before.strip() if segment.startswith(last) else segment


SUGGESTION_NOTE = re.compile(r"\s*·\s*sift thinks skill `[^`]+` covers this")


def suggestion(skill: str) -> str:
    return f"sift thinks skill `{skill}` covers this"


def suggest(key: str, skill: str, settings: Settings) -> str:
    """Append (or update) on key's open line that skill seems to cover it, for the person to confirm."""
    path = candidates_path(settings)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if line_status(text, key) != "open":
        return f"unchanged: {path} has no open line for it"
    if any(marker(key) in line and suggestion(skill) in line for line in text.splitlines()):
        return f"suggested skill `{skill}` in {path}"
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if marker(key) in line:
            cleaned = SUGGESTION_NOTE.sub("", line)
            lines[i] = f"{cleaned} · {suggestion(skill)}"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return f"suggested skill `{skill}` in {path}"


def unsuggest(key: str, settings: Settings) -> str:
    """Remove any stale `sift thinks skill ... covers this` note from key's open line."""
    path = candidates_path(settings)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if line_status(text, key) != "open":
        return f"unchanged: {path} has no open line for it"
    lines = text.splitlines()
    changed = False
    for i, line in enumerate(lines):
        if marker(key) in line:
            cleaned = SUGGESTION_NOTE.sub("", line)
            if cleaned != line:
                lines[i] = cleaned
                changed = True
    if not changed:
        return f"unchanged: {path} had no suggestion on it"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return f"removed stale skill suggestion in {path}"


def remove(keys: set[str], settings: Settings) -> str:
    """Delete the lines of the closed candidates keys."""
    path = candidates_path(settings)
    head, sections = parse(path.read_text(encoding="utf-8"))
    for lines in [head, *sections.values()]:
        lines[:] = [line for line in lines if not any(marker(key) in line for key in keys)]
    path.write_text(render(head, sections), encoding="utf-8")
    noun = "candidate" if len(keys) == 1 else "candidates"
    return f"removed {len(keys)} closed {noun} from {path}"
