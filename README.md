# Pithy
Your pithy python pair programmer

## Dependencies
- uv
- Python version >=3.12
- pipx

## Development Setup

```bash
# Install dev dependencies
uv sync --extra dev

# Install pre-commit hooks
uv run pre-commit install

# Run hooks manually on all files (optional)
uv run pre-commit run --all-files
```

### Pre-commit Hooks

This project uses pre-commit hooks for code quality:

- **File linting**: trailing whitespace, end-of-file fixes, YAML/TOML validation
- **Ruff**: Python linting and formatting
- **Mypy**: Static type checking

Hooks run automatically on `git commit`. To skip hooks temporarily:
```bash
git commit --no-verify -m "your message"
```

## Build steps
- `uv build`
- `pipx install .`

## Features

### API keys

Pithy supports Anthropic, OpenAI, and Together AI. Keys are read from the
provider's environment variable first (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`,
`TOGETHER_API_KEY`), then from the OS keychain (macOS Keychain, Windows
Credential Manager, or Secret Service on Linux).

```bash
pithy keys set anthropic      # or: openai, together
pithy keys list               # which providers have keys, and where from
pithy keys remove anthropic
```

The first provider with a key is used, in the order anthropic, openai, together.

### Models

Each provider has a regular model and a fast model (used by skills with
`pithy-model: fast`). Save a provider and per-provider models with `pithy config`:

```bash
pithy config set provider together                    # always use Together
pithy config set together.model moonshotai/Kimi-K3    # regular model
pithy config set together.fast-model Qwen/Qwen3.5-9B  # fast model
pithy config list                                     # what's in effect, and from where
pithy config unset together.model                     # back to the default
```

Settings live in `~/.config/pithy/config.toml` (or `$XDG_CONFIG_HOME/pithy/`,
or the path in `$PITHY_CONFIG`), so they also apply to the git hook.
Environment variables win over the file: `PITHY_PROVIDER=<provider>` and
`PITHY_MODEL=<model id>` (which replaces both the regular and fast model).

Options tuned for the built-in models, such as OpenAI's `reasoning_effort`,
are not sent with a custom model.

### AI commit messages

One structured LLM call turns your staged diff into a conventional-commit title
and a bulleted summary, matching the style of your recent commits.

With the hook installed, `git commit` drafts the message and then opens your
editor on it as usual, so you review and edit it there. Commits that already have
a message (`-m`, merges, amends) are left alone, and errors never block a commit.

```bash
pithy ai-commit install            # prepare-commit-msg hook (works in subdirs and worktrees)
pithy ai-commit install --force    # replace an existing non-Pithy hook
pithy ai-commit generate -n 3      # print 3 title options and a summary
pithy ai-commit generate --json    # same, as JSON
pithy ai-commit uninstall
```

Customize the instructions with `pithy skills edit commit-message`.

### Project summary

`pithy summarize` makes one model call and returns a short markdown summary of a
project's goals: what it is for, who it serves, what it can do, and where it is
heading. It stays away from code specifics, and says so when the intent is unclear.

```bash
pithy summarize                      # whole repo, printed to stdout
pithy summarize src/ -o SUMMARY.md   # one directory or file, written to a file
pithy summarize . -x "drafts/*"      # exclude globs (repeatable)
```

The model gets the file list, recent commit subjects (whole repo only), and up to
60,000 characters of file contents: READMEs first, then package manifests, other
docs, and source; `*.lock`, `*.min.*`, and `package-lock.json` are skipped. Files
are tracked and untracked ones, minus anything gitignored.

Likely secrets are kept back, with a note on stderr naming the files:

- Files such as `.env`, `*.pem`, `*.key`, SSH keys, `.netrc`, `.npmrc`, and
  credentials JSON are not sent. Templates like `.env.example` are.
- Private key blocks, well-known token formats (AWS, GitHub, Anthropic, OpenAI,
  Slack, and others), and passwords in URLs are replaced with `[REDACTED]`.
- Symlinks are not followed.

This is a best-effort filter for common names and formats, so it will miss some
secrets. Use `-x` for anything else that must stay private; `.gitignore` only
excludes untracked files.

### Daily recap

`pithy recap` reads your local Claude Code and Codex sessions and makes one call to
the fast model for a short summary by project: what you asked for, what got done,
and what is still open.

