"""Small release helper; all GitHub operations go through the gh CLI."""

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

from packaging.version import Version


class ApiError(RuntimeError):
    def __init__(self, path, status):
        self.status = status
        super().__init__(f"GitHub API {path} failed (HTTP {status})")


def package_version():
    """Read the literal canonical version without executing setup.py."""
    tree = ast.parse(Path("setup.py").read_text())
    calls = [
        node.value
        for node in tree.body
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name) and node.value.func.id == "setup"
    ]
    if len(calls) != 1:
        msg = "Expected one top-level setup() call"
        raise ValueError(msg)
    values = [arg.value for arg in calls[0].keywords if arg.arg == "version"]
    if len(values) != 1:
        msg = "Expected one literal setup.py version"
        raise ValueError(msg)
    value = ast.literal_eval(values[0])
    parsed = Version(value)
    if str(parsed) != value or parsed.local or parsed.epoch or len(parsed.release) != 3:
        msg = "Use a canonical public X.Y.Z Python package version"
        raise ValueError(msg)
    if os.environ.get("GITHUB_REF_TYPE") == "tag" and os.environ["GITHUB_REF_NAME"] != value:
        msg_0 = "Pushed tag does not match setup.py version"
        raise ValueError(msg_0)
    return value, parsed.is_prerelease


def run_gh(args):
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=False)


def api(path, fields=None, missing=False):
    args = ["api", "--include", "repos/" + os.environ["GITHUB_REPOSITORY"] + "/" + path]
    if fields is not None:
        args += ["--method", "POST"]
        for name, value in fields.items():
            args += ["-f", name + "=" + value]
    result = run_gh(args)
    header, _, body = result.stdout.replace("\r\n", "\n").partition("\n\n")
    match = re.match(r"HTTP/\S+ (\d+)", header)
    status = int(match[1]) if match else None
    if result.returncode or status is None or status >= 400:
        if missing and status == 404:
            return None
        raise ApiError(path, status)
    return json.loads(body)


def command(args):
    if run_gh(args).returncode:
        raise RuntimeError("GitHub command failed: " + " ".join(args[:3]))


def release_for(version):
    release = api("releases/tags/" + quote(version, safe=""), missing=True)
    if release is not None:
        return release
    # The by-tag endpoint excludes drafts. Authenticated release listings include
    # them, which is essential both after draft creation and when resuming uploads.
    page = 1
    while True:
        releases = api(f"releases?per_page=100&page={page}")
        for release in releases:
            if release["tag_name"] == version:
                return release
        if len(releases) < 100:
            return None
        page += 1


def verify_tag(version, sha):
    ref = api("git/ref/tags/" + quote(version, safe=""), missing=True)
    if ref is None:
        return False
    obj = ref["object"]
    while obj["type"] == "tag":
        obj = api("git/tags/" + obj["sha"])["object"]
    if obj["type"] != "commit" or obj["sha"] != sha:
        msg = "Existing tag does not resolve to the validated commit"
        raise ValueError(msg)
    return True


def notes(version, sha):
    generated = api(
        "releases/generate-notes",
        {
            "tag_name": version,
            "target_commitish": sha,
        },
    )["body"]
    repo = re.escape(os.environ["GITHUB_REPOSITORY"])
    numbers = sorted(set(re.findall(r"https://github\.com/" + repo + r"/pull/(\d+)", generated)), key=int)
    changes = []
    for number in numbers:
        result = run_gh(
            [
                "pr",
                "view",
                number,
                "--repo",
                os.environ["GITHUB_REPOSITORY"],
                "--json",
                "number,author,title,body,files",
            ],
        )
        if result.returncode:
            raise RuntimeError("Could not read release pull request " + number)
        pr = json.loads(result.stdout)
        relevant = any(f["path"].startswith("pyporscheconnectapi/") or f["path"] in ("setup.py", "setup.cfg", "pyproject.toml") for f in pr["files"])
        if pr["author"]["is_bot"] or not relevant or re.fullmatch(r"Version \d+\.\d+\.\d+\S*", pr["title"], re.IGNORECASE):
            continue
        prose = "\n".join(line for line in (pr.get("body") or "").replace("\r", "").splitlines() if not re.match(r"^\s*#{1,6}\s", line)).strip()
        paragraph = re.split(r"\n\s*\n", prose)[0] if prose else pr["title"]
        changes.append("- {} (#{})".format(" ".join(paragraph.split()), pr["number"]))
    if not changes:
        changes = ["- No user-facing library changes were described in the merged pull requests."]
    template = Path(".github/RELEASE_TEMPLATE.md").read_text()
    return template.replace("{changes}", "\n".join(changes)).replace("{changelog}", generated)


def prepare(version, prerelease, sha):
    # This runs inside the version-scoped publisher lock, after validation.
    release = release_for(version)
    if release is not None and not release["draft"]:
        print("publish=false")
        return
    tagged = verify_tag(version, sha)
    if release is not None:
        if not tagged or release["prerelease"] != prerelease:
            msg = "Existing draft does not match the intended release"
            raise ValueError(msg)
    else:
        # Fail before creating a tag if generating release notes is unavailable.
        body = notes(version, sha)
        if not tagged:
            try:
                api("git/refs", {"ref": "refs/tags/" + version, "sha": sha})
            except ApiError as error:
                # An explicit tag push may race this job. Never move a tag.
                if error.status != 422 or not verify_tag(version, sha):
                    raise
        Path("release-notes.md").write_text(body)
        args = [
            "release",
            "create",
            version,
            "--repo",
            os.environ["GITHUB_REPOSITORY"],
            "--verify-tag",
            "--draft",
            "--title",
            "Version " + version,
            "--notes-file",
            "release-notes.md",
        ]
        if prerelease:
            args += ["--prerelease"]
        command(args)
    print("publish=true")


def finish(version, prerelease, sha):
    if not verify_tag(version, sha):
        msg = "Release tag disappeared"
        raise ValueError(msg)
    release = release_for(version)
    if release is None or release["prerelease"] != prerelease:
        msg = "Release disappeared or prerelease flag changed"
        raise ValueError(msg)
    if release["draft"]:
        command(
            [
                "release",
                "edit",
                version,
                "--repo",
                os.environ["GITHUB_REPOSITORY"],
                "--draft=false",
            ],
        )


def main():
    version, prerelease = package_version()
    mode = sys.argv[1]
    if mode == "version":
        print("version=" + version)
        return
    if version != os.environ["VERSION"]:
        msg = "Validated version differs from checkout"
        raise ValueError(msg)
    sha = os.environ["RELEASE_SHA"]
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if actual != sha:
        msg = "Checkout differs from validated commit"
        raise ValueError(msg)
    if mode == "prepare":
        prepare(version, prerelease, sha)
    elif mode == "finish":
        finish(version, prerelease, sha)
    else:
        msg = "Unknown release mode"
        raise ValueError(msg)


if __name__ == "__main__":
    main()
