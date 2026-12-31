"""Project summary: one LLM call over a path's most goal-bearing files."""

import fnmatch
from pathlib import Path, PurePath

import typer

from .git import get_recent_subjects, git, require_root
from .llm import resolve_client
from .redact import is_secret_file, redact
from .skills import format_file, load_skill

DEFAULT_EXCLUDES = ["*.lock", "*.min.*", "package-lock.json"]

MAX_CHARS = 60_000  # all file contents
MAX_FILE_CHARS = 10_000  # each file, unless there are few enough to share MAX_CHARS
MAX_LIST_CHARS = 10_000  # the file list
MAX_READ_BYTES = 1_000_000  # larger files are listed but not read

MANIFESTS = {
    "pyproject.toml",
    "setup.cfg",
    "setup.py",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "composer.json",
}
DOC_SUFFIXES = {".md", ".mdx", ".rst", ".adoc"}


def list_files(
    target: Path, excludes: list[str]
) -> tuple[Path, list[Path], list[Path]]:
    """
    List tracked and untracked-but-not-ignored files under target.

    Symlinks are withheld along with likely secret files: they can point outside
    the repo or at ignored files, and an in-repo target is listed in its own right.

    Returns:
        Tuple of (git root, files most relevant to goals first, withheld files)
    """
    root = require_root().resolve()
    output = git(
        "ls-files",
        "-z",
        "--cached",
        "--others",
        "--exclude-standard",
        "--",
        str(target),
        cwd=root,
    )
    patterns = excludes + DEFAULT_EXCLUDES

    files = []
    withheld = []
    for rel in sorted(set(filter(None, output.split("\0")))):
        path = root / rel
        if any(_excluded(rel, pat) for pat in patterns):
            continue
        # Classify symlinks first: is_file() follows them, so a dangling link or a
        # link to a directory would otherwise be skipped with no report.
        if path.is_symlink() or is_secret_file(PurePath(rel)) or path.resolve() != path:
            withheld.append(path)
        elif path.is_file():
            files.append(path)

    base = target if target.is_dir() else root
    files.sort(key=lambda f: _rank(f.relative_to(base)))
    return root, files, withheld


def _excluded(rel: str, pattern: str) -> bool:
    """Match a glob against the path or filename; 'dir/' matches a directory anywhere."""
    if pattern.endswith("/"):
        return f"/{pattern}" in f"/{rel}"
    return fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(Path(rel).name, pattern)


def _rank(rel: PurePath) -> tuple[int, int]:
    """Sort key: how much a file says about goals, then how deep it is."""
    if rel.name.startswith("LICENSE") or any(
        part.startswith((".", "test")) for part in rel.parts
    ):
        tier = 4
    elif rel.name.upper().startswith("README"):
        tier = 0
    elif rel.name in MANIFESTS:
        tier = 1
    elif rel.suffix in DOC_SUFFIXES:
        tier = 2
    else:
        tier = 3
    return tier, len(rel.parts)


def _read_text(path: Path) -> str:
    """Read a whole text file; empty if it is binary, unreadable, or very large."""
    try:
        if path.stat().st_size > MAX_READ_BYTES:
            return ""
        data = path.read_bytes()
    except OSError:
        return ""
    return "" if b"\0" in data else data.decode("utf-8", errors="replace")


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[:limit]}\n[truncated]"


def build_context(
    root: Path, files: list[Path], subjects: list[str]
) -> tuple[str, list[str]]:
    """
    File list and commit subjects, then file contents in order up to MAX_CHARS.

    Text is always redacted before it is truncated, so a cut cannot leave part of
    a secret that no longer matches.

    Returns:
        Tuple of (context, labels of the parts that had secrets redacted)
    """
    redacted = []

    def clean(label: str, text: str, limit: int) -> str:
        text, found = redact(text)
        if found:
            redacted.append(label)
        return _truncate(text, limit)

    rel_paths = [f.relative_to(root).as_posix() for f in files]
    listing = "\n".join(f"- {p}" for p in rel_paths)
    parts = ["Files:\n" + clean("file list", listing, MAX_LIST_CHARS)]
    if subjects:
        log = "\n".join(f"- {s}" for s in subjects)
        parts.append(
            "Recent commits:\n" + clean("commit subjects", log, MAX_LIST_CHARS)
        )

    per_file = max(MAX_FILE_CHARS, MAX_CHARS // max(len(files), 1))
    remaining = MAX_CHARS
    for path, rel in zip(files, rel_paths, strict=True):
        if remaining <= 0:
            break
        content = _read_text(path)
        if not content.strip():
            continue
        content = clean(rel, content, min(per_file, remaining))
        parts.append(format_file(rel, content))
        remaining -= len(content)

    return "\n\n".join(parts), redacted


def run_summarize(
    target: str = ".",
    output: str | None = None,
    excludes: list[str] | None = None,
) -> None:
    """Write a short markdown summary of target's goals to stdout or a file."""
    given = Path(target)
    if given.is_symlink():
        raise ValueError(f"Symlinks are not followed: {target}")
    src_path = given.resolve()
    if not src_path.exists():
        raise ValueError(f"Path not found: {src_path}")

    root, files, withheld = list_files(src_path, excludes or [])
    if withheld:
        names = ", ".join(f.relative_to(root).as_posix() for f in withheld)
        typer.echo(f"Withheld (likely secrets or symlinks): {names}", err=True)
    if not files:
        raise ValueError(f"No files to summarize under {src_path}")

    skill = load_skill("repo-overview")
    client = resolve_client(skill.model_type)
    rel_target = src_path.relative_to(root).as_posix()
    # Commit subjects describe the whole repo, so they would mislead for a part of it
    subjects = get_recent_subjects(20) if src_path == root else []
    context, redacted = build_context(root, files, subjects)
    if redacted:
        typer.echo(f"Redacted likely secrets in: {', '.join(redacted)}", err=True)

    typer.echo(f"Summarizing {rel_target} ({len(files)} files)...", err=True)
    summary = client.complete(
        skill.body, f"Path: {rel_target}\n\n{context}", max_tokens=8000
    ).strip()

    if output:
        Path(output).write_text(summary + "\n", encoding="utf-8")
        typer.echo(f"✓ Wrote {output}", err=True)
    else:
        typer.echo(summary)
