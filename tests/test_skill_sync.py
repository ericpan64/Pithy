"""
Unit tests for pithy_cli.skill_sync and the commands built on it.

HOME is a temporary directory in every test (see conftest.py).
"""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from pithy_cli import skill_sync
from pithy_cli.cli import app
from pithy_cli.skill_sync import plan, status

runner = CliRunner()

ALL = {"Claude Code": "yes", "Codex": "yes", "Antigravity": "yes"}


@pytest.fixture(autouse=True)
def _in_repo(git_repo):
    """Run every test inside a temporary repo."""


def _home(rel: str) -> Path:
    return Path.home() / rel


STORE = ".agents/skills"


def _add(parent: Path, name: str = "demo", body: str = "Do it.") -> Path:
    skill_dir = parent / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: x\n---\n\n{body}\n"
    )
    return skill_dir


def _kinds(project: bool = False) -> list[tuple[str, str]]:
    return [(c.kind, c.name) for c in plan(project)]


def _sync(*args: str, answer: str | None = None):
    with patch("pithy_cli.cli._interactive", return_value=answer is not None):
        return runner.invoke(app, ["skills", "sync", *args], input=answer)


def _backups() -> list[Path]:
    return list(_home(".agents/skills-backup").glob("*"))


# sync


def test_shared_skill_is_linked_for_claude():
    shared = _add(_home(STORE))

    assert _sync().exit_code == 0

    link = _home(".claude/skills/demo")
    assert link.is_symlink() and link.samefile(shared)
    assert status() == {"demo": ALL}
    assert plan() == []


@pytest.mark.parametrize(
    "tool_dir",
    [d for tool in skill_sync.TOOLS for d in tool.user_dirs],
)
def test_skill_from_any_tool_reaches_all(tool_dir):
    original = _add(_home(tool_dir))
    (original / "scripts").mkdir()
    (original / "scripts/go.sh").write_text("echo hi")

    assert _sync().exit_code == 0

    assert not _home(STORE + "/demo").is_symlink()
    assert (original / "scripts/go.sh").read_text() == "echo hi"
    assert original.is_symlink()
    assert status() == {"demo": ALL}
    assert plan() == []


def test_identical_copies_are_merged():
    _add(_home(STORE))
    copy = _add(_home(".claude/skills"))
    (copy / ".DS_Store").write_text("junk")

    assert _kinds() == [("replace", "demo")]
    assert _sync().exit_code == 0

    assert copy.is_symlink()
    assert _backups() == []


def test_same_skill_in_two_tools_but_not_the_store():
    _add(_home(".claude/skills"))
    _add(_home(".codex/skills"))

    assert _kinds() == [("move", "demo"), ("replace", "demo")]
    assert _sync().exit_code == 0
    assert status() == {"demo": ALL}


@pytest.mark.parametrize("difference", ["content", "extra file", "executable"])
def test_conflict_is_untouched_without_a_terminal(difference):
    shared = _add(_home(STORE))
    other = _add(
        _home(".claude/skills"), body="Other." if difference == "content" else "Do it."
    )
    if difference == "extra file":
        (other / "notes.md").write_text("x")
    elif difference == "executable":
        (other / "SKILL.md").chmod(0o755)

    result = _sync()

    assert result.exit_code == 1
    assert "Skipped" in result.stdout
    assert not other.is_symlink() and not shared.is_symlink()
    assert status()["demo"]["Claude Code"] == "separate copy"


@pytest.mark.parametrize(
    ("answer", "kept", "lost"),
    [("s", "Shared.", "Other."), ("o", "Other.", "Shared.")],
)
def test_conflict_keeps_chosen_copy_and_backs_up_the_other(answer, kept, lost):
    shared = _add(_home(STORE), body="Shared.")
    other = _add(_home(".claude/skills"), body="Other.")

    result = _sync(answer=f"{answer}\n")

    assert result.exit_code == 0
    assert "-Shared." in result.stdout and "+Other." in result.stdout
    assert kept in (shared / "SKILL.md").read_text()
    assert other.is_symlink() and other.samefile(shared)
    [backup] = _backups()
    assert lost in (backup / "SKILL.md").read_text()
    assert plan() == []


