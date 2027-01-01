# Releasing pyporscheconnectapi

## Normal release

1. Describe user-visible changes in the first prose paragraph of each library PR
   description. Headings are ignored; an empty description falls back to its title.
2. Change the literal `version=` in `setup.py` to the next version and merge the
   reviewed change into `main`. This is the only package version source; CI
   reads its syntax tree without executing setup to discover the version.
3. The **Validate and release** workflow tests the release automation on
   Python 3.10, 3.13 and 3.14 using Ubuntu 24.04. Python 3.13 also builds the
   wheel and sdist, checks them with Twine, imports the account and CLI
   modules from the wheel in a clean environment, and invokes the installed
   `porschecli --help` entry point from outside the source tree. These are offline checks;
   they do not exercise the live Porsche API.
4. Only after every validation job succeeds does the publisher create a tag at
   that exact commit, prepare a draft GitHub release, upload those validated
   artifacts using Twine, and publish the GitHub release. No rebuild occurs in
   the publisher.

The workflow itself must not bump versions. An ordinary merge that keeps an
already released version runs validation but leaves the published release and
its tag untouched. Introducing or editing automation therefore does not release
another copy of the current version.

## Explicit tags and prereleases

A maintainer can instead push a version tag naming a commit containing this
workflow. The tag must exactly match `setup.py`, without a `v` prefix. Use
canonical public Python/PEP 440 versions with three release components:
`0.2.0`, `0.2.0rc1`, `0.2.0b1`, `0.2.0.dev1`, etc. Normalized aliases such as
`0.2.0-beta.1`, local versions and epochs are rejected. Prerelease/dev versions
are marked as GitHub prereleases; PyPI uses the same canonical package version.
The tagged commit gets the same complete validation as a main commit.

An existing, not-yet-released tag must resolve to the validated commit, including
when it is an annotated tag. A collision fails instead of moving a tag. Do not
move a published tag or reuse a package version for different source code.

## Notes

The library-specific template is `.github/RELEASE_TEMPLATE.md`. Summaries use
non-bot PRs listed by GitHub's generated changelog that touch
`pyporscheconnectapi/`, `setup.py`, `setup.cfg` or `pyproject.toml`. Their first
prose paragraphs are followed by GitHub's generated changelog. When no relevant
summaries exist, the notes say so rather than being blank.

For a **version-only** PR, use the title `Version X.Y.Z` (or its prerelease
version); these titles are excluded from the prose summaries. Do not use that
convention for a PR with functional changes. GitHub's generated changelog is
retained unchanged, including its own list of PRs.

## Credentials, permissions and recovery

- Keep the existing repository secrets `PYPI_USERNAME` and `PYPI_PASSWORD`.
  This is the existing Twine publisher, not a second publishing implementation
  or a switch to trusted publishing. No new PyPI identity/approval is required
  if those credentials remain valid and Actions is enabled.
- Validation has only `contents: read`; PRs cannot enter the publish job.
  Publishing has `contents: write` for tags/releases and `pull-requests: read`
  for notes. It uses `GITHUB_TOKEN`, with no PAT or workflow dispatch needed.
- A release created with `GITHUB_TOKEN` **does not trigger** another release-event
  workflow. Tag creation, PyPI upload and release finalization are deliberately
  in the same pipeline in `python-publish.yml`. Manually creating a GitHub
  release is no longer an independent way to invoke a second uploader.
- Publisher jobs serialize by version without cancelling an active publisher.
  They recheck for a published GitHub release after acquiring the lock. A
  published version is terminal and is never edited by a later run.
- If upload or finalization fails, the release stays a draft (or just a tag if
  draft creation failed). Fix the underlying cause and rerun the failed run.
  The tag must still match the validated commit. A matching draft is reused;
  Twine's `--skip-existing` permits recovery after only some files reached
  PyPI. PyPI files are immutable and are never overwritten. Finalization runs
  only after a successful upload step. Never delete/move tags or releases to
  publish different code under the same version.
- Jobs have explicit timeouts: version discovery gets 5 minutes, Ruff gets
  10 minutes, and validation, hygiene/workflow checks and publishing each get
  15 minutes. A timeout can interrupt an upload; recover by rerunning the failed
  job as described above. The version-scoped publisher lock still never cancels
  an active publisher to make room for a newer run.
- GitHub/API/network errors fail closed. Only HTTP 404 means a missing release
  or tag. A notes-generation failure happens before creating a new tag.

Package metadata is unchanged (`Python >=3.10`). Release-helper tests cover
3.10/3.13/3.14; the wheel import check covers 3.13 only. A pre-existing library
compatibility issue remains: importing on Python 3.10 fails because
`remote_services.py` uses `enum.StrEnum`, which was introduced in Python 3.11.
This workflow does not claim full library compatibility across its test matrix.

Actual Actions scheduling, repository permissions, secrets and PyPI uploads
require GitHub/PyPI and cannot be proved by local stub tests. The release
helper's local tests never contact either service.

To run those tests locally: `uv run --with pytest --with packaging pytest`.
