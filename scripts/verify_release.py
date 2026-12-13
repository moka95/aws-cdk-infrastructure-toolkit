"""Fail closed unless a release uses a version tag matching both package version declarations."""

import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path


def main() -> None:
    tag = os.environ["RELEASE_TAG"]
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise SystemExit("release must use an exact vMAJOR.MINOR.PATCH tag")
    version = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    source = Path("src/cdk_toolkit/__init__.py").read_text()
    runtime = Path("src/cdk_toolkit/lambda_assets/toolkit_runtime/__init__.py").read_text()
    if tag != f"v{version}" or any(f'__version__ = "{version}"' not in s
                                  for s in (source, runtime)):
        raise SystemExit("tag and package/runtime versions disagree")
    git = shutil.which("git")
    if git is None:
        raise SystemExit("git is required")
    # Validated tag and commit IDs are passed as separate arguments, without a shell.
    commit = subprocess.check_output(  # noqa: S603
        [git, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}"], text=True).strip()
    head = subprocess.check_output([git, "rev-parse", "HEAD"], text=True).strip()  # noqa: S603
    if commit != head:
        raise SystemExit("checkout does not match the release tag")
    subprocess.run([git, "merge-base", "--is-ancestor", head, "origin/main"], check=True)  # noqa: S603
    print(f"Verified {tag} at {commit}")


if __name__ == "__main__":
    main()