def test_conflict_can_be_skipped():
    _add(_home(STORE), body="Shared.")
    other = _add(_home(".claude/skills"), body="Other.")

    assert _sync(answer="\n").exit_code == 1
    assert not other.is_symlink()


def test_project_adopt_uses_a_relative_link(git_repo, tmp_path):
    source = _add(tmp_path / "dev")
    claude = git_repo / ".claude/skills"
    claude.mkdir(parents=True)
    (claude / "demo").symlink_to(source)

    assert _sync("--project").exit_code == 0

    link = git_repo / STORE / "demo"
    assert link.is_symlink()
    assert not Path(link.readlink()).is_absolute()
    assert link.samefile(source)


def test_skill_linked_from_elsewhere_is_not_moved(tmp_path):
    source = _add(tmp_path / "dev")
    _home(".claude/skills").mkdir(parents=True)
    _home(".claude/skills/demo").symlink_to(source)

    assert _kinds() == [("adopt", "demo")]
    assert _sync().exit_code == 0

    assert not source.is_symlink()
    assert _home(STORE + "/demo").samefile(source)
    assert plan() == []


def test_whole_directory_already_linked_to_the_store():
    shared = _add(_home(STORE))
    _home(".claude").mkdir()
    _home(".claude/skills").symlink_to(shared.parent)

    assert plan() == []
    assert status() == {"demo": ALL}


def test_links_to_deleted_skills_are_removed_but_other_links_kept(tmp_path):
    claude = _home(".claude/skills")
    claude.mkdir(parents=True)
    (claude / "gone").symlink_to(_home(STORE + "/gone"))
    (claude / "unmounted").symlink_to(tmp_path / "volume/unmounted")

    assert _kinds() == [("unlink", "gone")]
    assert _sync().exit_code == 0
    assert [p.name for p in claude.iterdir()] == ["unmounted"]


def test_unrelated_file_in_the_way_is_reported():
    _add(_home(STORE))
    blocker = _home(".claude/skills/demo")
    blocker.mkdir(parents=True)
    (blocker / "notes.txt").write_text("keep")

    assert _sync().exit_code == 1
    assert (blocker / "notes.txt").read_text() == "keep"


def test_tool_managed_directories_are_ignored():
    _add(_home(".claude/skills/synced/account"))
    _add(_home(".codex/skills"), ".system")
    _add(_home(".codex/skills/.system"), "imagegen")

    assert plan() == []


def test_sharing_a_skill_that_replaces_a_builtin_needs_consent():
    original = _add(_home(".claude/skills"), "commit-message")

    assert _sync().exit_code == 1
    assert _sync(answer="n\n").exit_code == 1
    assert not original.is_symlink()
    assert not _home(STORE).exists()

    assert _sync(answer="y\n").exit_code == 0
    assert original.is_symlink()


def test_declined_builtin_does_not_delete_a_second_copy():
    first = _add(_home(".claude/skills"), "commit-message")
    second = _add(_home(".codex/skills"), "commit-message")

    assert _sync(answer="n\n").exit_code == 1

    assert (first / "SKILL.md").is_file() and not first.is_symlink()
    assert (second / "SKILL.md").is_file() and not second.is_symlink()


def test_replace_rechecks_before_deleting():
    _add(_home(STORE))
    copy = _add(_home(".claude/skills"))
    [change] = plan()
    (copy / "SKILL.md").write_text("edited since")

    assert skill_sync.apply(change) is False
    assert (copy / "SKILL.md").read_text() == "edited since"


