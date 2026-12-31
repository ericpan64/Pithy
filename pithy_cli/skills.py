"""
Skills: Agent Skills-format instructions (https://agentskills.io).

A skill is a directory with a SKILL.md: YAML frontmatter (name, description)
followed by markdown instructions. Pithy sends the instructions as the system
prompt and the input (diff, files, stdin) as the user message. Nothing in a skill
is ever executed.

Skills are read from .agents/skills/ in the project, then ~/.agents/skills/, then
pithy_cli/builtin_skills/. skill_sync.py shares the first two with other tools.
"""

import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

from .git import repo_root
from .llm import ModelType, resolve_client

BUILTIN_DIR = Path(__file__).parent / "builtin_skills"
STORE = Path(".agents") / "skills"  # relative to the git root or home directory

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
FRONTMATTER_RE = re.compile(
    r"\A---[ \t]*\n(.*?)^---[ \t]*(?:\n(.*))?\Z", re.DOTALL | re.MULTILINE
)

# Claude Code's !`command` and ```! blocks, and its argument/path placeholders
SHELL_RE = re.compile(r"(?:^|\s)!`[^`\n]+`|^\s*```!", re.MULTILINE)
PLACEHOLDER_RE = re.compile(r"\$ARGUMENTS\b|\$[0-9]+\b|\$\{CLAUDE_\w+\}")
AGENT_FIELDS = ("allowed-tools", "arguments", "context", "hooks")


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
    label: str  # ".agents/skills", "~/.agents/skills", or "built-in"


def store_dir(project: bool = False, git_root: Path | None = None) -> Path:
    """Return the shared skills directory: the user's, or the project's."""
    if not project:
        return Path.home() / STORE
    root = git_root or repo_root()
    if root is None:
        raise ValueError("Not in a git repository")
    return root / STORE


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


def skill_dirs(parent: Path) -> list[Path]:
    """List skill directories in parent; hidden or unreadable ones are skipped."""
    try:
        entries = sorted(parent.iterdir())
    except OSError:
        return []
    return [
        d
        for d in entries
        if not d.name.startswith(".") and os.path.isfile(d / "SKILL.md")
    ]


def discover(git_root: Path | None = None) -> dict[str, list[Location]]:
    """Map each skill name to every copy Pithy can read, the one it uses first."""
    root = git_root or repo_root()
    parents = [(Path.home() / STORE, f"~/{STORE}"), (BUILTIN_DIR, "built-in")]
    if root:
        parents.insert(0, (root / STORE, str(STORE)))

    found: dict[str, list[Location]] = {}
    seen: set[tuple[str, Path]] = set()
    for parent, label in parents:
        for d in skill_dirs(parent):
            key = (d.name, (d / "SKILL.md").resolve())
            if key in seen:
                continue
            seen.add(key)
            found.setdefault(d.name, []).append(Location(d, label))
    return dict(sorted(found.items()))


def load_skill(name: str, git_root: Path | None = None) -> Skill:
    """Load the highest-precedence skill, warning if it needs agent features."""
    found = discover(git_root)
    if name not in found:
        raise ValueError(
            f"Skill '{name}' not found. Run 'pithy skills list' to see what is "
            "available, or 'pithy skills sync' if another tool has it."
        )
    skill = parse_skill(found[name][0].path)
    if skill.unsupported:
        print(
            f"Warning: skill '{name}' ({skill.path}) uses features Pithy does not "
            f"support: {', '.join(skill.unsupported)}. Its text is sent as is.",
            file=sys.stderr,
        )
    return skill


def new_skill(
    name: str,
    description: str = "",
    git_root: Path | None = None,
    *,
    project: bool = False,
) -> Path:
    """Scaffold <store>/<name>/SKILL.md and return its path."""
    validate_name(name)
    description = description.strip()
    if len(description) > 1024:
        raise ValueError("Description must be at most 1024 characters")
    skill_dir = store_dir(project, git_root) / name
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
    name: str, git_root: Path | None = None, *, project: bool = False
) -> Path:
    """
    Return the SKILL.md to edit: the copy in use, or with project the project's.

    A built-in is copied to the store first.
    """
    copies = discover(git_root).get(name, [])
    if not copies:
        raise ValueError(
            f"Skill '{name}' not found. Run 'pithy skills new {name}' to create it, "
            "or 'pithy skills sync' if another tool has it."
        )
    if copies[0].label == str(STORE) or (not project and copies[0].label != "built-in"):
        return copies[0].path / "SKILL.md"

    builtin = BUILTIN_DIR / name
    if not builtin.is_dir():
        raise ValueError(f"Skill '{name}' is not in this project's {STORE}")
    target = store_dir(project, git_root) / name
    shutil.copytree(builtin, target)
    return target / "SKILL.md"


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
