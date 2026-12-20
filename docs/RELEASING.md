# Releasing runtriage

A checklist, in order. Steps marked **[local]** change only your own clone and can be repeated.
Steps marked **[needs approval]** are visible to other people or cannot be taken back: the
maintainer decides each one, and nobody (human or tool acting for them) does it unasked.

Nothing here has been done for 0.4.0 yet. Where a step has been tried, it says so.

## 0. Before you start

- [ ] **[local]** On a clean checkout of the release branch: `git status` shows nothing, and
  `python -m pytest -q` passes. Note the counts; skips should be only the dbt-only tests when dbt
  is absent.
- [ ] **[local]** Run the legs CI cannot show you here: `pip install -e ".[dev,dbt]"`, then
  `python -m pytest -q` and
  `runtriage bench --scenarios demo_shop/scenarios --project demo_shop --check-baseline demo_shop/baseline_rules.json`.
  The 19-of-24 shop baseline has not been re-run since the 0.4 rules changes.
- [ ] **[local]** Read the CHANGELOG "Unreleased" section against `git log` since the last tag.
  Every behaviour change (especially exit codes and Action inputs) needs a line.

## 1. Version and changelog

The version lives in two places that must match: `pyproject.toml` (`version`) and
`src/runtriage/__init__.py` (`__version__`). `tests/test_release_consistency.py` fails if they
differ, or if the install and Action examples pin a different tag.

- [ ] **[local]** Pick the number. A change to exit codes, CLI or Action inputs is a minor bump
  while the major version is 0.
- [ ] **[local]** Set both versions. In the CHANGELOG, change the heading `## X.Y.Z — unreleased`
  to `## X.Y.Z — YYYY-MM-DD` (the release date) and delete the "Prepared, not tagged" line.
  0.4.0 is already prepared this way: version, pins and changelog heading are set, and it is not tagged.
- [ ] **[local]** Update the pinned tag in `README.md` (`pip install "git+...@vX.Y.Z"` and the
  Action example), `docs/TROUBLESHOOTING.md`, and `examples/dbt-ci-with-runtriage.yml`.
- [ ] **[local]** Re-read the README status block. It must say what is verified and what is not,
  and nothing more.

## 2. Build and check the package

```bash
python -m pip install build twine
rm -rf dist && python -m build            # writes dist/*.whl and dist/*.tar.gz
twine check --strict dist/*
```

- [ ] **[local]** Both files build and `twine check --strict` passes. Tried for 0.3.0 and the
  0.4.0 candidate: passes.
- [ ] **[local]** Look inside the sdist: `tar tzf dist/*.tar.gz`. It should hold the source,
  tests, docs and demos, and not `run.json`, `runtriage-v0.1.zip` or `docs/eval_baseline_rules.json`.

## 3. Clean-install smoke test

Installs the built file into a new virtual environment in an empty folder, and runs the README
quickstart: version, a failed run (exit 1, rate limit named), a healthy run (exit 0), and no dbt
run (exit 3).

```bash
scripts/smoke_install.sh dist/runtriage-X.Y.Z-py3-none-any.whl
scripts/smoke_install.sh dist/runtriage-X.Y.Z.tar.gz
```

- [ ] **[local]** Wheel passes. Tried on Python 3.10 with the dependencies supplied from a local
  folder (no network); a full install that resolves dependencies from PyPI has only been
  specified, in the CI `package` job, which has not run on GitHub yet.
- [ ] **[local]** sdist passes. Not tried locally: building from an sdist downloads `hatchling`.
- [ ] **[local]** Optional, on a machine with Docker: `docker build -t runtriage:test .` and
  `docker run --rm runtriage:test --version`. **The Dockerfile has never been built.**

## 4. Merge and tag

- [ ] **[needs approval]** Push the branch and open a pull request. CI must pass on GitHub,
  including the new `package` job, which has not run there yet.
