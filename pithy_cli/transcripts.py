"""Read what was said in local Claude Code and Codex sessions."""

import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

# Text that the tools add to a conversation on the user's behalf
INJECTED = re.compile(
    r"\s*(?:<(?:command-|local-command-|task-notification|system-reminder"
    r"|environment_context|user_instructions|user_action|turn_aborted|permissions)"
    r"|# AGENTS\.md|\[Request interrupted)"
)
REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
TAG_NAMES = (
    "task-notification",
    "system-reminder",
    "environment_context",
    "user_instructions",
    "user_action",
    "turn_aborted",
    "permissions",
)
TAG_PREFIXES = ("command-", "local-command-")
SECTION = re.compile(
    r"(?ms)(?:^|\n)[ \t]*(?:# AGENTS\.md\b|\[Request interrupted\b).*\Z"
)
SLASH_COMMAND = re.compile(r"<command-name>(.*?)</command-name>", re.DOTALL)
SLASH_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)
IMAGE_TAG = re.compile(r"\s*</?image\b[^>]*>\s*")


@dataclass
class Message:
    time: datetime
    from_user: bool
    text: str


@dataclass
class Session:
    tool: str
    # Every directory the session worked in, starting with the one it began in
    dirs: list[Path] = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)

    def add_dir(self, cwd: Any) -> None:
        if isinstance(cwd, str) and cwd and (path := Path(cwd)) not in self.dirs:
            self.dirs.append(path)

    def add(self, time: datetime, from_user: bool, text: str) -> None:
        """Add a message, keeping only the agent's last one before each prompt."""
        text = text.strip()
        if not text:
            return
        if not from_user and self.messages and not self.messages[-1].from_user:
            self.messages.pop()
        self.messages.append(Message(time, from_user, text))


def read_sessions(start: datetime, end: datetime) -> list[Session]:
    """Sessions with a prompt or reply in [start, end), oldest first."""
    sessions = [*_claude_sessions(start, end), *_codex_sessions(start, end)]
    return sorted((s for s in sessions if s.messages), key=lambda s: s.messages[0].time)


def _claude_sessions(start: datetime, end: datetime) -> Iterator[Session]:
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    seen: set[str] = set()  # resumed sessions can repeat earlier messages
    for path in _changed_since(home / "projects", start):
        if "subagents" in path.parts:
            continue
        session = Session("Claude Code")
        for record in _records(path, ("user", "assistant", "attachment")):
            if record.get("isSidechain"):
                continue
            session.add_dir(record.get("cwd"))
            time = _time(record)
            if time is None or not start <= time < end:
                continue
            uuid = record.get("uuid")
            if uuid in seen:
                continue
            if uuid:
                seen.add(uuid)
            if record["type"] == "assistant":
                message = _dict(record.get("message"))
                # "<synthetic>" marks notices such as API errors
                if message.get("model") != "<synthetic>":
                    session.add(time, False, _text(message.get("content")))
            else:
                session.add(time, True, _claude_prompt(record))
        yield session


def _tag_name(text: str, start: int) -> tuple[str, int] | None:
    """Return the injected tag name and the index after its opening '>', if any."""
    if start >= len(text) or text[start] != "<":
        return None
    end = start + 1
    while end < len(text) and text[end] not in " \t\r\n>":
        end += 1
    name = text[start + 1 : end]
    lowered = name.lower()
    if lowered not in TAG_NAMES and not lowered.startswith(TAG_PREFIXES):
        return None
    close = text.find(">", end)
    if close < 0:
        return None
    return name, close + 1


def _find_close(text: str, key: str, start: int) -> int:
    """Index of `</key>` at or after start, matching case-insensitively."""
    close = f"</{key}>"
    size = len(close)
    i = start
    while True:
        at = text.find("<", i)
        if at < 0 or at + size > len(text):
            return -1
        if text[at : at + size].lower() == close:
            return at
        i = at + 1


def _strip_tagged(text: str) -> str:
    """Remove injected tag pairs in one left-to-right pass."""
    out: list[str] = []
    i = 0
    exhausted: set[str] = set()
    while i < len(text):
        start = text.find("<", i)
        if start < 0:
            out.append(text[i:])
            break
        out.append(text[i:start])
        opened = _tag_name(text, start)
        if opened is None:
            out.append("<")
            i = start + 1
            continue
        name, after = opened
        key = name.lower()
        if key in exhausted:
            out.append(text[start:after])
            i = after
            continue
        close_at = _find_close(text, key, after)
        if close_at < 0:
            exhausted.add(key)
            out.append(text[start:after])
            i = after
            continue
        i = close_at + len(f"</{key}>")
    return "".join(out)


