import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from textwrap import shorten
from typing import Any

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from . import ai_commit, config, git, keys, skill_sync, skills
from .llm import PROVIDERS
from .recap import run_recap
from .summarize import run_summarize

app = typer.Typer()
keys_app = typer.Typer()
ai_commit_app = typer.Typer()
skills_app = typer.Typer()
config_app = typer.Typer()

app.add_typer(keys_app, name="keys", help="API key management")
app.add_typer(ai_commit_app, name="ai-commit", help="AI-powered commit messages")
app.add_typer(skills_app, name="skills", help="Agent Skills management")
app.add_typer(config_app, name="config", help="Provider and model settings")

console = Console()


def _run(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run a command body, turning unexpected errors into 'Error: ...' + exit 1."""
    try:
        return fn(*args, **kwargs)
    except (typer.Exit, typer.Abort):
        raise
    except Exception as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from e


@app.command()
def summarize(
    path: str = typer.Argument(".", help="File or directory to summarize"),
    output: str | None = typer.Option(
        None, "--output", "-o", help="Write to file instead of stdout"
    ),
    exclude: list[str] = typer.Option(
        None, "--exclude", "-x", help="Glob patterns to exclude"
    ),
) -> None:
    """Summarize what a project is for: its goals, audience, and direction."""
    _run(run_summarize, path, output, exclude or [])


@app.command()
def recap(
    date: str = typer.Option(
        "today", "--date", "-d", help="today, yesterday, or YYYY-MM-DD"
    ),
    days: int = typer.Option(1, "--days", "-n", min=1, help="Days ending on --date"),
    exclude: list[str] = typer.Option(
        None, "--exclude", "-x", help="Projects or folders to leave out (globs)"
    ),
    output: str | None = typer.Option(
        None, "--output", "-o", help="Write to file instead of stdout"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print what would be sent, without calling a model"
    ),
) -> None:
    """Recap what you did with Claude Code and Codex."""
    _run(run_recap, date, days, exclude or [], output, dry_run)


# AI Commit commands


@ai_commit_app.command()
def install(
    force: bool = typer.Option(False, "--force", help="Replace an existing hook"),
) -> None:
    """Install git hook that drafts the message before your editor opens."""
    hook_path = _run(git.install_git_hook, force=force)
    console.print(f"[green]✅ Git hook installed at:[/green] {hook_path}")


@ai_commit_app.command()
def uninstall() -> None:
    """Uninstall git hook."""
    hook_path = _run(git.uninstall_git_hook)
    if hook_path:
        console.print(f"[green]✅ Git hook uninstalled:[/green] {hook_path}")
    else:
        console.print("[yellow]ℹ Pithy hook not found[/yellow]")


@ai_commit_app.command()
def hook(
    file: str = typer.Argument(..., help="Commit message file"),
    source: str | None = typer.Option(None, "--source", help="Commit source"),
) -> None:
    """Hook handler (internal use by git)."""
    ai_commit.run_hook(file, source)


@ai_commit_app.command()
def generate(
    titles: int = typer.Option(3, "--titles", "-n", help="Number of title options"),
    json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Print commit title options and a summary for staged changes."""
    _run(ai_commit.run_generate, titles, json)


# Key commands


@keys_app.command("set")
def keys_set(
    provider: str = typer.Argument(..., help="anthropic, openai, or together"),
    value: str | None = typer.Option(None, help="Key value (prompts if omitted)"),
) -> None:
    """Store a provider API key in the OS keychain."""
    _run(keys.set_key, provider, value)


@keys_app.command("remove")
def keys_remove(provider: str) -> None:
    """Remove a provider API key from the OS keychain."""
    _run(keys.remove_key, provider)


@keys_app.command("list")
def keys_list() -> None:
    """Show which providers have keys and where they come from."""
    status = _run(keys.key_status)
    console.print("\n[bold]Provider keys:[/bold]")
    for provider, where in status.items():
        mark = "[green]✓[/green]" if where else "[dim]✗[/dim]"
        console.print(
            f"  {mark} {provider}" + (f" [dim]({where})[/dim]" if where else "")
        )


# Config commands


@config_app.command("set")
def config_set(
    key: str = typer.Argument(
        ..., help="provider, <provider>.model, or <provider>.fast-model"
    ),
    value: str = typer.Argument(..., help="Provider name or model id"),
) -> None:
    """Save a setting, e.g. `pithy config set together.model <model id>`."""
    _run(config.set_value, key, value)
    console.print(f"✓ Set {key} = {value.strip()}")


@config_app.command("unset")
def config_unset(key: str) -> None:
    """Remove a setting so the default applies."""
    _run(config.unset, key)
    console.print(f"✓ Unset {key}")


@config_app.command("list")
def config_list() -> None:
    """Show the provider and models in effect, and where each comes from."""
    settings = _run(config.load)

    if provider := os.environ.get("PITHY_PROVIDER"):
        where = "env"
    elif provider := settings.get("provider"):
        where = "config"
    else:
        keyed = (name for name in PROVIDERS if keys.get_key(name))
        provider = _run(next, keyed, None) or "none (no API keys found)"
        where = "first provider with a key"
    console.print(f"\n[bold]Provider:[/bold] {provider} [dim]({where})[/dim]")
    if model := os.environ.get("PITHY_MODEL"):
        console.print(f"[bold]Model:[/bold] {model} [dim](env, overrides both)[/dim]")

    table = Table("Provider", "Model", "Fast model")
    for name, spec in PROVIDERS.items():
        saved = settings.get(name, {})
        cells = [
            f"{saved[k]} [dim](config)[/dim]"
            if k in saved
            else f"{default} [dim](default)[/dim]"
            for k, default in (("model", spec.regular), ("fast-model", spec.fast))
        ]
        table.add_row(name, *cells)
    console.print(table)
    console.print(f"[dim]Config file: {config.config_path()}[/dim]")


# Skills commands


ProjectOption = typer.Option(
    False, "--project", "-p", help="Use this repo's skills instead of your own"
)


def _printable(text: str) -> str:
    """Make control and invisible characters in downloaded text visible."""
    return "".join(c if c.isprintable() or c in "\n\t" else "\ufffd" for c in text)


@skills_app.command("list")
def skills_list() -> None:
    """List the skills Pithy can run and where each comes from."""
    table = Table("Name", "Source", "Description")
    for name, copies in _run(skills.discover).items():
        for copy in copies:
            if copy is not copies[0]:
                note = f"[dim]not used: {escape(copies[0].label)} wins[/dim]"
                table.add_row(f"[dim]{escape(name)}[/dim]", escape(copy.label), note)
                continue
            try:
                skill = skills.parse_skill(copy.path)
                text = escape(shorten(skill.description, 120, placeholder="..."))
                if skill.unsupported:
                    needs = ", ".join(skill.unsupported)
                    text += f"\n[yellow]unsupported: {needs}[/yellow]"
            except Exception as e:
                text = f"[red]invalid: {escape(str(e))}[/red]"
            table.add_row(escape(name), escape(copy.label), text)
    console.print(table)


@skills_app.command("status")
def skills_status() -> None:
    """Show which skills Claude Code, Codex, and Antigravity can each see."""
    colors = {"yes": "green", "no": "red", "separate copy": "yellow"}
    table = Table("Skill", "Level", *(tool.name for tool in skill_sync.TOOLS))
    levels = [("user", False)] + ([("project", True)] if git.repo_root() else [])
    pending = []
    for label, project in levels:
        for name, states in _run(skill_sync.status, project).items():
            cells = [f"[{colors[s]}]{s}[/{colors[s]}]" for s in states.values()]
            table.add_row(escape(name), label, *cells)
        if changes := _run(skill_sync.plan, project):
            flag = " --project" if project else ""
            pending.append(f"pithy skills sync{flag}  ({len(changes)} to fix)")
    console.print(table)
    if pending:
        console.print("Not fully shared. Run:", style="yellow")
        for command in pending:
            console.print(f"  {command}", markup=False, highlight=False)


@skills_app.command("sync")
def skills_sync(
    project: bool = ProjectOption,
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Only show the plan"),
) -> None:
    """Share every skill with every tool, keeping one copy in .agents/skills/."""
    changes = _run(skill_sync.plan, project)
    if dry_run:
        for change in changes:
            console.print(f"• {change}", markup=False, highlight=False)
    unresolved = 0
    for change in [] if dry_run else changes:
        if _run(_sync_one, change, project):
            console.print(f"✓ {change}", markup=False, highlight=False)
        else:
            console.print(f"⚠️  Skipped: {change}", style="yellow", markup=False)
            unresolved += 1
    if not changes:
        console.print("✓ Every skill is already shared", style="green")
    if unresolved:
        raise typer.Exit(1)


def _sync_one(change: skill_sync.Change, project: bool) -> bool:
    """Apply a change, asking first where a person has to decide."""
    if change.kind == "conflict":
        if not _interactive() or not change.shared.exists():
            return False
        typer.echo(f"\n{change}\n{_printable(skill_sync.diff(change))}")
        choice = typer.prompt(
            f"Keep which? [s]hared (-), [o]ther in {change.path.parent} (+), or skip",
            default="skip",
        ).lower()
        if choice not in ("s", "shared", "o", "other"):
            return False
        backup = skill_sync.resolve_conflict(change, choice[0] == "s", project)
        console.print(f"  Backed up the other copy to {backup}", markup=False)
        return True
    if change.overrides_builtin and not (
        _interactive()
        and typer.confirm(
            f"Sharing '{change.name}' also replaces Pithy's built-in skill of that "
            "name, which its own commands use. Share it?"
        )
    ):
        return False
    return skill_sync.apply(change, project)


def _interactive() -> bool:
    return sys.stdin.isatty()


@skills_app.command("add")
def skills_add(
    source: str = typer.Argument(..., help="GitHub OWNER/REPO, or a local ./path"),
    skill: str = typer.Argument(None, help="Skill name (default: choose from a list)"),
    everything: bool = typer.Option(False, "--all", help="Add every skill in it"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the review prompt"),
    project: bool = ProjectOption,
) -> None:
    """Download skills, review them, and share them with every tool."""
    if not yes and not _interactive():
        typer.echo("Error: reviewing needs a terminal; pass --yes to skip", err=True)
        raise typer.Exit(1)

    def review(skill_dir: Path) -> bool:
        return _review(skill_dir, yes)

    added = _run(
        skill_sync.download,
        source,
        skill,
        review,
        everything=everything,
        project=project,
    )
    for path in added:
        console.print(f"✓ Added {skill_sync.short(path)}", style="green", markup=False)


def _review(skill_dir: Path, yes: bool) -> bool:
    """Show what a downloaded skill contains and ask whether to keep it."""
    skill = skills.parse_skill(skill_dir)
    files = sorted(
        str(p.relative_to(skill_dir)) for p in skill_dir.rglob("*") if not p.is_dir()
    )
    typer.echo(f"\n{_printable(skill.name)}: {_printable(skill.description)}")
    typer.echo(f"Files: {_printable(', '.join(files))}")
    if (skills.BUILTIN_DIR / skill.name).is_dir():
        typer.echo("Replaces Pithy's built-in skill, which its own commands use.")
        if yes:
            if not _interactive():
                typer.echo(
                    "Error: replacing a built-in skill needs a terminal", err=True
                )
                raise typer.Exit(1)
            if not typer.confirm(
                f"Replace Pithy's built-in '{skill.name}' skill?", default=False
            ):
                return False
    while not yes:
        choice = typer.prompt("Add it to every tool? [y]es, [n]o, [v]iew", default="n")
        if choice.lower() in ("v", "view"):
            text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
            typer.echo_via_pager(_printable(text))
            continue
        return choice.lower() in ("y", "yes")
    return True


@skills_app.command("new")
def skills_new(
    name: str = typer.Argument(..., help="Skill name (lowercase, hyphens)"),
    description: str = typer.Option(
        "", "--description", "-d", help="What the skill does and when to use it"
    ),
    project: bool = ProjectOption,
) -> None:
    """Create a skill, share it with every tool, and open it in your editor."""
    _run(skills.validate_name, name)
    if (skills.BUILTIN_DIR / name).is_dir():
        typer.echo(
            f"Error: '{name}' is a built-in skill. "
            f"Run 'pithy skills edit{' --project' if project else ''} {name}' "
            "to customize it.",
            err=True,
        )
        raise typer.Exit(1)
    _run(skill_sync.check_available, name, project)
    skill_md = _run(skills.new_skill, name, description, project=project)
    try:
        _run(skill_sync.link, name, project)
    except typer.Exit:
        shutil.rmtree(skill_md.parent)
        raise
    console.print(f"📝 Created {skill_md}")
    _edit_and_validate(skill_md)


@skills_app.command("edit")
def skills_edit(name: str, project: bool = ProjectOption) -> None:
    """Edit the copy of a skill in use (a built-in is copied to your skills first)."""
    skill_md = _run(skills.edit_skill, name, project=project)
    in_project = not skill_md.is_relative_to(skills.store_dir())
    _run(skill_sync.link, name, in_project)
    console.print(f"📝 Editing {skill_md}")
    _edit_and_validate(skill_md)


@skills_app.command("run")
def skills_run(
    name: str,
    paths: list[Path] = typer.Argument(None, help="Input files (default: stdin)"),
) -> None:
    """Run a skill on files or stdin and print the result."""
    if paths:
        user_input = _run(
            lambda: "\n\n".join(
                skills.format_file(str(p), p.read_text(encoding="utf-8")) for p in paths
            )
        )
    elif not sys.stdin.isatty():
        user_input = sys.stdin.read()
    else:
        typer.echo("Error: provide input files or pipe input on stdin", err=True)
        raise typer.Exit(1)

    typer.echo(_run(skills.run_skill, name, user_input))


def _edit_and_validate(skill_md: Path) -> None:
    exit_code = _run(skills.open_in_editor, skill_md)
    if exit_code != 0:
        typer.echo(f"Error: editor exited with code {exit_code}", err=True)
        raise typer.Exit(1)
    try:
        skill = skills.parse_skill(skill_md.parent)
    except (OSError, ValueError) as e:
        console.print(f"⚠️  {e}", style="yellow", markup=False)
        return
    for problem in skill.problems:
        console.print(f"⚠️  {problem}", style="yellow", markup=False)
    if skill.unsupported:
        needs = ", ".join(skill.unsupported)
        console.print(f"⚠️  Not supported by Pithy: {needs}", style="yellow")
    used = _run(skills.discover)[skill.name][0]
    if not used.path.samefile(skill.path):
        console.print(f"⚠️  Not used: {used.label} wins", style="yellow", markup=False)
    console.print(f"✨ Skill '{skill.name}' saved.", style="green")


if __name__ == "__main__":
    app()
