"""Check the offline runtime contract on both sides of the source archive."""

from pathlib import Path

import pytest

from scripts import prepare_offline_release as prepare
from scripts import verify_offline_release_sdist as verify

ROOT = Path(__file__).resolve().parents[1]
PLAN = (ROOT / "Dockerfile.release").read_text()


def test_runtime_pins_match_ci_and_standard_python():
    images = prepare.validate_dockerfile(PLAN)
    assert len(set(images)) == 3
    assert images == verify.validate_dockerfile(PLAN)
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    for image in images:
        assert f'docker pull "{image}"' in workflow
    python_image = next(image for image in images if image.startswith("python:3.14-alpine@"))
    assert python_image in (ROOT / "Dockerfile").read_text()
    assert (ROOT / "docker/pyvenv.cfg").read_bytes() == prepare.VENV_CONFIG == verify.VENV_CONFIG


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("python:3.14-alpine", "python:3.13-alpine"),
        ("FROM python-source AS raw", "FROM ssh-source AS raw"),
        ("--from=python-source", "--from=ssh-source"),
        ("/usr/bin/ssh-keyscan ", ""),
        ("COPY docker/pyvenv.cfg /app/.venv/pyvenv.cfg", ""),
        ("CMD []", "RUN apk add openssh\nCMD []"),
    ],
)
def test_runtime_plan_is_exact(old, new):
    assert old in PLAN
    altered = PLAN.replace(old, new)
    with pytest.raises(prepare.OfflineReleaseError):
        prepare.validate_dockerfile(altered)
    with pytest.raises(verify.OfflineSdistError):
        verify.validate_dockerfile(altered)


def test_reject_system_packages(tmp_path, monkeypatch):
    (tmp_path / "docker").mkdir()
    for name in ("Dockerfile", "uv.lock", "docker/offline-build-inputs.json", "pyproject.toml"):
        (tmp_path / name).touch()
    (tmp_path / "docker/pyvenv.cfg").write_text("include-system-site-packages = true\n")
    monkeypatch.setattr(prepare, "REPOSITORY_ROOT", tmp_path)
    with pytest.raises(prepare.OfflineReleaseError, match="virtual environment"):
        prepare.prepare()
    with pytest.raises(verify.OfflineSdistError, match="virtual environment"):
        verify._validate_context(tmp_path)
