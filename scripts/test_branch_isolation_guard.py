"""Unit tests for the branch-isolation guard script.

# Feature: fly-io-migration, Requirement 2: Isolated Migration Branch

These tests exercise ``scripts/branch_isolation_guard.py``'s public and
module-private API to enforce Requirement 2 Acceptance Criteria 3 and 4: the
migration branch may *add* fly.io config files but must not *modify* or
*remove* any Render/Vercel-owned configuration file.

Validates: Requirements 2.3, 2.4

Two independent testing avenues are used (see the guard module docstring):

A) **Monkeypatched helper** -- patch ``_git_diff_name_status`` to return canned
   ``git diff --name-status`` output, unit-testing the parsing/classification
   logic in isolation without spawning git.
B) **Real temporary git repo** -- build a throwaway repo with ``main`` and
   ``migration-fly-io`` branches and run the real ``git diff`` end to end.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from scripts import branch_isolation_guard as guard
from scripts.branch_isolation_guard import (
    GitUnavailableError,
    check_protected_paths,
    main,
)


# ---------------------------------------------------------------------------
# Avenue A: monkeypatched-helper unit tests (fast, no git)
# ---------------------------------------------------------------------------


def _patch_diff(monkeypatch, mapping):
    """Patch ``_git_diff_name_status`` to return canned output per path.

    ``mapping`` maps a protected path to the raw ``--name-status`` string the
    fake git should return for it. Unlisted paths return an empty string
    (git's "no change" output).
    """

    def fake_diff(base_ref, migration_ref, path, repo_dir=None):
        return mapping.get(path, "")

    monkeypatch.setattr(guard, "_git_diff_name_status", fake_diff)


def test_modified_protected_file_is_flagged(monkeypatch):
    """A Modified (M) protected file is reported as a violation."""
    _patch_diff(monkeypatch, {"Procfile": "M\tProcfile\n"})
    result = check_protected_paths(protected_paths=["Procfile"])
    assert result == ["Procfile"]


def test_deleted_protected_file_is_flagged(monkeypatch):
    """A Deleted (D) protected file is reported as a violation."""
    _patch_diff(monkeypatch, {"render.yaml": "D\trender.yaml\n"})
    result = check_protected_paths(protected_paths=["render.yaml"])
    assert result == ["render.yaml"]


def test_renamed_protected_file_is_flagged(monkeypatch):
    """A Renamed (R100) protected file is reported as a violation.

    Rename lines carry a similarity-score suffix and two paths
    (``R100\told\tnew``); only the leading ``R`` matters.
    """
    _patch_diff(monkeypatch, {"vercel.json": "R100\tvercel.json\tvercel.new.json\n"})
    result = check_protected_paths(protected_paths=["vercel.json"])
    assert result == ["vercel.json"]


def test_added_only_protected_file_is_not_flagged(monkeypatch):
    """An Added (A) file is NOT a violation -- adding config is legitimate."""
    _patch_diff(monkeypatch, {"vercel.json": "A\tvercel.json\n"})
    result = check_protected_paths(protected_paths=["vercel.json"])
    assert result == []


def test_no_change_is_not_flagged(monkeypatch):
    """An unchanged/absent protected file (empty git output) is not flagged."""
    _patch_diff(monkeypatch, {})  # every path returns ""
    result = check_protected_paths(protected_paths=["Procfile", "render.yaml"])
    assert result == []


def test_multiple_paths_returns_only_violations_sorted(monkeypatch):
    """With a mix of changed/unchanged paths, only the violating ones are
    returned, sorted and de-duplicated."""
    _patch_diff(
        monkeypatch,
        {
            "render.yaml": "M\trender.yaml\n",  # violation
            "vercel.json": "A\tvercel.json\n",  # added-only, not a violation
            "Procfile": "D\tProcfile\n",  # violation
            "netlify.toml": "",  # unchanged
        },
    )
    result = check_protected_paths(
        protected_paths=["render.yaml", "vercel.json", "Procfile", "netlify.toml"],
    )
    assert result == ["Procfile", "render.yaml"]  # sorted


def test_copy_status_counts_as_addition_not_violation(monkeypatch):
    """A Copy (C) status is not in VIOLATION_STATUSES, so it is not flagged."""
    _patch_diff(monkeypatch, {"render.yaml": "C100\trender.yaml\trender.copy.yaml\n"})
    result = check_protected_paths(protected_paths=["render.yaml"])
    assert result == []


def test_multiline_output_flags_when_any_line_is_a_violation(monkeypatch):
    """If git reports multiple lines for a path, a single violating line
    (e.g. a directory prefix reporting both an added and a modified file)
    marks the path as violated."""
    _patch_diff(
        monkeypatch,
        {".vercel": "A\t.vercel/added.txt\nM\t.vercel/project.json\n"},
    )
    result = check_protected_paths(protected_paths=[".vercel"])
    assert result == [".vercel"]


# ---------------------------------------------------------------------------
# _is_violation classification helper (module-private, imported for testing)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line, expected",
    [
        ("M\tProcfile", True),
        ("D\trender.yaml", True),
        ("R100\told\tnew", True),
        ("A\tvercel.json", False),
        ("C75\told\tnew", False),
        ("", False),
        ("   ", False),
        ("\t\t", False),
    ],
)
def test_is_violation_classification(line, expected):
    """``_is_violation`` classifies M/D/R as violations and A/C/blank as not."""
    assert guard._is_violation(line) is expected


def test_violation_statuses_constant():
    """The violation set is exactly {M, D, R} (A is intentionally excluded)."""
    assert guard.VIOLATION_STATUSES == frozenset({"M", "D", "R"})
    assert "A" not in guard.VIOLATION_STATUSES


# ---------------------------------------------------------------------------
# CLI / main() exit codes (monkeypatched core)
# ---------------------------------------------------------------------------


def test_main_returns_zero_when_clean(monkeypatch):
    """main() returns 0 when no protected file is modified/removed."""
    monkeypatch.setattr(guard, "check_protected_paths", lambda *a, **k: [])
    assert main([]) == 0


def test_main_returns_one_on_violation(monkeypatch):
    """main() returns 1 when a protected file is modified/removed."""
    monkeypatch.setattr(guard, "check_protected_paths", lambda *a, **k: ["Procfile"])
    assert main([]) == 1


def test_main_returns_two_on_git_unavailable(monkeypatch):
    """main() returns 2 (operational error) when git is unavailable."""

    def boom(*a, **k):
        raise GitUnavailableError("git executable not found")

    monkeypatch.setattr(guard, "check_protected_paths", boom)
    assert main([]) == 2


def test_main_returns_two_on_bad_ref(monkeypatch):
    """main() returns 2 when a ref cannot be resolved (CalledProcessError)."""

    def boom(*a, **k):
        raise subprocess.CalledProcessError(
            returncode=128, cmd=["git", "diff"], stderr="bad revision"
        )

    monkeypatch.setattr(guard, "check_protected_paths", boom)
    assert main([]) == 2


# ---------------------------------------------------------------------------
# Avenue B: real temporary git repo integration tests
# ---------------------------------------------------------------------------

_GIT = shutil.which("git")


def _run_git(repo_dir, *args):
    """Run a git command in ``repo_dir``, isolated from global/user config."""
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    )


def _write(repo_dir, rel_path, content):
    target = repo_dir / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


@pytest.fixture()
def base_repo(tmp_path):
    """A git repo with a ``main`` branch carrying a committed ``Procfile``.

    Returns the repo path; the caller creates/uses ``migration-fly-io``.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _run_git(repo, "init")
    _write(repo, "Procfile", "web: gunicorn app:app\n")
    _write(repo, "README.md", "base\n")
    _run_git(repo, "add", "-A")
    _run_git(repo, "commit", "-m", "base commit")
    # Force the base branch name to `main` regardless of git's default.
    _run_git(repo, "branch", "-M", "main")
    return repo


@pytest.mark.skipif(_GIT is None, reason="git executable not available")
def test_real_repo_flags_modified_protected_file(base_repo):
    """End to end: modifying Procfile on migration-fly-io is flagged."""
    _run_git(base_repo, "checkout", "-b", "migration-fly-io")
    _write(base_repo, "Procfile", "web: gunicorn app:app --workers 4\n")
    _run_git(base_repo, "add", "-A")
    _run_git(base_repo, "commit", "-m", "modify Procfile on migration")

    result = check_protected_paths(
        base_ref="main",
        migration_ref="migration-fly-io",
        protected_paths=["Procfile"],
        repo_dir=str(base_repo),
    )
    assert result == ["Procfile"]


@pytest.mark.skipif(_GIT is None, reason="git executable not available")
def test_real_repo_flags_deleted_protected_file(base_repo):
    """End to end: deleting Procfile on migration-fly-io is flagged."""
    _run_git(base_repo, "checkout", "-b", "migration-fly-io")
    _run_git(base_repo, "rm", "Procfile")
    _run_git(base_repo, "commit", "-m", "remove Procfile on migration")

    result = check_protected_paths(
        base_ref="main",
        migration_ref="migration-fly-io",
        protected_paths=["Procfile"],
        repo_dir=str(base_repo),
    )
    assert result == ["Procfile"]


@pytest.mark.skipif(_GIT is None, reason="git executable not available")
def test_real_repo_passes_when_only_adding_fly_config(base_repo):
    """End to end: adding backend/fly.toml (no protected file touched) passes."""
    _run_git(base_repo, "checkout", "-b", "migration-fly-io")
    _write(base_repo, "backend/fly.toml", "app = 'coiffeuse-backend'\n")
    _run_git(base_repo, "add", "-A")
    _run_git(base_repo, "commit", "-m", "add fly.toml on migration")

    result = check_protected_paths(
        base_ref="main",
        migration_ref="migration-fly-io",
        protected_paths=["Procfile"],
        repo_dir=str(base_repo),
    )
    assert result == []