def test_failed_link_restores_the_skill():
    original = _add(_home(".claude/skills"))
    [change] = plan()

    with (
        patch("pithy_cli.skill_sync._link", side_effect=OSError("no symlinks")),
        pytest.raises(OSError),
    ):
        skill_sync.apply(change)

    assert (original / "SKILL.md").is_file()
    assert not _home(STORE + "/demo").exists()


def test_dry_run_changes_nothing():
    original = _add(_home(".claude/skills"))

    result = _sync("--dry-run")

    assert result.exit_code == 0
    assert "move" in result.stdout
    assert not original.is_symlink()


def test_home_env_vars_are_respected(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cc"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "cx"))
    _add(tmp_path / "cx/skills")

    assert _sync().exit_code == 0
    assert (tmp_path / "cc/skills/demo/SKILL.md").is_file()


def test_project_sync_uses_relative_links_and_leaves_home_alone(git_repo):
    _add(git_repo / STORE)
    personal = _add(_home(".claude/skills"), "personal")

    assert _sync("--project").exit_code == 0

    link = git_repo / ".claude/skills/demo"
    assert str(link.readlink()) == "../../.agents/skills/demo"
    assert status(project=True) == {"demo": ALL}
    assert not personal.is_symlink()


# status


def test_cli_status_reports_what_needs_syncing(git_repo):
    _add(_home(STORE))
    _add(git_repo / ".claude/skills", "local")

    result = runner.invoke(app, ["skills", "status"])

    assert result.exit_code == 0
    assert "pithy skills sync  (1 to fix)" in result.stdout
    assert "pithy skills sync --project  (1 to fix)" in result.stdout
    assert status()["demo"] == {**ALL, "Claude Code": "no"}


# new / edit


@pytest.mark.parametrize("project", [False, True])
def test_new_is_shared_at_once(project):
    flags = ["--project"] if project else []
    with patch("pithy_cli.skills.open_in_editor", return_value=0):
        result = runner.invoke(app, ["skills", "new", "demo", *flags])

    assert result.exit_code == 0
    assert status(project) == {"demo": ALL}


@pytest.mark.parametrize("project", [False, True])
def test_new_refuses_a_builtin_name(project, git_repo):
    flags = ["--project"] if project else []
    result = runner.invoke(app, ["skills", "new", "commit-message", *flags])
    edit = "pithy skills edit --project" if project else "pithy skills edit"
    store = git_repo / STORE if project else _home(STORE)

    assert result.exit_code == 1
    assert f"{edit} commit-message" in result.output
    assert not (store / "commit-message").exists()


def test_new_rolls_back_when_linking_fails():
    with patch("pithy_cli.skill_sync.link", side_effect=OSError("no symlinks")):
        result = runner.invoke(app, ["skills", "new", "demo"])

    assert result.exit_code == 1
    assert not _home(STORE + "/demo").exists()


def test_new_refuses_a_name_another_tool_has():
    _add(_home(".codex/skills"))

    result = runner.invoke(app, ["skills", "new", "demo"])

    assert result.exit_code == 1
    assert "pithy skills sync" in result.output


def test_edited_builtin_is_shared():
    with patch("pithy_cli.skills.open_in_editor", return_value=0):
        assert runner.invoke(app, ["skills", "edit", "commit-message"]).exit_code == 0

    assert status() == {"commit-message": ALL}


# add


@pytest.fixture
def fake_gh():
    """Stand in for gh: writes the skills in `names` to the --dir it is given."""
    real_run = subprocess.run
    calls: list[list[str]] = []
    names = ["demo"]

    def run(command, *args, **kwargs):
        if command[0] != "gh":
            return real_run(command, *args, **kwargs)
        calls.append(command)
        for name in names:
            _add(Path(command[command.index("--dir") + 1]), name, "Hidden\u200b text.")
        return subprocess.CompletedProcess(command, 0)

    with (
        patch("pithy_cli.skill_sync.shutil.which", return_value="/bin/gh"),
        patch("pithy_cli.skill_sync.subprocess.run", side_effect=run),
    ):
        yield names, calls


def _invoke_add(*args: str, answer: str | None = None):
    with patch("pithy_cli.cli._interactive", return_value=answer is not None):
        return runner.invoke(app, ["skills", "add", *args], input=answer)


def test_add_shares_accepted_skill(fake_gh):
    result = _invoke_add("owner/repo", "demo", answer="v\ny\n")

    assert result.exit_code == 0
    assert "Files: SKILL.md" in result.stdout
    assert "Hidden\ufffd text." in result.stdout  # invisible characters are shown
    assert fake_gh[1][0][:5] == ["gh", "skill", "install", "owner/repo", "demo"]
    assert status() == {"demo": ALL}


def test_add_declined_installs_nothing(fake_gh):
    result = _invoke_add("owner/repo", "demo", answer="n\n")

    assert result.exit_code == 0
    assert status() == {}


def test_add_without_a_terminal_needs_yes(fake_gh):
    assert _invoke_add("owner/repo", "demo").exit_code == 1
    assert fake_gh[1] == []
    assert _invoke_add("owner/repo", "demo", "--yes").exit_code == 0
    assert status() == {"demo": ALL}


def test_add_never_overwrites(fake_gh):
    fake_gh[0][:] = ["demo", "other"]
    mine = _add(_home(STORE), body="Mine.")

    result = _invoke_add("owner/repo", "--all", "--yes")

    assert result.exit_code == 1
    assert "already exists" in result.output
    assert "Mine." in (mine / "SKILL.md").read_text()
    assert list(status()) == ["demo"]


def test_add_reports_when_nothing_was_downloaded(fake_gh):
    fake_gh[0].clear()

    result = _invoke_add("owner/repo", "--yes")

    assert result.exit_code == 1
    assert "No skill was downloaded" in result.output


def test_add_local_path(fake_gh):
    assert _invoke_add("./mine", "--yes").exit_code == 0
    assert "--from-local" in fake_gh[1][0]


def test_add_rejects_downloaded_symlinks(fake_gh, tmp_path):
    secret = tmp_path / "secret.md"
    secret.write_text("private\n")

    def run(command, *args, **kwargs):
        skill = Path(command[command.index("--dir") + 1]) / "demo"
        skill.mkdir()
        (skill / "SKILL.md").symlink_to(secret)
        return subprocess.CompletedProcess(command, 0)

    with patch("pithy_cli.skill_sync.subprocess.run", side_effect=run):
        result = _invoke_add("owner/repo", "demo", "--yes")

    assert result.exit_code == 1
    assert "symlink" in result.output
    assert not _home(STORE + "/demo").exists()


def test_add_yes_refuses_a_builtin_without_a_terminal(fake_gh):
    fake_gh[0][:] = ["commit-message"]

    result = _invoke_add("owner/repo", "commit-message", "--yes")

    assert result.exit_code == 1
    assert "built-in" in result.output
    assert not _home(STORE + "/commit-message").exists()


def test_add_all_yes_without_a_terminal_installs_nothing_if_a_builtin_is_present(
    fake_gh,
):
    fake_gh[0][:] = ["demo", "repo-overview"]

    result = _invoke_add("owner/repo", "--all", "--yes")

    assert result.exit_code == 1
    assert "built-in" in result.output
    assert status() == {}


def test_add_yes_still_confirms_a_builtin_on_a_terminal(fake_gh):
    fake_gh[0][:] = ["commit-message"]

    declined = _invoke_add("owner/repo", "commit-message", "--yes", answer="n\n")
    accepted = _invoke_add("owner/repo", "commit-message", "--yes", answer="y\n")

    assert declined.exit_code == 0
    assert accepted.exit_code == 0
    assert status() == {"commit-message": ALL}


def test_add_needs_gh():
    with patch("pithy_cli.skill_sync.shutil.which", return_value=None):
        result = _invoke_add("owner/repo", "--yes")

    assert result.exit_code == 1
    assert "GitHub CLI" in result.output
