"""Branch-isolation guard for the fly.io migration branch.

# Feature: fly-io-migration, Requirement 2: Isolated Migration Branch

This script enforces Requirement 2 Acceptance Criteria 3 and 4: the migration
branch (``migration-fly-io``) may *add* fly.io configuration files, but it must
not *modify* or *remove* any configuration file the Render_Deployment or
Vercel_Deployment rely on. It does so by running

    git diff --name-status <base_ref>...<migration_ref> -- <path>

for every protected path and failing if any of them is reported as Modified
(``M``), Deleted (``D``), or Renamed (``R``) on the migration branch relative to
the production branch (``main``). ``A...B`` (three-dot) diffs against the merge
base of ``A`` and ``B``, so the comparison reflects only what the migration
branch changed, not commits that landed on ``main`` in the meantime.

What counts as "protected" (and what does NOT)
----------------------------------------------
:data:`PROTECTED_PATHS` is intentionally the set of *deployment-platform
configuration files* that are specific to Render/Vercel — the files those
platforms read to build and start the app. It is **NOT** the set of shared
application source files.

This distinction matters: the fly.io migration legitimately and intentionally
changed shared backend application code (``backend/app.py`` and
``backend/config.py`` — env-var validation, the CORS allow-list, the SQLite WAL
pragma, and removal of the Postgres-only engine options, per tasks 1.3/1.5/1.8/
1.9). That shared code is run by Render too once the branch is merged, so those
changes are expected and correct — they must NOT be flagged as violations.
Only platform-config files that Render/Vercel own and that the migration has no
business editing belong in :data:`PROTECTED_PATHS`.

As the design notes, this repo currently has no ``render.yaml`` / ``vercel.json``
(Render builds the backend with buildpacks and Vercel uses its CRA preset), so
most protected paths do not exist on disk today. The guard is written so that a
protected path which is *absent* on both branches, or *unchanged*, simply
produces no violation — the check passes cleanly. The Migration_Engineer can
edit :data:`PROTECTED_PATHS` to add any Render/Vercel platform-config file that
later comes to exist.

Testing avenues (see task 9.4)
------------------------------
:func:`check_protected_paths` shells out to git through the small helper
:func:`_git_diff_name_status`, which returns the raw ``--name-status`` output
for a single path. This factoring gives task 9.4's unit tests two independent
ways to exercise the logic:

1. **Real temporary git repo** — build a throwaway repo with a ``main`` branch
   and a ``migration-fly-io`` branch, commit a protected file, modify/delete it
   on the migration branch, and point ``repo_dir`` at that repo. This exercises
   the real ``git diff`` invocation end to end.
2. **Monkeypatched helper** — patch :func:`_git_diff_name_status` to return
   canned ``name-status`` output (e.g. ``"M\tProcfile\n"``) without any git
   process at all, to unit-test the parsing/classification logic in isolation.
"""

from __future__ import annotations

import subprocess
import sys

__all__ = [
    "PROTECTED_PATHS",
    "VIOLATION_STATUSES",
    "GitUnavailableError",
    "check_protected_paths",
]

# ---------------------------------------------------------------------------
# Protected file set
# ---------------------------------------------------------------------------
# Render/Vercel-owned deployment-platform configuration files. This is the
# platform-config set ONLY — NOT shared application code (which the migration
# legitimately changes; see the module docstring). Edit this list to add any
# platform-config file that comes to exist in the repo. A path listed here that
# does not exist on either branch is simply never reported as a violation.
PROTECTED_PATHS: list[str] = [
    # Render
    "render.yaml",
    "render.yml",
    "Procfile",  # Render's process entrypoint, if one is ever added
    # Vercel
    "vercel.json",
    ".vercel",  # Vercel project directory (matches files under it)
    # Netlify (listed defensively in case the frontend ever uses it)
    "netlify.toml",
]

# git ``--name-status`` status letters that count as "modified or removed" for
# Requirement 2 Acceptance Criteria 3/4. Added (``A``) is intentionally NOT a
# violation: adding a brand-new fly.io config file is exactly what the migration
# branch is supposed to do. Renames (``R``) and copies (``C``) carry a
# similarity score suffix (e.g. ``R100``), so we match on the leading letter.
VIOLATION_STATUSES: frozenset[str] = frozenset({"M", "D", "R"})


class GitUnavailableError(RuntimeError):
    """Raised when git itself cannot be run (not installed / not on PATH)."""


