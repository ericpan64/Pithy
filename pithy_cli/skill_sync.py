"""
Share one set of skills between Claude Code, Codex, and Antigravity.

The store (.agents/skills, in the home directory or a project) holds the only real
copy of each skill. Codex and Antigravity read it directly. Claude Code does not, so
it gets one symlink per skill. Skills found only in a tool's own directory are moved
into the store and leave a symlink behind.
"""

import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from .git import require_root
from .skills import BUILTIN_DIR, skill_dirs, store_dir


@dataclass(frozen=True)
class Tool:
    name: str
    user_dirs: tuple[str, ...]  # relative to the home directory
    project_dirs: tuple[str, ...]  # relative to the git root
    reads_store: bool = True
    home_env: str | None = None  # variable that relocates the first user dir's parent

    def dirs(self, project: bool) -> list[Path]:
        """Return the tool's own skill directories, not counting the store."""
        if project:
            return [require_root() / d for d in self.project_dirs]
        dirs = [Path.home() / d for d in self.user_dirs]
        if self.home_env and (home := os.environ.get(self.home_env)):
            dirs[0] = Path(home).expanduser().absolute() / "skills"
        return dirs


CLAUDE = Tool(
    "Claude Code",
    (".claude/skills",),
    (".claude/skills",),
    reads_store=False,
    home_env="CLAUDE_CONFIG_DIR",
)
TOOLS = (
    CLAUDE,
    Tool("Codex", (".codex/skills",), (".codex/skills",), home_env="CODEX_HOME"),
    Tool(
        "Antigravity",
        (
            ".gemini/config/skills",
            ".gemini/antigravity/skills",
            ".gemini/antigravity-cli/skills",
            ".gemini/skills",
        ),
        (".agent/skills",),
    ),
)

Kind = Literal["move", "adopt", "replace", "conflict", "link", "unlink", "blocked"]


@dataclass(frozen=True)
class Change:
    """One step that brings a tool's directory in line with the store."""

    kind: Kind
    path: Path  # in the tool's directory
    shared: Path  # the skill's place in the store

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def overrides_builtin(self) -> bool:
        """Whether sharing this skill would change what Pithy's own commands use."""
        return (
            self.kind in ("move", "adopt")
            and (BUILTIN_DIR / self.name).is_dir()
            and not self.shared.exists()
        )

    def __str__(self) -> str:
        path, shared = short(self.path), short(self.shared)
        return {
            "move": f"move {path} to {shared} and link it back",
            "adopt": f"link {shared} to {path}",
            "replace": f"replace {path} with a link to the identical {shared}",
            "conflict": f"{path} differs from {shared}",
            "link": f"link {path} to {shared}",
            "unlink": f"remove {path}, a link to a deleted skill",
            "blocked": f"{path} is in the way of sharing {self.name}",
        }[self.kind]


def short(path: Path) -> str:
    """Show a path relative to ~ when it is under the home directory."""
    home = Path.home()
    return f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)


def _snapshot(skill_dir: Path) -> dict[str, tuple[bool, bytes]]:
    """Map each file's relative path to whether it is executable and its content."""
    root = skill_dir.resolve()
    files = {}
    for parent, dirs, names in os.walk(root):
        links = [d for d in dirs if os.path.islink(os.path.join(parent, d))]
        for name in [*names, *links]:
            path = Path(parent, name)
            if name == ".DS_Store":
                continue
            rel = str(path.relative_to(root))
            if path.is_symlink():
                files[rel] = (False, b"link:" + os.readlink(path).encode())
            else:
                files[rel] = (os.access(path, os.X_OK), path.read_bytes())
    return files


def same_contents(a: Path, b: Path) -> bool:
    return _snapshot(a) == _snapshot(b)


