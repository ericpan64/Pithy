"""Best-effort secret detection: likely secret files, and tokens inside text."""

import re
from fnmatch import fnmatchcase
from pathlib import PurePath

REDACTED = "[REDACTED]"

SECRET_DIRS = {".aws", ".gnupg", ".ssh"}
SECRET_FILES = [
    ".env",
    ".env.*",
    "*.env",
    ".envrc",
    "*.pem",
    "*.key",
    "*.ppk",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.kdbx",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    ".netrc",
    "_netrc",
    ".npmrc",
    ".pypirc",
    ".pgpass",
    ".htpasswd",
    ".git-credentials",
    "credentials",
    "*credentials*.json",
    "*service-account*.json",
    "*service_account*.json",
    "client_secret*.json",
    "secrets.json",
    "secrets.toml",
    "secrets.y*ml",
    "*.tfvars",
    "*.tfstate*",
]
# Templates and public keys; their contents are still redacted
SAFE_SUFFIXES = (".example", ".sample", ".template", ".dist", ".pub")

SECRET_TEXT = re.compile(
    "|".join(
        [
            # Private key blocks; an unterminated one runs to the end of the text
            r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?"
            r"(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|\Z)",
            # AWS access key ids, and secret keys next to their usual name
            r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}",
            r"(?i:secret_?access_?key)[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9/+=]{40}",
            # GitHub, GitLab
            r"gh[pousr]_[A-Za-z0-9_.-]{36,}",
            r"github_pat_\w{22,}",
            r"glpat-[\w-]{20,}",
            # Anthropic, OpenAI, Together, Hugging Face
            r"(?<![A-Za-z0-9])sk-(?:ant|proj|svcacct|admin)-[\w-]{20,}",
            r"(?<![A-Za-z0-9])sk-[A-Za-z0-9]{32,}",
            r"tgp_v1_[\w-]{20,}",
            r"(?<![A-Za-z0-9])hf_[A-Za-z0-9]{30,}",
            # Slack, Stripe, Google, npm, PyPI
            r"xox[a-z]-[A-Za-z0-9-]{10,}",
            r"xapp-[A-Za-z0-9-]{10,}",
            r"hooks\.slack\.com/services/[A-Za-z0-9/]{20,}",
            r"[sr]k_(?:live|test)_[A-Za-z0-9]{16,}",
            r"AIza[\w-]{35}",
            r"npm_[A-Za-z0-9]{36}",
            r"pypi-[\w-]{50,}",
            # Passwords in URLs, but not ${VAR} or <placeholder>
            r"://[^\s/:@]*:(?!\$\{[^}]*\}|<[^>]*>)[^\s/@]+@",
        ]
    )
)


def is_secret_file(path: PurePath) -> bool:
    """Whether a repo-relative path looks like it holds credentials."""
    if SECRET_DIRS & set(path.parts):
        return True
    name = path.name.lower()
    if name.endswith(SAFE_SUFFIXES):
        return False
    return any(fnmatchcase(name, pattern) for pattern in SECRET_FILES)


def redact(text: str) -> tuple[str, bool]:
    """Replace recognizable secrets; returns the text and whether any were found."""
    clean, count = SECRET_TEXT.subn(REDACTED, text)
    return clean, count > 0
