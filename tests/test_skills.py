"""
Unit tests for pithy_cli.skills module.

Run with: pytest tests/test_skills.py -v
"""

from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from pithy_cli.cli import app
from pithy_cli.llm import ModelType
from pithy_cli.skills import (
    discover,
    edit_skill,
    load_skill,
    new_skill,
    parse_skill,
    run_skill,
    validate_name,
)

runner = CliRunner()


def _write_skill(
    parent: Path, name: str, frontmatter: str, body: str = "Do it."
) -> Path:
    skill_dir = parent / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(f"---\n{frontmatter}\n---\n\n{body}\n")
    return skill_dir


# validate_name


@pytest.mark.parametrize("name", ["a", "code-review", "pdf2text", "a" * 64])
def test_validate_name_valid(name):
    validate_name(name)


@pytest.mark.parametrize(
    "name", ["", "Code", "-pdf", "pdf-", "pdf--x", "a_b", "a" * 65, None]
)
def test_validate_name_invalid(name):
    with pytest.raises(ValueError, match="Invalid skill name"):
        validate_name(name)


# parse_skill


def test_parse_skill(tmp_path):
    skill_dir = _write_skill(
        tmp_path,
        "review",
        "name: review\ndescription: Reviews code.\nmetadata:\n  pithy-model: fast",
        "Be thorough.",
    )

    skill = parse_skill(skill_dir)

    assert skill.name == "review"
    assert skill.description == "Reviews code."
    assert skill.body == "Be thorough."
    assert skill.model_type == ModelType.FAST


def test_parse_skill_missing_frontmatter(tmp_path):
    skill_dir = tmp_path / "x"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("No frontmatter here")

    skill = parse_skill(skill_dir)

    assert skill.body == skill.description == "No frontmatter here"
    assert "missing YAML frontmatter" in skill.problems


@pytest.mark.parametrize(
    ("name_line", "problem"),
    [
        ("", "missing name"),
        ("name: Other Name\n", "name 'Other Name' should match directory 'review'"),
    ],
)
def test_parse_skill_uses_directory_name(tmp_path, name_line, problem):
    skill_dir = _write_skill(tmp_path, "review", f"{name_line}description: x")

    skill = parse_skill(skill_dir)

    assert skill.name == "review"
    assert skill.problems == (problem,)


def test_parse_skill_missing_description_uses_body(tmp_path):
    skill_dir = _write_skill(tmp_path, "review", "name: review", "First.\nSecond.")

    skill = parse_skill(skill_dir)

    assert skill.description == "First."
    assert skill.problems == ("missing description",)


def test_parse_skill_bad_model(tmp_path):
    skill_dir = _write_skill(
        tmp_path,
        "review",
        "name: review\ndescription: x\nmetadata:\n  pithy-model: huge",
    )

    with pytest.raises(ValueError, match="pithy-model"):
        parse_skill(skill_dir)


def test_parse_skill_invalid_yaml(tmp_path):
    skill_dir = _write_skill(tmp_path, "review", "name: review\ndescription: [unclosed")

    with pytest.raises(ValueError, match="invalid YAML"):
        parse_skill(skill_dir)


def test_parse_skill_metadata_must_be_mapping(tmp_path):
    skill_dir = _write_skill(
        tmp_path, "review", "name: review\ndescription: x\nmetadata: fast"
    )

    assert parse_skill(skill_dir).problems == ("metadata should be a YAML mapping",)


@pytest.mark.parametrize(
    ("frontmatter", "body", "expected"),
    [
        ("allowed-tools: Bash", "Go.", ("allowed-tools",)),
        ("license: MIT", "Diff: !`git diff`", ("shell injection",)),
        ("license: MIT", "```!\ngit diff\n```", ("shell injection",)),
        ("license: MIT", "Fix $ARGUMENTS", ("argument or path placeholders",)),
        ("license: MIT", "Review $0 then $1", ("argument or path placeholders",)),
        ("license: MIT", "Costs $5", ("argument or path placeholders",)),
        ("license: MIT", "Run scripts/go.sh", ("bundled files",)),
        ("license: MIT", "Use `code` and $HOME", ()),
    ],
)
def test_parse_skill_unsupported_features(tmp_path, frontmatter, body, expected):
    skill_dir = _write_skill(
        tmp_path, "x", f"name: x\ndescription: x\n{frontmatter}", body
    )
    (skill_dir / "scripts").mkdir()

    skill = parse_skill(skill_dir)

    assert skill.unsupported == expected
    assert skill.body == body


