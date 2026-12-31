"""Recap of recent coding-agent sessions, in one LLM call."""

import os
from datetime import date, datetime, time, timedelta
from fnmatch import fnmatchcase
from pathlib import Path

import typer

from .llm import resolve_client
from .redact import redact
from .skills import load_skill
from .transcripts import Session, read_sessions

EXCLUDE_VAR = "PITHY_RECAP_EXCLUDE"

MAX_CHARS = 200_000  # the user message, including the period line
MAX_MESSAGE_CHARS = 2_000  # each message; lowered to fit a busy period in MAX_CHARS
MIN_MESSAGE_CHARS = 250


def parse_date(value: str) -> date:
    today = date.today()
    if value == "today":
        return today
    if value == "yesterday":
        return today - timedelta(days=1)
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(
            f"Invalid date '{value}'. Use today, yesterday, or YYYY-MM-DD"
        ) from None


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time.min).astimezone()


def project_root(cwd: Path) -> Path:
    """The main checkout that cwd belongs to, or cwd itself outside a repository."""
    parts = cwd.parts
    for i in range(len(parts) - 1):  # these worktrees are often deleted afterwards
        if parts[i : i + 2] == (".claude", "worktrees"):
            cwd = Path(*parts[:i])
            break
    for directory in (cwd, *cwd.parents):
        git = directory / ".git"
        if git.is_dir():
            return directory
        if git.is_file():
            # In a worktree this is "gitdir: <main checkout>/.git/worktrees/<name>"
            try:
                target = Path(git.read_text(encoding="utf-8").partition(":")[2].strip())
            except (OSError, UnicodeDecodeError):
                return directory
            if target.parent.name == "worktrees" and target.parents[1].name == ".git":
                return target.parents[2]
            return directory
    return cwd


def short(path: Path) -> str:
    """Path with the home directory as ~."""
    home = Path.home()
    if path == home:
        return "~"
    return f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)


def is_excluded(path: Path, patterns: list[str]) -> bool:
    """Match globs against the whole path, a path suffix, or any folder in it."""
    raw = str(path)
    shortened = short(path)
    names = [raw, shortened, *path.parts]
    for text in (raw, shortened):
        parts = Path(text).parts
        names.extend("/".join(parts[i:]) for i in range(len(parts)))
    names = [name.lower() for name in names]
    return any(
        fnmatchcase(name, pattern.rstrip("/").lower())
        or fnmatchcase(name, f"{pattern.rstrip('/').lower()}/*")
        for name in names
        for pattern in patterns
    )


def group_by_project(
    sessions: list[Session], excludes: list[str]
) -> tuple[dict[str, list[Session]], int]:
    """
    Group sessions by the project they began in.

    A session is left out if any directory it worked in is excluded, since its text
    can then be about that directory.

    Returns:
        Tuple of (sessions by project, number of sessions left out)
    """
    projects: dict[str, list[Session]] = {}
    left_out = 0
    for session in sessions:
        roots = [project_root(d) for d in session.dirs]
        if any(is_excluded(p, excludes) for p in [*roots, *session.dirs]):
            left_out += 1
            continue
        name = short(roots[0]) if roots else "unknown project"
        projects.setdefault(name, []).append(session)
    return projects, left_out


def build_context(
    projects: dict[str, list[Session]], reserved: int = 0
) -> tuple[str, bool]:
    """
    All messages by project, each cut to a length that fits them in MAX_CHARS.

    `reserved` is the length of text added around the context, such as the period
    line, so the user message stays within MAX_CHARS.

    Text is redacted before it is cut, so a cut cannot leave part of a secret that
    no longer matches.

    Returns:
        Tuple of (context, whether any secrets were redacted)
    """
    redacted = False
    blocks: list[tuple[str, list[str]]] = []  # heading, then its messages
    for name, sessions in projects.items():
        name, found = redact(name)
        redacted |= found
        for i, session in enumerate(sessions):
            texts = []
            for message in session.messages:
                text, found = redact(message.text)
                redacted |= found
                texts.append(f"{'User' if message.from_user else 'Agent'}: {text}")
            first, last = (
                session.messages[j].time.astimezone().strftime("%a %H:%M")
                for j in (0, -1)
            )
            heading = f"## {session.tool} session, {first} to {last}"
            blocks.append(
                (f"# Project: {name}\n\n{heading}" if i == 0 else heading, texts)
            )

    limit = MAX_MESSAGE_CHARS
    while True:
        context = "\n\n".join(
            part
            for heading, texts in blocks
            for part in (heading, *(_truncate(t, limit) for t in texts))
        )
        if len(context) + reserved <= MAX_CHARS:
            return context, redacted
        if limit <= MIN_MESSAGE_CHARS:
            raise ValueError(
                "Too much activity for one recap; use fewer --days or --exclude projects"
            )
        limit = max(limit // 2, MIN_MESSAGE_CHARS)


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[:limit]} [cut]"


def run_recap(
    day: str = "today",
    days: int = 1,
    excludes: list[str] | None = None,
    output: str | None = None,
    dry_run: bool = False,
) -> None:
    """Write a recap of the days ending on `day` to stdout or a file."""
    last = parse_date(day)
    first = last - timedelta(days=days - 1)
    period = f"{first:%A %Y-%m-%d}" + (f" to {last:%A %Y-%m-%d}" if days > 1 else "")

    # Added to, not replaced by, --exclude: dropping one would send private work
    saved = os.environ.get(EXCLUDE_VAR, "").split(",")
    patterns = [p.strip() for p in [*(excludes or []), *saved] if p.strip()]

    sessions = read_sessions(_midnight(first), _midnight(last + timedelta(days=1)))
    projects, left_out = group_by_project(sessions, patterns)
    if left_out:
        typer.echo(f"Excluded {left_out} session(s)", err=True)
    if not projects:
        typer.echo(f"No Claude Code or Codex sessions to recap for {period}", err=True)
        return

    prefix = f"Period: {period}\n\n"
    context, redacted = build_context(projects, reserved=len(prefix))
    if redacted:
        typer.echo("Redacted likely secrets", err=True)
    prompt = prefix + context
    count = sum(len(s) for s in projects.values())
    names = ", ".join(redact(name)[0] for name in projects)
    typer.echo(
        f"{count} session(s), {len(prompt):,} characters, in: {names}",
        err=True,
    )

    if dry_run:
        text = prompt
    else:
        skill = load_skill("daily-recap")
        client = resolve_client(skill.model_type)
        text = client.complete(skill.body, prompt, max_tokens=8000).strip()

    if output:
        Path(output).write_text(text + "\n", encoding="utf-8")
        typer.echo(f"✓ Wrote {output}", err=True)
    else:
        typer.echo(text)