def diff(change: Change) -> str:
    """Show how a tool's copy differs from the shared one."""
    # git exits 1 when the paths differ
    return subprocess.run(
        ["git", "diff", "--no-index", "--no-color", "--no-ext-diff", "--"]
        + [str(change.shared.resolve()), str(change.path.resolve())],
        capture_output=True,
        text=True,
        errors="replace",
    ).stdout


def plan(project: bool = False) -> list[Change]:
    """List what sync would do, in order. Changes nothing."""
    store = store_dir(project)
    # Where each skill's content is now; it is in the store once the plan has run
    have = {d.name: d for d in skill_dirs(store)}
    changes: list[Change] = []

    for tool in TOOLS:
        for directory in tool.dirs(project):
            if directory.resolve() == store.resolve():
                continue
            for path in skill_dirs(directory):
                shared = store / path.name
                current = have.get(path.name)
                if current is None:
                    if os.path.lexists(shared):
                        changes.append(Change("blocked", shared, shared))
                        continue
                    # Files the user keeps elsewhere are linked to, never moved
                    linked = path.is_symlink() or directory.is_symlink()
                    changes.append(Change("adopt" if linked else "move", path, shared))
                    have[path.name] = path
                elif not path.samefile(current):
                    same = same_contents(path, current)
                    changes.append(
                        Change("replace" if same else "conflict", path, shared)
                    )

    for directory in CLAUDE.dirs(project):
        if directory.resolve() == store.resolve():
            continue
        present = {d.name for d in skill_dirs(directory)}
        for name in sorted(have.keys() - present):
            path = directory / name
            stale = _is_stale_link(path, store)
            free = stale or not os.path.lexists(path)
            changes.append(Change("link" if free else "blocked", path, store / name))
        if directory.is_dir():
            for path in sorted(directory.iterdir()):
                if path.name not in have and _is_stale_link(path, store):
                    changes.append(Change("unlink", path, store / path.name))
    return changes


def _is_stale_link(path: Path, store: Path) -> bool:
    """Whether path is a broken symlink into the store."""
    return (
        path.is_symlink()
        and not path.exists()
        and path.resolve().parent == store.resolve()
    )


