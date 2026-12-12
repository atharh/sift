from pathlib import Path

import pytest

from sift import cli, run

from conftest import user, write_transcript


def test_compact_command_prints_the_compact_form(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write_transcript(tmp_path / "s.jsonl", [user("hello")])
    cli.main(["compact", str(path)])
    assert capsys.readouterr().out.splitlines()[1] == "U: hello"


def test_run_command_passes_its_options(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, object] = {}

    def fake_run(since, until, write, do_archive=True, consumers=None):
        seen.update(since=since, until=until, write=write, do_archive=do_archive, consumers=consumers)
        return "/state/digest.md"

    monkeypatch.setattr(run, "run", fake_run)
    cli.main(["run", "--since", "2026-09-01", "--no-write", "--no-archive", "--consumer", "skills"])
    assert seen == {
        "since": run.day("2026-09-01"),
        "until": None,
        "write": False,
        "do_archive": False,
        "consumers": ["skills"],
    }
    assert capsys.readouterr().out.strip() == "/state/digest.md"


def test_a_command_is_required() -> None:
    with pytest.raises(SystemExit):
        cli.main([])
