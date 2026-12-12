"""Keep the review's declines open to correction.

The review can be wrong, so each candidate it declines shows under `## Declined by review` for
`declined_days`, with its reason. Ticking that line brings the candidate back for good: it is
never reviewed again and is written as an ordinary candidate. Once the days pass, sift removes
the line, and the decline stands; deleting the line ends it for good. A decline that was not
deleted is reviewed again once its evidence has grown: a workflow seen in twice the sessions it
had when declined, or a divergence with a method added since its verdict.
"""

import datetime
import re
from typing import Any

from ...config import Settings
from ...state import State
from . import divergence, writer

REOPENED = "reopened by you"
MARKER = re.compile(r"<!-- sift:(.+?) -->")


def regrown(st: State, settings: Settings) -> list[str]:
    """Mark each decline whose evidence has grown, so this run's review judges it again. Its
    entry stays until the review answers, so its line is still tracked if the review fails."""
    counts = st.counts(days=settings.workflow_days)
    found = {d.cid: d for d in divergence.find(st, settings.divergence_days)}
    log = []
    for key, entry in st.written.items():
        if entry.get("closed") != "declined" or entry.get("regrown") or entry.get("settled") == "deleted":
            continue
        if divergence.is_key(key):
            d = found.get(key.removeprefix("cap:"))
            judged = st.capabilities.get(key.removeprefix("cap:"), {}).get("review", {}).get("methods")
            if d is None or judged is None or not set(d.methods) - set(judged):
                continue
            log.append(f"{d.name}: a method was added since its decline, reviewed again")
        else:
            at = entry.get("declined_at", 0)
            seen = counts.get(key)
            n = len(seen.sessions) if seen else 0
            if key not in st.workflows or not at or n < 2 * at:
                continue
            st.workflows[key].pop("review", None)
            log.append(f"{st.workflows[key]['name']}: seen {n} times, {at} when declined, reviewed again")
        entry["regrown"] = True
    st.save()
    return log


def reopen(st: State, key: str) -> None:
    """Bring a declined candidate back for good, as the person asked by ticking its line."""
    if divergence.is_key(key):
        cap = st.capabilities.get(key.removeprefix("cap:"))
        if cap is not None:
            cap["review"] = {"keep": True, "reason": REOPENED, "best": "", "why": "", "by_person": True}
    elif key in st.workflows:
        st.workflows[key]["review"] = {"keep": True, "reason": REOPENED}
    # No entry, so the candidate is written again in its own section once it is due.
    del st.written[key]


def describe(
    st: State, key: str, entry: dict[str, Any], found: dict[str, divergence.Divergence]
) -> tuple[str, str]:
    """The declined candidate's name, and its line: the name, the review's reason, then what
    was judged."""
    reason = entry.get("reason", "")
    if divergence.is_key(key):
        cid = key.removeprefix("cap:")
        name = st.capabilities.get(cid, {}).get("name", cid)
        tail = f" · {divergence.methods_text(found[cid])}" if cid in found else ""
        return name, f"{name} · declined: {reason}{tail}"
    workflow = st.workflows.get(key, {})
    name = workflow.get("name", key)
    return name, f"{name} · declined: {reason} · Steps: {'; '.join(workflow.get('steps', []))}"


def settle(entry: dict[str, Any], how: str) -> None:
    entry["settled"] = how
    entry.setdefault("note", f"declined by review: {entry.get('reason', '')}")


def show(st: State, settings: Settings, today: datetime.date | None = None) -> list[str]:
    """Show each recent decline under DECLINED, reopen the ones the person ticked there, and
    remove the lines whose days are up or that no decline tracks any more."""
    path = writer.candidates_path(settings)
    file = path.read_text(encoding="utf-8") if path.exists() else ""
    today = today or datetime.date.today()
    found = {d.cid: d for d in divergence.find(st, settings.divergence_days)}
    lines = {key: line for line in file.splitlines() for key in MARKER.findall(line)}
    log = []
    gone: set[str] = set()
    for key, entry in list(st.written.items()):
        if entry.get("closed") != "declined" or entry.get("settled"):
            continue
        start = datetime.date.fromisoformat(entry.setdefault("declined_on", today.isoformat()))
        over = today >= start + datetime.timedelta(days=settings.declined_days)
        where = writer.section_of(file, key)
        ticked = writer.line_status(file, key) == "implemented"
        name, line = describe(st, key, entry, found)
        if where == writer.DECLINED and ticked:
            reopen(st, key)
            log.append(f"{name}: reopened by you")
            continue
        if where is not None and where != writer.DECLINED:
            if ticked:
                # The person marked it done before its decline could move the line: done wins.
                entry["closed"] = "implemented"
                log.append(f"{name}: ticked before its decline was shown, closed as implemented")
                continue
            # What the person added after the marker is kept, as for any removed line.
            added = lines[key].partition(writer.marker(key))[2].strip().removeprefix("·").strip()
            if added:
                entry["note"] = added
        if over:
            # Settled once the line is gone, so a refused removal is retried next run.
            if where is None:
                settle(entry, "expired")
            else:
                gone.add(key)
            continue
        if where is None and entry.get("shown"):
            settle(entry, "deleted")
            continue
        if where == writer.DECLINED and entry.get("shown") == line:
            continue
        status, _ = writer.write_line(key, line, writer.DECLINED, settings)
        if status.startswith(("written", "unchanged")):
            entry["shown"] = line
        else:
            log.append(f"{name}: {status}")
    # A line under DECLINED whose candidate was reopened or kept on review is no longer a decline.
    _head, sections = writer.parse(file)
    for line in sections.get(writer.DECLINED, []):
        gone.update(k for k in MARKER.findall(line) if st.written.get(k, {}).get("closed") != "declined")
    st.save()
    if gone:
        log.append(writer.remove(gone, settings))
    return log
