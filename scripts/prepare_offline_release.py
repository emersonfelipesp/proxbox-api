#!/usr/bin/env python3
"""Prepare the exact offline Docker context embedded in a release sdist."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import stat
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE_SOURCE = REPOSITORY_ROOT / "Dockerfile.release"
DOCKERFILE_OUTPUT = REPOSITORY_ROOT / "Dockerfile"
UV_LOCK = REPOSITORY_ROOT / "uv.lock"
CACHE_ROOT = REPOSITORY_ROOT / "docker/build-cache"
LOCK_OUTPUT = REPOSITORY_ROOT / "docker/offline-build-inputs.json"
# The install reads its requirements from inside the inventoried cache, so the
# pinned versions and hashes are covered by the same digests as the wheels.
REQUIREMENTS_NAME = "offline-requirements.txt"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
# The two exact commands the release image is allowed to run to populate its
# environment. Both read only the byte-inventoried cache directory: the first
# installs every dependency from hash-pinned wheels with no index at all, the
# second installs the project itself from the copied source without touching
# the network for its dependencies.
OFFLINE_SYNC_COMMAND = "uv pip sync --python /app/.venv/bin/python --offline --no-index --find-links /root/.cache/uv --require-hashes /root/.cache/uv/offline-requirements.txt"
PROJECT_INSTALL_COMMAND = "uv pip install --python /app/.venv/bin/python --offline --no-index --find-links /root/.cache/uv --no-deps ."
VENV_CONFIG = b"home = /usr/local/bin\ninclude-system-site-packages = false\n"
PINNED_IMAGES = (
    "emersonfelipesp/proxbox-api:0.0.19.post5@sha256:"
    "f8b5decb8415867d2befb013f64f158d31650a974e9bc60bdf4f2e78c1808794",
    "ghcr.io/astral-sh/uv:0.11.28@sha256:"
    "0f36cb9361a3346885ca3677e3767016687b5a170c1a6b88465ec14aefec90aa",
    "python:3.14-alpine@sha256:f7fe79c2ed17558835aaeeaa1a5236a14834ce5341bd1ef89d93646b9feaa7b3",
)
ALLOWED_PASSIVE_INSTRUCTIONS = {
    "CMD",
    "ENTRYPOINT",
    "ENV",
    "EXPOSE",
    "VOLUME",
    "WORKDIR",
}
ALLOWED_PASSIVE_LINES = {
    ("WORKDIR", "/app"),
    ("ENV", 'PATH="/app/.venv/bin:$PATH"'),
    ("ENV", "PORT=8000"),
    ("ENV", "PROXBOX_DEFAULT_DATABASE_PATH=/data/database.db"),
    ("ENV", "PROXBOX_BIND_HOST=0.0.0.0"),
    ("ENV", "PYTHONUNBUFFERED=1"),
    ("ENV", "UV_COMPILE_BYTECODE=1"),
    ("ENV", "UV_LINK_MODE=copy"),
    ("ENV", "UV_PYTHON_DOWNLOADS=never"),
    ("EXPOSE", "8000"),
    ("VOLUME", '["/data"]'),
    ("ENTRYPOINT", '["/usr/local/bin/docker-entrypoint-raw.sh"]'),
    ("CMD", "[]"),
}
ALLOWED_COPY_FIELDS = {
    ("--from=uv-source", "/uv", "/usr/local/bin/uv"),
    ("--from=ssh-source", "/usr/bin/ssh", "/usr/bin/ssh-keyscan", "/usr/bin/"),
    ("--from=python-source", "/usr/local/bin/python3.14", "/app/.venv/bin/python"),
    ("docker/pyvenv.cfg", "/app/.venv/pyvenv.cfg"),
    ("docker/build-cache", "/root/.cache/uv"),
    ("README.md", "pyproject.toml", "uv.lock", "./"),
    ("proxbox_api", "./proxbox_api"),
    ("docker/entrypoint-raw.sh", "/usr/local/bin/docker-entrypoint-raw.sh"),
}
POST_SYNC_INSTRUCTIONS = (
    ("RUN", OFFLINE_SYNC_COMMAND),
    ("RUN", PROJECT_INSTALL_COMMAND),
    ("COPY", "docker/entrypoint-raw.sh /usr/local/bin/docker-entrypoint-raw.sh"),
    ("RUN", "chmod 0555 /usr/local/bin/docker-entrypoint-raw.sh"),
    ("EXPOSE", "8000"),
    ("VOLUME", '["/data"]'),
    ("ENTRYPOINT", '["/usr/local/bin/docker-entrypoint-raw.sh"]'),
    ("CMD", "[]"),
)
EXPECTED_DOCKERFILE_INSTRUCTIONS = (
    ("FROM", f"{PINNED_IMAGES[1]} AS uv-source"),
    ("FROM", f"{PINNED_IMAGES[0]} AS ssh-source"),
    ("FROM", f"{PINNED_IMAGES[2]} AS python-source"),
    ("FROM", "python-source AS raw"),
    ("COPY", "--from=uv-source /uv /usr/local/bin/uv"),
    ("COPY", "--from=ssh-source /usr/bin/ssh /usr/bin/ssh-keyscan /usr/bin/"),
    ("COPY", "--from=python-source /usr/local/bin/python3.14 /app/.venv/bin/python"),
    ("COPY", "docker/pyvenv.cfg /app/.venv/pyvenv.cfg"),
    ("WORKDIR", "/app"),
    ("ENV", 'PATH="/app/.venv/bin:$PATH"'),
    ("ENV", "PORT=8000"),
    ("ENV", "PROXBOX_DEFAULT_DATABASE_PATH=/data/database.db"),
    ("ENV", "PROXBOX_BIND_HOST=0.0.0.0"),
    ("ENV", "PYTHONUNBUFFERED=1"),
    ("ENV", "UV_COMPILE_BYTECODE=1"),
    ("ENV", "UV_LINK_MODE=copy"),
    ("ENV", "UV_PYTHON_DOWNLOADS=never"),
    ("COPY", "docker/build-cache /root/.cache/uv"),
    ("COPY", "README.md pyproject.toml uv.lock ./"),
    ("COPY", "proxbox_api ./proxbox_api"),
    *POST_SYNC_INSTRUCTIONS,
)


class OfflineReleaseError(ValueError):
    """Raised when release build inputs are incomplete or mutable."""


class _DockerfileState:
    """Track ordering and identity while reading Dockerfile instructions."""

    def __init__(self) -> None:
        self.instructions: list[tuple[str, str]] = []
        self.stages: set[str] = set()
        self.stage_images: dict[str, str] = {}
        self.stage_indexes: dict[str, int] = {}
        self.images: list[str] = []
        self.current_stage = -1
        self.uv_copy_stage: int | None = None
        self.cache_copy_stage: int | None = None
        self.offline_sync_stage: int | None = None
        self.project_install_stage: int | None = None


def _parse_dockerfile_line(raw_line: str) -> tuple[str, str] | None:
    """Return one normalized instruction, ignoring blank lines and comments."""
    line = raw_line.strip()
    if not line:
        return None
    if line.startswith("#"):
        if re.match(r"^#\s*(?:syntax|escape|check)\s*=", line, re.IGNORECASE):
            raise OfflineReleaseError("Dockerfile parser directives are forbidden")
        return None
    if raw_line.rstrip().endswith("\\"):
        raise OfflineReleaseError("Dockerfile continuations are forbidden")
    instruction, _, arguments = line.partition(" ")
    return instruction.upper(), arguments.strip()


def _read_from(state: _DockerfileState, arguments: str) -> None:
    """Validate and record one immutable build stage."""
    fields = arguments.split()
    if (
        arguments == "python-source AS raw"
        and state.stage_images.get("python-source") == PINNED_IMAGES[2]
    ):
        state.stages.add("raw")
        state.current_stage += 1
        state.stage_images["raw"] = PINNED_IMAGES[2]
        state.stage_indexes["raw"] = state.current_stage
        return
    if (
        len(fields) != 3
        or fields[1].upper() != "AS"
        or "$" in fields[0]
        or fields[0] not in PINNED_IMAGES
        or re.fullmatch(r"[a-z][a-z0-9._-]{0,63}", fields[2]) is None
    ):
        raise OfflineReleaseError("Dockerfile FROM is not exact and immutable")
    alias = fields[2]
    if alias in state.stages or fields[0] in state.images:
        raise OfflineReleaseError("Dockerfile stage identity is ambiguous")
    state.stages.add(alias)
    state.images.append(fields[0])
    state.current_stage += 1
    state.stage_images[alias] = fields[0]
    state.stage_indexes[alias] = state.current_stage


def _read_offline_sync(state: _DockerfileState) -> None:
    """Record the exact dependency sync after its cache copy."""
    if (
        state.current_stage < 0
        or state.cache_copy_stage != state.current_stage
        or state.offline_sync_stage is not None
    ):
        raise OfflineReleaseError("Dockerfile offline sync does not follow one cache copy")
    state.offline_sync_stage = state.current_stage


def _read_project_install(state: _DockerfileState) -> None:
    """Record the exact project install after its dependency sync."""
    if state.offline_sync_stage != state.current_stage or state.project_install_stage is not None:
        raise OfflineReleaseError("Dockerfile project install does not follow the offline sync")
    state.project_install_stage = state.current_stage


def _read_run(state: _DockerfileState, arguments: str) -> None:
    """Validate one RUN instruction and update ordering state."""
    if arguments == OFFLINE_SYNC_COMMAND:
        _read_offline_sync(state)
    elif arguments == PROJECT_INSTALL_COMMAND:
        _read_project_install(state)
    elif arguments != "chmod 0555 /usr/local/bin/docker-entrypoint-raw.sh":
        raise OfflineReleaseError("Dockerfile RUN is not allowlisted")


def _copy_fields(arguments: str) -> list[str]:
    """Parse a COPY instruction into literal fields."""
    fields = arguments.split()
    if len(fields) < 2 or any("$" in field for field in fields):
        raise OfflineReleaseError("Dockerfile COPY is not a literal local copy")
    return fields


def _validate_copy_flags(fields: list[str], stages: set[str]) -> None:
    """Allow at most one internal-stage COPY flag."""
    flags = [field for field in fields if field.startswith("--")]
    if len(flags) > 1 or any(not field.startswith("--from=") for field in flags):
        raise OfflineReleaseError("Dockerfile COPY flags are not allowlisted")
    if flags and flags[0].split("=", 1)[1] not in stages:
        raise OfflineReleaseError("Dockerfile COPY uses an external source")


def _validate_copy_sources(fields: list[str]) -> None:
    """Require every COPY source to be a literal local path."""
    sources = [field for field in fields if not field.startswith("--")][:-1]
    if not sources or any(
        source.startswith(("http://", "https://", "git@", "ssh://")) for source in sources
    ):
        raise OfflineReleaseError("Dockerfile COPY source is not local")


def _read_copy(state: _DockerfileState, arguments: str) -> None:
    """Validate one COPY instruction and record the offline cache copy."""
    fields = _copy_fields(arguments)
    _validate_copy_flags(fields, state.stages)
    _validate_copy_sources(fields)
    if tuple(fields) not in ALLOWED_COPY_FIELDS:
        raise OfflineReleaseError("Dockerfile COPY is not allowlisted")
    if fields == ["--from=uv-source", "/uv", "/usr/local/bin/uv"]:
        if state.current_stage < 0 or state.uv_copy_stage is not None:
            raise OfflineReleaseError("Dockerfile uv copy is ambiguous")
        state.uv_copy_stage = state.current_stage
    if fields != ["docker/build-cache", "/root/.cache/uv"]:
        return
    if state.current_stage < 0 or state.cache_copy_stage is not None:
        raise OfflineReleaseError("Dockerfile offline cache copy is ambiguous")
    state.cache_copy_stage = state.current_stage


def _read_instruction(state: _DockerfileState, instruction: str, arguments: str) -> None:
    """Dispatch one normalized instruction to its restricted reader."""
    state.instructions.append((instruction, arguments))
    if instruction == "ARG":
        raise OfflineReleaseError("Dockerfile build arguments are forbidden")
    if instruction == "ADD":
        raise OfflineReleaseError("Dockerfile ADD is forbidden")
    if instruction == "FROM":
        _read_from(state, arguments)
        return
    if instruction == "RUN":
        _read_run(state, arguments)
        return
    if instruction == "COPY":
        _read_copy(state, arguments)
        return
    if instruction not in ALLOWED_PASSIVE_INSTRUCTIONS:
        raise OfflineReleaseError("Dockerfile instruction is not allowlisted")
    if (instruction, arguments) not in ALLOWED_PASSIVE_LINES:
        raise OfflineReleaseError("Dockerfile instruction plan is not exact")


def _finish_dockerfile(state: _DockerfileState) -> list[str]:
    """Check final image and offline-install consistency."""
    images = sorted(state.images)
    if images != sorted(PINNED_IMAGES) or len(images) != len(PINNED_IMAGES):
        raise OfflineReleaseError("release Dockerfile image pins are incomplete")
    expected_stages = {
        "ssh-source": PINNED_IMAGES[0],
        "uv-source": PINNED_IMAGES[1],
        "python-source": PINNED_IMAGES[2],
        "raw": PINNED_IMAGES[2],
    }
    if state.stage_images != expected_stages:
        raise OfflineReleaseError("Dockerfile release stage aliases are not exact")
    raw_stage = state.stage_indexes["raw"]
    if state.uv_copy_stage != raw_stage:
        raise OfflineReleaseError("Dockerfile does not copy uv into the release target")
    if state.cache_copy_stage is None or state.offline_sync_stage != state.cache_copy_stage:
        raise OfflineReleaseError("Dockerfile does not consume its offline cache")
    if state.project_install_stage != state.cache_copy_stage:
        raise OfflineReleaseError("Dockerfile does not install the project offline")
    if state.cache_copy_stage != raw_stage:
        raise OfflineReleaseError("Dockerfile offline install does not target raw")
    if tuple(state.instructions) != EXPECTED_DOCKERFILE_INSTRUCTIONS:
        raise OfflineReleaseError("Dockerfile instruction plan is not exact")
    return images


def validate_dockerfile(dockerfile: str) -> list[str]:
    """Return exact immutable base images from one restricted Dockerfile."""
    state = _DockerfileState()
    for raw_line in dockerfile.splitlines():
        parsed = _parse_dockerfile_line(raw_line)
        if parsed is None:
            continue
        _read_instruction(state, *parsed)
    return _finish_dockerfile(state)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _regular_file(path: Path) -> None:
    metadata = path.lstat()
    if (
        not stat.S_ISREG(metadata.st_mode)
        or stat.S_ISLNK(metadata.st_mode)
        or metadata.st_nlink != 1
        or metadata.st_size <= 0
        or stat.S_IMODE(metadata.st_mode) & 0o022
    ):
        raise OfflineReleaseError(f"unsafe offline release input: {path}")


def _cache_inventory() -> list[dict[str, object]]:
    if not CACHE_ROOT.is_dir() or CACHE_ROOT.is_symlink():
        raise OfflineReleaseError("offline wheel cache is unavailable")
    rows: list[dict[str, object]] = []
    for path in sorted(CACHE_ROOT.rglob("*"), key=lambda item: item.as_posix()):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise OfflineReleaseError("offline wheel cache contains an unsafe entry")
        if path.is_file():
            _regular_file(path)
            if path.name != REQUIREMENTS_NAME and path.suffix != ".whl":
                raise OfflineReleaseError(
                    "offline cache must contain wheels and its requirements file only"
                )
            rows.append(
                {
                    "path": path.relative_to(REPOSITORY_ROOT).as_posix(),
                    "sha256": _sha256(path),
                    "size": path.stat().st_size,
                }
            )
    if not rows:
        raise OfflineReleaseError("offline wheel cache is empty")
    if not (CACHE_ROOT / REQUIREMENTS_NAME).is_file():
        raise OfflineReleaseError("offline cache has no hash-pinned requirements file")
    if len(rows) < 2:
        raise OfflineReleaseError("offline cache carries no wheels")
    return rows


def prepare() -> dict[str, object]:
    _regular_file(DOCKERFILE_SOURCE)
    _regular_file(UV_LOCK)
    config = REPOSITORY_ROOT / "docker/pyvenv.cfg"
    _regular_file(config)
    if config.read_bytes() != VENV_CONFIG:
        raise OfflineReleaseError("virtual environment configuration is not exact")
    dockerfile = DOCKERFILE_SOURCE.read_text(encoding="utf-8")
    for image in PINNED_IMAGES:
        digest = image.rsplit("@sha256:", 1)[-1]
        if SHA256_RE.fullmatch(digest) is None:
            raise OfflineReleaseError("release Dockerfile image pins are incomplete")
    images = validate_dockerfile(dockerfile)

    shutil.copyfile(DOCKERFILE_SOURCE, DOCKERFILE_OUTPUT)
    DOCKERFILE_OUTPUT.chmod(0o644)
    lock = {
        "dockerfile_sha256": _sha256(DOCKERFILE_OUTPUT),
        "files": _cache_inventory(),
        "images": images,
        "schema": 2,
        "uv_lock_sha256": _sha256(UV_LOCK),
    }
    raw = json.dumps(lock, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    LOCK_OUTPUT.write_bytes(raw)
    LOCK_OUTPUT.chmod(0o644)
    return lock


def main() -> int:
    lock = prepare()
    if not isinstance(lock["files"], list):
        raise OfflineReleaseError("offline release inventory is not a list")
    print(f"prepared {len(lock['files'])} immutable offline release files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
