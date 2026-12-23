"""
Skills: Agent Skills-format instructions (https://agentskills.io).

A skill is a directory with a SKILL.md: YAML frontmatter (name, description)
followed by markdown instructions. Pithy sends the instructions as the system
prompt and the input (diff, files, stdin) as the user message. Nothing in a skill
is ever executed.

Skills are found in the directories listed in SOURCES, then in
pithy_cli/builtin_skills/.
"""

import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple

import yaml

from .git import repo_root
from .llm import ModelType, resolve_client

BUILTIN_DIR = Path(__file__).parent / "builtin_skills"

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
FRONTMATTER_RE = re.compile(
    r"\A---[ \t]*\n(.*?)^---[ \t]*(?:\n(.*))?\Z", re.DOTALL | re.MULTILINE
)

# Claude Code's !`command` and ```! blocks, and its argument/path placeholders
SHELL_RE = re.compile(r"(?:^|\s)!`[^`\n]+`|^\s*```!", re.MULTILINE)
PLACEHOLDER_RE = re.compile(r"\$ARGUMENTS\b|\$\{CLAUDE_\w+\}")
AGENT_FIELDS = ("allowed-tools", "arguments", "context", "hooks")


class Vendor(StrEnum):
    CLAUDE = "claude"
    CODEX = "codex"
    ANTIGRAVITY = "antigravity"


class Source(NamedTuple):
    """A skills directory: relative to the git root, or to ~ if it starts with ~."""

    path: str
    vendor: Vendor | None = None
    home_env: str | None = None  # variable that relocates the directory's parent
    legacy: bool = False  # still read, but new skills are not created here

    @property
    def user(self) -> bool:
        return self.path.startswith("~")

    def resolve(self, git_root: Path | None) -> Path | None:
        """Return the absolute directory, or None for a project outside a repo."""
        if not self.user:
            return git_root / self.path if git_root else None
        if self.home_env and (home := os.environ.get(self.home_env)):
            return Path(home).expanduser().absolute() / "skills"
        return Path.home() / self.path.removeprefix("~/")


# Highest precedence first. Codex and Antigravity use .agents/skills natively.
SOURCES = (
    Source(".agents/skills"),
    Source(".claude/skills", Vendor.CLAUDE),
    Source(".codex/skills", Vendor.CODEX, legacy=True),
    Source(".agent/skills", Vendor.ANTIGRAVITY, legacy=True),
    Source("~/.agents/skills"),
    Source("~/.claude/skills", Vendor.CLAUDE, "CLAUDE_CONFIG_DIR"),
    Source("~/.codex/skills", Vendor.CODEX, "CODEX_HOME", legacy=True),
    Source("~/.gemini/config/skills", Vendor.ANTIGRAVITY),
    Source("~/.gemini/antigravity/skills", Vendor.ANTIGRAVITY, legacy=True),
)


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str
    path: Path  # skill directory
    model_type: ModelType = ModelType.REGULAR
    problems: tuple[str, ...] = ()  # departures from the spec; harmless to Pithy
    unsupported: tuple[str, ...] = ()  # agent features Pithy cannot honour


@dataclass(frozen=True)
class Location:
    path: Path  # skill directory
    source: Source | None = None  # None for a built-in

    @property
    def label(self) -> str:
        """Where the skill lives, e.g. '.agents/skills' or '~/.claude/skills'."""
        if self.source is None:
            return "built-in"
        if not self.source.user:
            return self.source.path
        parent, home = self.path.parent, Path.home()
        if parent.is_relative_to(home):
            return f"~/{parent.relative_to(home)}"
        return str(parent)


def validate_name(name: object) -> None:
    """Enforce the spec: 1-64 chars, lowercase alphanumerics, single hyphens."""
    if not isinstance(name, str) or len(name) > 64 or not NAME_RE.match(name):
        raise ValueError(
            f"Invalid skill name {name!r}: use 1-64 lowercase letters, digits, "
            "and single hyphens (not at the start or end)"
        )


