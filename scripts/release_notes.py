# ABOUTME: Extracts one version's section from CHANGELOG.md so GitHub releases mirror it
# ABOUTME: Used by .github/workflows/release.yml; falls back to a one-liner when absent

from __future__ import annotations

import re
import sys
from pathlib import Path

CHANGELOG = Path("CHANGELOG.md")
_FALLBACK = "Release v{version}. See the changelog for details."


def extract_section(changelog: str, version: str) -> str:
    """Return the body of ``## [<version>]`` up to the next ``## [`` heading."""
    pattern = re.compile(
        rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(changelog)
    return match.group(1).strip() if match else ""


def release_notes(changelog_path: Path = CHANGELOG) -> str:
    """Read the changelog and return notes for the version passed on argv."""
    version = sys.argv[1] if len(sys.argv) > 1 else ""
    if not version:
        raise SystemExit("usage: release_notes.py <version>")
    body = extract_section(changelog_path.read_text(encoding="utf-8"), version)
    return body or _FALLBACK.format(version=version)


if __name__ == "__main__":
    print(release_notes())
