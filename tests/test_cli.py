"""
Unit tests for pithy_cli.cli command groups.

Run with: pytest tests/test_cli.py -v
"""

import pytest
from typer.testing import CliRunner

from pithy_cli.cli import app

runner = CliRunner()


@pytest.mark.parametrize("group", [[], ["keys"], ["ai-commit"], ["skills"], ["config"]])
def test_bare_group_shows_help(group: list[str]) -> None:
    bare = runner.invoke(app, group)
    explicit = runner.invoke(app, [*group, "--help"])

    assert "Usage:" in bare.output
    assert "Missing command" not in bare.output
    assert bare.output.strip() == explicit.output.strip()
