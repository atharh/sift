import datetime
import json
from dataclasses import replace
from pathlib import Path

from sift import skills
from sift.config import Settings
from sift.consumers import skills as skills_consumer
from sift.consumers.skills import writer
from sift.state import Seen, State


def _save_session(
    st: State,
    sid: str,
    wid: str,
    repo: str,
    started: str,
) -> None:
    st.save_session(
        {
            "session": sid,
            "directory": repo,
            "repo": repo,
            "started": started,
            "workflows": [{"name": "Deploy", "steps": ["build", "push"], "known_id": wid}],
            "hard_steps": [],
        }
    )


def test_sliding_window_and_multi_repo_thresholds(settings: Settings) -> None:
    st = State(settings.state_dir)
    wid = st.add_workflow("Deploy service", ["build", "push"], None)
    today = datetime.date(2026, 12, 11)

    # One old session (outside 30d window) + 3 recent sessions across 2 repos.
    _save_session(st, "old-1", wid, "github.com/o/a", "2026-09-01T10:00:00Z")
    _save_session(st, "r1", wid, "github.com/o/a", "2026-12-01T10:00:00Z")
    _save_session(st, "r2", wid, "github.com/o/a", "2026-12-05T10:00:00Z")
    _save_session(st, "r3", wid, "github.com/o/b", "2026-12-10T10:00:00Z")

    windowed = st.counts(days=30, today=today)
    assert windowed[wid].sessions == {"r1", "r2", "r3"}
    assert len(windowed[wid].repos) == 2

    all_time = st.counts(days=None, today=today)
    assert len(all_time[wid].sessions) == 4

    # Single-repo threshold = 5, multi-repo threshold = 3 across >= 2 repos.
    s = replace(settings, min_sessions=5, min_sessions_multi_repo=3, min_repos=2)
    assert skills_consumer.meets_threshold(Seen({"s1", "s2", "s3"}, {"repo-a", "repo-b"}), s) is True
    assert skills_consumer.meets_threshold(Seen({"s1", "s2", "s3"}, {"repo-a"}), s) is False
    assert skills_consumer.meets_threshold(Seen({"s1", "s2", "s3", "s4", "s5"}, {"repo-a"}), s) is True


def test_broken_run_warnings_in_digest(settings: Settings) -> None:
    st = State(settings.state_dir)

    # Quiet day (0 pending, 0 read) -> no Warnings section.
    quiet = skills_consumer.Report(pending_count=0, sessions_read=0)
    path = skills_consumer.digest(st, settings, quiet)
    assert "## Warnings" not in path.read_text(encoding="utf-8")

    # Broken day (pending > 0 but 0 read, usage limit hit, step failure).
    broken = skills_consumer.Report(
        pending_count=3,
        sessions_read=0,
        limit_hit=True,
        log=[
            "extract failed, will retry: s1.md: boom",
            "stopped: usage limit reached (quota); the next run continues",
        ],
    )
    path = skills_consumer.digest(st, settings, broken)
    text = path.read_text(encoding="utf-8")
    assert "## Warnings" in text
    assert "found 3 pending transcripts, but 0 were read" in text
    assert "usage limit stopped this run early" in text
    assert "1 step logged failures" in text


def test_project_level_enabled_plugins_are_discovered(tmp_path: Path) -> None:
    claude_home = tmp_path / ".claude"
    plugin_root = tmp_path / "plugins" / "repo-tool"
    skill_dir = plugin_root / "skills" / "deploy-helper"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: deploy-helper\ndescription: Deploy safely.\n---\n", encoding="utf-8"
    )
    (claude_home / "plugins").mkdir(parents=True)
    (claude_home / "plugins" / "installed_plugins.json").write_text(
        json.dumps(
            {
                "plugins": {
                    "repo-tool@market": [{"installPath": str(plugin_root), "lastUpdated": "2026-12-01"}]
                }
            }
        ),
        encoding="utf-8",
    )
    # Global settings does NOT enable repo-tool; only the project's .claude/settings.json does.
    (claude_home / "settings.json").write_text(json.dumps({"enabledPlugins": {}}), encoding="utf-8")
    project = tmp_path / "my-project"
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"repo-tool@market": True}}), encoding="utf-8"
    )

    assert skills.enabled_plugin_dirs(claude_home) == []
    dirs = skills.enabled_plugin_dirs(claude_home, project_dirs=[project])
    assert dirs == [plugin_root]
    found = skills.installed(dirs)
    assert [s["name"] for s in found] == ["deploy-helper"]


