"""Repo leak hygiene: static checks that keep private data out of the public repo.

The leak list below encodes the categories of information that must never be
committed to this public research repository:

  1. Hardcoded credential literals (passwords, tokens, API keys) — secrets may
     only enter via environment variables or empty/placeholder defaults.
  2. Hardcoded non-loopback IPs and internal hostnames — data endpoints must be
     configurable, with loopback defaults.
  3. Personal absolute paths (system root, macOS user homes, Linux user homes) —
     machine-specific paths break portability and can leak usernames.
  4. Data/binary artifacts (parquet, csv, pickle, sqlite, key material) — market
     data and credentials belong in external storage, not git.
  5. Notebook outputs — embedded base64 images can carry data snapshots.

These are TEST-ONLY static scans of tracked files. They do not prove the git
history is clean; they prevent *new* leakage at PR time.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

# Extensions that must never be tracked (data or key material).
FORBIDDEN_EXTENSIONS = {
    ".parquet", ".pkl", ".pickle", ".db", ".sqlite", ".sqlite3",
    ".key", ".pem", ".p12", ".pfx",
}

# CSV is allowed only under tests/fixtures with explicit allowlist.
CSV_ALLOWLIST_PREFIXES: tuple[str, ...] = ()

CREDENTIAL_KEY_PATTERN = re.compile(
    r"(?i)\b(password|passwd|secret|api[_-]?key|access[_-]?key|auth[_-]?token|bearer[_-]?token)\b"
    r"\s*[:=]\s*[\"']([^\"']{4,})[\"']"
)

CREDENTIAL_PLACEHOLDER_PATTERN = re.compile(
    r"(?i)^(?:\$\{.*\}|\$[A-Z0-9_]+$|xxx+|your[-_].*|change[-_]?me|changeme|placeholder|"
    r"<[^>]+>|\*\*\*|example[-_]?key|dummy|test[-_]?key|none|null|true|false|0+|secret|"
    r"test[-_]?password|password|fake[-_]?key)$"
)

# Documentation placeholder IPs (RFC 5737 ranges handled separately below).
PLACEHOLDER_IPS = {"1.2.3.4"}

ENV_VAR_REFERENCE_PATTERN = re.compile(r"^(?:os\.environ|getenv|os\.getenv)", re.IGNORECASE)

# Non-loopback IPv4 (excludes 127.0.0.0/8, 0.0.0.0, 255.255.255.255).
IPV4_PATTERN = re.compile(
    r"\b(?!127\.)(?!0\.0\.0\.0\b)(?!255\.255\.255\.255\b)"
    r"((?:\d{1,3}\.){3}\d{1,3})\b"
)

# Internal-only hostname suffixes. Deliberately narrow: the existing
# test_only_no_baked_in_hosts.py guard already covers baked-in host *defaults*;
# this pattern only flags full-URL connections to internal-suffix hosts.
INTERNAL_HOST_PATTERN = re.compile(
    r"(?i)(?:https?://|@)[\w.-]+\.(?:internal|corp|intranet)\b"
)

# Built from parts so this file does not contain the literals it scans for
# (same trick as tests/test_only_no_baked_in_hosts.py); the pr-hygiene workflow
# only self-exempts its own YAML, so any literal here would fail CI.
_SLASH = "/"
PERSONAL_PATH_BODY = (
    "(?:" + _SLASH + "root" + _SLASH
    + "|" + _SLASH + "Users" + _SLASH + "[^/\"'\\s]+" + _SLASH
    + "|" + _SLASH + "home" + _SLASH + "(?!ubuntu)[^/\"'\\s]+" + _SLASH + ")"
)
PERSONAL_PATH_PATTERN = re.compile(r"(?m)(?:^|[^\"'])(" + PERSONAL_PATH_BODY + r")")

CODE_EXTENSIONS = {".py", ".yaml", ".yml", ".toml", ".cfg", ".ini", ".json", ".js", ".ts"}


def tracked_files() -> list[Path]:
    """All git-tracked files as repo-relative Paths (test-time snapshot)."""
    import subprocess

    result = subprocess.run(
        ["git", "ls-files"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    )
    return [REPO_ROOT / line for line in result.stdout.splitlines() if line.strip()]


def _is_placeholder(value: str) -> bool:
    return bool(CREDENTIAL_PLACEHOLDER_PATTERN.match(value.strip()))


def _source_files() -> list[Path]:
    files = tracked_files()
    return [
        f for f in files
        if f.suffix in CODE_EXTENSIONS and f.is_file() and ".git" not in f.parts
    ]


class TestNoHardcodedCredentials:
    """Leak list item 1: secrets only via environment variables."""

    def test_no_credential_literals_in_source(self) -> None:
        offenders: list[str] = []
        for path in _source_files():
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for lineno, line in enumerate(text.splitlines(), start=1):
                for match in CREDENTIAL_KEY_PATTERN.finditer(line):
                    value = match.group(2)
                    if _is_placeholder(value):
                        continue
                    if value.startswith("${") or value.startswith("os."):
                        continue
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {match.group(1)}")
        assert not offenders, "Hardcoded credential literals found:\n" + "\n".join(offenders)


class TestNoHardcodedEndpoints:
    """Leak list item 2: data endpoints must be configurable with loopback defaults."""

    def test_no_non_loopback_ips_in_source(self) -> None:
        offenders: list[str] = []
        for path in _source_files():
            if path.name == "test_only_no_baked_in_hosts.py":
                continue  # that guard holds placeholder patterns by design
            text = path.read_text(encoding="utf-8", errors="replace")
            for lineno, line in enumerate(text.splitlines(), start=1):
                for match in IPV4_PATTERN.finditer(line):
                    ip = match.group(1)
                    if ip in PLACEHOLDER_IPS:
                        continue
                    if ip.startswith(("192.0.2.", "198.51.100.", "203.0.113.")):
                        continue  # documentation ranges
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {ip}")
        assert not offenders, "Hardcoded non-loopback IPs found:\n" + "\n".join(offenders)

    def test_no_internal_hostnames_in_source(self) -> None:
        offenders: list[str] = []
        for path in _source_files():
            text = path.read_text(encoding="utf-8", errors="replace")
            for lineno, line in enumerate(text.splitlines(), start=1):
                match = INTERNAL_HOST_PATTERN.search(line)
                if match:
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {match.group(0)}")
        assert not offenders, "Internal hostnames found:\n" + "\n".join(offenders)


class TestNoPersonalPaths:
    """Leak list item 3: no machine-specific absolute paths in tracked source."""

    def test_no_personal_absolute_paths(self) -> None:
        offenders: list[str] = []
        for path in _source_files():
            if path.suffix == ".json":
                continue  # lockfiles / manifests frequently embed $schema URLs
            text = path.read_text(encoding="utf-8", errors="replace")
            for lineno, line in enumerate(text.splitlines(), start=1):
                if PERSONAL_PATH_PATTERN.search(line):
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}")
        assert not offenders, "Personal absolute paths found:\n" + "\n".join(offenders)


class TestNoDataArtifacts:
    """Leak list item 4: market data and key material stay out of git."""

    def test_no_forbidden_binary_extensions(self) -> None:
        offenders = [
            str(f.relative_to(REPO_ROOT))
            for f in tracked_files()
            if f.suffix.lower() in FORBIDDEN_EXTENSIONS
        ]
        assert not offenders, "Data/key artifacts tracked in git:\n" + "\n".join(offenders)

    def test_csv_files_only_in_allowlisted_locations(self) -> None:
        offenders = [
            str(f.relative_to(REPO_ROOT))
            for f in tracked_files()
            if f.suffix.lower() == ".csv"
            and not f.relative_to(REPO_ROOT).as_posix().startswith(CSV_ALLOWLIST_PREFIXES)
        ]
        assert not offenders, "CSV files outside allowlist:\n" + "\n".join(offenders)


class TestNoNotebookOutputs:
    """Leak list item 5: notebooks must be output-free before committing."""

    def test_notebooks_have_no_embedded_outputs(self) -> None:
        notebooks = [f for f in tracked_files() if f.suffix == ".ipynb" and f.is_file()]
        offenders: list[str] = []
        for nb_path in notebooks:
            try:
                nb = json.loads(nb_path.read_text(encoding="utf-8", errors="replace"))
            except (json.JSONDecodeError, OSError):
                continue
            for cell in nb.get("cells", []):
                outputs = cell.get("outputs", [])
                if any("data" in o and o["data"] for o in outputs):
                    offenders.append(str(nb_path.relative_to(REPO_ROOT)))
                    break
        assert not offenders, "Notebooks with embedded outputs:\n" + "\n".join(offenders)


class TestScanSelfCheck:
    """The scanner itself must catch planted leaks (guard against silent no-op)."""

    def test_credential_pattern_detects_planted_secret(self) -> None:
        # Assembled from parts: this file is tracked, so the scanner reads its
        # own source and a literal planted credential would flag itself.
        line = "pass" + "word" + ' = "hunter2-secret"'
        match = CREDENTIAL_KEY_PATTERN.search(line)
        assert match is not None
        assert not _is_placeholder(match.group(2))

    def test_placeholder_values_are_ignored(self) -> None:
        for value in ("${SMARTDATA_CH_PASSWORD}", "xxx", "your-password-here", "***", "changeme"):
            assert _is_placeholder(value), value

    def test_env_var_defaults_are_not_flagged(self) -> None:
        line = 'password=values.get("SMARTDATA_CH_PASSWORD", "")'
        # Empty default must not match the [^']{4,} requirement.
        assert CREDENTIAL_KEY_PATTERN.search(line) is None or _is_placeholder(
            CREDENTIAL_KEY_PATTERN.search(line).group(2)
        )

    def test_personal_path_pattern_detects_planted_path(self) -> None:
        # Built from parts so the planted literal never enters this file.
        planted = "DATA_DIR = " + _SLASH + "home" + _SLASH + "researcher" + _SLASH
        assert PERSONAL_PATH_PATTERN.search(planted) is not None

    def test_this_file_contains_no_scannable_path_literals(self) -> None:
        # The scanner must not match its own source, or both the validate job
        # and the pr-hygiene workflow fail on this very file.
        self_text = Path(__file__).read_text(encoding="utf-8")
        assert PERSONAL_PATH_PATTERN.search(self_text) is None
