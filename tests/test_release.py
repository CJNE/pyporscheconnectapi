"""Exercise release decisions with a gh subprocess stub, never a real publisher."""

import importlib.util
import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("release_helper", ROOT / ".github/scripts/release.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)
SHA = "a" * 40


class GitHub:
    def __init__(self):
        self.calls = []
        self.release = None
        self.release_version = "0.2.0"
        self.release_pages = {}
        self.tag = None
        self.annotations = {}
        self.changelog = "Generated changelog."
        self.prs = {}
        self.errors = {}
        self.failed_command = None

    def __call__(self, args):
        self.calls.append(args)
        if args[:2] == self.failed_command:
            return subprocess.CompletedProcess(args, 1, "", "failure")
        if args[0] == "api":
            path = args[2].removeprefix("repos/CJNE/pyporscheconnectapi/")
            status = self.errors.get(path, 200)
            if status != 200:
                return self.response(args, status, {"message": "API error"})
            if path.startswith("releases/tags/"):
                # GitHub excludes drafts from its by-tag lookup.
                data = self.release if self.release and not self.release["draft"] else None
            elif path.startswith("releases?per_page=100&page="):
                page = int(path.split("page=")[-1])
                default = [{"tag_name": self.release_version, **self.release}] if page == 1 and self.release else []
                data = self.release_pages.get(page, default)
            elif path.startswith("git/ref/tags/"):
                data = {"object": self.tag} if self.tag else None
            elif path.startswith("git/tags/"):
                data = {"object": self.annotations[path.split("/")[-1]]}
            elif path == "releases/generate-notes":
                data = {"body": self.changelog}
            elif path == "git/refs":
                self.tag = {"type": "commit", "sha": SHA}
                data = {"object": self.tag}
            else:
                raise AssertionError(args)
            return self.response(args, 200 if data is not None else 404, data)
        if args[:2] == ["pr", "view"]:
            return subprocess.CompletedProcess(args, 0, json.dumps(self.prs[args[2]]), "")
        if args[:2] == ["release", "create"]:
            assert self.tag is not None  # The workflow never lets gh invent a tag.
            self.release = {"draft": True, "prerelease": "--prerelease" in args}
            self.release_version = args[2]
        elif args[:2] == ["release", "edit"]:
            self.release["draft"] = False
        else:
            raise AssertionError(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    @staticmethod
    def response(args, status, data):
        return subprocess.CompletedProcess(
            args,
            0 if status < 400 else 1,
            f"HTTP/2.0 {status} Status\r\ncontent-type: application/json\r\n\r\n{json.dumps(data)}",
            "",
        )


@pytest.fixture
def github(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_REPOSITORY", "CJNE/pyporscheconnectapi")
    monkeypatch.delenv("GITHUB_REF_TYPE", raising=False)
    template = tmp_path / ".github/RELEASE_TEMPLATE.md"
    template.parent.mkdir()
    template.write_text((ROOT / ".github/RELEASE_TEMPLATE.md").read_text())
    stub = GitHub()
    monkeypatch.setattr(release, "run_gh", stub)
    return stub


def test_version_is_read_without_executing_setup(github):
    Path("setup.py").write_text(
        'raise RuntimeError("must not execute")\nsetup(version="0.2.0")\n',
    )
    assert release.package_version() == ("0.2.0", False)
    assert github.calls == []


@pytest.mark.parametrize(
    ("version", "prerelease"),
    [
        ("0.2.0", False),
        ("0.2.0rc1", True),
        ("0.2.0a1", True),
        ("0.2.0b1", True),
        ("0.2.0.dev1", True),
        ("0.2.0.post1", False),
    ],
)
def test_python_version_and_prerelease_conventions(github, version, prerelease):
    Path("setup.py").write_text(f'setup(version="{version}")')
    assert release.package_version() == (version, prerelease)


@pytest.mark.parametrize(
    "version",
    [
        "v0.2.0",
        "0.2.0-beta.1",
        "0.2.0+local",
        "1!0.2.0",
        "0.2",
        "garbage",
    ],
)
def test_noncanonical_or_nonpublic_versions_fail(github, version):
    Path("setup.py").write_text(f'setup(version="{version}")')
    with pytest.raises(ValueError, match=r"canonical|Invalid version"):
        release.package_version()


def test_computed_version_is_not_executed(github):
    Path("setup.py").write_text('setup(version=__import__("sys").exit())')
    with pytest.raises(ValueError, match="malformed node"):
        release.package_version()


def test_pushed_tag_must_match_metadata(github, monkeypatch):
    Path("setup.py").write_text('setup(version="0.2.0")')
    monkeypatch.setenv("GITHUB_REF_TYPE", "tag")
    monkeypatch.setenv("GITHUB_REF_NAME", "0.1.0")
    with pytest.raises(ValueError, match="tag does not match"):
        release.package_version()
    assert github.calls == []
    monkeypatch.setenv("GITHUB_REF_NAME", "0.2.0")
    assert release.package_version() == ("0.2.0", False)


def test_published_version_is_left_entirely_alone(github, capsys):
    github.release = {"draft": False, "prerelease": False}
    # Normal main commits can retain a version whose release names an older SHA.
    github.tag = {"type": "commit", "sha": "b" * 40}
    release.prepare("0.2.0", False, SHA)
    assert capsys.readouterr().out == "publish=false\n"
    assert len(github.calls) == 1


@pytest.mark.parametrize("prerelease", [False, True])
def test_prepare_then_finish_uses_verified_tag_and_draft(github, prerelease, capsys):
    version = "0.2.0rc1" if prerelease else "0.2.0"
    release.prepare(version, prerelease, SHA)
    assert github.tag == {"type": "commit", "sha": SHA}
    create = next(args for args in github.calls if args[:2] == ["release", "create"])
    assert "--verify-tag" in create
    assert "--draft" in create
    assert ("--prerelease" in create) == prerelease
    assert github.release["draft"]  # Upload must succeed before finish is called.
    assert capsys.readouterr().out == "publish=true\n"
    release.finish(version, prerelease, SHA)
    assert github.release == {"draft": False, "prerelease": prerelease}


def test_draft_lookup_paginates_and_matches_exact_tag(github):
    github.release_pages[1] = [{"tag_name": f"other-{number}", "draft": False} for number in range(100)]
    draft = {"tag_name": "0.2.0", "draft": True, "prerelease": False}
    github.release_pages[2] = [draft]
    assert release.release_for("0.2.0") == draft
    assert any("releases?per_page=100&page=2" in args[2] for args in github.calls)


def test_missing_release_searches_all_pages(github):
    github.release_pages[1] = [{"tag_name": f"other-{number}", "draft": False} for number in range(100)]
    assert release.release_for("0.2.0") is None
    assert len(github.calls) == 3


@pytest.mark.parametrize("status", [403, 404, 429, 500])
def test_draft_listing_errors_fail_before_mutation(github, status):
    github.errors["releases?per_page=100&page=1"] = status
    with pytest.raises(release.ApiError):
        release.prepare("0.2.0", False, SHA)
    assert github.tag is None
    assert github.release is None


def test_existing_wrong_tag_fails_without_mutation(github):
    github.tag = {"type": "commit", "sha": "b" * 40}
    with pytest.raises(ValueError, match="validated commit"):
        release.prepare("0.2.0", False, SHA)
    assert not any(args[:2] == ["release", "create"] for args in github.calls)
    assert not any("--method" in args for args in github.calls)


def test_annotated_tag_is_peeled_to_commit(github):
    github.tag = {"type": "tag", "sha": "annotation"}
    github.annotations["annotation"] = {"type": "commit", "sha": SHA}
    assert release.verify_tag("0.2.0", SHA)
    github.annotations["annotation"]["sha"] = "b" * 40
    with pytest.raises(ValueError, match="validated commit"):
        release.verify_tag("0.2.0", SHA)


def test_existing_draft_resumes_without_recreating_tag_or_notes(github, capsys):
    github.release = {"draft": True, "prerelease": False}
    github.tag = {"type": "commit", "sha": SHA}
    release.prepare("0.2.0", False, SHA)
    assert capsys.readouterr().out == "publish=true\n"
    assert len(github.calls) == 3  # By-tag lookup, draft listing and tag verification, no mutations.


@pytest.mark.parametrize(("tagged", "prerelease"), [(False, False), (True, True)])
def test_mismatching_draft_is_not_published(github, tagged, prerelease):
    github.release = {"draft": True, "prerelease": prerelease}
    if tagged:
        github.tag = {"type": "commit", "sha": SHA}
    with pytest.raises(ValueError, match="draft does not match"):
        release.prepare("0.2.0", False, SHA)


@pytest.mark.parametrize("status", [403, 429, 500])
def test_api_errors_are_not_mistaken_for_missing_release(github, status):
    github.errors["releases/tags/0.2.0"] = status
    with pytest.raises(release.ApiError):
        release.prepare("0.2.0", False, SHA)
    assert len(github.calls) == 1


def test_network_failure_is_not_missing_release(github, monkeypatch):
    monkeypatch.setattr(release, "run_gh", lambda args: subprocess.CompletedProcess(args, 1, "", "timeout"))
    with pytest.raises(release.ApiError):
        release.prepare("0.2.0", False, SHA)


def test_notes_failure_happens_before_tag_creation(github):
    github.errors["releases/generate-notes"] = 500
    with pytest.raises(release.ApiError):
        release.prepare("0.2.0", False, SHA)
    assert github.tag is None
    assert github.release is None


def test_pr_lookup_failure_happens_before_tag_creation(github):
    github.changelog = "https://github.com/CJNE/pyporscheconnectapi/pull/1"
    github.failed_command = ["pr", "view"]
    with pytest.raises(RuntimeError, match="Could not read release pull request"):
        release.prepare("0.2.0", False, SHA)
    assert github.tag is None
    assert github.release is None


def test_release_creation_failure_does_not_publish(github):
    github.failed_command = ["release", "create"]
    with pytest.raises(RuntimeError, match="GitHub command failed"):
        release.prepare("0.2.0", False, SHA)
    assert github.release is None


def test_tag_creation_race_rechecks_sha(github, monkeypatch):
    original = github.__call__

    def race(args):
        if args[0] == "api" and args[2].endswith("/git/refs"):
            github.tag = {"type": "commit", "sha": SHA}
            return GitHub.response(args, 422, {})
        return original(args)

    monkeypatch.setattr(release, "run_gh", race)
    release.prepare("0.2.0", False, SHA)
    assert github.release["draft"]


def test_finish_rechecks_tag_and_release(github):
    with pytest.raises(ValueError, match="disappeared"):
        release.finish("0.2.0", False, SHA)
    github.tag = {"type": "commit", "sha": SHA}
    with pytest.raises(ValueError, match="disappeared"):
        release.finish("0.2.0", False, SHA)
    github.release = {"draft": True, "prerelease": False}
    github.failed_command = ["release", "edit"]
    with pytest.raises(RuntimeError, match="GitHub command failed"):
        release.finish("0.2.0", False, SHA)
    assert github.release["draft"]


@pytest.mark.parametrize("empty_body", ["", None])
def test_release_note_filtering_and_first_paragraph(github, empty_body):
    github.changelog = (
        "\n".join(f"* Change https://github.com/CJNE/pyporscheconnectapi/pull/{n}" for n in [5, 2, 1, 3, 4, 1, 6, 7])
        + "\nhttps://github.com/other/repo/pull/99"
    )
    for number in range(1, 8):
        github.prs[str(number)] = {
            "number": number,
            "author": {"is_bot": False},
            "title": "Useful change",
            "body": "## Summary\r\n\r\nFirst paragraph.\r\nContinued.\r\n\r\nPrivate detail.",
            "files": [{"path": "pyporscheconnectapi/const.py"}],
        }
    github.prs["2"]["author"]["is_bot"] = True
    github.prs["3"]["title"] = "Version 0.2.0"
    github.prs["4"]["files"] = [{"path": ".github/workflows/python-publish.yml"}]
    github.prs["5"]["body"] = empty_body
    github.prs["6"]["files"] = [{"path": "setup.py"}]
    github.prs["7"]["title"] = "Version parsing"
    github.prs["7"]["body"] = "## Summary\nKeep this first paragraph.\n\nLater detail."
    text = release.notes("0.2.0", SHA)
    summary, generated = text.split("* Change", 1)
    assert "First paragraph. Continued. (#1)" in summary
    assert "Useful change (#5)" in summary
    assert "First paragraph. Continued. (#6)" in summary
    assert "Keep this first paragraph. (#7)" in summary
    assert "(#2)" not in summary
    assert "(#3)" not in summary
    assert "(#4)" not in summary
    assert "Private detail" not in text
    assert "https://github.com/other/repo/pull/99" in generated  # Changelog is unchanged.
    assert summary.count("(#1)") == 1


def test_release_notes_have_meaningful_fallback(github):
    assert "No user-facing library changes" in release.notes("0.2.0", SHA)
    assert "Generated changelog." in release.notes("0.2.0", SHA)


def test_cli_version_output(github, monkeypatch, capsys):
    """Keep the Actions version output protocol intact."""
    Path("setup.py").write_text('setup(version="0.2.0")')
    monkeypatch.setattr(sys, "argv", ["release.py", "version"])
    release.main()
    assert capsys.readouterr().out == "version=0.2.0\n"
    assert github.calls == []


@pytest.mark.parametrize("wrong", ["version", "sha"])
def test_cli_rejects_unvalidated_checkout(github, monkeypatch, wrong):
    Path("setup.py").write_text('setup(version="0.2.0")')
    monkeypatch.setenv("VERSION", "0.1.0" if wrong == "version" else "0.2.0")
    monkeypatch.setenv("RELEASE_SHA", SHA)
    monkeypatch.setattr(sys, "argv", ["release.py", "prepare"])
    monkeypatch.setattr(release.subprocess, "check_output", lambda *a, **k: "b" * 40)
    with pytest.raises(ValueError, match=r"Validated version|validated commit"):
        release.main()
    assert github.calls == []


@pytest.mark.parametrize(("username", "password"), [("", "dummy"), ("dummy", ""), ("dummy", "dummy")])
def test_actual_upload_shell_checks_credentials_and_propagates_failure(tmp_path, username, password):
    workflow = (ROOT / ".github/workflows/python-publish.yml").read_text()
    upload = workflow.split("      - name: Upload validated distributions to PyPI\n", 1)[1]
    script = upload.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0]
    stub = tmp_path / "python"
    stub.write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$RECORD"\nexit 17\n')
    stub.chmod(0o755)
    record = tmp_path / "called"
    env = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"], TWINE_USERNAME=username, TWINE_PASSWORD=password, RECORD=str(record))
    result = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", textwrap.dedent(script)], env=env, check=False)
    if username and password:
        assert result.returncode == 17
        assert "-m twine upload --non-interactive --skip-existing dist/" in record.read_text()
    else:
        assert result.returncode != 0
        assert not record.exists()


def test_workflow_gates_upload_and_finalization_on_validation():
    """Static check only; actual GitHub job scheduling is not executed locally."""
    workflow = (ROOT / ".github/workflows/python-publish.yml").read_text()
    validator = workflow.split("\n  validate:\n", 1)[1].split("\n  publish:\n", 1)[0]
    assert "runs-on: ubuntu-24.04" in validator
    assert "branches: [main]" in workflow
    assert "python: ['3.10', '3.13', '3.14']" in validator
    assert "from pyporscheconnectapi.account import PorscheConnectAccount" in validator
    assert '"$RUNNER_TEMP/wheel-smoke/bin/porschecli" --help' in validator
    assert validator.index('cd "$RUNNER_TEMP"') < validator.index('bin/porschecli" --help')
    publisher = workflow.split("\n  publish:\n", 1)[1]
    assert "needs: [version, validate]" in publisher
    assert "github.event_name == 'push'" in publisher
    assert "github.repository == 'CJNE/pyporscheconnectapi'" in publisher
    assert "group: pypi-${{ needs.version.outputs.version }}" in publisher
    assert "cancel-in-progress: false" in publisher
    assert publisher.count("if: steps.prepare.outputs.publish == 'true'") == 2
    assert "--non-interactive --skip-existing dist/*" in publisher
    assert publisher.index("twine upload") < publisher.index("release.py finish")
    assert "actions/download-artifact@v8" in publisher
    assert "ref: ${{ needs.version.outputs.sha }}" in publisher
    assert "\n  release:\n" not in workflow  # No release-event chaining.


@pytest.mark.parametrize("filename", ["python-publish.yml", "ruff.yml"])
def test_every_ci_job_has_a_bounded_timeout(filename):
    """Prevent accidentally restoring the Actions default six-hour timeout."""
    workflow = (ROOT / ".github/workflows" / filename).read_text()
    jobs = re.split(r"(?m)^  [a-z][a-z0-9_-]*:\n", workflow.split("\njobs:\n", 1)[1])[1:]
    assert jobs
    for job in jobs:
        match = re.search(r"(?m)^    timeout-minutes: (\d+)$", job)
        assert match is not None
        assert 0 < int(match[1]) <= 15


def test_ci_enforces_hygiene_and_workflow_checks():
    """Run all non-Ruff hooks in CI; Ruff has its own check-only job."""
    workflow = (ROOT / ".github/workflows/ruff.yml").read_text()
    hygiene = workflow.split("\n  hygiene:\n", 1)[1]
    assert "pre-commit run --all-files --show-diff-on-failure" in hygiene
    assert "SKIP: ruff-check,ruff-format" in hygiene
    hooks = (ROOT / ".pre-commit-config.yaml").read_text()
    for hook in ("check-added-large-files", "check-yaml", "end-of-file-fixer", "trailing-whitespace", "actionlint"):
        assert f"- id: {hook}\n" in hooks
