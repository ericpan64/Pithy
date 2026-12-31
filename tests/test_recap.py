"""
Unit tests for pithy_cli.recap and pithy_cli.transcripts modules.

Run with: pytest tests/test_recap.py -v
"""

import json
import subprocess
import time as time_module
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from pithy_cli import recap
from pithy_cli.cli import app
from pithy_cli.recap import (
    build_context,
    group_by_project,
    is_excluded,
    parse_date,
    project_root,
)
from pithy_cli.transcripts import Message, Session, _strip_tagged, read_sessions

runner = CliRunner()

DAY = date(2026, 3, 4)
START = datetime.combine(DAY, time.min).astimezone()
END = START + timedelta(days=1)
# Assembled from pieces so secret scanners don't flag this file
FAKE_TOKEN = "ghp_" + "f4ke" * 9


def _at(hour: float) -> str:
    return (START + timedelta(hours=hour)).isoformat()


def _write(path: Path, records: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


@pytest.fixture(autouse=True)
def homes(tmp_path, monkeypatch) -> Path:
    """Never read the user's real sessions."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.delenv("PITHY_RECAP_EXCLUDE", raising=False)
    return tmp_path


@pytest.fixture
def client():
    fake = Mock()
    fake.complete.return_value = "Worked on things.\n"
    with patch("pithy_cli.recap.resolve_client", return_value=fake) as resolve:
        fake.resolve = resolve
        yield fake


def _claude(homes: Path, records: list, name: str = "p/s.jsonl") -> None:
    _write(homes / "claude" / "projects" / name, records)


def _codex(homes: Path, records: list, name: str = "2026/03/04/r.jsonl") -> None:
    _write(homes / "codex" / "sessions" / name, records)


def _user(text, hour=9.0, cwd="/w/app", **extra):
    message = {"role": "user", "content": text}
    return {
        "type": "user",
        "timestamp": _at(hour),
        "cwd": cwd,
        "message": message,
        **extra,
    }


def _agent(text, hour=9.5, model="m", **extra):
    content = [{"type": "text", "text": text}]
    return {
        "type": "assistant",
        "timestamp": _at(hour),
        "cwd": "/w/app",
        "message": {"role": "assistant", "model": model, "content": content},
        **extra,
    }


def _meta(cwd="/w/api", **extra):
    payload = {"cwd": cwd, "source": "cli", **extra}
    return {"type": "session_meta", "timestamp": _at(8), "payload": payload}


def _item(role, *texts, hour=10.0, kinds=None, **extra):
    kind = "input_text" if role == "user" else "output_text"
    payload = {
        "type": "message",
        "role": role,
        "content": [{"type": kind, "text": t} for t in texts],
        **extra,
    }
    if kinds:
        payload["internal_chat_message_metadata_passthrough"] = {
            "content_item_kinds": kinds
        }
    return {"type": "response_item", "timestamp": _at(hour), "payload": payload}


def _said() -> list[list[tuple[str, str]]]:
    return [
        [("user" if m.from_user else "agent", m.text) for m in s.messages]
        for s in read_sessions(START, END)
    ]


# Claude Code sessions


def test_claude_keeps_prompts_and_last_reply(homes):
    tool_use = {"type": "tool_use", "name": "Bash", "input": {"command": "cat x"}}
    tool_result = [{"type": "tool_result", "content": "secret output"}]
    _claude(
        homes,
        [
            _user("Fix the login bug"),
            _agent("Looking into it."),
            {**_agent(""), "message": {"content": [tool_use]}},
            _user(tool_result),
            _agent("Fixed it."),
            _user([{"type": "text", "text": "Thanks, ship it"}], 10),
            _agent("Shipped.", 11),
        ],
    )

    assert _said() == [
        [
            ("user", "Fix the login bug"),
            ("agent", "Fixed it."),
            ("user", "Thanks, ship it"),
            ("agent", "Shipped."),
        ]
    ]


@pytest.mark.parametrize(
    "record",
    [
        _user("hidden", isMeta=True),
        _user("This session is being continued", isCompactSummary=True),
        _user("hidden", isSidechain=True),
        _user("hidden", origin={"kind": "task-notification"}),
        _user("hidden", origin={"kind": "peer"}),
        _user("<command-name>/clear</command-name>"),
        _user("<local-command-stdout>ok</local-command-stdout>"),
        _user("<task-notification>done</task-notification>"),
        _user("<system-reminder>be nice</system-reminder>"),
        _user("[Request interrupted by user]"),
        _agent("API Error", model="<synthetic>"),
        {**_user("no time"), "timestamp": None},
        {"type": "user"},
        {"type": "user", "timestamp": _at(9), "message": "odd"},
        ["user"],
    ],
)
def test_claude_skips_what_nobody_said(homes, record):
    _claude(homes, [record])

    assert _said() == []


def test_strip_tagged_keeps_unmatched_openers_and_drops_pairs():
    text = "keep <system-reminder>gone</system-reminder> me"
    unmatched = "<system-reminder>" * 10_000

    started = time_module.perf_counter()
    assert _strip_tagged(text) == "keep  me"
    assert _strip_tagged(unmatched) == unmatched
    assert _strip_tagged("<System-Reminder>x</system-reminder>") == ""
    # Quadratic backtracking on this input takes seconds; a linear scan stays well under 1s
    assert time_module.perf_counter() - started < 1


def test_strip_tagged_keeps_text_after_unicode_that_expands_when_lowercased():
    text = "İ keep <system-reminder>gone</system-reminder>tail"

    assert _strip_tagged(text) == "İ keep tail"


def test_claude_strips_injected_section_after_a_prompt(homes):
    human = {"origin": {"kind": "human"}}
    _claude(
        homes,
        [
            _user(
                "Fix the login bug\n<environment_context>\ncwd: /w\n</environment_context>",
                **human,
            ),
            _user("Also check auth\n# AGENTS.md instructions for /w", **human),
        ],
    )

    assert _said() == [[("user", "Fix the login bug"), ("user", "Also check auth")]]


def test_claude_slash_command_and_reminder(homes):
    human = {"origin": {"kind": "human"}}
    command = (
        "<command-message>review</command-message><command-name>/review</command-name>"
        "<command-args>the parser</command-args>"
    )
    reminder = "Do it<system-reminder>\nextra\n</system-reminder>"
    _claude(homes, [_user(command, **human), _user(reminder, **human)])

    assert _said() == [[("user", "/review the parser"), ("user", "Do it")]]


def test_claude_prompt_sent_while_working(homes):
    def queued(**attachment):
        return {
            "type": "attachment",
            "timestamp": _at(9.2),
            "attachment": {"type": "queued_command", **attachment},
        }

    _claude(
        homes,
        [
            _user("Start"),
            queued(prompt="Also this", commandMode="prompt", origin={"kind": "human"}),
            queued(prompt="job finished", commandMode="task-notification"),
            {**queued(), "attachment": {"type": "file", "prompt": "user"}},
        ],
    )

    assert _said() == [[("user", "Start"), ("user", "Also this")]]


def test_claude_skips_subagents_and_repeated_history(homes):
    first = _user("Start", uuid="1")
    _claude(homes, [first], "p/a.jsonl")
    _claude(homes, [first, _user("More", 10, uuid="2")], "p/b.jsonl")
    _claude(homes, [_user("delegated")], "p/a/subagents/agent-1.jsonl")

    assert _said() == [[("user", "Start")], [("user", "More")]]


def test_only_messages_in_the_period(homes):
    _claude(
        homes,
        [
            _user("day before", -0.1),
            _user("first", 0),
            _user("last", 23.9),
            _user("day after", 24),
        ],
    )

    assert _said() == [[("user", "first"), ("user", "last")]]


def test_utc_timestamps_and_broken_lines(homes):
    path = homes / "claude" / "projects" / "p" / "s.jsonl"
    record = _user("hello")
    utc = datetime.fromisoformat(record["timestamp"]).timestamp()
    record["timestamp"] = datetime.fromtimestamp(utc, UTC).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z"
    )
    _write(path, [record])
    with path.open("ab") as f:
        f.write(b'\xff\xfe\n{"type": "user", "timest')

    assert _said() == [[("user", "hello")]]


# Codex sessions


def test_codex_keeps_typed_text_and_final_answers(homes):
    _codex(
        homes,
        [
            _meta(),
            _item(
                "user",
                "# AGENTS.md instructions",
                "<environment_context>",
                kinds=["agents_md.instructions", "environments.environment_context"],
            ),
            _item("developer", "rules"),
            _item("user", "Add paging", kinds=["user.text"]),
            _item("assistant", "Thinking out loud", phase="commentary"),
            _item("assistant", "Added paging", phase="final_answer"),
        ],
    )

    assert _said() == [[("user", "Add paging"), ("agent", "Added paging")]]
    assert read_sessions(START, END)[0].dirs == [Path("/w/api")]


def test_codex_strips_injected_section_after_a_prompt(homes):
    _codex(
        homes,
        [
            _meta(),
            _item(
                "user",
                "Add paging\n<environment_context>\ncwd: /w\n</environment_context>",
            ),
            _item("assistant", "Done"),
        ],
    )

    assert _said() == [[("user", "Add paging"), ("agent", "Done")]]


def test_codex_without_labels(homes):
    _codex(
        homes,
        [
            _meta(),
            _item("user", "# AGENTS.md instructions for /w", "<environment_context>"),
            _item("user", "<turn_aborted>", kinds=["unknown"]),
            _item("user", '<image name="a">', "</image>", "Match this design"),
            _item("assistant", "Done"),
        ],
    )

    assert _said() == [[("user", "Match this design"), ("agent", "Done")]]


@pytest.mark.parametrize(
    "extra",
    [{"source": {"subagent": "review"}}, {"thread_source": "guardian_review"}],
)
def test_codex_skips_subagents(homes, extra):
    _codex(homes, [_meta(**extra), _item("user", "delegated")])

    assert _said() == []


def test_codex_archived_and_forked(homes):
    first = _item("user", "Start", id="1")
    _codex(homes, [_meta(), first])
    _write(
        homes / "codex" / "archived_sessions" / "r.jsonl",
        [_meta(), first, _item("user", "Fork", id="2", hour=11)],
    )

    assert _said() == [[("user", "Start")], [("user", "Fork")]]


# Projects


def test_project_root_of_worktrees(git_repo):
    subprocess.run(
        ["git", "worktree", "add", "-q", "../elsewhere"], cwd=git_repo, check=True
    )
    (git_repo / "src").mkdir()
    root = git_repo.resolve()

    assert project_root(root / "src") == root
    assert project_root(git_repo.parent.resolve() / "elsewhere") == root
    assert project_root(root / ".claude" / "worktrees" / "deleted" / "src") == root
    assert project_root(Path("/nowhere/app")) == Path("/nowhere/app")


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("app", True),
        ("APP", True),
        ("client*", True),
        ("clientco/", True),
        ("/w/clientco", True),
        ("/w/clientco/*", True),
        ("clientco/*", True),
        ("w/clientco/*", True),
        ("client", False),
        ("other", False),
    ],
)
def test_is_excluded(pattern, expected):
    assert is_excluded(Path("/w/ClientCo/app"), [pattern]) is expected


def test_is_excluded_under_home():
    path = Path.home() / "work" / "app"

    assert is_excluded(path, ["~/work"])
    assert is_excluded(path, ["~/work/*"])
    assert not is_excluded(path, ["~/wor"])


def _session(*texts: str, dirs=("/w/app",)) -> Session:
    messages = [Message(START, i % 2 == 0, t) for i, t in enumerate(texts)]
    return Session("Codex", [Path(d) for d in dirs], messages)


def test_session_that_entered_an_excluded_folder_is_left_out():
    moved = _session("a", dirs=["/w/app", "/w/clientco/api"])

    projects, left_out = group_by_project([moved, _session("b")], ["clientco"])

    assert [s.messages[0].text for s in projects["/w/app"]] == ["b"]
    assert left_out == 1


# Context


def test_context_redacts_before_cutting():
    # The cut falls inside the token
    text = "x" * (recap.MAX_MESSAGE_CHARS - 20) + " " + FAKE_TOKEN

    context, redacted = build_context({"app": [_session(text)]})

    assert redacted
    assert "ghp_" not in context


def test_context_shortens_messages_to_fit(monkeypatch):
    monkeypatch.setattr(recap, "MAX_CHARS", 5_000)

    context, _ = build_context({"app": [_session(*["y" * 3_000] * 8)]})

    assert len(context) <= 5_000
    assert context.count("[cut]") == 8  # every message is still represented


def test_context_reserves_room_for_the_period_line(monkeypatch):
    projects = {"app": [_session(*["y" * 3_000] * 8)]}
    full, _ = build_context(projects)
    monkeypatch.setattr(recap, "MAX_CHARS", len(full))

    context, _ = build_context(projects, reserved=40)

    assert len(context) + 40 <= len(full)


def test_context_too_large(monkeypatch):
    monkeypatch.setattr(recap, "MAX_CHARS", 1_000)

    with pytest.raises(ValueError, match="Too much activity"):
        build_context({"app": [_session(*["y" * 3_000] * 8)]})


# Command


def test_parse_date():
    assert parse_date("today") == date.today()
    assert parse_date("yesterday") == date.today() - timedelta(days=1)
    assert parse_date("2026-03-04") == DAY
    with pytest.raises(ValueError, match="Invalid date"):
        parse_date("tomorrowish")


def test_recap_command(homes, client):
    _claude(homes, [_user(f"Rotate {FAKE_TOKEN}"), _agent("Rotated")])
    _codex(homes, [_meta(), _item("user", "Add paging")])

    result = runner.invoke(app, ["recap", "--date", "2026-03-04"])

    assert result.exit_code == 0
    assert result.stdout == "Worked on things.\n"
    assert "Redacted" in result.stderr
    assert "/w/app, /w/api" in result.stderr
    system, prompt = client.complete.call_args.args
    assert "recap" in system
    assert "User: Rotate [REDACTED]\n\nAgent: Rotated" in prompt
    assert "# Project: /w/api\n\n## Codex session" in prompt
    assert client.resolve.call_args.args[0].value == "fast"


def test_recap_redacts_project_names_on_stderr(homes, client):
    _claude(homes, [_user("Fix it", cwd=f"/w/{FAKE_TOKEN}")])

    result = runner.invoke(app, ["recap", "--date", "2026-03-04"])

    assert result.exit_code == 0, result.output
    assert FAKE_TOKEN not in result.stderr
    assert "[REDACTED]" in result.stderr


def test_recap_several_days(homes, client):
    _claude(homes, [_user("two days ago", -30), _user("yesterday", -5)])

    runner.invoke(app, ["recap", "-d", "2026-03-04", "--days", "2"])

    prompt = client.complete.call_args.args[1]
    assert "yesterday" in prompt
    assert "two days ago" not in prompt


def test_recap_dry_run_and_output(homes, client, tmp_path):
    _claude(homes, [_user("Fix it")])
    out = tmp_path / "out.md"

    result = runner.invoke(
        app, ["recap", "-d", "2026-03-04", "--dry-run", "-o", str(out)]
    )

    assert result.exit_code == 0
    assert "User: Fix it" in out.read_text()
    client.resolve.assert_not_called()


def test_recap_exclude_adds_to_env(homes, client, monkeypatch):
    monkeypatch.setenv("PITHY_RECAP_EXCLUDE", "app, unused")
    _claude(homes, [_user("private")])
    _codex(homes, [_meta(), _item("user", "also private")])

    result = runner.invoke(app, ["recap", "-d", "2026-03-04", "-x", "api"])

    assert result.exit_code == 0
    assert "Excluded 2 session(s)" in result.stderr
    assert "No Claude Code or Codex sessions" in result.stderr
    client.resolve.assert_not_called()


def test_recap_nothing_installed(client):
    result = runner.invoke(app, ["recap"])

    assert result.exit_code == 0
    assert "No Claude Code or Codex sessions" in result.stderr
    client.resolve.assert_not_called()


def test_recap_invalid_date():
    result = runner.invoke(app, ["recap", "-d", "nope"])

    assert result.exit_code == 1
    assert "Invalid date" in result.stderr
