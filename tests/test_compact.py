from pathlib import Path

from sift import compact

from conftest import HEAD, assistant, user, write_transcript


def test_keeps_messages_tool_calls_and_errors(tmp_path: Path) -> None:
    path = write_transcript(
        tmp_path / "abc.jsonl",
        [
            {"type": "attachment", "attachment": {"big": "x" * 1000}},
            user("land it<system-reminder>ignore me</system-reminder>"),
            assistant(
                [
                    {"type": "thinking", "thinking": "private"},
                    {"type": "text", "text": "Landing now."},
                    {
                        "type": "tool_use",
                        "name": "Bash",
                        "input": {"command": "git land b", "description": "d"},
                    },
                    {"type": "tool_use", "name": "TaskStop", "input": {"id": "7"}},
                ]
            ),
            user([{"type": "tool_result", "content": "ok output", "is_error": False}]),
            user(
                [
                    {
                        "type": "tool_result",
                        "content": [{"type": "text", "text": "fatal: lock"}],
                        "is_error": True,
                    }
                ]
            ),
            user("meta", isMeta=True),
        ],
    )
    path.write_text(path.read_text() + "not json\n")
    assert compact.compact_file(path).splitlines() == [
        "# session abc in /repo at 2026-09-27T10:00:00Z",
        "U: land it",
        "A: Landing now.",
        "T: Bash: git land b",
        'T: TaskStop: {"id": "7"}',
        "E: fatal: lock",
    ]


def test_session_id_is_the_file_name(tmp_path: Path) -> None:
    path = write_transcript(tmp_path / "file-id.jsonl", [user("hi")])
    assert compact.session_info(path)["session"] == "file-id"


def test_session_info_without_a_directory(tmp_path: Path) -> None:
    path = write_transcript(tmp_path / "x.jsonl", [{"type": "user", "message": {"content": "hi"}}])
    assert compact.session_info(path) == {"session": "x", "directory": "", "started": ""}
    assert compact.compact_file(path).splitlines()[0] == "# session x in ? at ?"


def test_clips_long_tool_input_and_user_text(tmp_path: Path) -> None:
    path = write_transcript(
        tmp_path / "s.jsonl",
        [
            user("y" * 5000),
            assistant([{"type": "tool_use", "name": "Bash", "input": {"command": "x" * 500}}]),
        ],
    )
    _, user_line, tool_line = compact.compact_file(path).splitlines()
    assert len(user_line) == len("U: ") + compact.USER_TEXT_CHARS
    assert len(tool_line) == len("T: Bash: ") + compact.TOOL_INPUT_CHARS
    assert tool_line.endswith("…")


def test_session_with_nothing_to_keep_prints_nothing(tmp_path: Path) -> None:
    path = write_transcript(tmp_path / "s.jsonl", [{"type": "attachment", **HEAD}])
    assert compact.compact_file(path) == ""


def test_reminder_only_message_is_dropped(tmp_path: Path) -> None:
    path = write_transcript(tmp_path / "s.jsonl", [user("<system-reminder>x</system-reminder>")])
    assert compact.compact_file(path) == ""


def test_entrypoint(tmp_path: Path) -> None:
    person = write_transcript(tmp_path / "p.jsonl", [user("hi")])
    program = write_transcript(tmp_path / "q.jsonl", [{**user("review this"), "entrypoint": "sdk-py"}])
    unknown = write_transcript(tmp_path / "r.jsonl", [{"type": "user", "message": {"content": "x"}}])
    assert compact.entrypoint(person) == "cli"
    assert compact.entrypoint(program) == "sdk-py"
    assert compact.entrypoint(unknown) == ""
