from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
DESKTOP_DOCKERFILE = REPO_ROOT / "desktop" / "Dockerfile"
CI_WORKFLOW = "ci.yml"
RELEASE_WORKFLOW = "release-docker.yml"
CI_JOB = "ci"
NGINX_JOB = "nginx-validate"
# A job `if:` that calls one of these replaces the implicit success(), so the job can run after its needs failed.
STATUS_FUNCTION = re.compile(r"\b(?:success|failure|always|cancelled)\s*\(")
DOCKER_BUILD_FILE = re.compile(r"\bdocker (?:buildx )?build\b.*?(?:--file|-f)[ =](\S+)")
DOCKER_PUSH_OR_LOGIN = re.compile(r"\bdocker (?:push|login)\b|--push\b|docker/login-action|docker/build-push-action")
SRP_SIMULATIONS_REPOSITORY = "Simba-Avionic/srp-simulations"
COMMIT_SHA = re.compile(r"[0-9a-f]{40}")
NGINX_IMAGE = re.compile(r"\bnginx:[\w.-]+")
ENV_EXPRESSION = re.compile(r"\$\{\{\s*env\.(\w+)\s*\}\}")


def load_workflow(name: str) -> dict[str, Any]:
    # BaseLoader keeps every value a string, so the "on" key stays "on" instead of becoming True.
    return yaml.load((WORKFLOWS_DIR / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def job_needs(job: dict[str, Any]) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else needs


def resolve_env(value: str, env: dict[str, str]) -> str:
    return ENV_EXPRESSION.sub(lambda match: env[match.group(1)], value)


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


def test_should_build_the_desktop_image_with_the_flutter_version_and_lockfile_ci_tests_when_reading_the_dockerfile():
    # given
    flutter_version = load_workflow(CI_WORKFLOW)["env"]["FLUTTER_VERSION"]
    required_lines = {f"ARG FLUTTER_VERSION={flutter_version}", "RUN flutter pub get --enforce-lockfile"}
    expected: set[str] = set()

    # when
    missing = required_lines - set(DESKTOP_DOCKERFILE.read_text(encoding="utf-8").splitlines())

    # then
    assert missing == expected


def test_should_build_both_images_without_pushing_in_a_job_that_always_runs_when_ci_runs():
    # given
    ci_jobs = load_workflow(CI_WORKFLOW)["jobs"]
    expected = {"proxy/Dockerfile", "desktop/Dockerfile"}

    # when
    built_dockerfiles = set()
    for job in ci_jobs.values():
        steps = job.get("steps", [])
        if "if" in job or "continue-on-error" in job or any(DOCKER_PUSH_OR_LOGIN.search(str(step)) for step in steps):
            continue
        for step in steps:
            if "if" not in step and "continue-on-error" not in step:
                built_dockerfiles.update(DOCKER_BUILD_FILE.findall(step.get("run", "")))

    # then
    assert built_dockerfiles == expected


def test_should_pin_srp_simulations_to_a_commit_and_refuse_the_builtin_simulator_when_a_job_runs_against_it():
    # given
    workflow = load_workflow(CI_WORKFLOW)
    expected = {"python-someip-integration": (True, ["true"]), "web-e2e-playwright": (True, ["true"])}

    # when
    simulator_jobs = {}
    for job_id, job in workflow["jobs"].items():
        steps = job.get("steps", [])
        refs = [
            resolve_env(step["with"].get("ref", ""), workflow.get("env", {}))
            for step in steps
            if step.get("with", {}).get("repository") == SRP_SIMULATIONS_REPOSITORY
        ]
        if refs:
            ci_values = [step["env"].get("CI") for step in steps if "SRP_SIMULATIONS_DIR" in step.get("env", {})]
            simulator_jobs[job_id] = (all(COMMIT_SHA.fullmatch(ref) for ref in refs), ci_values)

    # then
    assert simulator_jobs == expected


def test_should_validate_nginx_in_the_base_image_the_desktop_image_ships_when_ci_checks_the_template():
    # given
    final_stage = [line for line in DESKTOP_DOCKERFILE.read_text(encoding="utf-8").splitlines() if line.startswith("FROM ")][-1]
    expected = {final_stage.split()[1]}

    # when
    nginx_steps = load_workflow(CI_WORKFLOW)["jobs"][NGINX_JOB]["steps"]
    validated_images = {image for step in nginx_steps for image in NGINX_IMAGE.findall(step.get("run", ""))}

    # then
    assert validated_images == expected
