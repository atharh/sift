import json
import os
from pathlib import Path

from sift import skills


def skill(root: Path, folder: str, body: str) -> Path:
    path = root / folder / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(body)
    return path


def test_reads_plain_folded_and_quoted_frontmatter(tmp_path: Path) -> None:
    skill(tmp_path, "a", "---\nname: alpha\ndescription: Does alpha things.\n---\nbody")
    skill(tmp_path, "b", "---\nname: beta\ndescription: >\n  Folded over\n  two lines.\nlicense: MIT\n---\n")
    skill(tmp_path, "c", "---\nname: 'gamma'\ndescription: \"Quoted.\"\n---\n")
    skill(tmp_path, "d", "no frontmatter")
    skill(tmp_path, "e", "---\r\nname: epsilon\r\ndescription: >-\r\n  Chomped folded\r\n  line.\r\n---\r\n")
    skill(tmp_path, "f", "---\nname: zeta\ndescription: |-\n  Chomped literal.\n---\n")
    assert skills.installed([tmp_path]) == [
        {"name": "alpha", "description": "Does alpha things."},
        {"name": "beta", "description": "Folded over two lines."},
        {"name": "epsilon", "description": "Chomped folded line."},
        {"name": "gamma", "description": "Quoted."},
        {"name": "zeta", "description": "Chomped literal."},
    ]


def test_newest_copy_of_a_skill_wins(tmp_path: Path) -> None:
    old = skill(tmp_path, "v1", "---\nname: alpha\ndescription: old\n---\n")
    skill(tmp_path, "v2", "---\nname: alpha\ndescription: new\n---\n")
    os.utime(old, (1, 1))
    assert skills.installed([tmp_path]) == [{"name": "alpha", "description": "new"}]


def test_clips_descriptions_and_skips_missing_directories(tmp_path: Path) -> None:
    skill(tmp_path, "a", f"---\nname: alpha\ndescription: {'x' * 600}\n---\n")
    [found] = skills.installed([tmp_path / "missing", tmp_path])
    assert len(found["description"]) == skills.DESCRIPTION_CHARS


def test_enabled_plugin_dirs_skip_disabled_and_old_versions(tmp_path: Path) -> None:
    (tmp_path / "plugins").mkdir()
    (tmp_path / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"on@m": True, "off@m": False, "gone@m": True}})
    )
    (tmp_path / "plugins" / "installed_plugins.json").write_text(
        json.dumps(
            {
                "plugins": {
                    "on@m": [
                        {"installPath": "/cache/on/1", "lastUpdated": "2026-01-01"},
                        {"installPath": "/cache/on/2", "lastUpdated": "2026-09-01"},
                    ],
                    "off@m": [{"installPath": "/cache/off/1", "lastUpdated": "2026-09-01"}],
                }
            }
        )
    )
    assert skills.enabled_plugin_dirs(tmp_path) == [Path("/cache/on/2")]


def test_enabled_plugin_dirs_without_settings(tmp_path: Path) -> None:
    assert skills.enabled_plugin_dirs(tmp_path) == []


def test_follows_symlinked_skills_and_skips_hidden_folders(tmp_path: Path) -> None:
    root, elsewhere = tmp_path / "skills", tmp_path / "elsewhere"
    skill(elsewhere, "linked", "---\nname: linked\ndescription: d\n---\n")
    skill(root, ".trash/123/deleted", "---\nname: deleted\ndescription: d\n---\n")
    (root / "linked").symlink_to(elsewhere / "linked")
    # A link back up the tree must not loop forever.
    (root / "loop").symlink_to(root)
    assert [s["name"] for s in skills.installed([root])] == ["linked"]


def test_directory_marketplace_plugins_load_from_their_checkout(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    (checkout / ".claude-plugin").mkdir(parents=True)
    (checkout / "plugins" / "sub").mkdir(parents=True)
    plugins = [
        {"name": "local", "source": "./"},
        {"name": "sub", "source": "./plugins/sub"},
        {"name": "moved", "source": "./gone"},
    ]
    (checkout / ".claude-plugin" / "marketplace.json").write_text(json.dumps({"plugins": plugins}))
    (tmp_path / "plugins").mkdir()
    (tmp_path / "settings.json").write_text(
        json.dumps(
            {"enabledPlugins": {"local@mine": True, "sub@mine": True, "moved@mine": True, "remote@gh": True}}
        )
    )
    (tmp_path / "plugins" / "known_marketplaces.json").write_text(
        json.dumps(
            {
                "mine": {
                    "source": {"source": "directory", "path": str(checkout)},
                    "installLocation": str(checkout),
                },
                "gh": {"source": {"source": "github"}, "installLocation": "/marketplaces/gh"},
            }
        )
    )
    (tmp_path / "plugins" / "installed_plugins.json").write_text(
        json.dumps(
            {
                "plugins": {
                    name: [{"installPath": f"/cache/{name}", "lastUpdated": "2026-09-01"}]
                    for name in ("local@mine", "sub@mine", "moved@mine", "remote@gh")
                }
            }
        )
    )
    assert skills.enabled_plugin_dirs(tmp_path) == [
        checkout,
        checkout / "plugins" / "sub",
        # A source folder that is gone falls back to the cache copy.
        Path("/cache/moved@mine"),
        Path("/cache/remote@gh"),
    ]
    assert [name for name, _ in skills.enabled_plugins(tmp_path)] == ["local", "sub", "moved", "remote"]
