"""Refuse a pull request that changes the installed package without a new version.

Runs on the tested merge commit and again on main. It only reads Git and files, and never
tags or publishes. BASE_SHA is the commit before the change.
"""

import ast
import os
import re
import subprocess
import tomllib
from pathlib import Path


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def version_parts(version):
    if not re.fullmatch(r"(0|[1-9]\d*)(\.(0|[1-9]\d*)){2}", version):
        raise ValueError("Invalid release version %s" % version)
    return tuple(map(int, version.split(".")))


def installed_parts(manifest):
    """What pyproject.toml says about installing and running, without the descriptive metadata."""
    project = manifest["project"]
    return ({key: project.get(key) for key in ("name", "requires-python", "dependencies",
                                               "optional-dependencies", "scripts")},
            manifest["build-system"], manifest.get("tool", {}).get("setuptools"))


def check_same_version(version):
    module = ast.parse(Path("src/nanoodle/__init__.py").read_text(encoding="utf-8"))
    declared = [ast.literal_eval(node.value) for node in module.body
                if isinstance(node, ast.Assign) and node.targets[0].id == "__version__"]
    if declared != [version]:
        raise ValueError("__version__ in src/nanoodle/__init__.py is %s, pyproject.toml says %s" % (declared, version))
    if not re.search(r"^## %s\b" % re.escape(version), Path("CHANGELOG.md").read_text(encoding="utf-8"), re.M):
        raise ValueError("CHANGELOG.md has no section for %s" % version)


def check_release(base):
    manifest = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    version = manifest["project"]["version"]
    check_same_version(version)
    if not re.fullmatch(r"[0-9a-f]{40}", base or "") or base == "0" * 40:
        return "No earlier commit to compare with"
    previous = tomllib.loads(git("show", base + ":pyproject.toml"))["project"]["version"]
    tag = "v" + version
    tagged = git("tag", "--list", tag) == tag
    if version != previous:
        if version_parts(version) <= version_parts(previous):
            raise ValueError("The version must increase from %s" % previous)
        if tagged and git("rev-parse", "refs/tags/%s^{commit}" % tag) != git("rev-parse", "HEAD"):
            raise ValueError("%s already exists on another commit. Choose a new version." % tag)
        return "Release nanoodle %s" % version

    # Compare with the release, so that a docs-only change cannot carry an earlier unversioned
    # one along. The tag can still be missing while that release is being published.
    ref = "refs/tags/" + tag if tagged else base
    changed = git("diff", "--name-only", "--no-renames", ref, "HEAD", "--", "src").splitlines()
    if changed or installed_parts(tomllib.loads(git("show", ref + ":pyproject.toml"))) != installed_parts(manifest):
        raise ValueError("nanoodle %s has changes to the installed package without a new version. "
                         "Raise it in pyproject.toml and src/nanoodle/__init__.py." % version)
    return "No changes to the installed package since %s" % ref


if __name__ == "__main__":
    try:
        print(check_release(os.environ.get("BASE_SHA")))
    except ValueError as error:
        raise SystemExit(str(error))
