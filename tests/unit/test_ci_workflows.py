from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

WORKFLOWS_DIR = Path(__file__).resolve().parents[2] / ".github" / "workflows"
CI_WORKFLOW = "ci.yml"
RELEASE_WORKFLOW = "release-docker.yml"
CI_JOB = "ci"
# A job `if:` that calls one of these replaces the implicit success(), so the job can run after its needs failed.
STATUS_FUNCTION = re.compile(r"\b(?:success|failure|always|cancelled)\s*\(")


def load_workflow(name: str) -> dict[str, Any]:
    # BaseLoader keeps every value a string, so the "on" key stays "on" instead of becoming True.
    return yaml.load((WORKFLOWS_DIR / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def job_needs(job: dict[str, Any]) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else needs


def test_should_push_images_only_after_ci_passes_when_a_release_tag_is_pushed():
    # given
    ci_triggers = load_workflow(CI_WORKFLOW)["on"]
    release_jobs = load_workflow(RELEASE_WORKFLOW)["jobs"]
    expected = (True, f"./.github/workflows/{CI_WORKFLOW}", ["build-desktop", "build-proxy"], [])

    # when
    pushing_jobs = sorted(
        job_id for job_id, job in release_jobs.items() if any(step.get("with", {}).get("push") == "true" for step in job.get("steps", []))
    )
    gate = (
        "workflow_call" in ci_triggers,
        release_jobs.get(CI_JOB, {}).get("uses"),
        pushing_jobs,
        [
            job_id
            for job_id in pushing_jobs
            if CI_JOB not in job_needs(release_jobs[job_id]) or STATUS_FUNCTION.search(release_jobs[job_id].get("if", ""))
        ],
    )

    # then
    assert gate == expected
