"""Static tests for the Fly.io GitHub Actions deploy workflow.

# Feature: fly-io-migration

Validates: Requirements 10.2 (primary), with supporting assertions for
Requirements 10.3, 10.4, and 10.5.

These tests parse ``.github/workflows/deploy-fly.yml`` and assert static facts
about its trigger scope and job structure. They are static (no network, no
container, no ``flyctl`` execution) and safe to run in CI.

YAML quirk (important): PyYAML implements the YAML 1.1 spec, in which the bare
word ``on`` is a *boolean* literal (like ``yes``/``no``/``off``). As a result,
``yaml.safe_load`` parses the top-level ``on:`` mapping key as the Python
boolean ``True`` rather than the string ``"on"``. GitHub Actions itself uses
YAML 1.2 semantics where ``on`` stays a string, so the workflow file is
correct as written — but our parser needs to look up the key robustly. The
``_get_on_section`` helper below handles this by checking both ``True`` and
``"on"``.
"""

from __future__ import annotations

import os

import pytest

yaml = pytest.importorskip("yaml")

# Repo-root-relative path to the workflow under test.
_WORKFLOW_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    ".github",
    "workflows",
    "deploy-fly.yml",
)

MAIN_BRANCH = "main"
MIGRATION_BRANCH = "migration-fly-io"


@pytest.fixture(scope="module")
def workflow_text() -> str:
    """Raw text of the deploy workflow file."""
    with open(_WORKFLOW_PATH, "r", encoding="utf-8") as fh:
        return fh.read()


@pytest.fixture(scope="module")
def workflow(workflow_text: str) -> dict:
    """Parsed workflow document."""
    data = yaml.safe_load(workflow_text)
    assert isinstance(data, dict), "workflow YAML did not parse to a mapping"
    return data


def _get_on_section(workflow: dict):
    """Return the ``on:`` section, tolerating the YAML 1.1 ``on -> True`` quirk.

    PyYAML parses the bare key ``on`` as the boolean ``True``; a YAML 1.2 parser
    (and GitHub Actions) keeps it as the string ``"on"``. Check both.
    """
    if True in workflow:
        return workflow[True]
    return workflow.get("on")


def _push_branches(workflow: dict) -> list:
    """Return the list under ``on.push.branches``."""
    on_section = _get_on_section(workflow)
    assert isinstance(on_section, dict), "'on' section is missing or not a mapping"
    push = on_section.get("push")
    assert isinstance(push, dict), "'on.push' section is missing or not a mapping"
    branches = push.get("branches")
    assert isinstance(branches, list), "'on.push.branches' is missing or not a list"
    return branches


# --- Requirement 10.2: trigger branch scope -------------------------------


def test_workflow_file_exists() -> None:
    assert os.path.isfile(_WORKFLOW_PATH), f"workflow not found at {_WORKFLOW_PATH}"


def test_push_branches_contains_main(workflow: dict) -> None:
    """on.push.branches must include the production branch (main). (Req 10.2)"""
    assert MAIN_BRANCH in _push_branches(workflow)


def test_push_branches_excludes_migration_branch(workflow: dict) -> None:
    """on.push.branches must NOT include the Migration_Branch. (Req 10.2)"""
    assert MIGRATION_BRANCH not in _push_branches(workflow)


# --- Requirement 10.3: both services deploy in parallel -------------------


def test_both_deploy_jobs_exist(workflow: dict) -> None:
    """Both backend and frontend deploy jobs must be defined. (Req 10.3)"""
    jobs = workflow.get("jobs")
    assert isinstance(jobs, dict), "'jobs' section is missing or not a mapping"
    assert "deploy-backend" in jobs
    assert "deploy-frontend" in jobs


def test_deploy_jobs_have_no_needs_dependency(workflow: dict) -> None:
    """Neither deploy job declares 'needs:', so they run in parallel. (Req 10.3)"""
    jobs = workflow["jobs"]
    for job_name in ("deploy-backend", "deploy-frontend"):
        assert "needs" not in jobs[job_name], (
            f"job '{job_name}' should not declare a 'needs:' dependency"
        )


# --- Requirement 10.4: token comes from a secret, none committed ----------


def test_jobs_reference_fly_api_token_secret(workflow_text: str) -> None:
    """FLY_API_TOKEN must be sourced from the GitHub Actions secret. (Req 10.4)"""
    assert "${{ secrets.FLY_API_TOKEN }}" in workflow_text


def test_no_hardcoded_fly_token_literal(workflow_text: str) -> None:
    """No fly.io token literal (fly.io tokens start with 'FlyV1 ...') may be
    committed to the workflow file. (Req 10.4)"""
    assert "FlyV1" not in workflow_text, "a fly.io token literal appears committed"


# --- Requirement 10.5: a failing deploy step fails the run ----------------


def test_deploy_steps_invoke_flyctl_deploy(workflow: dict) -> None:
    """Each job runs 'flyctl deploy'; a non-zero exit fails the step (and run),
    since no step suppresses failure via 'continue-on-error'. (Req 10.5)"""
    jobs = workflow["jobs"]
    for job_name in ("deploy-backend", "deploy-frontend"):
        job = jobs[job_name]
        assert job.get("continue-on-error") in (None, False), (
            f"job '{job_name}' must not suppress failures with continue-on-error"
        )
        steps = job.get("steps")
        assert isinstance(steps, list) and steps, f"job '{job_name}' has no steps"
        run_cmds = [s.get("run", "") for s in steps if isinstance(s, dict)]
        assert any("flyctl deploy" in cmd for cmd in run_cmds), (
            f"job '{job_name}' must run 'flyctl deploy'"
        )
        for step in steps:
            if isinstance(step, dict):
                assert step.get("continue-on-error") in (None, False), (
                    f"a step in '{job_name}' suppresses failures with "
                    "continue-on-error"
                )
