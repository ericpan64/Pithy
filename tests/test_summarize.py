"""
Unit tests for pithy_cli.summarize module.

Run with: pytest tests/test_summarize.py -v
"""

import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from pithy_cli import summarize
from pithy_cli.cli import app
from pithy_cli.summarize import build_context, list_files

runner = CliRunner()

# Assembled from pieces so secret scanners don't flag this file
FAKE_TOKEN = "ghp_" + "f4ke" * 9


@pytest.fixture
def project(git_repo: Path) -> Path:
    (git_repo / "src").mkdir()
    (git_repo / "src" / "app.py").write_text("print('hi')\n")
    (git_repo / "src" / "util.py").write_text("def f():\n    return 1\n")
    (git_repo / "logo.bin").write_bytes(b"\x89PNG\x00\x00binary")
    (git_repo / "uv.lock").write_text("lock")
    (git_repo / "build").mkdir()
    (git_repo / "build" / "out.py").write_text("generated\n")
    (git_repo / ".gitignore").write_text("build/\nignored.txt\n")
    subprocess.run(["git", "add", "src", ".gitignore"], cwd=git_repo, check=True)
    return git_repo


@pytest.fixture
def client():
    """Fake LLM client; the prompt is in client.complete.call_args.args."""
    fake = Mock()
    fake.complete.return_value = "## Purpose\nA test repo.\n"
    with patch("pithy_cli.summarize.resolve_client", return_value=fake):
        yield fake


def _rel(root: Path, files: list[Path]) -> list[str]:
    return [f.relative_to(root).as_posix() for f in files]


# list_files


def test_list_files_respects_gitignore_and_excludes(project):
    root, files, withheld = list_files(project, [])

    rel = _rel(root, files)
    assert {"README.md", "src/app.py", "src/util.py", "logo.bin"} <= set(rel)
    assert not any(p.startswith("build") for p in rel)  # ignored directory
    assert "uv.lock" not in rel  # default exclude
    assert withheld == []


def test_list_files_subdirectory_and_custom_exclude(project):
    root, files, _ = list_files(project / "src", ["util.py"])

    assert _rel(root, files) == ["src/app.py"]


def test_list_files_directory_exclude(project):
    root, files, _ = list_files(project, ["src/"])

    assert not any(p.startswith("src/") for p in _rel(root, files))


def test_list_files_filename_with_newline(project):
    (project / "odd\nname.py").write_text("x = 1\n")

    root, files, _ = list_files(project, [])

    assert "odd\nname.py" in _rel(root, files)


def test_list_files_outside_repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ValueError, match="Not in a git repository"):
        list_files(tmp_path, [])


def test_list_files_withholds_tracked_and_untracked_secrets(project):
    (project / ".env").write_text("TOKEN=x")
    (project / "src" / "server.pem").write_text("x")
    (project / ".env.example").write_text("TOKEN=")
    subprocess.run(["git", "add", ".env"], cwd=project, check=True)

    root, files, withheld = list_files(project, [])

    assert _rel(root, withheld) == [".env", "src/server.pem"]
    assert ".env.example" in _rel(root, files)


def test_list_files_withholds_symlinks(project, tmp_path):
    (tmp_path / "outside.txt").write_text("outside")
    (project / ".env").write_text("TOKEN=x")
    (project / "ignored.txt").write_text("private")
    (project / "a.txt").symlink_to(tmp_path / "outside.txt")
    (project / "b.txt").symlink_to(".env")
    (project / "c.txt").symlink_to("ignored.txt")

    root, files, withheld = list_files(project, [])

    assert _rel(root, withheld) == [".env", "a.txt", "b.txt", "c.txt"]
    assert not {"a.txt", "b.txt", "c.txt"} & set(_rel(root, files))


def test_list_files_withholds_dangling_and_directory_symlinks(project, tmp_path):
    (tmp_path / "elsewhere").mkdir()
    (project / "missing.txt").symlink_to(project / "no-such-file")
    (project / "linked-dir").symlink_to(tmp_path / "elsewhere")

    root, files, withheld = list_files(project, [])

    assert {"missing.txt", "linked-dir"} <= set(_rel(root, withheld))
    assert not {"missing.txt", "linked-dir"} & set(_rel(root, files))


def test_list_files_withholds_file_behind_symlinked_directory(project, tmp_path):
    # Git still lists src/app.py as tracked after src is swapped for a symlink
    (project / "src").rename(tmp_path / "elsewhere")
    (project / "src").symlink_to(tmp_path / "elsewhere")

    root, files, withheld = list_files(project, [])

    assert "src/app.py" in _rel(root, withheld)
    assert not any(p.startswith("src") for p in _rel(root, files))


def test_list_files_puts_goal_bearing_files_first(project):
    (project / "docs").mkdir()
    (project / "tests").mkdir()
    for name in ["docs/vision.md", "pyproject.toml", "tests/README.md", "LICENSE"]:
        (project / name).write_text("x")

    root, files, _ = list_files(project, ["logo.bin", ".gitignore"])

    assert _rel(root, files) == [
        "README.md",
        "pyproject.toml",
        "docs/vision.md",
        "src/app.py",
        "src/util.py",
        "LICENSE",
        "tests/README.md",
    ]


def test_list_files_ranks_relative_to_target(project):
    (project / "tests").mkdir()
    (project / "tests" / "a.py").write_text("x")
    (project / "tests" / "README.md").write_text("x")

    root, files, _ = list_files(project / "tests", [])

    assert _rel(root, files) == ["tests/README.md", "tests/a.py"]


# build_context


