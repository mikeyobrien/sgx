# Contributing to sgx

Thanks for your interest in contributing to sgx!

## Development Setup

1. Clone the repo
2. Install dependencies with `uv sync`
3. Run tests: `uv run pytest`
4. Lint & format: `uv run ruff check . && uv run ruff format`

## Code Style

- All Python source files must start with two `ABOUTME:` comment lines.
- We follow strict TDD: write tests before implementation.
- Keep changes minimal and maintainable.
- Never use `--no-verify` when committing.

## Pull Requests

- Open an issue first for non-trivial changes.
- Ensure all tests pass and `ruff` + `mypy` are clean.
- Update documentation (especially README and command help) when behavior changes.

## Releasing

Releases are automated by `.github/workflows/release.yml`; publishing is triggered by a tag push.

1. Bump `version` in `pyproject.toml` and `__version__` in `src/sgx/__init__.py` (they must match).
2. Move the `## [Unreleased]` entries in `CHANGELOG.md` into a new `## [x.y.z] - YYYY-MM-DD` section.
3. Commit, then tag and push:

   ```bash
   git tag -a vX.Y.Z -m "vX.Y.Z — <one line>"
   git push origin main vX.Y.Z
   ```

The workflow re-runs ruff, format check, mypy and pytest, fails if the tag does not match the `pyproject.toml` version, builds the sdist/wheel, and creates the GitHub release with notes taken from that version's `CHANGELOG.md` section.

To rehearse without publishing, run the **Release** workflow manually (`gh workflow run release.yml`), which defaults to `dry_run: true` — every step runs except the release itself, and the build artifacts are uploaded to the run.

## Reporting Issues

Please include:
- `sgx --version`
- Output of `sgx auth status`
- Steps to reproduce
- Expected vs actual behavior

## License

By contributing, you agree that your contributions will be licensed under the MIT License.
