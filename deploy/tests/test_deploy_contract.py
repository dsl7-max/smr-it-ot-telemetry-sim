"""US-406: the jump-host deploy rules that a compose, workflow or script edit could silently break."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1]
WORKFLOW = DEPLOY.parent / ".github" / "workflows" / "deploy.yml"
SCRIPT = DEPLOY / "deploy-stack.ps1"
OT_STACKS = ("docker-compose.plant.yml", "docker-compose.control-room.yml")
STACKS = (*OT_STACKS, "docker-compose.enterprise-it.yml")
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
IMAGE_VAR = re.compile(r"^\$\{(\w+_IMAGE):-citadel/[\w-]+:dev\}$")


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _images(stack: str) -> list[str]:
    return re.findall(r"^ {4}image: (\S+)", _text(DEPLOY / stack), flags=re.MULTILINE)


def _image_vars() -> set[str]:
    return {m.group(1) for stack in STACKS for image in _images(stack) if (m := IMAGE_VAR.match(image))}


def _deploy_job() -> str:
    return _text(WORKFLOW).split("\n  deploy:\n", 1)[1]


@pytest.mark.parametrize("stack", OT_STACKS)
def test_ot_stacks_have_no_bind_mounts(stack: str) -> None:
    """A bind mount would resolve on the remote PC, where the repo does not exist."""
    assert not re.findall(r"^\s+- [\"']?[./~$][^\s:]*:/", _text(DEPLOY / stack), flags=re.MULTILINE)


@pytest.mark.parametrize("stack", STACKS)
def test_every_image_is_digest_pinned_or_supplied_by_ci(stack: str) -> None:
    images = _images(stack)
    assert images
    for image in images:
        assert DIGEST.search(image) or IMAGE_VAR.match(image), image


def test_broker_base_image_is_digest_pinned() -> None:
    base = re.findall(r"^FROM (\S+)", _text(DEPLOY / "mosquitto" / "Dockerfile"), flags=re.MULTILINE)
    assert base and all(DIGEST.search(ref) for ref in base)


def test_ci_hands_every_published_digest_to_the_deploy_job() -> None:
    workflow, job = _text(WORKFLOW), _deploy_job()
    assert len(_image_vars()) == 5
    for var in _image_vars():
        assert f"{var}:citadel/" in workflow, f"{var} is not published"
        assert f"{var}: ${{{{ steps.publish.outputs.{var} }}}}" in workflow, f"{var} is not a job output"
        assert f"{var}: ${{{{ needs.test.outputs.{var} }}}}" in job, f"{var} does not reach the deploy job"


def test_only_the_pc4_runner_deploys_and_never_for_pull_requests() -> None:
    job = _deploy_job()
    assert re.findall(r"runs-on: (.+)", job) == ["[self-hosted, windows, enterprise-it]"]
    assert "github.event_name != 'pull_request'" in job
    assert "github.ref == 'refs/heads/main'" in job
    assert "vars.RUNNERS_READY == 'true'" in job


def test_powershell_scripts_are_ascii() -> None:
    """Windows PowerShell 5.1 misreads UTF-8 without a BOM."""
    for script in DEPLOY.glob("*.ps1"):
        assert script.read_bytes().isascii(), script.name


@pytest.mark.skipif(not (shutil.which("powershell") and shutil.which("docker")), reason="needs Windows and Docker")
def test_script_refuses_unpinned_images(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLANT_IMAGE", "citadel/plant:dev")
    result = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), "-Target", "Plant", "-DryRun"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Refusing to deploy" in result.stderr
