"""deploy-once.sh rebuilds the MinerU worker image only when its inputs changed."""

import hashlib
import os
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "deploy-once.sh"
INPUTS = ("Dockerfile.mineru", "pyproject.toml", "uv.lock")


def _expected_hash(backend: Path) -> str:
    blob = b"".join((backend / name).read_bytes() for name in INPUTS)
    return hashlib.sha256(blob).hexdigest()


def _run(tmp_path, scope, label):
    """Run the real script with fake docker/curl. `label` is what the existing
    worker image carries ("MISSING" = the image does not exist)."""
    deploy = tmp_path / "deploy"
    backend = deploy / "backend"
    backend.mkdir(parents=True)
    for name in INPUTS:
        (backend / name).write_text(f"content of {name}\n")
    (backend / "docker-compose.prod.yml").write_text("services: {}\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "docker.log"
    fake = bindir / "docker"
    fake.write_text(
        "#!/bin/sh\n"
        'echo "WIH=$WORKER_INPUTS_HASH $*" >> "$FAKE_LOG"\n'
        'if [ "$1" = image ] && [ "$2" = inspect ]; then\n'
        '  [ "$FAKE_LABEL" = MISSING ] && exit 1\n'
        '  echo "$FAKE_LABEL"; exit 0\n'
        "fi\n"
        'if [ "$1" = compose ] && [ "$4" = ps ] && [ "$5" = -q ]; then\n'
        '  printf "api-id\\nworker-id\\nlight-worker-id\\n"; exit 0\n'
        "fi\n"
        'if [ "$1" = inspect ] && [ "$2" = --format ]; then\n'
        '  printf "running/healthy\\nrunning/healthy\\nrunning/healthy\\n"; exit 0\n'
        "fi\n"
        "exit 0\n"
    )
    curl = bindir / "curl"
    curl.write_text('#!/bin/sh\nprintf \'{"status":"ok","database":"ok"}\\n\'\n')
    for f in (fake, curl):
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    expected = _expected_hash(backend)
    env = dict(
        os.environ,
        PATH=f"{bindir}:{os.environ['PATH']}",
        DEPLOY_DIR=str(deploy),
        DEPLOY_SCOPE=scope,
        FAKE_LOG=str(log),
        FAKE_LABEL=expected if label == "MATCH" else label,
    )
    result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    return log.read_text().splitlines(), expected


def _compose(lines):
    return [l.split(" compose ", 1)[1] for l in lines if " compose " in l]


@pytest.mark.parametrize("scope", ["backend", "both"])
def test_unchanged_inputs_do_not_rebuild_the_worker_image(tmp_path, scope):
    lines, _ = _run(tmp_path, scope, "MATCH")
    cmds = _compose(lines)
    assert not any(" build" in c and "celery_worker" in c and "up" not in c for c in cmds)
    assert not any("--build" in c and "celery_worker" in c for c in cmds)
    assert any(c.endswith("up -d --no-build --force-recreate celery_worker celery_worker_light") for c in cmds)
    assert any(c.endswith("up -d --build api") for c in cmds)


@pytest.mark.parametrize("label", ["0000-old-hash", "", "MISSING"])
def test_changed_or_missing_image_rebuilds_the_worker_once(tmp_path, label):
    lines, expected = _run(tmp_path, "backend", label)
    builds = [l for l in lines if " compose " in l and l.endswith(" build celery_worker")]
    assert len(builds) == 1
    assert f"WIH={expected} " in builds[0]  # recorded as the image label
    assert any(c.endswith("up -d --no-build --force-recreate celery_worker celery_worker_light") for c in _compose(lines))


def test_full_scope_builds_only_the_api_with_up(tmp_path):
    lines, _ = _run(tmp_path, "full", "MATCH")
    cmds = _compose(lines)
    assert not any("--build" in c and "celery_worker" in c for c in cmds)
    assert any("up -d --build --remove-orphans api" in c for c in cmds)
    assert any(c.endswith("up -d --no-build --remove-orphans") for c in cmds)


def test_compose_has_one_worker_build_shared_by_both_workers():
    services = yaml.safe_load((ROOT / "backend/docker-compose.prod.yml").read_text())["services"]
    heavy, light = services["celery_worker"], services["celery_worker_light"]
    assert heavy["image"] == light["image"] == "9xaipal-worker:mineru"
    assert "build" in heavy and "build" not in light
    assert heavy["build"]["labels"]["worker.inputs-hash"] == "${WORKER_INPUTS_HASH:-}"


def test_api_has_a_memory_limit():
    services = yaml.safe_load((ROOT / "backend/docker-compose.prod.yml").read_text())["services"]
    assert services["api"]["deploy"]["resources"]["limits"]["memory"] == "${API_MEM_LIMIT:-3G}"


def test_every_dockerfile_pins_the_python_base_by_digest():
    for name in ("Dockerfile", "Dockerfile.lite", "Dockerfile.mineru"):
        froms = [l for l in (ROOT / "backend" / name).read_text().splitlines() if l.startswith("FROM python:")]
        assert froms, name
        assert all("@sha256:" in l and len(l.split("@sha256:")[1].split()[0]) == 64 for l in froms), name