def _git_diff_name_status(
    base_ref: str,
    migration_ref: str,
    path: str,
    repo_dir: str | None = None,
) -> str:
    """Return the raw ``git diff --name-status`` output for a single path.

    Runs ``git diff --name-status <base_ref>...<migration_ref> -- <path>`` in
    ``repo_dir`` (or the current working directory when ``None``) and returns
    the captured stdout verbatim. Each output line looks like ``"M\tProcfile"``
    or ``"R100\told\tnew"``. Returns an empty string when git reports no change
    for the path.

    This helper is deliberately tiny and side-effect-free beyond invoking git,
    so tests can monkeypatch it to return canned output (see the module
    docstring, testing avenue 2).

    :raises GitUnavailableError: if the git executable cannot be found.
    :raises subprocess.CalledProcessError: if git runs but exits non-zero, e.g.
        because one of the refs does not exist. Callers translate this into a
        clear message.
    """
    try:
        completed = subprocess.run(
            [
                "git",
                "diff",
                "--name-status",
                f"{base_ref}...{migration_ref}",
                "--",
                path,
            ],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            check=True,
        )
    except FileNotFoundError as exc:  # git not installed / not on PATH
        raise GitUnavailableError(
            "git executable not found; cannot run branch-isolation guard"
        ) from exc
    return completed.stdout


def _is_violation(status_line: str) -> bool:
    """Return True if a single ``--name-status`` line represents a violation.

    A line's leading token is the status code (``M``, ``D``, ``A``, or
    ``R<score>``/``C<score>``). Only the first character is significant for our
    classification, and only ``M``/``D``/``R`` count as a violation (see
    :data:`VIOLATION_STATUSES`).
    """
    stripped = status_line.strip()
    if not stripped:
        return False
    status_code = stripped.split("\t", 1)[0].split()[0]
    return status_code[:1] in VIOLATION_STATUSES


def check_protected_paths(
    base_ref: str = "main",
    migration_ref: str = "migration-fly-io",
    protected_paths: list[str] | None = None,
    repo_dir: str | None = None,
) -> list[str]:
    """Return the protected paths modified or removed on the migration branch.

    For each path in ``protected_paths`` (defaulting to :data:`PROTECTED_PATHS`),
    run ``git diff --name-status <base_ref>...<migration_ref> -- <path>`` and
    collect the path if git reports it as Modified (``M``), Deleted (``D``), or
    Renamed (``R``). Added (``A``) files are ignored because adding new fly.io
    config is legitimate — only "modified or removed" changes to existing
    Render/Vercel files are violations (Requirement 2 Acceptance Criteria 3/4).

    :param base_ref: the production branch to diff against (default ``main``).
    :param migration_ref: the migration branch (default ``migration-fly-io``).
    :param protected_paths: paths/prefixes to check; defaults to
        :data:`PROTECTED_PATHS`.
    :param repo_dir: repository directory to run git in; ``None`` uses the
        current working directory. Tests point this at a temporary repo.
    :returns: the sorted, de-duplicated list of violating protected paths.
        An empty list means no protected file was modified or removed (OK).

    :raises GitUnavailableError: if git is not installed.
    :raises subprocess.CalledProcessError: if either ref cannot be resolved.
        The core function surfaces this so callers can decide how to react;
        the CLI (:func:`main`) turns it into an informative message.
    """
    if protected_paths is None:
        protected_paths = PROTECTED_PATHS

    violations: set[str] = set()
    for path in protected_paths:
        raw = _git_diff_name_status(base_ref, migration_ref, path, repo_dir)
        for line in raw.splitlines():
            if _is_violation(line):
                violations.add(path)
                break

    return sorted(violations)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint: check protected paths and return a process exit code.

    Usage::

        python -m scripts.branch_isolation_guard [base_ref] [migration_ref]

    ``base_ref`` defaults to ``main`` and ``migration_ref`` to
    ``migration-fly-io``. Prints ``OK`` and returns 0 when no protected file was
    modified or removed; prints the violating files and returns 1 otherwise.
    Returns 2 for an operational error (git missing, or a ref that cannot be
    resolved) so it is distinguishable from an actual policy violation.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    base_ref = args[0] if len(args) >= 1 else "main"
    migration_ref = args[1] if len(args) >= 2 else "migration-fly-io"

    try:
        violations = check_protected_paths(base_ref, migration_ref)
    except GitUnavailableError as exc:
        print(f"branch-isolation guard: {exc}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        print(
            "branch-isolation guard: could not diff "
            f"{base_ref}...{migration_ref} "
            f"(is one of the refs missing locally?): {stderr}",
            file=sys.stderr,
        )
        return 2

    if violations:
        print(
            "branch-isolation guard FAILED: the migration branch "
            f"({migration_ref}) modified or removed Render/Vercel-owned "
            f"config files relative to {base_ref}:",
            file=sys.stderr,
        )
        for path in violations:
            print(f"  - {path}", file=sys.stderr)
        print(
            "Revert these changes on the migration branch so the "
            "Render/Vercel configuration remains as it was (Requirement 2 "
            "Acceptance Criterion 4).",
            file=sys.stderr,
        )
        return 1

    print(
        f"OK: no Render/Vercel-owned config file was modified or removed on "
        f"{migration_ref} relative to {base_ref}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