def test_builtin_skills_are_valid(tmp_path):
    for name, copies in discover(tmp_path).items():
        assert [c.label for c in copies] == ["built-in"]
        skill = parse_skill(copies[0].path)
        assert skill.name == name
        assert skill.problems == skill.unsupported == ()


# Resolution


def _add(parent: Path, name: str = "demo", description: str = "x") -> Path:
    return _write_skill(parent, name, f"name: {name}\ndescription: {description}")


def _labels(name: str) -> list[str]:
    return [c.label for c in discover()[name]]


def test_precedence(git_repo):
    _add(Path.home() / ".agents/skills", "commit-message", "Mine.")
    assert _labels("commit-message") == ["~/.agents/skills", "built-in"]
    assert load_skill("commit-message").description == "Mine."

    _add(git_repo / ".agents/skills", "commit-message", "Project.")
    assert _labels("commit-message") == [
        ".agents/skills",
        "~/.agents/skills",
        "built-in",
    ]
    assert load_skill("commit-message").description == "Project."


def test_user_skills_outside_a_repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _add(Path.home() / ".agents/skills")

    assert load_skill("demo").body == "Do it."


def test_unshared_tool_skill_points_to_sync(git_repo):
    _add(Path.home() / ".claude/skills")

    with pytest.raises(ValueError, match="skills sync"):
        load_skill("demo")


def test_aliased_project_store_is_listed_once(git_repo):
    _add(Path.home() / ".agents/skills")
    (git_repo / ".agents").mkdir()
    (git_repo / ".agents/skills").symlink_to(Path.home() / ".agents/skills")

    assert _labels("demo") == [".agents/skills"]


def test_symlink_alias_and_broken_symlink(git_repo):
    skill_dir = _add(git_repo / ".agents/skills")
    (skill_dir.parent / "alias").symlink_to(skill_dir)
    (skill_dir.parent / "broken").symlink_to(git_repo / "nowhere")

    assert load_skill("alias").body == "Do it."
    assert "broken" not in discover()


def test_malformed_skill_does_not_affect_others(git_repo):
    skills_dir = git_repo / ".agents/skills"
    _write_skill(skills_dir, "bad", "description: [unclosed")
    (skills_dir / "binary").mkdir()
    (skills_dir / "binary/SKILL.md").write_bytes(b"\xff\xfe\x00")
    _add(skills_dir, "good", "Works [really].")

    result = runner.invoke(app, ["skills", "list"])

    assert result.exit_code == 0
    assert result.stdout.count("invalid:") == 2
    assert "Works [really]." in result.stdout
    assert load_skill("good").body == "Do it."


def test_load_skill_warns_on_stderr_and_runs_nothing(git_repo, capsys):
    _write_skill(
        git_repo / ".agents/skills", "x", "description: x", "!`touch pwned` $ARGUMENTS"
    )

    assert load_skill("x").body == "!`touch pwned` $ARGUMENTS"

    captured = capsys.readouterr()
    assert "shell injection, argument or path placeholders" in captured.err
    assert captured.out == ""
    assert not (git_repo / "pwned").exists()


def test_load_skill_not_found(git_repo):
    with pytest.raises(ValueError, match="not found"):
        load_skill("missing")


# new / edit


@pytest.mark.parametrize(("project", "expected"), [(False, "home"), (True, "repo")])
def test_new_and_edit_targets(git_repo, project, expected):
    skill_md = new_skill("demo", "Says hi: politely", project=project)

    assert skill_md == git_repo.parent / expected / ".agents/skills/demo/SKILL.md"
    assert parse_skill(skill_md.parent).description == "Says hi: politely"
    assert edit_skill("demo") == skill_md


def test_new_skill_already_exists(git_repo):
    new_skill("demo")

    with pytest.raises(ValueError, match="already exists"):
        new_skill("demo")


def test_new_skill_invalid_name(git_repo):
    with pytest.raises(ValueError, match="Invalid skill name"):
        new_skill("Bad Name")


