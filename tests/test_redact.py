"""
Unit tests for pithy_cli.redact module.

Fake secrets are assembled from pieces so secret scanners don't flag this file.

Run with: pytest tests/test_redact.py -v
"""

from pathlib import PurePath

import pytest

from pithy_cli.redact import REDACTED, is_secret_file, redact

KEY_BEGIN = "-----BEGIN " + "RSA PRIVATE KEY-----"
KEY_END = "-----END " + "RSA PRIVATE KEY-----"


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".env.local",
        "app/.ENV.production",
        "prod.env",
        "certs/server.pem",
        "server.key",
        "id_rsa",
        "deploy/id_ed25519",
        "store.p12",
        "store.pfx",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "credentials.json",
        "gcp-service-account.json",
        "my_service_account_prod.json",
        ".aws/config",
        ".ssh/config",
    ],
)
def test_secret_files(path):
    assert is_secret_file(PurePath(path))


@pytest.mark.parametrize(
    "path",
    [
        ".env.example",
        "app/.env.sample",
        ".env.template",
        "id_ed25519.pub",
        "src/credentials.py",
        "src/credentials/store.py",
        "environment.md",
        "keys.py",
        "package.json",
    ],
)
def test_ordinary_files(path):
    assert not is_secret_file(PurePath(path))


@pytest.mark.parametrize(
    "secret",
    [
        "AKIA" + "FAKE" * 4,
        "aws_secret_access_key = " + "Fake/Fak+" * 4 + "Fake",
        "aws_secret_access_key = " + "Fake/Fak+" * 4 + "Fa==",
        "sk_" + "test_" + "f4ke" * 6,
        "rk_" + "test_" + "f4ke" * 6,
        "postgres://admin:" + "p$ss<word{@db.internal",
        '"SecretAccessKey": "' + "f4ke" * 10,
        "ghp_" + "f4ke" * 9,
        "github_" + "pat_" + "f4ke" * 10,
        "sk-" + "ant-api03-" + "f4ke-" * 10,
        "sk-" + "proj-" + "f4ke_" * 10,
        "sk-" + "f4ke" * 12,
        "xox" + "b-1234567890-" + "f4ke" * 5,
        "AI" + "za" + "f4ke_" * 7,
        "postgres://admin:" + "f4kepass@db.internal",
        f"{KEY_BEGIN}\nZmFrZQ==\n{KEY_END}",
        f"{KEY_BEGIN}\\nZmFrZQ==\\n{KEY_END}",  # escaped newlines, as in JSON
    ],
)
def test_redacts_secrets(secret):
    text, found = redact(f"before\nvalue: {secret}\nafter")

    assert found
    assert REDACTED in text
    assert secret not in text
    assert "f4ke" not in text and "FAKE" not in text and "ZmFrZQ" not in text
    assert text.startswith("before") and text.endswith("after")


def test_redacts_unterminated_private_key_to_end():
    text, found = redact(f"intro\n{KEY_BEGIN}\nZmFrZQ==\nZmFrZQ==")

    assert (text, found) == (f"intro\n{REDACTED}", True)


@pytest.mark.parametrize(
    "text",
    [
        "Set ANTHROPIC_API_KEY=sk-ant-... before running",
        "class='risk-assessment-summary-panel-wide'",
        "https://example.com:8080/path and me@example.com",
        "https://${USER}:${TOKEN}@example.com",
        "commit 0123456789abcdef0123456789abcdef01234567",
    ],
)
def test_leaves_ordinary_text(text):
    assert redact(text) == (text, False)