def _link(path: Path, target: Path, relative: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Relative links keep working when a project is cloned elsewhere
    path.symlink_to(
        os.path.relpath(target, path.parent.resolve()) if relative else target
    )


def _back_up(path: Path) -> Path:
    """Move a losing copy out of every tool's sight, and return where it went."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = Path.home() / ".agents" / "skills-backup" / f"{path.name}-{stamp}"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(path, backup)
    return backup


def apply(change: Change, project: bool = False) -> bool:
    """
    Carry out one planned change; returns False if it no longer applies.

    Conflicts and blocked paths are never applied: see resolve_conflict.
    """
    path, shared = change.path, change.shared
    if change.kind in ("move", "adopt"):
        if os.path.lexists(shared):
            return False
        shared.parent.mkdir(parents=True, exist_ok=True)
        if change.kind == "adopt":
            _link(shared, path.resolve(), project)
            return True
        shutil.move(path, shared)
        try:
            _link(path, shared, project)
        except OSError:
            shutil.move(shared, path)
            raise
        return True

    if change.kind == "unlink":
        path.unlink()
        return True

    # An earlier change this one relies on may have been declined
    if not (shared / "SKILL.md").is_file():
        return False
    if change.kind == "replace":
        if path.samefile(shared) or not same_contents(path, shared):
            return False
        if path.is_symlink():
            path.unlink()
        else:
            shutil.rmtree(path)
    elif change.kind == "link":
        if path.is_symlink() and not path.exists():
            path.unlink()
    else:
        return False
    _link(path, shared, project)
    return True


def resolve_conflict(change: Change, keep_shared: bool, project: bool = False) -> Path:
    """Keep one of two differing copies everywhere; returns the other's backup."""
    if keep_shared:
        backup = _back_up(change.path)
        _link(change.path, change.shared, project)
        return backup
    backup = _back_up(change.shared)
    linked = change.path.is_symlink() or change.path.parent.is_symlink()
    apply(Change("adopt" if linked else "move", change.path, change.shared), project)
    return backup


def check_available(name: str, project: bool = False) -> None:
    """Raise if any tool, or the store, already has a skill called name."""
    store = store_dir(project)
    if os.path.lexists(store / name):
        raise ValueError(f"Skill '{name}' already exists at {short(store / name)}")
    for tool in TOOLS:
        for directory in tool.dirs(project):
            path = directory / name
            if os.path.lexists(path) and not _is_stale_link(path, store):
                raise ValueError(
                    f"Skill '{name}' already exists at {short(path)}. "
                    "Run 'pithy skills sync' to share it."
                )


def link(name: str, project: bool = False) -> None:
    """Make one skill in the store visible to Claude Code."""
    for change in plan(project):
        if change.name == name and change.kind == "link":
            apply(change, project)


def status(project: bool = False) -> dict[str, dict[str, str]]:
    """Map each skill to what each tool sees: 'yes', 'no', or 'separate copy'."""
    store = store_dir(project)
    shared = {d.name: d for d in skill_dirs(store)}
    own = {
        tool.name: [d for parent in tool.dirs(project) for d in skill_dirs(parent)]
        for tool in TOOLS
    }
    names = shared.keys() | {d.name for dirs in own.values() for d in dirs}

    def state(tool: Tool, name: str) -> str:
        copies = [d for d in own[tool.name] if d.name == name]
        if any(name not in shared or not d.samefile(shared[name]) for d in copies):
            return "separate copy"
        return "yes" if copies or (tool.reads_store and name in shared) else "no"

    return {name: {t.name: state(t, name) for t in TOOLS} for name in sorted(names)}


def _reject_symlinks(skill_dir: Path) -> None:
    """Refuse a downloaded tree that can read files outside itself."""
    if skill_dir.is_symlink():
        raise ValueError(f"Downloaded skill '{skill_dir.name}' is a symlink")
    for parent, dirs, names in os.walk(skill_dir, followlinks=False):
        for name in [*dirs, *names]:
            path = Path(parent, name)
            if path.is_symlink():
                rel = path.relative_to(skill_dir)
                raise ValueError(
                    f"Downloaded skill '{skill_dir.name}' contains a symlink: {rel}"
                )


def download(
    source: str,
    skill: str | None,
    review: Callable[[Path], bool],
    *,
    everything: bool = False,
    project: bool = False,
) -> list[Path]:
    """
    Fetch skills with `gh skill install` and share those that review accepts.

    They are downloaded to a temporary directory, so no tool can load a skill before
    it has been reviewed.
    """
    if shutil.which("gh") is None:
        raise ValueError("Adding skills needs the GitHub CLI: https://cli.github.com")

    command = ["gh", "skill", "install"]
    if source.startswith((".", "/", "~")):
        command += [str(Path(source).expanduser()), "--from-local"]
    else:
        command.append(source)
    if skill:
        command.append(skill)
    if everything:
        command.append("--all")

    store = store_dir(project)
    added = []
    with tempfile.TemporaryDirectory() as tmp:
        # gh prompts for a skill itself when none is named
        if subprocess.run([*command, "--dir", tmp]).returncode != 0:
            raise ValueError("gh could not download the skill")
        found = sorted(p.parent for p in Path(tmp).rglob("SKILL.md"))
        found = [d for d in found if not any(p in found for p in d.parents)]
        if not found:
            raise ValueError("No skill was downloaded; name one, or use --all")
        for d in found:
            check_available(d.name, project)
            _reject_symlinks(d)
        accepted = [d for d in found if review(d)]
        for d in accepted:
            store.mkdir(parents=True, exist_ok=True)
            shutil.move(d, store / d.name)
            link(d.name, project)
            added.append(store / d.name)
    return added
