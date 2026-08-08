from __future__ import annotations

import subprocess

import pytest

from defdiff.cli import main


def git(cwd, *args):
    subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "PATH": "/usr/bin:/bin",
            "HOME": str(cwd),
        },
    )


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")

    pkg = tmp_path / "reports"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("from .build import build_report\n")
    (pkg / "build.py").write_text(
        "from .output import publish\n"
        "\n"
        "def build_report(records):\n"
        "    report = normalize(records)\n"
        "    publish(report)\n"
        "\n"
        "def normalize(records):\n"
        "    return records\n"
    )
    (pkg / "output.py").write_text("def publish(report):\n    return report\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "v1")

    # In v2, normalize moves to a new module, the publish signature changes,
    # and build_report gets a branch.
    (pkg / "build.py").write_text(
        "from .output import publish\n"
        "from .normalize import normalize\n"
        "\n"
        "def build_report(records, *, include_drafts: bool = False):\n"
        "    report = normalize(records)\n"
        "    if include_drafts:\n"
        "        publish(report, include_drafts)\n"
    )
    (pkg / "normalize.py").write_text("def normalize(records):\n    return records\n")
    (pkg / "output.py").write_text(
        "def publish(report, include_drafts):\n    return report\n"
    )
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "v2")
    return tmp_path


def run_cli(repo, *args):
    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(["-C", str(repo), "--no-color", *args])
    return code, buf.getvalue()


def test_e2e_infers_build_report_entry(repo):
    code, out = run_cli(repo, "HEAD~1", "HEAD")
    assert code == 0
    assert "build_report —" in out
    # The entry-point signature changed.
    assert "def build_report(records)" in out
    assert "def build_report(records, *, include_drafts: bool = False)" in out
    # The moved definition is annotated instead of reported as removed and added.
    assert "(was reports/build.py)" in out
    # The new branch is present.
    assert "if include_drafts" in out


def test_e2e_range_syntax(repo):
    code, out = run_cli(repo, "HEAD~1..HEAD")
    assert code == 0
    assert "build_report —" in out


def test_e2e_explicit_entry(repo):
    code, out = run_cli(repo, "HEAD~1", "HEAD", "-e", "publish")
    assert code == 0
    assert "publish —" in out
    assert "def publish(report, include_drafts)" in out


def test_e2e_stat(repo):
    code, out = run_cli(repo, "HEAD~1", "HEAD", "--stat")
    assert code == 0
    assert "definitions changed" in out
    assert "→ reports.build.normalize → reports.normalize.normalize" in out


def test_e2e_worktree_default(repo):
    (repo / "reports" / "output.py").write_text(
        "def publish(report, include_drafts, extra):\n    return report\n"
    )
    code, out = run_cli(repo)
    assert code == 0
    assert "worktree" in out
    assert "def publish(report, include_drafts, extra)" in out


def test_e2e_no_changes(repo):
    code, out = run_cli(repo, "HEAD", "HEAD")
    assert code == 0
    assert "no call tree changes" in out


def test_e2e_path_filter(repo):
    code, out = run_cli(repo, "HEAD~1", "HEAD", "--stat", "--", "reports/output.py")
    assert code == 0
    assert "publish" in out
    assert "normalize" not in out