def parse_skill(skill_dir: Path) -> Skill:
    """
    Parse <skill_dir>/SKILL.md.

    Only the instructions and pithy-model matter for a run, so departures from the
    spec that other tools accept are reported in `problems` rather than raised.
    """
    skill_md = skill_dir / "SKILL.md"
    text = skill_md.read_text(encoding="utf-8-sig")
    problems: list[str] = []

    raw, body = "", text
    if match := FRONTMATTER_RE.match(text):
        raw, body = match.group(1), match.group(2) or ""
    else:
        problems.append("missing YAML frontmatter")
    body = body.strip()

    # Not skipped like other problems: it could hide a pithy-model setting
    try:
        meta = yaml.safe_load(raw) or {}
    except yaml.YAMLError as e:
        raise ValueError(f"{skill_md}: invalid YAML frontmatter: {e}") from e
    if not isinstance(meta, dict):
        raise ValueError(f"{skill_md}: frontmatter must be a YAML mapping")

    # The directory name is what Pithy uses; the spec says the two must match
    if (name := meta.get("name")) is None:
        problems.append("missing name")
    elif name != skill_dir.name:
        problems.append(f"name {name!r} should match directory '{skill_dir.name}'")

    description = meta.get("description")
    if not isinstance(description, str) or not description.strip():
        problems.append("missing description")
        description = next((s for line in body.splitlines() if (s := line.strip())), "")
    elif len(description.strip()) > 1024:
        problems.append("description is over 1024 characters")

    metadata = meta.get("metadata") or {}
    if not isinstance(metadata, dict):
        problems.append("metadata should be a YAML mapping")
        metadata = {}
    try:
        model_type = ModelType(metadata.get("pithy-model", "regular"))
    except ValueError as e:
        raise ValueError(f"{skill_md}: pithy-model must be 'regular' or 'fast'") from e

    return Skill(
        name=skill_dir.name,
        description=description.strip(),
        body=body,
        path=skill_dir,
        model_type=model_type,
        problems=tuple(problems),
        unsupported=_unsupported(skill_dir, meta, body),
    )


def _unsupported(skill_dir: Path, meta: dict, body: str) -> tuple[str, ...]:
    """List what a skill relies on that a single call without tools can't provide."""
    found = [field for field in AGENT_FIELDS if meta.get(field)]
    if SHELL_RE.search(body):
        found.append("shell injection")
    if PLACEHOLDER_RE.search(body):
        found.append("argument or path placeholders")
    if any(
        (f"{entry.name}/" if entry.is_dir() else entry.name) in body
        for entry in skill_dir.iterdir()
        if entry.name != "SKILL.md"
    ):
        found.append("bundled files")
    return tuple(found)


def _skill_dirs(parent: Path) -> list[Path]:
    """List skill directories in parent; unreadable or missing ones are skipped."""
    try:
        entries = sorted(parent.iterdir())
    except OSError:
        return []
    return [d for d in entries if os.path.isfile(d / "SKILL.md")]


def discover(git_root: Path | None = None) -> dict[str, list[Location]]:
    """
    Map each skill name to every copy found, the one Pithy uses first.

    A vendor skill never replaces a built-in: it was written for an agent with
    tools, and commands like the git hook depend on the built-in's behaviour.
    """
    root = git_root or repo_root()
    found: dict[str, list[Location]] = {}
    seen: set[tuple[str, Path]] = set()

    for source in SOURCES:
        directory = source.resolve(root)
        for d in _skill_dirs(directory) if directory else []:
            # The same skill can be reachable twice through symlinks
            key = (d.name, (d / "SKILL.md").resolve())
            if key not in seen:
                seen.add(key)
                found.setdefault(d.name, []).append(Location(d, source))

    for d in _skill_dirs(BUILTIN_DIR):
        copies = [*found.get(d.name, []), Location(d)]
        # Stable sort: vendor copies move after the built-in
        copies.sort(key=lambda c: bool(c.source and c.source.vendor))
        found[d.name] = copies

    return dict(sorted(found.items()))


