import os
import sys
from collections.abc import Callable
from pathlib import Path
from textwrap import shorten
from typing import Any

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from . import ai_commit, config, git, keys, skills
from .llm import PROVIDERS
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
        None, "--output", "-o", help="Write to file (e.g. AGENTS.md)"
    ),
    exclude: list[str] = typer.Option(
        None, "--exclude", "-x", help="Glob patterns to exclude"
    ),
    max_chars: int = typer.Option(
        400_000, "--max-chars", help="Budget for file contents sent to the model"
    ),
) -> None:
    """Generate a markdown overview of a codebase."""
    _run(run_summarize, path, output, exclude or [], max_chars)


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


UserOption = typer.Option(False, "--user", "-u", help="Use the user-level directory")
VendorOption = typer.Option(
    None, "--vendor", help="Use this tool's directory instead of .agents/skills"
)


@skills_app.command("list")
def skills_list() -> None:
    """List skills and where each comes from; the first of a name is used."""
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


@skills_app.command("new")
def skills_new(
    name: str = typer.Argument(..., help="Skill name (lowercase, hyphens)"),
    description: str = typer.Option(
        "", "--description", "-d", help="What the skill does and when to use it"
    ),
    user: bool = UserOption,
    vendor: skills.Vendor | None = VendorOption,
) -> None:
    """Create a skill (in .agents/skills/ by default) and open it in your editor."""
    skill_md = _run(skills.new_skill, name, description, user=user, vendor=vendor)
    console.print(f"📝 Created {skill_md}")
    _edit_and_validate(skill_md)


@skills_app.command("edit")
def skills_edit(
    name: str,
    user: bool = UserOption,
    vendor: skills.Vendor | None = VendorOption,
) -> None:
    """Edit a skill where it lives (a built-in is copied to .agents/skills/ first)."""
    skill_md = _run(skills.edit_skill, name, user=user, vendor=vendor)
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