def test_build_context_skips_binary(project):
    root, files, _ = list_files(project, [])

    context, redacted = build_context(root, files, ["feat: a goal"])

    assert "- logo.bin" in context  # listed
    assert "--- logo.bin ---" not in context  # contents skipped
    assert "--- src/app.py ---\nprint('hi')" in context
    assert "Recent commits:\n- feat: a goal" in context
    assert redacted == []


def test_build_context_skips_utf16_text(project):
    # Decoding it as UTF-8 would interleave NULs and hide a token from redaction
    path = project / "notes.txt"
    path.write_text(FAKE_TOKEN, encoding="utf-16")

    context, _ = build_context(project, [path], [])

    assert "--- notes.txt ---" not in context


def test_build_context_skips_very_large_files(project):
    path = project / "big.txt"
    path.write_text("y" * (summarize.MAX_READ_BYTES + 1))

    context, _ = build_context(project, [path], [])

    assert context == "Files:\n- big.txt"


def test_build_context_stays_within_budget(project):
    files = []
    for i in range(20):
        path = project / f"f{i:02}.txt"
        path.write_text("~" * 50_000)
        files.append(path)

    context, _ = build_context(project, files, [])

    # Truncation markers count toward the budget
    assert summarize.MAX_CHARS - 100 < context.count("~") <= summarize.MAX_CHARS
    assert "--- f00.txt ---" in context and "[truncated]" in context
    assert "- f19.txt" in context  # listed
    assert "--- f19.txt ---" not in context  # over budget


def test_build_context_single_file_gets_whole_budget(project):
    path = project / "f.txt"
    path.write_text("~" * 50_000)

    context, _ = build_context(project, [path], [])

    assert context.count("~") == 50_000


def test_build_context_caps_file_list(project, monkeypatch):
    monkeypatch.setattr(summarize, "MAX_LIST_CHARS", 20)

    context, _ = build_context(project, [project / f"{i}.none" for i in range(50)], [])

    assert context == "Files:\n- 0.none\n- 1.none\n- \n[truncated]"


@pytest.mark.parametrize("visible", range(1, len(FAKE_TOKEN)))
def test_build_context_redacts_before_truncating(project, monkeypatch, visible):
    monkeypatch.setattr(summarize, "MAX_CHARS", 100)
    monkeypatch.setattr(summarize, "MAX_FILE_CHARS", 100)
    path = project / "f.txt"
    path.write_text("~" * (100 - visible) + FAKE_TOKEN + "~" * 100)

    context, redacted = build_context(project, [path], [])

    assert "ghp" not in context and "f4ke" not in context
    assert redacted == ["f.txt"]


def test_build_context_redacts_commit_subjects(project):
    context, redacted = build_context(project, [], [f"fix: drop {FAKE_TOKEN}"])

    assert FAKE_TOKEN not in context
    assert redacted == ["commit subjects"]


# CLI


def test_cli_summarize_writes_output(project, client):
    result = runner.invoke(app, ["summarize", "src", "-o", "SUMMARY.md"])

    assert result.exit_code == 0, result.output
    assert (project / "SUMMARY.md").read_text() == "## Purpose\nA test repo.\n"
    system, user = client.complete.call_args.args
    assert "Never invent goals" in system
    assert user.startswith("Path: src\n")
    assert "Recent commits" not in user  # whole-repo history


def test_cli_summarize_stdout(project, client):
    result = runner.invoke(app, ["summarize"])

    assert result.exit_code == 0
    assert result.stdout == "## Purpose\nA test repo.\n"
    user = client.complete.call_args.args[1]
    assert user.startswith("Path: .\n")
    assert "Recent commits:\n- chore: initial commit" in user


def test_cli_summarize_single_file(project, client):
    result = runner.invoke(app, ["summarize", "src/app.py"])

    assert result.exit_code == 0, result.output
    user = client.complete.call_args.args[1]
    assert (
        user == "Path: src/app.py\n\nFiles:\n- src/app.py\n\n"
        "--- src/app.py ---\nprint('hi')\n"
    )


def test_cli_summarize_reports_secrets_without_printing_them(project, client):
    (project / ".env").write_text("PASSWORD=hunter2")
    (project / "src" / "app.py").write_text(f"token = '{FAKE_TOKEN}'\n")

    result = runner.invoke(app, ["summarize"])

    assert result.exit_code == 0, result.output
    assert "Withheld (likely secrets or symlinks): .env\n" in result.stderr
    assert "Redacted likely secrets in: src/app.py\n" in result.stderr
    user = client.complete.call_args.args[1]
    assert "token = '[REDACTED]'" in user
    for text in (user, result.output):
        assert "hunter2" not in text
        assert FAKE_TOKEN not in text


def test_cli_summarize_explicit_secret_file_is_still_withheld(project, client):
    (project / ".env").write_text("PASSWORD=hunter2")

    result = runner.invoke(app, ["summarize", ".env"])

    assert result.exit_code == 1
    assert "Withheld" in result.stderr and "No files to summarize" in result.stderr
    client.complete.assert_not_called()


def test_cli_summarize_symlink_target_is_not_followed(project, client, tmp_path):
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "secret.txt").write_text("outside goal\n")
    (project / "linked").symlink_to(tmp_path / "outside")

    result = runner.invoke(app, ["summarize", "linked"])

    assert result.exit_code == 1
    assert "Symlinks are not followed" in result.output
    client.complete.assert_not_called()


def test_cli_summarize_missing_path(project):
    result = runner.invoke(app, ["summarize", "nope"])

    assert result.exit_code == 1
    assert "Path not found" in result.output