def test_stale_suggestion_is_replaced_or_dropped_and_dismissed_excluded_from_digest(
    settings: Settings,
) -> None:
    st = State(settings.state_dir)
    wid = st.add_workflow("Fetch mail", ["search", "save"], "old-mail")
    _save_session(st, "s1", wid, "github.com/o/a", "2026-12-10T10:00:00Z")
    _save_session(st, "s2", wid, "github.com/o/b", "2026-12-10T11:00:00Z")

    cand_file = writer.candidates_path(settings)
    cand_file.parent.mkdir(parents=True, exist_ok=True)
    cand_file.write_text(
        f"{writer.HEADER}## {writer.SEVERAL}\n\n{writer.intro(writer.SEVERAL)}\n\n"
        f"- [ ] 2026-12-10 · Fetch mail · Steps: search {writer.marker(wid)}"
        f" · {writer.suggestion('old-mail')}\n",
        encoding="utf-8",
    )

    st.written[wid] = {"section": writer.SEVERAL, "count": 2, "suggested": "old-mail"}
    st.save()

    # Recheck moves coverage from old-mail -> gmail: suggestion note is replaced.
    st.workflows[wid]["skill"] = "gmail"
    report = skills_consumer.Report()
    skills_consumer.suggest_covered(st, settings, report)
    text = cand_file.read_text(encoding="utf-8")
    assert writer.suggestion("gmail") in text
    assert writer.suggestion("old-mail") not in text
    assert st.written[wid]["suggested"] == "gmail"

    # Recheck drops coverage to None: suggestion note is removed cleanly.
    st.workflows[wid]["skill"] = None
    skills_consumer.suggest_covered(st, settings, report)
    text = cand_file.read_text(encoding="utf-8")
    assert "sift thinks skill" not in text
    assert "suggested" not in st.written[wid]

    # Dismissed workflow AND dismissed divergence are NOT called "covered by skill" in digest.md.
    st.workflows[wid]["skill"] = "gmail"
    st.written[wid]["dismissed"] = True
    cid = st.add_capability("Save email attachment")
    m1 = st.add_method(cid, "Gmail API")
    m2 = st.add_method(cid, "Browser export")
    st.capabilities[cid]["skill"] = "gmail"
    st.written[f"cap:{cid}"] = {"section": writer.DIVERGENT, "dismissed": True}
    st.save_session(
        {
            "session": "d1",
            "directory": "github.com/o/a",
            "repo": "github.com/o/a",
            "started": "2026-12-10T10:00:00Z",
            "workflows": [],
            "hard_steps": [
                {
                    "capability": "Save email attachment",
                    "method": "Gmail API",
                    "capability_id": cid,
                    "method_id": m1,
                }
            ],
        }
    )
    st.save_session(
        {
            "session": "d2",
            "directory": "github.com/o/b",
            "repo": "github.com/o/b",
            "started": "2026-12-10T11:00:00Z",
            "workflows": [],
            "hard_steps": [
                {
                    "capability": "Save email attachment",
                    "method": "Browser export",
                    "capability_id": cid,
                    "method_id": m2,
                }
            ],
        }
    )
    st.save()
    digest_text = skills_consumer.digest(st, settings, report).read_text(encoding="utf-8")
    assert "Save email attachment" in digest_text
    assert "covered by skill `gmail`" not in digest_text