def test_new_skill_blank_description_uses_placeholder(git_repo):
    skill_md = new_skill("demo", "   ", git_repo)

    assert parse_skill(skill_md.parent).description.startswith("TODO")


def test_new_skill_description_too_long(git_repo):
    with pytest.raises(ValueError, match="1024"):
        new_skill("demo", "x" * 1025, git_repo)

    assert not (Path.home() / ".agents/skills/demo").exists()


def test_new_project_skill_needs_a_repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ValueError, match="Not in a git repository"):
        new_skill("demo", project=True)


@pytest.mark.parametrize(("project", "expected"), [(False, "home"), (True, "repo")])
def test_edit_builtin_copies_it(git_repo, project, expected):
    skill_md = edit_skill("commit-message", project=project)

    root = git_repo.parent / expected
    assert skill_md == root / ".agents/skills/commit-message/SKILL.md"
    assert "conventional commit" in skill_md.read_text()
    assert edit_skill("commit-message") == skill_md


def test_edit_project_flag_ignores_user_skill(git_repo):
    new_skill("demo")

    with pytest.raises(ValueError, match="not in this project"):
        edit_skill("demo", project=True)


# run


def test_run_skill_uses_body_as_system_prompt(git_repo):
    _write_skill(
        git_repo / ".agents/skills",
        "shout",
        "name: shout\ndescription: Shouts.\nmetadata:\n  pithy-model: fast",
        "Reply in capitals.",
    )
    client = Mock()
    client.complete.return_value = "HI"

    with patch("pithy_cli.skills.resolve_client", return_value=client) as resolve:
        assert run_skill("shout", "hi") == "HI"

    resolve.assert_called_once_with(ModelType.FAST)
    assert client.complete.call_args.args == ("Reply in capitals.", "hi")


def test_cli_skills_run_with_files(git_repo):
    (git_repo / "a.txt").write_text("alpha")
    with patch("pithy_cli.skills.run_skill", return_value="done") as run:
        result = runner.invoke(app, ["skills", "run", "repo-overview", "a.txt"])

    assert result.exit_code == 0
    assert "done" in result.stdout
    assert run.call_args.args == ("repo-overview", "--- a.txt ---\nalpha")


def test_cli_skills_run_missing_file(git_repo):
    result = runner.invoke(app, ["skills", "run", "repo-overview", "nope.txt"])

    assert result.exit_code == 1
    assert "Error:" in result.output


def test_cli_skills_run_with_stdin(git_repo):
    with patch("pithy_cli.skills.run_skill", return_value="done") as run:
        result = runner.invoke(app, ["skills", "run", "repo-overview"], input="piped")

    assert result.exit_code == 0
    assert run.call_args.args == ("repo-overview", "piped")


def test_cli_skills_new_opens_editor(git_repo):
    with patch("pithy_cli.skills.open_in_editor", return_value=0) as editor:
        result = runner.invoke(app, ["skills", "new", "demo", "-d", "Demo skill"])

    assert result.exit_code == 0
    editor.assert_called_once()
    assert "saved" in result.stdout


def test_cli_skills_new_missing_editor(git_repo):
    with patch("pithy_cli.skills.open_in_editor", side_effect=FileNotFoundError("vi")):
        result = runner.invoke(app, ["skills", "new", "demo"])

    assert result.exit_code == 1
    assert "Error:" in result.output


def test_cli_skills_new_editor_failure(git_repo):
    with patch("pithy_cli.skills.open_in_editor", return_value=1):
        result = runner.invoke(app, ["skills", "new", "demo"])

    assert result.exit_code == 1
    assert "saved" not in result.output


def test_cli_skills_list_shows_invalid(git_repo):
    _write_skill(git_repo / ".agents/skills", "broken", "description: [unclosed")

    result = runner.invoke(app, ["skills", "list"])

    assert result.exit_code == 0
    assert "broken" in result.stdout
    assert "invalid" in result.stdout


def test_cli_skills_list_shows_shadowed_copy(git_repo):
    _add(git_repo / ".agents/skills")
    _add(Path.home() / ".agents/skills")

    result = runner.invoke(app, ["skills", "list"])

    assert "not used: .agents/skills wins" in result.stdout