- [ ] **[needs approval]** Merge to `main`. The README and example pin `@vX.Y.Z`, a tag that does
  not exist until the next step, so tag straight after merging.
- [ ] **[needs approval]** Create the tag from the merge commit and push it:
  `git tag -a vX.Y.Z -m "runtriage X.Y.Z" && git push origin vX.Y.Z`. A pushed tag is hard to
  retract once anyone has pinned it.

## 5. PyPI (Trusted Publishing)

Trusted Publishing lets GitHub Actions publish without a stored token.

- [ ] **[needs approval]** Confirm that the PyPI name `runtriage` is free, and that the
  maintainer owns the account that will publish it. Not checked.
- [ ] **[needs approval]** On pypi.org, add a *pending publisher* for the GitHub repository, the
  workflow file name and, ideally, an environment named `pypi`.
- [ ] **[needs approval]** Add `.github/workflows/release.yml`. A sketch, untested:

  ```yaml
  name: release
  on:
    push:
      tags: ["v*"]
  jobs:
    publish:
      runs-on: ubuntu-latest
      environment: pypi
      permissions:
        id-token: write     # Trusted Publishing; no token is stored
        contents: read
      steps:
        - uses: actions/checkout@v4
        - uses: actions/setup-python@v7
          with: {python-version: "3.12"}
        - run: pip install build twine
        - run: python -m build && twine check --strict dist/*
        - run: scripts/smoke_install.sh dist/*.whl
        - uses: pypa/gh-action-pypi-publish@release/v1
  ```

  Pin the third-party action to a commit SHA before using it.
- [ ] **[needs approval]** Push the tag (step 4) to start the publish. A version uploaded to PyPI
  cannot be replaced, only yanked.
- [ ] **[local, after publishing]** In a new virtual environment: `pip install runtriage==X.Y.Z`
  and `scripts/smoke_install.sh` against the downloaded file. Then change the README install line
  from the `git+https` form to `pip install runtriage` and drop "not on PyPI yet".

## 6. Docker image

- [ ] **[local]** The `Dockerfile` builds and passes the step-3 run (not yet done).
- [ ] **[local]** Pin the base image by digest: `FROM python:3.12-slim@sha256:<digest>`, where the digest comes from
  `docker buildx imagetools inspect python:3.12-slim`. That needs a registry lookup, so do it with the
  maintainer's agreement.
- [ ] **[needs approval]** Decide where it lives (GitHub Container Registry or Docker Hub), or
  whether to ship only the `Dockerfile`. Not decided.
- [ ] **[needs approval]** `docker push` the image, tagged `X.Y.Z` (and `latest` only if wanted).
  Then update the README Docker section, which now says no image is published.

## 7. GitHub Action

The Action is the repository root, so `anjolok1997/runtriage@vX.Y.Z` is the tag from step 4 and
needs the repository to be public.

- [ ] **[needs approval]** Confirm the repository is public (or that every user can read it).
- [ ] **[needs approval]** Run it once on a real pull request in a test repository, using
  `uses: anjolok1997/runtriage@vX.Y.Z`: a failing dbt build should produce a comment and a job
  summary; a run before any dbt build should warn and stay green. **Not yet done: the Action has
  never run on a real runner.**
- [ ] **[needs approval]** Optionally publish it to the GitHub Marketplace, and move a floating
  `v0` tag only if you want users on `@v0` to follow releases.

## 8. After the release

- [ ] **[needs approval]** Create the GitHub release from the tag, with the CHANGELOG section as
  its notes. Keep the "Not yet verified" list in them.
- [ ] **[local]** Update `docs/PROGRESS.md` with what was verified and what was not.

## If something goes wrong

- **PyPI:** yank the version (it stays installable by exact pin but is skipped by default), fix,
  and release the next patch number. Never reuse a number.
- **Tag:** delete a wrong tag only if nobody has used it; otherwise tag a fix.
