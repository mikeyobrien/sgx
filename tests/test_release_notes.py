# ABOUTME: Tests for the changelog-to-release-notes helper used by the release workflow
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from release_notes import extract_section  # noqa: E402

CHANGELOG = """# Changelog

## [Unreleased]

## [0.3.1] - 2026-11-30

### Changed
- Default model is now `grok-4.7`.

## [0.3.0] - 2026-10-15

### Added
- `sgx mcp`.
"""


def test_extracts_matching_section_only():
    body = extract_section(CHANGELOG, "0.3.1")
    assert "Default model is now" in body
    assert "0.3.0" not in body
    assert "sgx mcp" not in body


def test_extracts_last_section_to_eof():
    body = extract_section(CHANGELOG, "0.3.0")
    assert "sgx mcp" in body


def test_ignores_unreleased_and_missing_versions():
    assert extract_section(CHANGELOG, "Unreleased") == ""
    assert extract_section(CHANGELOG, "9.9.9") == ""


def test_does_not_match_version_prefix():
    assert extract_section(CHANGELOG, "0.3") == ""


def test_cli_falls_back_when_section_missing(tmp_path, monkeypatch, capsys):
    from release_notes import release_notes

    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(CHANGELOG, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["release_notes.py", "9.9.9"])
    assert "Release v9.9.9" in release_notes(changelog)


def test_cli_requires_version(tmp_path, monkeypatch):
    from release_notes import release_notes

    monkeypatch.setattr(sys, "argv", ["release_notes.py"])
    with pytest.raises(SystemExit):
        release_notes(tmp_path / "CHANGELOG.md")
