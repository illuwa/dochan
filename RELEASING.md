# Releasing dochan

## Versioning policy

dochan follows [Semantic Versioning](https://semver.org/). The public surface is the Python API (`Dochan`, readers, the
document model), the CLI, and the JSON output schema. Markdown/plain-text rendering is treated as content, not schema.

- **MAJOR** (`2.0.0`): an incompatible change to that surface — removing or renaming API/CLI options or JSON fields,
  changing a default so existing callers get different structure, or dropping a supported Python version.
- **MINOR** (`1.14.0`): backward-compatible new capability — a new format or element, a README `Supported Elements`
  cell newly marked ✅, a new option or field (additive only).
- **PATCH** (`1.13.1`): backward-compatible fixes only — bug and security fixes, output corrections, performance,
  documentation. No new capability.

Cadence: bundle reviewed work into one release instead of releasing after every merge. A regular release goes out at
most once per day, and its version is the highest level any bundled change needs. Security fixes may ship at once as a
PATCH release.

## Stable release checklist

1. Set the intended release version and update it in every source location:
   ```bash
   export DOCHAN_VERSION=1.0.3  # replace with the intended release version
   ```
   - `pyproject.toml`
   - `dochan/__init__.py`
   - the stable-version label in `README.md` (`Current stable version: X.Y.Z`, checked by `tests/test_release_contracts.py`)
   - `uv.lock` (the `dochan` package entry). Re-lock with the uv version pinned in CI (`uv==0.12.3`):
     `uv lock` then `uv lock --check`. A stale lock makes `--locked` fail in CI.
2. Update `CHANGELOG.md` (move `[Unreleased]` to `[X.Y.Z] - YYYY-MM-DD`).
3. Run local validation:
   ```bash
   export DOCHAN_DIST_DIR="$(mktemp -d)"
   uv run --isolated --locked --extra dev ruff check dochan scripts tests
   uv run --isolated --locked --extra dev python -m pytest tests/
   # Maintainer-only: requires the local secaudit installation.
   uv run --isolated --locked --extra dev python \
     scripts/run_tracked_security_audit.py
   # Maintainer-only: no internal document names/body text or local paths in tracked files and commit messages
   python -m scripts.check_internal_leaks --internal-dir test_pairs --internal-dir corpus/local-samples \
     --public-dir corpus/hwp-public --public-text docs/benchmarks/hwp-corpus-fixtures.json \
     --messages-since "$(git describe --tags --abbrev=0)"
   uv run --isolated --with build==1.5.0 python -m build \
     --outdir "${DOCHAN_DIST_DIR}"
   uv run --isolated --with twine==7.0.0 python -m twine check \
     "${DOCHAN_DIST_DIR}"/*
   uv run --isolated --locked --extra dev python \
     scripts/verify_release_version.py \
     --tag "v${DOCHAN_VERSION}" \
     --wheel "${DOCHAN_DIST_DIR}"/*.whl
   ```
   The accelerated wheels also build the Rust XLS extension (`rust/xls-sheet`, pyo3). A local `DOCHAN_BUILD_ACCEL=1`
   build needs `cargo` (Rust 1.99.0, as pinned in the workflow); without it the extension is skipped and
   `scripts/verify_accel_wheel.py` rejects the wheel. CI installs the pinned toolchain itself.
4. Before the first release, configure the GitHub `pypi` environment:
   - restrict deployments to release tags;
   - require the desired reviewers;
   - store the scoped PyPI token as the environment secret `PYPI_API_TOKEN`.
5. Commit the release changes on the working branch, push it and confirm the pull request CI (Python 3.9–3.13 and the
   security gates) is green. Fast-forward `main` to the branch (`git push origin HEAD:main`), then create and push the
   matching tag:
   ```bash
   git tag -a "v${DOCHAN_VERSION}" -m "Release ${DOCHAN_VERSION}"
   git push origin "v${DOCHAN_VERSION}"
   ```
6. `vX.Y.Z` tags trigger `.github/workflows/pypi-release.yml`. Publishing waits for the full Python matrix and all security gates, then re-validates the tag, source versions, and wheel `METADATA` before upload.
7. After the PyPI upload the `github-release` job creates the GitHub Release for the tag. Its release notes are the
   `[X.Y.Z]` section of `CHANGELOG.md` (`scripts/extract_release_notes.py`), so that section must exist and be
   non-empty before tagging. Preview them locally with
   `python scripts/extract_release_notes.py --tag "v${DOCHAN_VERSION}" --repository illuwa/dochan --output notes.md`.
   An existing release is left unchanged; never re-push a tag or re-run a tag workflow just to fix the notes
   (edit the release with `gh release edit` instead).

## Rehearsing the tag-only jobs

The artifact download in the `publish` job and the whole `github-release` job only run on a release tag, so pull
request and `main` CI never exercise them. After changing an action pin or either of those jobs, rehearse them with
the manually started `.github/workflows/release-rehearsal.yml` before the next tag:

```bash
gh workflow run release-rehearsal.yml -f version=1.24.0   # any version already on PyPI
gh run watch "$(gh run list --workflow release-rehearsal.yml --limit 1 --json databaseId --jq '.[0].databaseId')"
```

Add `--ref <branch>` to rehearse a branch (the workflow file itself must already exist on `main`). The rehearsal
cannot publish: it has no PyPI token, no publish step and no deployment environment. It

- fetches the files of the given published version from PyPI (`scripts/rehearsal_fetch.py`, sha256 checked), uploads
  the four platform wheels from the real runner types and downloads them with the publish job's settings, then requires
  `dist` to be byte-identical to PyPI and runs `verify_accel_wheel.py --release-dir` and `twine check`;
- creates a temporary tag `release-rehearsal-<run id>` (never a `v…` name: the release trigger glob
  `v[0-9]*.[0-9]*.[0-9]*` also matches names such as `v0.0.0-rehearsal`) and a **draft** release on it from the
  CHANGELOG section, checks the body, the "already exists" skip and the `--verify-tag` refusal, then deletes both.

What only a real tag still proves: the `if:` condition and `needs: [publish]` wiring of `github-release`, a
non-draft release, and `verify_release_version.py` against the tag. Check the `Create GitHub Release` job and the
release list after each tag run. If a run is cancelled midway, delete a leftover `release-rehearsal-*` tag or draft by
hand.

## Dependency audit exceptions

The `Security gates` job fails on every `pip-audit` finding except those listed in
`.github/pip-audit-exceptions.json`, and a listed finding passes only while it has **no fixed release**
(`scripts/check_dependency_audit.py`). When the gate reports that a fixed release exists, raise the dependency in
`pyproject.toml`, re-lock, and delete the exception; when it reports a stale exception, delete it. Add an exception
only for a finding without a fix, with the reason it does not affect dochan.
