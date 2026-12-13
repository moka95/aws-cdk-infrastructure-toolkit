"""Exercise release tag validation before it can invoke Git or import package code."""

import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("tag", ["main", "v0.2.1;echo bad", "--help", "v0.2.1\n", "v0.2.1/other"])
def test_release_rejects_non_version_tag_before_running_git(monkeypatch, tag):
    module = runpy.run_path(str(ROOT / "scripts/verify_release.py"))
    monkeypatch.setenv("RELEASE_TAG", tag)
    with pytest.raises(SystemExit, match="exact"):
        module["main"]()


def test_release_rejects_version_mismatch(monkeypatch):
    module = runpy.run_path(str(ROOT / "scripts/verify_release.py"))
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("RELEASE_TAG", "v9.9.9")
    with pytest.raises(SystemExit, match="versions disagree"):
        module["main"]()