def load_skill(name: str, git_root: Path | None = None) -> Skill:
    """Load the highest-precedence skill, warning if it needs agent features."""
    found = discover(git_root)
    if name not in found:
        raise ValueError(f"Skill '{name}' not found. Run 'pithy skills list'.")
    skill = parse_skill(found[name][0].path)
    if skill.unsupported:
        print(
            f"Warning: skill '{name}' ({skill.path}) uses features Pithy does not "
            f"support: {', '.join(skill.unsupported)}. Its text is sent as is.",
            file=sys.stderr,
        )
    return skill


def target_dir(
    user: bool = False, vendor: Vendor | None = None, git_root: Path | None = None
) -> Path:
    """
    Return the directory where new skills go; .agents/skills by default.

    A vendor without a current directory of its own at this level reads
    .agents/skills, so that is used.
    """
    level = [s for s in SOURCES if s.user == user and not s.legacy]
    source = next((s for s in level if s.vendor == vendor), level[0])
    directory = source.resolve(git_root or repo_root())
    if directory is None:
        raise ValueError("Not in a git repository (use --user for a user-level skill)")
    return directory


def new_skill(
    name: str,
    description: str = "",
    git_root: Path | None = None,
    *,
    user: bool = False,
    vendor: Vendor | None = None,
) -> Path:
    """Scaffold <target dir>/<name>/SKILL.md and return its path."""
    validate_name(name)
    description = description.strip()
    if len(description) > 1024:
        raise ValueError("Description must be at most 1024 characters")
    skill_dir = target_dir(user, vendor, git_root) / name
    if skill_dir.exists():
        raise ValueError(f"Skill '{name}' already exists at {skill_dir}")

    frontmatter = yaml.safe_dump(
        {
            "name": name,
            "description": description
            or "TODO: what this skill does and when to use it.",
        },
        sort_keys=False,
        allow_unicode=True,
    )
    skill_dir.mkdir(parents=True)
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text(
        f"---\n{frontmatter}---\n\n"
        "Write instructions for the model here. Input given to\n"
        f"`pithy skills run {name}` (files or stdin) is sent as the user message.\n",
        encoding="utf-8",
    )
    return skill_md


def edit_skill(
    name: str,
    git_root: Path | None = None,
    *,
    user: bool = False,
    vendor: Vendor | None = None,
) -> Path:
    """
    Return the SKILL.md to edit: the copy in use, wherever it lives.

    With user or vendor, only copies there are considered. A built-in is copied to
    the target directory first.
    """
    copies = discover(git_root).get(name, [])
    if not copies:
        raise ValueError(
            f"Skill '{name}' not found. Run 'pithy skills new {name}' to create it."
        )

    if not user and vendor is None:
        if copies[0].source:
            return copies[0].path / "SKILL.md"
        target = target_dir(git_root=git_root)
    else:
        target = target_dir(user, vendor, git_root)
        # Checked directly: discover() omits a directory that is only a symlink
        if (target / name / "SKILL.md").is_file():
            return target / name / "SKILL.md"
        for copy in copies:  # legacy vendor directories
            if copy.source and (copy.source.user, copy.source.vendor) == (user, vendor):
                return copy.path / "SKILL.md"

    builtin = BUILTIN_DIR / name
    if not builtin.is_dir():
        raise ValueError(
            f"Skill '{name}' is not in {target}; it is in "
            f"{', '.join(c.label for c in copies)}"
        )
    shutil.copytree(builtin, target / name)
    return target / name / "SKILL.md"


def format_file(label: str, content: str) -> str:
    """Format one input file for a user message."""
    return f"--- {label} ---\n{content}"


def run_skill(name: str, user_input: str, max_tokens: int = 8000) -> str:
    """Run a skill against input text and return the model's response."""
    skill = load_skill(name)
    client = resolve_client(skill.model_type)
    return client.complete(skill.body, user_input, max_tokens=max_tokens)


def open_in_editor(file_path: Path) -> int:
    """Open file in $EDITOR, $VISUAL, or vim. Returns editor exit code."""
    editor = os.environ.get("EDITOR") or os.environ.get("VISUAL") or "vim"
    return subprocess.run([*shlex.split(editor), str(file_path)]).returncode