def _without_injected(text: str) -> str:
    """Drop tool-injected sections and keep the surrounding user text."""
    text = _strip_tagged(text)
    text = SECTION.sub("", text).strip()
    if not text or INJECTED.match(text):
        return ""
    return text


def _claude_prompt(record: dict[str, Any]) -> str:
    """The text the user typed, or "" if the record is not from them."""
    if record["type"] == "attachment":
        # A prompt sent while the agent was working
        source = _dict(record.get("attachment"))
        if source.get("type") != "queued_command":
            return ""
        content = source.get("prompt")
        if source.get("commandMode") not in (None, "prompt"):
            return ""
    else:
        source = record
        content = _dict(record.get("message")).get("content")
    if source.get("isMeta") or source.get("isCompactSummary"):
        return ""

    origin = source.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else origin
    if kind not in (None, "human"):
        return ""

    text = REMINDER.sub("", _text(content))
    if kind == "human" and (command := SLASH_COMMAND.search(text)):
        args = SLASH_ARGS.search(text)
        return f"{command[1]} {args[1] if args else ''}"
    return _without_injected(text)


def _codex_sessions(start: datetime, end: datetime) -> Iterator[Session]:
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    paths = [
        path
        for name in ("sessions", "archived_sessions")
        for path in _changed_since(home / name, start)
    ]
    seen: set[str] = set()  # forked sessions repeat earlier messages
    for path in paths:
        session = Session("Codex")
        meta = None
        for record in _records(path, ("session_meta", "turn_context", "response_item")):
            payload = _dict(record.get("payload"))
            if record["type"] == "session_meta" and meta is None:
                meta = payload
                if _is_codex_subagent(meta):
                    break
            session.add_dir(payload.get("cwd"))
            if payload.get("type") != "message":
                continue
            time = _time(record)
            if time is None or not start <= time < end:
                continue
            message_id = payload.get("id")
            if message_id in seen:
                continue
            if message_id:
                seen.add(message_id)
            if payload.get("role") == "user":
                session.add(time, True, _codex_prompt(payload))
            elif payload.get("role") == "assistant":
                if payload.get("phase") != "commentary":
                    session.add(time, False, _text(payload.get("content")))
        yield session


def _is_codex_subagent(meta: dict[str, Any]) -> bool:
    return isinstance(meta.get("source"), dict) or meta.get("thread_source") not in (
        None,
        "user",
    )


def _codex_prompt(payload: dict[str, Any]) -> str:
    """The text the user typed, or "" if the message is not from them."""
    blocks = payload.get("content")
    if not isinstance(blocks, list):
        return ""
    # Newer versions label each block with where it came from
    metadata = _dict(payload.get("internal_chat_message_metadata_passthrough"))
    kinds = metadata.get("content_item_kinds")
    if isinstance(kinds, list) and len(kinds) == len(blocks) and "unknown" not in kinds:
        blocks = [b for b, k in zip(blocks, kinds, strict=True) if k == "user.text"]
    texts = [_without_injected(IMAGE_TAG.sub("", _text([block]))) for block in blocks]
    return "\n".join(t for t in texts if t)


def _changed_since(directory: Path, start: datetime) -> list[Path]:
    """Session files that could hold messages from start or later, in path order."""
    paths = []
    for path in sorted(directory.rglob("*.jsonl")):
        try:
            if path.stat().st_mtime >= start.timestamp():
                paths.append(path)
        except OSError:
            continue
    return paths


def _records(path: Path, types: tuple[str, ...]) -> Iterator[dict[str, Any]]:
    """Records of the given types; skips lines that are not valid JSON objects."""
    needles = [f'"{t}"' for t in types]
    try:
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                # Most of a file is other records, some of them megabytes long
                if not any(needle in line for needle in needles):
                    continue
                try:
                    record = json.loads(line)
                except ValueError:  # e.g. a line still being written
                    continue
                if isinstance(record, dict) and record.get("type") in types:
                    yield record
    except OSError:
        return


def _time(record: dict[str, Any]) -> datetime | None:
    try:
        time = datetime.fromisoformat(record["timestamp"])
    except (KeyError, TypeError, ValueError):
        return None
    return time if time.tzinfo else None


def _text(content: Any) -> str:
    """The text of a message, without tool calls, tool results, or reasoning."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") in ("text", "input_text", "output_text")
        and isinstance(block.get("text"), str)
    )


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}