```bash
pithy recap                       # today so far
pithy recap --date yesterday      # or a date, like 2026-01-31
pithy recap --days 7 -o WEEK.md   # the last 7 days, written to a file
pithy recap --dry-run             # print what would be sent, without calling a model
pithy recap -x clientco -x "~/work/*"  # leave out projects or folders (repeatable)
```

The model gets the period, each project's root path, the tool name, the session
start and end times, your prompts, and the agent's last reply to each one, cut to
2,000 characters or less. Tool calls and output, reasoning, subagents, and text the
tools add themselves are left out. The session files are only read, never changed.
A relative exclude such as `clientco/*` matches that folder anywhere in the path.
The 200,000-character cap covers the period line and the conversation text.

This sends parts of your conversations to your model provider. To always leave some
projects out, set `PITHY_RECAP_EXCLUDE` to a comma-separated list; `-x` adds to it.
A session is left out entirely if its working directory was ever in an excluded
folder, but a mention of that project in another session is not detected. Secrets are replaced
with `[REDACTED]` using the same best-effort filter as `pithy summarize`.

Sessions are found in `~/.claude` and `~/.codex` (or `$CLAUDE_CONFIG_DIR` and
`$CODEX_HOME`). Neither format is documented as stable, so an update to either tool
may need a fix here. Customize the instructions with `pithy skills edit daily-recap`.

### Skills

Pithy's instructions are [Agent Skills](https://agentskills.io): a folder with a
`SKILL.md` file of YAML frontmatter plus markdown. The skill body is the system
prompt; input (a diff, files, or stdin) is the user message, so there is no
template syntax to learn.

```markdown
---
name: changelog
description: Turns a list of commits into user-facing release notes.
metadata:
  pithy-model: fast   # optional: fast | regular (default)
---

Group changes into Added, Changed, and Fixed. Skip internal refactors.
```

#### One set of skills for every tool

Your skills live in one place, `~/.agents/skills/`, and every tool uses that copy.
Codex and Antigravity read it directly. Claude Code doesn't, so Pithy adds a symlink
for each skill in `~/.claude/skills/`, or in `$CLAUDE_CONFIG_DIR/skills/` when
`CLAUDE_CONFIG_DIR` is set.

```bash
pithy skills sync                              # share every skill you have with every tool
pithy skills sync --dry-run                    # show what that would change
pithy skills status                            # which tool can see which skill

pithy skills add vercel-labs/agent-skills      # choose, review, and share a downloaded skill
pithy skills new changelog -d "Release notes"  # create, share, and open in $EDITOR
pithy skills edit changelog                    # edit the shared copy; sync first if copies differ
```

`edit` changes the copy already in the shared folder. If a tool still has a
different copy, run `pithy skills sync` first.

`sync` looks in each tool's own skill directories:

- A skill only one tool has is moved to `~/.agents/skills/`, with a symlink left behind.
- An identical copy is replaced with a symlink.
- If copies differ, it shows the diff and asks which to keep. The other goes to
  `~/.agents/skills-backup/`. Without a terminal it skips them and exits 1.
- Links to skills you have deleted are removed.

Run it again after a tool installs a skill itself. Skills that come from plugins, your
claude.ai account, or Codex itself are left to those tools. Antigravity documents
`~/.agents/skills/` for its app and CLI but not for its IDE, which may not see them.

`add` uses the [GitHub CLI](https://cli.github.com) (`gh skill`, in preview) and
downloads to a temporary directory, so nothing is enabled until you accept it. Skills
can contain scripts and instructions an agent will follow, so read them first. Update
downloaded skills with `gh skill update`.

Add `--project` to `sync`, `add`, `new`, or `edit` to use the repo's `.agents/skills/`
and `.claude/skills/` instead, and commit both.

#### Running skills with Pithy

Pithy runs skills from the project's `.agents/skills/`, then `~/.agents/skills/`, then
its built-ins (`commit-message`, `repo-overview`). To customize a built-in, use
`pithy skills edit`.

```bash
pithy skills list                              # skills Pithy can run
pithy skills edit commit-message               # copies the built-in to ~/.agents/skills/ first
git log --oneline -20 | pithy skills run changelog
pithy skills run repo-overview src/app.py src/util.py
```

Pithy makes one LLM call without tools and never executes anything in a skill.
Skills that rely on agent features (`allowed-tools`, `hooks`, `context`,
`` !`command` `` injection, `$ARGUMENTS` or `$0`, bundled scripts or reference files) still
run, with their text sent as is and a warning on stderr.
